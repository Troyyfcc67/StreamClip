"""ffmpeg work: cut raw footage from the buffer, then render the 9:16 short."""
import shutil
import re
import subprocess
from pathlib import Path

from .recorder import segment_start


def _run(cmd, cwd=None):
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"ffmpeg failed:\n{r.stderr[-1500:]}")


def build_raw(segments, a, b, seg_len, out_path):
    """Join the buffer segments covering [a, b] (unix seconds) into out_path.
    Returns the unix time of the output's first frame, or None."""
    chosen = [(s, p) for s, p in segments if s < b and s + seg_len > a]
    if not chosen:
        return None
    out_path = Path(out_path)
    listfile = out_path.parent / "segments.txt"
    with open(listfile, "w", encoding="utf-8") as f:
        for _, p in chosen:
            f.write("file '{}'\n".format(Path(p).resolve().as_posix().replace("'", r"'\''")))
    offset = max(a - chosen[0][0], 0)
    duration = b - max(a, chosen[0][0])
    # Only the first video and first audio stream are mapped, and timestamps
    # are regenerated with resampling at the segment joins, so two channels'
    # sound can never mix or overlap in one clip.
    _run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
          "-fflags", "+genpts",
          "-f", "concat", "-safe", "0", "-i", str(listfile),
          "-ss", f"{offset:.2f}", "-t", f"{duration:.2f}",
          "-map", "0:v:0", "-map", "0:a:0?",
          "-avoid_negative_ts", "make_zero",
          "-af", "aresample=async=1:first_pts=0",
          "-c:v", "libx264", "-preset", "ultrafast", "-crf", "16",
          "-c:a", "aac", "-b:a", "192k", str(out_path)])
    listfile.unlink(missing_ok=True)
    return max(a, chosen[0][0])


def duration(path):
    """Length of a video file in seconds (0.0 if it can't be read)."""
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "csv=p=0", str(path)], capture_output=True, text=True)
    try:
        return float(r.stdout.strip())
    except ValueError:
        return 0.0


def choose_window(start, end, dur, lo=10.0, hi=55.0):
    """Pick the part of a recording to keep, between lo and hi seconds long.

    start/end come from the AI (seconds into the recording) and may be None.
    Too long: keep the END (the payoff). Too short: add lead-in BEFORE start
    so we never pad past the end of the funny moment unless start hits 0.
    """
    if dur <= lo:
        return 0.0, dur
    if start is None or end is None or end <= start:
        return (0.0, dur) if dur <= hi else (dur - hi, dur)
    start = max(0.0, min(start, dur))
    end = max(start, min(end, dur))
    if end - start > hi:
        start = end - hi
    elif end - start < lo:
        need = lo - (end - start)
        before = min(start, need)
        start -= before
        need -= before
        if need > 0:
            end = min(dur, end + need)
    return start, end


def trim(clip_dir, start, length):
    """Cut raw.mp4 down to [start, start+length]; replaces raw.mp4."""
    clip_dir = Path(clip_dir)
    out = clip_dir / "raw_trim.mp4"
    _run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
          "-ss", f"{start:.2f}", "-i", "raw.mp4", "-t", f"{length:.2f}",
          "-c:v", "libx264", "-preset", "ultrafast", "-crf", "16",
          "-c:a", "aac", "-b:a", "192k", out.name], cwd=clip_dir)
    out.replace(clip_dir / "raw.mp4")


FACE_H = 720            # default facecam strip on top (clip.face_height overrides)
FONTS = Path(__file__).parent / "fonts"
SPONSOR_LOGO = Path(__file__).parent / "assets" / "sponsor_logo.mp4"
VINE_BOOM = Path(__file__).parent / "assets" / "vine_boom.wav"
SFX_DIR = Path(__file__).parent / "assets" / "sfx"
MUSIC_TRACKS = {
    "sneaky": "Sneaky Steps",
    "bouncy": "Bouncy Bloop",
}


def music_path(track, clip_dir=None):
    if track in MUSIC_TRACKS:
        return SFX_DIR.parent / "music" / f"{track}.wav"
    if clip_dir and re.fullmatch(r"custom_[a-f0-9]{32}", track or ""):
        return Path(clip_dir) / f"{track}.m4a"


def _sfx_path(sfx_id):
    if sfx_id == "vine_boom":
        return VINE_BOOM if VINE_BOOM.exists() else None
    p = SFX_DIR / f"{sfx_id}.wav"
    return p if p.exists() else None


def _has_audio(path):
    r = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "a:0",
         "-show_entries", "stream=index", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True)
    return bool(r.stdout.strip())


