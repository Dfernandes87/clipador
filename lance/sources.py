"""Descobre o que é o link: live, vídeo gravado, arquivo local ou sinal SRT/RTMP."""
import sys
from pathlib import Path
from urllib.parse import urlparse

from .config import UPLOADS_DIR

DIRECT_SCHEMES = ("srt", "rtmp", "rtmps", "rtsp", "udp", "tcp")


def classify(url: str) -> dict:
    url = url.strip()
    p = Path(url)
    if p.exists():
        return {"tipo": "arquivo", "path": str(p), "titulo": p.stem}
    scheme = urlparse(url).scheme.lower()
    if scheme in DIRECT_SCHEMES:
        return {"tipo": "sinal", "titulo": url}
    try:
        import yt_dlp
        with yt_dlp.YoutubeDL({"quiet": True, "skip_download": True, "noplaylist": True,
                               "extract_flat": False, "no_warnings": True}) as ydl:
            info = ydl.extract_info(url, download=False, process=False)
        if info.get("_type") in ("playlist", "url", "url_transparent"):
            ents = list(info.get("entries") or [])
            info = ents[0] if ents and isinstance(ents[0], dict) else info
        live = bool(info.get("is_live")) or info.get("live_status") in ("is_live", "is_upcoming")
        return {"tipo": "live" if live else "gravado", "titulo": info.get("title") or url,
                "duracao": info.get("duration"), "live_status": info.get("live_status")}
    except Exception as e:
        msg = str(e).lower()
        # canal da Twitch/Kick offline: vigiar até começar
        if any(k in msg for k in ("not currently live", "offline", "is not live", "no video formats")):
            return {"tipo": "live", "titulo": url, "offline": True}
        return {"tipo": "live", "titulo": url, "aviso": str(e)[:200]}


def download_vod(url: str, progress=None, live_from_start=False) -> Path:
    import yt_dlp

    def hook(d):
        if progress and d.get("status") == "downloading":
            tot = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            if tot:
                progress(d.get("downloaded_bytes", 0) / tot)

    opts = {
        "quiet": True, "no_warnings": True, "noplaylist": True,
        "format": "bv*[height<=1080]+ba/b[height<=1080]/b",
        "merge_output_format": "mp4",
        "outtmpl": str(UPLOADS_DIR / "%(id)s.%(ext)s"),
        "progress_hooks": [hook],
    }
    if live_from_start:
        # baixa a live inteira desde o começo; termina quando a transmissão acabar
        opts.update({"live_from_start": True, "concurrent_fragment_downloads": 4,
                     "outtmpl": str(UPLOADS_DIR / "%(id)s_completa.%(ext)s")})
    with yt_dlp.YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=True)
        path = Path(ydl.prepare_filename(info))
    if not path.exists():
        path = path.with_suffix(".mp4")
    return path


def streamlink_cmd(url: str, from_start=False) -> list:
    extra = ["--hls-live-restart"] if from_start else []
    return [sys.executable, "-m", "streamlink", "--stdout", "--loglevel", "warning", *extra,
            "--hls-live-edge", "3", "--retry-open", "3",
            url, "1080p60,1080p,720p60,720p,best"]
