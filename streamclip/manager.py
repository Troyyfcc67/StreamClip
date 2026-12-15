"""Runs the watchers (recorder + chat + spike detector per channel).

The dashboard talks to this class. With live=False (the `web` command) it only
edits settings and never starts any recording.
"""
import re
import shutil
import threading
import time
from collections import deque
from dataclasses import dataclass, field

from . import config, pipeline, speech, store
from .chat import ChatLog, TwitchChat, hype_tokens
from .hub import hub
from .recorder import Recorder
from .spike import Spike, SpikeDetector

NAME_RE = re.compile(r"^[a-z0-9_]{3,25}$")


def parse_channel(raw):
    """Accepts 'name', '#name' or a twitch.tv URL."""
    s = (raw or "").strip().lower()
    s = re.sub(r"^https?://(www\.)?twitch\.tv/", "", s)
    s = s.split("/")[0].split("?")[0].lstrip("#@")
    if not NAME_RE.match(s):
        raise ValueError("Enter a Twitch channel name: 3 to 25 letters, numbers or underscores.")
    return s


def parse_facecam(raw):
    if not raw:
        return None
    try:
        x, y, w, h = [int(v) for v in raw]
    except (TypeError, ValueError):
        raise ValueError("Facecam needs four whole numbers: x, y, width, height.")
    if min(x, y) < 0 or min(w, h) < 16 or max(x, y, w, h) > 8000:
        raise ValueError("Facecam numbers are out of range.")
    return [x, y, w, h]


@dataclass
class Watcher:
    name: str
    recorder: Recorder
    chatlog: ChatLog
    detector: SpikeDetector
    chat: TwitchChat
    facecam: list | None = None
    game_crop: list | None = None
    facecam_out: list | None = None
    game_out: list | None = None
    scanner: object | None = None
    messages: int = 0
    last_state: str = ""
    history: deque = field(default_factory=lambda: deque(maxlen=300))


