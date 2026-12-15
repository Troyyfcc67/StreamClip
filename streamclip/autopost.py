"""Auto-posts a finished clip to the Facebook Page and Instagram when the
AI judge scored it high enough.

Runs on the user's own PC inside streamclip, using the Meta Graph API with
a Page access token. The token is read from the META_PAGE_TOKEN environment
variable first, then from autopost.page_token in config.toml. It is only
ever sent to graph.facebook.com, never anywhere else, and never logged.

Facebook gets the clip as a video post on the Page; Instagram gets it as
a Reel (resumable upload, then publish). Each platform is tried on its
own, so one failing never blocks the other, and a failure never breaks
the clip pipeline -- the clip stays in review with the error in meta.json
and the activity log, so it can be posted by hand.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

from . import store
from .hub import hub

DEFAULT_API_BASE = "https://graph.facebook.com/v27.0"


def _caption(meta, cfg):
    """The AI-written caption (or the title if there is none), followed by
    hashtags: per-clip custom_tags if set, otherwise #<streamername> plus
    configured caption_tags (or AI topic tags if caption_tags is empty)."""
    from .judge import clean_caption, clean_tags
    text = clean_caption(meta.get("caption")) or (meta.get("title") or "").strip()
    custom_clip = [t for t in str(meta.get("custom_tags") or "").split() if t.strip()]
    if custom_clip:
        tags = []
        for t in custom_clip:
            tag = "#" + re.sub(r"[^A-Za-z0-9_]", "", t.lstrip("#"))
            if len(tag) > 1 and tag.lower() not in [x.lower() for x in tags]:
                tags.append(tag)
        return f"{text}\n\n{' '.join(tags)}".strip()
    channel = re.sub(r"[^A-Za-z0-9_]", "", meta.get("channel", "")).lower()
    tags = []
    if channel and channel not in ("vod", "url", "demo"):
        tags.append(f"#{channel}")
    custom = [t for t in (cfg.get("caption_tags") or "").split() if t.strip()]
    if custom:
        for t in custom:
            tag = "#" + re.sub(r"[^A-Za-z0-9_]", "", t.lstrip("#"))
            if len(tag) > 1 and tag.lower() not in [x.lower() for x in tags]:
                tags.append(tag)
    else:
        for t in clean_tags(meta.get("tags"), limit=5):
            tag = f"#{t}"
            if tag.lower() not in [x.lower() for x in tags]:
                tags.append(tag)
        if len(tags) <= 1:
            for fallback in ("#shorts", "#clips", "#viral"):
                if fallback not in [x.lower() for x in tags]:
                    tags.append(fallback)
    return f"{text}\n\n{' '.join(tags)}".strip()


def _api_error(resp, what):
    """Turn a failed Graph API response into a short error with Meta's reason.

    Never includes the request URL: it carries the access token, which is
    how a token ends up printed in a log. Parses Meta's error body instead,
    e.g. "Error validating access token: Session has expired. (code 190)".
    The rupload endpoint answers failures with a debug_info object rather
    than an error object, so fall back to that (and then to the raw body)
    instead of reporting a bare "HTTP 400 (code )".
    """
    try:
        body = resp.json()
    except (ValueError, AttributeError):
        body = {}
    if not isinstance(body, dict):
        body = {}
    err = body.get("error", {}) or {}
    msg = err.get("message", "")
    code = err.get("code", "")
    sub = err.get("error_subcode", "")
    if not msg:
        dbg = body.get("debug_info", {}) or {}
        msg = dbg.get("message", "") or dbg.get("type", "")
        code = code or dbg.get("code", "")
    if not msg:
        raw = (resp.text or "")[:300].strip()
        msg = raw or f"HTTP {resp.status_code}"
    detail = msg
    dbg_all = body.get("debug_info", {}) or {}
    etype = err.get("type") or dbg_all.get("type") or ""
    if etype and etype not in detail:
        detail += f" [{etype}]"
    if code:
        detail += f" (code {code}" + (f", subcode {sub}" if sub else "") + ")"
    elif sub:
        detail += f" (subcode {sub})"
    trace = err.get("fbtrace_id") or body.get("fbtrace_id") or ""
    if trace:
        detail += f" trace={trace}"
    return RuntimeError(f"{what} failed: {detail}")


def _check(resp, what):
    if not resp.ok:
        raise _api_error(resp, what)
    return resp


def _is_rate_limit(resp):
    if resp.status_code == 429:
        return True
    try:
        body = resp.json() or {}
    except (ValueError, AttributeError):
        return False
    err = body.get("error") or {}
    code = err.get("code")
    msg = (err.get("message") or "").lower()
    return code in (4, 17, 32, 613) or "request limit" in msg or "too many" in msg


def _app_usage_pct(resp):
    """Read Meta's X-App-Usage header (% of rolling 1-hour app call quota)."""
    try:
        raw = resp.headers.get("X-App-Usage") or ""
        if raw:
            d = json.loads(raw)
            return max(int(d.get("call_count", 0)), int(d.get("total_cputime", 0)), int(d.get("total_time", 0)))
    except Exception:
        pass
    return 0


