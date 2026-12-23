"""Capa 9:16 de cada corte (Reels/TikTok/Shorts) + copy.txt.

Recorta a pessoa que fala, troca a parede de patrocínio por um fundo escuro na cor do clube e
monta o título em linhas cheias. Tudo que importa fica no miolo 3:4 (y 240–1680), que é o que
o grid do Instagram mostra.
"""
import re
import shutil
import threading
import urllib.request

import cv2
import numpy as np

from .config import FONTS, MODELS, ffmpeg_bin, logo_path
from .util import run

W, H = 1080, 1920
SAFE_BOTTOM = 1590
MARGIN = 80

# clube -> (cor do fundo, cor de destaque do título)
PALETTES = {
    "sport": ("#A3081C", "#FFC814"),
    "santa": ("#A80F1C", "#FF3B40"),
    "nautico": ("#A8101F", "#FF3B40"),
}

SEG_URL = "https://github.com/danielgatis/rembg/releases/download/v0.0.0/u2net_human_seg.onnx"
SEG_FILE = MODELS / "u2net_human_seg.onnx"
SEG_BYTES = 175997641
_seg = None
_seg_lock = threading.Lock()


def _segmenter():
    """Modelo de recorte de pessoa. Baixa uma vez (176 MB); depois funciona sem internet."""
    global _seg
    with _seg_lock:
        if _seg is None:
            import onnxruntime
            if not SEG_FILE.exists():
                print("[capa] baixando o modelo de recorte (176 MB, só na primeira vez)…", flush=True)
                tmp = SEG_FILE.with_suffix(".part")
                with urllib.request.urlopen(SEG_URL, timeout=60) as r, tmp.open("wb") as f:
                    shutil.copyfileobj(r, f, length=1024 * 1024)
                if tmp.stat().st_size != SEG_BYTES:
                    tmp.unlink()
                    raise RuntimeError("download do modelo de recorte veio incompleto")
                tmp.replace(SEG_FILE)
            _seg = onnxruntime.InferenceSession(str(SEG_FILE), providers=["CPUExecutionProvider"])
        return _seg


