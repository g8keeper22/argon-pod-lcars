"""NCC-1018. Shared 320×240 drawing and navigation geometry for Argon POD."""
from functools import lru_cache
from pathlib import Path

import pygame

REGISTRY = "NCC-1018"
BLACK = (0, 0, 0)
PEACH = (255, 204, 153)
ORANGE = (255, 158, 73)
LIGHT = (255, 221, 169)
GOLD = (255, 184, 94)
LAVENDER = (201, 154, 239)
PERIWINKLE = (164, 166, 229)
BLUE = (166, 201, 255)
SALMON = (255, 147, 133)
LILAC = (213, 190, 253)
LEG = (52, 48, 68)
BRIGHT = (255, 237, 207)
AMBER = (255, 204, 72)
SCARLET = (255, 65, 70)
GREY = (125, 120, 157)
SCREENS = ["OPS", "ENGINEERING", "TACTICAL", "COMMS", "ASTROMETRICS", "SHIP'S LOG"]
_TITLES = dict(zip(SCREENS, ("OPERATIONS", *SCREENS[1:])))
_TITLES["SETTINGS"] = "SETTINGS"
_ACCENTS = dict(zip(_TITLES, (ORANGE, PEACH, LAVENDER, PERIWINKLE, BLUE, SALMON, PERIWINKLE)))
_BUTTONS = ("OPS", "ENG", "TAC", "COM", "AST", "LOG")
_PANELS = (PEACH, LILAC, SALMON, PERIWINKLE, LAVENDER, PEACH)
_FONT_DIR = Path(__file__).resolve().parent / "fonts"


@lru_cache(maxsize=24)
def _font(size, mixed):
    face = "BarlowCondensed-Bold.ttf" if mixed else "BebasNeue-Regular.ttf"
    return pygame.font.Font(str(_FONT_DIR / face), size)


class Fonts:
    @staticmethod
    def init():
        pygame.font.init()
        _frame.cache_clear()
        _static_label.cache_clear()
        _font.cache_clear()
        _font(16, False)
        _font(14, True)


def _render(value, size, color, max_w, mixed):
    """Fit a field before rendering. Keep overlong data in its own column."""
    size = max(8, int(round(size)))
    font = _font(size, mixed)
    if max_w is not None:
        width = font.size(value)[0]
        if width > max_w:
            # Keep labels readable even for long hostnames and query data.
            small = max(min(11, size), int(size * .8), int(size * max_w / width))
            font = _font(small, mixed)
            if font.size(value)[0] > max_w:
                lo, hi = 0, len(value)
                while lo < hi:
                    mid = (lo + hi + 1) // 2
                    if font.size(value[:mid] + "…")[0] <= max_w:
                        lo = mid
                    else:
                        hi = mid - 1
                value = value[:lo] + "…"
    return font.render(value, True, color), font.get_ascent()


# Only fixed display text enters this bounded cache, never the DNS feed.
_static_label = lru_cache(maxsize=64)(_render)


def label(surface, x, baseline_y, value, size, color, align="left", max_w=None,
          mixed=False, cache=False):
    """Position by baseline in native panel pixels. Separate user data and labels."""
    value = str(value)[:180].replace("\x00", "").replace("\n", " ").replace("\r", " ")
    if not value or (max_w is not None and max_w < 1):
        return pygame.Rect(round(x), round(baseline_y), 0, 0)
    make = _static_label if cache else _render
    image, ascent = make(value, size, color, int(max_w) if max_w else None, mixed)
    width = image.get_width()
    if align == "center":
        x -= width / 2
    elif align == "right":
        x -= width
    return surface.blit(image, (round(x), round(baseline_y) - ascent))


def fmt_clock(dt, twelve_hour, seconds=False):
    if twelve_hour:
        return dt.strftime("%I:%M:%S %p" if seconds else "%I:%M %p").lstrip("0")
    return dt.strftime("%H:%M:%S" if seconds else "%H:%M")


def cap(surface, x, y, w, h, color, side="left"):
    """Round one end while keeping the inside joint square."""
    x, y, w, h = map(round, (x, y, w, h))
    r = min(h, w) // 2
    pygame.draw.rect(surface, color, (x, y, w, h), border_radius=r)
    pygame.draw.rect(surface, color, (x + (r if side == "left" else 0), y, w - r, h))


