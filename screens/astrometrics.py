"""Local weather, solar times, lunar phase and the next ISS pass."""
import datetime
import math

import pygame
import lcars_theme as t
import weather_icons


def _number(value):
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (ValueError, TypeError, OverflowError):
        return None


def _amount(value, unit):
    n = _number(value)
    return f"{n:.0f}{unit}" if n is not None else "N/A"


def _date(value):
    try:
        return datetime.datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _daylight(sunrise, sunset):
    if sunrise and sunset:
        try:
            duration = int((sunset-sunrise).total_seconds())
            if 0 <= duration <= 86400:
                h, m = divmod(duration // 60, 60)
                return f"{h} H {m:02d} M"
        except TypeError:  # Mismatched timestamp formats
            pass
    return "N/A"


def _icon(surface, code):
    if code in (71, 73, 75, 77, 85, 86):
        for x, y, r in [(83, 50, 10), (96, 44, 13), (108, 51, 9)]:
            pygame.draw.circle(surface, t.BLUE, (x, y), r)
        pygame.draw.rect(surface, t.BLUE, (83, 49, 25, 11))
        for x, y in [(82, 66), (94, 69), (106, 66)]:
            for dx, dy in [(3, 0), (2, 3), (2, -3)]:
                pygame.draw.line(surface, t.BRIGHT, (x-dx, y-dy), (x+dx, y+dy))
    elif code is not None:
        weather_icons.draw_icon(surface, code, 95, 52, scale=36)
    else:
        t.label(surface, 95, 65, "?", 43, t.PERIWINKLE, "center", cache=True)


def _weather(surface, wx, twelve):
    imperial = wx.get("units") == "imperial"
    temp_unit, wind_unit = ("°F", " MPH") if imperial else ("°C", " KM/H")
    _icon(surface, _number(wx.get("code")))
    condition = str(wx.get("condition") or "UNAVAILABLE").upper()
    if condition == "THUNDERSTORM/HAIL":
        condition = "STORM / HAIL"
    wind = _amount(wx.get("wind"), wind_unit)
    temp = _amount(wx.get("temp"), temp_unit)
    # Leave extra room for negative and triple-digit temperatures.
    width = 82 if len(temp) <= 4 else 91
    t.label(surface, 127, 49, condition, 22, t.BRIGHT, max_w=183-width)
    t.label(surface, 127, 67, "WIND  " + wind, 15, t.BLUE, max_w=183-width)
    t.label(surface, 316, 66, temp, 46, t.LAVENDER, "right", max_w=width)
    rise, setting = _date(wx.get("sunrise")), _date(wx.get("sunset"))
    humidity = _amount(wx.get("humidity"), "%")
    t.label(surface, 70, 86, "HUMIDITY  " + humidity, 15, t.PEACH, max_w=120)
    t.label(surface, 316, 86, "DAYLIGHT  " + _daylight(rise, setting),
            15, t.PEACH, "right", max_w=121)
    rows = (
        (70, 93, "SUNRISE", t.fmt_clock(rise, twelve) if rise else "N/A", t.PEACH),
        (195, 93, "SUNSET", t.fmt_clock(setting, twelve) if setting else "N/A", t.ORANGE),
        (70, 115, "HIGH", _amount(wx.get("temp_high"), temp_unit), t.SALMON),
        (195, 115, "LOW", _amount(wx.get("temp_low"), temp_unit), t.PERIWINKLE),
    )
    for x, y, key, value, color in rows:
        t.cap(surface, x, y, 121, 19, color, "left" if x == 70 else "right")
        t.label(surface, x+10, y+14, key, 14, t.BLACK, max_w=44, cache=True)
        t.label(surface, x+111, y+15, value, 16, t.BLACK, "right", max_w=53)


def _lunar(surface, moon):
    pygame.draw.rect(surface, t.LAVENDER, (70, 141, 120, 4))
    t.label(surface, 70, 161, "LUNAR PHASE", 16, t.LAVENDER, cache=True)
    lit = _number(moon.get("illumination_pct"))
    if lit is None:
        t.label(surface, 70, 186, "UNAVAILABLE", 16, t.LILAC, cache=True)
        return
    t.draw_moon_icon(surface, 90, 185, 18, min(100, max(0, lit)), bool(moon.get("waxing")),
                     light=t.BRIGHT, dark=(81, 75, 112))
    name = str(moon.get("name") or "UNKNOWN").upper().split(maxsplit=1)
    for i, part in enumerate(name):
        t.label(surface, 115, 181 + 16*i, part, 16, t.BRIGHT, max_w=74)
    t.label(surface, 70, 217, f"{lit:.0f}% LIT", 14, t.LAVENDER, max_w=49)
    full = _number(moon.get("days_to_full"))
    new = _number(moon.get("days_to_new"))
    if full is not None and new is not None:
        phase, days = ("FULL", full) if full <= new else ("NEW", new)
        t.label(surface, 187, 217, f"{phase} IN {days:.0f} D", 14, t.PEACH, "right", max_w=65)


def _pass(surface, upcoming, twelve):
    pygame.draw.rect(surface, t.BLUE, (195, 141, 121, 4))
    t.label(surface, 195, 161, "ISS NEXT PASS", 16, t.BLUE, cache=True)
    start = upcoming.get("start_local")
    if not hasattr(start, "strftime"):
        t.label(surface, 195, 186, "NO PASS DATA", 16, t.LILAC, cache=True)
        return
    when = start.strftime("%a").upper() + "  " + t.fmt_clock(start, twelve)
    seconds = _number(upcoming.get("duration_sec"))
    duration = "N/A"
    if seconds is not None and seconds > 0:
        duration = f"{int(seconds // 60)} MIN" if seconds >= 60 else f"{seconds:.0f} SEC"
    elevation = _amount(upcoming.get("max_elevation"), "°")
    t.label(surface, 195, 185, when, 22, t.BRIGHT, max_w=121)
    for y, key, value in [(202, "DURATION", duration), (217, "MAX ELEVATION", elevation)]:
        t.label(surface, 195, y, key, 14, t.BLUE, max_w=76, cache=True)
        t.label(surface, 316, y, value, 15, t.PEACH, "right", max_w=41)


def draw(surface, content_rect, hub_state):
    twelve = hub_state.get("time_format_12h", True)
    _weather(surface, hub_state.get("weather") or {}, twelve)
    _lunar(surface, hub_state.get("moon") or {})
    _pass(surface, hub_state.get("iss") or {}, twelve)
