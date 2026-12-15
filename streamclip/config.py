import copy
import os
import sys

if sys.version_info < (3, 11):
    sys.exit("streamclip needs Python 3.11 or newer.")

import json
import tomllib
from pathlib import Path

DEFAULTS = {
    "general": {"output_dir": "clips", "buffer_dir": "buffer", "buffer_minutes": 8, "clip_retain_hours": 2.0},
    "stream": {"quality": "1080p60,1080p,best", "segment_seconds": 10},
    "spike": {
        "window_seconds": 20,
        "baseline_minutes": 10,
        "multiplier": 3.0,
        "min_messages": 12,
        "warmup_minutes": 3,
        "cooldown_seconds": 90,
    },
    "clip": {"pre_seconds": 45, "post_seconds": 15, "preset": "veryfast",
             "min_seconds": 10, "max_seconds": 60,
             # extra footage kept around the moment so the AI sees the lead-up
             # and the aftermath, and so you can move the start/end later
             "extra_before": 20, "extra_after": 15,
             "auto_facecam": True, "face_zoom": 2.6, "track_character": False,
             "face_height": 720,        # facecam strip height (of 1920)
             "title_seconds": 0,        # 0 = title stays the whole clip
             "untracked_view": "fill",  # gameplay framing: "fill" (edge-to-edge, no blur) or "wide" (72% on blur)
             "crop_fit": "fill",        # manual 9:16 box fit: "fill" (no black bars) or "fit" (keep exact source cut)
             "title_font": "Anton", "caption_font": "Arial",
             "caption_style": "highlight",
             "caption_size": 100,       # % scale (60-160)
             "caption_case": "style",   # style | upper | lower | sentence
             "caption_words": 0,        # 0 = style default, 1-5 = words per chunk
             "caption_color": "",       # hex override e.g. #FFFFFF
             "caption_highlight": "",   # hex override e.g. #FFFF00
             "caption_outline": "auto", # auto | on | off
             "title_style": "reference",# reference | white_pill | yellow_pop | red_alert | neon_cyan | lime_pop | purple_pill | black_pill | gold_rush | hot_pink | crimson_pill | minimal | none
             "title_rotate": True,      # alternate title styles across clips
             "title_hold_left": 0,      # clips left to hold user-selected title_style before rotating
             "title_rotate_idx": 0,     # current index in ROTATING_TITLE_STYLES
             "layout_mode": "facecam_top", # facecam_top | gameplay_top | blurred
             "title_y_offset": 0,       # px offset on 1920px canvas (-800..800)
             "caption_y_offset": 0,     # px offset on 1920px canvas (-800..800)
             "logo_enabled": True,      # overlay animated sponsor logo (green screen keyed)
             "logo_x": 50,              # % horizontal position (0..100)
             "logo_y": 14,              # % vertical position (0..100)
             "logo_scale": 55,          # % of 1080px width (20..120)
             "vine_boom": True},        # add vine boom SFX when AI detects a dumb moment
    "whisper": {"model": "base.en", "language": "en"},
    "judge": {
        "base_url": "https://openrouter.ai/api/v1",
        "model": "google/gemma-4-31b-it:free",
        "fallback_models": ["google/gemma-4-26b-a4b-it:free", "nvidia/nemotron-3.5-super-vl:free"],
        "api_key_env": "OPENROUTER_API_KEY",
        "min_score": 7,
        "speech_models": ["google/gemma-4-26b-a4b-it:free", "nvidia/nemotron-3.5-lightning:free"],   # cheap model for the frequent speech scans
        "gemini_api_key_env": "GEMINI_API_KEY",
        "gemini_base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "gemini_models": ["gemini-3.5-flash", "gemini-3.5-flash-lite", "gemma-4-31b-it"],
        "gemini_speech_models": ["gemini-3.5-flash-lite", "gemma-4-26b-a4b-it"],
        "send_frames": True,       # show the AI still frames, not just the transcript
        "frames": 6,
        "reasoning_effort": "medium",
        "context": "",             # optional niche/topic hint for the AI; empty = all content
        "extra_gemini_keys": "",   # optional comma/newline-separated extra Gemini API keys for rotation
    },
    "speech": {"enabled": True, "scan_seconds": 60, "window_seconds": 50,
               "loud_ratio": 2.0, "quiet_check_seconds": 300, "ai_min_gap_seconds": 120, "ai_max_per_hour": 10},
    "web": {"host": "127.0.0.1", "port": 5000},
    "autopost": {"enabled": True, "min_score": 7.0,
                 "facebook_enabled": True, "instagram_enabled": True,
                 "youtube_enabled": True, "tiktok_enabled": False,
                 "page_id": "1483504208172948", "ig_user_id": "17841461712535759",
                 "page_name": "GTA 6 News and Leaks", "ig_username": "@caveman69697",
                 "page_token": "", "token_env": "META_PAGE_TOKEN",
                 "youtube_client_id": "", "youtube_client_secret": "", "youtube_refresh_token": "",
                 "youtube_privacy": "public", "youtube_category": "20",
                 "tiktok_access_token": "", "tiktok_privacy": "PUBLIC_TO_EVERYONE",
                 "caption_tags": "#fortnite #fortnitechapter8 #streamer #clips",
                 "max_per_day": 15,     # auto-post at most this many a day (manual posts don't count)
                 "batch_wait_seconds": 180,  # wait before auto-posting to compare nearby spikes (0 = instant)
                 "api_base": "https://graph.facebook.com/v27.0"},
    "channels": [],
}


