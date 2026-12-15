"""Records a live stream into a rolling buffer of short .ts segments.

streamlink fetches the stream, ffmpeg copies it (no re-encoding, so it is
cheap on CPU) into 10 second files named seg_YYYYmmdd-HHMMSS.ts.
"""
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from .hub import hub

SEG_FORMAT = "seg_%Y%m%d-%H%M%S.ts"


def segment_start(path):
    return datetime.strptime(Path(path).stem, "seg_%Y%m%d-%H%M%S").timestamp()


class Recorder(threading.Thread):
    def __init__(self, channel, buffer_dir, quality, seg_seconds, buffer_minutes):
        super().__init__(daemon=True, name=f"rec-{channel}")
        self.channel = channel
        self.dir = Path(buffer_dir) / channel
        self.dir.mkdir(parents=True, exist_ok=True)
        self.quality = quality
        self.seg = seg_seconds
        self.keep = timedelta(minutes=buffer_minutes)
        self.stop_flag = threading.Event()
        self.procs = []

    def run(self):
        threading.Thread(target=self._cleanup_loop, daemon=True).start()
        while not self.stop_flag.is_set():
            try:
                self._record_once()
            except OSError as e:
                hub.log(f"recording failed: {e}", self.channel, "error")
            finally:
                for proc in self.procs:
                    if proc.poll() is None:
                        proc.terminate()
                    proc.wait()
                self.procs = []
            self.stop_flag.wait(20)

    def _record_once(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        pattern = (self.dir / SEG_FORMAT).as_posix()
        sl = subprocess.Popen(
            [sys.executable, "-m", "streamlink_cli", "--stdout", "--quiet",
             f"https://twitch.tv/{self.channel}", self.quality],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.procs = [sl]
        if self.stop_flag.is_set():
            return
        # Wait for the first stream bytes before starting ffmpeg, so an offline
        # channel never prints "Error opening input file pipe:0" every 20 s.
        first = b""
        try:
            first = sl.stdout.read(4096)
        except OSError:
            first = b""
        if not first or self.stop_flag.is_set():
            sl.stdout.close()
            if sl.poll() is None:
                sl.terminate()
            sl.wait()
            self.procs = []
            return
        ff = subprocess.Popen(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
             "-c", "copy", "-f", "segment", "-segment_time", str(self.seg),
             "-segment_format", "mpegts", "-strftime", "1", "-reset_timestamps", "1",
             pattern],
            stdin=subprocess.PIPE)
        self.procs = [sl, ff]

        def _pump():
            try:
                ff.stdin.write(first)
                shutil.copyfileobj(sl.stdout, ff.stdin, length=65536)
            except (OSError, ValueError):
                pass
            finally:
                for s in (sl.stdout, ff.stdin):
                    try:
                        s.close()
                    except OSError:
                        pass

        t = threading.Thread(target=_pump, daemon=True)
        t.start()
        ff.wait()
        for p in (sl, ff):
            if p.poll() is None:
                p.terminate()
        t.join(timeout=2)

    def _cleanup_loop(self):
        while not self.stop_flag.is_set():
            cutoff = (datetime.now() - self.keep).timestamp()
            for f in self.dir.glob("seg_*.ts"):
                try:
                    if segment_start(f) < cutoff:
                        f.unlink()
                except (ValueError, OSError):
                    pass
            time.sleep(60)

    def stop(self):
        self.stop_flag.set()
        for p in self.procs:
            if p.poll() is None:
                p.terminate()

    def status(self):
        """recording / connecting / offline, plus how much footage is buffered."""
        segs = self.segments()
        fresh = False
        if segs:
            try:
                age = time.time() - segs[-1][1].stat().st_mtime
                fresh = age < self.seg * 2 + 6
            except OSError:
                pass
        alive = bool(self.procs) and all(p.poll() is None for p in self.procs)
        if alive and fresh:
            state = "recording"
        elif alive:
            state = "connecting"
        else:
            state = "offline"
        return {"state": state, "buffer_seconds": len(segs) * self.seg}

    def segments(self):
        out = []
        for f in sorted(self.dir.glob("seg_*.ts")):
            try:
                out.append((segment_start(f), f))
            except ValueError:
                pass
        return out
