"""Legenda animada em ASS: a palavra falada ganha destaque no ritmo da voz."""


def _ass_color(hex_color, alpha=0):
    h = hex_color.lstrip("#")
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H{alpha:02X}{b}{g}{r}".upper()


def _ts(t):
    t = max(0.0, t)
    h = int(t // 3600)
    m = int(t % 3600 // 60)
    s = t % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _clean(w, suave=False):
    if suave:
        from .fala import suavizar
        w = suavizar(w)
    return w.replace("{", "(").replace("}", ")").replace("\\", "")


def chunk_words(words, max_words=3, max_chars=16, gap=0.45):
    chunks, cur = [], []
    for w in words:
        if cur and (len(cur) >= max_words or sum(len(x[2]) + 1 for x in cur) + len(w[2]) > max_chars
                    or w[0] - cur[-1][1] > gap):
            chunks.append(cur)
            cur = []
        cur.append(w)
    if cur:
        chunks.append(cur)
    return chunks


def build_ass(words, out_path, settings, y_frac=0.68, hook=None, duration=None, font=None):
    font = font or settings.get("fonte_legenda", "Inter Black")
    white = _ass_color(settings.get("cor_texto", "#FFFFFF"))
    accent = _ass_color(settings.get("cor_destaque", "#FF6A1A"))
    upper = settings.get("maiusculas", True)
    y = int(1920 * y_frac)
    lines = [
        "[Script Info]", "ScriptType: v4.00+", "PlayResX: 1080", "PlayResY: 1920",
        "WrapStyle: 0", "ScaledBorderAndShadow: yes", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, "
        "Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Cap,{font},86,{white},{white},&H00000000,&H80000000,-1,0,0,0,100,100,1,0,1,7,3,5,60,60,0,1",
        f"Style: Hook,{font},64,&H00101010,&H00101010,&H00EBF0F2,&H00000000,-1,0,0,0,100,100,0,0,3,22,0,8,80,80,190,1",
        "", "[Events]",
        "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    if hook:
        hook_end = min(3.2, duration or 3.2)
        text = _clean(hook.upper())
        lines.append(f"Dialogue: 2,{_ts(0)},{_ts(hook_end)},Hook,,0,0,0,,{{\\fad(120,200)}}{text}")
    chunks = chunk_words(words)
    for ci, ch in enumerate(chunks):
        nxt = chunks[ci + 1][0][0] if ci + 1 < len(chunks) else ch[-1][1] + 0.6
        chunk_end = min(nxt, ch[-1][1] + 0.5)
        for wi, w in enumerate(ch):
            st = ch[0][0] if wi == 0 else w[0]
            en = ch[wi + 1][0] if wi + 1 < len(ch) else chunk_end
            if en <= st:
                en = st + 0.08
            parts = []
            for k, x in enumerate(ch):
                word = _clean(x[2], settings.get("suavizar_palavroes"))
                word = word.upper() if upper else word
                if k == wi:
                    parts.append(f"{{\\c{accent}\\fscx100\\fscy100\\t(0,90,\\fscx114\\fscy114)}}{word}{{\\r}}")
                else:
                    parts.append(word)
            pop = "\\fscx92\\fscy92\\t(0,80,\\fscx100\\fscy100)" if wi == 0 else ""
            lines.append(f"Dialogue: 1,{_ts(st)},{_ts(en)},Cap,,0,0,0,,{{\\pos(540,{y}){pop}}}" + " ".join(parts))
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
