"""Configurações do Clipador. Tudo que é ajustável fica aqui e em data/settings.json."""
import json
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NUVEM = os.environ.get("CLIPADOR_NUVEM") == "1"  # servidor da equipe, com login
DATA = Path(os.environ.get("CLIPADOR_DADOS") or ROOT / "data")
SESSIONS_DIR = DATA / "sessoes"
CLIPS_DIR = DATA / "cortes"
UPLOADS_DIR = DATA / "uploads"
BRAND_DIR = DATA / "marca"
MODELS = Path(os.environ.get("CLIPADOR_MODELOS") or ROOT / "models")
FONTS = ROOT / "fonts"
WEB = Path(__file__).resolve().parent / "web"
SETTINGS_FILE = DATA / "settings.json"

for d in (DATA, SESSIONS_DIR, CLIPS_DIR, UPLOADS_DIR, BRAND_DIR):
    d.mkdir(parents=True, exist_ok=True)

# Modos de detecção: o que conta como "momento" em cada tipo de conteúdo.
MODES = {
    "live": {
        "label": "Live / streamer",
        "keywords": {
            r"k{4,}": 2.0, r"kkk": 1.0, r"\bkekw\b": 2.0, r"\blul\b": 1.0, r"omegalul": 2.0,
            r"\bclip(a|ar|ou)?\b": 3.0, r"clipa isso": 4.0, r"\?\?\?+": 1.0, r"!!!+": 1.0,
            r"\bmeu deus\b": 1.5, r"\bnossa\b": 1.0, r"\bpqp\b": 1.5, r"\bw+\b": 0.5,
            r"hahaha": 1.5, r"rsrs": 0.8, r"\beita\b": 1.2,
        },
        "weights": {"chat": 0.5, "audio": 0.3, "keywords": 0.2},
        "pre": 32, "post": 10,
    },
    "futebol": {
        "label": "Futebol",
        "keywords": {
            r"\bgo+l+\b": 4.0, r"go{2,}l": 5.0, r"gola[cç]o": 5.0, r"p[eê]nalt[iy]": 3.0,
            r"\bvar\b": 2.0, r"vermelho": 2.5, r"expuls": 2.5, r"\bdefes[aã]": 2.0,
            r"na trave": 3.0, r"\btrave\b": 2.0, r"\buh+\b": 1.5, r"impedi": 1.5,
            r"\bjuiz\b": 1.0, r"ladr[aã]o": 1.5, r"\bvamo+\b": 1.0, r"\bsport\b": 0.5,
            r"\bn[aá]utico\b": 0.5, r"santa cruz": 0.5, r"k{4,}": 1.0,
        },
        # No futebol o grito do narrador e da torcida pesa mais que o chat.
        "weights": {"chat": 0.35, "audio": 0.45, "keywords": 0.2},
        "pre": 28, "post": 14,
    },
    "podcast": {
        "label": "Podcast / entrevista",
        "keywords": {
            r"k{4,}": 2.0, r"kkk": 1.0, r"hahaha": 1.5, r"\bverdade\b": 1.0,
            r"\bcaramba\b": 1.0, r"\beita\b": 1.0, r"\bpol[eê]mic": 2.0, r"\bclip": 2.5,
            r"\bsurreal\b": 1.5, r"\bmeu deus\b": 1.5,
        },
        "weights": {"chat": 0.45, "audio": 0.35, "keywords": 0.2},
        "pre": 40, "post": 10,
    },
}

LAYOUTS = {
    "auto": "Automático",
    "seguir": "Seguir rosto",
    "camera_jogo": "Câmera + tela",
    "inteiro": "Vídeo inteiro",
}

DEFAULT_SETTINGS = {
    "duracao_corte": 45,          # segundos (alvo)
    "cooldown": 40,               # segundos mínimos entre cortes automáticos
    "sensibilidade": 1.0,         # >1 corta mais, <1 corta menos
    "legenda": True,
    "gancho": True,               # título no começo do corte
    "fonte_legenda": "Inter Black",
    "cor_destaque": "#FF6A1A",    # palavra falada em destaque
    "cor_texto": "#FFFFFF",
    "posicao_legenda": 0.68,      # altura da legenda (0 = topo, 1 = base)
    "maiusculas": True,
    "marca_ativa": True,
    "marca_posicao": "topo_direita",
    "whisper_modelo": "auto",     # auto | tiny | base | small | medium | large-v3
    "anthropic_api_key": "",      # opcional: títulos, gancho e legenda do post com IA
    "groq_api_key": "",           # opcional: transcrição rápida pela Groq (o áudio vai para lá)
    "guardar_videos_dias": 7,     # no servidor: apaga o vídeo original depois disso
    "manter_buffer_min": 20,      # minutos de live guardados em disco
    "max_cortes_por_video": 8,
    "ajustar_pontas": True,       # começa e termina o corte em fim de frase
    "suavizar_palavroes": False,  # p**** na legenda do vídeo (o áudio não muda)
    "glossario": "",              # "errado = certo", um por linha
    "pasta_exportar": "",         # vazio = data/exportados
}

_lock = threading.Lock()


def load_settings() -> dict:
    s = dict(DEFAULT_SETTINGS)
    if SETTINGS_FILE.exists():
        try:
            s.update(json.loads(SETTINGS_FILE.read_text(encoding="utf-8")))
        except Exception:
            pass
    if not s.get("anthropic_api_key"):
        s["anthropic_api_key"] = os.environ.get("ANTHROPIC_API_KEY", "")
    if not s.get("groq_api_key"):
        s["groq_api_key"] = os.environ.get("GROQ_API_KEY", "")
    return s


def save_settings(new: dict) -> dict:
    with _lock:
        s = load_settings()
        for k, v in new.items():
            if k in DEFAULT_SETTINGS:
                s[k] = v
        SETTINGS_FILE.write_text(json.dumps(s, ensure_ascii=False, indent=2), encoding="utf-8")
        if NUVEM:
            os.chmod(SETTINGS_FILE, 0o600)
        return s


def logo_path():
    for name in ("logo.png", "logo.webp"):
        p = BRAND_DIR / name
        if p.exists():
            return p
    return None


def _ff(name):
    found = shutil.which(name)
    if found:
        return found
    hint = ROOT / "ffmpeg-dir.txt"
    if hint.exists():
        cand = Path(hint.read_text(encoding="ascii", errors="ignore").strip()) / (name + ".exe")
        if cand.exists():
            return str(cand)
    return name


def ffmpeg_bin() -> str:
    return _ff("ffmpeg")


def ffprobe_bin() -> str:
    return _ff("ffprobe")


NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0  # esconde janelas de console no Windows

_encoder = None


def video_encoder() -> list:
    """Usa NVENC (placa NVIDIA) se existir; senão x264."""
    global _encoder
    if _encoder is None:
        try:
            r = subprocess.run(
                [ffmpeg_bin(), "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                 "color=black:s=256x256:d=0.2", "-c:v", "h264_nvenc", "-f", "null", "-"],
                capture_output=True, timeout=20, creationflags=NO_WINDOW)
            ok = r.returncode == 0
        except Exception:
            ok = False
        _encoder = (["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "21", "-b:v", "0"]
                    if ok else ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20"])
    return list(_encoder)
