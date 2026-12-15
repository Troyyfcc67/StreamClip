"""Chat-speed spike detection. Pure logic, no I/O, easy to test."""
import threading
from collections import deque
from dataclasses import dataclass


@dataclass
class Spike:
    time: float       # when it was detected (unix seconds)
    count: int        # messages in the window
    baseline: float   # normal messages per window
    ratio: float      # count / baseline


class SpikeDetector:
    def __init__(self, window=20, baseline_s=600, multiplier=3.0,
                 min_messages=12, cooldown=90, warmup=180):
        self.window = window
        self.baseline_s = baseline_s
        self.multiplier = multiplier
        self.min_messages = min_messages
        self.cooldown = cooldown
        self.warmup = warmup
        self.stamps = deque()
        self.started = None
        self.last_spike = -1e18
        self.lock = threading.Lock()

    def add(self, ts):
        with self.lock:
            if self.started is None:
                self.started = ts
            self.stamps.append(ts)

    def start(self, now):
        """Mark when watching began (so warmup counts even if chat is quiet)."""
        with self.lock:
            if self.started is None:
                self.started = now

    def _prune(self, now):
        horizon = now - self.baseline_s - self.window
        while self.stamps and self.stamps[0] < horizon:
            self.stamps.popleft()

    def _measure(self, now):
        """(messages in current window, normal messages per window or None)."""
        self._prune(now)
        win_start = now - self.window
        current = sum(1 for t in self.stamps if t >= win_start)
        if self.started is None:
            return current, None
        span = min(self.baseline_s, now - self.started) - self.window
        if span < self.window:
            return current, None
        older = sum(1 for t in self.stamps if now - self.baseline_s <= t < win_start)
        return current, max(older / (span / self.window), 2.0)

    def threshold(self, baseline):
        """Messages per window needed to count as a spike."""
        return max(self.min_messages, self.multiplier * baseline)

    def stats(self, now):
        with self.lock:
            current, baseline = self._measure(now)
            started = self.started if self.started is not None else now
            return {
                "current": current,
                "baseline": baseline,
                "threshold": self.threshold(baseline) if baseline else None,
                "ratio": (current / baseline) if baseline else None,
                "warmup_left": max(0.0, self.warmup - (now - started)),
                "cooldown_left": max(0.0, self.cooldown - (now - self.last_spike)),
            }

    def check(self, now):
        with self.lock:
            if self.started is None or now - self.started < self.warmup:
                return None
            if now - self.last_spike < self.cooldown:
                return None
            current, baseline = self._measure(now)
            if baseline is None or current < self.min_messages:
                return None
            ratio = current / baseline
            if ratio >= self.multiplier:
                self.last_spike = now
                return Spike(now, current, baseline, ratio)
            return None
