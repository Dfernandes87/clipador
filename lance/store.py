"""Lista de cortes salva em disco (data/cortes/index.json)."""
import json
import shutil
import threading
import time
import uuid

from .config import CLIPS_DIR

_INDEX = CLIPS_DIR / "index.json"
_lock = threading.Lock()
_clips = {}


def _load():
    global _clips
    for arq in (_INDEX, _INDEX.with_suffix(".bak")):
        if not arq.exists():
            continue
        try:
            _clips = {c["id"]: c for c in json.loads(arq.read_text(encoding="utf-8"))}
            if arq is _INDEX:
                shutil.copy2(_INDEX, _INDEX.with_suffix(".bak"))
            break
        except Exception as e:
            print(f"[cortes] {arq.name} ilegível ({e}); tentando a cópia de segurança", flush=True)
            shutil.copy2(arq, arq.with_name(f"{arq.stem}-corrompido-{int(time.time())}{arq.suffix}"))
    for c in _clips.values():
        c.pop("refazendo_capa", None)
    for c in _clips.values():  # cortes que estavam renderizando quando o app fechou
        if c.get("estado") in ("na fila", "renderizando", "transcrevendo"):
            c["estado"] = "erro"
            c["erro"] = "O app foi fechado durante o render. Use 'Refazer'."


def _save():
    tmp = _INDEX.with_suffix(".tmp")
    tmp.write_text(json.dumps(list(_clips.values()), ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(_INDEX)


def new_clip(**fields) -> dict:
    cid = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
    (CLIPS_DIR / cid).mkdir(parents=True, exist_ok=True)
    c = {"id": cid, "criado": time.time(), "estado": "na fila", "titulo": "", "nota": 0,
         "feedback": None, **fields}
    with _lock:
        _clips[cid] = c
        _save()
    return c


def update(cid, **fields):
    with _lock:
        if cid in _clips:
            _clips[cid].update(fields)
            _save()
            return dict(_clips[cid])


def get(cid):
    with _lock:
        c = _clips.get(cid)
        return dict(c) if c else None


def all_clips():
    with _lock:
        return sorted((dict(c) for c in _clips.values()), key=lambda c: c["criado"], reverse=True)


def delete(cid):
    with _lock:
        _clips.pop(cid, None)
        _save()
    shutil.rmtree(CLIPS_DIR / cid, ignore_errors=True)


def clip_dir(cid):
    return CLIPS_DIR / cid


_load()
