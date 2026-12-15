"""Download and clip any video/VOD URL (YouTube, Twitch VOD, Kick, X, etc.) via yt-dlp."""
import re
import os
import math
import shutil
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse
from uuid import uuid4

import numpy as np

from . import clipper, judge, pipeline, transcribe
from .hub import hub
from .spike import Spike


def parse_time(raw):
    """Parse '', '90', '1:30', or '1:02:03' into seconds (or None)."""
    s = str(raw if raw is not None else "").strip()
    if not s:
        return None
    parts = s.split(":")
    if not 1 <= len(parts) <= 3 or not all(re.fullmatch(r"\d+(?:\.\d+)?", p) for p in parts):
        raise ValueError("Start time must be seconds (e.g. 90) or MM:SS / HH:MM:SS.")
    try:
        nums = [float(p) for p in parts]
    except ValueError:
        raise ValueError("Start time must use numbers like 12:30.")
    total = 0.0
    for n in nums:
        if n < 0:
            raise ValueError("Start time cannot be negative.")
        total = total * 60.0 + n
    if not math.isfinite(total):
        raise ValueError("Time is too large.")
    return total


def time_range(start, end):
    start, end = parse_time(start), parse_time(end)
    if end is not None and end <= (start or 0):
        raise ValueError("End time must be after start time.")
    return start, end


def validate_url(url):
    u = str(url or "").strip()
    p = urlparse(u)
    if p.scheme not in ("http", "https") or not p.netloc:
        raise ValueError("Enter a valid http:// or https:// video or VOD URL.")
    return u


def _safe_channel(raw, fallback="vod"):
    s = re.sub(r"[^a-z0-9_]", "", str(raw or "").strip().lower().replace(" ", "_"))[:25]
    return s if len(s) >= 2 else fallback


