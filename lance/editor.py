"""Editor automático: escolhe cortes pelo que está sendo FALADO, em tempo real.

Com chave da API do Claude, a IA lê a transcrição dos últimos minutos e escolhe os trechos.
Sem chave, usa regras de conteúdo (frases fortes, perguntas, exclamações, tema, volume).
"""
import json
import re
import threading
import urllib.request

from .util import fmt_time

STRONG = {
    r"\bnunca\b": 1.5, r"\bsempre\b": 0.8, r"\bprometo\b|\bpromessa\b": 2.5, r"\bgaranto\b": 2.0,
    r"\btorcedor|\btorcida\b": 2.0, r"\bacesso\b": 2.0, r"\bt[ií]tulo\b": 1.5, r"\bcampe[aã]o": 1.5,
    r"\bvergonha\b": 2.0, r"\babsurdo\b": 1.5, r"\bverdade\b": 1.0, r"\bsonho\b": 1.5,
    r"\bcobran[çc]a\b": 1.5, r"\bpress[aã]o\b": 1.2, r"\bobjetivo\b": 1.2, r"\bmeta\b": 1.0,
    r"\bvamos\b": 0.6, r"\bminha (vida|fam[ií]lia|hist[oó]ria)\b": 2.0, r"\bemo[çc][aã]o\b": 1.5,
    r"\bdiretoria\b": 0.8, r"\breforç": 1.2, r"\bcontrata": 1.0, r"\bt[aá]tic|\besquema\b": 1.0,
    r"\bgol\b|\bgola[çc]o\b": 2.0, r"\bp[eê]nalti\b": 1.5, r"\bkkk|\bhaha": 1.5, r"\bpol[eê]mic": 2.0,
    r"\bn[aã]o aceito\b|\bn[aã]o admito\b": 2.5, r"\bse(ja| for) preciso\b": 1.0,
}

PROMPT = """Você é editor de cortes para redes sociais (Reels/TikTok/Shorts) de um canal de futebol pernambucano.
Abaixo está a transcrição AO VIVO dos últimos minutos de: "{live}" (tipo: {modo}).
Cada linha tem [segundos] de início da frase.

{linhas}

Trechos já cortados (não repita nem sobreponha): {feitos}

Escolha de 0 a 2 trechos que funcionem SOZINHOS como corte vertical: uma resposta forte, frase de efeito,
promessa ao torcedor, opinião polêmica, revelação, momento engraçado ou emocionante. Ignore enrolação,
cumprimentos, leitura de patrocínio e perguntas longas de repórter. Se nada for bom, devolva lista vazia.
Regras: cada trecho com 20 a 75 segundos; começar no início de uma frase; terminar no fim de um pensamento
(nunca no meio da frase); só use tempos que existem acima; o fim precisa ser antes de {limite}.

Responda SOMENTE um JSON: {{"cortes": [{{"inicio": seg, "fim": seg, "titulo": "máx 60 caracteres",
"gancho": "2 a 5 palavras para a tela", "legenda_post": "máx 200 caracteres", "hashtags": ["#..."],
"nota": 0-100}}]}}"""


