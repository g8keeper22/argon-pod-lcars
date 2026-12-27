"""No Pi-hole contact past the configured grace period."""
import time
import pygame
import config
import lcars_theme as t


def draw(surface, screen_w, screen_h, hub_state):
    col, mid, shade, hi = (255,62,68), (194,28,38), (125,22,35), (255,141,134)
    pulse = int(time.time() * config.RED_ALERT_FLASH_HZ) % 2 == 0
    t.alert_frame(surface, col, mid, shade, hi, pulse)
    for x, side in ((47, "left"), (224, "right")):
        t.cap(surface, x, 39, 49, 6, mid, side)
    t.label(surface, 160, 47, "PI-HOLE STATUS", 16, hi, "center", 118, cache=True)
    t.label(surface, 160, 108, "RED ALERT", 66, col, "center", 250, cache=True)
    t.label(surface, 160, 137, "PI-HOLE UNRESPONSIVE", 25, t.BRIGHT, "center", 248, cache=True)
    t.cap(surface, 47, 155, 45, 5, mid)
    pygame.draw.rect(surface, col, (95,155,130,5))
    t.cap(surface, 228, 155, 45, 5, mid, "right")
    text = f"TAP TO SILENCE FOR {config.RED_ALERT_SNOOZE_SEC:g} SEC"
    t.label(surface, 160, 191, text, 18, hi, "center", 236, cache=True)