def _pick_peak_windows(video_path, count=1, target_len=90.0, start_s=0.0, end_s=None):
    """For long videos without a manual timestamp, pick up to `count` non-overlapping
    loudest speech/reaction slices spaced at least `target_len` apart."""
    total = clipper.duration(video_path)
    dur = min(end_s if end_s is not None else total, total) - start_s
    if dur <= 0:
        raise ValueError("No footage in the selected time range.")
    if dur <= target_len + 5:
        return [(start_s, start_s + dur)]
    # Keep one RMS reading per second, even for multi-hour recordings.
    levels = []
    if clipper._has_audio(video_path):
        with subprocess.Popen([
            "ffmpeg", "-nostdin", "-v", "error", "-ss", str(start_s), "-i", str(video_path),
            "-t", str(dur), "-map", "0:a:0", "-ac", "1", "-ar", "8000",
            "-f", "f32le", "pipe:1"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
            while block := proc.stdout.read(32000):
                samples = np.frombuffer(block, dtype="<f4")
                levels.append(float(np.sqrt(np.mean(samples * samples))))
            if proc.wait():
                raise ValueError("Could not decode audio in the selected range.")
    n_sec = len(levels)
    if n_sec < 10:
        n = min(count, max(1, int(dur // target_len)))
        return [(start_s + i * dur / n, start_s + i * dur / n + min(dur, target_len)) for i in range(n)]
    win = np.ones(5) / 5.0
    smooth = np.convolve(levels, win, mode="same")
    lo_idx = min(5, max(0, n_sec - 1))
    hi_idx = max(lo_idx + 1, n_sec - 5)
    order = np.argsort(smooth[lo_idx:hi_idx])[::-1]
    windows = []
    for idx in order:
        peak_s = float(lo_idx + int(idx))
        start = max(0.0, peak_s - target_len * 0.62)
        end = min(dur, start + target_len)
        if end - start < target_len and start > 0:
            start = max(0.0, end - target_len)
        if any(not (end <= a + 5 or start >= b - 5) for a, b in windows):
            continue
        windows.append((round(start, 2), round(end, 2)))
        if len(windows) >= count:
            break
    return [(start_s + a, start_s + b) for a, b in sorted(windows)]


def clip_file(cfg, out_dir, path, channel, start=None, end=None, count=1):
    channel = _safe_channel(channel, "mp4")
    layout = next((c for c in cfg["channels"] if c["name"].lower() == channel), {})
    windows = _pick_peak_windows(path, count, start_s=start or 0.0, end_s=end)
    ids = []
    for a, b in windows:
        cid = f"{channel}-file-{uuid4().hex[:12]}"
        folder = Path(out_dir) / cid
        folder.mkdir()
        try:
            # Keep the complete upload available to every short without duplicating it.
            try:
                os.link(path, folder / "original.mp4")
            except OSError:
                shutil.copyfile(path, folder / "original.mp4")
            clipper.cut(path, a, b - a, folder / "source.mp4")
            pipeline.process_source(cfg, folder, cid, channel, Spike(0, 0, 0, 0),
                                    [], layout.get("facecam"), game_crop=layout.get("game_crop"),
                                    facecam_out=layout.get("facecam_out"), game_out=layout.get("game_out"),
                                    keep_always=True)
        except Exception:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        ids.append(cid)
    return ids


def _ts_sec(ts):
    parts = ts.replace(",", ".").strip().split(":")
    total = 0.0
    for p in parts:
        total = total * 60.0 + float(p)
    return total


def _parse_sub_file(path, start_s=None, end_s=None):
    """Parse VTT or SRT subtitles into clean [(start_sec, end_sec, text), ...]."""
    raw = Path(path).read_text(encoding="utf-8", errors="replace")
    raw = re.sub(r"<\d{2}:\d{2}:\d{2}\.\d+>", "", raw)
    raw = re.sub(r"</?[^>]+>", "", raw)
    blocks = re.split(r"\r?\n\r?\n+", raw)
    lines, prev_txt = [], ""
    pat = re.compile(r"((?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{3})\s*-->\s*((?:\d{1,2}:)?\d{2}:\d{2}[.,]\d{3})")
    for blk in blocks:
        m = pat.search(blk)
        if not m:
            continue
        s, e = _ts_sec(m.group(1)), _ts_sec(m.group(2))
        if start_s is not None and e < start_s:
            continue
        if end_s is not None and s > end_s:
            continue
        after = blk[m.end():].splitlines()
        txt = " ".join(x.strip() for x in after[1:] if x.strip() and not x.strip().isdigit()).strip()
        txt = re.sub(r"\s+", " ", txt)
        if not txt or txt == prev_txt:
            continue
        # Merge rolling incremental auto-captions cleanly
        if prev_txt and txt.startswith(prev_txt):
            txt = txt[len(prev_txt):].strip()
        prev_txt = (prev_txt + " " + txt).strip() if txt else prev_txt
        if len(prev_txt) > 300:
            prev_txt = prev_txt[-200:]
        if txt:
            lines.append((round(s, 2), round(e, 2), txt))
    return lines


def _grab_timed_transcript(cfg, url, td_path, vid_dur, start_s=None, end_s=None, progress=None):
    """Try fast subtitle download first (~2s on YouTube), falling back to
    audio-only download + faster-whisper for Twitch VODs/clips."""
    import yt_dlp
    from yt_dlp.utils import download_range_func

    say = progress or (lambda _m: None)
    say("Checking for existing captions…")
    try:
        sub_opts = {
            "quiet": True, "no_warnings": True, "noplaylist": True,
            "skip_download": True, "writesubtitles": True, "writeautomaticsub": True,
            "subtitleslangs": ["en.*", "en"], "subtitlesformat": "vtt/srt",
            "outtmpl": str(td_path / "subs.%(ext)s"),
        }
        with yt_dlp.YoutubeDL(sub_opts) as ydl:
            ydl.download([url])
        sub_files = [p for p in td_path.iterdir() if p.suffix.lower() in (".vtt", ".srt")]
        if sub_files:
            lines = _parse_sub_file(sub_files[0], start_s, end_s)
            if len(lines) >= 3:
                return lines, "captions", None
    except Exception:
        pass

    say("Downloading audio stream for speech scan…")
    aud_opts = {
        "quiet": True, "no_warnings": True, "noplaylist": True,
        "format": "bestaudio/best",
        "outtmpl": str(td_path / "audio.%(ext)s"),
    }
    base_off = 0.0
    if start_s is not None or end_s is not None:
        a = max(0.0, float(start_s or 0.0))
        b = float(end_s) if end_s is not None else min(vid_dur or (a + 2400), a + 2400)
        if b > a + 3:
            aud_opts["download_ranges"] = download_range_func(None, [(a, b)])
            base_off = a
    elif vid_dur > 2400:
        aud_opts["download_ranges"] = download_range_func(None, [(0.0, 2400.0)])

    with yt_dlp.YoutubeDL(aud_opts) as ydl:
        ydl.download([url])
    aud_files = [p for p in td_path.iterdir() if p.is_file() and p.name.startswith("audio.")]
    if not aud_files:
        return [], "none", None
    aud_path = aud_files[0]
    say("Transcribing speech with Whisper…")
    words = transcribe.transcribe(aud_path, cfg["whisper"]["model"], cfg["whisper"]["language"])
    lines, cur, cur_s = [], [], None
    for w in words:
        ws = w.start + base_off
        we = w.end + base_off
        if cur_s is None:
            cur_s = ws
        cur.append(w.text)
        if we - cur_s >= 5.0 or w.text[-1:] in ".?!":
            lines.append((round(cur_s, 2), round(we, 2), " ".join(cur)))
            cur, cur_s = [], None
    if cur:
        lines.append((round(cur_s, 2), round(words[-1].end + base_off, 2), " ".join(cur)))
    return lines, "whisper", aud_path


def scan_url(cfg, url, channel="", start_str="", end_str="", brief="", max_moments=6, progress=None):
    """Scan a YouTube/Twitch/Kick link for viral moments without downloading 1080p video."""
    import yt_dlp

    url = validate_url(url)
    start_s = parse_time(start_str)
    end_s = parse_time(end_str)
    if start_s is not None and end_s is not None and end_s <= start_s + 5:
        raise ValueError("End time must be after start time.")
    say = progress or (lambda _message, **_details: None)
    say("Fetching video info…")

    with tempfile.TemporaryDirectory(prefix="sc_scan_") as td:
        td_path = Path(td)
        with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "noplaylist": True}) as ydl:
            info = ydl.extract_info(url, download=False)
        if isinstance(info, dict) and info.get("entries"):
            entries = [e for e in info["entries"] if e]
            info = entries[0] if entries else info
        info = info or {}
        ch_name = _safe_channel(channel or info.get("uploader_id") or info.get("uploader") or info.get("channel") or "vod")
        vid_title = str(info.get("title") or "")[:140]
        vid_dur = float(info.get("duration") or 0.0)
        thumb = str(info.get("thumbnail") or "")
        say("Preparing the source…", title=vid_title, thumbnail=thumb)

        lines, src_mode, aud_path = _grab_timed_transcript(cfg, url, td_path, vid_dur, start_s, end_s, say)
        moments, err = ([], None)
        if lines:
            say(f"AI is scanning {len(lines)} dialogue segments for viral moments…")
            moments, err = judge.find_viral_moments(cfg, ch_name, vid_title, lines, brief=brief, max_moments=max_moments)

        if not moments and aud_path and aud_path.exists():
            say("Falling back to audio energy peaks…")
            wins = _pick_peak_windows(aud_path, count=min(3, max_moments), target_len=45.0)
            off = float(start_s or 0.0)
            moments = [{
                "start": round(a + off, 1), "end": round(b + off, 1), "duration": round(b - a, 1),
                "score": 6.5, "funny": False, "title": "LOUD REACTION PEAK",
                "summary": "High-energy audio peak found in the video.",
                "reason": err or "Picked by peak audio reaction level.",
            } for a, b in wins]
            src_mode = "audio_peaks"
        elif not moments and vid_dur > 0 and vid_dur <= 90:
            moments = [{
                "start": 0.0, "end": round(vid_dur, 1), "duration": round(vid_dur, 1),
                "score": 6.5, "funny": False, "title": judge.short_title(vid_title) or "SHORT CLIP",
                "summary": vid_title or "Short video", "reason": err or "Full short clip.",
            }]
        return {
            "ok": True, "url": url, "channel": ch_name, "title": vid_title,
            "duration": round(vid_dur, 1), "thumbnail": thumb,
            "source": src_mode, "moments": moments, "note": err,
        }


def clip_url(cfg, out_dir, url, channel="", start_str="", end_str="", duration_s=60.0,
             event_id=None, count=1, brief="", moments=None, scan_ai=True, progress=None):
    """Download URL (chosen viral moments or timed slice via yt-dlp) and run StreamClip's pipeline."""
    import yt_dlp
    from yt_dlp.utils import download_range_func

    url = validate_url(url)
    start_req = parse_time(start_str)
    end_req = parse_time(end_str)
    dur_req = max(10.0, min(90.0, float(duration_s or 60.0)))
    ch_hint = _safe_channel(channel, "vod")
    out_dir = Path(out_dir)
    report = progress or (lambda _message, **_details: None)
    report("Fetching video information…")

    hub.set_stage("cutting", f"{ch_hint}: fetching video info with yt-dlp")
    hub.update_event(event_id, "processing", "fetching video metadata")
    hub.log(f"downloading from URL: {url}", ch_hint)

    with tempfile.TemporaryDirectory(prefix="sc_vod_") as td:
        td_path = Path(td)
        try:
            with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "noplaylist": True}) as ydl:
                info = ydl.extract_info(url, download=False)
        except Exception as e:
            hub.update_event(event_id, "failed", str(e)[:180])
            hub.log(f"URL fetch failed: {e}", ch_hint, "error")
            hub.set_stage("idle")
            return None

        if isinstance(info, dict) and info.get("entries"):
            entries = [e for e in info["entries"] if e]
            info = entries[0] if entries else info
        info = info or {}
        ch_name = _safe_channel(channel or info.get("uploader_id") or info.get("uploader") or info.get("channel") or "vod")
        vid_dur = float(info.get("duration") or 0.0)
        report("Preparing the source…", title=str(info.get("title") or "")[:140],
               thumbnail=str(info.get("thumbnail") or ""))

        n_clips = max(1, min(5, int(count or 1)))
        # Auto-find viral moments via AI for longer videos when specific moments weren't already passed
        chosen_moments = list(moments or [])
        if not chosen_moments and scan_ai and (vid_dur > 95 or vid_dur == 0) and not (start_req is not None and end_req is None):
            try:
                hub.set_stage("judging", f"{ch_name}: scanning transcript for viral moments")
                hub.update_event(event_id, "processing", "AI scanning for viral moments")
                scan_res = scan_url(cfg, url, channel=ch_name, start_str=start_str, end_str=end_str,
                                    brief=brief, max_moments=n_clips, progress=report)
                chosen_moments = (scan_res.get("moments") or [])[:n_clips]
                if chosen_moments:
                    hub.log(f"AI found {len(chosen_moments)} viral moment(s)", ch_name)
            except Exception as e:
                hub.log(f"AI moment scan skipped ({e}), falling back to video download", ch_name, "warn")

        base_stamp = datetime.now().strftime('%Y%m%d-%H%M%S') + "-" + uuid4().hex[:8]
        clip_dirs = []
        ydl_base = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "format": "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/bestvideo[height<=1080]+bestaudio/best[height<=1080]/best",
            "merge_output_format": "mp4",
        }

        if chosen_moments:
            for idx, m in enumerate(chosen_moments, 1):
                ms = max(0.0, float(m.get("start", 0)) - 10.0)
                me = float(m.get("end", ms + 45)) + 10.0
                if vid_dur > 0:
                    me = min(vid_dur, me)
                if me <= ms + 3:
                    continue
                opts = dict(ydl_base,
                            download_ranges=download_range_func(None, [(ms, me)]),
                            force_keyframes_at_cuts=True,
                            outtmpl=str(td_path / f"dl_{idx}.%(ext)s"))
                hub.set_stage("cutting", f"{ch_name}: downloading clip {idx}/{len(chosen_moments)}")
                report(f"Downloading selected moment {idx} of {len(chosen_moments)}…")
                try:
                    with yt_dlp.YoutubeDL(opts) as ydl:
                        ydl.download([url])
                except Exception as e:
                    hub.log(f"slice {idx} download failed: {e}", ch_name, "error")
                    continue
                files = [p for p in td_path.iterdir() if p.is_file() and p.name.startswith(f"dl_{idx}.") and not p.name.endswith((".part", ".ytdl"))]
                if not files:
                    continue
                cid = f"{ch_name}-url-{base_stamp}" + (f"-{idx}" if len(chosen_moments) > 1 else "")
                cdir = out_dir / cid
                cdir.mkdir(parents=True, exist_ok=True)
                r = subprocess.run([
                    "ffmpeg", "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
                    "-i", str(files[0]), "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", str(cdir / "source.mp4"),
                ], capture_output=True, text=True)
                if r.returncode == 0:
                    clip_dirs.append((cid, cdir))
        else:
            ydl_opts = dict(ydl_base, outtmpl=str(td_path / "dl.%(ext)s"))
            if start_req is not None or end_req is not None:
                dl_a = start_req or 0.0
                dl_b = end_req if end_req is not None else dl_a + dur_req
                if vid_dur > 0:
                    dl_b = min(vid_dur, dl_b)
                if dl_b <= dl_a + 3:
                    raise ValueError("Requested start time is past the end of the video.")
                ydl_opts["download_ranges"] = download_range_func(None, [(dl_a, dl_b)])
                ydl_opts["force_keyframes_at_cuts"] = True
            elif vid_dur > 600:
                ydl_opts["download_ranges"] = download_range_func(None, [(0.0, 600.0)])

            hub.set_stage("cutting", f"{ch_name}: downloading video via yt-dlp")
            report("Downloading source footage…")
            hub.update_event(event_id, "processing", "downloading video")
            try:
                with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                    ydl.download([url])
            except Exception as e:
                hub.update_event(event_id, "failed", str(e)[:180])
                hub.log(f"URL download failed: {e}", ch_name, "error")
                hub.set_stage("idle")
                return None

            dl_files = [p for p in td_path.iterdir() if p.is_file() and p.suffix.lower() in (".mp4", ".mkv", ".webm", ".mov", ".ts", ".flv", ".m4v")]
            if not dl_files:
                dl_files = [p for p in td_path.iterdir() if p.is_file() and not p.name.endswith((".part", ".ytdl"))]
            if not dl_files:
                hub.update_event(event_id, "failed", "yt-dlp produced no video file")
                hub.log("yt-dlp produced no video file", ch_name, "error")
                hub.set_stage("idle")
                return None
            raw_dl = dl_files[0]
            dl_dur = clipper.duration(raw_dl)
            try:
                if dl_dur > 95.0:
                    windows = _pick_peak_windows(raw_dl, count=n_clips, target_len=90.0)
                    hub.log(f"scanned {dl_dur:.0f}s video, extracted {len(windows)} peak window(s)", ch_name)
                    for idx, (a, b) in enumerate(windows, 1):
                        cid = f"{ch_name}-url-{base_stamp}" + (f"-{idx}" if len(windows) > 1 else "")
                        cdir = out_dir / cid
                        cdir.mkdir(parents=True, exist_ok=True)
                        clipper.cut(raw_dl, a, b - a, cdir / "source.mp4")
                        clip_dirs.append((cid, cdir))
                else:
                    cid = f"{ch_name}-url-{base_stamp}"
                    cdir = out_dir / cid
                    cdir.mkdir(parents=True, exist_ok=True)
                    r = subprocess.run([
                        "ffmpeg", "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
                        "-i", str(raw_dl), "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
                        "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", str(cdir / "source.mp4"),
                    ], capture_output=True, text=True)
                    if r.returncode != 0:
                        raise RuntimeError(r.stderr[-300:] or "ffmpeg conversion failed")
                    clip_dirs.append((cid, cdir))
            except Exception as e:
                hub.update_event(event_id, "failed", str(e)[:180])
                hub.log(f"URL clip prep failed: {e}", ch_name, "error")
                hub.set_stage("idle")
                return None

    if not clip_dirs:
        hub.update_event(event_id, "failed", "no clips extracted from URL")
        hub.set_stage("idle")
        return None

    ch_cfg = next((c for c in cfg.get("channels", []) if c["name"].lower() == ch_name), None)
    facecam = ch_cfg.get("facecam") if ch_cfg else None
    game_crop = ch_cfg.get("game_crop") if ch_cfg else None
    facecam_out = ch_cfg.get("facecam_out") if ch_cfg else None
    game_out = ch_cfg.get("game_out") if ch_cfg else None

    fake = Spike(time=time.time(), count=0, baseline=0.0, ratio=0.0)
    last_meta = None
    try:
        for cid, cdir in clip_dirs:
            last_meta = pipeline.process_source(
                cfg, cdir, cid, ch_name, fake, [], facecam,
                event_id=event_id, t0=None, game_crop=game_crop,
                facecam_out=facecam_out, game_out=game_out,
                keep_always=True, source_url=url, progress=report,
            )
        return last_meta
    finally:
        hub.set_stage("idle")
