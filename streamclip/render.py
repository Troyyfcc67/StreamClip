"""Renders a clip's final.mp4 from its kept source.mp4 + meta.json.

Used by the pipeline for every new clip and by the dashboard editor when
you change the title or move the start/end, so both always look the same.
"""
from pathlib import Path

from . import captions, character, clipper, store
from . import facecam as facecam_mod
from .hub import hub
from .transcribe import Word

MAX_LEN = 90.0       # Facebook Reels stop at 90 s
MIN_LEN = 3.0


def words_in(meta, start, end):
    """The clip's words, shifted so 0 = the clip's first frame."""
    out = []
    for s, e, t in meta.get("words", []):
        if e > start + 0.05 and s < end:
            out.append(Word(max(s - start, 0.0), min(e, end) - start, t))
    return out


def clamp_window(start, end, source_len):
    if source_len <= MIN_LEN:
        return 0.0, source_len
    start = max(0.0, min(float(start), source_len - MIN_LEN))
    end = max(start + MIN_LEN, min(float(end), source_len))
    if end - start > MAX_LEN:
        end = start + MAX_LEN
    return round(start, 2), round(end, 2)


def render_clip(cfg, clip_dir, meta, stage=None):
    """Cut source.mp4 to meta['edit'] and render final.mp4 with meta['title'].
    Returns the meta fields that changed. The old final.mp4 keeps playing
    until the new one is completely done."""
    clip_dir = Path(clip_dir)
    c = cfg["clip"]
    channel = meta.get("channel", "")
    src = clip_dir / "source.mp4"
    start, end = meta["edit"]["start"], meta["edit"]["end"]
    raw = clip_dir / "raw.mp4"
    say = stage or (lambda text: None)

    say(f"{channel}: cutting {start:.0f}-{end:.0f} s")
    clipper.cut(src, start, end - start, raw)
    try:
        placement = meta.get("placement") or meta
        facecam = placement.get("facecam")
        facecam_out = placement.get("facecam_out")
        game_out = placement.get("game_out")
        face_h = int(c.get("face_height", clipper.FACE_H))
        layout_mode = "custom" if meta.get("placement") else c.get("layout_mode", "facecam_top")
        use_fc = facecam if (layout_mode not in ("blurred", "gameplay_only", "caption_bar", "wide_zoom") or (layout_mode == "custom" and facecam_out)) else None
        game = None
        if use_fc or (layout_mode == "custom" and game_out):
            if placement.get("game_crop"):
                game = {"mode": "custom", "box": placement["game_crop"]}
            else:
                view = c.get("untracked_view", "fill")
                if c.get("track_character", False):
                    say(f"{channel}: finding the game character")
                    sw, sh = facecam_mod._probe(raw)
                    game = character.track(raw, use_fc, sw, sh, game_h=1920 - face_h)
                    game["view"] = view
                else:
                    game = {"mode": "safe", "view": view}
        say(f"{channel}: rendering '{meta.get('title', '')}'")
        cap_y = max(80, min(1820, clipper.caption_y_for(use_fc, face_h, layout_mode, facecam_out, game_out) + int(c.get("caption_y_offset", 0) or 0)))
        tit_y = max(120, min(1760, clipper.title_y_for(use_fc, face_h, layout_mode, facecam_out, game_out) + int(c.get("title_y_offset", 0) or 0)))
        ass = captions.build_ass(
            words_in(meta, start, end), meta.get("title", ""),
            cap_y,
            title_font=c.get("title_font", "Anton"),
            caption_font=c.get("caption_font", "Arial"),
            title_y=tit_y,
            face_h=face_h if (use_fc and layout_mode == "facecam_top") else None,
            title_seconds=float(c.get("title_seconds", 0) or 0),
            duration=end - start,
            caption_style=c.get("caption_style", "highlight"),
            caption_size=int(c.get("caption_size", 100) or 100),
            caption_case=c.get("caption_case", "style"),
            caption_words=int(c.get("caption_words", 0) or 0),
            caption_color=c.get("caption_color", ""),
            caption_highlight=c.get("caption_highlight", ""),
            caption_outline=c.get("caption_outline", "auto"),
            title_style=meta.get("title_style") or c.get("title_style", "reference"),
            layout_mode=layout_mode)
        logo = {
            "enabled": c.get("logo_enabled", True),
            "x": int(c.get("logo_x", 50)),
            "y": int(c.get("logo_y", 14)),
            "scale": int(c.get("logo_scale", 55)),
        }
        cues = []
        if meta.get("auto_sfx", c.get("vine_boom", True)):
            for cue in (meta.get("sfx_cues") or []):
                t = cue.get("time")
                if t is not None and start <= float(t) <= end:
                    cues.append({"id": cue.get("id", "sfx_22"), "time": round(float(t) - start, 2)})
            for t in (meta.get("boom_times") or []):
                if start <= float(t) <= end:
                    cues.append({"id": "vine_boom", "time": round(float(t) - start, 2)})
        for cue in (meta.get("manual_sfx") or []):
            t = cue.get("time")
            if t is not None and start <= float(t) <= end:
                cues.append({"id": cue.get("id"), "time": round(float(t) - start, 2)})

        cam_segs = []
        for s in (meta.get("cam_segments") or []):
            s0 = max(0.0, float(s.get("start", 0)) - start)
            s1 = min(end - start, float(s.get("end", 0)) - start)
            if s1 > s0 + 0.1:
                cam_segs.append({"start": round(s0, 2), "end": round(s1, 2), "mode": s.get("mode", "facecam_zoom")})

        music = meta.get("music") or {}
        clipper.render_final(clip_dir, ass, use_fc, game, c["preset"], face_h,
                             "final_new.mp4", layout_mode=layout_mode, logo=logo,
                             facecam_out=facecam_out, game_out=game_out,
                             crop_fit=c.get("crop_fit", "fill"), sfx_cues=cues,
                             cam_segments=cam_segs, music=clipper.music_path(music.get("track"), clip_dir),
                             music_volume=music.get("volume", 0.18))
        (clip_dir / "final_new.mp4").replace(clip_dir / "final.mp4")
    finally:
        raw.unlink(missing_ok=True)
        (clip_dir / "final_new.mp4").unlink(missing_ok=True)
    (clip_dir / "ig.mp4").unlink(missing_ok=True)       # the Meta upload copy is stale now
    return {"rev": int(meta.get("rev", 0)) + 1, "length": round(end - start, 1)}


