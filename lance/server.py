"""Painel local: http://localhost:8765"""
import shutil
import threading
import time
import webbrowser
from pathlib import Path
from urllib.parse import urlparse

import uvicorn
from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import engine, render, store
from .config import (BRAND_DIR, CLIPS_DIR, DATA, FONTS, LAYOUTS, MODES, NUVEM, UPLOADS_DIR, WEB, load_settings,
                     logo_path, save_settings)

from .contas import QUEM

app = FastAPI(title="Clipador")
app.mount("/media", StaticFiles(directory=str(CLIPS_DIR)), name="media")
app.mount("/fonts", StaticFiles(directory=str(FONTS)), name="fonts")
app.mount("/static", StaticFiles(directory=str(WEB)), name="static")


_LOCAIS = {"localhost", "127.0.0.1", "[::1]", "testserver"}


async def so_deste_pc(request, call_next):
    """Outro site aberto no navegador não pode mandar comando para o Clipador."""
    host = (request.headers.get("host") or "").rsplit(":", 1)[0]
    origem = request.headers.get("origin")
    if host not in _LOCAIS or (origem and urlparse(origem).netloc.rsplit(":", 1)[0] not in _LOCAIS):
        return JSONResponse({"detail": "Acesso só pelo painel deste computador."}, status_code=403)
    return await call_next(request)


if NUVEM:
    from . import nuvem
    app.middleware("http")(nuvem.porteiro)
    app.include_router(nuvem.rotas)
else:
    app.middleware("http")(so_deste_pc)


def _public(c):
    out = {k: v for k, v in c.items() if not k.startswith("_")}
    out["arquivo_nome"] = _nome_corte(c)
    return out


def _com_nomes(itens):
    if NUVEM:
        from .contas import nomes
        n = nomes()
        for i in itens:
            i["autor_nome"] = n.get(i.get("autor"), "")
    return itens


class StartReq(BaseModel):
    url: str
    modo: str = "live"
    layout: str = "auto"
    desde_inicio: bool = False


class CutReq(BaseModel):
    inicio: float
    fim: float
    titulo: str = ""
    gancho: str = ""
    legenda_post: str = ""
    hashtags: list = []
    nota: int = 85


@app.get("/")
def index():
    return FileResponse(WEB / "index.html")


@app.get("/api/opcoes")
def opcoes(request: Request):
    from .transcribe import model_desc
    from .config import video_encoder
    enc = video_encoder()
    return {"modos": {k: v["label"] for k, v in MODES.items()}, "layouts": LAYOUTS,
            "encoder": "NVENC (placa NVIDIA)" if "h264_nvenc" in enc else "x264 (processador)",
            "whisper": model_desc(), "logo": bool(logo_path()), "nuvem": NUVEM,
            "eu": request.state.pessoa if NUVEM else None}


@app.post("/api/sessoes")
def iniciar(req: StartReq):
    url = req.url.strip()
    if not url:
        raise HTTPException(400, "Cole um link.")
    if NUVEM:
        nuvem.conferir_link(url)
    try:
        s = engine.start_from_url(url, req.modo, req.layout, req.desde_inicio)
    except Exception as e:
        raise HTTPException(400, f"Não consegui abrir esse link: {e}")
    return s.info()


@app.post("/api/upload")
async def upload(arquivo: UploadFile = File(...), modo: str = Form("podcast"), layout: str = Form("auto")):
    name = Path(arquivo.filename or "video.mp4").name
    dest = UPLOADS_DIR / f"{int(time.time())}_{name}"
    with dest.open("wb") as f:
        shutil.copyfileobj(arquivo.file, f, length=4 * 1024 * 1024)
    s = engine.start_from_file(dest, modo, layout, Path(name).stem)
    return s.info()


@app.get("/api/sessoes")
def sessoes():
    r = [s.info() for s in sorted(engine.SESSIONS.values(), key=lambda x: -x.created)]
    return _com_nomes(r)


@app.post("/api/sessoes/{sid}/clipar")
def clipar_agora(sid: str, segundos: int = 0):
    s = engine.SESSIONS.get(sid)
    if not s or s.kind != "live":
        raise HTTPException(404, "Sessão ao vivo não encontrada.")
    try:
        s.clip_now(segundos or None)
    except Exception as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.post("/api/sessoes/{sid}/cortar")
def cortar_trecho(sid: str, req: CutReq):
    s = engine.SESSIONS.get(sid)
    if not s:
        raise HTTPException(404, "Sessão não encontrada.")
    meta = None
    if req.titulo:
        meta = {"titulo": req.titulo, "gancho": req.gancho or None, "legenda_post": req.legenda_post or req.titulo,
                "hashtags": req.hashtags, "ia": True}
    try:
        s.cut(req.inicio, req.fim, meta, req.nota)
    except Exception as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.get("/api/sessoes/{sid}/transcricao")
