"""Keeps the game character in the picture when the gameplay is cropped.

The 9:16 layout shows the gameplay as a narrow vertical slice of the 16:9
stream. A fixed centre slice cuts the character out whenever it stands left or
right of the middle. This module looks for the player character and gives the
renderer a crop that follows it.

How the character is found: people are detected in sampled frames (OpenCV's
built-in person detector, no download). The streamer's own body inside the
facecam is masked out. In a third-person game the camera follows the player, so
the character sits at a fairly steady place on screen while pedestrians come
and go; the person who stays put the longest is taken as the character.

Result of track():
  {"mode": "pan",  "keys": [(t, left_x), ...]}  slice follows the character
  {"mode": "safe"}                               nobody found: show a wide view
                                                 (about 72% of the picture
                                                 width) instead of the narrow
                                                 slice, so the character is
                                                 almost certainly still there
"""
import subprocess

import numpy as np

from .hub import hub

SAMPLE_EVERY = 1.5         # seconds between analysed frames
DET_W, DET_H = 960, 540
MAX_KEYS = 24              # keyframes in the pan path (keeps the ffmpeg filter short)
SLICE_FRAC = 1080 / 1152 * 720 / 1280   # slice width / frame width for 16:9 (= 0.527)

_hog = None


def _get_hog():
    global _hog
    if _hog is None:
        import cv2
        _hog = cv2.HOGDescriptor()
        _hog.setSVMDetector(cv2.HOGDescriptor_getDefaultPeopleDetector())
    return _hog


def _frames(path):
    r = subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(path),
         "-vf", f"fps=1/{SAMPLE_EVERY},scale={DET_W}:{DET_H},format=gray",
         "-f", "rawvideo", "pipe:1"], capture_output=True)
    data = np.frombuffer(r.stdout, dtype=np.uint8)
    n = data.size // (DET_W * DET_H)
    return data[: n * DET_W * DET_H].reshape(n, DET_H, DET_W)


def _people_in(gray, mask):
    """People in one frame as (cx, cy, w, h) normalised, outside the mask box."""
    hog = _get_hog()
    rects, weights = hog.detectMultiScale(gray, winStride=(8, 8), padding=(8, 8),
                                          scale=1.06)
    out = []
    for (x, y, w, h), wt in zip(rects, np.ravel(weights)):
        if wt < 0.6:
            continue
        cx, cy = (x + w / 2) / DET_W, (y + h / 2) / DET_H
        if mask and mask[0] <= cx <= mask[2] and mask[1] <= cy <= mask[3]:
            continue                      # that's the streamer in the facecam
        out.append((cx, cy, w / DET_W, h / DET_H))
    return out


def facecam_mask(facecam, src_w, src_h, grow=2.2):
    """Normalised (x0, y0, x1, y1) box covering the facecam, grown a lot so the
    streamer's shoulders and body are covered too."""
    if not facecam:
        return None
    x, y, w, h = facecam
    cx, cy = (x + w / 2) / src_w, (y + h / 2) / src_h
    hw, hh = w * grow / 2 / src_w, h * grow / 2 / src_h
    return (cx - hw, cy - hh, cx + hw, cy + hh)