def _meta_call(fn, what, retries=3, **kwargs):
    """Call Meta Graph API with automatic backoff on rate limit (codes 4/17/32/613)."""
    for attempt in range(retries + 1):
        resp = fn(**kwargs)
        usage = _app_usage_pct(resp)
        if resp.ok:
            if usage >= 85:
                hub.log(f"Meta API app quota at {usage}% — slowing polling to avoid limit", "", "warn")
                time.sleep(15)
            return resp
        if not _is_rate_limit(resp) or attempt >= retries:
            if _is_rate_limit(resp):
                raise RuntimeError(f"{what} hit Meta hourly app limit (usage {usage or 100}%). Wait ~30-60 min and click Retry post.")
            raise _api_error(resp, what)
        wait_s = 45 * (attempt + 1)
        hub.log(f"{what}: Meta rate limit hit (code 4), retrying in {wait_s}s", "", "warn")
        time.sleep(wait_s)


def _fb_upload(api, page_id, token, edge, video_path):
    """Start/upload phases shared by Facebook Reels and Stories.
    edge is "video_reels" or "video_stories". Returns the new video id."""
    r = requests.post(f"{api}/{page_id}/{edge}",
                      data={"upload_phase": "start", "access_token": token},
                      timeout=60)
    _check(r, f"Facebook {edge} start")
    d = r.json()
    video_id, upload_url = d.get("video_id"), d.get("upload_url")
    if not video_id or not upload_url:
        raise RuntimeError("Facebook gave no video id / upload address "
                           f"(got fields: {', '.join(sorted(d)) or 'none'})")
    payload = video_path.read_bytes()
    last_err = None
    for attempt in range(3):
        try:
            up = requests.post(upload_url,
                               headers={"Authorization": f"OAuth {token}",
                                        "offset": "0",
                                        "file_size": str(len(payload)),
                                        "Content-Type": "application/octet-stream"},
                               data=payload, timeout=(20, 180))
            _check(up, f"Facebook {edge} upload")
            return video_id
        except (requests.exceptions.SSLError, requests.exceptions.ConnectionError, requests.exceptions.Timeout) as e:
            last_err = e
            if attempt < 2:
                time.sleep(3)
    raise last_err


def _fb_status(api, token, video_id):
    """Read a Facebook video's status block, or {} if it can't be read."""
    try:
        st = requests.get(f"{api}/{video_id}",
                          params={"fields": "status", "access_token": token},
                          timeout=30)
        if not st.ok:
            return {}
        return (st.json() or {}).get("status", {}) or {}
    except Exception:
        return {}


def _fb_phase_error(status):
    for name in ("uploading_phase", "processing_phase", "publishing_phase"):
        ph = status.get(name, {}) or {}
        err = ph.get("error")
        if err:
            msg = err.get("message", "") if isinstance(err, dict) else str(err)
            return f"{name}: {msg or 'unknown error'}"
    return ""


def _fb_wait(api, token, video_id, what, until="upload"):
    """Minimal-quota status check for Facebook Reel/Story.

    Because Meta's rolling hourly app call_count shares quota across Facebook
    and Instagram, keep polling light (max 4 checks instead of 36).
    """
    if until == "upload":
        time.sleep(8)
        status = _fb_status(api, token, video_id)
        err = _fb_phase_error(status)
        if err:
            raise RuntimeError(f"{what} failed ({err})")
        return
    last = {}
    time.sleep(15)
    for _ in range(4):
        status = _fb_status(api, token, video_id)
        if status:
            last = status
        err = _fb_phase_error(status)
        if err:
            raise RuntimeError(f"{what} failed ({err})")
        pub = status.get("publishing_phase", {}) or {}
        if (status.get("video_status") in ("ready", "published") or
                pub.get("publish_status") == "published" or
                pub.get("status") == "complete"):
            hub.log(f"{what}: Facebook says it is live (video id {video_id})", "")
            return
        time.sleep(20)
    if last:
        hub.log(f"{what}: submitted (video id {video_id})", "")


def _fb_report(api, token, video_id):
    """Best-effort single permalink check without burning Graph API poll quota."""
    try:
        time.sleep(25)
        r = requests.get(f"{api}/{video_id}",
                         params={"fields": "permalink_url,published",
                                 "access_token": token}, timeout=30)
        if r.ok:
            d = r.json() or {}
            link = d.get("permalink_url", "")
            if link.startswith("/"):
                link = "https://www.facebook.com" + link
            if link:
                hub.log(f"Facebook Reel link: {link} published={d.get('published')}", "")
    except Exception:
        pass


