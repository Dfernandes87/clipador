"""Detecção de rosto e escolha do formato vertical (seguir rosto, câmera+tela, inteiro)."""
import cv2
import numpy as np

from .config import MODELS

_MODEL = MODELS / "face_detection_yunet_2023mar.onnx"


def _detector(w, h):
    try:
        d = cv2.FaceDetectorYN.create(str(_MODEL), "", (w, h), 0.75, 0.3, 50)
        return d
    except Exception:
        return None


def sample_faces(path, step=0.5, max_w=640):
    """Lista de (t, [(x,y,w,h,score) normalizados 0..1]) e (W, H, fps)."""
    cap = cv2.VideoCapture(str(path))
    W = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    H = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30
    if W == 0:
        return [], (0, 0, fps)
    scale = min(1.0, max_w / W)
    sw, sh = int(W * scale), int(H * scale)
    det = _detector(sw, sh)
    every = max(1, int(round(fps * step)))
    out, i = [], 0
    grays = []
    while True:
        ok = cap.grab()
        if not ok:
            break
        if i % every == 0:
            ok, frame = cap.retrieve()
            if ok and det is not None:
                small = cv2.resize(frame, (sw, sh))
                _, faces = det.detect(small)
                grays.append(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY))
                lst = []
                if faces is not None:
                    for f in faces:
                        x, y, w, h, sc = f[0], f[1], f[2], f[3], f[-1]
                        lst.append((x / sw, y / sh, w / sw, h / sh, float(sc)))
                out.append((i / fps, lst))
        i += 1
    cap.release()
    sample_faces.last_grays = grays
    return out, (W, H, fps)


def active_speaker(samples, strict=True):
    """Entre várias pessoas, acha quem está falando (mais movimento na metade de baixo do rosto)."""
    grays = getattr(sample_faces, "last_grays", None)
    if not grays or len(grays) != len(samples):
        return None
    xs = [f[0] + f[2] / 2 for _, fs in samples for f in fs if f[2] * f[3] > 0.002]
    if len(xs) < 5:
        return None
    # agrupa posições horizontais (cada pessoa fica mais ou menos no mesmo lugar)
    xs = sorted(xs)
    groups, cur = [], [xs[0]]
    for x in xs[1:]:
        if x - cur[-1] < 0.05:
            cur.append(x)
        else:
            groups.append(cur)
            cur = [x]
    groups.append(cur)
    centers = [float(np.median(g)) for g in groups if len(g) > len(samples) * 0.3]
    if len(centers) < 2:
        return None
    h, w = grays[0].shape
    motion = {c: [] for c in centers}
    for k in range(1, len(samples)):
        for f in samples[k][1]:
            cx = f[0] + f[2] / 2
            c = min(centers, key=lambda q: abs(q - cx))
            if abs(c - cx) > 0.06:
                continue
            x0, x1 = int(f[0] * w), int((f[0] + f[2]) * w)
            y0, y1 = int(f[1] * h), int((f[1] + f[3]) * h)
            x0, y0 = max(0, x0), max(0, y0)
            x1, y1 = min(w, x1), min(h, y1)
            if x1 - x0 < 4 or y1 - y0 < 4:
                continue
            a = grays[k][y0:y1, x0:x1].astype(np.int16)
            b = grays[k - 1][y0:y1, x0:x1].astype(np.int16)
            motion[c].append(float(np.abs(a - b).mean()))
    score = {c: float(np.mean(v)) for c, v in motion.items() if len(v) > 3}
    if len(score) < 2:
        return None
    ranked = sorted(score.items(), key=lambda kv: kv[1], reverse=True)
    if strict and ranked[0][1] < ranked[1][1] * 1.2:
        return None
    return ranked[0][0]


