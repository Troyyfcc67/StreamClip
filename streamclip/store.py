"""Clips live in clips/<id>/{final.mp4, source.mp4, meta.json}. No database needed.

source.mp4 is the wider recording around the moment (kept so a clip can be
re-cut and re-rendered with a new title or new start/end). meta.json holds
everything needed for that: the chosen window, the words with timestamps,
the facecam box and the title ideas.
"""
import json
import shutil
import threading
from datetime import datetime
from pathlib import Path

_lock = threading.RLock()     # meta.json is written by the pipeline, the editor
                              # and the poster threads: never let them clobber each other


def write_meta(clip_dir, meta):
    with _lock:
        p = Path(clip_dir) / "meta.json"
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(p)


def read_meta(clip_dir):
    with _lock:
        return json.loads((Path(clip_dir) / "meta.json").read_text(encoding="utf-8"))


def patch_meta(clip_dir, fields):
    """Re-read meta.json and change only `fields` (None value = remove key)."""
    with _lock:
        meta = read_meta(clip_dir)
        for k, v in fields.items():
            if v is None:
                meta.pop(k, None)
            else:
                meta[k] = v
        write_meta(clip_dir, meta)
        return meta


def clip_dir(output_dir, clip_id):
    """The folder of a clip, or None if the id is bad / unknown."""
    d = Path(output_dir) / str(clip_id)
    if d.parent != Path(output_dir) or not (d / "meta.json").exists():
        return None
    return d


def list_clips(output_dir):
    clips = []
    for d in Path(output_dir).iterdir():
        meta = d / "meta.json"
        if d.is_dir() and meta.exists() and (d / "final.mp4").exists():
            try:
                with _lock:
                    item = json.loads(meta.read_text(encoding="utf-8"))
                item.pop("words", None)          # big and only needed server-side
                item.pop("chat", None)
                item["size_mb"] = round((d / "final.mp4").stat().st_size / 1e6, 1)
                item["editable"] = (d / "source.mp4").exists() and "edit" in item
                item["has_original"] = (d / "original.mp4").is_file()
                clips.append(item)
            except (json.JSONDecodeError, OSError):
                pass
    clips.sort(key=lambda c: c["created"], reverse=True)
    return clips


def update_clip(output_dir, clip_id, fields):
    d = clip_dir(output_dir, clip_id)
    if d is None:
        return None
    return patch_meta(d, {k: fields[k] for k in ("status", "title", "caption", "custom_tags") if k in fields})


def clear_busy(output_dir):
    """After a restart nothing is rendering or posting any more."""
    for d in Path(output_dir).iterdir():
        if (d / "meta.json").exists():
            try:
                meta = read_meta(d)
                if meta.get("busy"):
                    patch_meta(d, {"busy": None})
            except (OSError, ValueError):
                pass


def delete_clip(output_dir, clip_id):
    d = clip_dir(output_dir, clip_id)
    if d is None:
        return False
    shutil.rmtree(d, ignore_errors=True)
    return True


def cleanup_old_clips(output_dir, max_age_hours=2.0):
    """Delete clips older than max_age_hours (0 = disabled). Skips busy/queued clips."""
    if not max_age_hours or float(max_age_hours) <= 0:
        return 0
    cutoff = datetime.now().timestamp() - float(max_age_hours) * 3600.0
    removed = 0
    out = Path(output_dir)
    if not out.exists():
        return 0
    for d in list(out.iterdir()):
        if not d.is_dir():
            continue
        meta_p = d / "meta.json"
        if not meta_p.exists():
            continue
        try:
            meta = read_meta(d)
            if meta.get("busy") or meta.get("auto_queued"):
                continue
            created = meta.get("created")
            ts = datetime.fromisoformat(created).timestamp() if created else meta_p.stat().st_mtime
            if ts < cutoff:
                shutil.rmtree(d, ignore_errors=True)
                removed += 1
        except (OSError, ValueError):
            pass
    return removed