def _post_facebook(api, page_id, token, video_path, caption):
    """Publish the clip as a Facebook Reel on the Page (and, best effort,
    as a Story too). A plain /videos post is NOT a Reel and doesn't show
    in the Reels tab. Returns the reel's video id.

    The Reel decides success. A Story that fails is logged but never makes
    the Reel count as failed, so it can't cause a duplicate Reel on retry.
    """
    safe = _ig_safe_copy(video_path)
    video_id = _fb_upload(api, page_id, token, "video_reels", safe)
    _fb_wait(api, token, video_id, "Facebook Reel", "upload")
    fin = requests.post(f"{api}/{page_id}/video_reels",
                        data={"upload_phase": "finish", "video_id": video_id,
                              "video_state": "PUBLISHED",
                              "description": caption, "access_token": token},
                        timeout=120)
    _check(fin, "Facebook Reel publish")
    hub.log(f"Facebook Reel publish accepted (video id {video_id})", "")
    _fb_wait(api, token, video_id, "Facebook Reel", "publish")
    threading.Thread(target=_fb_report, args=(api, token, video_id), daemon=True).start()

    try:
        sid = _fb_upload(api, page_id, token, "video_stories", safe)
        time.sleep(8)
        sf = requests.post(f"{api}/{page_id}/video_stories",
                           data={"upload_phase": "finish", "video_id": sid,
                                 "access_token": token}, timeout=120)
        _check(sf, "Facebook Story publish")
        hub.log("Facebook Story posted", "")
    except Exception as e:
        clean = re.sub(r"access_token=[^&\s]*", "access_token=<redacted>", str(e))
        hub.log(f"Facebook Story failed (Reel is fine): {clean[:200]}", "", "warn")
    return video_id


def _ig_safe_copy(video_path):
    """Re-encode a copy that matches Instagram's Reel spec exactly:
    H.264 High, yuv420p, constant 30 fps, AAC-LC stereo 44.1 kHz, faststart.
    Stream captures often have variable frame rate / odd audio, which Meta's
    processor rejects with a vague "Request processing failed".
    Returns the path to upload (the original if ffmpeg is unavailable/fails)."""
    out = video_path.with_name("ig.mp4")
    if out.exists() and out.stat().st_size > 0 and \
            out.stat().st_mtime >= video_path.stat().st_mtime:
        return out  # already made for this clip
    if shutil.which("ffmpeg") is None:
        return video_path
    try:
        r = subprocess.run(
            ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
             "-i", str(video_path),
             "-map", "0:v:0", "-map", "0:a:0?",
             "-c:v", "libx264", "-profile:v", "high", "-level", "4.1",
             "-preset", "veryfast", "-crf", "19", "-pix_fmt", "yuv420p",
             "-vf", "scale=1080:1920:flags=lanczos,setsar=1",
             "-r", "30", "-g", "60",
             "-maxrate", "10M", "-bufsize", "20M",
             "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
             "-movflags", "+faststart", str(out)],
            capture_output=True, text=True, timeout=600)
        if r.returncode == 0 and out.exists() and out.stat().st_size > 0:
            return out
    except Exception:
        pass
    return video_path


def _verify_video_url(dl_url):
    """Confirm the temporary URL serves raw binary/MP4 bytes to Meta's crawler
    rather than a Cloudflare/HTML landing page."""
    try:
        with requests.get(dl_url, headers={"User-Agent": "facebookexternalhit/1.1"},
                          timeout=15, stream=True, allow_redirects=True) as g:
            if not g.ok:
                return False, f"HTTP {g.status_code}"
            ct = (g.headers.get("Content-Type") or "").lower()
            if "text/html" in ct:
                return False, f"returned {ct}"
            chunk = next(g.iter_content(64), b"")
            low = chunk.lstrip().lower()
            if len(chunk) < 16 or low.startswith((b"<html", b"<!doctype", b"<?xml")):
                return False, "returned HTML body"
            return True, ""
    except Exception as e:
        return False, type(e).__name__


