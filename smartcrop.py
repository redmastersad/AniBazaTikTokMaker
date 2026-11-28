"""Smart crop: follow the anime face with the 9:16 foreground window instead of always cropping the centre.

Pipeline: sample frames of every subclip (cv2, ~2 fps) -> detect faces with lbpcascade_animeface ->
pick one face per sample -> smooth the path (median + EMA + speed limit, hold when nothing is found) ->
reduce to a few keyframes -> a piecewise-linear ffmpeg `crop` x expression driven by `t`.

Everything is optional: no cv2, no cascade file, no faces -> None and the caller keeps the centre crop.
"""
from __future__ import annotations

import os
import statistics

APP_DIR = os.path.dirname(os.path.abspath(__file__))
CASCADE_FILE = os.path.join(APP_DIR, "lbpcascade_animeface.xml")

SAMPLE_FPS = 2.0
MAX_KEYS = 30          # keyframes over the whole clip (keeps the filter expression short)
STEP_GAP = 0.04        # seconds: a jump cut between two subclips is a near-vertical step


# ---------------------------------------------------------------- path maths (pure python)

def pick_faces(per_sample: list[list[tuple[float, float]]]) -> list[float | None]:
    """per_sample[i] = [(cx, area), ...] normalised 0..1 face centres. Picks one centre per sample:
    the largest face, but a face close to the previously followed one wins unless it is much smaller
    (so the crop does not jump between two characters on every frame)."""
    out: list[float | None] = []
    prev: float | None = None
    for faces in per_sample:
        if not faces:
            out.append(None)
            continue
        biggest = max(a for _, a in faces)
        cands = [(cx, a) for cx, a in faces if a >= 0.45 * biggest]
        if prev is not None:
            cx = min(cands, key=lambda f: abs(f[0] - prev))[0]
        else:
            cx = max(cands, key=lambda f: f[1])[0]
        out.append(cx)
        prev = cx
    return out


def _median_filter(vals: list[float], k: int = 5) -> list[float]:
    h = k // 2
    return [statistics.median(vals[max(0, i - h):i + h + 1]) for i in range(len(vals))]


def smooth_path(samples: list[float | None], dt: float = 1 / SAMPLE_FPS, alpha: float = 0.35,
                max_speed: float = 0.22, dead_zone: float = 0.03, default: float = 0.5) -> list[float]:
    """Raw per-sample face centres (None = no face) -> smooth crop-centre path of the same length.
    Gaps are held (the previous value is kept; leading gaps take the first detection), then
    median(5) -> EMA -> speed limit (max_speed = fraction of the frame width per second) -> dead zone."""
    if not samples:
        return []
    known = [s for s in samples if s is not None]
    if not known:
        return [default] * len(samples)
    filled, last = [], known[0]
    for s in samples:
        last = s if s is not None else last
        filled.append(last)
    med = _median_filter(filled)
    out, cur = [], med[0]
    for target in med:
        ema = cur + alpha * (target - cur)
        if abs(target - cur) < dead_zone:
            ema = cur                                   # tiny wobble: stay put
        step = max(-max_speed * dt, min(max_speed * dt, ema - cur))
        cur = max(0.0, min(1.0, cur + step))
        out.append(cur)
    return out


def simplify(points: list[tuple[float, float]], tol: float) -> list[tuple[float, float]]:
    """Ramer-Douglas-Peucker on (t, x): drops keyframes that linear interpolation reproduces within tol."""
    if len(points) <= 2:
        return list(points)
    (t0, x0), (t1, x1) = points[0], points[-1]
    worst, idx = -1.0, 0
    for i in range(1, len(points) - 1):
        t, x = points[i]
        ref = x0 + (x1 - x0) * ((t - t0) / (t1 - t0) if t1 != t0 else 0)
        d = abs(x - ref)
        if d > worst:
            worst, idx = d, i
    if worst <= tol:
        return [points[0], points[-1]]
    return simplify(points[:idx + 1], tol)[:-1] + simplify(points[idx:], tol)


def build_keyframes(paths: list[list[float]], durations: list[float], dt: float = 1 / SAMPLE_FPS,
                    max_keys: int = MAX_KEYS, static_tol: float = 0.04) -> list[tuple[float, float]]:
    """One smoothed path per subclip -> keyframes (t, cx) on the concatenated timeline.
    A subclip whose path barely moves becomes one static value; a cut between subclips is a step."""
    keys: list[tuple[float, float]] = []
    for tol in (0.012, 0.02, 0.03, 0.045, 0.07, 0.1, 0.15, 0.3, 1.0):
        keys = []
        offset = 0.0
        for path, dur in zip(paths, durations):
            if path:
                if max(path) - min(path) < static_tol:
                    m = statistics.median(path)
                    pts = [(offset, m), (offset + dur, m)]
                else:
                    pts = [(offset + min(i * dt, dur), x) for i, x in enumerate(path)]
                    pts = simplify(pts + [(offset + dur, path[-1])], tol)
                    pts[0] = (offset, pts[0][1])
            else:
                pts = [(offset, 0.5), (offset + dur, 0.5)]
            if keys:                                     # hard cut: jump instead of a slow pan across the cut
                keys.append((max(keys[-1][0], pts[0][0] - STEP_GAP), keys[-1][1]))
            keys.extend(pts)
            offset += dur
        keys = _dedupe(keys)
        if len(keys) <= max_keys:
            return keys
    return keys[:1]