def choose_layout(samples, W, H, forced="auto"):
    """Decide o formato e devolve os parâmetros de corte em pixels da fonte.
    forced pode ser "falante:0.63" para fixar a posição (0–1) de quem fala."""
    fixed_sp = None
    if isinstance(forced, str) and forced.startswith("falante:"):
        try:
            fixed_sp = float(forced.split(":", 1)[1])
        except ValueError:
            fixed_sp = None
        forced = "falante"
    n = max(1, len(samples))
    with_face = [(t, max(f, key=lambda a: a[2] * a[3])) for t, f in samples if f]
    ratio = len(with_face) / n
    layout = forced
    info = {}
    if with_face:
        areas = np.array([f[2] * f[3] for _, f in with_face])
        cx = np.array([f[0] + f[2] / 2 for _, f in with_face])
        cy = np.array([f[1] + f[3] / 2 for _, f in with_face])
        info = {"area": float(np.median(areas)), "cx": float(np.median(cx)), "cy": float(np.median(cy))}
    multi = sum(1 for _, f in samples if len([a for a in f if a[2] * a[3] > 0.01]) >= 2) / n

    if forced == "auto":
        if ratio < 0.3:
            layout = "inteiro"
        else:
            small = info["area"] < 0.03
            edge = info["cx"] < 0.33 or info["cx"] > 0.67 or info["cy"] < 0.3 or info["cy"] > 0.7
            if small and edge and W / max(H, 1) > 1.2:
                layout = "camera_jogo"
            elif multi > 0.4:
                # mesa com várias pessoas: foca em quem está falando, se der para saber
                layout = "falante" if active_speaker(samples) is not None else "inteiro"
            else:
                layout = "seguir"
    if forced == "seguir" and multi > 0.4 and active_speaker(samples, strict=False) is not None:
        layout = "falante"
    if forced == "falante" and fixed_sp is None and active_speaker(samples, strict=False) is None:
        layout = "seguir"
    if layout in ("seguir", "camera_jogo", "falante") and not with_face:
        layout = "inteiro"

    params = {"layout": layout}
    if layout == "camera_jogo":
        fw = np.median([f[2] for _, f in with_face]) * W
        cam_w = min(W * 0.5, fw * 3.6)
        cam_h = cam_w / (1080 / 700)
        cx, cy = info["cx"] * W, info["cy"] * H
        x = int(np.clip(cx - cam_w / 2, 0, W - cam_w))
        y = int(np.clip(cy - cam_h * 0.45, 0, H - cam_h))
        params["cam"] = (int(cam_w) // 2 * 2, int(cam_h) // 2 * 2, x, y)
        gh = H
        gw = int(gh * 1080 / 1220) // 2 * 2
        params["game"] = (gw, gh // 2 * 2, int((W - gw) / 2), 0)
    elif layout == "seguir":
        cw = int(min(W, H * 9 / 16)) // 2 * 2
        params["crop_w"], params["crop_h"] = cw, H // 2 * 2
        params["path"] = follow_path(samples, W, cw)
    elif layout == "falante":
        sp = fixed_sp if fixed_sp is not None else active_speaker(samples, strict=(forced not in ("seguir", "falante")))
        only = [(t, [f for f in fs if abs(f[0] + f[2] / 2 - sp) < 0.06]) for t, fs in samples]
        # enquadramento mais fechado (80% da altura) para o rosto de quem fala ficar maior
        ch = int(H * 0.8) // 2 * 2
        cw = int(ch * 9 / 16) // 2 * 2
        cys = [f[1] + f[3] / 2 for _, fs in only for f in fs]
        cy = float(np.median(cys)) * H if cys else H / 2
        params["layout"] = "seguir"
        params["falante"] = True
        params["speaker_x"] = sp
        params["crop_w"], params["crop_h"] = cw, ch
        params["crop_y"] = int(np.clip(cy - ch * 0.4, 0, H - ch))
        params["path"] = (follow_path(only, W, cw) if any(f for _, f in only)
                          else [(0.0, int(np.clip(sp * W - cw / 2, 0, W - cw)))])
    return params


def follow_path(samples, W, cw, rate=10):
    """Trajetória suave do corte horizontal seguindo o rosto principal."""
    if not samples:
        return [(0.0, (W - cw) / 2)]
    ts = np.array([t for t, _ in samples])
    xs = np.full(len(samples), np.nan)
    for k, (_, f) in enumerate(samples):
        if f:
            a = max(f, key=lambda q: q[2] * q[3])
            xs[k] = (a[0] + a[2] / 2) * W
    if np.all(np.isnan(xs)):
        xs[:] = W / 2
    good = ~np.isnan(xs)
    xs = np.interp(ts, ts[good], xs[good])
    grid = np.arange(0, ts[-1] + 1e-6, 1 / rate)
    gx = np.interp(grid, ts, xs)
    # zona morta + suavização: câmera "calma", sem tremer
    out, cur = [], gx[0]
    for v in gx:
        if abs(v - cur) > cw * 0.08:
            cur += (v - cur) * 0.12
        out.append(cur)
    out = np.convolve(np.pad(out, (5, 5), mode="edge"), np.ones(11) / 11, mode="valid")
    left = np.clip(out - cw / 2, 0, W - cw)
    return [(round(float(t), 2), int(x)) for t, x in zip(grid, left)]