def meter(surface, x, y, w, h, pct, color, blocks=20):
    """Fill partial segments as well, so low loads remain visible."""
    amount = min(w, max(0, round(w * (pct or 0) / 100)))
    pygame.draw.rect(surface, (54, 48, 66), (x, y, w, h))
    if amount:
        pygame.draw.rect(surface, color, (x, y, amount, h))
    for i in range(1, blocks):
        pygame.draw.rect(surface, BLACK, (x + i * w // blocks, y, 1, h))


def nav_button_rects(screen_w, screen_h):
    return [(name, pygame.Rect(4, 34 + 33 * i, 56, 30)) for i, name in enumerate(SCREENS)]


def content_rect_for(screen_w, screen_h):
    return pygame.Rect(70, 31, 246, 188)


def _quad(p, q, r):
    """Sample just the elbow transitions when rebuilding the static frame."""
    for i in range(1, 17):
        t = i / 16
        yield tuple(round((1-t)**2 * a + 2*(1-t)*t*b + t*t*d)
                    for a, b, d in zip(p, q, r))


@lru_cache(maxsize=1)
def _frame(active):
    # Reuse the current frame between clock/data updates. Cache one, never six.
    s = pygame.Surface((320, 240))
    s.fill(BLACK)
    accent = _ACCENTS[active]
    pygame.draw.polygon(s, accent, [(4, 30), (4, 29),
        *_quad((4, 29), (4, 4), (33, 4)), (98, 4), (98, 25), (72, 25),
        *_quad((72, 25), (62, 25), (59, 30))])
    label(s, 54, 26, "LCARS", 15, BLACK, "right", 42)
    pygame.draw.rect(s, LAVENDER if accent == PERIWINKLE else PERIWINKLE, (102, 4, 12, 22))
    pygame.draw.rect(s, accent, (117, 4, 116, 22))
    label(s, 175, 23, _TITLES[active], 21 if active == "ASTROMETRICS" else 22, BLACK, "center", 110)
    cap(s, 236, 4, 80, 22, PEACH, "right")
    for i, (name, rect) in enumerate(nav_button_rects(320, 240)):
        y = rect.y
        chosen = active == name
        color = BRIGHT if chosen else _PANELS[i]
        if i == 5:
            pygame.draw.polygon(s, color, [(4, 199), (59, 199), (59, 215),
                *_quad((59, 215), (59, 227), (76, 227)), (118, 227), (118, 235),
                (34, 235), *_quad((34, 235), (4, 235), (4, 209))])
        else:
            pygame.draw.rect(s, color, rect)
        if chosen:
            pygame.draw.polygon(s, BLACK, [(4, y+7), (13, y+15), (4, y+23)])
        label(s, 16 if chosen else 9, y + 12, f"{i+1:02}", 12, BLACK)
        label(s, 55, y + 26, _BUTTONS[i], 18, BLACK, "right", 36)
    for x, w, color in [(122, 19, SALMON), (144, 42, PERIWINKLE), (249, 39, PEACH)]:
        pygame.draw.rect(s, color, (x, 227, w, 9))
    cap(s, 291, 227, 25, 9, accent, "right")
    label(s, 218, 236, REGISTRY, 14, PEACH, "center", 57)
    return s


def draw_frame(surface, screen_w, screen_h, active_name, clock_str, alert=False):
    surface.blit(_frame(active_name), (0, 0))
    label(surface, 275, 21, clock_str, 16, BLACK, "center", 70)
    return content_rect_for(screen_w, screen_h), _ACCENTS[active_name]


def alert_frame(s, color, mid, shade, hi, pulsing):
    """The outer rails pulse. Instructions and the action target stay steady."""
    s.fill(BLACK)
    rail = color if pulsing else shade
    for right in (False, True):
        x = 291 if right else 6
        for y, h, col in ((63, 13, mid), (79, 9, shade), (91, 58, rail),
                          (152, 9, shade), (164, 13, mid)):
            pygame.draw.rect(s, col, (x, y, 23, h))
        for lower in (False, True):
            points = [(6, 59), (6, 37), *_quad((6, 37), (6, 6), (39, 6)),
                      (97, 6), (97, 15), (52, 15),
                      *_quad((52, 15), (28, 15), (28, 36)), (28, 59)]
            pygame.draw.polygon(s, rail, [(319-i if right else i, 239-j if lower else j)
                                         for i, j in points])
            pygame.draw.rect(s, mid, (206 if right else 101, 224 if lower else 6, 13, 10))
    label(s, 160, 17, REGISTRY, 16, hi, "center", 84, cache=True)
    pygame.draw.rect(s, rail, (117, 224, 86, 10))


def draw_moon_icon(surface, cx, cy, r, illum_pct, waxing,
                    light=(230, 230, 210), dark=(35, 35, 45)):
    """Simple but legible lunar-phase disc: dark base + a lit half +
    a terminator ellipse whose width encodes illumination fraction."""
    frac = max(0.0, min(1.0, (illum_pct or 0) / 100.0))
    pygame.draw.circle(surface, dark, (cx, cy), r)
    if frac <= 0.01:
        pygame.draw.circle(surface, GREY, (cx, cy), r, 1)
        return

    old_clip = surface.get_clip()
    if frac >= 0.99:
        pygame.draw.circle(surface, light, (cx, cy), r)
    else:
        half_rect = pygame.Rect(cx, cy - r, r, r * 2) if waxing else pygame.Rect(cx - r, cy - r, r, r * 2)
        surface.set_clip(half_rect)
        pygame.draw.circle(surface, light, (cx, cy), r)
        surface.set_clip(old_clip)

        term_w = int(r * abs(1 - 2 * frac))
        if term_w > 0:
            color = light if frac > 0.5 else dark
            ellipse_rect = pygame.Rect(cx - term_w, cy - r, term_w * 2, r * 2)
            surface.set_clip(pygame.Rect(cx - r, cy - r, r * 2, r * 2))
            pygame.draw.ellipse(surface, color, ellipse_rect)
            surface.set_clip(old_clip)
    pygame.draw.circle(surface, GREY, (cx, cy), r, 1)