def _dedupe(keys):
    out: list[tuple[float, float]] = []
    for t, x in keys:
        if out and abs(out[-1][0] - t) < 1e-6 and abs(out[-1][1] - x) < 1e-6:
            continue
        if len(out) >= 2 and abs(out[-1][1] - x) < 1e-6 and abs(out[-2][1] - x) < 1e-6:
            out[-1] = (t, x)                             # collinear flat run: stretch the last point
            continue
        out.append((t, x))
    return out


def center_expr(keys: list[tuple[float, float]]) -> str:
    """Piecewise-linear x(t) (0..1) as a sum of clipped ramps: x0 + sum (xi - xi-1) * clip((t-ti-1)/(ti-ti-1), 0, 1)."""
    if not keys:
        return "0.5"
    expr = f"{keys[0][1]:.3f}"
    for (t0, x0), (t1, x1) in zip(keys, keys[1:]):
        d = x1 - x0
        if abs(d) < 5e-4:
            continue
        if t1 - t0 < 1e-3:                               # zero-length step
            expr += f"+({d:.3f})*gte(t,{t1:.2f})"
        else:
            expr += f"+({d:.3f})*clip((t-{t0:.2f})/{t1 - t0:.2f},0,1)"
    return expr


def crop_x_expr(keys: list[tuple[float, float]]) -> str:
    """ffmpeg `crop` x for an `iw`-wide input and an `ow`-wide window centred on the face path."""
    return f"clip(({center_expr(keys)})*iw-ow/2,0,iw-ow)"


def is_static_centre(keys: list[tuple[float, float]]) -> bool:
    return not keys or all(abs(x - 0.5) < 0.01 for _, x in keys)


# ---------------------------------------------------------------- detection (cv2)

def detect_subclip(cap, cascade, start: float, end: float, fps: float = SAMPLE_FPS, cancel=None):
    """Returns per-sample [(cx, area)] for [start, end) with cx/area normalised to the frame size."""
    import cv2
    samples, n = [], max(1, int((end - start) * fps))
    for i in range(n):
        if cancel is not None and cancel.is_set():
            break
        cap.set(cv2.CAP_PROP_POS_MSEC, (start + i / fps) * 1000.0)
        ok, frame = cap.read()
        if not ok or frame is None:
            samples.append([])
            continue
        h, w = frame.shape[:2]
        if w > 640:
            frame = cv2.resize(frame, (640, max(1, int(h * 640.0 / w))))
        gray = cv2.equalizeHist(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY))
        fh, fw = gray.shape[:2]
        found = cascade.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5, minSize=(max(24, fw // 40),) * 2)
        samples.append([((x + bw / 2) / fw, (bw * bh) / float(fw * fh)) for (x, y, bw, bh) in found])
    return samples


def plan_crop(video_path: str, subclips: list, mirror: bool = False, cancel=None) -> list[tuple[float, float]] | None:
    """Keyframes (t, cx 0..1 in the picture as it will be cropped, i.e. after the mirror) or None for the
    plain centre crop (cv2/cascade missing, nothing detected, any error)."""
    try:
        import cv2
        if not os.path.exists(CASCADE_FILE):
            return None
        cascade = cv2.CascadeClassifier(CASCADE_FILE)
        if cascade.empty():
            return None
        cap = cv2.VideoCapture(video_path)
        if not cap.isOpened():
            return None
    except Exception as e:  # ImportError, cv2.error...
        print(f"Smart crop unavailable: {e}")
        return None
    try:
        paths, durations, found = [], [], 0
        for start, end in subclips:
            per = detect_subclip(cap, cascade, start, end, cancel=cancel)
            raw = pick_faces(per)
            found += sum(1 for r in raw if r is not None)
            if mirror:
                raw = [None if r is None else 1.0 - r for r in raw]
            paths.append(smooth_path(raw))
            durations.append(end - start)
        total = sum(len(p) for p in paths)
        if not found or found < max(2, 0.1 * total):    # a stray false positive is not a reason to pan
            return None
        keys = build_keyframes(paths, durations)
        return None if is_static_centre(keys) else keys
    except Exception as e:
        print(f"Smart crop failed, using the centre: {e}")
        return None
    finally:
        cap.release()