def pick_character(per_frame, tol_x=0.10, tol_y=0.16):
    """per_frame: list (one entry per sampled frame) of people lists.

    Returns (cluster centre cx, cy, per-frame x or None) for the person who
    stays at about the same screen position in the most frames, or None.
    """
    n = len(per_frame)
    pts = [(i, cx, cy, w, h) for i, fs in enumerate(per_frame) for (cx, cy, w, h) in fs]
    if not pts:
        return None
    arr = np.array(pts)
    need = max(3, int(0.25 * n))
    best, best_score = None, 0.0
    for p in arr:
        near = arr[(abs(arr[:, 1] - p[1]) < tol_x) & (abs(arr[:, 2] - p[2]) < tol_y)]
        hits = len(set(near[:, 0].astype(int)))
        if hits < need:
            continue
        size = float(np.median(near[:, 4]))                 # bigger = nearer = the player
        score = hits * (0.7 + size)
        if score > best_score:
            best, best_score = near, score
    if best is None:
        return None
    ccx, ccy = float(np.median(best[:, 1])), float(np.median(best[:, 2]))
    # Follow that person frame by frame (so a character that walks across the
    # screen is still followed): start at the frame that fits the cluster best
    # and chain outwards, each time taking the person nearest the last position.
    def nearest(fs, x, y, jump_x=0.18, jump_y=0.25):
        c = [f for f in fs if abs(f[0] - x) < jump_x and abs(f[1] - y) < jump_y]
        return min(c, key=lambda f: abs(f[0] - x) + 0.5 * abs(f[1] - y)) if c else None

    seed = None
    for i, fs in enumerate(per_frame):
        f = nearest(fs, ccx, ccy, tol_x, tol_y)
        if f and (seed is None or abs(f[0] - ccx) < abs(seed[1][0] - ccx)):
            seed = (i, f)
    xs = [None] * n
    xs[seed[0]] = seed[1][0]
    for order in (range(seed[0] + 1, n), range(seed[0] - 1, -1, -1)):
        px, py = seed[1][0], seed[1][1]
        for i in order:
            f = nearest(per_frame[i], px, py)
            if f:
                xs[i] = f[0]
                px, py = f[0], f[1]
    return ccx, ccy, xs


def build_keys(xs, src_w, src_h, every=SAMPLE_EVERY, game_h=1152):
    """Per-frame character x (None = missed) -> [(t, slice_left_px)] with gaps
    filled, smoothed so the picture glides instead of jumping."""
    n = len(xs)
    idx = [i for i, v in enumerate(xs) if v is not None]
    if not idx:
        return None
    full = np.interp(np.arange(n), idx, [xs[i] for i in idx])    # fills gaps, holds ends
    k = 5                                                        # moving average
    pad = np.pad(full, (k // 2, k // 2), mode="edge")
    smooth = np.convolve(pad, np.ones(k) / k, mode="valid")
    slice_w = src_h * 1080 / game_h
    left = np.clip(smooth * src_w - slice_w / 2, 0, max(src_w - slice_w, 0))
    keys = [(i * every, float(left[i])) for i in range(n)]
    if len(keys) > MAX_KEYS:
        step = int(np.ceil(len(keys) / MAX_KEYS))
        keys = keys[::step] + ([keys[-1]] if (len(keys) - 1) % step else [])
    return keys


def pan_expr(keys):
    """ffmpeg expression for the slice's left edge as a function of time t."""
    if len(keys) == 1:
        return f"{keys[0][1]:.1f}"
    expr = f"{keys[-1][1]:.1f}"
    for (t0, x0), (t1, x1) in reversed(list(zip(keys, keys[1:]))):
        seg = f"{x0:.1f}+({x1 - x0:.1f})*(t-{t0:.2f})/{max(t1 - t0, 0.01):.2f}"
        expr = f"if(lt(t,{t1:.2f}),{seg},{expr})"
    return expr


def track(path, facecam, src_w, src_h, game_h=1152):
    """Decide how to crop the gameplay. Never raises: on any problem the
    renderer gets the safe wide view."""
    try:
        frames = _frames(path)
        if len(frames) < 3:
            return {"mode": "safe"}
        mask = facecam_mask(facecam, src_w, src_h)
        per_frame = [_people_in(f, mask) for f in frames]
        found = pick_character(per_frame)
        if found is None:
            hub.log("character not found, using the default gameplay view")
            return {"mode": "safe"}
        keys = build_keys(found[2], src_w, src_h, game_h=game_h)
        if not keys:
            return {"mode": "safe"}
        hub.log(f"following the character ({sum(v is not None for v in found[2])}"
                f"/{len(frames)} frames)")
        return {"mode": "pan", "keys": keys}
    except ImportError:
        return {"mode": "safe"}
    except Exception as e:
        hub.log(f"character tracking failed ({e}), using the wide gameplay view", "", "warn")
        return {"mode": "safe"}
