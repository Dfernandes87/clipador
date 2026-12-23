"""Detecção de momentos: cruza explosão do chat, picos de áudio e palavras-chave."""
import math
import re
import threading

import numpy as np

from .config import MODES


def _robust_z(x, base, floor=1.0):
    if len(base) < 10:
        return 0.0
    med = float(np.median(base))
    mad = float(np.median(np.abs(base - med))) * 1.4826
    return (x - med) / max(mad, floor)


class Detector:
    """Linha do tempo em segundos. Recebe chat, áudio e devolve momentos."""

    BASELINE = 180  # segundos usados como "normal" da live
    CHAT_CHEIO = 20  # mensagens por minuto a partir das quais o chat vale por inteiro

    def __init__(self, mode="live", sensitivity=1.0, cooldown=40):
        self.mode = MODES.get(mode, MODES["live"])
        self.patterns = [(re.compile(p, re.I), w) for p, w in self.mode["keywords"].items()]
        self.sensitivity = max(0.3, float(sensitivity))
        self.cooldown = cooldown
        self.chat = np.zeros(0)
        self.kw = np.zeros(0)
        self.audio = np.full(0, np.nan)
        self.score = np.zeros(0)
        self.has_chat = False
        self.last_checked = 0
        self.scored_until = 0
        self.warmup = 0  # na live: primeiros segundos servem só para aprender o "normal"
        self.last_trigger = -1e9
        self.lock = threading.Lock()

    # ---- entrada ----------------------------------------------------------
    def _grow(self, n):
        if n > len(self.chat):
            extra = n - len(self.chat) + 600
            self.chat = np.concatenate([self.chat, np.zeros(extra)])
            self.kw = np.concatenate([self.kw, np.zeros(extra)])
            self.audio = np.concatenate([self.audio, np.full(extra, np.nan)])
            self.score = np.concatenate([self.score, np.zeros(extra)])

    def add_chat(self, t, text):
        i = int(t)
        if i < 0:
            return
        with self.lock:
            self._grow(i + 1)
            self.chat[i] += 1
            self.has_chat = True
            low = text.lower()
            self.kw[i] += sum(w for rx, w in self.patterns if rx.search(low))

    def add_audio(self, t0, levels_db, hop=0.5):
        with self.lock:
            for k, db in enumerate(levels_db):
                i = int(t0 + k * hop)
                if i < 0:
                    continue
                self._grow(i + 1)
                cur = self.audio[i]
                self.audio[i] = db if np.isnan(cur) else max(cur, db)

    # ---- pontuação ---------------------------------------------------------
    @property
    def threshold(self):
        return 2.3 / self.sensitivity

    def _score_at(self, i):
        w = self.mode["weights"]
        lo = max(0, i - self.BASELINE)
        # chat: mensagens nos últimos 5 s comparado com o normal
        chat5 = self.chat[max(0, i - 4): i + 1].sum()
        base_chat = np.convolve(self.chat[lo:i + 1], np.ones(5), "valid") if i - lo > 10 else np.zeros(0)
        chat_z = _robust_z(chat5, base_chat) if self.has_chat else 0.0
        if self.has_chat and chat5 >= 8 and len(base_chat) and np.median(base_chat) < 1:
            chat_z = max(chat_z, 3.0)  # chat parado que de repente explode
        # áudio: volume médio de 2 s contra o normal
        a = self.audio[max(0, i - 1): i + 1]
        a = a[~np.isnan(a)]
        base_a = self.audio[lo:i + 1]
        base_a = base_a[~np.isnan(base_a)]
        audio_z = _robust_z(float(a.mean()), base_a, floor=1.5) if len(a) else 0.0
        audio_z = min(audio_z, 6.0) if (len(a) and a.mean() > -45) else 0.0  # ignora "silêncio relativo"
        kw = min(self.kw[max(0, i - 6): i + 1].sum() / 4.0, 8.0)
        com = w["chat"] * max(0, min(chat_z, 8)) + w["audio"] * max(0, audio_z) + w["keywords"] * kw
        sem = (w["audio"] * max(0, audio_z) * 1.25 + w["keywords"] * kw) / (w["audio"] + w["keywords"])
        # o chat só pesa na medida em que existe: com poucas mensagens, quem decide é o som
        por_min = self.chat[lo:i + 1].sum() * 60 / max(60, i + 1 - lo)
        c = max(min(1.0, por_min / self.CHAT_CHEIO), min(1.0, chat5 / 8)) if self.has_chat else 0.0
        s = c * com + (1 - c) * sem
        return float(s), {"chat_z": round(chat_z, 2), "audio_z": round(audio_z, 2), "kw": round(kw, 2)}

    def nota(self, s):
        x = max(0.0, s - self.threshold)
        return int(max(55, min(99, 62 + 37 * (1 - math.exp(-x / 2.0)))))

    def evaluate(self, upto, final=False):
        """Analisa até o segundo `upto`. Retorna lista de momentos novos (dict)."""
        out = []
        look = 0 if final else 6
        with self.lock:
            upto = int(upto)
            self._grow(upto + 8)
            # recalcula os últimos segundos: chat e áudio podem ter chegado depois
            for i in range(max(0, self.scored_until - 8), upto):
                self.score[i], _ = self._score_at(i)
            self.scored_until = max(self.scored_until, upto)
            end = upto - look
            new_from = self.last_checked
            self.last_checked = max(self.last_checked, end)
            for i in range(new_from, self.last_checked):
                s = self.score[i]
                if i < self.warmup or s < self.threshold or i - self.last_trigger < self.cooldown:
                    continue
                win = self.score[max(0, i - 6): i + 7]
                if s < win.max():
                    continue
                # âncora: pico de áudio mais forte nos 15 s anteriores (chat reage atrasado)
                a = self.audio[max(0, i - 15): i + 1]
                anchor = i
                if len(a) and not np.all(np.isnan(a)):
                    anchor = max(0, i - 15) + int(np.nanargmax(a))
                _, parts = self._score_at(i)
                self.last_trigger = i
                out.append({"t": float(i), "anchor": float(anchor), "score": round(float(s), 2),
                            "nota": self.nota(s), "sinais": parts})
        return out

    def recent(self, now_t, window=60):
        i = int(now_t)
        with self.lock:
            if i <= 0 or len(self.chat) == 0:
                return {"chat_min": 0, "audio_db": None, "score": 0}
            lo = max(0, i - window)
            a = self.audio[max(0, i - 3): i + 1]
            a = a[~np.isnan(a)]
            return {
                "chat_min": int(self.chat[lo:i + 1].sum() * 60 / max(1, i + 1 - lo)),
                "audio_db": round(float(a.mean()), 1) if len(a) else None,
                "score": round(float(self.score[max(0, min(self.last_checked - 1, len(self.score) - 1))]), 2),
                "limiar": round(self.threshold, 2),
            }


def pick_top(det: Detector, total_seconds, max_n=8):
    """Para vídeos gravados: avalia tudo e devolve os melhores momentos."""
    det.cooldown = max(det.cooldown, 30)
    moments = det.evaluate(total_seconds, final=True)
    moments.sort(key=lambda m: m["score"], reverse=True)
    if not moments:  # nada passou do limiar: pega os maiores picos mesmo assim
        sc = det.score[: int(total_seconds)].copy()
        for _ in range(min(max_n, 3)):
            if len(sc) == 0 or sc.max() <= 0:
                break
            i = int(sc.argmax())
            moments.append({"t": float(i), "anchor": float(i), "score": round(float(sc[i]), 2),
                            "nota": 58, "sinais": {}})
            sc[max(0, i - 60): i + 60] = 0
    return sorted(moments[:max_n], key=lambda m: m["t"])