class ContentEditor:
    def __init__(self, session, mode_keywords, api_key="", interval=30):
        self.s = session
        self.lines = []          # (inicio, fim, texto)
        self.done = []           # (inicio, fim) já cortados
        self.api_key = api_key
        self.interval = interval
        self.next_check = 60.0   # espera ter ~1 min de fala antes do primeiro corte
        self.kw = [(re.compile(p, re.I), w) for p, w in {**STRONG, **mode_keywords}.items()]
        self.lock = threading.Lock()
        self.mode_label = "IA (Claude)" if api_key else "regras de conteúdo"

    def add(self, lines):
        with self.lock:
            self.lines.extend(lines)

    def _overlaps(self, a, b):
        return any(not (b <= x or a >= y) for x, y in self.done)

    def step(self, transcribed_until):
        if transcribed_until < self.next_check:
            return []
        self.next_check = transcribed_until + self.interval
        lo = max(0.0, transcribed_until - 300)
        with self.lock:
            win = [l for l in self.lines if l[0] >= lo]
        if len(win) < 4:
            return []
        limit = transcribed_until - 4
        cuts = []
        if self.api_key:
            try:
                cuts = self._ask_ai(win, limit)
            except Exception as e:
                self.s.log(f"Editor IA indisponível ({str(e)[:80]}); usando regras")
                cuts = []
        if not self.api_key:
            cuts = self._rules(win, limit)
        out = []
        for c in cuts:
            a, b = float(c["inicio"]), min(float(c["fim"]), limit)
            if b - a < 15 or self._overlaps(a, b):
                continue
            self.done.append((a, b))
            out.append({**c, "inicio": a, "fim": b})
        return out

    # ---- IA --------------------------------------------------------------
    def _ask_ai(self, win, limit):
        linhas = "\n".join(f"[{int(a)}] {t}" for a, _, t in win)
        feitos = ", ".join(f"{int(a)}-{int(b)}" for a, b in self.done[-10:]) or "nenhum"
        body = {"model": "claude-haiku-5-5", "max_tokens": 900,
                "messages": [{"role": "user", "content": PROMPT.format(
                    live=self.s.titulo[:150], modo=self.s.mode, linhas=linhas, feitos=feitos, limite=int(limit))}]}
        req = urllib.request.Request(
            "https://api.anthropic.com/v1/messages", data=json.dumps(body).encode(),
            headers={"x-api-key": self.api_key, "anthropic-version": "2023-06-01",
                     "content-type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            out = json.loads(r.read())
        txt = "".join(b.get("text", "") for b in out.get("content", []))
        data = json.loads(re.search(r"\{.*\}", txt, re.S).group(0))
        cuts = []
        for c in data.get("cortes", []):
            if int(c.get("nota", 0)) < 65:
                continue
            # encaixa nos limites das frases
            a = max([l[0] for l in win if l[0] <= float(c["inicio"]) + 1] or [win[0][0]])
            ends = [l[1] for l in win if l[1] >= float(c["fim"]) - 1 and l[1] <= limit]
            b = min(ends) if ends else float(c["fim"])
            cuts.append({**c, "inicio": a, "fim": b + 0.4})
        return cuts

    # ---- regras -------------------------------------------------------------
    def _score(self, text, t):
        low = text.lower()
        s = sum(w for rx, w in self.kw if rx.search(low))
        s += 0.8 * text.count("!") + 0.4 * text.count("?")
        s += min(len(text.split()), 30) / 30  # frase com conteúdo, não interjeição
        det = self.s.detector
        try:
            i = int(t)
            a = det.audio[max(0, i - 2): i + 6]
            import numpy as np
            a = a[~np.isnan(a)]
            base = det.audio[max(0, i - 180): i]
            base = base[~np.isnan(base)]
            if len(a) and len(base) > 20:
                s += max(0.0, (float(a.max()) - float(np.median(base))) / 4.0)
            s += min(3.0, float(det.chat[max(0, i): i + 15].sum()) / 5.0)
        except Exception:
            pass
        return s

    def _rules(self, win, limit, threshold=3.2):
        dur = float(self.s.settings.get("duracao_corte", 45))
        # pergunta de repórter, saudação e patrocínio perdem pontos, como no vídeo gravado
        scored = [(self._score(t, a) - 1.2 * sum(w for rx, w in FRACO if rx.search(t)), a, b, t)
                  for a, b, t in win if b <= limit]
        if not scored:
            return []
        best = max(scored, key=lambda x: x[0])
        if best[0] < threshold:
            return []
        _, a, b, t = best
        # começa 1–2 frases antes do pico (contexto) e termina no fim de uma frase
        starts = [l[0] for l in win if a - 15 <= l[0] <= a]
        start = min(starts) if starts else a
        ends = [l[1] for l in win if start + 20 <= l[1] <= min(limit, start + dur + 15)]
        end = min(ends, key=lambda e: abs(e - (start + dur))) if ends else min(limit, start + dur)
        nota = int(max(60, min(95, 55 + best[0] * 6)))
        titulo = t.strip()[:60].rstrip(" ,.;") + ("…" if len(t) > 60 else "")
        return [{"inicio": start, "fim": end + 0.4, "titulo": titulo, "gancho": None,
                 "legenda_post": titulo, "hashtags": [], "nota": nota}]


# fala de repórter, saudação e patrocínio não rendem corte
FRACO = [(re.compile(p, re.I), w) for p, w in {
    r"\bbom dia\b|\bboa (tarde|noite)\b": 3.0, r"\bbem[ -]+vind": 3.0, r"obrigad[oa] pel[ao]": 1.5,
    r"\b(queria|gostaria de|quero) (te |lhe |de )?(saber|perguntar|ouvir)": 3.5, r"\bminha pergunta\b": 3.0,
    r"\bo senhor\b|\bprofessor\b": 1.5, r"\b(da|do) (r[aá]dio|canal|tv|globo|folha|jornal|portal)\b": 2.5,
    r"\bcomo ([eé] que )?(voc[eê]s?|o senhor)\b": 2.5, r"\bme chamo\b|\bmeu nome [eé]\b|\baqui (é|do canal)\b": 2.5,
    r"\binscrev|\bdeixa? o like\b|\bativa o sininho\b|\blink na\b|\bpatroc[ií]n": 3.0,
}.items()]


def melhores(session, lines, n=8, evitar=(), alvo=None):
    """Vídeo gravado: lê a transcrição inteira e devolve os n melhores trechos, sem sobreposição."""
    from .fala import termina_frase
    ed = getattr(session, "editor", None) or ContentEditor(
        session, MODES_KW(session.mode), session.settings.get("anthropic_api_key", ""))
    alvo = float(alvo or session.settings.get("duracao_corte", 45))
    lines = [l for l in lines if l[2].strip()]
    ocupados = [tuple(x) for x in evitar]

    def livre(a, b):
        return all(b <= x + 1 or a >= y - 1 for x, y in ocupados)
    if ed.api_key:
        cuts, t = [], 0.0
        fim_total = lines[-1][1] if lines else 0
        while t < fim_total and not session.stop_flag.is_set():
            win = [l for l in lines if t <= l[0] < t + 420]
            if len(win) >= 4:
                ed.done = list(ocupados)
                try:
                    cuts += ed._ask_ai(win, win[-1][1] + 1)
                except Exception as e:
                    session.log(f"IA indisponível neste trecho ({str(e)[:80]})")
            t += 400
        out = []
        for c in sorted(cuts, key=lambda c: -int(c.get("nota", 0))):
            a, b = float(c["inicio"]), float(c["fim"])
            if len(out) < n and 15 <= b - a <= 100 and livre(a, b):
                ocupados.append((a, b))
                out.append(c)
        if out:
            return sorted(out, key=lambda c: c["inicio"])
    forte = [min(6.0, ed._score(t, a)) for a, _, t in lines]
    fraco = [sum(w for rx, w in FRACO if rx.search(t)) for _, _, t in lines]
    cand = []
    for i in range(len(lines)):
        if i and not termina_frase(lines[i - 1][2]) and lines[i][0] - lines[i - 1][1] < 1.2:
            continue  # começaria no meio de uma frase
        if fraco[i] >= 2.5 or len(lines[i][2].split()) < 3:
            continue
        for j in range(i, len(lines)):
            d = lines[j][1] - lines[i][0]
            if d > alvo + 25:
                break
            if d < 18 or not termina_frase(lines[j][2]):
                continue
            top = sorted(forte[i:j + 1], reverse=True)[:4]
            s = sum(top) + 0.5 * forte[i] - 1.2 * sum(fraco[i:j + 1]) - abs(d - alvo) / 12
            if lines[i][2].strip()[:1].islower():
                s -= 2.5  # começo sem maiúscula costuma ser frase cortada
            if lines[j][2].strip().endswith("?"):
                s -= 3  # termina em pergunta: a resposta ficou de fora
            cand.append((s, lines[i][0], lines[j][1]))
    cand.sort(reverse=True)
    out = []
    for s, a, b in cand:
        if len(out) >= n:
            break
        if livre(a, b):
            ocupados.append((a, b))
            out.append({"inicio": max(0, a - 0.15), "fim": b + 0.35, "_s": s})
    if out:
        hi, lo = out[0]["_s"], out[-1]["_s"]
        for c in out:
            c["nota"] = int(round(72 + 22 * (c.pop("_s") - lo) / max(0.01, hi - lo)))
    return sorted(out, key=lambda c: c["inicio"])


def MODES_KW(mode):
    from .config import MODES
    return MODES.get(mode, MODES["live"])["keywords"]


def describe(cut):
    return f"{fmt_time(cut['inicio'])}–{fmt_time(cut['fim'])} “{(cut.get('titulo') or '')[:50]}”"