class Manager:
    def __init__(self, cfg, out_dir, buf_dir, live=True):
        self.cfg = cfg
        self.out = out_dir
        self.buf = buf_dir
        self.live = live
        self.lock = threading.RLock()
        self.watchers = {}
        self.started = time.time()
        self._last_cleanup = 0.0
        self.stop_flag = threading.Event()
        self.pipeline = None
        if live:
            self.pipeline = pipeline.Pipeline(cfg, out_dir)
            self.pipeline.start()
            for ch in cfg["channels"]:
                self._spawn(ch["name"].lower(), ch.get("facecam"), ch.get("game_crop"),
                            ch.get("facecam_out"), ch.get("game_out"))
            threading.Thread(target=self._loop, daemon=True, name="manager").start()

    # ---- channels -------------------------------------------------------
    def _spawn(self, name, facecam, game_crop=None, facecam_out=None, game_out=None):
        sp, st = self.cfg["spike"], self.cfg["stream"]
        rec = Recorder(name, self.buf, st["quality"], st["segment_seconds"],
                       self.cfg["general"]["buffer_minutes"])
        log = ChatLog()
        det = SpikeDetector(sp["window_seconds"], sp["baseline_minutes"] * 60,
                            sp["multiplier"], sp["min_messages"],
                            sp["cooldown_seconds"], sp["warmup_minutes"] * 60)
        w = Watcher(name, rec, log, det, None, facecam, game_crop, facecam_out, game_out)

        def on_message(ts, d=det, w=w):
            d.add(ts)
            w.messages += 1

        w.chat = TwitchChat(name, on_message, log)
        det.start(time.time())
        rec.start()
        w.chat.start()
        # Also listen for funny / ridiculous things the streamer says, so a
        # great moment is clipped even when chat stays calm.
        w.scanner = speech.SpeechScanner(
            self.cfg, name, rec, det,
            lambda t, score, why, w=w: self._on_speech(w, t, score, why))
        w.scanner.start()
        self.watchers[name] = w
        hub.log("watching started", name)

    def add_channel(self, raw_name, raw_facecam=None):
        name = parse_channel(raw_name)
        facecam = parse_facecam(raw_facecam)
        with self.lock:
            if any(c["name"].lower() == name for c in self.cfg["channels"]):
                raise ValueError(f"{name} is already in the list.")
            entry = {"name": name}
            if facecam:
                entry["facecam"] = facecam
            self.cfg["channels"].append(entry)
            config.save_overlay(self.cfg)
            if self.live:
                self._spawn(name, facecam)
        return name

    def remove_channel(self, raw_name):
        name = parse_channel(raw_name)
        with self.lock:
            self.cfg["channels"] = [c for c in self.cfg["channels"] if c["name"].lower() != name]
            config.save_overlay(self.cfg)
            w = self.watchers.pop(name, None)
        if w:
            w.recorder.stop()
            w.chat.stop()
            if w.scanner:
                w.scanner.stop()
            hub.log("watching stopped", name)
            def _clean(n=name):
                with self.lock:
                    if n in self.watchers:
                        return
                shutil.rmtree(self.buf / n, ignore_errors=True)
            threading.Timer(3, _clean).start()

    def set_facecam(self, raw_name, raw_facecam):
        name = parse_channel(raw_name)
        facecam = parse_facecam(raw_facecam)
        with self.lock:
            for c in self.cfg["channels"]:
                if c["name"].lower() == name:
                    if facecam:
                        c["facecam"] = facecam
                    else:
                        c.pop("facecam", None)
            config.save_overlay(self.cfg)
            if name in self.watchers:
                self.watchers[name].facecam = facecam

    def set_crop(self, raw_name, raw_facecam, raw_game_crop, raw_facecam_out=None, raw_game_out=None):
        name = parse_channel(raw_name)
        facecam = parse_facecam(raw_facecam)
        game_crop = parse_facecam(raw_game_crop)
        facecam_out = parse_facecam(raw_facecam_out)
        game_out = parse_facecam(raw_game_out)
        with self.lock:
            for c in self.cfg["channels"]:
                if c["name"].lower() == name:
                    for key, val in (("facecam", facecam), ("game_crop", game_crop),
                                     ("facecam_out", facecam_out), ("game_out", game_out)):
                        if val:
                            c[key] = val
                        else:
                            c.pop(key, None)
            config.save_overlay(self.cfg)
            if name in self.watchers:
                w = self.watchers[name]
                w.facecam, w.game_crop = facecam, game_crop
                w.facecam_out, w.game_out = facecam_out, game_out

    # ---- settings -------------------------------------------------------
    def update_settings(self, data):
        clean = config.validate_settings(data)
        pre = clean.get(("clip", "pre_seconds"), self.cfg["clip"]["pre_seconds"])
        post = clean.get(("clip", "post_seconds"), self.cfg["clip"]["post_seconds"])
        if pre + post > 180:
            raise ValueError("Seconds before plus seconds after must be 180 or less.")
        with self.lock:
            for (section, key), value in clean.items():
                self.cfg[section][key] = value
            for w in self.watchers.values():
                d = w.detector
                d.multiplier = self.cfg["spike"]["multiplier"]
                d.min_messages = self.cfg["spike"]["min_messages"]
                d.cooldown = self.cfg["spike"]["cooldown_seconds"]
            config.save_overlay(self.cfg)

    def settings(self):
        out = {"channels": self.cfg["channels"], "values": {}, "limits": {}}
        for (section, key), (typ, lo, hi, label) in config.EDITABLE.items():
            out["values"].setdefault(section, {})[key] = self.cfg[section][key]
            out["limits"].setdefault(section, {})[key] = {"min": lo, "max": hi, "label": label}
        for (section, key) in config.STYLE_KEYS:
            out["values"].setdefault(section, {})[key] = self.cfg[section][key]
        return out

    # ---- actions --------------------------------------------------------
    def clip_now(self, raw_name):
        name = parse_channel(raw_name)
        w = self.watchers.get(name)
        if not w:
            raise ValueError("That channel is not being watched.")
        if w.recorder.status()["buffer_seconds"] < 20:
            raise ValueError("Not enough footage recorded yet. Wait until the status says Recording.")
        now = time.time()
        st = w.detector.stats(now)
        spike = Spike(now, st["current"], st["baseline"] or 0.0, st["ratio"] or 0.0)
        eid = hub.add_event(name, spike.ratio, spike.count, manual=True)
        hub.log("manual clip requested", name)
        self.pipeline.submit(pipeline.Job(name, spike, w.recorder, w.chatlog, w.facecam, eid, w.game_crop, w.facecam_out, w.game_out))

    # ---- background loop ------------------------------------------------
    def _loop(self):
        while not self.stop_flag.is_set():
            now = time.time()
            with self.lock:
                watchers = list(self.watchers.values())
            for w in watchers:
                try:
                    self._tick(w, now)
                except Exception as e:  # never let one channel kill the loop
                    hub.log(f"internal error: {e}", w.name, "error")
            if now - self._last_cleanup >= 60:
                self._last_cleanup = now
                n = store.cleanup_old_clips(self.out, self.cfg["general"].get("clip_retain_hours", 2.0))
                if n:
                    hub.log(f"deleted {n} clip(s) older than {self.cfg['general'].get('clip_retain_hours', 2.0):g} h")
            self.stop_flag.wait(2)

    def _tick(self, w, now):
        d = w.detector
        st = d.stats(now)
        per_min = 60.0 / d.window
        w.history.append((
            round(now, 1), round(st["current"] * per_min, 1),
            round(st["baseline"] * per_min, 1) if st["baseline"] else None,
            round(st["threshold"] * per_min, 1) if st["threshold"] else None))

        state = w.recorder.status()["state"]
        if state != w.last_state:
            if state == "recording":
                hub.log("recording the stream", w.name)
            elif state == "offline" and w.last_state:
                hub.log("stream is offline, checking again every 20 s", w.name, "warn")
            w.last_state = state

        spike = d.check(now)
        if spike:
            eid = hub.add_event(w.name, spike.ratio, spike.count)
            hub.log(f"chat spike x{spike.ratio:.1f} ({spike.count} messages), clip queued", w.name)
            self.pipeline.submit(pipeline.Job(w.name, spike, w.recorder, w.chatlog, w.facecam, eid, w.game_crop, w.facecam_out, w.game_out))

    def stop(self):
        self.stop_flag.set()
        for w in list(self.watchers.values()):
            w.recorder.stop()
            w.chat.stop()
            if w.scanner:
                w.scanner.stop()

    def _on_speech(self, w, moment_time, score, why):
        """The speech scanner found something funny: queue a clip for it."""
        spike = Spike(moment_time, 0, 0.0, 0.0)
        with w.detector.lock:
            w.detector.last_spike = time.time()     # shared cooldown with chat spikes
        eid = hub.add_event(w.name, 0, 0)
        hub.log(f"funny speech (AI {score:g}/10): {why}, clip queued", w.name)
        self.pipeline.submit(pipeline.Job(w.name, spike, w.recorder, w.chatlog, w.facecam, eid, w.game_crop, w.facecam_out, w.game_out))

    # ---- snapshot for the dashboard --------------------------------------
    def snapshot(self):
        if not self.live:
            return {"running": False}
        now = time.time()
        channels = []
        with self.lock:
            watchers = list(self.watchers.values())
        for w in watchers:
            rec = w.recorder.status()
            st = w.detector.stats(now)
            per_min = 60.0 / w.detector.window
            recent = w.chatlog.between(now - 60, now)
            channels.append({
                "name": w.name,
                "facecam": w.facecam,
                "game_crop": w.game_crop,
                "facecam_out": w.facecam_out,
                "game_out": w.game_out,
                "state": rec["state"],
                "buffer_seconds": rec["buffer_seconds"],
                "chat_connected": w.chat.connected,
                "messages": w.messages,
                "rate": round(st["current"] * per_min, 1),
                "baseline": round(st["baseline"] * per_min, 1) if st["baseline"] else None,
                "threshold": round(st["threshold"] * per_min, 1) if st["threshold"] else None,
                "ratio": round(st["ratio"], 1) if st["ratio"] is not None else None,
                "warmup_left": round(st["warmup_left"]),
                "cooldown_left": round(st["cooldown_left"]),
                "history": list(w.history)[-150:],
                "hype": hype_tokens([m for m in recent if m[0] >= now - 30]),
                "chat": [[round(t, 1), u, txt[:200]] for t, u, txt in recent[-40:]],
            })
        snap = hub.snapshot()
        snap.update({
            "running": True, "now": now, "uptime": round(now - self.started),
            "channels": channels, "queue": self.pipeline.q.qsize(),
            "multiplier": self.cfg["spike"]["multiplier"],
            "min_messages": self.cfg["spike"]["min_messages"],
            "pre_seconds": self.cfg["clip"]["pre_seconds"],
            "post_seconds": self.cfg["clip"]["post_seconds"],
        })
        return snap