def _merge(base, extra):
    out = copy.deepcopy(base)
    for key, value in extra.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def find_config(path="config.toml"):
    """Locate config.toml relative to cwd, the executable folder, or its parent."""
    p = Path(path)
    if p.exists():
        return p.resolve()
    bases = [Path.cwd()]
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        bases.extend([exe_dir, *list(exe_dir.parents)[:3]])
    else:
        bases.append(Path(__file__).resolve().parent.parent)
    for b in bases:
        cand = b / path
        if cand.exists():
            return cand.resolve()
    return p


def load(path="config.toml"):
    p = find_config(path)
    if not p.exists():
        sys.exit(f"Config file not found: {p}")
    with open(p, "rb") as f:
        user = tomllib.load(f)
    cfg = _merge(DEFAULTS, user)
    cfg["_root"] = p.resolve().parent
    _apply_overlay(cfg)
    return cfg


# Settings changed from the dashboard are stored in settings.json next to
# config.toml and win over it. Delete settings.json to go back to config.toml.
OVERLAY = "settings.json"

# (section, key): (type, min, max, label)
EDITABLE = {
    ("general", "clip_retain_hours"): (float, 0, 168, "Delete clips after (hours, 0 = never)"),
    ("spike", "multiplier"): (float, 1.2, 50, "Spike multiplier"),
    ("spike", "min_messages"): (int, 1, 500, "Minimum messages"),
    ("spike", "cooldown_seconds"): (int, 10, 3600, "Cooldown (seconds)"),
    ("clip", "pre_seconds"): (int, 10, 120, "Seconds before the spike"),
    ("clip", "post_seconds"): (int, 3, 60, "Seconds after the spike"),
    ("judge", "min_score"): (float, 0, 10, "Minimum AI score"),
    ("autopost", "min_score"): (float, 0, 10, "Auto-post minimum AI score"),
    ("autopost", "max_per_day"): (int, 0, 100, "Auto-posts per day at most"),
    ("autopost", "batch_wait_seconds"): (int, 0, 1800, "Wait before auto-posting (seconds)"),
    ("clip", "face_height"): (int, 400, 1100, "Facecam height (of 1920 px)"),
    ("clip", "face_zoom"): (float, 1.5, 5, "Facecam zoom-out (bigger = wider)"),
    ("clip", "title_seconds"): (float, 0, 90, "Title on screen, seconds (0 = whole clip)"),
    ("clip", "caption_size"): (int, 60, 160, "Caption size (%)"),
    ("clip", "caption_words"): (int, 0, 5, "Words at a time (0 = style default)"),
    ("clip", "title_y_offset"): (int, -800, 800, "Title vertical offset (px)"),
    ("clip", "caption_y_offset"): (int, -800, 800, "Caption vertical offset (px)"),
    ("clip", "logo_x"): (int, 0, 100, "Sponsor logo X (%)"),
    ("clip", "logo_y"): (int, 0, 100, "Sponsor logo Y (%)"),
    ("clip", "logo_scale"): (int, 20, 120, "Sponsor logo size (%)"),
}

