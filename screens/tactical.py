"""Tactical. Only confirmed active blocking exposes the timed pause control."""
import math

import pygame
import config
import lcars_theme as t


# Common public DNS resolvers, so "1.1.1.1" reads as "Cloudflare (1.1.1.1)"
# instead of a bare IP. Not exhaustive -- unrecognized IPs just show as-is.
DNS_PROVIDERS = {
    "1.1.1.1": "Cloudflare", "1.0.0.1": "Cloudflare",
    "8.8.8.8": "Google", "8.8.4.4": "Google",
    "9.9.9.9": "Quad9", "149.112.112.112": "Quad9",
    "208.67.222.222": "OpenDNS", "208.67.220.220": "OpenDNS",
    "94.140.14.14": "AdGuard", "94.140.15.15": "AdGuard",
    "76.76.2.0": "Control D", "76.76.10.0": "Control D",
    "64.6.64.6": "Verisign", "64.6.65.6": "Verisign",
    "84.200.69.80": "DNS.WATCH", "84.200.70.40": "DNS.WATCH",
    "198.101.242.72": "Alternate DNS", "23.253.163.53": "Alternate DNS",
    "4.2.2.1": "Level3", "4.2.2.2": "Level3",
}


def _friendly_dns(value):
    if not value:
        return None
    ip = str(value).split("#", 1)[0].strip()
    provider = DNS_PROVIDERS.get(ip)
    return f"{provider} ({ip})" if provider else ip


def action_button_rect(content_rect):
    """Main uses this same footprint to limit the area that can disable filtering."""
    return pygame.Rect(245, 32, 71, 186)


def _action(surface, content_rect, blocking):
    rect = action_button_rect(content_rect)
    x, cx, w = rect.x, rect.centerx, rect.w
    known = blocking is True or blocking is False
    end_color = t.GOLD if blocking is True else t.AMBER if known else t.PERIWINKLE
    body_color = t.AMBER if known else t.PERIWINKLE
    # The rounded edges face outward at the top and bottom of the control.
    pygame.draw.rect(surface, end_color, (x, rect.top, w, 28), border_top_right_radius=19)
    t.label(surface, cx, 52, "PI-HOLE", 17, t.BLACK, "center", cache=True)
    pygame.draw.rect(surface, body_color, (x, 63, w, 126))
    pygame.draw.rect(surface, end_color, (x, rect.bottom-26, w, 26), border_bottom_right_radius=18)

    if blocking is True:
        seconds = int(config.TACTICAL_DISABLE_SECONDS)
        # A nonstandard interval such as 90s must not read as a single minute.
        count, unit = (seconds, "SECOND") if seconds % 60 else (seconds//60, "MINUTE")
        t.label(surface, cx, 89, "DISABLE", 19, t.BLACK, "center", max_w=65, cache=True)
        t.label(surface, cx, 107, "BLOCKING", 18, t.BLACK, "center", max_w=65, cache=True)
        t.label(surface, cx, 153, f"{count:02d}", 54, t.BLACK, "center", max_w=65, cache=True)
        t.label(surface, cx, 176, unit if count == 1 else unit + "S",
                17, t.BLACK, "center", max_w=65, cache=True)
        for a in (cx-15, cx-4, cx+7):
            pygame.draw.polygon(surface, t.BLACK, [
                (a, 200), (a+5, 205), (a, 210), (a+4, 210), (a+9, 205), (a+4, 200)])
    else:
        pygame.draw.rect(surface, t.BLACK, (x+2, 65, w-4, 122))
        if blocking is False:
            for a in (cx-9, cx+3):
                pygame.draw.rect(surface, body_color, (a, 89, 6, 23))
            message = "PAUSED"
        else:
            t.label(surface, cx, 114, "?", 36, body_color, "center", cache=True)
            message = "UNKNOWN"
        t.label(surface, cx, 140, "BLOCKING", 17, body_color, "center", max_w=61, cache=True)
        t.label(surface, cx, 161, message, 20, body_color, "center", max_w=61, cache=True)
        pygame.draw.rect(surface, t.BLACK, (cx-13, 204, 26, 3))


def draw(surface, content_rect, hub_state):
    ms = hub_state.get("pihole_latency_ms")
    latency, color = "N/A", t.LILAC
    if isinstance(ms, (int, float)) and math.isfinite(ms):
        latency = f"{ms:.0f} ms"
        color = t.PEACH if ms < 150 else t.AMBER if ms < 400 else t.SCARLET
    rows = (
        ("PI-HOLE HOST", config.PIHOLE_HOST, t.BLUE),
        ("RESPONSE TIME", latency, color),
        ("UPSTREAM DNS", _friendly_dns(hub_state.get("pihole_upstream_dns")), t.PERIWINKLE),
        ("TOP BLOCKED DOMAIN", hub_state.get("pihole_top_blocked"), t.SALMON),
        ("TOP ALLOWED DOMAIN", hub_state.get("pihole_top_allowed"), t.BLUE),
        ("TOP CLIENT", hub_state.get("pihole_top_client"), t.LAVENDER),
    )
    for i, (title, value, color) in enumerate(rows):
        y = 31 + i*32
        pygame.draw.rect(surface, color, (70, y+1, 6, 25))
        t.label(surface, 82, y+10, title, 13, color, max_w=157, cache=True)
        text = str(value or "N/A")
        if len(text) > 27:
            text = text[:12] + "…" + text[-14:]
        t.label(surface, 82, y+26, text, 16, t.BRIGHT, max_w=157, mixed=True)

    _action(surface, content_rect, hub_state.get("pihole_blocking"))
