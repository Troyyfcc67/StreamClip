"""Finds the streamer's facecam in a clip so it can be shown on top.

Samples frames from the whole clip and looks for faces everywhere in the
picture. A real facecam is a face that keeps showing up in roughly the same
place (it may move a little: the streamer leans, turns, nods), so the group of
detections that stays put the longest wins. Faces of game characters come and
go, so they lose. Faces near the edges/corners, where overlays live, get a
small bonus over faces in the middle of the picture.

Detectors, best first:
  1. YuNet (OpenCV's small neural face detector). It finds turned, tilted and
     small faces the old method misses. Its 230 KB model file is downloaded
     once into streamclip/models/. If that download is blocked, step 2 is used.
  2. Haar cascades (bundled with OpenCV, no download), two variants combined.

The box that was found is remembered per channel in facecam_cache.json, so a
clip where the streamer happens to be off camera still gets the right box.
Returns [x, y, w, h] in source pixels, or None when there is no facecam at all.
"""
import json
import subprocess
from pathlib import Path

import numpy as np

from .hub import hub

_cascades = None
_yunet = None
_yunet_failed = False
_last_good = {}          # channel -> last box that worked
_cache_loaded = False

SAMPLE_FPS = 0.6         # one frame every ~1.7 s (about 35 frames per clip)
DET_W, DET_H = 960, 540  # detection size: bigger than before so small facecams count

MODEL_DIR = Path(__file__).parent / "models"
MODEL_FILE = MODEL_DIR / "face_detection_yunet_2023mar.onnx"
MODEL_URLS = [
    "https://github.com/opencv/opencv_zoo/raw/main/models/face_detection_yunet/"
    "face_detection_yunet_2023mar.onnx",
    "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/"
    "face_detection_yunet/face_detection_yunet_2023mar.onnx",
]


def _probe(path):
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True)
    w, h = r.stdout.strip().split(",")[:2]
    return int(w), int(h)


def _frames(path):
    """Sampled frames as BGR images, DET_W x DET_H."""
    r = subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(path),
         "-vf", f"fps={SAMPLE_FPS},scale={DET_W}:{DET_H}",
         "-pix_fmt", "bgr24", "-f", "rawvideo", "pipe:1"], capture_output=True)
    data = np.frombuffer(r.stdout, dtype=np.uint8)
    size = DET_W * DET_H * 3
    n = data.size // size
    return data[: n * size].reshape(n, DET_H, DET_W, 3)


# ---- detectors ---------------------------------------------------------------
def _get_yunet():
    """YuNet detector, or None if opencv is too old / the model can't be had."""
    global _yunet, _yunet_failed
    if _yunet is not None or _yunet_failed:
        return _yunet
    try:
        import cv2
        if not hasattr(cv2, "FaceDetectorYN"):
            raise RuntimeError("this OpenCV has no FaceDetectorYN")
        if not MODEL_FILE.exists() or MODEL_FILE.stat().st_size < 100_000:
            import requests
            MODEL_DIR.mkdir(parents=True, exist_ok=True)
            data = None
            for url in MODEL_URLS:
                try:
                    r = requests.get(url, timeout=60)
                    if r.ok and len(r.content) > 100_000:
                        data = r.content
                        break
                except Exception:
                    continue
            if data is None:
                raise RuntimeError("could not download the face model")
            MODEL_FILE.write_bytes(data)
            hub.log("downloaded the face-detection model (one time)")
        _yunet = cv2.FaceDetectorYN.create(str(MODEL_FILE), "", (DET_W, DET_H), 0.6, 0.3, 50)
    except Exception as e:
        _yunet_failed = True
        hub.log(f"YuNet face model unavailable ({e}); using the older face finder", "", "warn")
    return _yunet


def _get_cascades():
    global _cascades
    if _cascades is None:
        import cv2
        found = []
        for name in ("haarcascade_frontalface_default.xml", "haarcascade_frontalface_alt2.xml"):
            c = cv2.CascadeClassifier(cv2.data.haarcascades + name)
            if not c.empty():
                found.append(c)
        if not found:
            raise RuntimeError(
                f"OpenCV {cv2.__version__} has no face model. Run: "
                "pip install \"opencv-python-headless>=4.8,<5\"")
        _cascades = found
    return _cascades


