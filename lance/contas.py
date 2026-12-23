"""Contas da equipe (só no servidor): convites, senhas e sessões. Nada disso roda no Clipador do computador.

Linha de comando:  python -m lance.contas convite "Nome" email [admin]
"""
import contextvars
import hashlib
import hmac
import os
import re
import secrets
import sqlite3
import sys
import threading
import time

from .config import DATA

BANCO = DATA / "contas.db"
COOKIE = "clipador"
DURA_SESSAO = 30 * 86400
DURA_CONVITE = 3 * 86400
QUEM = contextvars.ContextVar("quem", default="")  # id de quem fez o pedido
_lock = threading.Lock()
_falhas = {}
_N = dict(n=2 ** 15, r=8, p=1, maxmem=64 * 1024 * 1024)


class Negado(Exception):
    pass


def _db():
    db = sqlite3.connect(BANCO, timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


def preparar():
    with _db() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS pessoas(id TEXT PRIMARY KEY, nome TEXT NOT NULL, email TEXT UNIQUE NOT NULL,
            papel TEXT NOT NULL, senha TEXT, ativa INTEGER NOT NULL DEFAULT 1, criada REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS sessoes(token TEXT PRIMARY KEY, pessoa TEXT NOT NULL, expira REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS convites(token TEXT PRIMARY KEY, pessoa TEXT NOT NULL, expira REAL NOT NULL);
        """)
    os.chmod(BANCO, 0o600)


def _h(token):
    return hashlib.sha256(token.encode()).hexdigest()


def _senha(s, sal=None):
    sal = sal or secrets.token_bytes(16)
    return sal.hex() + ":" + hashlib.scrypt(s.encode(), salt=sal, **_N).hex()


def _confere(s, guardada):
    sal = bytes.fromhex(guardada.split(":")[0])
    return hmac.compare_digest(_senha(s, sal), guardada)


_FALSA = _senha(secrets.token_hex(8))


def _publica(p):
    return {"id": p["id"], "nome": p["nome"], "email": p["email"], "papel": p["papel"],
            "ativa": bool(p["ativa"]), "entrou": bool(p["senha"])}


def pessoas():
    with _db() as db:
        return [_publica(p) for p in db.execute("SELECT * FROM pessoas ORDER BY nome COLLATE NOCASE")]


def nomes():
    return {p["id"]: p["nome"] for p in pessoas()}


def convidar(nome, email, papel="equipe"):
    """Cria a pessoa (ou renova o convite dela) e devolve o código do link. Ninguém mais fica sabendo a senha."""
    nome, email = " ".join((nome or "").split())[:60], (email or "").strip().lower()
    if not nome or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise Negado("Preencha o nome e um e-mail válido.")
    papel = "admin" if papel == "admin" else "equipe"
    with _lock, _db() as db:
        if db.execute("SELECT 1 FROM pessoas WHERE email=?", (email,)).fetchone():
            raise Negado("Esse e-mail já está na equipe. Use “Novo link” ao lado do nome.")
        pid = secrets.token_hex(6)
        db.execute("INSERT INTO pessoas VALUES(?,?,?,?,NULL,1,?)", (pid, nome, email, papel, time.time()))
        return _novo_convite(db, pid)


def _novo_convite(db, pid):
    t = secrets.token_urlsafe(32)
    db.execute("DELETE FROM convites WHERE pessoa=?", (pid,))
    db.execute("INSERT INTO convites VALUES(?,?,?)", (_h(t), pid, time.time() + DURA_CONVITE))
    return t


def novo_link(pid):
    with _lock, _db() as db:
        if not db.execute("SELECT 1 FROM pessoas WHERE id=? AND ativa=1", (pid,)).fetchone():
            raise Negado("Pessoa não encontrada ou sem acesso.")
        return _novo_convite(db, pid)


def ver_convite(token):
    with _db() as db:
        p = db.execute("SELECT p.* FROM convites c JOIN pessoas p ON p.id=c.pessoa WHERE c.token=? AND c.expira>?"
                       " AND p.ativa=1", (_h(token or ""), time.time())).fetchone()
    return _publica(p) if p else None


def aceitar(token, senha):
    if len(senha or "") < 10 or len(senha) > 200:
        raise Negado("A senha precisa ter pelo menos 10 caracteres.")
    guardada = _senha(senha)
    with _lock, _db() as db:
        c = db.execute("SELECT c.pessoa FROM convites c JOIN pessoas p ON p.id=c.pessoa WHERE c.token=? AND"
                       " c.expira>? AND p.ativa=1", (_h(token or ""), time.time())).fetchone()
        if not c:
            raise Negado("Este link venceu ou já foi usado. Peça um novo a quem administra.")
        db.execute("UPDATE pessoas SET senha=? WHERE id=?", (guardada, c["pessoa"]))
        db.execute("DELETE FROM convites WHERE pessoa=?", (c["pessoa"],))
        db.execute("DELETE FROM sessoes WHERE pessoa=?", (c["pessoa"],))  # senha nova derruba acessos antigos
        return _abrir(db, c["pessoa"])


def _abrir(db, pid):
    t = secrets.token_urlsafe(32)
    db.execute("DELETE FROM sessoes WHERE expira<?", (time.time(),))
    db.execute("INSERT INTO sessoes VALUES(?,?,?)", (_h(t), pid, time.time() + DURA_SESSAO))
    return t


def _barrar(chave, limite):
    agora = time.time()
    _falhas[chave] = [t for t in _falhas.get(chave, []) if agora - t < 900]
    if len(_falhas[chave]) >= limite:
        raise Negado("Muitas tentativas. Espere 15 minutos e tente de novo.")


def entrar(email, senha, ip):
    email = (email or "").strip().lower()[:200]
    chaves = [(f"e:{email}:{ip}", 6), (f"i:{ip}", 30)]
    with _lock:
        if len(_falhas) > 5000:
            _falhas.clear()
        for k, lim in chaves:
            _barrar(k, lim)
        for k, _ in chaves:  # conta antes de conferir: pedidos simultâneos não furam o limite
            _falhas[k].append(time.time())
    with _db() as db:
        p = db.execute("SELECT * FROM pessoas WHERE email=?", (email,)).fetchone()
    certo = _confere((senha or "")[:200], (p and p["senha"]) or _FALSA)
    if not (p and p["senha"] and p["ativa"] and certo):
        raise Negado("E-mail ou senha incorretos.")
    with _lock, _db() as db:
        _falhas.pop(chaves[0][0], None)
        return _abrir(db, p["id"])


def quem(token):
    if not token:
        return None
    with _db() as db:
        p = db.execute("SELECT p.* FROM sessoes s JOIN pessoas p ON p.id=s.pessoa WHERE s.token=? AND s.expira>?"
                       " AND p.ativa=1", (_h(token), time.time())).fetchone()
    return _publica(p) if p else None


def sair(token):
    with _lock, _db() as db:
        db.execute("DELETE FROM sessoes WHERE token=?", (_h(token or ""),))


def mudar(pid, ativa=None, papel=None):
    with _lock, _db() as db:
        p = db.execute("SELECT * FROM pessoas WHERE id=?", (pid,)).fetchone()
        if not p:
            raise Negado("Pessoa não encontrada.")
        a = p["ativa"] if ativa is None else int(bool(ativa))
        pp = papel if papel in ("admin", "equipe") else p["papel"]
        if p["papel"] == "admin" and p["ativa"] and not (a and pp == "admin"):
            outros = db.execute("SELECT COUNT(*) FROM pessoas WHERE papel='admin' AND ativa=1 AND senha IS NOT NULL"
                                " AND id<>?", (pid,)).fetchone()[0]
            if not outros:
                raise Negado("Precisa sobrar pelo menos um administrador.")
        db.execute("UPDATE pessoas SET ativa=?, papel=? WHERE id=?", (a, pp, pid))
        if not a:
            db.execute("DELETE FROM sessoes WHERE pessoa=?", (pid,))
            db.execute("DELETE FROM convites WHERE pessoa=?", (pid,))


def _cli(a):
    preparar()
    if len(a) >= 3 and a[0] == "convite":
        try:
            t = convidar(a[1], a[2], a[3] if len(a) > 3 else "equipe")
        except Negado:
            p = next((p for p in pessoas() if p["email"] == a[2].strip().lower()), None)
            if not p:
                raise
            t = novo_link(p["id"])
        dom = os.environ.get("CLIPADOR_DOMINIO", "localhost")
        print(f"\nAbra este link para criar a senha (vale 3 dias, uma vez só):\n\n  https://{dom}/entrar#{t}\n")
    elif a == ["tem-admin"]:
        sys.exit(0 if any(p["papel"] == "admin" and p["ativa"] and p["entrou"] for p in pessoas()) else 1)
    else:
        print(__doc__)


if __name__ == "__main__":
    _cli(sys.argv[1:])
