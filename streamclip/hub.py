"""Shared live state: activity log, spike events, counters, pipeline stage.

Everything the dashboard shows that is not per-channel lives here. Thread safe.
"""
import itertools
import threading
import time
from collections import deque


def _safe_print(text):
    try:
        print(text, flush=True)
    except UnicodeEncodeError:
        print(text.encode("ascii", "replace").decode(), flush=True)


class Hub:
    def __init__(self):
        self.lock = threading.Lock()
        self.logs = deque(maxlen=300)
        self.events = deque(maxlen=60)
        self.counters = {"spikes": 0, "clips": 0, "skipped": 0, "failed": 0}
        self.stage = "idle"
        self.stage_detail = ""
        self.stage_since = time.time()
        self._ids = itertools.count(1)

    def log(self, text, channel="", level="info"):
        with self.lock:
            self.logs.append({"t": time.time(), "channel": channel,
                              "level": level, "text": text})
        _safe_print(f"[{channel}] {text}" if channel else text)

    def add_event(self, channel, ratio, count, manual=False):
        with self.lock:
            eid = next(self._ids)
            self.events.appendleft({
                "id": eid, "t": time.time(), "channel": channel,
                "ratio": round(ratio, 1) if ratio else 0, "count": count,
                "manual": manual, "outcome": "queued", "detail": ""})
            self.counters["spikes"] += 1
        return eid

    def update_event(self, eid, outcome, detail=""):
        if eid is None:
            return
        with self.lock:
            for e in self.events:
                if e["id"] == eid:
                    e["outcome"], e["detail"] = outcome, detail
            key = {"clip": "clips", "skipped": "skipped", "failed": "failed"}.get(outcome)
            if key:
                self.counters[key] += 1

    def set_stage(self, stage, detail=""):
        with self.lock:
            self.stage, self.stage_detail, self.stage_since = stage, detail, time.time()

    def snapshot(self):
        with self.lock:
            return {
                "logs": list(self.logs)[-80:],
                "events": list(self.events)[:25],
                "counters": dict(self.counters),
                "stage": self.stage,
                "stage_detail": self.stage_detail,
                "stage_since": self.stage_since,
            }


hub = Hub()
