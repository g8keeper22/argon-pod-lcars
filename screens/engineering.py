"""Pi-hole daily totals and 24-hour query activity."""
import datetime
import math

import pygame
import lcars_theme as t


def _relative_time(ts):
    if not ts:
        return "N/A"
    try:
        dt = datetime.datetime.fromtimestamp(float(ts))
        seconds = max(0, (datetime.datetime.now() - dt).total_seconds())
        if seconds < 3600:
            return f"{max(1, int(seconds // 60))} MIN AGO"
        if seconds < 172800:
            return f"{int(seconds // 3600)} HRS AGO"
        return f"{int(seconds // 86400)} DAYS AGO"
    except (ValueError, TypeError, OSError, OverflowError):
        return "N/A"


def _numeric(n):
    return isinstance(n, (int, float)) and math.isfinite(n)


def _count(n):
    return f"{int(n):,}" if _numeric(n) else "N/A"


def _query_bars(surface, history):
    # Use every sample. Downsample long histories to 48 half-hour bins.
    # Averaging per interval keeps unequal bin sizes comparable.
    if not isinstance(history, (tuple, list)) or not history:
        t.label(surface, 193, 205, "NO HISTORY DATA", 16, t.LILAC, "center", cache=True)
        return
    size = len(history)
    bins = min(48, size)
    pairs = []
    for i in range(bins):
        total = blocked = samples = 0
        for j in range(i*size//bins, (i+1)*size//bins):
            row = history[j]
            if not isinstance(row, dict) or not _numeric(row.get("total")):
                continue
            total += max(0, row["total"])
            if _numeric(row.get("blocked")):
                blocked += max(0, row["blocked"])
            samples += 1
        pairs.append((total / max(1, samples), blocked / max(1, samples)))
    peak = max(a for a, b in pairs) or 1
    pygame.draw.rect(surface, t.LEG, (70, 217, 246, 1))
    for i, (total, blocked) in enumerate(pairs):
        x = 70 + i*247//bins
        width = (i+1)*247//bins - i*247//bins - 1
        if total > 0:
            n = max(1, round(total / peak * 34))
            pygame.draw.rect(surface, t.BLUE, (x, 218-n, width, n))
            if blocked > 0:
                n = max(1, round(min(total, blocked) / peak * 34))
                pygame.draw.rect(surface, t.SALMON, (x, 218-n, width, n))


def draw(surface, content_rect, hub_state):
    summary = hub_state.get("pihole_summary") or {}
    blocking = hub_state.get("pihole_blocking")
    if blocking is True:
        word, color = "ENABLED", t.PEACH
    elif blocking is False:
        word, color = "DISABLED", t.AMBER
    else:
        word, color = "UNKNOWN", t.LILAC

    t.cap(surface, 70, 32, 162, 22, t.PERIWINKLE)
    t.label(surface, 81, 49, "GRAVITY", 17, t.BLACK, cache=True)
    pygame.draw.rect(surface, color, (235, 32, 81, 22))
    t.label(surface, 276, 49, word, 17, t.BLACK, "center", cache=True)

    ratio = summary.get("percent_blocked")
    active, all_clients = summary.get("clients_active"), summary.get("clients_total")
    rows = (
        ("QUERIES TODAY", _count(summary.get("total"))),
        ("BLOCKED TODAY", _count(summary.get("blocked"))),
        ("PERCENT BLOCKED", f"{ratio:.1f}%" if _numeric(ratio) else "N/A"),
        ("DOMAINS ON LIST", _count(summary.get("domains_blocked"))),
        ("ACTIVE CLIENTS", f"{_count(active)} / {_count(all_clients)}"),
        ("GRAVITY UPDATED", _relative_time(hub_state.get("pihole_gravity_last_update"))),
    )
    for i, (name, value) in enumerate(rows):
        y = 72 + 17*i
        accent = i in (1, 2)
        t.label(surface, 70, y, name, 15, t.SALMON if accent else t.LILAC, cache=True)
        t.label(surface, 316, y, value, 17, t.SALMON if accent else t.LIGHT,
                "right", max_w=132)

    pygame.draw.rect(surface, t.LEG, (70, 164, 246, 1))
    t.label(surface, 70, 179, "QUERY VOLUME  /  24 H", 14, t.PEACH, max_w=129, cache=True)
    for x, caption, color in [(204, "TOTAL", t.BLUE), (259, "BLOCKED", t.SALMON)]:
        pygame.draw.rect(surface, color, (x, 171, 9, 7))
        t.label(surface, x+13, 179, caption, 14, color, max_w=43, cache=True)
    _query_bars(surface, hub_state.get("pihole_history"))
