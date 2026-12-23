"""Título, frase da capa, gancho e legenda do Reels. Usa a API do Claude se houver chave; senão, regras."""
import functools
import json
import re
import urllib.parse
import urllib.request

PROMPT = """Você é o redator de Reels de um canal de Pernambuco. Escreve como gente: direto, com personalidade,
sem clichê de agência, sem "imperdível", sem "confira", sem caixa alta e no máximo 1 emoji.
Abaixo está a transcrição automática de um corte de {dur:.0f} segundos de: "{live}" (canal: {canal}; tipo: {modo}).

TRANSCRIÇÃO (pode ter erro de reconhecimento; por exemplo, "esporte" no lugar do clube "Sport"):
{texto}

Regras de verdade: use só o que foi dito. Não invente nome, número, placar nem contexto. Se não der para saber
quem fala, não diga o nome. Não ponha entre aspas frase que a pessoa não disse.

Responda SOMENTE um JSON com:
- "titulo": título específico (máx 60 caracteres), sem hashtag
- "capa_texto": frase da capa, 2 a 5 palavras, que se entenda sozinha e abra curiosidade; não repita o título
- "chapeu": linha pequena acima da frase da capa, até 24 caracteres: nome de quem fala (se souber) ou o programa
- "palavra_fundo": 1 palavra curta (até 8 letras) para o fundo da capa: clube, tema ou programa
- "gancho": 2 a 5 palavras para os 3 primeiros segundos do vídeo
- "legenda_post": legenda do Reels. 1ª linha com até 110 caracteres que faça a pessoa abrir o "mais"; linha em
  branco; 1 ou 2 parágrafos curtos com o contexto do que foi dito; linha em branco; 1 pergunta específica que
  puxe comentário. Total entre 250 e 600 caracteres
- "hashtags": 3 a 5 hashtags relevantes
- "nota_conteudo": de 0 a 100, o quanto esse trecho se sustenta sozinho"""

CLUBS = {
    "sport": (r"\bsport\b|sport ?recife|\brubro-?negr|ilha do retiro", "SPORT", ["#SportRecife", "#Sport"]),
    "santa": (r"santa ?cruz|\btorcida coral\b|\barruda\b", "SANTA", ["#SantaCruz", "#SantaCruzFC"]),
    "nautico": (r"n[aá]utico|\btimbu\b|\baflitos\b", "NÁUTICO", ["#Nautico", "#Timbu"]),
}


@functools.lru_cache(maxsize=64)
def channel_of(url):
    """Nome do canal do YouTube (ajuda a saber de que clube é a coletiva)."""
    if not re.search(r"youtu\.?be", url or ""):
        return ""
    try:
        q = "https://www.youtube.com/oembed?format=json&url=" + urllib.parse.quote(url, safe="")
        with urllib.request.urlopen(q, timeout=8) as r:
            return json.loads(r.read()).get("author_name", "")
    except Exception:
        return ""


def detect_club(live="", canal="", texto=""):
    """Título e canal mandam; a fala só decide quando cita um clube só."""
    for src in (live, canal):
        hits = [k for k, (rx, _, _) in CLUBS.items() if re.search(rx, src or "", re.I)]
        if len(hits) == 1:
            return hits[0]
        if len(hits) > 1:
            return ""
    hits = [k for k, (rx, _, _) in CLUBS.items() if len(re.findall(rx, texto or "", re.I)) >= 2]
    return hits[0] if len(hits) == 1 else ""


_BEFORE = {"o", "do", "no", "ao", "de", "pelo", "pro"}
# nomes que o reconhecimento de voz costuma errar, por clube
NAMES = {
    "sport": [(r"thierry|thiery|tierry", "Thyere"), (r"barleta", "Barletta"),
              (r"fagan[ae]l[ola]+|paganell?o|pagarello", "Faganello")],
}


def _glossario():
    from .config import load_settings
    from .fala import ler_glossario
    return [(e, c) for e, c in ler_glossario(load_settings().get("glossario")) if e and " " not in e]


def _fix_token(tok, prev, club):
    m = re.match(r"^(\W*)([\w-]+)(\W*)$", tok)
    if not m:
        return tok
    core = m.group(2)
    if club == "sport" and core.lower() == "esporte" and prev in _BEFORE:
        core = "Sport"
    for rx, certo in NAMES.get(club, []):
        if re.fullmatch(rx, core, re.I):
            core = certo
    for errado, certo in _glossario():
        if core.lower() == errado.lower():
            core = certo
    return m.group(1) + core + m.group(3)


def fix_text(texto, club):
    """Corrige nomes de clube e jogador que o reconhecimento de voz troca ('esporte' -> 'Sport')."""
    out, prev = [], ""
    for tok in (texto or "").split(" "):
        out.append(_fix_token(tok, prev, club))
        prev = re.sub(r"\W", "", tok).lower()
    return " ".join(out)


def fix_words(words, club):
    out, prev = [], ""
    for w in words or []:
        w = list(w)
        novo = _fix_token(w[2].strip(), prev, club)
        prev = re.sub(r"\W", "", w[2]).lower()
        w[2] = novo
        out.append(w)
    return out


