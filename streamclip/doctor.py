"""Environment checks, shown in Settings and by `python run.py doctor`."""
import importlib.util
import os
import shutil
import subprocess
import sys


def _check(name, level, message):
    return {"name": name, "level": level, "message": message}  # ok | warn | fail


def run(cfg, buffer_dir):
    out = []
    v = sys.version_info
    out.append(_check("Python", "ok" if v >= (3, 11) else "fail",
                      f"{v.major}.{v.minor}.{v.micro}" + ("" if v >= (3, 11) else " (needs 3.11 or newer)")))

    ff = shutil.which("ffmpeg")
    if ff:
        try:
            line = subprocess.run(["ffmpeg", "-version"], capture_output=True,
                                  text=True, timeout=10).stdout.splitlines()[0]
        except Exception:
            line = "found"
        out.append(_check("ffmpeg", "ok", line[:70]))
    else:
        out.append(_check("ffmpeg", "fail", "Not found. Run: winget install Gyan.FFmpeg, then reopen PowerShell."))

    for module, label in (("streamlink_cli", "streamlink"), ("faster_whisper", "faster-whisper"),
                          ("websocket", "websocket-client"), ("cv2", "opencv (facecam finder)"),
                          ("flask", "flask"), ("yt_dlp", "yt-dlp (URL clipper)")):
        ok = importlib.util.find_spec(module) is not None
        out.append(_check(label, "ok" if ok else "fail",
                          "Installed" if ok else "Missing. Run: pip install -r requirements.txt"))

    from . import config
    j = cfg["judge"]
    env = j.get("api_key_env", "")
    gem_env = j.get("gemini_api_key_env", "GEMINI_API_KEY")
    has_gem = bool(config.env(gem_env) or config.env("GEMINI_API_KEY") or config.env("GOOGLE_API_KEY"))
    if str(j.get("model", "")).startswith(("gemini-2.", "gemini-1.")):
        out.append(_check("AI model", "fail",
                          f"{j['model']} has been shut down by Google. Set model = \"gemini-3.5-flash\" "
                          "under [judge] in config.toml."))
    local = "localhost" in j["base_url"] or "127.0.0.1" in j["base_url"]
    if local:
        out.append(_check("AI judge", "ok", f"Local model {j['model']} (no key needed)"))
    elif (env and config.env(env)) or has_gem:
        chain = " -> ".join([j["model"]] + list(j.get("fallback_models") or []))
        backup = f" + Gemini backup ({', '.join(j.get('gemini_models') or [])})" if has_gem else ""
        src = env if (env and config.env(env)) else gem_env
        out.append(_check("AI judge", "ok", f"Key found in {src}, models {chain}{backup}. Use Test to confirm."))
    else:
        out.append(_check("AI judge", "warn",
                          f"No key in {env or 'any variable'} or {gem_env}. Every spike is kept WITHOUT an AI check and nothing auto-posts."))

    a = cfg.get("autopost", {})
    if a.get("enabled"):
        token = config.env(a.get("token_env", "META_PAGE_TOKEN")) or a.get("page_token", "")
        if token and a.get("page_id") and a.get("ig_user_id"):
            out.append(_check("Auto-post", "ok",
                              f"On: clips scored {a.get('min_score', 8):g}+ go to the FB Page + Instagram"))
        else:
            out.append(_check("Auto-post", "warn",
                              "On, but no Meta token set — high-score clips will stay in review. "
                              "See [autopost] in config.toml."))
    else:
        out.append(_check("Auto-post", "ok", "Off — clips stay in review"))

    from . import autopost
    if a.get("youtube_enabled"):
        yt_ok = all(autopost._yt_creds(a))
        cs_exists = (cfg["_root"] / "client_secret.json").exists()
        if yt_ok:
            msg = "Ready (YouTube OAuth token found)"
        elif cs_exists:
            msg = "client_secret.json found — run `python run.py youtube-auth` once to sign in"
        else:
            msg = "Enabled — put client_secret.json in this folder and run `python run.py youtube-auth`"
        out.append(_check("YouTube Shorts", "ok" if yt_ok else "warn", msg))
    if a.get("tiktok_enabled"):
        tk_ok = bool(autopost._tk_token(a))
        out.append(_check("TikTok", "ok" if tk_ok else "warn",
                          "Ready (TIKTOK_ACCESS_TOKEN found)" if tk_ok else "Enabled, but missing TIKTOK_ACCESS_TOKEN"))

    try:
        free_gb = shutil.disk_usage(buffer_dir).free / 1e9
        out.append(_check("Disk space", "ok" if free_gb >= 5 else "warn",
                          f"{free_gb:.0f} GB free where the buffer is stored"))
    except OSError:
        pass
    return out
