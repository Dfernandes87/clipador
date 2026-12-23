import json
import subprocess
import time

import numpy as np

from .config import NO_WINDOW, ffmpeg_bin, ffprobe_bin


def run(cmd, timeout=None, cwd=None):
    r = subprocess.run(cmd, capture_output=True, timeout=timeout, cwd=cwd, creationflags=NO_WINDOW)
    if r.returncode != 0:
        tail = r.stderr.decode("utf-8", "replace")[-1500:]
        raise RuntimeError(f"Comando falhou ({cmd[0]}): {tail}")
    return r


def probe(path) -> dict:
    r = run([ffprobe_bin(), "-v", "error", "-print_format", "json", "-show_format",
             "-show_streams", str(path)], timeout=60)
    return json.loads(r.stdout)


def duration(path) -> float:
    try:
        return float(probe(path)["format"]["duration"])
    except Exception:
        return 0.0


def video_size(path):
    for s in probe(path).get("streams", []):
        if s.get("codec_type") == "video":
            return int(s["width"]), int(s["height"])
    return 0, 0


def audio_levels(path, start=0.0, dur=None, hop=0.5) -> np.ndarray:
    """Volume (dBFS) a cada `hop` segundos."""
    cmd = [ffmpeg_bin(), "-v", "error"]
    if start:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", str(path)]
    if dur:
        cmd += ["-t", f"{dur:.3f}"]
    cmd += ["-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "-"]
    r = subprocess.run(cmd, capture_output=True, creationflags=NO_WINDOW)
    pcm = np.frombuffer(r.stdout, dtype=np.int16).astype(np.float32) / 32768.0
    n = int(16000 * hop)
    if len(pcm) < n:
        return np.zeros(0)
    k = len(pcm) // n
    frames = pcm[: k * n].reshape(k, n)
    rms = np.sqrt((frames ** 2).mean(axis=1) + 1e-10)
    return 20 * np.log10(rms + 1e-10)


def fmt_time(s: float) -> str:
    s = int(max(0, s))
    h, m, sec = s // 3600, (s % 3600) // 60, s % 60
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def now() -> float:
    return time.time()