def replace_words(words, trocas):
    """Corrige trechos da legenda mantendo o tempo. trocas = [["errado aqui", "certo|aqui"]]:
    uma palavra nova por palavra antiga, separadas por "|"; vazio apaga a palavra."""
    out = [list(w) for w in words]

    def norm(t):
        return re.sub(r"[^\w%]", "", t).lower()
    for errado, certo in trocas:
        old, new = [norm(x) for x in errado.split()], certo.split("|")
        if not old or len(old) != len(new):
            raise ValueError(f"troca com tamanho diferente: {errado!r} -> {certo!r}")
        i = 0
        while i + len(old) <= len(out):
            if [norm(w[2]) for w in out[i:i + len(old)]] == old:
                for k, n in enumerate(new):
                    out[i + k][2] = n
                i += len(old)
            else:
                i += 1
    keep = []
    for w in out:
        if w[2]:
            keep.append(w)
        elif keep:
            keep[-1][1] = w[1]
    return keep


def generate(texto, live, modo, dur, api_key, canal="", club=""):
    if api_key and texto and len(texto) > 25:
        try:
            body = {"model": "claude-haiku-5-5", "max_tokens": 1200,
                    "messages": [{"role": "user", "content": PROMPT.format(
                        texto=texto[:6000], live=live[:150], modo=modo, dur=dur, canal=canal or "não informado")}]}
            req = urllib.request.Request(
                "https://api.anthropic.com/v1/messages", data=json.dumps(body).encode(),
                headers={"x-api-key": api_key, "anthropic-version": "2023-06-01",
                         "content-type": "application/json"})
            with urllib.request.urlopen(req, timeout=60) as r:
                out = json.loads(r.read())
            txt = "".join(b.get("text", "") for b in out.get("content", []))
            data = json.loads(re.search(r"\{.*\}", txt, re.S).group(0))
            data["ia"] = True
            return data
        except Exception as e:
            print(f"[ia] sem IA para títulos: {e}", flush=True)
    return fallback(texto, live, club)


def _strength(f):
    from .editor import STRONG
    low = f.lower()
    s = sum(w for rx, w in STRONG.items() if re.search(rx, low))
    n = len(f.split())
    return s + 0.5 * f.count("!") + (0.8 if 6 <= n <= 22 else -0.8 if n < 4 or n > 34 else 0)


def fallback(texto, live, club=""):
    """Sem IA: a frase mais forte vira título e abre a legenda, sempre inteira e entre aspas."""
    frases = [f.strip() for f in re.split(r"(?<=[.!?])\s+", texto or "") if len(f.split()) >= 3]
    # a primeira e a última costumam vir cortadas no meio
    miolo = [f for f in frases if f[0].isupper() and f[-1] in ".!?"] or frases
    forte = max(miolo, key=_strength) if miolo else ""
    limpa = re.sub(r"^(então|e aí|aí|assim|né|olha|bom|e|mas)[, ]+", "", forte, flags=re.I).strip()
    limpa = limpa[:1].upper() + limpa[1:]
    # capa: o pedaço mais forte de toda a fala que faça sentido sozinho, com 2 a 6 palavras
    ruins = r"^(que|e|mas|de|do|da|para|pra|por|porque|se|quando|como|onde|com|ou|né|aí|assim|só que|a gente|você também)\b"
    pend = r"\b(que|e|de|do|da|o|a|os|as|em|no|na|para|pra|com|um|uma|é|se|por|ao|são|tem|vai|pode|não|muito|ser)$"
    verbo = r"\b(é|são|foi|vai|vamos|vou|quer|quero|queremos|tem|temos|está|estamos|precisa|precisamos|pode|podemos|faz|fala|sou|será|era)\b"
    pedacos = [(p.strip(" .!?"), f) for f in miolo for p in re.split(r"[,;:.!?]", f)]
    pedacos = [(p, f) for p, f in pedacos if 2 <= len(p.split()) <= 6
               and not re.search(ruins, p, re.I) and not re.search(pend, p, re.I)]

    def peso(x):
        return _strength(x[0]) + 0.35 * _strength(x[1]) + (1.2 if re.search(verbo, x[0], re.I) else 0) \
            + (0.6 if 3 <= len(x[0].split()) <= 5 else 0)
    capa = max(pedacos, key=peso)[0] if pedacos else ""
    if not capa:
        pal = limpa.split()[:6]
        while len(pal) > 2 and re.search(pend, pal[-1], re.I):
            pal.pop()
        capa = " ".join(pal)
    titulo = limpa if len(limpa) <= 60 else limpa[:60].rsplit(" ", 1)[0].rstrip(" ,.;") + "…"
    tags = (CLUBS[club][2] + ["#FutebolPernambucano"]) if club else []
    post = f"“{limpa.rstrip('.')}”\n\n{live}" if limpa else live
    return {"titulo": titulo or f"Corte: {live[:40]}", "capa_texto": capa, "chapeu": "", "gancho": None,
            "legenda_post": post, "hashtags": tags, "ia": False}
