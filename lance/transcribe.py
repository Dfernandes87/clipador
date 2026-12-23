"""Transcrição em português com tempo de cada palavra (faster-whisper)."""
import importlib
import os
import threading

from .config import load_settings

_model = None
_desc = ""
_lock = threading.Lock()


def _cuda_dlls():
    """No Windows, aponta as DLLs CUDA instaladas pelo pip (nvidia-cublas/cudnn)."""
    if os.name != "nt":
        return
    for mod in ("nvidia.cublas", "nvidia.cudnn", "nvidia.cuda_runtime"):
        try:
            m = importlib.import_module(mod)
            for base in getattr(m, "__path__", []):
                b = os.path.join(base, "bin")
                if os.path.isdir(b):
                    os.add_dll_directory(b)
                    os.environ["PATH"] = b + os.pathsep + os.environ.get("PATH", "")
        except Exception:
            pass


def _load(force_cpu=False):
    global _model, _desc
    _cuda_dlls()
    from faster_whisper import WhisperModel
    pref = load_settings().get("whisper_modelo", "auto")
    if pref == "auto":
        tries = [("medium", "cuda", "float16"), ("small", "cpu", "int8")]
    else:
        tries = [(pref, "cuda", "float16"), (pref, "cpu", "int8")]
    if force_cpu:
        tries = [t for t in tries if t[1] == "cpu"]
    last = None
    for name, dev, ct in tries:
        try:
            _model = WhisperModel(name, device=dev, compute_type=ct)
            _desc = f"{name} ({'placa de vídeo' if dev == 'cuda' else 'processador'})"
            print(f"[whisper] modelo {_desc} carregado", flush=True)
            return
        except Exception as e:
            last = e
    raise RuntimeError(f"Whisper indisponível: {last}")


def _load_wav(wav_path):
    """Lê o WAV 16 kHz mono (gerado pelo ffmpeg) direto, sem passar pelo PyAV."""
    import wave

    import numpy as np
    with wave.open(str(wav_path), "rb") as w:
        n, ch, rate = w.getnframes(), w.getnchannels(), w.getframerate()
        pcm = np.frombuffer(w.readframes(n), dtype=np.int16).astype(np.float32) / 32768.0
    if ch > 1:
        pcm = pcm.reshape(-1, ch).mean(axis=1)
    if rate != 16000:
        idx = np.linspace(0, len(pcm) - 1, int(len(pcm) * 16000 / rate))
        pcm = np.interp(idx, np.arange(len(pcm)), pcm).astype(np.float32)
    return pcm


def _run(wav_path):
    from .fala import nomes
    extra = {}
    dicas = nomes(load_settings().get("glossario"))[:40]
    if dicas:
        extra["hotwords"] = ", ".join(dicas)
    args = dict(language="pt", word_timestamps=True, vad_filter=True, beam_size=5,
                condition_on_previous_text=False)
    pcm = _load_wav(wav_path)
    try:
        segs, _ = _model.transcribe(pcm, **args, **extra)
    except TypeError:  # faster-whisper antigo, sem "hotwords"
        segs, _ = _model.transcribe(pcm, **args)
    words, text = [], []
    for s in segs:
        text.append(s.text.strip())
        for w in (s.words or []):
            if w.word.strip():
                words.append((float(w.start), float(w.end), w.word.strip()))
    return " ".join(text).strip(), words


_GROQ = "https://api.groq.com/openai/v1/audio/transcriptions"
_sem_groq_ate = 0.0


def _pontuar(palavras, segmentos):
    """A API devolve as palavras sem pontuação; o texto dos segmentos tem. Junta os dois (o corte depende do ponto)."""
    import difflib
    import re

    def limpa(t):
        return re.sub(r"[^\w]", "", t.lower())
    escrita = [t for s in segmentos for t in (s.get("text") or "").split()]
    out = [str(w["word"]).strip() for w in palavras]
    sm = difflib.SequenceMatcher(None, [limpa(t) for t in out], [limpa(t) for t in escrita], autojunk=False)
    for a, b, n in sm.get_matching_blocks():
        out[a:a + n] = escrita[b:b + n]
    return [(float(w["start"]), max(float(w["end"]), float(w["start"])), t) for w, t in zip(palavras, out) if t]


def _groq(wav_path, chave):
    import json
    import time
    import urllib.error
    import urllib.request
    import uuid
    from .fala import nomes
    campos = [("model", "whisper-large-v3"), ("language", "pt"), ("response_format", "verbose_json"),
              ("temperature", "0"), ("timestamp_granularities[]", "word"), ("timestamp_granularities[]", "segment")]
    dicas = ", ".join(nomes(load_settings().get("glossario"))[:40])[:500]
    if dicas:
        campos.append(("prompt", dicas))
    lim = uuid.uuid4().hex
    corpo = b"".join(f'--{lim}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
                     for k, v in campos)
    with open(wav_path, "rb") as f:
        corpo += (f'--{lim}\r\nContent-Disposition: form-data; name="file"; filename="audio.wav"\r\n'
                  f"Content-Type: audio/wav\r\n\r\n").encode() + f.read() + f"\r\n--{lim}--\r\n".encode()
    for tentativa in range(3):
        req = urllib.request.Request(_GROQ, data=corpo, headers={
            "Authorization": f"Bearer {chave}", "Content-Type": f"multipart/form-data; boundary={lim}",
            "User-Agent": "Clipador/2"})
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                j = json.loads(r.read())
            break
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503) or tentativa == 2:
                raise RuntimeError(f"Groq respondeu {e.code}") from None
            try:
                espera = float(e.headers.get("retry-after") or 5)
            except ValueError:
                espera = 5
            time.sleep(min(60, espera))
    return (j.get("text") or "").strip(), _pontuar(j.get("words") or [], j.get("segments") or [])


def transcribe(wav_path):
    """Retorna (texto, [(inicio, fim, palavra), ...])."""
    global _desc, _sem_groq_ate
    import time
    chave = load_settings().get("groq_api_key")
    if chave and time.time() > _sem_groq_ate:
        try:
            r = _groq(wav_path, chave)
            _desc = "large-v3 (Groq)"
            return r
        except Exception as e:
            _sem_groq_ate = time.time() + 300
            print(f"[whisper] {e}; usando o modelo do próprio servidor por 5 minutos", flush=True)
    with _lock:
        if _model is None:
            _load()
        try:
            return _run(wav_path)
        except Exception as e:
            msg = str(e).lower()
            if any(k in msg for k in ("cuda", "cublas", "cudnn", "dll")):
                # placa de vídeo sem as bibliotecas CUDA: usa o processador
                _load(force_cpu=True)
                return _run(wav_path)
            raise


def model_desc():
    return _desc or "carrega no primeiro corte"