def _host_temp(video_path):
    """Put the clip on a free temporary file host and return its public URL.

    Hosts are tried in order and verified to serve raw MP4 bytes directly
    (hosts returning HTML/403 pages are skipped automatically).
    """
    hosts = [
        ("pomf2", "https://pomf2.lain.la/upload.php", {}, "files[]"),
        ("x0at", "https://x0.at/", {}, "file"),
        ("litterbox", "https://litterbox.catbox.moe/resources/internals/api.php",
         {"reqtype": "fileupload", "time": "1h"}, "fileToUpload"),
        ("uguu", "https://uguu.se/upload", {}, "files[]"),
        ("tmpfiles", "https://tmpfiles.org/api/v1/upload", {}, "file"),
        ("catbox", "https://catbox.moe/user/api.php",
         {"reqtype": "fileupload"}, "fileToUpload"),
    ]
    errors = []
    fname = "clip_video.mp4"
    for name, url, data, field in hosts:
        try:
            with open(video_path, "rb") as f:
                r = requests.post(url, data=data,
                                  files={field: (fname, f, "video/mp4")},
                                  headers={"User-Agent": "streamclip/1.0"},
                                  timeout=(15, 180))
            text = (r.text or "").strip()
            candidate = ""
            if r.ok and name in ("pomf2", "uguu"):
                candidate = (((r.json() or {}).get("files") or [{}])[0]).get("url", "")
            elif r.ok and name == "tmpfiles":
                u = ((r.json() or {}).get("data") or {}).get("url", "")
                if u.startswith("http"):
                    candidate = u.replace("tmpfiles.org/", "tmpfiles.org/dl/", 1)
            elif r.ok and text.startswith("http"):
                candidate = text.split()[0]
            if candidate.startswith("http"):
                ok, why = _verify_video_url(candidate)
                if ok:
                    return candidate
                errors.append(f"{name}: {why}")
                continue
            errors.append(f"{name}: HTTP {r.status_code} {text[:80]}")
        except Exception as e:
            errors.append(f"{name}: {type(e).__name__}")
    raise RuntimeError("could not host the clip for Instagram (" +
                       "; ".join(errors) + ")")


def _post_instagram(api, ig_user_id, token, video_path, caption):
    """Reel via video_url: host the clip, Meta downloads it, then publish.
    Returns the published media id."""
    safe = _ig_safe_copy(video_path)
    video_url = _host_temp(safe)
    hub.log(f"Instagram: clip hosted at {video_url}", "")

    # 1. Create the Reel container; Meta starts downloading video_url.
    r = _meta_call(
        requests.post, "Instagram Reel container",
        url=f"{api}/{ig_user_id}/media",
        data={"media_type": "REELS", "video_url": video_url,
              "caption": caption, "share_to_feed": "true",
              "access_token": token},
        timeout=60,
    )
    container_id = r.json().get("id")
    if not container_id:
        raise RuntimeError("Instagram container gave no id")

    # 2. Wait until Meta has downloaded and processed it.
    # Note: GET /{container_id} counts against X-App-Usage, whereas POST /{ig_user_id}/media_publish
    # uses Business Use Case quota. If GET /{container_id} hits code 4, skip polling and publish
    # directly with retries while Meta finishes processing.
    time.sleep(25)
    direct_publish = False
    for _ in range(15):
        st = requests.get(f"{api}/{container_id}",
                          params={"fields": "status_code,status",
                                  "access_token": token},
                          timeout=30)
        if not st.ok:
            if _is_rate_limit(st):
                hub.log("Instagram status check hit app limit (code 4) — switching to direct publish", "", "warn")
                direct_publish = True
                break
            _check(st, "Instagram container status")
        info = st.json()
        if info.get("status_code") == "FINISHED":
            break
        if info.get("status_code") in ("ERROR", "EXPIRED"):
            raise RuntimeError(
                f"Instagram processing failed: {info.get('status')}")
        time.sleep(20)
    else:
        raise RuntimeError("Instagram container never finished processing")

    # 3. Publish (retries if Meta is still transcoding when direct-publishing).
    if direct_publish:
        time.sleep(20)
    for attempt in range(10):
        pub = requests.post(f"{api}/{ig_user_id}/media_publish",
                            data={"creation_id": container_id,
                                  "access_token": token},
                            timeout=60)
        if pub.ok:
            return pub.json().get("id")
        err_low = (pub.text or "").lower()
        not_ready = ("not ready" in err_low or "not available" in err_low
                     or "2207027" in err_low or '"code":9007' in err_low.replace(" ", ""))
        if not_ready and attempt < 9:
            time.sleep(20)
            continue
        if _is_rate_limit(pub) and attempt < 5:
            time.sleep(45)
            continue
        _check(pub, "Instagram Reel publish")
    raise RuntimeError("Instagram Reel publish timed out waiting for Meta processing")


def _try(fn, *args):
    try:
        return {"ok": True, "id": fn(*args)}
    except Exception as e:
        # Belt and braces: strip any access token that leaked into the text.
        text = re.sub(r"access_token=[^&\s'\"]*", "access_token=<redacted>", str(e))
        return {"ok": False, "error": text[:300]}


def _token(a):
    from . import config
    return config.env(a.get("token_env", "META_PAGE_TOKEN")) or a.get("page_token", "")


def _posted_today(out_dir):
    today = time.strftime("%Y-%m-%d")
    n = 0
    for c in store.list_clips(out_dir):
        if c.get("posted_by") == "auto" and str(c.get("posted_at", "")).startswith(today):
            n += 1
    return n