def rerender(cfg, clip_dir, title=None, start=None, end=None, manual_sfx=None, cam_segments=None,
             editor_fields=None):
    """Dashboard edit: save the new title / window / SFX / zoom segments and render again."""
    clip_dir = Path(clip_dir)
    meta = store.read_meta(clip_dir)
    fields = dict(editor_fields or {})
    if title is not None:
        fields["title"] = title
    if manual_sfx is not None:
        fields["manual_sfx"] = manual_sfx
    if cam_segments is not None:
        fields["cam_segments"] = cam_segments
    if start is not None or end is not None:
        e = meta["edit"]
        s2, e2 = clamp_window(e["start"] if start is None else start,
                              e["end"] if end is None else end, e["source_len"])
        fields["edit"] = dict(e, start=s2, end=e2)
    meta.update(fields)
    try:
        changed = render_clip(cfg, clip_dir, meta)
        store.patch_meta(clip_dir, dict(fields, **changed, busy=None))
        hub.log(f"re-rendered '{meta.get('title')}' "
                f"({meta['edit']['end'] - meta['edit']['start']:.0f} s)", meta.get("channel", ""))
    except Exception as e:
        store.patch_meta(clip_dir, {"busy": None, "busy_error": f"render failed: {str(e)[-300:]}"})
        hub.log(f"re-render failed: {e}", meta.get("channel", ""), "error")
