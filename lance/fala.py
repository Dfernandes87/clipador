"""Trabalho com a fala: pontas de frase, edição de legenda sem perder o tempo, glossário de nomes."""
import difflib
import re

_FIM = re.compile(r"[.!?][\"”’)]*$")


def termina_frase(t):
    t = (t or "").strip()
    return bool(_FIM.search(t)) and not t.endswith("...")


def pontas(words, dur, minimo=12.0):
    """(inicio, fim) que tiram o resto da frase anterior e o começo da próxima."""
    if len(words) < 6:
        return 0.0, dur
    a, b = 0.0, dur
    fins = [i for i, w in enumerate(words) if termina_frase(w[2])]
    solta = words[0][2][:1].islower()
    for i in fins:
        if i + 1 >= len(words) or words[i + 1][0] > 4.0:
            break
        if solta or words[i][1] <= 0.9:
            a = max(words[i][1], words[i + 1][0] - 0.15)
        break
    if fins and fins[-1] < len(words) - 1 and words[fins[-1]][1] >= dur - 7:
        i = fins[-1]
        b = min(dur, words[i][1] + 0.35, max(words[i][1], words[i + 1][0] - 0.02))
    return (a, b) if b - a >= minimo else (0.0, dur)


def recortar(words, a, b):
    return [[max(0.0, w[0] - a), min(b, w[1]) - a, w[2]] for w in words
            if (w[0] + w[1]) / 2 >= a and (w[0] + w[1]) / 2 <= b]


def _norm(t):
    return re.sub(r"[^\w%]", "", t).lower()


def realinhar(words, texto):
    """Encaixa o texto editado nos tempos que já existem. Devolve (palavras, [(errado, certo)])."""
    novo = texto.split()
    old = [list(w) for w in words]
    if not old or not novo:
        return old, []
    sm = difflib.SequenceMatcher(None, [_norm(w[2]) for w in old], [_norm(t) for t in novo], autojunk=False)
    out, trocas = [], []
    for op, i1, i2, j1, j2 in sm.get_opcodes():
        if op == "equal":
            out += [[old[i][0], old[i][1], novo[j]] for i, j in zip(range(i1, i2), range(j1, j2))]
        elif op == "replace":
            t0, t1 = old[i1][0], old[i2 - 1][1]
            n = j2 - j1
            if n == i2 - i1:
                out += [[old[i1 + k][0], old[i1 + k][1], novo[j1 + k]] for k in range(n)]
                trocas += [(old[i1 + k][2], novo[j1 + k]) for k in range(n)]
            else:
                passo = (t1 - t0) / n
                out += [[t0 + k * passo, t0 + (k + 1) * passo, novo[j1 + k]] for k in range(n)]
        elif op == "insert":
            # palavra nova: divide o tempo da vizinha
            if out:
                t0, t1 = out[-1][0], out[-1][1]
                passo = (t1 - t0) / (j2 - j1 + 1)
                out[-1][1] = t0 + passo
                out += [[t0 + (k + 1) * passo, t0 + (k + 2) * passo, novo[j1 + k]] for k in range(j2 - j1)]
            else:
                t0 = old[i1][0]
                fim = min(old[i1][1], t0 + 0.4)
                passo = (fim - t0) / (j2 - j1 + 1)
                out += [[t0 + k * passo, t0 + (k + 1) * passo, novo[j1 + k]] for k in range(j2 - j1)]
                old[i1][0] = t0 + (j2 - j1) * passo
        # delete: a palavra some e o tempo fica em silêncio
    return out, trocas


# ---- glossário: "errado = certo", um por linha
def ler_glossario(texto):
    pares = []
    for linha in (texto or "").splitlines():
        if "=" in linha:
            errado, certo = (x.strip() for x in linha.split("=", 1))
            if errado and certo:
                pares.append((errado, certo))
        elif linha.strip():
            pares.append(("", linha.strip()))  # só o nome certo: ajuda o reconhecimento de voz
    return pares


def nomes(texto):
    vistos = []
    for _, certo in ler_glossario(texto):
        if certo not in vistos:
            vistos.append(certo)
    return vistos


def aprender(texto, trocas):
    """Acrescenta ao glossário as correções de nome próprio feitas na legenda."""
    tem = {e.lower() for e, _ in ler_glossario(texto)}
    novas = []
    for errado, certo in trocas:
        e, c = (re.sub(r"^\W+|\W+$", "", x) for x in (errado, certo))
        if (len(e) >= 4 and c[:1].isupper() and _norm(e) != _norm(c) and e.lower() not in tem
                and difflib.SequenceMatcher(None, _norm(e), _norm(c)).ratio() >= 0.55):
            novas.append(f"{e} = {c}")
            tem.add(e.lower())
    return ("\n".join(x for x in [(texto or "").strip(), *novas] if x), novas)


_FEIO = re.compile(r"^(porra|caralho|merda|puta|putaria|foda|foder|fodeu|fudeu|cacete|buceta|cu|pqp|vsf|fdp)$", re.I)


def suavizar(palavra):
    nucleo = re.sub(r"^\W+|\W+$", "", palavra)
    return palavra.replace(nucleo, nucleo[0] + "*" * (len(nucleo) - 1)) if _FEIO.match(nucleo) else palavra