def _faces_in(frame_bgr):
    """All faces in one frame as (cx, cy, w, h), normalised 0..1."""
    import cv2
    out = []
    det = _get_yunet()
    if det is not None:
        det.setInputSize((DET_W, DET_H))
        _, faces = det.detect(frame_bgr)
        if faces is not None:
            for f in faces:
                x, y, w, h = [float(v) for v in f[:4]]
                if w >= 14 and h >= 14:
                    out.append(((x + w / 2) / DET_W, (y + h / 2) / DET_H, w / DET_W, h / DET_H))
        return out
    gray = cv2.equalizeHist(cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2GRAY))
    for cas in _get_cascades():
        for (x, y, w, h) in cas.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=5,
                                                 minSize=(30, 30)):
            out.append(((x + w / 2) / DET_W, (y + h / 2) / DET_H, w / DET_W, h / DET_H))
    return out


# ---- choosing the facecam among all detections --------------------------------
def pick_stable(per_frame, n_frames, tol_x=0.09, tol_y=0.13):
    """per_frame: one list of (cx, cy, w, h) per sampled frame.

    Returns the median (cx, cy, w, h) of the group of faces that sits at about
    the same spot in the most frames, or None. Groups near an edge/corner are
    favoured a little because overlays live there; a face in the middle of the
    picture needs to be clearly more persistent to win.
    """
    pts = []                                  # (frame index, cx, cy, w, h)
    for i, faces in enumerate(per_frame):
        for (cx, cy, w, h) in faces:
            pts.append((i, cx, cy, w, h))
    if not pts:
        return None
    arr = np.array(pts)
    need = max(3, int(0.25 * n_frames))
    best, best_score = None, 0.0
    for p in arr:
        near = arr[(abs(arr[:, 1] - p[1]) < tol_x) & (abs(arr[:, 2] - p[2]) < tol_y)]
        frames_hit = len(set(near[:, 0].astype(int)))      # one vote per frame
        if frames_hit < need:
            continue
        cx, cy = np.median(near[:, 1]), np.median(near[:, 2])
        edge = min(cx, 1 - cx, cy, 1 - cy)                  # distance to nearest edge
        bonus = 1.25 if edge < 0.30 else 1.0
        score = frames_hit * bonus
        if score > best_score:
            best, best_score = near, score
    if best is None:
        return None
    return tuple(np.median(best[:, 1:], axis=0))


def find_face(path):
    """Median face box (normalised 0..1: cx, cy, w, h) or None."""
    frames = _frames(path)
    if len(frames) < 3:
        return None
    per_frame = [_faces_in(f) for f in frames]
    return pick_stable(per_frame, len(frames))


def box_from_face(face, src_w, src_h, zoom, aspect):
    """Crop rectangle around the face with the output aspect ratio (w / h)."""
    cx, cy, fw, _ = face
    w = min(fw * src_w * zoom, src_w)
    h = w / aspect
    if h > src_h:
        h = src_h
        w = h * aspect
    x = cx * src_w - w / 2
    y = cy * src_h - h * 0.45          # face sits a little above the middle
    x = min(max(x, 0), src_w - w)
    y = min(max(y, 0), src_h - h)
    return [int(x) // 2 * 2, int(y) // 2 * 2, int(w) // 2 * 2, int(h) // 2 * 2]


# ---- remembering the box between clips and restarts ----------------------------
def _cache_path(clip_path):
    return Path(clip_path).resolve().parent.parent / "facecam_cache.json"


def _load_cache(clip_path):
    global _cache_loaded
    if _cache_loaded:
        return
    _cache_loaded = True
    try:
        data = json.loads(_cache_path(clip_path).read_text(encoding="utf-8"))
        for ch, box in data.items():
            if isinstance(box, list) and len(box) == 4:
                _last_good.setdefault(ch, box)
    except (OSError, ValueError):
        pass


def _save_cache(clip_path):
    try:
        _cache_path(clip_path).write_text(json.dumps(_last_good), encoding="utf-8")
    except OSError:
        pass


def detect(path, channel, zoom=2.4, aspect=1080 / 768):
    cacheable = bool(channel) and channel.lower() not in ("vod", "url", "demo")
    try:
        if cacheable:
            _load_cache(path)
            if channel in _last_good:
                return _last_good[channel]
        src_w, src_h = _probe(path)
        if src_h > src_w:
            # Already a vertical clip/Short: keep full-frame vertical instead of splitting out a corner cam.
            return None
        face = find_face(path)
        if face:
            box = box_from_face(face, src_w, src_h, zoom, aspect)
            if cacheable:
                _last_good[channel] = box
                _save_cache(path)
            hub.log(f"facecam found at x={box[0]} y={box[1]} ({box[2]}x{box[3]})", channel)
            return box
        hub.log("no facecam found, using full/blurred layout", channel)
    except ImportError:
        hub.log("facecam detection needs opencv: pip install opencv-python-headless", channel, "warn")
    except Exception as e:                               # never let this kill a clip
        hub.log(f"facecam detection failed ({e}), using the blurred layout", channel, "warn")
    return None