def _yt_root():
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        for d in (Path.cwd(), exe_dir, *list(exe_dir.parents)[:3]):
            if (d / "config.toml").exists() or (d / "client_secret.json").exists():
                return d
        return exe_dir
    return Path(__file__).resolve().parent.parent


def _yt_creds(a):
    from . import config
    cid = config.env("YOUTUBE_CLIENT_ID") or a.get("youtube_client_id", "")
    csec = config.env("YOUTUBE_CLIENT_SECRET") or a.get("youtube_client_secret", "")
    ref = config.env("YOUTUBE_REFRESH_TOKEN") or a.get("youtube_refresh_token", "")
    root = _yt_root()
    cs_file = root / "client_secret.json"
    if (not cid or not csec) and cs_file.exists():
        try:
            raw = json.loads(cs_file.read_text(encoding="utf-8"))
            block = raw.get("installed") or raw.get("web") or {}
            cid = cid or block.get("client_id", "")
            csec = csec or block.get("client_secret", "")
        except (OSError, ValueError):
            pass
    tok_file = root / "youtube_token.json"
    if not ref and tok_file.exists():
        try:
            ref = (json.loads(tok_file.read_text(encoding="utf-8")) or {}).get("refresh_token", "")
        except (OSError, ValueError):
            pass
    return cid, csec, ref


