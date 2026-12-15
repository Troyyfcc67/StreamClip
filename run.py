"""streamclip: watch Twitch streams, clip chat spikes into captioned 9:16 shorts.

  python run.py watch              record + clip automatically, with the dashboard
  python run.py web                dashboard only (review clips, change settings)
  python run.py doctor             check that everything is installed
  python run.py demo VIDEO.mp4     run any local video through captions + layout
  python run.py snapshot NAME      save a frame from NAME's buffer
"""
import argparse
import subprocess
import threading
import time
import webbrowser
from datetime import datetime
from pathlib import Path

from streamclip import autopost, config, doctor, pipeline
from streamclip.hub import hub
from streamclip.manager import Manager
from streamclip.spike import Spike
from streamclip.web import create_app


def serve(cfg, out, buf, manager, open_browser):
    app = create_app(cfg, out, buf, manager)
    w = cfg["web"]
    url = f"http://{w['host']}:{w['port']}"
    print(f"Dashboard: {url}")
    if open_browser:
        threading.Timer(1.5, webbrowser.open, args=(url,)).start()
    try:
        app.run(host=w["host"], port=w["port"], threaded=True, use_reloader=False)
    except OSError:
        raise SystemExit(f"Port {w['port']} is already in use. Close the other streamclip window "
                         "(or change [web] port in config.toml) and try again.")



def _watch_lock(buf):
    """Stop a second `watch` from recording into the same buffer folder.

    Two recorders writing the same seg_*.ts files corrupt the footage and
    mix the channels' sound together. The lock holds this process's pid;
    a lock whose pid is no longer running is stale (crashed run) and is
    cleared automatically.
    """
    from desktop import _acquire_watch_lock
    try:
        return _acquire_watch_lock(buf)
    except RuntimeError as e:
        raise SystemExit(str(e)) from e


def cmd_watch(cfg, args):
    out = config.resolve_dir(cfg, "output_dir")
    buf = config.resolve_dir(cfg, "buffer_dir")
    lock = _watch_lock(buf)
    manager = Manager(cfg, out, buf, live=True)
    names = ", ".join(c["name"] for c in cfg["channels"]) or "no channels yet (add one in Settings)"
    print(f"Watching: {names}. Press Ctrl+C to stop.")
    try:
        if args.no_web:
            while True:
                time.sleep(1)
        else:
            serve(cfg, out, buf, manager, not args.no_browser)
    except KeyboardInterrupt:
        pass
    finally:
        print("Stopping...")
        manager.stop()
        lock.unlink(missing_ok=True)


def cmd_web(cfg, args):
    out = config.resolve_dir(cfg, "output_dir")
    buf = config.resolve_dir(cfg, "buffer_dir")
    serve(cfg, out, buf, Manager(cfg, out, buf, live=False), not args.no_browser)


def cmd_app(cfg, args):
    from desktop import launch_app
    raise SystemExit(launch_app(args.config, live=not args.web_only))


def cmd_doctor(cfg, args):
    buf = config.resolve_dir(cfg, "buffer_dir")
    marks = {"ok": "OK   ", "warn": "CHECK", "fail": "FIX  "}
    for c in doctor.run(cfg, buf):
        print(f"{marks[c['level']]} {c['name']:<18} {c['message']}")


def cmd_youtube_auth(cfg, args):
    autopost.youtube_auth(cfg)


def cmd_snapshot(cfg, args):
    buf = config.resolve_dir(cfg, "buffer_dir") / args.channel.lower()
    segs = sorted(buf.glob("seg_*.ts"))
    if len(segs) < 2:
        raise SystemExit("No recorded footage yet. Start `watch` first and wait ~30 s.")
    out = Path(f"snapshot_{args.channel}.png")
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
                    "-i", str(segs[-2]), "-frames:v", "1", str(out)], check=True)
    print(f"Saved {out}. (The dashboard's Settings page can also pick the facecam box for you.)")


def cmd_demo(cfg, args):
    out = config.resolve_dir(cfg, "output_dir")
    src = Path(args.video)
    if not src.exists():
        raise SystemExit(f"File not found: {src}")
    clip_id = "demo-" + datetime.now().strftime("%Y%m%d-%H%M%S")
    clip_dir = out / clip_id
    clip_dir.mkdir(parents=True)
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(src),
                    "-t", "90", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "20",
                    "-c:a", "aac", str(clip_dir / "source.mp4")], check=True)
    facecam = [int(v) for v in args.facecam.split(",")] if args.facecam else None
    fake = Spike(time=time.time(), count=0, baseline=0, ratio=0.0)
    meta = pipeline.process_source(cfg, clip_dir, clip_id, "demo", fake, [], facecam)
    if meta:
        print(f"Done: {clip_dir / 'final.mp4'}\nRun `python run.py web` to review it.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default="config.toml")
    sub = ap.add_subparsers(dest="cmd", required=True)
    w = sub.add_parser("watch")
    w.add_argument("--no-web", action="store_true")
    w.add_argument("--no-browser", action="store_true")
    v = sub.add_parser("web")
    v.add_argument("--no-browser", action="store_true")
    a = sub.add_parser("app")
    a.add_argument("--web-only", action="store_true")
    sub.add_parser("doctor")
    sub.add_parser("youtube-auth")
    s = sub.add_parser("snapshot"); s.add_argument("channel")
    d = sub.add_parser("demo"); d.add_argument("video")
    d.add_argument("--facecam", help="x,y,w,h in source pixels")
    args = ap.parse_args()
    cfg = config.load(args.config)
    {"watch": cmd_watch, "web": cmd_web, "app": cmd_app, "doctor": cmd_doctor,
     "youtube-auth": cmd_youtube_auth,
     "snapshot": cmd_snapshot, "demo": cmd_demo}[args.cmd](cfg, args)


if __name__ == "__main__":
    main()
