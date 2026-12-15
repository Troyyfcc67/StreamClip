"""Finds funny / ridiculous things the streamer SAYS, even when chat stays calm.

Every `scan_seconds` it listens to the last `window_seconds` of the buffered
stream (audio only, so it is cheap), transcribes it with the same local Whisper
model the clips use, and -- only if something looks worth a look -- asks the AI
judge whether the speech is funny enough to clip.

To save the free AI quota and your CPU, the AI is only asked when the audio
shows a sign of excitement: a loud burst compared with the rest of the window,
laughter, or reaction words ("no way", "oh my god", "what the", ...). It is also
limited to one question per `ai_min_gap_seconds` and `ai_max_per_hour` per hour.
"""
import re
import subprocess
import tempfile
import threading
import time
from collections import deque
from pathlib import Path

import numpy as np

from . import judge, transcribe
from .hub import hub

REACTION = re.compile(                      # excitement, laughter, shock
    r"\b(ha(ha)+|lol|lmao|lmfao|rofl|oh my (god|gosh)|omg|no way|what the|wtf|"
    r"holy|bro+|dude|you('re| are) (kidding|joking)|"
    r"i can'?t|dead|insane|crazy|unbelievable|what is (this|that)|"
    r"shut up|oh no+|nooo+|yooo+|let'?s go+)\b", re.I)

FRUSTRATION = re.compile(                   # disappointment, annoyance, deadpan
    r"\b(really,? (bro|man|dude|dawg)|seriously|are you (kidding|serious|for real)|"
    r"damn+(it)?|dammit|goddamn|come on|oh come on|not again|bruh+|ugh+|"
    r"why (would|did|is|does|do)|you('ve| have) got to be|give me a break|"
    r"what the (hell|heck)|no no+|that'?s (so |just )?(bad|trash|garbage|unreal)|"
    r"i hate (this|that)|(this|that) is (so )?(stupid|dumb|bs)|bullshit|"
    r"fuck(ing)?|shit|crap|hell no|thanks a lot|great,? just great|nice one)\b", re.I)


def loud_ratio(audio, sr=16000):
    """Loudest 1-second stretch divided by the typical (median) one."""
    n = audio.size // sr
    if n < 5:
        return 0.0
    rms = np.sqrt((audio[: n * sr].reshape(n, sr) ** 2).mean(axis=1))
    typical = float(np.median(rms))
    if typical < 1e-4:
        return 0.0
    return float(rms.max() / typical)


def looks_exciting(words, audio, min_ratio=2.0):
    """Cheap check that decides whether the AI is worth asking."""
    text = " ".join(w.text for w in words)
    if len(words) < 12:
        return False, "too little speech"
    if REACTION.search(text):
        return True, "reaction words"
    if FRUSTRATION.search(text):
        return True, "disappointed / frustrated words"
    if text.count("!") >= 2 or text.count("?!") >= 1:
        return True, "excited speech"
    r = loud_ratio(audio)
    if r >= min_ratio:
        return True, f"loud burst x{r:.1f}"
    return False, "nothing stands out"


def _audio_from_segments(paths):
    """Concatenate .ts segments into 16 kHz mono float32 samples."""
    with tempfile.TemporaryDirectory() as tmp:
        lst = Path(tmp) / "list.txt"
        with open(lst, "w", encoding="utf-8") as f:
            for p in paths:
                f.write("file '{}'\n".format(Path(p).resolve().as_posix().replace("'", r"'\''")))
        r = subprocess.run(
            ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
             "-f", "concat", "-safe", "0", "-i", str(lst),
             "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "pipe:1"],
            capture_output=True)
    if r.returncode != 0:
        return np.zeros(0, dtype=np.float32)
    return np.frombuffer(r.stdout, dtype=np.float32)


class SpeechScanner(threading.Thread):
    """One per watched channel. Calls on_moment(moment_time, score, why)."""

    def __init__(self, cfg, channel, recorder, detector, on_moment):
        super().__init__(daemon=True, name=f"speech-{channel}")
        self.cfg = cfg
        self.channel = channel
        self.recorder = recorder
        self.detector = detector
        self.on_moment = on_moment
        self.stop_flag = threading.Event()
        self.last_ai = 0.0
        self.ai_calls = deque()
        self.last_trigger = 0.0

    def stop(self):
        self.stop_flag.set()

    def _settings(self):
        s = self.cfg.get("speech", {})
        return (s.get("enabled", True), s)

    def run(self):
        # let the buffer fill and the recorder connect before the first scan
        self.stop_flag.wait(60)
        warned = False
        while not self.stop_flag.is_set():
            enabled, s = self._settings()
            interval = max(20, int(s.get("scan_seconds", 60)))
            if enabled:
                if not judge.available(self.cfg):
                    if not warned:
                        hub.log("speech scan is off: no AI key is set "
                                "(it needs the AI to judge what was said)", self.channel, "warn")
                        warned = True
                else:
                    try:
                        self.scan_once(s)
                    except Exception as e:      # never let the scanner die
                        hub.log(f"speech scan error: {e}", self.channel, "warn")
            self.stop_flag.wait(interval)

    def scan_once(self, s):
        now = time.time()
        if self.recorder.status()["state"] != "recording":
            return
        d = self.detector
        if now - d.last_spike < d.cooldown or now - self.last_trigger < d.cooldown:
            return                                  # a clip was just made
        seg_len = self.cfg["stream"]["segment_seconds"]
        window = int(s.get("window_seconds", 50))
        segs = [(t, p) for t, p in self.recorder.segments() if t + seg_len <= now - 3]
        segs = segs[-max(3, window // seg_len):]
        if len(segs) < 3:
            return
        start_abs = segs[0][0]
        audio = _audio_from_segments([p for _, p in segs])
        w = self.cfg["whisper"]
        words = transcribe.transcribe_audio(audio, w["model"], w["language"])
        ok, why = looks_exciting(words, audio, float(s.get("loud_ratio", 2.0)))
        if not ok:
            # A dry or quiet line ("well, that was a mistake") has no loud
            # sign, so every so often ask the AI about plain speech too.
            quiet_every = float(s.get("quiet_check_seconds", 300))
            if len(words) < 40 or now - self.last_ai < quiet_every:
                return
            why = "routine check"

        gap = float(s.get("ai_min_gap_seconds", 90))
        cap = int(s.get("ai_max_per_hour", 25))
        while self.ai_calls and now - self.ai_calls[0] > 3600:
            self.ai_calls.popleft()
        if now - self.last_ai < gap or len(self.ai_calls) >= cap:
            return
        self.last_ai = now
        self.ai_calls.append(now)

        res = judge.judge_speech(self.cfg, self.channel, words)
        if not res:
            return
        need = float(s.get("min_score", self.cfg["judge"]["min_score"]))
        if res["score"] < need:
            return
        end_rel = res["moment_end"] if res["moment_end"] is not None else words[-1].end
        end_rel = min(max(end_rel, 0.0), words[-1].end + 2)
        moment = min(start_abs + end_rel + 3.0, time.time())
        self.last_trigger = time.time()
        self.on_moment(moment, res["score"], f"{res['why']} ({why})")
