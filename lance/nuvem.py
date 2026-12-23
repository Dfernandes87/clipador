"""O que só existe no servidor: porta de entrada com login, envio em partes, pacote .zip e faxina do disco."""
import json
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
import zipfile
from pathlib import Path
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel

from . import contas, engine
from .config import DATA, UPLOADS_DIR, WEB, ffprobe_bin, load_settings

DOMINIO = os.environ.get("CLIPADOR_DOMINIO", "").strip().lower()
MAX_GB = float(os.environ.get("CLIPADOR_MAX_GB", "15"))
FOLGA = float(os.environ.get("CLIPADOR_FOLGA_GB", "8")) * 1024 ** 3  # espaço que sempre sobra no disco
PARTE = 8 * 1024 * 1024
PARTES_DIR, PACOTES_DIR = DATA / "envios", DATA / "pacotes"
EXTENSOES = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".ts", ".mts"}
SITES = ("youtube.com", "youtu.be", "twitch.tv", "kick.com")
LIVRES = {"/entrar", "/api/entrar", "/api/convite", "/api/convite/ver", "/saude"}
SO_ADMIN = ("/api/config", "/api/logo", "/api/pessoas", "/docs", "/redoc", "/openapi.json")
SO_NO_PC = {"/api/reiniciar", "/api/exportados/abrir", "/api/upload", "/api/exportar"}
rotas = APIRouter()


def ligar():
    if not DOMINIO:
        raise SystemExit("Defina CLIPADOR_DOMINIO (ex.: clipador.seusite.com.br).")
    for d in (PARTES_DIR, PACOTES_DIR):
        d.mkdir(parents=True, exist_ok=True)
    contas.preparar()
    threading.Thread(target=_faxina_sempre, daemon=True).start()


def _nao(msg, code):
    return JSONResponse({"detail": msg}, status_code=code)


async def porteiro(request: Request, call_next):
    cam = request.url.path
    if cam != "/saude" and (request.headers.get("host") or "").lower().split(":")[0] != DOMINIO:
        return _nao("Endereço não reconhecido.", 421)
    if request.method not in ("GET", "HEAD"):
        o = request.headers.get("origin")
        if not o or (urlparse(o).hostname or "") != DOMINIO:
            return _nao("Pedido recusado: veio de outro site.", 403)
    livre = cam in LIVRES or cam.startswith("/fonts/")
    p = None if livre else contas.quem(request.cookies.get(contas.COOKIE))
    if not livre:
        if not p:
            if cam == "/":
                return RedirectResponse("/entrar", 303)
            return _nao("Sua sessão terminou. Entre de novo.", 401)
        if cam in SO_NO_PC:
            return _nao("Isso só existe no Clipador do computador.", 404)
        if p["papel"] != "admin" and any(cam == a or cam.startswith(a + "/") for a in SO_ADMIN):
            return _nao("Só quem administra pode mexer aqui.", 403)
    request.state.pessoa = p
    ficha = contas.QUEM.set(p["id"] if p else "")
    try:
        r = await call_next(request)
    finally:
        contas.QUEM.reset(ficha)
    h = r.headers
    h["X-Content-Type-Options"] = "nosniff"
    h["Referrer-Policy"] = "no-referrer"
    h["X-Robots-Tag"] = "noindex"
    h["Content-Security-Policy"] = ("default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' "
                                    "'unsafe-inline'; img-src 'self' data: blob:; frame-ancestors 'none'; "
                                    "base-uri 'none'; form-action 'self'")
    h["Cache-Control"] = "private, max-age=86400" if cam.startswith("/media/") else "no-store"
    return r


def pode_apagar(dono):
    """Cada um apaga o que é seu; quem administra apaga tudo."""
    eu = contas.QUEM.get()
    if dono and dono == eu:
        return
    if not any(p["id"] == eu and p["papel"] == "admin" for p in contas.pessoas()):
        raise HTTPException(403, "Só quem criou ou quem administra pode apagar.")


def conferir_link(url):
    u = urlparse(url)
    h = (u.hostname or "").lower()
    if u.scheme != "https" or u.port or u.username or not any(h == s or h.endswith("." + s) for s in SITES):
        raise HTTPException(400, "Cole um link https do YouTube, Twitch ou Kick, ou envie o arquivo do vídeo.")
    if shutil.disk_usage(DATA).free < FOLGA:
        raise HTTPException(507, "O servidor está quase sem espaço. Remova lives antigas e tente de novo.")


# ---- entrada -----------------------------------------------------------------
class Entrada(BaseModel):
    email: str = ""
    senha: str = ""
    convite: str = ""