def _game_filter(game, GAME_H):
    """Filter chain turning [g0] (the full stream picture) into [g], the
    1080x1152 gameplay area. `game` comes from character.track():
      pan  -> a narrow slice that follows the game character
      safe -> a wide view of the middle ~72% of the picture, so the character
              can't be cut out when it can't be tracked
      None -> the plain centre slice (old behaviour)
    """
    if game and game.get("mode") == "custom" and game.get("box"):
        x, y, w, h = [int(v) for v in game["box"]]
        return (f"[g0]crop={w}:{h}:{x}:{y},"
                f"scale=1080:{GAME_H}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop=1080:{GAME_H}[g];")
    if game and game.get("mode") == "pan" and game.get("keys"):
        from .character import pan_expr
        x = pan_expr(game["keys"])
        return (f"[g0]crop=w='ih*1080/{GAME_H}':h=ih:x='{x}':y=0,"
                f"scale=1080:{GAME_H}:flags=lanczos[g];")
    if game and game.get("mode") == "safe" and game.get("view") == "full":
        return (
            "[g0]split=2[gb][gf];"
            f"[gb]crop=w='ih*1080/{GAME_H}':h=ih:x='(iw-ow)/2':y=0,"
            f"scale=1080:{GAME_H},boxblur=14:3[gbb];"
            "[gf]scale=1080:-2:flags=lanczos[gff];"
            "[gbb][gff]overlay=(W-w)/2:(H-h)/2[g];")
    if game and game.get("mode") == "safe" and game.get("view") == "wide":
        return (
            "[g0]split=2[gb][gf];"
            f"[gb]crop=w='ih*1080/{GAME_H}':h=ih:x='(iw-ow)/2':y=0,"
            f"scale=1080:{GAME_H},boxblur=12:3[gbb];"
            "[gf]crop=w='trunc(iw*0.72/2)*2':h=ih:x='(iw-ow)/2':y=0,scale=1080:-2:flags=lanczos[gff];"
            "[gbb][gff]overlay=(W-w)/2:(H-h)/2[g];")
    return (f"[g0]crop=w='ih*1080/{GAME_H}':h=ih:x='(iw-ow)*0.5':y=0,"
            f"scale=1080:{GAME_H}:flags=lanczos[g];")