def transcricao(sid: str):
    s = engine.SESSIONS.get(sid)
    if not s:
        raise HTTPException(404)
    p = s.transcript_path
    return {"texto": p.read_text(encoding="utf-8") if p.exists() else "",
            "falas": s.falas, "ate": getattr(s, "transcribed_until", 0)}


@app.post("/api/sessoes/{sid}/parar")
def parar(sid: str):
    s = engine.SESSIONS.get(sid)
    if not s:
        raise HTTPException(404)
    s.stop()
    return {"ok": True}


@app.delete("/api/sessoes/{sid}")
def remover_sessao(sid: str):
    if NUVEM and sid in engine.SESSIONS:
        nuvem.pode_apagar(engine.SESSIONS[sid].autor)
    engine.remove_session(sid)
    return {"ok": True}


@app.get("/api/cortes")
def cortes():
    return {"cortes": _com_nomes([_public(c) for c in store.all_clips()]), "renderizando": render.status["atual"],
            "fila": render._q.qsize()}


@app.post("/api/cortes/{cid}/feedback")
def feedback(cid: str, valor: str):
    store.update(cid, feedback=valor if valor in ("up", "down") else None)
    return {"ok": True}


@app.post("/api/cortes/{cid}/refazer")
def refazer(cid: str, layout: str = ""):
    if not store.get(cid):
        raise HTTPException(404)
    render.enqueue(cid, layout or None)
    return {"ok": True}


@app.post("/api/cortes/{cid}/capa")
def refazer_capa(cid: str):
    if not store.get(cid):
        raise HTTPException(404)
    render.enqueue_capa(cid)
    return {"ok": True}


class EditReq(BaseModel):
    """Tudo que dá para mudar num corte. Campo ausente = não mexe; campo vazio = apaga."""
    titulo: str | None = None
    capa_texto: str | None = None
    chapeu: str | None = None
    palavra_fundo: str | None = None
    gancho: str | None = None
    legenda_post: str | None = None
    hashtags: list | None = None
    transcricao: str | None = None
    inicio: float | None = None
    fim: float | None = None
    lembrar_nomes: bool = True


@app.post("/api/cortes/{cid}/editar")
def editar(cid: str, req: EditReq):
    from . import cover, fala
    c = store.get(cid)
    if not c:
        raise HTTPException(404)
    if c.get("estado") not in ("pronto", "erro"):
        raise HTTPException(409, "Este corte ainda está sendo montado. Tente de novo em instantes.")
    velho = dict(c.get("meta") or {})
    novo = {k: v for k, v in req.model_dump().items()
            if v is not None and k in ("titulo", "capa_texto", "chapeu", "palavra_fundo", "gancho",
                                       "legenda_post", "hashtags")}
    meta = {**velho, **novo, "manual": True}
    video, muda = False, {"meta": meta}
    nomes = []
    if req.transcricao is not None and req.transcricao.split() != (c.get("transcricao") or "").split():
        palavras, trocas = fala.realinhar(c.get("_words") or [], req.transcricao)
        muda.update(_words=palavras, transcricao=" ".join(w[2] for w in palavras))
        video = True
        if req.lembrar_nomes and trocas:
            gl, nomes = fala.aprender(load_settings().get("glossario"), trocas)
            if nomes:
                save_settings({"glossario": gl})
    dur = float(c.get("duracao") or 0)
    if req.inicio is not None or req.fim is not None:
        a, b = max(0.0, req.inicio or 0.0), min(req.fim or dur, dur)
        if a > 0.05 or b < dur - 0.05:
            if b - a < 3:
                raise HTTPException(400, "O corte precisa ter pelo menos 3 segundos.")
            muda["_aparar"] = [a, b]
            video = True
    if (meta.get("gancho") or "") != (velho.get("gancho") or "") and load_settings()["gancho"]:
        video = True
    capa = any((meta.get(k) or "") != (velho.get(k) or "") for k in ("capa_texto", "chapeu", "palavra_fundo"))
    capa = capa or (not meta.get("capa_texto") and meta.get("titulo") != velho.get("titulo"))
    store.update(cid, **muda)
    if video:
        render.enqueue(cid)
    elif capa:
        render.enqueue_capa(cid)
    else:
        store.update(cid, titulo=meta.get("titulo", ""), legenda_post=meta.get("legenda_post", ""),
                     hashtags=meta.get("hashtags") or [], versao=time.time())
        cover.write_copy(store.clip_dir(cid), meta, meta.get("titulo", ""))
    return {"ok": True, "refazendo": "video" if video else "capa" if capa else "", "nomes": nomes}