def _com_cookie(token):
    r = JSONResponse({"ok": True})
    r.set_cookie(contas.COOKIE, token, max_age=contas.DURA_SESSAO, httponly=True, secure=True, samesite="lax")
    return r


@rotas.get("/saude")
def saude():
    return {"ok": True}


@rotas.get("/entrar")
def tela():
    return FileResponse(WEB / "entrar.html")


@rotas.post("/api/entrar")
def entrar(e: Entrada, request: Request):
    try:
        return _com_cookie(contas.entrar(e.email, e.senha, request.client.host if request.client else "?"))
    except contas.Negado as x:
        raise HTTPException(401, str(x))


@rotas.post("/api/convite/ver")
def ver_convite(e: Entrada):
    p = contas.ver_convite(e.convite)
    if not p:
        raise HTTPException(404, "Este link venceu ou já foi usado. Peça um novo a quem administra.")
    return {"nome": p["nome"], "email": p["email"]}


@rotas.post("/api/convite")
def aceitar(e: Entrada):
    try:
        return _com_cookie(contas.aceitar(e.convite, e.senha))
    except contas.Negado as x:
        raise HTTPException(400, str(x))


@rotas.post("/api/sair")
def sair(request: Request):
    contas.sair(request.cookies.get(contas.COOKIE))
    r = JSONResponse({"ok": True})
    r.delete_cookie(contas.COOKIE)
    return r


# ---- pessoas (só admin; conferido no porteiro) ---------------------------------
class Pessoa(BaseModel):
    nome: str = ""
    email: str = ""
    papel: str = "equipe"


class Mudanca(BaseModel):
    ativa: bool | None = None
    papel: str | None = None


def _link(t):
    return {"link": f"https://{DOMINIO}/entrar#{t}"}


def _tenta(f, *a, **k):
    try:
        return f(*a, **k)
    except contas.Negado as x:
        raise HTTPException(400, str(x))


@rotas.get("/api/pessoas")
def listar():
    return contas.pessoas()


@rotas.post("/api/pessoas")
def convidar(p: Pessoa):
    return _link(_tenta(contas.convidar, p.nome, p.email, p.papel))


@rotas.post("/api/pessoas/{pid}/link")
def link(pid: str):
    return _link(_tenta(contas.novo_link, pid))


@rotas.post("/api/pessoas/{pid}")
def mudar(pid: str, m: Mudanca):
    _tenta(contas.mudar, pid, m.ativa, m.papel)
    return {"ok": True}


# ---- envio de vídeo em partes: se a internet cair, continua de onde parou ------
class Envio(BaseModel):
    nome: str
    tamanho: int
    modo: str = "podcast"
    layout: str = "auto"


def _envio(eid):
    if not re.fullmatch(r"[0-9a-f]{24}", eid):
        raise HTTPException(404)
    f = PARTES_DIR / f"{eid}.json"
    if not f.exists():
        raise HTTPException(404, "Envio não encontrado. Comece de novo.")
    j = json.loads(f.read_text(encoding="utf-8"))
    if j["dono"] != contas.QUEM.get():
        raise HTTPException(404, "Envio não encontrado. Comece de novo.")
    return j, f, PARTES_DIR / f"{eid}.parte"


@rotas.post("/api/envios")
def comecar(e: Envio):
    ext = Path(e.nome).suffix.lower()
    if ext not in EXTENSOES:
        raise HTTPException(400, "Envie um arquivo de vídeo (mp4, mov, mkv, webm, avi ou ts).")
    if not 0 < e.tamanho <= MAX_GB * 1024 ** 3:
        raise HTTPException(400, f"O vídeo precisa ter até {MAX_GB:.0f} GB.")
    prometido = 0
    for f in PARTES_DIR.glob("*.json"):
        p = f.with_suffix(".parte")
        prometido += json.loads(f.read_text(encoding="utf-8"))["tamanho"] - (p.stat().st_size if p.exists() else 0)
    if shutil.disk_usage(DATA).free - prometido < FOLGA + e.tamanho:
        raise HTTPException(507, "Não há espaço no servidor para esse vídeo. Remova lives antigas.")
    eid = secrets.token_hex(12)
    (PARTES_DIR / f"{eid}.parte").touch()
    (PARTES_DIR / f"{eid}.json").write_text(json.dumps(
        {"nome": Path(e.nome.replace("\\", "/")).stem[:120] or "Vídeo", "ext": ext, "tamanho": e.tamanho,
         "modo": e.modo, "layout": e.layout, "dono": contas.QUEM.get()}), encoding="utf-8")
    return {"id": eid, "parte": PARTE}


