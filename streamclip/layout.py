"""One place for the 1080x1920 short's geometry.

    +------------------+  y = 0
    |     facecam      |  FACE_H tall (face_height_pct of the screen, ~33%)
    |  (fades to black)|
    +--- title sits ---+  the title straddles the facecam's bottom edge
    |   black band     |  GAP px
    +------------------+  y = GAME_Y
    |    gameplay      |  GAME_H tall, soft edges top and bottom
    +------------------+
    |   small margin   |  BOTTOM_MARGIN px
    +------------------+  y = 1920

Change the facecam size with `face_height_pct` under [clip] in config.toml
(20-50). Everything else (gameplay height, title and caption position, the
facecam crop shape) follows from it.
"""
W, H = 1080, 1920

FACE_FEATHER = 120      # px at the bottom of the facecam that fade into black
GAME_FEATHER = 56       # px of soft edge at the top and bottom of the gameplay
GAP = 100               # black band between the facecam and the gameplay
BOTTOM_MARGIN = 60      # black strip under the gameplay
DEFAULT_FACE_PCT = 33.0

_face_pct = DEFAULT_FACE_PCT


def set_face_pct(pct):
    """Set how much of the screen height the facecam covers (20-50 %)."""
    global _face_pct
    try:
        _face_pct = min(50.0, max(20.0, float(pct)))
    except (TypeError, ValueError):
        _face_pct = DEFAULT_FACE_PCT


def face_h():
    return int(H * _face_pct / 100) // 2 * 2


def game_y():
    return face_h() + GAP


def game_h():
    return (H - game_y() - BOTTOM_MARGIN) // 2 * 2


def face_aspect():
    """Width / height of the facecam strip (used to shape the face crop)."""
    return W / face_h()


def title_y():
    """Top of the title's first line: it overlaps the facecam's lower part."""
    return face_h() - 190


def caption_y():
    """Word-by-word captions sit near the bottom of the gameplay."""
    return game_y() + game_h() - 90
