"""COMMS. Query name and client retain their case and separate width limits."""
import datetime

import pygame
import lcars_theme as t


def _fmt_time(ts, twelve_hour):
    if not ts:
        return "--:--:--"
    try:
        return t.fmt_clock(datetime.datetime.fromtimestamp(float(ts)), twelve_hour, seconds=True)
    except (ValueError, TypeError, OverflowError, OSError):
        return "--:--:--"


def draw(surface, content_rect, hub_state):
    queries = hub_state.get("pihole_recent_queries")
    twelve = hub_state.get("time_format_12h", True)
    t.cap(surface, 70, 31, 115, 18, t.PERIWINKLE)
    t.label(surface, 82, 45, "RECENT QUERIES", 15, t.BLACK, max_w=98, cache=True)
    pygame.draw.rect(surface, t.BLUE, (188, 31, 63, 18))
    t.label(surface, 219, 45, "ALLOWED", 14, t.BLACK, "center", max_w=58, cache=True)
    t.cap(surface, 254, 31, 62, 18, t.SALMON, "right")
    t.label(surface, 284, 45, "BLOCKED", 14, t.BLACK, "center", max_w=56, cache=True)

    if not queries or not isinstance(queries, (list, tuple)):
        t.label(surface, 193, 135, "NO QUERY DATA", 18, t.LILAC, "center", cache=True)
        return

    domain_x = 141 if twelve else 125
    for i, query in enumerate(queries[:10]):
        y = 54 + round(i*16.8)
        if not isinstance(query, dict):
            continue
        blocked = bool(query.get("blocked"))
        tint = t.SALMON if blocked else t.BLUE
        # Distinct silhouettes keep blocked results legible without relying on color.
        if blocked:
            pygame.draw.rect(surface, tint, (70, y+2, 8, 10))
            pygame.draw.rect(surface, t.BLACK, (71, y+6, 6, 2))
        else:
            pygame.draw.rect(surface, tint, (70, y+2, 8, 10), border_radius=4)

        clock = _fmt_time(query.get("time"), twelve)
        domain = str(query.get("domain") or "N/A")
        client = str(query.get("client") or "N/A")
        # Keep the identifying end of IPs and hostnames in the client column.
        if len(client) > 15:
            client = "…" + client[-14:]
        max_chars = 19 if twelve else 22
        if len(domain) > max_chars:
            domain = domain[:max_chars-1] + "…"
        t.label(surface, 83, y+12, clock, 13, tint, max_w=domain_x-87)
        t.label(surface, domain_x, y+12, domain, 14, t.SALMON if blocked else t.BRIGHT,
                max_w=240-domain_x, mixed=True)
        t.label(surface, 316, y+12, client, 13, t.LILAC, "right", max_w=70, mixed=True)
