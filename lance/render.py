"""Fila de render: transcreve, escolhe o formato, aplica legenda e marca, exporta 1080x1920."""
import os
import queue
import threading
import time
import traceback

from . import ai, captions, cover, faces, store
from .config import FONTS, ffmpeg_bin, load_settings, logo_path, video_encoder
from . import fala
from .util import duration, probe, run

_q = queue.Queue()
_worker = None
status = {"atual": None}


def enqueue(cid, layout=None):
    global _worker
    if layout:
        store.update(cid, layout_pedido=layout)
    store.update(cid, estado="na fila", erro=None)
    _q.put(cid)
    if _worker is None or not _worker.is_alive():
        _worker = threading.Thread(target=_loop, daemon=True)
        _worker.start()


def enqueue_capa(cid):
    """Só a capa: entra na mesma fila, para não disputar com um render."""
    global _worker
    store.update(cid, refazendo_capa=True)
    _q.put(("capa", cid))
    if _worker is None or not _worker.is_alive():
        _worker = threading.Thread(target=_loop, daemon=True)
        _worker.start()


def _loop():
    while True:
        cid = _q.get()
        so_capa = isinstance(cid, tuple)
        cid = cid[1] if so_capa else cid
        status["atual"] = cid
        if so_capa:
            try:
                if store.get(cid):
                    cover_only(cid)
            except Exception:
                traceback.print_exc()
            store.update(cid, refazendo_capa=False)
            status["atual"] = None
            continue
        try:
            process(cid)
        except Exception as e:
            traceback.print_exc()
            store.update(cid, estado="erro", erro=str(e)[-500:])
        status["atual"] = None


def _has_audio(path):
    return any(s.get("codec_type") == "audio" for s in probe(path).get("streams", []))


def _cortar_fonte(d, a, b):
    src, orig, tmp = d / "fonte.mp4", d / "fonte_original.mp4", d / "fonte_nova.mp4"
    run([ffmpeg_bin(), "-y", "-v", "error", "-ss", f"{a:.3f}", "-i", str(src), "-t", f"{b - a:.3f}",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "15", "-c:a", "aac", "-b:a", "192k", str(tmp)],
        timeout=600)
    if not orig.exists():
        src.replace(orig)
    tmp.replace(src)


def _aplicar_corte(c, d, words, a, b):
    _cortar_fonte(d, a, b)
    words = fala.recortar(words, a, b)
    base = c.get("inicio", 0)
    store.update(c["id"], _words=words, transcricao=" ".join(w[2] for w in words),
                 inicio=round(base + a, 1), fim=round(base + b, 1), _aparar=None)
    return words


