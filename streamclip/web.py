"""Local dashboard: live view, clip review, settings. Serves static/ and a JSON API."""
import io
import json
import math
import os
import re
import subprocess
import shutil
import tempfile
import uuid
import zipfile
from pathlib import Path

from flask import Flask, abort, jsonify, request, send_file, send_from_directory
from werkzeug.exceptions import HTTPException

from . import autopost, captions, clipper, doctor, jobs, judge, render, store, vod
from .hub import hub
from .transcribe import Word
from .manager import parse_channel, parse_facecam

STATIC = Path(__file__).parent / "static"


def create_app(cfg, out_dir, buf_dir, manager):
    app = Flask(__name__, static_folder=None)
    app.json.sort_keys = False  # keep settings fields in the order we define
    out_dir, buf_dir = Path(out_dir), Path(buf_dir)
    loopback = cfg["web"]["host"] in ("127.0.0.1", "localhost")
    store.clear_busy(out_dir)       # nothing is rendering/posting right after a start
    store.cleanup_old_clips(out_dir, cfg["general"].get("clip_retain_hours", 2.0))

    @app.before_request
    def guard():
        # Blocks DNS-rebinding and cross-site requests against this local app.
        if loopback and request.host.split(":")[0] not in ("127.0.0.1", "localhost", "[::1]"):
            abort(403)
        file_upload = request.endpoint == "clip_from_file" and request.mimetype == "video/mp4"
        music_upload = request.endpoint == "upload_music" and request.mimetype == "application/octet-stream"
        if request.method in ("POST", "PUT", "DELETE") and not (request.is_json or file_upload or music_upload):
            abort(415)

    @app.errorhandler(ValueError)
    def bad_value(e):
        return jsonify(error=str(e)), 400

    @app.errorhandler(HTTPException)
    def http_error(e):
        return jsonify(error=e.description), e.code

    def body():
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            abort(400, "Expected a JSON object.")
        return data

    # ---- pages -----------------------------------------------------------
    @app.get("/")
    def index():
        return send_from_directory(STATIC, "index.html", max_age=0)

    @app.get("/static/<path:name>")
    def static_files(name):
        return send_from_directory(STATIC, name, max_age=0)

    # ---- clips -----------------------------------------------------------
    @app.get("/api/clips")
    def clips():
        return jsonify(store.list_clips(out_dir))

    @app.post("/api/clips/<clip_id>")
    def update_clip(clip_id):
        data = body()
        if "status" in data and data["status"] not in ("pending", "approved", "rejected"):
            abort(400, "Bad status.")
        if "title" in data:
            data["title"] = str(data["title"])[:100]
        if "caption" in data:
            data["caption"] = judge.clean_caption(data["caption"])
        if "custom_tags" in data:
            raw_tags = [t.strip().lstrip("#") for t in str(data["custom_tags"] or "").split() if t.strip()]
            clean = ["#" + re.sub(r"[^A-Za-z0-9_]", "", t) for t in raw_tags]
            data["custom_tags"] = " ".join(t for t in clean if len(t) > 1)[:300]
        meta = store.update_clip(out_dir, clip_id, data)
        if meta is None:
            abort(404, "Clip not found.")
        return jsonify(meta)

    def _dir(clip_id):
        d = store.clip_dir(out_dir, clip_id)
        if d is None:
            abort(404, "Clip not found.")
        return d

    @app.post("/api/clips/<clip_id>/render")
    def rerender_clip(clip_id):
        """Save a new title and/or start/end and render the clip again."""
        d = _dir(clip_id)
        data = body()
        meta = store.read_meta(d)
        if meta.get("busy"):
            abort(409, f"This clip is busy ({meta['busy']}). Wait a moment.")
        if not (d / "source.mp4").exists() or "edit" not in meta:
            abort(400, "This clip was made before editing existed (no source footage kept). "
                       "Only its title text can be changed.")
        title = data.get("title")
        if title is not None:
            title = judge.short_title(str(title), 8)
            if not title:
                abort(400, "The title is empty.")
        start, end = data.get("start"), data.get("end")
        try:
            start = None if start is None else float(start)
            end = None if end is None else float(end)
        except (TypeError, ValueError):
            abort(400, "Start and end must be numbers.")
        base_start = start if start is not None else float((meta.get("edit") or {}).get("start", 0.0))
        manual_sfx = None
        if "manual_sfx" in data and isinstance(data["manual_sfx"], list):
            manual_sfx = [
                {"id": str(c.get("id", "")), "time": round(base_start + float(c.get("time", 0)), 2)}
                for c in data["manual_sfx"] if isinstance(c, dict) and c.get("id")
            ]
        cam_segments = None
        if "cam_segments" in data and isinstance(data["cam_segments"], list):
            cam_segments = [
                {"start": round(base_start + float(s.get("start", 0)), 2),
                 "end": round(base_start + float(s.get("end", 0)), 2),
                 "mode": str(s.get("mode", "facecam_zoom"))}
                for s in data["cam_segments"] if isinstance(s, dict) and float(s.get("end", 0)) > float(s.get("start", 0))
            ]
        fields = {"busy": "rendering", "busy_error": None}
        editor_fields = {}
        if "music" in data:
            music = data["music"]
            if not isinstance(music, dict) or not isinstance(music.get("track"), str):
                abort(400, "Choose a music track.")
            track = music["track"]
            volume = float(music.get("volume", 0.18))
            path = clipper.music_path(track, d)
            if (track and (not path or not path.is_file())) or not 0 <= volume <= 1:
                abort(400, "Invalid music or volume.")
            editor_fields["music"] = {"track": track, "volume": volume}
        if isinstance(data.get("auto_sfx"), bool):
            editor_fields["auto_sfx"] = data["auto_sfx"]
        if "placement" in data:
            placement = data["placement"]
            if placement is None:
                editor_fields["placement"] = None
            else:
                if not isinstance(placement, dict):
                    abort(400, "Invalid crop and placement.")
                boxes = {key: parse_facecam(placement.get(key)) for key in
                         ("facecam", "game_crop", "facecam_out", "game_out")}
                if not boxes["game_out"] or bool(boxes["facecam"]) != bool(boxes["facecam_out"]):
                    abort(400, "Set the gameplay position and both facecam boxes when using a facecam.")
                for key in ("facecam_out", "game_out"):
                    if boxes[key]:
                        x, y, w, h = boxes[key]
                        if min(w, h) < 64 or x + w > 1080 or y + h > 1920:
                            abort(400, "Keep placement boxes inside the 1080 × 1920 frame.")
                editor_fields["placement"] = boxes
        if data.get("apply_style"):
            fields["title_style"] = cfg["clip"].get("title_style", "reference")
            ch_name = (meta.get("channel") or "").lower()
            ch_cfg = next((c for c in cfg["channels"] if c["name"].lower() == ch_name), None)
            if ch_cfg:
                for k in ("facecam", "game_crop", "facecam_out", "game_out"):
                    fields[k] = ch_cfg.get(k)
        if "caption" in data:
            fields["caption"] = judge.clean_caption(data["caption"])
        if "custom_tags" in data:
            raw_tags = [t.strip().lstrip("#") for t in str(data["custom_tags"] or "").split() if t.strip()]
            clean = ["#" + re.sub(r"[^A-Za-z0-9_]", "", t) for t in raw_tags]
            fields["custom_tags"] = " ".join(t for t in clean if len(t) > 1)[:300]
        store.patch_meta(d, fields)
        jobs.submit_render(render.rerender, cfg, d, title, start, end, manual_sfx, cam_segments,
                           editor_fields=editor_fields)
        return jsonify(ok=True)

    @app.post("/api/clips/<clip_id>/post")
    def post_clip(clip_id):
        """Post this clip now to Facebook, Instagram, YouTube, and/or TikTok."""
        d = _dir(clip_id)
        data = body()
        targets = data.get("targets") or list(autopost.enabled_targets(cfg)) or ["facebook", "instagram"]
        targets = [t for t in targets if t in ("facebook", "instagram", "youtube", "tiktok")]
        if not targets:
            abort(400, "Pick at least one platform.")
        meta = store.read_meta(d)
        if meta.get("busy") and not data.get("force"):
            abort(409, f"This clip is busy ({meta['busy']}). Click Unlock if a previous upload got stuck.")
        a = cfg.get("autopost", {})
        if ("facebook" in targets or "instagram" in targets) and not autopost._token(a):
            abort(400, "No Meta Page token set. Add page_token in config.toml "
                       "(or setx META_PAGE_TOKEN) and restart streamclip.")
        if "youtube" in targets and not all(autopost._yt_creds(a)):
            abort(400, "Missing YouTube OAuth credentials (YOUTUBE_CLIENT_ID / SECRET / REFRESH_TOKEN).")
        if "tiktok" in targets and not autopost._tk_token(a):
            abort(400, "Missing TikTok access token (TIKTOK_ACCESS_TOKEN).")
        store.patch_meta(d, {"busy": "posting", "busy_error": None})
        jobs.submit_post(autopost.post_clip, cfg, d, False, tuple(targets))
        return jsonify(ok=True)

    @app.post("/api/clips/<clip_id>/unlock")
    def unlock_clip(clip_id):
        """Clear a stuck busy flag so a clip can be edited or posted again."""
        d = _dir(clip_id)
        store.patch_meta(d, {"busy": None, "busy_error": None})
        return jsonify(ok=True)

    @app.post("/api/clips/<clip_id>/retitle")
    def retitle_clip(clip_id):
        """Ask the AI for fresh title ideas (takes ~10-40 s)."""
        d = _dir(clip_id)
        meta = store.read_meta(d)
        src, e = d / "source.mp4", meta.get("edit")
        tmp = d / "retitle.mp4"
        if src.exists() and e:
            # The AI sees exactly the window that gets posted.
            length = e["end"] - e["start"]
            try:
                clipper.cut(src, e["start"], length, tmp)
            except RuntimeError as ex:
                abort(500, f"Could not cut the clip: {ex}")
            video, words = tmp, render.words_in(meta, e["start"], e["end"])
            t0 = meta["t0"] + e["start"] if meta.get("t0") else None
        else:                                   # older clip: only the finished video
            video, t0, length = d / "final.mp4", None, None
            words = [Word(i * 0.5, i * 0.5 + 0.4, w) for i, w in
                     enumerate((meta.get("transcript") or "").split()[:400])]
        chat = [tuple(m) for m in meta.get("chat", [])]
        try:
            res, err = judge.retitle(cfg, meta.get("channel", ""), words, chat, video, t0, length)
        finally:
            (d / "retitle.mp4").unlink(missing_ok=True)
        if res is None:
            abort(502, f"The AI could not answer: {err}")
        merged = list(dict.fromkeys(res["titles"] + (meta.get("titles") or [])))[:8]
        patch = {"titles": merged,
                 "what_happens": res["what_happens"] or meta.get("what_happens", "")}
        if res.get("tags"):
            patch["tags"] = res["tags"]
        store.patch_meta(d, patch)
        return jsonify(titles=res["titles"], caption=res["caption"],
                       what_happens=res["what_happens"])

    @app.get("/clips/<clip_id>/source.mp4")
    def source_video(clip_id):
        return send_from_directory(_dir(clip_id), "source.mp4", conditional=True)

    @app.get("/clips/<clip_id>/original.mp4")
    def original_video(clip_id):
        return send_from_directory(_dir(clip_id), "original.mp4", conditional=True)

    @app.get("/api/clips/<clip_id>/frame.png")
    def clip_frame(clip_id):
        d = _dir(clip_id)
        seek = float(request.args.get("time", 0))
        if not math.isfinite(seek) or seek < 0:
            abort(400, "Invalid frame time.")
        result = subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-ss", str(seek), "-i", str(d / "source.mp4"),
             "-frames:v", "1", "-c:v", "png", "-f", "image2pipe", "pipe:1"],
            capture_output=True, timeout=20)
        if result.returncode or not result.stdout:
            abort(404, "Could not read a frame from this clip.")
        return send_file(io.BytesIO(result.stdout), mimetype="image/png", max_age=0)

    @app.get("/api/music")
    def list_music():
        return jsonify(clipper.MUSIC_TRACKS)

    @app.get("/api/music/<track>.wav")
    def get_music(track):
        path = clipper.music_path(track)
        if not path or not path.is_file():
            abort(404)
        return send_file(path, mimetype="audio/wav", conditional=True)

    @app.post("/api/clips/<clip_id>/music")
    def upload_music(clip_id):
        d = _dir(clip_id)
        if request.mimetype != "application/octet-stream":
            abort(415, "Choose an audio file.")
        request.max_content_length = 50 * 1024 * 1024
        track = "custom_" + uuid.uuid4().hex
        with tempfile.TemporaryDirectory(dir=d) as folder:
            source = Path(folder) / "upload"
            parsed = Path(folder) / "music.m4a"
            with source.open("wb") as dest:
                shutil.copyfileobj(request.stream, dest)
            result = subprocess.run(
                ["ffmpeg", "-nostdin", "-v", "error", "-i", str(source), "-map", "0:a:0",
                 "-t", "90", "-c:a", "aac", "-ar", "44100", str(parsed)],
                capture_output=True, timeout=30)
            if result.returncode or not parsed.exists() or clipper.duration(parsed) <= 0:
                abort(400, "Could not read audio from that file.")
            parsed.replace(clipper.music_path(track, d))
        return jsonify(track=track)

    @app.get("/api/clips/<clip_id>/music/<track>")
    def preview_music(clip_id, track):
        if not track.startswith("custom_"):
            abort(404)
        path = clipper.music_path(track, _dir(clip_id))
        if not path or not path.is_file():
            abort(404)
        return send_file(path, mimetype="audio/mp4", conditional=True)

    @app.get("/api/clips/<clip_id>/caption-preview")
    def caption_preview(clip_id):
        return jsonify(text=autopost._caption(store.read_meta(_dir(clip_id)), cfg.get("autopost", {})))

    @app.get("/api/judge")
    def judge_status():
        return jsonify(judge.status(cfg))

    @app.delete("/api/clips/<clip_id>")
    def delete_clip(clip_id):
        if not store.delete_clip(out_dir, clip_id):
            abort(404, "Clip not found.")
        return jsonify(ok=True)

    @app.get("/api/clips/approved.zip")
    def approved_zip():
        approved = [c for c in store.list_clips(out_dir) if c["status"] == "approved"]
        if not approved:
            abort(404, "No approved clips yet.")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
            for c in approved:
                name = re.sub(r"[^\w\- ]", "", c["title"]).strip()[:60] or c["channel"]
                z.write(out_dir / c["id"] / "final.mp4", f"{name} ({c['id']}).mp4")
        buf.seek(0)
        return send_file(buf, mimetype="application/zip", as_attachment=True,
                         download_name="approved-clips.zip")

    @app.get("/clips/<clip_id>/final.mp4")
    def video(clip_id):
        return send_from_directory(out_dir / clip_id, "final.mp4", conditional=True)

    @app.get("/clips/<clip_id>/download")
    def download_clip(clip_id):
        d = _dir(clip_id)
        meta = store.read_meta(d)
        raw_name = re.sub(r"[^\w\- ]", "", meta.get("title") or "").strip()[:60]
        ch = meta.get("channel") or ""
        fname = f"{raw_name} ({ch}).mp4" if raw_name and ch else f"{clip_id}.mp4"
        resp = send_file(d / "final.mp4", mimetype="video/mp4",
                         as_attachment=True, download_name=fname)
        resp.headers["Cache-Control"] = "no-store"
        return resp

    @app.get("/api/styles")
    def get_styles():
        return jsonify(caption_styles={
            k: {fld: v[fld] for fld in ("name", "desc", "font", "size", "case", "words", "color", "highlight", "outline_color", "back_color", "border_style", "anim")}
            for k, v in captions.CAPTION_STYLES.items()
        })

    @app.get("/api/sfx")
    def list_sfx():
        cat_file = clipper.SFX_DIR / "catalog.json"
        items = json.loads(cat_file.read_text(encoding="utf-8")) if cat_file.exists() else []
        if clipper.VINE_BOOM.exists():
            items = [{"id": "vine_boom", "num": 0, "name": "VINE BOOM (Classic)", "file": "vine_boom.wav", "duration": 2.2, "ai_auto": True}] + items
        return jsonify(sfx=items)

    @app.get("/api/sfx/<sfx_id>.wav")
    def get_sfx_wav(sfx_id):
        if not re.match(r"^(vine_boom|sfx_\d+)$", sfx_id):
            abort(404)
        p = clipper._sfx_path(sfx_id)
        if not p:
            abort(404)
        return send_file(p, mimetype="audio/wav", max_age=3600)

    def _presets_path():
        return Path(cfg["_root"]) / "presets.json"

    def _load_presets():
        p = _presets_path()
        if not p.exists():
            return {}
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    @app.get("/api/presets")
    def list_presets():
        return jsonify(presets=_load_presets())

    @app.post("/api/presets")
    def save_preset():
        d = body()
        name = str(d.get("name") or "").strip()[:40]
        if not name:
            abort(400, "Enter a preset name.")
        vals = d.get("values")
        if not isinstance(vals, dict):
            abort(400, "Expected preset values.")
        presets = _load_presets()
        presets[name] = vals
        p = _presets_path()
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(presets, indent=2), encoding="utf-8")
        tmp.replace(p)
        return jsonify(presets=presets)

    @app.delete("/api/presets/<name>")
    def delete_preset(name):
        presets = _load_presets()
        presets.pop(name, None)
        p = _presets_path()
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps(presets, indent=2), encoding="utf-8")
        tmp.replace(p)
        return jsonify(presets=presets)

    @app.post("/api/clips/apply-style")
    def apply_style_all():
        """Re-render all non-posted editable clips using the currently saved style."""
        queued = 0
        for item in store.list_clips(out_dir):
            if item.get("status") == "posted" or item.get("busy") or not item.get("editable"):
                continue
            d = store.clip_dir(out_dir, item["id"])
            if not d:
                continue
            ch_name = (item.get("channel") or "").lower()
            ch_cfg = next((c for c in cfg["channels"] if c["name"].lower() == ch_name), None)
            fields = {
                "busy": "rendering", "busy_error": None,
                "title_style": cfg["clip"].get("title_style", "reference"),
            }
            if ch_cfg:
                for k in ("facecam", "game_crop", "facecam_out", "game_out"):
                    fields[k] = ch_cfg.get(k)
            store.patch_meta(d, fields)
            jobs.submit_render(render.rerender, cfg, d)
            queued += 1
        return jsonify(queued=queued)

    @app.get("/api/sponsor-logo.png")
    def sponsor_logo_png():
        if not clipper.SPONSOR_LOGO.exists():
            abort(404, "No sponsor logo found.")
        png = clipper.SPONSOR_LOGO.with_suffix(".png")
        if not png.exists():
            subprocess.run([
                "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                "-ss", "0.5", "-i", str(clipper.SPONSOR_LOGO), "-frames:v", "1",
                "-vf", "crop=920:960:80:104,colorkey=0x00FF00:0.28:0.12,despill=green,scale=420:-1",
                str(png),
            ], check=True, timeout=20)
        return send_file(png, mimetype="image/png", max_age=3600)

    # ---- live ------------------------------------------------------------
    @app.get("/api/live")
    def live():
        return jsonify(manager.snapshot())

    @app.get("/api/autopost")
    def autopost_status():
        return jsonify(autopost.status(cfg, out_dir))

    @app.post("/api/autopost/test")
    def autopost_test():
        result = autopost.post_latest_pending(cfg, out_dir)
        if "result" not in result:
            # Nothing was attempted (off, no token, or no clip): a real error.
            abort(400, result.get("error", "Could not test post."))
        # Attempted but a platform failed: still 200, the result says which.
        return jsonify(result)

    @app.post("/api/channels")
    def add_channel():
        data = body()
        name = manager.add_channel(data.get("name"), data.get("facecam"))
        return jsonify(name=name)

    @app.delete("/api/channels/<name>")
    def remove_channel(name):
        manager.remove_channel(name)
        return jsonify(ok=True)

    @app.post("/api/channels/<name>/facecam")
    def set_facecam(name):
        manager.set_facecam(name, body().get("facecam"))
        return jsonify(ok=True)

    @app.post("/api/channels/<name>/crop")
    def set_crop(name):
        d = body()
        manager.set_crop(name, d.get("facecam"), d.get("game_crop"),
                         d.get("facecam_out"), d.get("game_out"))
        if d.get("use_custom_layout"):
            manager.update_settings({"clip": {"layout_mode": "custom"}})
        return jsonify(ok=True)

    @app.post("/api/channels/<name>/clip-now")
    def clip_now(name):
        manager.clip_now(name)
        return jsonify(ok=True)

    _scans = {}

    @app.post("/api/clip-file")
    def clip_from_file():
        if request.mimetype != "video/mp4":
            abort(415, "Select an MP4 file.")
        start, end = vod.time_range(request.args.get("start"), request.args.get("end"))
        count = max(1, min(5, int(request.args.get("count", 1))))
        channel = request.args.get("channel") or "mp4"
        sid = uuid.uuid4().hex
        state = {"done": False, "progress": "Finding and rendering clips…"}
        temp = tempfile.TemporaryDirectory(prefix=".sc_mp4_", dir=out_dir)
        path = Path(temp.name) / "upload.mp4"

        def process():
            try:
                ids = vod.clip_file(cfg, out_dir, path, channel, start, end, count)
                state.update(result={"ok": True, "clips": ids})
            except Exception as e:
                state["error"] = str(e)[-400:]
                hub.log(f"MP4 import failed: {state['error']}", level="error")
            finally:
                temp.cleanup()
                hub.set_stage("idle")
                state["done"] = True

        try:
            with path.open("wb") as dest:
                shutil.copyfileobj(request.stream, dest)
            if not path.stat().st_size:
                abort(400, "The selected MP4 is empty.")
            _scans[sid] = state
            jobs.submit_vod(process)
        except Exception:
            temp.cleanup()
            _scans.pop(sid, None)
            raise
        return jsonify(scan_id=sid), 202

    @app.post("/api/vod/scan")
    def vod_scan():
        import threading, uuid
        d = body()
        url = vod.validate_url(d.get("url", ""))
        start_str = str(d.get("start") or "").strip()
        end_str = str(d.get("end") or "").strip()
        vod.time_range(start_str, end_str)
        channel = str(d.get("channel") or "").strip()
        brief = str(d.get("brief") or "").strip()
        max_moments = max(1, min(8, int(d.get("max_moments") or 6)))
        sid = uuid.uuid4().hex[:10]
        _scans[sid] = {"done": False, "progress": "Starting scan…", "error": None, "result": None}

        def _run():
            try:
                res = vod.scan_url(
                    cfg, url, channel=channel, start_str=start_str, end_str=end_str,
                    brief=brief, max_moments=max_moments,
                    progress=lambda msg, **details: _scans[sid].update(progress=msg, **details),
                )
                _scans[sid].update(done=True, result=res)
            except Exception as e:
                _scans[sid].update(done=True, error=str(e)[:260])

        threading.Thread(target=_run, daemon=True).start()
        return jsonify(scan_id=sid)

    @app.get("/api/vod/scan/<scan_id>")
    def vod_scan_status(scan_id):
        st = _scans.get(scan_id)
        if not st:
            abort(404, "Scan not found.")
        return jsonify(st)

    @app.post("/api/clip-url")
    def clip_from_url():
        d = body()
        url = vod.validate_url(d.get("url", ""))
        start_str = str(d.get("start") or "").strip()
        end_str = str(d.get("end") or "").strip()
        vod.time_range(start_str, end_str)
        duration_s = float(d.get("duration") or 60.0)
        count = max(1, min(5, int(d.get("count") or 1)))
        channel = str(d.get("channel") or "").strip()
        brief = str(d.get("brief") or "").strip()
        moments = d.get("moments") if isinstance(d.get("moments"), list) else None
        scan_ai = bool(d.get("scan_ai", True))
        ch_label = vod._safe_channel(channel, "url")
        eid = hub.add_event(ch_label, 0.0, 0, manual=True)
        sid = uuid.uuid4().hex
        state = _scans[sid] = {"done": False, "progress": "Waiting to process…"}

        def report(message, **details):
            state.update(progress=message, **details)

        def process():
            try:
                result = vod.clip_url(cfg, out_dir, url, channel, start_str, end_str,
                                      duration_s, eid, count, brief, moments, scan_ai, progress=report)
                if result:
                    state["result"] = {"ok": True}
                else:
                    event = next((item for item in hub.snapshot()["events"] if item["id"] == eid), {})
                    state["error"] = event.get("detail") or "Could not create a clip from this link."
            except Exception as exc:
                state["error"] = str(exc)[-400:]
                hub.update_event(eid, "failed", state["error"])
            finally:
                state["done"] = True

        jobs.submit_vod(process)
        return jsonify(ok=True, scan_id=sid)

    @app.get("/api/channels/<name>/frame.png")
    def frame(name):
        name = parse_channel(name)
        segs = sorted((buf_dir / name).glob("seg_*.ts"))
        if len(segs) < 2:
            abort(404, "No footage recorded yet. Wait until the channel says Recording.")
        target = buf_dir / name / "frame.png"
        try:
            subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                            "-i", str(segs[-2]), "-frames:v", "1", str(target)],
                           check=True, timeout=30)
        except (subprocess.SubprocessError, OSError):
            abort(500, "Could not grab a frame.")
        resp = send_file(target, mimetype="image/png", max_age=0)
        resp.headers["Cache-Control"] = "no-store"
        return resp

    # ---- settings + health -----------------------------------------------
    @app.get("/api/settings")
    def get_settings():
        return jsonify(manager.settings())

    @app.post("/api/settings")
    def post_settings():
        manager.update_settings(body().get("values", {}))
        return jsonify(manager.settings())

    @app.get("/api/doctor")
    def get_doctor():
        return jsonify(doctor.run(cfg, buf_dir))

    @app.post("/api/doctor/judge")
    def test_judge():
        ok, message = judge.test(cfg)
        return jsonify(ok=ok, message=message)

    return app
