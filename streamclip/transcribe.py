"""Local speech-to-text with faster-whisper (runs fine on CPU).

Audio is decoded with ffmpeg (already required) instead of faster-whisper's
built-in PyAV reader, which breaks when the installed PyAV version does not
match (error: open() got an unexpected keyword argument 'metadata_errors').
"""
import subprocess
import threading
from dataclasses import dataclass

import numpy as np

from .hub import hub

_model = None
_lock = threading.Lock()   # the clip pipeline and the speech scanner share one model


@dataclass
class Word:
    start: float
    end: float
    text: str


def load_audio(path):
    """16 kHz mono float32 samples, the format Whisper wants."""
    r = subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(path),
         "-map", "0:a:0", "-vn", "-ac", "1", "-ar", "16000", "-f", "f32le", "pipe:1"],
        capture_output=True)
    if r.returncode != 0:
        err = r.stderr.decode(errors="replace")
        if "does not contain any stream" in err or "matches no streams" in err:
            return np.zeros(0, dtype=np.float32)
        raise RuntimeError("ffmpeg could not read the audio: " + err[-300:])
    return np.frombuffer(r.stdout, dtype=np.float32)


def transcribe(path, model_name="base.en", language="en"):
    return transcribe_audio(load_audio(path), model_name, language)


def _tighten_words(words, audio, sr=16000):
    """Snap word start/end timestamps to actual speech energy boundaries (10 ms frames).

    Inspired by stable-ts: trims dead silence inside Whisper word boxes so
    animated word-by-word captions pop tightly with the speaker's voice.
    """
    if not words or audio.size < sr // 2:
        return words
    hop = sr // 100                      # 10 ms frames (160 samples)
    n_frames = len(audio) // hop
    if n_frames < 5:
        return words
    trimmed = audio[:n_frames * hop].reshape(n_frames, hop)
    rms = np.sqrt(np.mean(trimmed * trimmed, axis=1) + 1e-12)
    noise_floor = float(np.percentile(rms, 20))
    out = []
    prev_end = 0.0
    total_dur = len(audio) / float(sr)
    for idx, w in enumerate(words):
        s = max(prev_end, float(w.start))
        e = min(total_dur, max(s + 0.06, float(w.end)))
        i0 = max(0, int(s * 100))
        i1 = min(n_frames, max(i0 + 1, int(np.ceil(e * 100))))
        seg = rms[i0:i1]
        if seg.size >= 4:
            thresh = max(noise_floor * 1.8, float(np.max(seg)) * 0.14)
            active = np.where(seg >= thresh)[0]
            if active.size:
                ns = max(prev_end, (i0 + int(active[0])) * 0.01 - 0.02)
                ne = min(total_dur, (i0 + int(active[-1]) + 1) * 0.01 + 0.03)
                if idx + 1 < len(words):
                    ne = min(ne, float(words[idx + 1].start) + 0.02)
                if ne - ns >= 0.06:
                    s, e = round(ns, 2), round(ne, 2)
        prev_end = e
        out.append(Word(round(s, 2), round(e, 2), w.text))
    return out


def transcribe_audio(audio, model_name="base.en", language="en"):
    """Words with timestamps (seconds from the start of `audio`)."""
    global _model
    if audio.size < 16000:        # under one second of audio
        return []
    with _lock:
        if _model is None:
            from faster_whisper import WhisperModel
            hub.log(f"loading the {model_name} speech model (the first run downloads it)")
            _model = WhisperModel(model_name, device="cpu", compute_type="int8")
        segments, _ = _model.transcribe(
            audio, word_timestamps=True, vad_filter=True, language=language or None)
        words = []
        for seg in segments:
            for w in seg.words or []:
                text = w.word.strip()
                if text:
                    words.append(Word(w.start, w.end, text))
    return _tighten_words(words, audio)
