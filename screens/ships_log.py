"""Ship identification, boot time, Pi-hole versions and the Settings control."""
import calendar
import datetime
import math

import pygame
import config
import lcars_theme as t


def _stardate():
    """TNG-era stardate, using the widely-used convention that anchors
    stardate 58000.0 to 1 January 2005:

        C + 1000 x (Y - B) + (1000/N) x (M + D - 1)

    where C = 58000.0, B = 2005, N = days in the year, and M + D - 1
    reduces to (day-of-year - 1). Each calendar year advances the
    stardate by exactly 1000, and the fractional part tracks progress
    through the year."""
    now = datetime.datetime.now()
    days_in_year = 366 if calendar.isleap(now.year) else 365
    sd = 58000.0 + 1000 * (now.year - 2005) + (1000.0 / days_in_year) * (now.timetuple().tm_yday - 1)
    return f"{sd:.1f}"


def _position_str():
    try:
        lat = float(config.LATITUDE)
        lon = float(config.LONGITUDE)
    except (ValueError, TypeError, OverflowError):
        return "N/A"
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return "N/A"
    ns = "N" if lat >= 0 else "S"
    ew = "E" if lon >= 0 else "W"
    return f"{abs(lat):.4f}\u00b0{ns} {abs(lon):.4f}\u00b0{ew}"


def settings_button_rect(content_rect):
    return pygame.Rect(251, 158, 65, 60)


# Four crossed bars form the eight teeth, computed once for the 320 px panel.
_GEAR = tuple(
    tuple((283 + round(dx*math.cos(angle) - dy*math.sin(angle)),
           180 + round(dx*math.sin(angle) + dy*math.cos(angle)))
          for dx, dy in ((-2, -14), (2, -14), (2, 14), (-2, 14)))
    for angle in (0, math.pi/4, math.pi/2, 3*math.pi/4)
)


def _settings(surface, content_rect):
    btn = settings_button_rect(content_rect)
    pygame.draw.rect(surface, t.LAVENDER, btn, border_radius=12)
    pygame.draw.rect(surface, t.LAVENDER, (btn.x, btn.y, 26, btn.h))
    for bar in _GEAR:
        pygame.draw.polygon(surface, t.BLACK, bar)
    pygame.draw.circle(surface, t.BLACK, (283, 180), 11)
    pygame.draw.circle(surface, t.LAVENDER, (283, 180), 5)
    t.label(surface, btn.centerx, 211, "SETTINGS", 14, t.BLACK, "center", max_w=58, cache=True)


def _versions(surface, versions):
    t.label(surface, 70, 166, "PI-HOLE VERSIONS", 14, t.PERIWINKLE, max_w=87, cache=True)
    pygame.draw.rect(surface, t.PERIWINKLE, (161, 158, 82, 6))
    for i, key in enumerate(("core", "ftl", "web")):
        y = 183 + 16*i
        update = versions.get(key + "_update")
        value = str(versions.get(key) or "N/A")
        t.label(surface, 70, y, key.upper(), 15, t.PEACH, cache=True)
        t.label(surface, 118, y, value, 15, t.BRIGHT, max_w=44 if update else 125, mixed=True)
        if update:
            pygame.draw.rect(surface, t.SALMON, (166, y-12, 77, 14))
            pygame.draw.polygon(surface, t.BLACK, ((174, y-2), (178, y-9), (182, y-2)))
            t.label(surface, 234, y-1, "UPDATE", 14, t.BLACK, "right", cache=True)


def draw(surface, content_rect, hub_state):
    system = hub_state.get("system") or {}
    twelve = hub_state.get("time_format_12h", True)
    boot = system.get("boot_time")
    commissioned = "N/A"
    if hasattr(boot, "strftime"):
        commissioned = boot.strftime("%b %d, %Y").upper() + "   " + t.fmt_clock(boot, twelve)

    t.cap(surface, 70, 31, 110, 21, t.SALMON)
    t.label(surface, 83, 47, "STARDATE", 17, t.BLACK, cache=True)
    pygame.draw.rect(surface, t.PEACH, (183, 31, 133, 21))
    t.label(surface, 308, 48, _stardate(), 19, t.BLACK, "right", max_w=117)

    rows = (
        ("EARTH DATE", datetime.datetime.now().strftime("%b %d, %Y").upper()),
        ("POSITION", _position_str()),
        ("VESSEL", system.get("hostname") or "N/A"),
        ("CLASS", system.get("pi_model") or "N/A"),
        ("COMMISSIONED", commissioned),
        ("UPTIME", str(system.get("uptime") or "N/A").upper()),
    )
    for i, (key, value) in enumerate(rows):
        y = 68 + 16*i
        mixed = i in (2, 3)
        t.label(surface, 70, y, key, 14, t.SALMON if i < 2 else t.LILAC, cache=True)
        t.label(surface, 316, y, str(value), 14 if mixed else 16, t.BRIGHT, "right",
                max_w=203 if mixed else 169, mixed=mixed)
    _versions(surface, hub_state.get("pihole_versions") or {})
    _settings(surface, content_rect)
