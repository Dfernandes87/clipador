"""Sessões: uma live sendo vigiada ou um vídeo gravado sendo analisado."""
import json
import re
import shutil
import subprocess
import threading
import time
import traceback
import uuid
from pathlib import Path

from . import render, store
from .contas import QUEM
from .chat import ChatReader, platform_of
from .config import (MODES, NO_WINDOW, SESSIONS_DIR, UPLOADS_DIR, ffmpeg_bin, load_settings)
from .detector import Detector, pick_top
from .sources import classify, download_vod, streamlink_cmd
from .util import audio_levels, duration, fmt_time, run

SEG_TIME = 10
SESSIONS = {}


class BaseSession:
    def __init__(self, url, mode="live", layout="auto", titulo="", sid=None):
        self.id = sid or uuid.uuid4().hex[:8]
        self.url = url
        self.mode = mode if mode in MODES else "live"
        self.layout = layout
        self.titulo = titulo or url
        self.state = "iniciando"
        self.kind = "?"
        self.created = time.time()
        self.autor = QUEM.get()
        self.logs = []
        self.clip_ids = []
        self.falas = []  # [inicio, fim, frase] da live inteira
        self.stop_flag = threading.Event()
        self.progress = None
        self.settings = load_settings()
        self.detector = Detector(self.mode, self.settings["sensibilidade"], self.settings["cooldown"])
        self.dir = SESSIONS_DIR / self.id
        self.dir.mkdir(parents=True, exist_ok=True)
        SESSIONS[self.id] = self

    def log(self, msg):
        stamp = time.strftime("%H:%M:%S")
        self.logs.append(f"{stamp}  {msg}")
        self.logs = self.logs[-80:]
        print(f"[{self.id}] {msg}", flush=True)

    def stop(self):
        self.stop_flag.set()
        self.state = "parando"

    def window_for(self, moment, total=None):
        dur = float(self.settings["duracao_corte"])
        post = MODES[self.mode]["post"]
        end = max(moment["t"], moment["anchor"] + post)
        start = max(0.0, end - dur)
        if total:
            end = min(end, total)
            start = max(0.0, min(start, end - min(dur, total)))
        return start, end

    def _make_clip(self, moment, start, end, extract_fn, origem="auto", meta=None, autor=None):
        extra = {"meta": meta} if meta else {}
        if autor or self.autor:
            extra["autor"] = autor or self.autor
        c = store.new_clip(sessao=self.id, live=self.titulo, url=self.url, modo=self.mode,
                           layout_pedido=self.layout, nota=moment["nota"], sinais=moment.get("sinais", {}),
                           inicio=round(start, 1), fim=round(end, 1), origem=origem,
                           marcador=fmt_time(moment["anchor"]), **extra)
        self.clip_ids.append(c["id"])
        src = store.clip_dir(c["id"]) / "fonte.mp4"
        try:
            extract_fn(start, end, src)
        except Exception as e:
            store.update(c["id"], estado="erro", erro=f"Falha ao recortar: {e}"[:400])
            self.log(f"Erro ao recortar: {e}")
            return
        self.log(f"Corte em {fmt_time(moment['anchor'])} (nota {moment['nota']}) → renderizando")
        render.enqueue(c["id"])

    # ---- transcrição de tudo (para escolher cortes pelo conteúdo) ----------
    @property
    def transcript_path(self):
        return self.dir / "transcricao.txt"

    def _transcribe_span(self, wav_from, t0):
        """wav_from(out_wav) gera o áudio do trecho; t0 = início do trecho na linha do tempo."""
        from .fala import termina_frase
        from .transcribe import transcribe
        wav = self.dir / f"trecho_{int(t0)}.wav"
        try:
            wav_from(wav)
            _, words = transcribe(wav)
        finally:
            wav.unlink(missing_ok=True)
        lines, cur, cur_t, cur_e = [], [], None, None
        for st, en, w in words:
            if cur_t is None:
                cur_t = st
            cur.append(w)
            cur_e = en
            if termina_frase(w) or len(cur) >= 45:
                lines.append((t0 + cur_t, t0 + cur_e, " ".join(cur)))
                cur, cur_t = [], None
        if cur:
            lines.append((t0 + cur_t, t0 + cur_e, " ".join(cur)))
        with self.transcript_path.open("a", encoding="utf-8") as f:
            for a, _, txt in lines:
                f.write(f"[{fmt_time(a)}] {txt}\n")
        self.falas.extend([round(a, 2), round(b, 2), txt] for a, b, txt in lines)
        self.salvar()
        if getattr(self, "editor", None):
            self.editor.add(lines)
        return len(lines)

    # ---- guarda a sessão em disco: reiniciar o Clipador não perde a live ----
    def salvar(self):
        try:
            tmp = self.dir / "sessao.tmp"
            tmp.write_text(json.dumps({
                "id": self.id, "url": self.url, "titulo": self.titulo, "modo": self.mode, "layout": self.layout,
                "criado": self.created, "autor": self.autor, "tipo": self.kind, "estado": self.state, "cortes": self.clip_ids,
                "video": str(getattr(self, "path", None) or ""), "falas": self.falas,
            }, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.dir / "sessao.json")
        except Exception as e:
            print(f"[{self.id}] não salvei a sessão: {e}", flush=True)

    def ocupados(self):
        """Trechos que já viraram corte (para não repetir)."""
        return [(c.get("inicio", 0), c.get("fim", 0)) for c in store.all_clips()
                if c.get("url") == self.url and c.get("sessao") == self.id]

    def achar_cortes(self, n, autor=None):
        """Escolhe cortes pelo que foi falado e manda para a fila."""
        from .editor import melhores
        achados = melhores(self, self.falas, n, evitar=self.ocupados())
        for c in achados:
            meta = None
            if c.get("titulo"):
                meta = {"titulo": c["titulo"], "gancho": c.get("gancho"), "legenda_post": c.get("legenda_post") or "",
                        "hashtags": c.get("hashtags") or [], "ia": True}
            m = {"t": c["fim"], "anchor": c["inicio"], "score": 0, "nota": int(c.get("nota", 80)),
                 "sinais": {"conteudo": True}}
            self._make_clip(m, c["inicio"], c["fim"], self._extract, "conteudo", meta, autor)
        self.salvar()
        return len(achados)

    def cut(self, start, end, meta=None, nota=85):
        start, end = max(0.0, float(start)), float(end)
        if end - start < 3:
            raise RuntimeError("Trecho curto demais.")
        m = {"t": end, "anchor": start, "score": 0, "nota": int(nota), "sinais": {"conteudo": True}}
        threading.Thread(target=self._make_clip, args=(m, start, end, self._extract, "conteudo", meta, QUEM.get()),
                         daemon=True).start()

    def info(self):
        d = {"id": self.id, "url": self.url, "titulo": self.titulo, "modo": self.mode,
             "layout": self.layout, "estado": self.state, "tipo": self.kind,
             "logs": self.logs[-12:], "cortes": len(self.clip_ids), "progresso": self.progress,
             "criado": self.created, "falas": len(self.falas), "autor": self.autor}
        return d


# ---------------------------------------------------------------------------
class LiveSession(BaseSession):
    """Grava a live em blocos de 10 s, mede chat e áudio, corta quando explode."""

    def __init__(self, url, mode="live", layout="auto", titulo="", direto=False, desde_inicio=False):
        super().__init__(url, mode, layout, titulo)
        self.desde_inicio = desde_inicio
        self.transcribed_until = 0.0
        from .editor import ContentEditor
        self.editor = ContentEditor(self, MODES[self.mode]["keywords"], self.settings.get("anthropic_api_key", ""))
        self.kind = "live"
        self.detector.warmup = 45
        self.direto = direto  # srt/rtmp: ffmpeg lê direto
        self.segdir = self.dir / "segs"
        self.segdir.mkdir(exist_ok=True)
        self.segments = []  # (path, start, dur)
        self.recorded = 0.0
        self.t0_wall = None
        self.next_index = 0
        self.pending = []
        self.procs = []
        # desde o início: o chat de agora não casa com o vídeo antigo, então fica de fora
        self.chat = ChatReader(url, self._on_chat, self.log) if not (direto or desde_inicio) else None
        self.lock = threading.Lock()

    def start(self):
        if self.chat:
            self.chat.start()
        threading.Thread(target=self._capture_loop, daemon=True).start()
        threading.Thread(target=self._analyze_loop, daemon=True).start()
        threading.Thread(target=self._transcribe_loop, daemon=True).start()

    def _on_chat(self, text):
        if self.t0_wall is None:
            return
        self.detector.add_chat(time.time() - self.t0_wall, text)

    # -- captura ------------------------------------------------------------
    def _capture_loop(self):
        offline_logged = False
        while not self.stop_flag.is_set():
            seg_pattern = str(self.segdir / "seg_%06d.ts")
            ff = [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-fflags", "+genpts+discardcorrupt"]
            if self.direto:
                ff += ["-i", self.url]
            else:
                ff += ["-i", "pipe:0"]
            ff += ["-map", "0:v:0", "-map", "0:a:0?", "-c", "copy", "-f", "segment",
                   "-segment_time", str(SEG_TIME), "-segment_format", "mpegts", "-reset_timestamps", "1",
                   "-segment_start_number", str(self.next_index), seg_pattern]
            try:
                if self.direto:
                    p2 = subprocess.Popen(ff, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
                    self.procs = [p2]
                else:
                    p1 = subprocess.Popen(streamlink_cmd(self.url, self.desde_inicio and self.recorded == 0), stdout=subprocess.PIPE,
                                          stderr=subprocess.PIPE, creationflags=NO_WINDOW)
                    p2 = subprocess.Popen(ff, stdin=p1.stdout, stderr=subprocess.PIPE, creationflags=NO_WINDOW)
                    p1.stdout.close()
                    self.procs = [p1, p2]
            except Exception as e:
                self.log(f"Não consegui iniciar a captura: {e}")
                self.state = "erro"
                return
            started = time.time()
            self.state = "conectando"
            while p2.poll() is None and not self.stop_flag.is_set():
                time.sleep(1)
            for p in self.procs:
                try:
                    p.terminate()
                except Exception:
                    pass
            if self.stop_flag.is_set():
                break
            err = b""
            try:
                err = (self.procs[0].stderr.read() or b"")[-600:]
            except Exception:
                pass
            short = time.time() - started < 25
            if short and self.recorded == 0:
                if not offline_logged:
                    self.log("Live offline ou indisponível. Vigiando: começo a cortar quando entrar ao vivo.")
                    if err:
                        self.log(err.decode("utf-8", "replace").strip()[-200:])
                    offline_logged = True
                self.state = "aguardando live"
                self.stop_flag.wait(45)
            else:
                self.log("Transmissão caiu/terminou. Tentando reconectar…")
                self.state = "reconectando"
                self.stop_flag.wait(10)
        self.state = "parada"

    # -- análise ------------------------------------------------------------
    def _scan_segments(self, final=False):
        files = sorted(self.segdir.glob("seg_*.ts"))
        known = {s[0] for s in self.segments}
        new = [f for f in files if f not in known]
        if not final and new:
            # o último arquivo ainda está sendo escrito (a não ser que o ffmpeg tenha parado)
            alive = self.procs and self.procs[-1].poll() is None
            if alive:
                new = new[:-1]
        for f in new:
            d = duration(f)
            if d <= 0.2:
                continue
            idx = int(f.stem.split("_")[1])
            self.next_index = max(self.next_index, idx + 1)
            start = self.recorded
            with self.lock:
                self.segments.append((f, start, d))
                self.recorded += d
            est = time.time() - self.recorded  # relógio do chat ↔ tempo da gravação
            if self.t0_wall is None:
                self.t0_wall = est
                self.log("Gravando a live. A IA está assistindo junto.")
            elif est - self.t0_wall > 8:  # houve queda/reconexão
                self.t0_wall = est
            if self.state in ("conectando", "reconectando", "aguardando live", "iniciando"):
                self.state = "ao vivo"
            try:
                self.detector.add_audio(start, audio_levels(f))
            except Exception as e:
                self.log(f"Áudio: {e}")

    def _analyze_loop(self):
        while True:
            stopping = self.stop_flag.is_set()
            try:
                self._scan_segments(final=stopping)
                if self.recorded > 15:
                    for m in self.detector.evaluate(self.recorded, final=stopping):
                        s, e = self.window_for(m)
                        if self.editor._overlaps(s + 5, e - 5):
                            continue
                        self.editor.done.append((s, e))
                        self.pending.append((m, s, e))
                        self.log(f"Momento detectado em {fmt_time(m['anchor'])} — {self._why(m)}")
                ready = [p for p in self.pending if p[2] <= self.recorded or stopping]
                for p in ready:
                    self.pending.remove(p)
                    m, s, e = p
                    self._make_clip(m, s, min(e, self.recorded), self._extract)
                self._cleanup()
            except Exception:
                self.log("Erro na análise: " + traceback.format_exc()[-300:])
            if stopping:
                break
            time.sleep(2)
        if self.chat:
            self.chat.stop()
        self.state = "parada"
        self.log("Sessão encerrada.")

    @staticmethod
    def _why(m):
        s = m.get("sinais", {})
        parts = []
        if s.get("chat_z", 0) > 2:
            parts.append("chat explodiu")
        if s.get("audio_z", 0) > 2:
            parts.append("grito/volume alto")
        if s.get("kw", 0) > 0.5:
            parts.append("palavras-chave")
        return ", ".join(parts) or "pico geral"

    def _extract(self, start, end, out):
        with self.lock:
            segs = [s for s in self.segments if s[1] + s[2] > start and s[1] < end]
        if not segs:
            raise RuntimeError("trecho não está mais no buffer")
        lst = out.parent / "lista.txt"
        lst.write_text("".join(f"file '{str(s[0]).replace(chr(92), '/')}'\n" for s in segs), encoding="utf-8")
        off = start - segs[0][1]
        run([ffmpeg_bin(), "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0",
             "-i", str(lst), "-ss", f"{max(0, off):.3f}", "-t", f"{end - start:.3f}",
             "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "libx264", "-preset", "veryfast", "-crf", "16",
             "-c:a", "aac", "-b:a", "192k", str(out)], timeout=600)
        lst.unlink(missing_ok=True)

    def _transcribe_loop(self):
        while not (self.stop_flag.is_set() and self.transcribed_until >= self.recorded - 1):
            try:
                avail = self.recorded - self.transcribed_until
                if avail >= 30 or (self.stop_flag.is_set() and avail > 1):
                    t0 = self.transcribed_until
                    t1 = min(self.recorded, t0 + 60)
                    self._transcribe_span(lambda wav: self._extract_audio(t0, t1, wav), t0)
                    self.transcribed_until = t1
                    from .editor import describe
                    for c in self.editor.step(self.transcribed_until):
                        meta = {"titulo": c.get("titulo") or "", "gancho": c.get("gancho"),
                                "legenda_post": c.get("legenda_post") or c.get("titulo") or "",
                                "hashtags": c.get("hashtags") or [], "ia": bool(self.editor.api_key)}
                        self.log(f"Conteúdo forte em {describe(c)} → cortando")
                        self.cut(c["inicio"], c["fim"], meta, int(c.get("nota", 80)))
                    continue
            except Exception as e:
                self.log(f"Transcrição: {str(e)[:150]}")
                self.stop_flag.wait(10)
            if self.stop_flag.wait(5):
                if self.transcribed_until >= self.recorded - 1:
                    break

    def _extract_audio(self, start, end, out_wav):
        with self.lock:
            segs = [s for s in self.segments if s[1] + s[2] > start and s[1] < end]
        if not segs:
            raise RuntimeError("trecho sem áudio")
        lst = out_wav.with_suffix(".txt")
        lst.write_text("".join(f"file '{str(s[0]).replace(chr(92), '/')}'\n" for s in segs), encoding="utf-8")
        try:
            run([ffmpeg_bin(), "-y", "-v", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
                 "-ss", f"{max(0, start - segs[0][1]):.3f}", "-t", f"{end - start:.3f}",
                 "-vn", "-ac", "1", "-ar", "16000", str(out_wav)], timeout=600)
        finally:
            lst.unlink(missing_ok=True)

    def _cleanup(self):
        if self.desde_inicio:
            return  # guarda tudo para os cortes por conteúdo
        keep = float(self.settings["manter_buffer_min"]) * 60
        cutoff = self.recorded - keep
        need = min([p[1] for p in self.pending], default=self.recorded)
        cutoff = min(cutoff, need - 5)
        with self.lock:
            old = [s for s in self.segments if s[1] + s[2] < cutoff]
        for f, _, _ in old:
            f.unlink(missing_ok=True)

    def clip_now(self, seconds=None):
        if self.recorded < 5:
            raise RuntimeError("Ainda não tem live gravada suficiente.")
        dur = float(seconds or self.settings["duracao_corte"])
        end = self.recorded
        start = max(0.0, end - dur)
        m = {"t": end, "anchor": end - 5, "score": 0, "nota": 80, "sinais": {"manual": True}}
        threading.Thread(target=self._make_clip, args=(m, start, end, self._extract, "manual", None, QUEM.get()),
                         daemon=True).start()

    def info(self):
        d = super().info()
        d["gravado"] = fmt_time(self.recorded)
        d["gravado_s"] = self.recorded
        d["chat"] = (self.chat.status if self.chat else "sinal direto (sem chat)")
        d["plataforma"] = platform_of(self.url)
        d["transcrito"] = fmt_time(self.transcribed_until)
        d["desde_inicio"] = self.desde_inicio
        d["editor"] = self.editor.mode_label
        d.update(self.detector.recent(self.recorded))
        return d

    def stop(self):
        super().stop()
        for p in self.procs:
            try:
                p.terminate()
            except Exception:
                pass


# ---------------------------------------------------------------------------
class FileSession(BaseSession):
    """Vídeo gravado (upload ou link de VOD): analisa tudo e gera os melhores cortes."""

    def __init__(self, url, mode="podcast", layout="auto", titulo="", path=None, live_from_start=False, sid=None):
        super().__init__(url, mode, layout, titulo, sid)
        self.live_from_start = live_from_start
        self.kind = "gravado"
        self.path = Path(path) if path else None
        self.transcribed_until = 0.0

    def start(self):
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        try:
            if self.path is None:
                self.state = "baixando"
                if self.live_from_start:
                    self.state = "baixando a live desde o início"
                    self.log("Baixando a live desde o começo. Termina quando a transmissão acabar.")
                else:
                    self.log("Baixando o vídeo…")
                self.path = download_vod(self.url, progress=lambda f: setattr(self, "progress", round(f, 3)),
                                         live_from_start=self.live_from_start)
                self.log("Download concluído.")
                self.salvar()
            self.progress = None
            total = duration(self.path)
            if total <= 0:
                raise RuntimeError("Não consegui ler a duração do vídeo.")
            self.log(f"Vídeo com {fmt_time(total)}. Analisando áudio…")
            self.state = "analisando"
            chunk = 600.0
            t = 0.0
            while t < total and not self.stop_flag.is_set():
                self.detector.add_audio(t, audio_levels(self.path, start=t, dur=chunk))
                t += chunk
                self.progress = round(min(1.0, t / total) * (0.5 if self._has_replay() else 1), 3)
            if self._has_replay():
                self._load_chat_replay(total)
            if self.stop_flag.is_set():
                self.state = "parada"
                return
            self.log("Transcrevendo o vídeo inteiro…")
            self.state = "transcrevendo"
            t = 0.0
            try:
                while t < total and not self.stop_flag.is_set():
                    t1 = min(total, t + 600)
                    self._transcribe_span(lambda wav, a=t, b=t1: run(
                        [ffmpeg_bin(), "-y", "-v", "error", "-ss", f"{a:.3f}", "-i", str(self.path), "-t",
                         f"{b - a:.3f}", "-vn", "-ac", "1", "-ar", "16000", str(wav)], timeout=900), t)
                    t = t1
                    self.transcribed_until = t
                    self.progress = round(t / total, 3)
            except Exception as e:
                self.log(f"Transcrição falhou: {str(e)[:150]}")
            n = int(self.settings["max_cortes_por_video"])
            self.progress = None
            if self.stop_flag.is_set():
                self.state = "parada"
                self.log("Parado. O que já foi transcrito continua em “Ver falas”.")
                self.salvar()
                return
            self.state = "cortando"
            feitos = 0
            palavras = sum(len(f[2].split()) for f in self.falas)
            if n and palavras > total / 60 * 40:  # tem conversa: escolhe pelo que foi dito
                self.log("Escolhendo os melhores trechos pela fala…")
                feitos = self.achar_cortes(n)
                self.log(f"{feitos} cortes escolhidos pela fala.")
            if n and not feitos:  # jogo, música, pouca fala: usa os picos de som e chat
                moments = pick_top(self.detector, total, max_n=n)
                self.log(f"{len(moments)} momentos escolhidos pelo som. Cortando…")
                for m in moments:
                    s, e = self.window_for(m, total)
                    self._make_clip(m, s, e, self._extract)
            self.state = "concluída"
            self.salvar()
        except Exception as e:
            self.state = "erro"
            self.log(f"Erro: {e}")
            traceback.print_exc()

    def _has_replay(self):
        return platform_of(self.url) in ("youtube", "twitch")

    def _load_chat_replay(self, total):
        """Lê o chat gravado do VOD (YouTube/Twitch) para ajudar a achar os picos."""
        try:
            from chat_downloader import ChatDownloader
            self.log("Lendo o chat gravado da live…")
            n = 0
            t_lim = time.time() + 900
            for m in ChatDownloader().get_chat(self.url, message_types=["text_message"]):
                ts = m.get("time_in_seconds")
                if ts is None:
                    continue
                self.detector.add_chat(ts, m.get("message") or "")
                n += 1
                if n % 500 == 0:
                    self.progress = round(0.5 + 0.5 * min(1, ts / total), 3)
                if self.stop_flag.is_set() or time.time() > t_lim:
                    break
            self.log(f"{n} mensagens de chat lidas.")
        except Exception as e:
            self.log(f"Sem chat gravado ({type(e).__name__}). Sigo só com o áudio.")

    def _extract(self, start, end, out):
        run([ffmpeg_bin(), "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{start:.3f}",
             "-i", str(self.path), "-t", f"{end - start:.3f}", "-map", "0:v:0", "-map", "0:a:0?",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-c:a", "aac", "-b:a", "192k",
             str(out)], timeout=900)


# ---------------------------------------------------------------------------
def start_from_url(url, mode, layout, desde_inicio=False):
    ja = next((s for s in SESSIONS.values() if s.kind == "gravado" and s.url == url and s.falas
               and s.state in ("concluída", "parada")), None)
    if ja:
        ja.log("Este vídeo já está transcrito. Use “Achar mais cortes” ou “Ver falas”.")
        return ja
    info = classify(url)
    if info["tipo"] == "arquivo":
        s = FileSession(url, mode, layout, info["titulo"], path=info["path"])
    elif info["tipo"] == "gravado":
        s = FileSession(url, mode, layout, info["titulo"])
    else:
        if desde_inicio and platform_of(url) == "youtube":
            s = FileSession(url, mode, layout, info.get("titulo", url) + " (completa)", live_from_start=True)
            s.start()
            return s
        s = LiveSession(url, mode, layout, info.get("titulo", url), direto=info["tipo"] == "sinal",
                        desde_inicio=desde_inicio and info["tipo"] != "sinal")
        if info.get("offline"):
            s.log("Canal offline agora. Vou vigiar e começar sozinho quando a live abrir.")
    s.start()
    return s


def start_from_file(path, mode, layout, titulo):
    s = FileSession(str(path), mode, layout, titulo, path=path)
    s.start()
    return s


def _video_baixado(s):
    """Vídeo que o próprio Clipador baixou ou recebeu (nunca um arquivo seu em outra pasta)."""
    p = getattr(s, "path", None)
    if p and Path(p).exists() and Path(p).resolve().parent == UPLOADS_DIR.resolve():
        return Path(p)
    return None


def remove_session(sid):
    s = SESSIONS.pop(sid, None)
    if s:
        s.stop()
        v = _video_baixado(s)
        usado = v and any(_video_baixado(o) == v for o in SESSIONS.values())

        def limpar():
            shutil.rmtree(s.dir, ignore_errors=True)
            if v and not usado:
                v.unlink(missing_ok=True)
        threading.Timer(15 if s.kind == "live" else 2, limpar).start()


def _falas_do_txt(p):
    out = []
    for linha in p.read_text(encoding="utf-8").splitlines():
        m = re.match(r"\[([\d:]+)\] (.*)", linha)
        if m:
            t = 0
            for x in m[1].split(":"):
                t = t * 60 + int(x)
            out.append([float(t), float(t), m[2]])
    for a, b in zip(out, out[1:]):
        a[1] = min(b[0], a[0] + 15)
    if out:
        out[-1][1] = out[-1][0] + 3
    return out


def restaurar():
    """Ao abrir, traz de volta as lives já transcritas cujo vídeo ainda está no computador."""
    cortes = store.all_clips()
    for d in sorted(SESSIONS_DIR.iterdir()):
        try:
            if not d.is_dir() or d.name in SESSIONS:
                continue
            arq, txt = d / "sessao.json", d / "transcricao.txt"
            if arq.exists():
                j = json.loads(arq.read_text(encoding="utf-8"))
            elif txt.exists():  # sessão de versão antiga: monta a partir da transcrição e dos cortes
                c = next((c for c in cortes if c.get("sessao") == d.name), None)
                vid = re.search(r"(?:v=|youtu\.be/|live/)([\w-]{11})", (c or {}).get("url", ""))
                v = UPLOADS_DIR / f"{vid[1]}.mp4" if vid else None
                if not (v and v.exists()):
                    continue
                j = {"url": c["url"], "titulo": c["live"], "modo": c["modo"], "layout": "auto", "video": str(v),
                     "criado": txt.stat().st_mtime, "falas": _falas_do_txt(txt),
                     "cortes": [x["id"] for x in cortes if x.get("sessao") == d.name]}
            else:
                continue
            v = Path(j.get("video") or "x")
            if not (v.is_file() and j.get("falas")):
                continue
            s = FileSession(j["url"], j["modo"], j.get("layout", "auto"), j["titulo"], path=v, sid=d.name)
            s.autor = j.get("autor", "")
            s.created, s.falas, s.clip_ids = j["criado"], j["falas"], j.get("cortes", [])
            s.transcribed_until = s.falas[-1][1]
            s.state = "concluída"
            s.stop_flag.clear()
            if not arq.exists():
                s.salvar()
        except Exception as e:
            print(f"[sessão {d.name}] não restaurei: {e}", flush=True)