class ExportReq(BaseModel):
    ids: list


def _slug(t, n=48):
    import re
    import unicodedata
    t = unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", t).strip("-")[:n].rstrip("-") or "corte"


def _nome_corte(c):
    meta = c.get("meta") or {}
    return _slug(meta.get("capa_texto") or c.get("titulo") or c["id"])


def _pacote(ids):
    """Vídeos e capas numerados + um arquivo com todas as copies: [(nome, arquivo ou texto)]."""
    prontos = [c for c in (store.get(i) for i in ids) if c and c.get("estado") == "pronto"]
    if not prontos:
        raise HTTPException(400, "Nenhum corte pronto na seleção.")
    lives = {c.get("live") for c in prontos}
    nome = f"{_slug(lives.pop() if len(lives) == 1 else 'cortes', 60)}-{time.strftime('%d-%m-%Y')}"
    itens, copies = [], []
    for n, c in enumerate(prontos, 1):
        d, arq = store.clip_dir(c["id"]), f"{n:02d}-{_nome_corte(c)}"
        itens.append((f"{arq}.mp4", d / "corte.mp4"))
        if (d / "capa.jpg").exists():
            itens.append((f"{arq}-capa.jpg", d / "capa.jpg"))
        txt = (d / "copy.txt").read_text(encoding="utf-8") if (d / "copy.txt").exists() else c.get("titulo", "")
        copies.append(f"CORTE {n:02d}\n{txt.strip()}\n")
    itens.append(("00-COPIES.txt", ("\n" + "-" * 40 + "\n\n").join(copies)))
    return nome, itens, len(prontos)


@app.post("/api/pacote")
def pacote(req: ExportReq):
    if not NUVEM:
        raise HTTPException(404)
    nome, itens, n = _pacote(req.ids)
    return {"baixar": nuvem.montar_zip(nome, itens), "cortes": n}


@app.post("/api/exportar")
def exportar(req: ExportReq):
    """Monta uma pasta pronta para entregar."""
    nome, itens, n = _pacote(req.ids)
    base = Path(load_settings().get("pasta_exportar") or DATA / "exportados")
    if load_settings().get("pasta_exportar") and not base.is_dir():
        raise HTTPException(400, f"A pasta de exportação não existe: {base}")
    pasta, k = base / nome, 2
    while pasta.exists():
        pasta = base / f"{nome}-{k}"
        k += 1
    pasta.mkdir(parents=True)
    for arq, x in itens:
        if isinstance(x, Path):
            shutil.copyfile(x, pasta / arq)
        else:
            (pasta / arq).write_text(x, encoding="utf-8")
    return {"ok": True, "pasta": str(pasta), "cortes": n}


@app.post("/api/exportados/abrir")
def abrir_exportados():
    import os
    base = Path(load_settings().get("pasta_exportar") or DATA / "exportados")
    if not base.is_dir():
        raise HTTPException(400, "Ainda não há nada exportado.")
    if hasattr(os, "startfile"):
        os.startfile(str(base))
    return {"ok": True}


class MaisReq(BaseModel):
    n: int = 5


@app.post("/api/sessoes/{sid}/mais")
def mais_cortes(sid: str, req: MaisReq):
    s = engine.SESSIONS.get(sid)
    if not s or s.kind == "live":
        raise HTTPException(404, "Disponível para vídeo gravado, depois da transcrição.")
    if s.state not in ("concluída", "parada") or not s.falas:
        raise HTTPException(409, "Espere a transcrição terminar.")
    s.settings = load_settings()
    s.stop_flag.clear()
    autor = QUEM.get()

    def ir():
        s.state = "cortando"
        try:
            n = s.achar_cortes(max(1, min(15, req.n)), autor)
            s.log(f"Mais {n} cortes escolhidos pela fala." if n else "Não achei mais trechos fortes sem repetir.")
        except Exception as e:
            s.log(f"Erro: {e}")
        s.state = "concluída"
    threading.Thread(target=ir, daemon=True).start()
    return {"ok": True}


@app.delete("/api/cortes/{cid}")
def apagar(cid: str):
    if NUVEM and store.get(cid):
        nuvem.pode_apagar(store.get(cid).get("autor"))
    store.delete(cid)
    return {"ok": True}


CHAVES = ("anthropic_api_key", "groq_api_key")