def _alpha(img):
    s = _segmenter()
    x = cv2.cvtColor(cv2.resize(img, (320, 320), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2RGB)
    x = (x.astype(np.float32) / 255 - (0.485, 0.456, 0.406)) / (0.229, 0.224, 0.225)
    p = s.run(None, {s.get_inputs()[0].name: x.transpose(2, 0, 1)[None].astype(np.float32)})[0][0, 0]
    p = (p - p.min()) / max(1e-6, float(p.max() - p.min()))
    return cv2.resize(p, (img.shape[1], img.shape[0]), interpolation=cv2.INTER_CUBIC)


def _hex(c):
    c = c.lstrip("#")
    return tuple(int(c[i:i + 2], 16) for i in (4, 2, 0))  # BGR


def _neutral(settings):
    """Sem clube: fundo na versão escura da cor de destaque da marca."""
    accent = settings.get("cor_destaque") or "#FF6A1A"
    b, g, r = _hex(accent)
    return "#%02X%02X%02X" % tuple(int(v * 0.52) for v in (r, g, b)), accent


def _read(path, t):
    cap = cv2.VideoCapture(str(path))
    cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
    ok, f = cap.read()
    cap.release()
    return f if ok else None


def _best_frame(src, samples, params, dur):
    """Quadro com o rosto de quem fala grande, bem detectado e nítido. Devolve (quadro, rosto)."""
    target = params.get("speaker_x")
    cands = []
    for t, fs in samples:
        if t < 0.8 or t > dur - 0.8:
            continue
        fs = [f for f in fs if target is None or abs(f[0] + f[2] / 2 - target) <= 0.06]
        if fs:
            f = max(fs, key=lambda a: a[2] * a[3])
            cands.append((f[4] * (f[2] * f[3]) ** 0.5, t, f))
    if not cands:
        return None, None
    cands.sort(key=lambda c: -c[0])
    best = (-1.0, None, None)
    for sc, t, f in cands[:10]:
        fr = _read(src, t)
        if fr is None:
            continue
        h, w = fr.shape[:2]
        x, y = max(0, int(f[0] * w)), max(0, int(f[1] * h))
        g = cv2.cvtColor(fr[y:y + max(8, int(f[3] * h)), x:x + max(8, int(f[2] * w))], cv2.COLOR_BGR2GRAY)
        s = sc * float(cv2.Laplacian(cv2.resize(g, (160, 200)), cv2.CV_64F).var()) ** 0.5
        if s > best[0]:
            best = (s, fr, (f[0] * w, f[1] * h, f[2] * w, f[3] * h))
    return best[1], best[2]


def _place(img, scale, tx, ty, border, interp=cv2.INTER_CUBIC):
    m = np.float32([[scale, 0, tx], [0, scale, ty]])
    return cv2.warpAffine(img, m, (W, H), flags=interp, borderMode=border)


def _portrait(frame, face, tint, ghost=""):
    """Pessoa recortada sobre fundo desfocado e tingido."""
    fh, fw = frame.shape[:2]
    x, y, w, h = face
    cx, cy = x + w / 2, y + h / 2
    # maioria entre três enquadramentos: um erro isolado do recorte não passa
    ms = []
    for side, up, down in ((3.0, 1.0, 5.0), (2.6, 0.8, 4.4), (3.8, 1.6, 6.0)):
        x0, x1 = int(max(0, cx - side * w)), int(min(fw, cx + side * w))
        y0, y1 = int(max(0, y - up * h)), int(min(fh, y + h + down * h))
        m = np.zeros((fh, fw), np.float32)
        m[y0:y1, x0:x1] = _alpha(frame[y0:y1, x0:x1])
        ms.append(m)
    a = np.median(np.stack(ms), axis=0)
    # letra clara do painel encostada na orelha: só sai se a mancha branca continuar fora da pessoa
    gy, gx = np.mgrid[0:fh, 0:fw]
    side = (np.abs(gx - cx) > 0.52 * w) & (np.abs(gx - cx) < 1.4 * w) & (gy > y - 0.1 * h) & (gy < y + 0.9 * h)
    n, lab, st, _ = cv2.connectedComponentsWithStats((side & (frame.min(axis=2) > 130)).astype(np.uint8))
    white = np.zeros((fh, fw), np.uint8)
    lo, hi = frame.min(axis=2), frame.max(axis=2)
    edge = cv2.dilate((a < 0.5).astype(np.uint8), np.ones((9, 9), np.uint8)) > 0
    for i in range(1, n):
        if st[i, cv2.CC_STAT_AREA] > 0.004 * w * h:
            m = lab == i
            letter = np.median(lo[m]) > 175 and np.median(hi[m] - lo[m]) < 60 and edge[m].any()
            if letter or (a[m] < 0.5).mean() > 0.3:
                white[m] = 1
    a = a * (1 - cv2.dilate(white, np.ones((13, 13), np.uint8)))
    # fica só com a pessoa do rosto escolhido (tira quem está ao lado na mesa)
    _, lab = cv2.connectedComponents(cv2.erode((a > 0.5).astype(np.uint8), np.ones((7, 7), np.uint8)))
    lid = lab[int(min(fh - 1, cy)), int(min(fw - 1, cx))]
    if lid == 0:
        raise RuntimeError("recorte não achou a pessoa")
    keep = cv2.dilate((lab == lid).astype(np.uint8), np.ones((13, 13), np.uint8))
    a = np.clip((a * keep - 0.45) / 0.5, 0, 1)
    # só na borda semitransparente, usa a cor de dentro: some o resto do fundo original no cabelo
    core = (cv2.erode(a, np.ones((5, 5), np.uint8)) > 0.97).astype(np.float32)
    num = cv2.GaussianBlur(frame.astype(np.float32) * core[..., None], (0, 0), 3)
    den = cv2.GaussianBlur(core, (0, 0), 3)[..., None]
    inner = num / np.maximum(den, 1e-3)
    mix = (1 - cv2.GaussianBlur(core, (0, 0), 1))[..., None] * (den > 0.01) * 0.85
    frame = np.clip(frame * (1 - mix) + inner * mix, 0, 255).astype(np.uint8)

    rows = np.where((a > 0.5).sum(axis=1) > 0.3 * w)[0]
    end = int(rows[-1]) + 1 if len(rows) else fh  # onde a pessoa acaba (mesa ou fim do quadro)
    scale = 330 / w
    # se a imagem original acaba cedo embaixo, aproxima um pouco para a base sumir no degradê
    scale = max(scale, min(430 / w, 640 / max(1.0, end - cy)))
    scale = float(np.clip(scale, 0.6, 3.2))
    # some suave onde a pessoa ou o quadro original termina (em vez de corte reto)
    ramp = max(8, int(170 / scale))
    fade = np.clip((end - np.arange(fh, dtype=np.float32)) / ramp, 0, 1)[:, None] ** 0.7
    a *= fade
    top = max(4, int(26 / scale))
    a[:top] *= np.linspace(0, 1, top, dtype=np.float32)[:, None]
    tx, ty = W / 2 - cx * scale, 700 - cy * scale
    fg = _place(frame, scale, tx, ty, cv2.BORDER_REPLICATE).astype(np.float32)
    al = _place(a, scale, tx, ty, cv2.BORDER_CONSTANT, cv2.INTER_LINEAR)

    small = _place(frame, scale, tx, ty, cv2.BORDER_REFLECT)
    small = cv2.GaussianBlur(cv2.resize(small, (270, 480), interpolation=cv2.INTER_AREA), (0, 0), 16)
    bg = cv2.resize(small, (W, H), interpolation=cv2.INTER_CUBIC).astype(np.float32)
    lum = bg.mean(axis=2, keepdims=True) / 255
    yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
    # luz lateral: entra pela direita, no alto, e cai para a esquerda
    glow = np.exp(-(((xx - 800) / 620) ** 2 + ((yy - 520) / 620) ** 2))[..., None]
    col = np.array(_hex(tint), np.float32)
    bg = col * (0.10 + 1.12 * glow) * (0.6 + 0.6 * lum)
    if ghost:
        g = _ghost(ghost)[..., None]
        bg = bg * (1 - g) + np.minimum(bg * 1.22 + col * 0.12, 255) * g
    # sombra da pessoa no fundo: dá profundidade
    sh = cv2.GaussianBlur(cv2.resize(al, (270, 480)), (0, 0), 11)
    sh = cv2.resize(sh, (W, H))[..., None]
    bg *= 1 - 0.55 * sh

    # contraste leve na pessoa, sem mexer no rosto
    f = fg / 255
    f = np.clip(f + 0.10 * (f - 0.5) * (1 - np.abs(2 * f - 1)), 0, 1) * 255
    al = al[..., None]
    return bg * (1 - al) + f * al


def _ghost(word):
    """Palavra gigante atrás da pessoa, em tom sobre tom. Fica dentro do miolo que o grid mostra."""
    from PIL import Image, ImageDraw
    f = _font("Anton-Regular.ttf", 200)
    im = Image.new("L", (W, H), 0)
    dr = ImageDraw.Draw(im)
    size = int(200 * (W - 70) / dr.textlength(word, font=f))
    f = _font("Anton-Regular.ttf", min(size, 620))
    x0, y0, x1, y1 = dr.textbbox((0, 0), word, font=f, anchor="ls")
    dr.text((W / 2 - (x0 + x1) / 2, 300 - y0), word, font=f, anchor="ls", fill=255)
    return np.asarray(im, np.float32) / 255


def _layout_frame(d, params, t):
    """Sem rosto para recortar: usa o próprio enquadramento do corte."""
    layout = params["layout"]
    if layout == "camera_jogo":
        cw, ch, cx, cy = params["cam"]
        gw, gh, gx, gy = params["game"]
        g = (f"[0:v]split=2[a][b];[a]crop={cw}:{ch}:{cx}:{cy},scale=1080:700,setsar=1[top];"
             f"[b]crop={gw}:{gh}:{gx}:{gy},scale=1080:1220,setsar=1[bot];[top][bot]vstack=inputs=2[v]")
    elif layout == "seguir":
        path = params["path"]
        x = min(path, key=lambda p: abs(p[0] - t))[1] if path else 0
        g = (f"[0:v]crop={params['crop_w']}:{params['crop_h']}:{x}:{params.get('crop_y', 0)},"
             f"scale=1080:1920,setsar=1[v]")
    else:
        g = ("[0:v]split=2[a][b];[a]scale=1080:1920:force_original_aspect_ratio=increase,"
             "crop=1080:1920,gblur=sigma=28,eq=brightness=-0.12[bg];"
             "[b]scale=1080:-2,setsar=1[fg];[bg][fg]overlay=(W-w)/2:(H-h)/2-160[v]")
    base = d / "capa_base.png"
    run([ffmpeg_bin(), "-y", "-v", "error", "-ss", f"{t:.2f}", "-i", "fonte.mp4", "-filter_complex", g,
         "-map", "[v]", "-frames:v", "1", base.name], timeout=120, cwd=str(d))
    img = cv2.imdecode(np.fromfile(str(base), np.uint8), cv2.IMREAD_COLOR)
    base.unlink(missing_ok=True)
    return cv2.resize(img, (W, H)).astype(np.float32)


def _font(file, size):
    from PIL import ImageFont
    return ImageFont.truetype(str(FONTS / file), size)


SMALL = {"A", "O", "E", "OS", "AS", "DE", "DO", "DA", "DOS", "DAS", "EM", "NO", "NA", "NOS", "NAS", "UM", "UMA",
         "COM", "POR", "PRA", "PARA", "QUE", "É", "SE", "AO", "À", "NÃO", "MAIS"}


def _break(words):
    """Divide em 1 a 4 linhas equilibradas, sem deixar 'DO', 'QUE'… pendurado no fim da linha."""
    from itertools import combinations
    n = len(words)
    want = 1 if n == 1 else 2 if n <= 5 else 3 if n <= 7 else 4
    best = None
    for k in {max(1, want - 1), want}:
        for cut in combinations(range(1, n), k - 1):
            idx = (0, *cut, n)
            ls = [words[a:b] for a, b in zip(idx, idx[1:])]
            ln = [len(" ".join(x)) for x in ls]
            cost = (max(ln) - min(ln)) + 1.1 * max(ln) + 3 * abs(k - want)
            cost += 7 * sum(x[-1] in SMALL for x in ls[:-1])
            cost += 6 * (len(ls[-1]) == 1 and ln[-1] <= 4 and n > 2)
            if best is None or cost < best[0]:
                best = (cost, ls)
    return best[1]


def _headline(draw, text, accent, bottom, max_h=450):
    """Linhas de largura cheia; a de palavra mais forte vai na cor de destaque. Devolve o topo."""
    lines = [" ".join(x) for x in _break(text.split())]
    full = W - 2 * MARGIN
    items = []
    for ln in lines:
        f = _font("Anton-Regular.ttf", 200)
        items.append(min(236, int(200 * full / draw.textlength(ln, font=f))))
    small = min(items)
    items = [min(s, int(small * 1.5)) for s in items]  # não deixa uma linha engolir as outras
    gap = 28
    cap = 0.865  # altura da maiúscula da Anton / tamanho
    # til, acento e circunflexo passam da altura da maiúscula: abre espaço para não encostar em cima
    tall = [0.19 if re.search("[ÁÀÂÃÉÊÍÓÔÕÚ]", ln) else 0 for ln in lines]
    total = sum(s * (cap + t) for s, t in zip(items, tall)) + gap * (len(items) - 1)
    k = min(1.0, max_h / total)
    items = [int(s * k) for s in items]

    def weight(ln):
        return max((len(re.sub(r"\W", "", w)) for w in ln.split() if w not in SMALL), default=0)
    hot = max(range(len(lines)), key=lambda i: (weight(lines[i]), i)) if len(lines) > 1 else 0

    y = bottom
    for i in range(len(lines) - 1, -1, -1):
        f = _font("Anton-Regular.ttf", items[i])
        x = MARGIN - draw.textbbox((0, 0), lines[i], font=f, anchor="ls")[0]
        draw.text((x, y), lines[i], font=f, anchor="ls", fill=accent if i == hot else "#FFFFFF")
        y -= items[i] * (cap + tall[i]) + gap
    return y + gap


def clean_headline(text, limit=8):
    t = re.sub(r"[…\"“”]", "", text or "").strip(" .,;:-–")
    w = t.split()[:limit]
    cut = len(t.split()) > limit or "…" in (text or "")
    while cut and len(w) > 1 and w[-1].upper().strip(",.") in SMALL:
        w.pop()
    return " ".join(w).upper().strip(" .,;:")


def make_cover(d, samples, params, dur, text, settings, club="", kicker="", ghost=""):
    """Gera d/capa.jpg. text = frase da capa; kicker = linha pequena acima (nome, programa)."""
    from PIL import Image, ImageDraw

    tint, accent = PALETTES.get(club) or _neutral(settings)
    frame, face = _best_frame(d / "fonte.mp4", samples, params, dur)
    canvas = None
    if frame is not None:
        try:
            canvas = _portrait(frame, face, tint, clean_headline(ghost, 2))
        except Exception as e:
            print(f"[capa] sem recorte, usando o quadro: {e}", flush=True)
    if canvas is None:
        canvas = _layout_frame(d, params, min(2.0, dur / 2)) * 0.88

    # base escura para o título
    ys = np.arange(H, dtype=np.float32)
    g = np.clip((ys - 940) / 440, 0, 1)
    g = (g * g * (3 - 2 * g) * 0.93)[:, None, None]
    dark = np.array(_hex(tint), np.float32) * 0.07
    canvas = canvas * (1 - g) + dark * g
    # grão fino: tira o aspecto liso do fundo desfocado
    canvas += np.random.default_rng(7).normal(0, 3.2, (H, W, 1)).astype(np.float32)

    img = Image.fromarray(cv2.cvtColor(canvas.clip(0, 255).astype(np.uint8), cv2.COLOR_BGR2RGB))
    draw = ImageDraw.Draw(img)
    text = clean_headline(text)
    if text:
        top = _headline(draw, text, accent, SAFE_BOTTOM)
        if kicker:
            size = 54
            while size > 28 and draw.textlength(kicker, font=_font("Inter-ExtraBold.otf", size)) > W - 2 * MARGIN:
                size -= 2
            draw.text((MARGIN, top - 36), kicker, font=_font("Inter-ExtraBold.otf", size), anchor="ls",
                      fill="#FFFFFF")

    logo = logo_path() if settings.get("marca_ativa") else None
    if logo:
        try:
            lg = Image.open(logo).convert("RGBA")
            lg.thumbnail((190, 190))
            img.paste(lg, (W - lg.width - MARGIN, 290), lg)
        except Exception:
            pass
    img.save(d / "capa.jpg", quality=94, subsampling=0)


def write_copy(d, meta, titulo):
    tags = " ".join(meta.get("hashtags") or [])
    txt = "\n\n".join(x for x in [
        f"TÍTULO: {meta.get('titulo') or titulo}",
        f"CAPA: {meta['capa_texto']}" if meta.get("capa_texto") else "",
        "LEGENDA DO REELS:",
        meta.get("legenda_post") or "",
        tags,
    ] if x)
    (d / "copy.txt").write_text(txt + "\n", encoding="utf-8")