def process(cid):
    c = store.get(cid)
    if not c:
        return
    d = store.clip_dir(cid)
    src = d / "fonte.mp4"
    st = load_settings()
    t0 = time.time()
    if c.get("_aparar"):
        store.update(cid, estado="renderizando")
        a, b = c["_aparar"]
        _aplicar_corte(c, d, c.get("_words") or [], a, b)
        c = store.get(cid)
    dur = duration(src)
    has_audio = _has_audio(src)
    nova_fala = c.get("_words") is None

    # 1. transcrição
    texto, words = c.get("transcricao", ""), c.get("_words")
    if words is None:
        texto, words = "", []
        if has_audio and (st["legenda"] or st["anthropic_api_key"]):
            store.update(cid, estado="transcrevendo")
            wav = d / "audio.wav"
            run([ffmpeg_bin(), "-y", "-v", "error", "-i", str(src), "-vn", "-ac", "1", "-ar", "16000", str(wav)])
            try:
                from .transcribe import transcribe
                texto, words = transcribe(wav)
            except Exception as e:
                print(f"[render] sem transcrição: {e}", flush=True)
                store.update(cid, aviso=f"Sem legenda: {str(e)[:160]}")
            wav.unlink(missing_ok=True)
        store.update(cid, transcricao=texto, _words=words)

    canal = ai.channel_of(c.get("url", ""))
    club = ai.detect_club(c.get("live", ""), canal, texto)
    fixed = ai.fix_text(texto, club)
    if fixed != texto:
        texto, words = fixed, ai.fix_words(words, club)
        store.update(cid, transcricao=texto, _words=words)
    if nova_fala and words and st["ajustar_pontas"] and c.get("origem") != "manual":
        a, b = fala.pontas(words, dur)
        if a > 0.05 or b < dur - 0.05:
            words = _aplicar_corte(store.get(cid), d, words, a, b)
            texto, dur = " ".join(w[2] for w in words), duration(src)

    # 2. formato
    store.update(cid, estado="renderizando")
    samples, (W, H, fps) = faces.sample_faces(src)
    params = faces.choose_layout(samples, W, H, c.get("layout_pedido") or "auto")
    layout = params["layout"]

    # 3. título / gancho
    meta = c.get("meta")
    # cortes escolhidos pelo editor chegam sem frase de capa: escreve a copy completa em cima da fala final
    if texto and (not meta or not (meta.get("capa_texto") or meta.get("gancho")) or
                  (st["anthropic_api_key"] and not meta.get("capa_texto") and not meta.get("manual"))):
        meta = ai.generate(texto, c.get("live", ""), c.get("modo", ""), dur, st["anthropic_api_key"], canal, club)
        if meta.get("nota_conteudo"):
            try:
                nota = int(round(0.6 * c["nota"] + 0.4 * float(meta["nota_conteudo"])))
                store.update(cid, nota=max(50, min(99, nota)))
            except Exception:
                pass
        store.update(cid, meta=meta)
    meta = meta or ai.fallback(texto, c.get("live", ""), club)
    hook = meta.get("gancho") if st["gancho"] else None

    # 4. legenda
    y_frac = st["posicao_legenda"]
    if layout == "camera_jogo":
        y_frac = 700 / 1920 + 0.005
    elif params.get("falante"):
        y_frac = max(y_frac, 0.74)
    elif layout == "inteiro":
        y_frac = max(y_frac, 0.74)
    ass = d / "legenda.ass"
    captions.build_ass(words if st["legenda"] else [], ass, st, y_frac=y_frac, hook=hook, duration=dur)

    # 5. render
    final = d / "corte.mp4"
    _ffmpeg_render(d, src, final, params, W, H, has_audio, st)
    run([ffmpeg_bin(), "-y", "-v", "error", "-ss", str(min(1.5, dur / 2)), "-i", str(final),
         "-frames:v", "1", "-vf", "scale=360:-2", str(d / "thumb.jpg")])
    capa = _make_cover(d, samples, params, dur, meta, c, st)
    cover.write_copy(d, meta, c.get("titulo", ""))
    store.update(cid, estado="pronto", arquivo=f"/media/{cid}/corte.mp4", thumb=f"/media/{cid}/thumb.jpg",
                 capa=capa, copy_txt=f"/media/{cid}/copy.txt",
                 layout=layout, titulo=meta.get("titulo", ""), legenda_post=meta.get("legenda_post", ""),
                 hashtags=meta.get("hashtags", []), gancho=hook, duracao=round(dur, 1),
                 render_s=round(time.time() - t0, 1), versao=time.time(), erro=None)


def _cover_text(meta):
    if meta.get("capa_texto") or meta.get("gancho"):
        return meta.get("capa_texto") or meta["gancho"]
    words = (meta.get("titulo") or "").replace("…", "").split()
    return " ".join(words[:6])


def _make_cover(d, samples, params, dur, meta, c, st):
    try:
        club = ai.detect_club(c.get("live", ""), ai.channel_of(c.get("url", "")), c.get("transcricao", ""))
        kicker = meta.get("chapeu") or ""
        if not kicker and ":" in (meta.get("titulo") or "") and len(meta["titulo"].split(":")[0]) <= 24:
            kicker = meta["titulo"].split(":")[0]
        ghost = meta.get("palavra_fundo") or (ai.CLUBS[club][1] if club else "")
        cover.make_cover(d, samples, params, dur, _cover_text(meta), st, club, kicker.upper(), ghost)
        return f"/media/{c['id']}/capa.jpg"
    except Exception as e:
        print(f"[capa] falhou: {e}", flush=True)
        return None


