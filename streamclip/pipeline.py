"""Turns a spike into a finished clip. One job at a time (CPU friendly)."""
import queue
import shutil
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from uuid import uuid4

from . import autopost, captions, clipper, jobs, judge, render, store, transcribe
from . import facecam as facecam_mod
from .chat import hype_tokens
from .hub import hub


@dataclass
class Job:
    channel: str
    spike: object
    recorder: object
    chatlog: object
    facecam: list | None = None
    event_id: int | None = None
    game_crop: list | None = None
    facecam_out: list | None = None
    game_out: list | None = None


class Pipeline(threading.Thread):
    def __init__(self, cfg, output_dir):
        super().__init__(daemon=True, name="pipeline")
        self.cfg = cfg
        self.out = Path(output_dir)
        self.q = queue.Queue()

    def submit(self, job):
        self.q.put(job)

    def run(self):
        while True:
            job = self.q.get()
            try:
                self.handle(job)
            except Exception as e:
                hub.log(f"clip failed: {e}", job.channel, "error")
                hub.update_event(job.event_id, "failed", str(e)[:200])
            finally:
                hub.set_stage("idle")

    def handle(self, job):
        c = self.cfg["clip"]
        seg_len = self.cfg["stream"]["segment_seconds"]
        # Keep extra footage on both sides: the AI sees the lead-up and the
        # aftermath before it decides, and you can move start/end later.
        a = job.spike.time - c["pre_seconds"] - float(c.get("extra_before", 20))
        b = job.spike.time + c["post_seconds"] + float(c.get("extra_after", 15))
        hub.update_event(job.event_id, "processing", "waiting for the footage to finish")
        # Wait until the buffer has recorded the whole window.
        while True:
            wait = b + seg_len + 3 - time.time()
            if wait <= 0:
                break
            hub.set_stage("waiting", f"{job.channel}: {int(wait)} s until the moment is fully recorded")
            time.sleep(min(wait, 1))

        stamp = datetime.fromtimestamp(job.spike.time).strftime("%Y%m%d-%H%M%S")
        clip_id = f"{job.channel}-{stamp}-{uuid4().hex[:8]}"
        clip_dir = self.out / clip_id
        clip_dir.mkdir(parents=True, exist_ok=True)
        hub.set_stage("cutting", f"{job.channel}: cutting the footage")
        t0 = clipper.build_raw(job.recorder.segments(), a, b, seg_len, clip_dir / "source.mp4")
        if t0 is None:
            hub.log("no footage in the buffer, skipped", job.channel, "warn")
            hub.update_event(job.event_id, "skipped", "no footage in the buffer")
            shutil.rmtree(clip_dir, ignore_errors=True)
            return
        chat_sample = job.chatlog.between(a, b)
        process_source(self.cfg, clip_dir, clip_id, job.channel, job.spike,
                       chat_sample, job.facecam, job.event_id, t0, job.game_crop,
                       job.facecam_out, job.game_out)


