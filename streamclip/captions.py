"""Builds an .ass subtitle file: configurable caption styles + title cards.

Supports 20+ caption presets (inspired by CaptionCraft and modern short-form
editors), per-user overrides (font, size, case, words at a time, colours,
outline), and 7 title card styles including the default two-line Anton hook
and the white pill banner.
"""
import re

YELLOW = r"{\c&H00FFFF&}"
WHITE = r"{\c&HFFFFFF&}"
ORANGE = r"{\c&H00005CFF&}"  # ASS colours are BGR: orange RGB FF5C00
TITLE_MAX_SIZE = 290           # size of the big (orange) line -- change this to resize the title
TITLE_FIRST_LINE = 0.69        # the white first line is this much of the orange one
TITLE_MIN_SIZE = 64
TITLE_WIDTH_PX = 960           # a line may use this much of the 1080 px width
FADE_PX = 300                  # height of the dark fade at the bottom of the facecam


def _ass_color(hex_rgb, alpha="00"):
    """Convert '#RRGGBB' -> '&HAABBGGRR&' for ASS."""
    h = (hex_rgb or "").strip().lstrip("#")
    if len(h) != 6:
        return f"&H{alpha}FFFFFF&"
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H{alpha}{b}{g}{r}&".upper()


# Caption style presets: each defines visual defaults that can still be
# overridden by user settings (font, size %, case, words, colours, outline).
CAPTION_STYLES = {
    "highlight": {
        "name": "Yellow Pop",
        "desc": "3 words, active word pops yellow",
        "font": "Arial", "size": 88, "bold": -1, "case": "upper", "words": 3,
        "color": "#FFFFFF", "highlight": "#FFFF00", "outline": 7, "shadow": 0,
        "border_style": 1, "outline_color": "#000000", "back_color": "#000000",
        "anim": "none",
    },
    "pill": {
        "name": "Pill",
        "desc": "Purple pill badge behind spoken words",
        "font": "Anton", "size": 86, "bold": 0, "case": "upper", "words": 1,
        "color": "#FFFFFF", "highlight": "#FFFFFF", "outline": 16, "shadow": 0,
        "border_style": 3, "outline_color": "#7C3AED", "back_color": "#7C3AED",
        "anim": "pop",
    },
    "lime_box": {
        "name": "Lime Box",
        "desc": "Electric lime box with dark text",
        "font": "Anton", "size": 86, "bold": 0, "case": "upper", "words": 1,
        "color": "#0A0F0A", "highlight": "#0A0F0A", "outline": 16, "shadow": 0,
        "border_style": 3, "outline_color": "#A8E10C", "back_color": "#A8E10C",
        "anim": "pop",
    },
    "tiktok": {
        "name": "TikTok",
        "desc": "Bold sans with cyan & pink 3D offset",
        "font": "Arial", "size": 84, "bold": -1, "case": "lower", "words": 3,
        "color": "#FFFFFF", "highlight": "#FFFFFF", "outline": 5, "shadow": 0,
        "border_style": 1, "outline_color": "#000000", "back_color": "#000000",
        "anim": "tiktok",
    },
    "cyber": {
        "name": "Cyber",
        "desc": "Neon cyan & magenta futuristic glow",
        "font": "Anton", "size": 90, "bold": 0, "case": "upper", "words": 2,
        "color": "#00F0FF", "highlight": "#FF2A85", "outline": 5, "shadow": 0,
        "border_style": 1, "outline_color": "#160028", "back_color": "#000000",
        "anim": "glow",
    },
    "cine": {
        "name": "Cine",
        "desc": "Calm editorial subtitle, soft shadow",
        "font": "Arial", "size": 62, "bold": 0, "case": "lower", "words": 5,
        "color": "#F3F4F6", "highlight": "#F3F4F6", "outline": 2, "shadow": 3,
        "border_style": 1, "outline_color": "#000000", "back_color": "#000000",
        "anim": "none", "spacing": 2,
    },
    "pop": {
        "name": "Pop",
        "desc": "Punchy white words with scale pop",
        "font": "Anton", "size": 96, "bold": 0, "case": "upper", "words": 2,
        "color": "#FFFFFF", "highlight": "#FFE600", "outline": 8, "shadow": 4,
        "border_style": 1, "outline_color": "#000000", "back_color": "#000000",
        "anim": "pop",
    },
    "one_word": {
        "name": "One Word",
        "desc": "Single massive word at a time (Smash)",
        "font": "Anton", "size": 118, "bold": 0, "case": "upper", "words": 1,
        "color": "#FFFFFF", "highlight": "#FFFFFF", "outline": 9, "shadow": 4,
        "border_style": 1, "outline_color": "#000000", "back_color": "#000000",
        "anim": "pop",
    },
    "karaoke": {
        "name": "Karaoke",
        "desc": "Sing-along gold highlight per word",
        "font": "Arial", "size": 84, "bold": -1, "case": "upper", "words": 3,
        "color": "#FFFFFF", "highlight": "#FFD400", "outline": 6, "shadow": 2,
        "border_style": 1, "outline_color": "#000000", "back_color": "#000000",
        "anim": "pop_soft",
    },
    "keyword": {
        "name": "Keyword",
        "desc": "White line with bright lime active word",
        "font": "Anton", "size": 88, "bold": 0, "case": "upper", "words": 3,
        "color": "#FFFFFF", "highlight": "#A8E10C", "outline": 7, "shadow": 2,
        "border_style": 1, "outline_color": "#000000", "back_color": "#000000",
        "anim": "none",
    },
    "beast": {
        "name": "Beast",
        "desc": "Big bold uppercase, green & yellow pop",
        "font": "Anton", "size": 102, "bold": 0, "case": "upper", "words": 2,
        "color": "#39FF14", "highlight": "#FFE600", "outline": 9, "shadow": 5,
        "border_style": 1, "outline_color": "#000000", "back_color": "#000000",
        "anim": "pop",
    },
    "hype": {
        "name": "Hype",
        "desc": "Fiery orange & yellow high-energy",
        "font": "Anton", "size": 94, "bold": 0, "case": "upper", "words": 2,
        "color": "#FFFFFF", "highlight": "#FF5C00", "outline": 8, "shadow": 3,
        "border_style": 1, "outline_color": "#000000", "back_color": "#000000",
        "anim": "pop",
    },
    "neon": {
        "name": "Neon",
        "desc": "Electric cyan glow with dark halo",
        "font": "Anton", "size": 90, "bold": 0, "case": "upper", "words": 2,
        "color": "#00F0FF", "highlight": "#FFFFFF", "outline": 5, "shadow": 0,
        "border_style": 1, "outline_color": "#004466", "back_color": "#000000",
        "anim": "glow",
    },
    "bounce": {
        "name": "Bounce",
        "desc": "Bouncy scale-in on every word",
        "font": "Arial", "size": 88, "bold": -1, "case": "upper", "words": 2,
        "color": "#FFFFFF", "highlight": "#00E5FF", "outline": 7, "shadow": 3,
        "border_style": 1, "outline_color": "#000000", "back_color": "#000000",
        "anim": "bounce",
    },
    "classic_box": {
        "name": "Classic Box",
        "desc": "Dark translucent subtitle bar",
        "font": "Arial", "size": 66, "bold": -1, "case": "sentence", "words": 5,
        "color": "#FFFFFF", "highlight": "#FFE600", "outline": 12, "shadow": 0,
        "border_style": 3, "outline_color": "#111111", "back_color": "#111111",
        "anim": "none", "back_alpha": "55",
    },
    "clean": {
        "name": "Clean",
        "desc": "Crisp white full-line subtitles",
        "font": "Arial", "size": 70, "bold": -1, "case": "sentence", "words": 5,
        "color": "#FFFFFF", "highlight": "#FFFFFF", "outline": 4, "shadow": 2,
        "border_style": 1, "outline_color": "#000000", "back_color": "#000000",
        "anim": "none",
    },
    "minimal": {
        "name": "Minimal",
        "desc": "Lowercase modern aesthetic",
        "font": "Arial", "size": 66, "bold": 0, "case": "lower", "words": 4,
        "color": "#F5F5F5", "highlight": "#A8E10C", "outline": 3, "shadow": 2,
        "border_style": 1, "outline_color": "#000000", "back_color": "#000000",
        "anim": "none",
    },
    "glow": {
        "name": "Glow",
        "desc": "Soft glowing white text",
        "font": "Arial", "size": 78, "bold": -1, "case": "lower", "words": 3,
        "color": "#FFFFFF", "highlight": "#E0F2FE", "outline": 4, "shadow": 0,
        "border_style": 1, "outline_color": "#38BDF8", "back_color": "#000000",
        "anim": "glow",
    },
    "word_rise": {
        "name": "Word Rise",
        "desc": "Smooth fade & rise per phrase",
        "font": "Arial", "size": 80, "bold": -1, "case": "sentence", "words": 3,
        "color": "#FFFFFF", "highlight": "#FACC15", "outline": 6, "shadow": 2,
        "border_style": 1, "outline_color": "#000000", "back_color": "#000000",
        "anim": "rise",
    },
    "typewriter": {
        "name": "Typewriter",
        "desc": "Monospace terminal style",
        "font": "Consolas", "size": 70, "bold": -1, "case": "lower", "words": 4,
        "color": "#E2E8F0", "highlight": "#A8E10C", "outline": 4, "shadow": 2,
        "border_style": 1, "outline_color": "#000000", "back_color": "#000000",
        "anim": "none",
    },
    "none": {
        "name": "Off",
        "desc": "No captions",
        "font": "Arial", "size": 0, "bold": 0, "case": "style", "words": 3,
        "color": "#FFFFFF", "highlight": "#FFFFFF", "outline": 0, "shadow": 0,
        "border_style": 1, "outline_color": "#000000", "back_color": "#000000",
        "anim": "none",
    },
}