def cover_only(cid):
    """Refaz só a capa e o copy de um corte pronto."""
    c = store.get(cid)
    d = store.clip_dir(cid)
    src = d / "fonte.mp4"
    st = load_settings()
    samples, (W, H, fps) = faces.sample_faces(src)
    params = faces.choose_layout(samples, W, H, c.get("layout_pedido") or "auto")
    meta = c.get("meta") or {}
    capa = _make_cover(d, samples, params, duration(src), meta, c, st)
    cover.write_copy(d, meta, c.get("titulo", ""))
    store.update(cid, titulo=meta.get("titulo") or c.get("titulo", ""), legenda_post=meta.get("legenda_post", ""),
                 hashtags=meta.get("hashtags") or [], capa=capa or c.get("capa"), copy_txt=f"/media/{cid}/copy.txt", versao=time.time())


def _rel(p, base):
    return os.path.relpath(p, base).replace("\\", "/")


def _ffmpeg_render(d, src, out, params, W, H, has_audio, st):
    layout = params["layout"]
    graph = []
    if layout == "camera_jogo":
        cw, ch, cx, cy = params["cam"]
        gw, gh, gx, gy = params["game"]
        graph.append(f"[0:v]split=2[a][b];[a]crop={cw}:{ch}:{cx}:{cy},scale=1080:700,setsar=1[top];"
                     f"[b]crop={gw}:{gh}:{gx}:{gy},scale=1080:1220,setsar=1[bot];[top][bot]vstack=inputs=2[v0]")
    elif layout == "seguir":
        cw, chh = params["crop_w"], params["crop_h"]
        path = params["path"]
        cmds = d / "seguir.cmd"
        cmds.write_text("".join(f"{t:.2f} crop@c x {x};\n" for t, x in path), encoding="utf-8")
        x0 = path[0][1] if path else 0
        graph.append(f"[0:v]sendcmd=f={cmds.name},crop@c=w={cw}:h={chh}:x={x0}:y={params.get('crop_y', 0)},"
                     f"scale=1080:1920,setsar=1[v0]")
    else:  # inteiro: vídeo no centro com fundo desfocado
        graph.append("[0:v]split=2[a][b];[a]scale=1080:1920:force_original_aspect_ratio=increase,"
                     "crop=1080:1920,gblur=sigma=28,eq=brightness=-0.12[bg];"
                     "[b]scale=1080:-2,setsar=1[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2[v0]")
    fonts = _rel(FONTS, d)
    graph.append(f"[v0]subtitles=legenda.ass:fontsdir={fonts}[v1]")
    inputs = ["-i", "fonte.mp4"]
    last = "v1"
    logo = logo_path() if st["marca_ativa"] else None
    if logo:
        inputs += ["-i", _rel(logo, d)]
        pos = {"topo_direita": "W-w-44:64", "topo_esquerda": "44:64",
               "base_direita": "W-w-44:H-h-90", "base_esquerda": "44:H-h-90"}.get(st["marca_posicao"], "W-w-44:64")
        graph.append(f"[1:v]scale=180:-1,format=rgba,colorchannelmixer=aa=0.92[lg];[v1][lg]overlay={pos}[v2]")
        last = "v2"
    cmd = [ffmpeg_bin(), "-y", "-hide_banner", "-loglevel", "error", *inputs,
           "-filter_complex", ";".join(graph), "-map", f"[{last}]"]
    if has_audio:
        cmd += ["-map", "0:a:0", "-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-c:a", "aac", "-b:a", "192k",
                "-ar", "48000"]
    cmd += video_encoder() + ["-pix_fmt", "yuv420p", "-movflags", "+faststart", out.name]
    run(cmd, timeout=1800, cwd=str(d))