@app.get("/api/config")
def get_config():
    s = load_settings()
    for k in CHAVES:
        s[k] = "••••" + s[k][-4:] if s.get(k) else ""
    s["logo"] = bool(logo_path())
    s["pasta_padrao"] = str(DATA / "exportados")
    return s


@app.post("/api/config")
def set_config(novo: dict):
    for k in CHAVES:
        if str(novo.get(k, "")).startswith("••••"):
            novo.pop(k)
    if NUVEM:
        novo.pop("pasta_exportar", None)
    pasta = str(novo.get("pasta_exportar") or "").strip().strip('"')
    if "pasta_exportar" in novo:
        if pasta and not Path(pasta).is_dir():
            raise HTTPException(400, f"Essa pasta não existe: {pasta}")
        novo["pasta_exportar"] = pasta
    return {"ok": True, "config": {k: v for k, v in save_settings(novo).items() if k not in CHAVES}}


@app.post("/api/logo")
async def set_logo(arquivo: UploadFile = File(...)):
    for old in BRAND_DIR.glob("logo.*"):
        old.unlink()
    ext = ".webp" if (arquivo.filename or "").lower().endswith(".webp") else ".png"
    with (BRAND_DIR / f"logo{ext}").open("wb") as f:
        shutil.copyfileobj(arquivo.file, f)
    return {"ok": True}


@app.delete("/api/logo")
def del_logo():
    for old in BRAND_DIR.glob("logo.*"):
        old.unlink()
    return {"ok": True}


@app.post("/api/reiniciar")
def reiniciar():
    """Reinicia o Clipador (para aplicar atualizações) numa janela nova."""
    import os
    import subprocess
    import sys
    from .config import DATA, ROOT
    for s in list(engine.SESSIONS.values()):
        s.stop()
    (DATA / "reiniciando.flag").write_text("1")
    env = dict(os.environ, CLIPADOR_NO_BROWSER="1")
    if sys.platform == "win32":
        subprocess.Popen(["cmd", "/c", str(ROOT / "abrir-clipador.bat")], cwd=str(ROOT), env=env,
                         creationflags=subprocess.CREATE_NEW_CONSOLE)
    else:
        subprocess.Popen([sys.executable, "-m", "lance"], cwd=str(ROOT), env=env)
    threading.Timer(1.0, lambda: os._exit(0)).start()
    return {"ok": True}


@app.exception_handler(Exception)
async def erro(_, exc):
    if NUVEM:
        print(f"[erro] {type(exc).__name__}: {exc}", flush=True)
        return JSONResponse({"detail": "Algo deu errado no servidor. Tente de novo."}, status_code=500)
    return JSONResponse({"detail": str(exc)}, status_code=500)


def _port_free(port):
    import socket
    with socket.socket() as sk:
        try:
            sk.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def _kill_old_clipador(port):
    """Encerra uma versão antiga do Clipador que ainda esteja segurando a porta."""
    import os
    import subprocess
    import sys
    if sys.platform != "win32":
        return
    try:
        out = subprocess.run(["netstat", "-ano", "-p", "tcp"], capture_output=True, text=True,
                             creationflags=0x08000000).stdout
        pids = {int(l.split()[-1]) for l in out.splitlines()
                if f":{port} " in l and "LISTEN" in l.upper() and l.split()[-1].isdigit()}
        for pid in pids - {os.getpid()}:
            img = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                                 capture_output=True, text=True, creationflags=0x08000000).stdout.lower()
            if "python" in img:
                print(f"  Encerrando versão antiga do Clipador (PID {pid})…", flush=True)
                subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True,
                               creationflags=0x08000000)
    except Exception as e:
        print(f"  Não consegui encerrar a versão antiga: {e}", flush=True)


def _wait_port(port, limit=20):
    for i in range(limit * 2):
        if _port_free(port):
            return
        if i == 6:
            _kill_old_clipador(port)
        time.sleep(0.5)


def main():
    import os
    port = 8765
    if NUVEM:
        nuvem.ligar()
        engine.restaurar()
        print(f"Clipador da equipe no ar para https://{nuvem.DOMINIO}", flush=True)
        # só o Caddy, na rede interna do Docker, fala com esta porta
        uvicorn.run(app, host="0.0.0.0", port=port, log_level="warning", proxy_headers=True, forwarded_allow_ips="*")
        return
    engine.restaurar()
    _wait_port(port)
    if not os.environ.get("CLIPADOR_NO_BROWSER"):
        threading.Timer(1.5, lambda: webbrowser.open(f"http://localhost:{port}")).start()
    print(f"\n  Clipador rodando em http://localhost:{port}  (feche esta janela para desligar)\n", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
