"""Pi-hole has confirmed blocking is disabled."""
import math
import time

import pygame
import config
import lcars_theme as t


def resume_button_rect(screen_w, screen_h):
    return pygame.Rect(48, 153, 224, 34)


def draw(surface, screen_w, screen_h, hub_state):
    now = time.time()
    col, mid, shade, hi = (255,204,69), (227,148,37), (154,95,25), (255,227,152)
    t.alert_frame(surface, col, mid, shade, hi, int(now) % 2 == 0)
    t.label(surface, 160, 65, "YELLOW ALERT", 48, col, "center", 250, cache=True)
    t.label(surface, 160, 92, "PI-HOLE BLOCKING DISABLED", 22, t.BRIGHT, "center", 242, cache=True)
    t.cap(surface, 49, 102, 46, 4, mid)
    pygame.draw.rect(surface, col, (98,102,124,4))
    t.cap(surface, 225, 102, 46, 4, mid, "right")
    timer = hub_state.get("pihole_blocking_timer_sec")
    polled = hub_state.get("pihole_blocking_timer_polled_ts")
    if timer is not None and polled is not None:
        remaining = max(0, math.ceil(float(timer) - max(0, now-polled)))
        mins, secs = divmod(remaining, 60)
        t.label(surface, 160, 136, "RESUMING IN", 18, hi, "right", 106, cache=True)
        t.label(surface, 168, 140, f"{mins:02d}:{secs:02d}", 36, col, max_w=111)
    else:
        t.label(surface, 160, 135, "DISABLED INDEFINITELY", 21, hi, "center", 241, cache=True)
    btn = resume_button_rect(screen_w, screen_h)
    t.cap(surface, btn.x, btn.y, 42, btn.h, mid)
    pygame.draw.polygon(surface, t.BLACK, [(65,162),(65,178),(78,170)])
    t.cap(surface, btn.x+45, btn.y, btn.w-45, btn.h, col, "right")
    t.label(surface, 180, 178, "RESUME BLOCKING", 23, t.BLACK, "center", 164, cache=True)
    text = f"TAP ELSEWHERE TO SILENCE FOR {config.RED_ALERT_SNOOZE_SEC:g} SEC"
    t.label(surface, 160, 208, text, 14, hi, "center", 245, cache=True)