def layout_graph(facecam, game=None, face_h=FACE_H, layout_mode="facecam_top",
                 facecam_out=None, game_out=None, crop_fit="fill"):
    """Returns (filter_complex, label, caption_y, title_bottom_y) for 1080x1920.

    Only uses facecam_out / game_out when layout_mode == 'custom'; otherwise the
    chosen Style & Captions layout_mode always wins (while still honouring the
    channel's source facecam & game_crop cuts).
    """
    if layout_mode == "custom" and (game_out or facecam_out):
        gx, gy, gw, gh = [int(v) for v in (game_out or [0, 720, 1080, 1200])]
        gw, gh = max(64, gw // 2 * 2), max(64, gh // 2 * 2)
        if game and game.get("mode") == "custom" and game.get("box"):
            sx, sy, sw, sh = [int(v) for v in game["box"]]
            src_g = f"[g0]crop={sw}:{sh}:{sx}:{sy},"
        else:
            src_g = "[g0]"
        if crop_fit == "fit":
            g_scale = (f"{src_g}scale={gw}:{gh}:force_original_aspect_ratio=decrease:flags=lanczos,"
                       f"pad={gw}:{gh}:(ow-iw)/2:(oh-ih)/2:black[g];")
        else:
            g_scale = (f"{src_g}scale={gw}:{gh}:force_original_aspect_ratio=increase:flags=lanczos,"
                       f"crop={gw}:{gh}[g];")

        if facecam and facecam_out:
            fx, fy, fw, fh = [int(v) for v in facecam]
            cx, cy, cw, ch = [int(v) for v in facecam_out]
            cw, ch = max(64, cw // 2 * 2), max(64, ch // 2 * 2)
            graph = (
                "color=c=black:s=1080x1920[bg];"
                "[0:v]split=2[g0][c0];"
                + g_scale +
                f"[c0]crop={fw}:{fh}:{fx}:{fy},scale={cw}:{ch}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={cw}:{ch}[c];"
                f"[bg][g]overlay={gx}:{gy}:shortest=1[s1];"
                f"[s1][c]overlay={cx}:{cy}:shortest=1[stack];"
            )
            title_y = (cy + ch - 22) if cy < gy else (gy + gh + 45)
            cap_y = min(1820, gy + gh - 110)
            return graph, "stack", cap_y, title_y
        graph = (
            "color=c=black:s=1080x1920[bg];"
            "[0:v]split=1[g0];"
            + g_scale +
            f"[bg][g]overlay={gx}:{gy}:shortest=1[stack];"
        )
        return graph, "stack", min(1820, gy + gh - 110), max(140, gy + 120)

    if facecam and layout_mode != "blurred":
        face_h = int(face_h) // 2 * 2
        x, y, w, h = [int(v) for v in facecam]

        if layout_mode == "streamer_only":
            graph = (
                f"[0:v]crop={w}:{h}:{x}:{y},"
                f"scale=1080:1920:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop=1080:1920[stack];"
            )
            return graph, "stack", 1640, 260

        if layout_mode == "face_bubble":
            # Full-height gameplay + circular facecam bubble near top center
            d = 340
            graph = (
                "[0:v]split=2[g0][c0];"
                + _game_filter(game, 1920) +
                f"[c0]crop={w}:{h}:{x}:{y},"
                f"scale={d}:{d}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={d}:{d},format=yuva420p,"
                f"geq=lum='p(X,Y)':cb='p(X,Y)':cr='p(X,Y)':"
                f"a='if(lte((X-{d}/2)*(X-{d}/2)+(Y-{d}/2)*(Y-{d}/2),({d}/2-3)*({d}/2-3)),255,0)'[cbub];"
                f"[g][cbub]overlay=(W-w)/2:110:shortest=1[stack];"
            )
            return graph, "stack", 1680, 520

        if layout_mode == "big_streamer":
            fh = 1100
            gh = 1920 - fh
            graph = (
                "[0:v]split=2[g0][c0];"
                + _game_filter(game, gh) +
                f"[c0]crop={w}:{h}:{x}:{y},scale=1080:{fh}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop=1080:{fh}[c];"
                "[g][c]vstack=inputs=2[stack];"
            )
            return graph, "stack", gh - 120, gh + 45

        if layout_mode == "framed_stack":
            gh = (1920 - face_h - 60) // 2 * 2
            fh = (face_h - 40) // 2 * 2
            graph = (
                "color=c=#0B0F0C:s=1080x1920[bg];"
                "[0:v]split=2[g0][c0];"
                + _game_filter(game, gh) +
                f"[g]scale=1020:{gh}:flags=lanczos,pad=1028:{gh+8}:4:4:#2A3D28[gf];"
                f"[c0]crop={w}:{h}:{x}:{y},scale=1020:{fh}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop=1020:{fh},pad=1028:{fh+8}:4:4:#2A3D28[cf];"
                f"[bg][gf]overlay=26:28:shortest=1[s1];"
                f"[s1][cf]overlay=26:{gh+52}:shortest=1[stack];"
            )
            return graph, "stack", gh - 130, gh + 48

        if layout_mode == "neon_split":
            game_h = 1920 - face_h
            graph = (
                "[0:v]split=2[g0][c0];"
                + _game_filter(game, game_h) +
                f"[c0]crop={w}:{h}:{x}:{y},scale=1080:{face_h}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop=1080:{face_h}[c];"
                f"[g][c]vstack=inputs=2,"
                f"drawbox=x=0:y={game_h-4}:w=1080:h=8:color=#00F0FF@0.95:t=fill,"
                f"drawbox=x=0:y={game_h-8}:w=1080:h=4:color=#FF2A85@0.75:t=fill[stack];"
            )
            return graph, "stack", game_h - 190, game_h + 45

        if layout_mode == "card":
            graph = (
                "[0:v]split=3[b0][f0][c0];"
                "[b0]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,"
                "boxblur=10:2,scale=1080:1920[b];"
                "[f0]scale=980:-2:flags=lanczos[f];"
                f"[c0]crop={w}:{h}:{x}:{y},scale=380:380:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop=380:380[c];"
                "[b][f]overlay=(W-w)/2:680:shortest=1[s1];"
                "[s1][c]overlay=(W-w)/2:220:shortest=1[stack];"
            )
            return graph, "stack", 1520, 640

        game_h = 1920 - face_h
        stack = "[g][c]vstack=inputs=2[stack];" if layout_mode == "gameplay_top" else "[c][g]vstack=inputs=2[stack];"
        graph = (
            "[0:v]split=2[g0][c0];"
            + _game_filter(game, game_h) +
            f"[c0]crop={w}:{h}:{x}:{y},scale=1080:{face_h}:force_original_aspect_ratio=increase:flags=lanczos,"
            f"crop=1080:{face_h}[c];"
            + stack
        )
        if layout_mode == "gameplay_top":
            return graph, "stack", game_h - 190, game_h + 45
        return graph, "stack", 1920 - 170, face_h - 22

    if layout_mode == "gameplay_only":
        graph = (
            "[0:v]split=1[g0];"
            + _game_filter(game, 1920).replace("[g];", "[stack];")
        )
        return graph, "stack", 1660, 260

    if layout_mode == "caption_bar":
        graph = (
            "color=c=#0A0A0A:s=1080x1920[b];"
            "[0:v]scale=1080:-2:flags=lanczos[f];"
            "[b][f]overlay=(W-w)/2:(H-h)/2:shortest=1[stack];"
        )
        return graph, "stack", 1480, 440

    if layout_mode == "wide_zoom":
        graph = (
            "[0:v]split=2[b0][f0];"
            "[b0]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,"
            "boxblur=10:2,scale=1080:1920[b];"
            "[f0]crop=w='trunc(iw*0.74/2)*2':h=ih:x='(iw-ow)/2':y=0,scale=1080:-2:flags=lanczos[f];"
            "[b][f]overlay=(W-w)/2:(H-h)/2:shortest=1[stack];"
        )
        return graph, "stack", 1560, 380

    graph = (
        "[0:v]split=2[b0][f0];"
        "[b0]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,"
        "boxblur=8:2,scale=1080:1920[b];"
        "[f0]scale=1080:-2:flags=lanczos[f];"
        "[b][f]overlay=(W-w)/2:(H-h)/2:shortest=1[stack];"
    )
    return graph, "stack", 1400, 560


def render_final(clip_dir, ass_text, facecam, game, preset, face_h=FACE_H,
                 out_name="final.mp4", layout_mode="facecam_top", logo=None,
                 facecam_out=None, game_out=None, crop_fit="fill", boom_times=None,
                 sfx_cues=None, cam_segments=None, music=None, music_volume=0.18):
    clip_dir = Path(clip_dir)
    (clip_dir / "captions.ass").write_text(ass_text, encoding="utf-8")
    # Copy the bundled fonts next to the clip so ffmpeg can use a bare relative
    # folder name (avoids Windows drive-letter escaping problems).
    fonts = clip_dir / "fonts"
    fonts.mkdir(exist_ok=True)
    for f in FONTS.glob("*.ttf"):
        shutil.copy(f, fonts / f.name)
    graph, label = layout_graph(facecam, game, face_h, layout_mode,
                                facecam_out=facecam_out, game_out=game_out, crop_fit=crop_fit)[:2]

    # Optional in-clip zoom/shape segments (e.g. zoom into facecam for 5 s)
    segs = [s for s in (cam_segments or []) if s.get("end", 0) > s.get("start", 0)]
    fc_segs = [s for s in segs if s.get("mode") == "facecam_zoom"] if facecam else []
    gm_segs = [s for s in segs if s.get("mode") == "gameplay_zoom"]
    if fc_segs or gm_segs:
        graph = "[0:v]split=2[basev][zoomv];" + graph.replace("[0:v]", "[basev]", 1)
        if fc_segs and gm_segs:
            graph += "[zoomv]split=2[zfc_in][zgm_in];"
            fc_in, gm_in = "zfc_in", "zgm_in"
        else:
            fc_in, gm_in = "zoomv", "zoomv"
        if fc_segs:
            fx, fy, fw, fh = [int(v) for v in facecam]
            en = "+".join(f"between(t,{float(s['start']):.2f},{float(s['end']):.2f})" for s in fc_segs)
            graph += (
                f"[{fc_in}]crop={fw}:{fh}:{fx}:{fy},"
                f"scale=1080:1920:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop=1080:1920[fzoom];"
                f"[{label}][fzoom]overlay=0:0:enable='{en}':shortest=1[fzout];"
            )
            label = "fzout"
        if gm_segs:
            if game and game.get("mode") == "custom" and game.get("box"):
                gx, gy, gw, gh = [int(v) for v in game["box"]]
                gc = f"crop={gw}:{gh}:{gx}:{gy},"
            else:
                gc = "crop=w='ih*1080/1920':h=ih:x='(iw-ow)/2':y=0,"
            en = "+".join(f"between(t,{float(s['start']):.2f},{float(s['end']):.2f})" for s in gm_segs)
            graph += (
                f"[{gm_in}]{gc}scale=1080:1920:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop=1080:1920[gzoom];"
                f"[{label}][gzoom]overlay=0:0:enable='{en}':shortest=1[gzout];"
            )
            label = "gzout"

    inputs = ["-i", "raw.mp4"]
    use_logo = bool(logo and logo.get("enabled", True) and SPONSOR_LOGO.exists())
    if use_logo:
        inputs += ["-stream_loop", "-1", "-i", str(SPONSOR_LOGO)]
        lw = max(120, min(1296, int(1080 * float(logo.get("scale", 55)) / 100) // 2 * 2))
        lx = max(0.0, min(100.0, float(logo.get("x", 50)))) / 100.0
        ly = max(0.0, min(100.0, float(logo.get("y", 14)))) / 100.0
        graph += (
            f"[1:v]crop=920:960:80:104,colorkey=0x00FF00:0.28:0.12,despill=green,"
            f"scale=w={lw}:h=-2:flags=lanczos[lg];"
            f"[{label}][lg]overlay=x='(W-w)*{lx:.3f}':y='(H-h)*{ly:.3f}':shortest=1:eof_action=repeat[lgout];"
        )
        label = "lgout"
    graph += f"[{label}]ass=captions.ass:fontsdir=fonts,scale=1080:1920:flags=lanczos,setsar=1[v]"

    audio_map = "0:a:0?"
    cues = list(sfx_cues or [])
    for t in (boom_times or []):
        if t is not None and t >= 0:
            cues.append({"id": "vine_boom", "time": float(t)})
    valid_cues = []
    for c in cues:
        p = _sfx_path(c.get("id", ""))
        t = c.get("time")
        if p and t is not None and float(t) >= 0:
            valid_cues.append((p, float(t)))
    if valid_cues or music:
        by_path = {}
        for p, t in valid_cues:
            by_path.setdefault(p, []).append(t)
        amix_ins = ["[amain]"]
        duration_s = duration(clip_dir / "raw.mp4")
        if _has_audio(clip_dir / "raw.mp4"):
            graph += f";[0:a:0]aformat=sample_rates=44100:channel_layouts=stereo,apad,atrim=duration={duration_s}[amain]"
        else:
            graph += f";anullsrc=r=44100:cl=stereo,atrim=duration={duration_s}[amain]"
        if music:
            in_idx = inputs.count("-i")
            inputs += ["-stream_loop", "-1", "-i", str(music)]
            graph += (f";[{in_idx}:a]aformat=sample_rates=44100:channel_layouts=stereo,"
                      f"volume={music_volume},atrim=duration={duration_s}[music]")
            amix_ins.append("[music]")
        b_idx = 0
        for p, times in by_path.items():
            in_idx = inputs.count("-i")
            inputs += ["-i", str(p)]
            if len(times) > 1:
                splits = "".join(f"[sp_{in_idx}_{k}]" for k in range(len(times)))
                graph += f";[{in_idx}:a]asplit={len(times)}{splits}"
            for k, bt in enumerate(times):
                ms = max(0, int(bt * 1000))
                src_lbl = f"sp_{in_idx}_{k}" if len(times) > 1 else f"{in_idx}:a"
                graph += f";[{src_lbl}]aformat=sample_rates=44100:channel_layouts=stereo,adelay={ms}|{ms},volume=0.9[b{b_idx}]"
                amix_ins.append(f"[b{b_idx}]")
                b_idx += 1
        graph += f";{''.join(amix_ins)}amix=inputs={len(amix_ins)}:duration=first:normalize=0,alimiter=limit=0.95:level=false:latency=true[aout]"
        audio_map = "[aout]"

    try:
        _run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", *inputs,
              "-filter_complex", graph, "-map", "[v]", "-map", audio_map,
              "-c:v", "libx264", "-preset", preset, "-crf", "16", "-pix_fmt", "yuv420p",
              "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", out_name],
             cwd=clip_dir)
    finally:
        shutil.rmtree(fonts, ignore_errors=True)


def caption_y_for(facecam, face_h=FACE_H, layout_mode="facecam_top",
                  facecam_out=None, game_out=None):
    return layout_graph(facecam, None, face_h, layout_mode,
                        facecam_out=facecam_out, game_out=game_out)[2]


def title_y_for(facecam, face_h=FACE_H, layout_mode="facecam_top",
                facecam_out=None, game_out=None):
    return layout_graph(facecam, None, face_h, layout_mode,
                        facecam_out=facecam_out, game_out=game_out)[3]


def cut(src, start, length, out_path):
    """Accurate cut of [start, start+length] from src into out_path."""
    out_path = Path(out_path)
    _run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
          "-ss", f"{max(start, 0):.2f}", "-i", str(src), "-t", f"{length:.2f}",
          "-c:v", "libx264", "-preset", "ultrafast", "-crf", "18",
          "-c:a", "aac", "-b:a", "160k", str(out_path)])