# Non-numeric settings persisted in settings.json alongside EDITABLE.
STYLE_KEYS = {
    ("clip", "caption_style"): ("str", None),
    ("clip", "caption_font"): ("str", None),
    ("clip", "caption_case"): ("enum", ("style", "upper", "lower", "sentence")),
    ("clip", "caption_color"): ("hex", None),
    ("clip", "caption_highlight"): ("hex", None),
    ("clip", "caption_outline"): ("enum", ("auto", "on", "off")),
    ("clip", "title_style"): ("enum", ("reference", "white_pill", "yellow_pop", "red_alert", "neon_cyan", "lime_pop", "purple_pill", "black_pill", "gold_rush", "hot_pink", "crimson_pill", "minimal", "none")),
    ("clip", "title_rotate"): ("bool", None),
    ("clip", "title_hold_left"): ("int", None),
    ("clip", "title_rotate_idx"): ("int", None),
    ("clip", "layout_mode"): ("enum", (
        "facecam_top", "gameplay_top", "face_bubble", "blurred",
        "streamer_only", "gameplay_only", "big_streamer", "framed_stack",
        "neon_split", "card", "caption_bar", "wide_zoom", "custom",
    )),
    ("clip", "untracked_view"): ("enum", ("full", "wide", "fill")),
    ("clip", "crop_fit"): ("enum", ("fill", "fit")),
    ("clip", "track_character"): ("bool", None),
    ("clip", "logo_enabled"): ("bool", None),
    ("clip", "vine_boom"): ("bool", None),
    ("autopost", "enabled"): ("bool", None),
    ("autopost", "facebook_enabled"): ("bool", None),
    ("autopost", "instagram_enabled"): ("bool", None),
    ("autopost", "youtube_enabled"): ("bool", None),
    ("autopost", "tiktok_enabled"): ("bool", None),
    ("autopost", "caption_tags"): ("text", None),
    ("autopost", "youtube_category"): ("str", None),
    ("judge", "context"): ("text", None),
    ("judge", "extra_gemini_keys"): ("text", None),
}


def _apply_overlay(cfg):
    path = cfg["_root"] / OVERLAY
    if not path.exists():
        return
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    for key, value in data.items():
        if key == "channels" and isinstance(value, list):
            cfg["channels"] = value
        elif isinstance(value, dict) and isinstance(cfg.get(key), dict):
            cfg[key].update(value)


def save_overlay(cfg):
    data = {"channels": cfg["channels"]}
    for (section, key) in (*EDITABLE, *STYLE_KEYS):
        data.setdefault(section, {})[key] = cfg[section][key]
    path = cfg["_root"] / OVERLAY
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    tmp.replace(path)


def validate_settings(data):
    """Check dashboard input. Returns {(section, key): value} or raises ValueError."""
    clean = {}
    for (section, key), (typ, lo, hi, label) in EDITABLE.items():
        raw = data.get(section, {}).get(key)
        if raw is None:
            continue
        try:
            value = typ(raw)
        except (TypeError, ValueError):
            raise ValueError(f"{label} must be a number.")
        if not lo <= value <= hi:
            raise ValueError(f"{label} must be between {lo} and {hi}.")
        clean[(section, key)] = value
    for (section, key), (kind, allowed) in STYLE_KEYS.items():
        raw = data.get(section, {}).get(key)
        if raw is None:
            continue
        if kind == "bool":
            clean[(section, key)] = bool(raw)
        elif kind == "int":
            clean[(section, key)] = max(0, int(raw))
        elif kind == "enum":
            val = str(raw).strip()
            if val not in allowed:
                raise ValueError(f"Invalid value for {section}.{key}: {val}")
            clean[(section, key)] = val
        elif kind == "hex":
            val = str(raw).strip()
            if val and not (len(val) == 7 and val.startswith("#") and all(c in "0123456789abcdefABCDEF" for c in val[1:])):
                raise ValueError(f"Invalid hex colour for {section}.{key}: {val}")
            clean[(section, key)] = val
        elif kind == "text":
            clean[(section, key)] = str(raw).strip()[:500]
        else:
            clean[(section, key)] = str(raw).strip()[:60]
    return clean


def env(name):
    """Read env var from process env, falling back to Windows User Registry (setx)."""
    if not name:
        return ""
    val = os.environ.get(name, "")
    if val or sys.platform != "win32":
        return val
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Environment") as k:
            v, _ = winreg.QueryValueEx(k, name)
            return str(v or "")
    except OSError:
        return ""


def resolve_dir(cfg, key):
    d = Path(cfg["general"][key])
    if not d.is_absolute():
        d = cfg["_root"] / d
    d.mkdir(parents=True, exist_ok=True)
    return d