def process_source(cfg, clip_dir, clip_id, channel, spike, chat_sample, facecam,
                   event_id=None, t0=None, game_crop=None, facecam_out=None, game_out=None,
                   keep_always=False, source_url=None, progress=None):
    """source.mp4 in clip_dir -> AI verdict -> final.mp4 + meta.json (or discard).

    t0 = unix time of the source's first frame (None for demo/URL videos).
    keep_always=True keeps the clip in My clips even if AI scores it below min_score."""
    clip_dir = Path(clip_dir)
    src = clip_dir / "source.mp4"
    c = cfg["clip"]
    w = cfg["whisper"]
    dur = clipper.duration(src)
    report = progress or (lambda _message: None)
    report("Transcribing the selected footage…")
    hub.set_stage("transcribing", f"{channel}: listening to the audio")
    hub.log("transcribing", channel)
    words = transcribe.transcribe(src, w["model"], w["language"])
    transcript = " ".join(x.text for x in words)

    report("Evaluating the moment and preparing a title…")
    hub.set_stage("judging", f"{channel}: the AI is watching the moment and writing a title")
    verdict = judge.judge(cfg, channel, spike, transcript, chat_sample,
                          hype_tokens(chat_sample), words, video=src, t0=t0, length=dur)
    min_score = cfg["judge"]["min_score"]
    rejected_by_ai = verdict.get("judged") and (not verdict["clip"] or verdict["score"] < min_score)
    if rejected_by_ai:
        hub.log(f"kept for review (AI scored {verdict['score']:g}: {verdict['reason']})", channel)
    if not verdict.get("judged"):
        hub.log(f"kept WITHOUT an AI check ({verdict.get('judge_error', 'no judge')})",
                channel, "warn")

    # The window to post: the AI's pick (setup -> payoff, 10-60 s), or the
    # full/usual window when AI didn't judge or gave low score.
    lo, hi = float(c.get("min_seconds", 10)), float(c.get("max_seconds", 60))
    a, b = verdict.get("start"), verdict.get("end")
    if rejected_by_ai and dur <= hi and keep_always:
        a, b = 0.0, dur
    elif (not verdict.get("judged") or a is None or b is None or b <= a) and t0 is not None and spike.time:
        a = spike.time - t0 - c["pre_seconds"]
        b = spike.time - t0 + c["post_seconds"]
    start, end = clipper.choose_window(a, b, dur, lo, hi) if dur > 0 else (0.0, 0.0)

    if not facecam and c.get("auto_facecam", True):
        hub.set_stage("rendering", f"{channel}: looking for the facecam")
        facecam = facecam_mod.detect(src, channel, c.get("face_zoom", 2.6))

    title_style = captions.next_title_style(cfg)
    meta = {
        "id": clip_id, "channel": channel, "created": datetime.now().isoformat(timespec="seconds"),
        "title": verdict["title"], "titles": verdict.get("titles", []),
        "title_style": title_style,
        "caption": verdict.get("caption", ""),
        "tags": verdict.get("tags", []),
        "score": verdict["score"], "judged": bool(verdict.get("judged")),
        "judge_error": verdict.get("judge_error"),
        "what_happens": verdict.get("what_happens", ""), "reason": verdict["reason"],
        "sfx_cues": verdict.get("sfx_cues", []),
        "cam_segments": [],
        "ratio": round(spike.ratio, 1), "messages": spike.count,
        "transcript": transcript, "status": "pending",
        "edit": {"start": round(start, 2), "end": round(end, 2), "source_len": round(dur, 2),
                 "ai_start": round(start, 2), "ai_end": round(end, 2),
                 "moment": round(spike.time - t0, 1) if t0 and spike.time else None},
        "t0": t0, "facecam": facecam, "game_crop": game_crop,
        "facecam_out": facecam_out, "game_out": game_out, "rev": 0,
        "words": [[round(x.start, 2), round(x.end, 2), x.text] for x in words],
        "chat": [[round(ts, 1), u, t[:200]] for ts, u, t in chat_sample[-300:]],
    }
    if source_url:
        meta["source_url"] = source_url
    store.write_meta(clip_dir, meta)
    report("Rendering the vertical clip…")
    hub.set_stage("rendering", f"{channel}: rendering the vertical short")
    hub.log(f"rendering '{meta['title']}' ({start:.0f}-{end:.0f} of {dur:.0f} s)", channel)
    changed = render.render_clip(cfg, clip_dir, meta,
                                 stage=lambda text: hub.set_stage("rendering", text))
    meta = store.patch_meta(clip_dir, changed)
    hub.log("clip ready for review", channel)
    hub.update_event(event_id, "clip", meta["title"])
    # High AI score + auto-post on: wait briefly to compare nearby spikes
    # and post only the best clip in the background.
    if autopost.wants_auto(cfg, meta, clip_dir.parent):
        autopost.queue_auto(cfg, clip_dir)
    return meta