def youtube_auth(cfg):
    """Run one-time Desktop OAuth flow using client_secret.json and save youtube_token.json."""
    import urllib.parse
    import webbrowser
    from http.server import BaseHTTPRequestHandler, HTTPServer

    root = Path(cfg.get("_root") or _yt_root())
    cs_file = root / "client_secret.json"
    if not cs_file.exists():
        raise SystemExit(f"Put your Google OAuth file at: {cs_file}")
    raw = json.loads(cs_file.read_text(encoding="utf-8"))
    block = raw.get("installed") or raw.get("web") or {}
    cid, csec = block.get("client_id", ""), block.get("client_secret", "")
    if not cid or not csec:
        raise SystemExit("client_secret.json is missing client_id / client_secret.")

    got = {"code": None, "err": None}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            got["code"] = (q.get("code") or [None])[0]
            got["err"] = (q.get("error") or [None])[0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            msg = "YouTube connected! You can close this tab and return to PowerShell." if got["code"] else f"Auth error: {got['err']}"
            self.wfile.write(f"<h2>{msg}</h2>".encode("utf-8"))

        def log_message(self, *args):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    redirect_uri = f"http://127.0.0.1:{srv.server_port}"
    url = "https://accounts.google.com/o/oauth2/v2/auth?" + urllib.parse.urlencode({
        "client_id": cid,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "https://www.googleapis.com/auth/youtube.upload",
        "access_type": "offline",
        "prompt": "consent",
    })
    print("Opening browser for YouTube sign-in...")
    webbrowser.open(url)
    srv.handle_request()
    srv.server_close()
    if not got["code"]:
        raise SystemExit(f"YouTube authorization failed: {got['err'] or 'no code received'}")
    r = requests.post("https://oauth2.googleapis.com/token", data={
        "code": got["code"], "client_id": cid, "client_secret": csec,
        "redirect_uri": redirect_uri, "grant_type": "authorization_code",
    }, timeout=30)
    _check(r, "YouTube token exchange")
    tok = r.json()
    if not tok.get("refresh_token"):
        raise SystemExit("Google did not return a refresh_token. Remove app access in your Google Account and run youtube-auth again.")
    (root / "youtube_token.json").write_text(json.dumps(tok, indent=2), encoding="utf-8")
    print(f"Saved {root / 'youtube_token.json'}. YouTube Shorts auto-post is ready!")


def _tk_token(a):
    from . import config
    return config.env("TIKTOK_ACCESS_TOKEN") or a.get("tiktok_access_token", "")


def _post_youtube(a, video_path, title, caption):
    """Upload vertical clip as a YouTube Short via YouTube Data API v3."""
    cid, csec, ref = _yt_creds(a)
    if not (cid and csec and ref):
        raise RuntimeError("Missing YouTube OAuth credentials (YOUTUBE_CLIENT_ID / SECRET / REFRESH_TOKEN)")
    tok_r = requests.post("https://oauth2.googleapis.com/token", data={
        "client_id": cid, "client_secret": csec, "refresh_token": ref, "grant_type": "refresh_token",
    }, timeout=30)
    _check(tok_r, "YouTube OAuth token")
    access = (tok_r.json() or {}).get("access_token")
    if not access:
        raise RuntimeError("YouTube OAuth gave no access_token")

    yt_title = ((title or "Stream clip").strip() + " #Shorts")[:100]
    meta = {
        "snippet": {
            "title": yt_title,
            "description": f"{caption}\n\n#Shorts".strip()[:4900],
            "categoryId": str(a.get("youtube_category", "24") or "24"),
        },
        "status": {
            "privacyStatus": a.get("youtube_privacy", "public"),
            "selfDeclaredMadeForKids": False,
        },
    }
    size = video_path.stat().st_size
    init_r = requests.post(
        "https://www.googleapis.com/upload/youtube/v3/videos?uploadType=resumable&part=snippet,status",
        headers={
            "Authorization": f"Bearer {access}",
            "Content-Type": "application/json; charset=UTF-8",
            "X-Upload-Content-Length": str(size),
            "X-Upload-Content-Type": "video/mp4",
        },
        json=meta, timeout=60,
    )
    _check(init_r, "YouTube upload init")
    up_url = init_r.headers.get("Location")
    if not up_url:
        raise RuntimeError("YouTube did not return an upload Location URL")
    with open(video_path, "rb") as f:
        put_r = requests.put(up_url, data=f, headers={
            "Authorization": f"Bearer {access}",
            "Content-Length": str(size),
            "Content-Type": "video/mp4",
        }, timeout=(20, 240))
    _check(put_r, "YouTube video upload")
    vid_id = (put_r.json() or {}).get("id")
    hub.log(f"YouTube Short published: https://youtube.com/shorts/{vid_id}", "")
    return vid_id


def _post_tiktok(a, video_path, caption):
    """Upload vertical clip to TikTok via Content Posting API v2."""
    token = _tk_token(a)
    if not token:
        raise RuntimeError("Missing TikTok access token (TIKTOK_ACCESS_TOKEN)")
    safe = _ig_safe_copy(video_path)
    size = safe.stat().st_size
    init_r = requests.post(
        "https://open.tiktokapis.com/v2/post/publish/video/init/",
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json; charset=UTF-8"},
        json={
            "post_info": {
                "title": caption[:2200],
                "privacy_level": a.get("tiktok_privacy", "PUBLIC_TO_EVERYONE"),
                "disable_duet": False,
                "disable_comment": False,
                "disable_stitch": False,
            },
            "source_info": {
                "source": "FILE_UPLOAD",
                "video_size": size,
                "chunk_size": size,
                "total_chunk_count": 1,
            },
        }, timeout=60,
    )
    _check(init_r, "TikTok upload init")
    data = (init_r.json() or {}).get("data") or {}
    up_url = data.get("upload_url")
    pub_id = data.get("publish_id")
    if not up_url:
        raise RuntimeError(f"TikTok gave no upload_url ({init_r.text[:200]})")
    with open(safe, "rb") as f:
        put_r = requests.put(up_url, data=f, headers={
            "Content-Type": "video/mp4",
            "Content-Length": str(size),
            "Content-Range": f"bytes 0-{size - 1}/{size}",
        }, timeout=600)
    _check(put_r, "TikTok video upload")
    hub.log(f"TikTok upload submitted (publish_id {pub_id})", "")
    return pub_id


def enabled_targets(cfg):
    """Return tuple of enabled auto-post platforms."""
    a = cfg.get("autopost", {})
    out = []
    if a.get("facebook_enabled", True):
        out.append("facebook")
    if a.get("instagram_enabled", True):
        out.append("instagram")
    if a.get("youtube_enabled", False):
        out.append("youtube")
    if a.get("tiktok_enabled", False):
        out.append("tiktok")
    return tuple(out)


def wants_auto(cfg, meta, out_dir):
    """Should the pipeline auto-post this freshly made clip?"""
    a = cfg.get("autopost", {})
    if not a.get("enabled", False) or not meta.get("judged"):
        return False          # unjudged clips never go out on their own
    if not enabled_targets(cfg):
        return False
    score = meta.get("score")
    if score is None or float(score) < float(a.get("min_score", 8.0)):
        return False
    cap = int(a.get("max_per_day", 15) or 0)
    if cap and _posted_today(out_dir) >= cap:
        hub.log(f"auto-post skipped: already {cap} auto-posts today (max_per_day); "
                "the clip waits in My clips", meta.get("channel", ""), "warn")
        return False
    return True


_batch_lock = threading.Lock()
_batches = {}     # channel -> {"dirs": [Path, ...], "first": float, "timer": Timer}


def queue_auto(cfg, clip_dir):
    """Hold auto-post briefly so multiple spikes in a few minutes can be
    compared by the AI judge, posting only the best / most complete clip."""
    from . import jobs
    clip_dir = Path(clip_dir)
    wait_s = int(cfg.get("autopost", {}).get("batch_wait_seconds", 180) or 0)
    if wait_s <= 0:
        jobs.submit_post(post_clip, cfg, clip_dir, auto=True)
        return
    meta = store.read_meta(clip_dir)
    channel = meta.get("channel", "")
    out_dir = clip_dir.parent
    store.patch_meta(clip_dir, {"auto_queued": True})
    with _batch_lock:
        b = _batches.setdefault(channel, {"dirs": [], "first": time.time(), "timer": None})
        if clip_dir not in b["dirs"]:
            b["dirs"].append(clip_dir)
        if b["timer"]:
            b["timer"].cancel()
        max_end = b["first"] + max(wait_s, min(wait_s * 3, 600))
        delay = max(1.0, min(wait_s, max_end - time.time()))
        n = len(b["dirs"])
        t = threading.Timer(delay, _flush_batch, args=(cfg, out_dir, channel))
        t.daemon = True
        b["timer"] = t
        t.start()
    hub.log(f"auto-post waiting {int(delay)}s ({n} clip{'s' if n > 1 else ''} in batch) to pick the best", channel)


def _flush_batch(cfg, out_dir, channel):
    from . import jobs, judge
    with _batch_lock:
        b = _batches.pop(channel, None)
    if not b:
        return
    dirs, metas = [], []
    for d in b["dirs"]:
        if not (d / "meta.json").exists() or not (d / "final.mp4").exists():
            continue
        m = store.read_meta(d)
        if m.get("status") in ("posted", "rejected"):
            continue
        dirs.append(d)
        metas.append(m)
    if not dirs:
        return
    if len(dirs) == 1:
        store.patch_meta(dirs[0], {"auto_queued": False})
        hub.log(f"wait finished, auto-posting '{metas[0].get('title')}'", channel)
        jobs.submit_post(post_clip, cfg, dirs[0], auto=True)
        return
    idx, reason = judge.pick_best(cfg, channel, metas)
    winner_dir, winner_meta = dirs[idx], metas[idx]
    hub.log(f"picked best of {len(dirs)} clips: '{winner_meta.get('title')}' ({reason})", channel)
    for i, d in enumerate(dirs):
        if i == idx:
            store.patch_meta(d, {"auto_queued": False})
        else:
            store.patch_meta(d, {"auto_queued": False,
                                 "batch_note": f"Skipped auto-post: '{winner_meta.get('title')}' was chosen ({reason})"})
    jobs.submit_post(post_clip, cfg, winner_dir, auto=True)


def post_clip(cfg, clip_dir, auto=False, targets=None):
    """Post one clip to the chosen platforms. Used by auto-post and by the
    dashboard's Post button (which ignores the AI score and the on/off
    switch). Sides that already went out are never posted again.
    Never raises: the result is stored in meta.json and the activity log.
    Returns the autopost record, or {"skipped": reason}."""
    clip_dir = Path(clip_dir)
    a = cfg.get("autopost", {})
    if targets is None:
        targets = enabled_targets(cfg) if auto else ("facebook", "instagram")
    if not targets:
        return {"skipped": "no_targets"}
    meta = store.read_meta(clip_dir)
    channel = meta.get("channel", "")
    token = _token(a)
    api = a.get("api_base", DEFAULT_API_BASE)
    if ("facebook" in targets or "instagram" in targets) and not token:
        msg = "no Meta Page token set (page_token in config.toml or META_PAGE_TOKEN)"
        hub.log(f"post skipped: {msg}", channel, "warn")
        store.patch_meta(clip_dir, {"busy": None, "busy_error": f"Not posted: {msg}"})
        return {"skipped": "no_token"}
    if ("facebook" in targets and not a.get("page_id")) or ("instagram" in targets and not a.get("ig_user_id")):
        store.patch_meta(clip_dir, {"busy": None,
                                    "busy_error": "Not posted: page_id / ig_user_id missing in config.toml"})
        return {"skipped": "no_ids"}
    video = clip_dir / "final.mp4"
    if not video.exists():
        return {"skipped": "no_video"}

    prev = meta.get("autopost", {}) or {}
    todo = [t for t in targets if not (prev.get(t) or {}).get("ok")]
    if not todo:
        store.patch_meta(clip_dir, {"busy": None})
        return prev
    store.patch_meta(clip_dir, {"busy": "posting", "busy_error": None})
    result = dict(prev)
    try:
        caption = _caption(meta, a)
        score = meta.get("score")
        score_text = f"{score:g}" if isinstance(score, (int, float)) else "unscored"
        hub.log(f"{'auto-posting' if auto else 'posting'} '{meta.get('title')}' "
                f"(score {score_text}) to {' + '.join(todo)}", channel)

        if any(p in todo for p in ("facebook", "instagram", "tiktok")):
            _ig_safe_copy(video)  # pre-build once so parallel uploads share ig.mp4

        tasks = {}
        with ThreadPoolExecutor(max_workers=len(todo), thread_name_prefix="plat") as pool:
            if "facebook" in todo:
                tasks["facebook"] = pool.submit(_try, _post_facebook, api, a["page_id"], token, video, caption)
            if "instagram" in todo:
                tasks["instagram"] = pool.submit(_try, _post_instagram, api, a["ig_user_id"], token, video, caption)
            if "youtube" in todo:
                tasks["youtube"] = pool.submit(_try, _post_youtube, a, video, meta.get("title", ""), caption)
            if "tiktok" in todo:
                tasks["tiktok"] = pool.submit(_try, _post_tiktok, a, video, caption)
            for name, fut in tasks.items():
                result[name] = fut.result()

        fields = {"autopost": result, "busy": None}
        asked_ok = all((result.get(t) or {}).get("ok") for t in targets)
        if asked_ok:
            fields.update(status="posted", posted_at=time.strftime("%Y-%m-%d %H:%M:%S"),
                          posted_by="auto" if auto else "manual",
                          posted_title=meta.get("title"))
            hub.log(f"posted to {' + '.join(targets)}", channel)
        else:
            fields["status"] = "post_failed"
            for name in todo:
                res = result.get(name) or {}
                if not res.get("ok"):
                    hub.log(f"post to {name} failed: {res.get('error')}", channel, "error")
        store.patch_meta(clip_dir, fields)
    except Exception as e:
        store.patch_meta(clip_dir, {"busy": None, "busy_error": f"Post error: {e}"})
        hub.log(f"post failed unexpectedly: {e}", channel, "error")
    finally:
        # Guarantee busy is cleared even if patching failed or was overwritten.
        try:
            if store.read_meta(clip_dir).get("busy") == "posting":
                store.patch_meta(clip_dir, {"busy": None})
        except Exception:
            pass
    return result


def post_latest_pending(cfg, out_dir):
    """Test post (Live page): publishes the newest clip that hasn't gone out
    to the enabled platforms yet, whatever the AI scored it. Runs synchronously."""
    if not _token(cfg.get("autopost", {})):
        return {"ok": False, "error": "no Meta token is set — add the Page token in config.toml"}
    targets = enabled_targets(cfg) or ("instagram",)
    for c in store.list_clips(out_dir):
        ap = c.get("autopost") or {}
        if all((ap.get(t) or {}).get("ok") for t in targets):
            continue
        result = post_clip(cfg, Path(out_dir) / c["id"], targets=targets)
        if result.get("skipped"):
            return {"ok": False, "error": f"not posted ({result['skipped']})"}
        all_ok = all((result.get(t) or {}).get("ok") for t in targets)
        return {"ok": all_ok, "clip_id": c["id"], "title": c.get("title"),
                "score": c.get("score"), "result": result}
    return {"ok": False, "error": "no clip to post — make one with Clip now first"}


def status(cfg, out_dir):
    """Dashboard view of auto-post. Never includes the token itself."""
    from . import judge
    a = cfg.get("autopost", {})
    clips = store.list_clips(out_dir)
    attempted = [c for c in clips if c.get("autopost")]
    last = None
    if attempted:
        c = attempted[0]  # list_clips is newest first
        ap = c.get("autopost") or {}
        last = {"title": c.get("title"), "score": c.get("score"),
                "created": c.get("created"), "status": c.get("status"),
                "facebook": ap.get("facebook", {}),
                "instagram": ap.get("instagram", {}),
                "youtube": ap.get("youtube", {}),
                "tiktok": ap.get("tiktok", {})}
    today = time.strftime("%Y-%m-%d")
    return {
        "enabled": bool(a.get("enabled", False)),
        "facebook_enabled": bool(a.get("facebook_enabled", True)),
        "instagram_enabled": bool(a.get("instagram_enabled", True)),
        "youtube_enabled": bool(a.get("youtube_enabled", False)),
        "tiktok_enabled": bool(a.get("tiktok_enabled", False)),
        "youtube_ready": all(_yt_creds(a)),
        "tiktok_ready": bool(_tk_token(a)),
        "min_score": float(a.get("min_score", 8.0)),
        "max_per_day": int(a.get("max_per_day", 15) or 0),
        "batch_wait_seconds": int(a.get("batch_wait_seconds", 180) or 0),
        "waiting_count": sum(len(b["dirs"]) for b in _batches.values()),
        "auto_today": sum(1 for c in clips if c.get("posted_by") == "auto"
                          and str(c.get("posted_at", "")).startswith(today)),
        "token_set": bool(_token(a)),
        "page_name": a.get("page_name") or "Facebook Page",
        "ig_username": a.get("ig_username") or "Instagram",
        "caption_tags": a.get("caption_tags", ""),
        "posted": sum(1 for c in clips if c.get("status") == "posted"),
        "failed": sum(1 for c in clips if c.get("status") == "post_failed"),
        "last": last,
        "judge": judge.status(cfg),
    }