def _split_title(title):
    """Split a title into two balanced lines, e.g. 'WAIT FOR' / 'THE ENDING'."""
    words = _clean(title).upper().split()
    if not words:
        return "", ""
    if len(words) == 1:
        return words[0], ""
    best, best_diff = 1, None
    for i in range(1, len(words)):
        diff = abs(len(" ".join(words[:i])) - len(" ".join(words[i:])))
        if best_diff is None or diff < best_diff:
            best, best_diff = i, diff
    return " ".join(words[:best]), " ".join(words[best:])


def _title_size(line, cap=TITLE_MAX_SIZE):
    """Anton fontsize that fits the line across 1080 px (Anton is condensed)."""
    if not line:
        return cap
    return max(TITLE_MIN_SIZE, min(cap, int(TITLE_WIDTH_PX / (len(line) * 0.244))))


def _rect(x, y, w, h):
    return f"m {x} {y} l {x + w} {y} {x + w} {y + h} {x} {y + h}"


def _rounded_rect(x, y, w, h, r=28):
    """ASS vector drawing path for a rounded rectangle."""
    r = min(r, w // 2, h // 2)
    k = int(r * 0.552)
    return (
        f"m {x + r} {y} "
        f"l {x + w - r} {y} "
        f"b {x + w - r + k} {y} {x + w} {y + r - k} {x + w} {y + r} "
        f"l {x + w} {y + h - r} "
        f"b {x + w} {y + h - r + k} {x + w - r + k} {y + h} {x + w - r} {y + h} "
        f"l {x + r} {y + h} "
        f"b {x + r - k} {y + h} {x} {y + h - r + k} {x} {y + h - r} "
        f"l {x} {y + r} "
        f"b {x} {y + r - k} {x + r - k} {y} {x + r} {y}"
    )


def _fade(face_h, end):
    """Dark fade over the bottom of the facecam + a thin black divider,
    drawn as ASS vector strips (cheap, no extra ffmpeg filters)."""
    out, steps = [], 20
    top = max(0, face_h - FADE_PX)
    band = (face_h - top) / steps
    for i in range(steps):
        a = 255 - int(205 * ((i + 1) / steps) ** 1.4)      # 255 = clear, ~50 = dark
        y = int(top + i * band)
        out.append(f"Dialogue: 0,{_t(0)},{_t(end)},Box,,0,0,0,,"
                   r"{\an7\pos(0,0)\1c&H000000&\1a&H%02X&\p1}" % a
                   + _rect(0, y, 1080, int(band) + 1) + r"{\p0}")
    out.append(f"Dialogue: 0,{_t(0)},{_t(end)},Box,,0,0,0,,"
               r"{\an7\pos(0,0)\1c&H000000&\1a&H00&\p1}" + _rect(0, face_h - 4, 1080, 8) + r"{\p0}")
    return out


def _t(sec):
    sec = max(sec, 0)
    cs = int(round(sec * 100))
    h, rem = divmod(cs, 360000)
    m, rem = divmod(rem, 6000)
    s, cs = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _clean(text):
    text = re.sub(r"[\U00010000-\U0010FFFF\u200d\ufe0f]", "", text)  # emoji: Arial has no glyphs
    return re.sub(r"[{}\\\n\r]", "", text).strip()


def _apply_case(text, case_mode, is_first=False):
    t = _clean(text)
    if case_mode == "upper":
        return t.upper()
    if case_mode == "lower":
        return t.lower()
    if case_mode == "sentence":
        return (t[:1].upper() + t[1:].lower()) if is_first else t.lower()
    return t


def _chunks(words, max_words=3, max_gap=0.7):
    chunk = []
    for w in words:
        if chunk and (len(chunk) >= max_words or w.start - chunk[-1].end > max_gap
                      or chunk[-1].text[-1:] in ".?!"):
            yield chunk
            chunk = []
        chunk.append(w)
    if chunk:
        yield chunk


def _build_title_events(title, title_style, title_y, title_end, play_w, face_h, layout_mode):
    """Generate ASS Dialogue lines for the chosen title card style."""
    if not title or title_style == "none":
        return []
    out = []
    pill_styles = {
        "white_pill": ("&HFFFFFF&", "&H111111&"),
        "purple_pill": ("&HED3A7C&", "&HFFFFFF&"),
        "black_pill": ("&H111111&", "&H00E6FF&"),
        "crimson_pill": ("&H2904D9&", "&HFFFFFF&"),
    }
    if title_style in pill_styles:
        bg_col, fg_col = pill_styles[title_style]
        clean_t = _clean(title)
        if not clean_t:
            return []
        fs = max(46, min(64, int(860 / max(len(clean_t) * 0.52, 1))))
        box_w = min(980, max(380, int(len(clean_t) * fs * 0.56) + 90))
        box_h = int(fs * 1.95)
        bx = (play_w - box_w) // 2
        by = max(40, min(1800, title_y - box_h // 2 - 20))
        # Subtle shadow + rounded pill
        out.append(f"Dialogue: 1,{_t(0)},{_t(title_end)},Box,,0,0,0,,"
                   r"{\an7\pos(0,0)\1c&H000000&\1a&H99&\blur6\p1}"
                   + _rounded_rect(bx + 4, by + 8, box_w, box_h, 28) + r"{\p0}")
        out.append(f"Dialogue: 1,{_t(0)},{_t(title_end)},Box,,0,0,0,,"
                   r"{\an7\pos(0,0)\1c%s\1a&H00&\p1}" % bg_col
                   + _rounded_rect(bx, by, box_w, box_h, 28) + r"{\p0}")
        out.append(f"Dialogue: 2,{_t(0)},{_t(title_end)},TitlePill,,0,0,0,,"
                   r"{\an5\1c%s\fs%d\pos(%d,%d)}%s" % (fg_col, fs, play_w // 2, by + box_h // 2, clean_t))
        return out

    # Two-line Anton hook styles
    palette = {
        "reference": ("&H00FFFFFF&", "&H00005CFF&", ""),
        "yellow_pop": ("&H00FFFFFF&", "&H0000E6FF&", ""),
        "red_alert": ("&H00FFFFFF&", "&H002D2DFF&", ""),
        "neon_cyan": ("&H00FFFFFF&", "&H00FFF000&", r"\blur3"),
        "lime_pop": ("&H00FFFFFF&", "&H000CE1A8&", ""),
        "gold_rush": ("&H0000D7FF&", "&H00008CFF&", ""),
        "hot_pink": ("&H00FFFFFF&", "&H00852AFF&", ""),
        "minimal": ("&H00FFFFFF&", "&H00FFFFFF&", ""),
    }
    c1, c2, fx = palette.get(title_style, palette["reference"])
    line1, line2 = _split_title(title)
    if not line2:
        line1, line2 = "", line1
    s2 = _title_size(line2)
    s1 = _title_size(line1, int(s2 * TITLE_FIRST_LINE)) if line1 else 0
    y2 = title_y - int(s2 * 0.76)
    y1 = y2 - int(s1 * 0.52)
    for line, style, col, size, y in (
        (line1, "Title1", c1, s1, y1),
        (line2, "Title2", c2, s2, y2),
    ):
        if not line:
            continue
        text = r"{\an8\fs%d\1c%s%s\pos(%d,%d)}%s" % (size, col, fx, play_w // 2, y, line)
        out.append(f"Dialogue: 2,{_t(0)},{_t(title_end)},{style},,0,0,0,,{text}")
    return out


ROTATING_TITLE_STYLES = [
    "reference", "white_pill", "yellow_pop", "lime_pop",
    "purple_pill", "red_alert", "neon_cyan", "black_pill",
    "gold_rush", "hot_pink", "crimson_pill", "minimal",
]


def next_title_style(cfg):
    """Pick the title style for the next new clip.
    If the user picked a style (title_hold_left > 0), use it for those 4 clips,
    then alternate one by one through ROTATING_TITLE_STYLES.
    """
    from . import config
    c = cfg["clip"]
    cur = c.get("title_style", "reference")
    if cur == "none" or not c.get("title_rotate", True):
        return cur
    hold = int(c.get("title_hold_left", 0) or 0)
    if hold > 0:
        c["title_hold_left"] = hold - 1
        if cur in ROTATING_TITLE_STYLES:
            c["title_rotate_idx"] = (ROTATING_TITLE_STYLES.index(cur) + 1) % len(ROTATING_TITLE_STYLES)
        config.save_overlay(cfg)
        return cur
    idx = int(c.get("title_rotate_idx", 0) or 0) % len(ROTATING_TITLE_STYLES)
    style = ROTATING_TITLE_STYLES[idx]
    c["title_rotate_idx"] = (idx + 1) % len(ROTATING_TITLE_STYLES)
    config.save_overlay(cfg)
    return style


def build_ass(words, title, caption_y, play_w=1080, play_h=1920, title_seconds=0,
              title_font="Anton", caption_font="Arial", title_y=790, face_h=None,
              duration=None, caption_style="highlight", caption_size=100,
              caption_case="style", caption_words=0, caption_color="",
              caption_highlight="", caption_outline="auto",
              title_style="reference", layout_mode="facecam_top"):
    """Build complete .ass script with title card + styled word captions."""
    if duration is None:
        duration = (words[-1].end + 1.0) if words else 60.0
    title_end = duration + 1 if not title_seconds else title_seconds

    st = CAPTION_STYLES.get(caption_style, CAPTION_STYLES["highlight"])
    eff_font = st["font"] if (not caption_font or caption_font.lower() == "style") else caption_font
    eff_size = max(24, int(st["size"] * max(60, min(160, caption_size)) / 100)) if st["size"] else 0
    eff_case = st["case"] if caption_case == "style" else caption_case
    eff_words = int(caption_words) if caption_words and int(caption_words) > 0 else st["words"]
    eff_color = _ass_color(caption_color) if caption_color else _ass_color(st["color"])
    eff_hi = _ass_color(caption_highlight) if caption_highlight else _ass_color(st["highlight"])
    eff_outline_col = _ass_color(st["outline_color"])
    eff_back_col = _ass_color(st["back_color"], st.get("back_alpha", "00"))

    if caption_outline == "off":
        eff_bord = 0
    elif caption_outline == "on":
        eff_bord = max(6, st["outline"])
    else:
        eff_bord = st["outline"]

    spacing = st.get("spacing", 0)
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {play_w}
PlayResY: {play_h}
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Cap,{eff_font},{eff_size or 80},{eff_color},{eff_color},{eff_outline_col},{eff_back_col},{st['bold']},0,0,0,100,100,{spacing},0,{st['border_style']},{eff_bord},{st['shadow']},5,40,40,0,1
Style: Title1,{title_font},150,&H00FFFFFF&,&H00FFFFFF&,&H00000000&,&H96000000&,0,0,0,0,100,100,1,0,1,8,5,8,60,60,0,1
Style: Title2,{title_font},150,&H00005CFF&,&H00005CFF&,&H00000000&,&H96000000&,0,0,0,0,100,100,1,0,1,8,5,8,60,60,0,1
Style: TitlePill,Arial,58,&H00111111&,&H00111111&,&H00FFFFFF&,&H00FFFFFF&,-1,0,0,0,100,100,0,0,1,0,0,5,60,60,0,1
Style: Box,Arial,20,&H00000000&,&H00000000&,&H00000000&,&H00000000&,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = []
    if face_h and layout_mode == "facecam_top" and title_style not in ("white_pill", "purple_pill", "black_pill", "crimson_pill", "none"):
        lines += _fade(face_h, duration + 1)

    lines += _build_title_events(title, title_style, title_y, title_end, play_w, face_h, layout_mode)

    if caption_style == "none" or eff_size == 0:
        return header + "\n".join(lines) + "\n"

    anim = st.get("anim", "none")
    chunks = list(_chunks(words, max_words=eff_words))
    for ci, chunk in enumerate(chunks):
        limit = chunks[ci + 1][0].start if ci + 1 < len(chunks) else None
        for i, w in enumerate(chunk):
            start = w.start
            end = chunk[i + 1].start if i + 1 < len(chunk) else w.end + 0.2
            if limit is not None:
                end = min(end, limit)
            end = max(end, start + 0.08)

            parts = []
            for j, other in enumerate(chunk):
                col = eff_hi if j == i else eff_color
                word_txt = _apply_case(other.text, eff_case, is_first=(j == 0))
                parts.append(r"{\1c%s}%s" % (col, word_txt))
            body = " ".join(parts)

            if anim == "tiktok":
                plain = " ".join(_apply_case(o.text, eff_case, is_first=(j == 0)) for j, o in enumerate(chunk))
                cx, cy = play_w // 2, caption_y
                lines.append(f"Dialogue: 0,{_t(start)},{_t(end)},Cap,,0,0,0,,"
                             + r"{\an5\1c&H00FFFF00&\3c&H00FFFF00&\bord2\pos(%d,%d)}%s" % (cx - 4, cy - 2, plain))
                lines.append(f"Dialogue: 0,{_t(start)},{_t(end)},Cap,,0,0,0,,"
                             + r"{\an5\1c&H00852AFF&\3c&H00852AFF&\bord2\pos(%d,%d)}%s" % (cx + 4, cy + 2, plain))
                lines.append(f"Dialogue: 1,{_t(start)},{_t(end)},Cap,,0,0,0,,"
                             + r"{\an5\pos(%d,%d)}%s" % (cx, cy, body))
                continue

            fx = ""
            if anim == "pop":
                fx = r"\fscx84\fscy84\t(0,75,\fscx110\fscy110)\t(75,150,\fscx100\fscy100)"
            elif anim == "pop_soft":
                fx = r"\fscx95\fscy95\t(0,90,\fscx104\fscy104)\t(90,170,\fscx100\fscy100)"
            elif anim == "bounce":
                fx = r"\fscx78\fscy118\t(0,80,\fscx112\fscy92)\t(80,160,\fscx100\fscy100)"
            elif anim == "rise":
                fx = r"\fad(80,0)\fscx94\fscy94\t(0,100,\fscx100\fscy100)"
            elif anim == "glow":
                fx = r"\blur3"

            text = r"{\an5%s\pos(%d,%d)}%s" % (fx, play_w // 2, caption_y, body)
            lines.append(f"Dialogue: 1,{_t(start)},{_t(end)},Cap,,0,0,0,,{text}")

    return header + "\n".join(lines) + "\n"