@rotas.get("/api/envios/{eid}")
def andamento(eid: str):
    return {"recebido": _envio(eid)[2].stat().st_size}


@rotas.put("/api/envios/{eid}")
async def receber(eid: str, pos: int, request: Request):
    j, _, parte = _envio(eid)
    dados = bytearray()
    async for b in request.stream():
        dados += b
        if len(dados) > PARTE:
            raise HTTPException(413, "Parte grande demais.")
    if parte.stat().st_size != pos:
        return JSONResponse({"recebido": parte.stat().st_size}, status_code=409)
    if pos + len(dados) > j["tamanho"]:
        raise HTTPException(400, "Chegou mais dado do que o esperado.")
    with parte.open("ab") as f:
        f.write(dados)
    return {"recebido": pos + len(dados)}


def _e_video(p):
    """Abre só formatos de vídeo comuns: um arquivo disfarçado não consegue apontar para outro lugar."""
    try:
        r = subprocess.run([ffprobe_bin(), "-v", "error", "-protocol_whitelist", "file", "-format_whitelist",
                            "mov,matroska,webm,mpegts,avi", "-select_streams", "v:0", "-show_entries",
                            "stream=codec_type:format=duration", "-of", "json", str(p)],
                           capture_output=True, timeout=60)
        j = json.loads(r.stdout or b"{}")
        return r.returncode == 0 and j.get("streams") and float(j["format"].get("duration", 0)) > 3
    except Exception:
        return False


@rotas.post("/api/envios/{eid}/fim")
def concluir(eid: str):
    j, f, parte = _envio(eid)
    if parte.stat().st_size != j["tamanho"]:
        raise HTTPException(409, "O envio ainda não terminou.")
    if not _e_video(parte):
        parte.unlink(missing_ok=True)
        f.unlink(missing_ok=True)
        raise HTTPException(400, "Não consegui ler esse vídeo. Exporte em MP4 e envie de novo.")
    dest = UPLOADS_DIR / f"{eid}{j['ext']}"
    parte.replace(dest)
    f.unlink(missing_ok=True)
    return engine.start_from_file(dest, j["modo"], j["layout"], j["nome"]).info()


# ---- pacote para baixar --------------------------------------------------------
def montar_zip(nome, itens):
    pid = secrets.token_hex(12)
    arq = PACOTES_DIR / f"{pid}.zip"
    precisa = sum(p.stat().st_size for _, p in itens if isinstance(p, Path))
    if shutil.disk_usage(DATA).free < precisa + 1024 ** 3:
        raise HTTPException(507, "Não há espaço no servidor para montar o pacote. Selecione menos cortes.")
    with zipfile.ZipFile(arq, "w", zipfile.ZIP_STORED) as z:
        for n, p in itens:
            z.write(p, n) if isinstance(p, Path) else z.writestr(n, p)
    return f"/api/pacotes/{pid}?nome={nome}"


@rotas.get("/api/pacotes/{pid}")
def baixar(pid: str, nome: str = "cortes"):
    arq = PACOTES_DIR / f"{pid}.zip"
    if not re.fullmatch(r"[0-9a-f]{24}", pid) or not arq.exists():
        raise HTTPException(404, "Esse pacote já foi baixado. Exporte de novo.")
    return FileResponse(arq, filename=re.sub(r"[^\w-]", "", nome)[:80] + ".zip", media_type="application/zip")


# ---- faxina ----------------------------------------------------------------------
def faxina(agora=None):
    """Apaga o vídeo original depois de alguns dias (os cortes ficam) e sobras de envio e de pacote."""
    agora = agora or time.time()
    dias = max(1, float(load_settings().get("guardar_videos_dias") or 7))
    em_uso = set()
    for s in list(engine.SESSIONS.values()):
        p = getattr(s, "path", None)
        parada = s.state in ("concluída", "parada", "erro")
        velha = agora - s.created > dias * 86400
        if parada and velha:
            engine.remove_session(s.id)
        elif p:
            em_uso.add(Path(p).resolve())
    for f in UPLOADS_DIR.iterdir():
        if f.is_file() and f.resolve() not in em_uso and agora - f.stat().st_mtime > dias * 86400:
            f.unlink(missing_ok=True)
    for d, horas in ((PARTES_DIR, 24), (PACOTES_DIR, 6)):
        for f in d.iterdir():
            par = f.with_suffix(".parte")
            if agora - max(f.stat().st_mtime, par.stat().st_mtime if par.exists() else 0) > horas * 3600:
                f.unlink(missing_ok=True)


def _faxina_sempre():
    while True:
        time.sleep(3600)
        try:
            faxina()
        except Exception as e:
            print(f"[faxina] {e}", flush=True)
