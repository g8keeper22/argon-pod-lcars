"""Offline rendering and input checks run against the staged deployment.

No background services, framebuffer access, GPIO setup, credentials, network
requests, or preference writes are used. Only run from a staged or installed
3.0 directory with the migrated config, or from the offline test harness.
"""
import datetime as dt
import os
import struct
import time

os.environ["SDL_VIDEODRIVER"] = "dummy"
os.environ["SDL_AUDIODRIVER"] = "dummy"
os.environ["PYGAME_HIDE_SUPPORT_PROMPT"] = "1"

import pygame
import config
import lcars_theme as theme
import main
import settings_store
from screens import settings, red_alert, yellow_alert, tactical, ships_log


def require(value, message):
    if not value:
        raise RuntimeError(message)


def sample():
    """Artificial readings exercise long field widths and the full startup path."""
    now = time.time()
    return {
        "system": dict(cpu_pct=100., ram_pct=54.1, ram_total=415 * 2**20, ram_available=197 * 2**20,
                       disk_used=7050000000, disk_total=29000000000, disk_pct=26.7,
                       temp_c=45, temp_f=113, uptime="10d 12h 59m", proc_count=111,
                       cpu_count=4, load_avg=(1.32, 1.22, 1.28),
                       network=dict(up_mbps=0.3, down_mbps=12.4),
                       boot_time=dt.datetime.now(), hostname="Bridge", pi_model="Raspberry Pi Zero 2 W"),
        "pihole_blocking": True,
        "pihole_summary": dict(total=156124, blocked=9872, percent_blocked=6.32,
                               domains_blocked=1356432, clients_active=21, clients_total=35),
        "pihole_gravity_last_update": now-3660,
        "pihole_history": [dict(total=i, blocked=i//5) for i in range(144)],
        "pihole_top_client": "Test workstation", "pihole_top_blocked": "example.test",
        "pihole_top_allowed": "example.org", "pihole_upstream_dns": "1.1.1.1",
        "pihole_latency_ms": 12.7,
        "pihole_recent_queries": [dict(time=now-i, domain="long.subdomain.example.test",
                                        client="Test workstation", blocked=i%3==0) for i in range(10)],
        "pihole_versions": dict(core="v6.3", ftl="v6.4", web="v6.3", ftl_update=True),
        "weather": dict(code=71, units="imperial", temp=30, temp_high=36, temp_low=24, wind=8,
                        humidity=78, condition="Light snow", sunrise="2026-12-26T07:16",
                        sunset="2026-12-26T16:34"),
        "moon": dict(illumination_pct=80, waxing=False, name="Waning Gibbous",
                     days_to_full=26, days_to_new=12),
        "iss": dict(start_local=dt.datetime.now(), duration_sec=300, max_elevation=62),
    }


def check_input():
    area = theme.content_rect_for(320, 240)
    for i in range(len(settings.ROW_LABELS)):
        for get, sign in [(settings.minus_button_rect, -1), (settings.plus_button_rect, 1)]:
            b = get(area, i)
            for y in range(b.y, b.bottom):
                for x in range(b.x, b.right):
                    if settings.hit_test(area, (x, y)) != (i, sign):
                        raise RuntimeError("A Settings button changes the wrong row")
    require(settings.hit_test(area, settings.back_button_rect(area).center) == "back", "Back button")
    nav = theme.nav_button_rects(320, 240)
    require([n for n, _ in nav] == list(main.SCREEN_DRAW), "Navigation mismatch")
    for _, b in nav:
        require(sum(other.collidepoint(b.center) for _, other in nav) == 1, "Overlapping tabs")
        require(not any(r.collidepoint(b.center) for r in (ships_log.settings_button_rect(area),
                    tactical.action_button_rect(area))), "Navigation target intersects a control")


def checkpoint(step):
    print("LCARS_CHECK " + step, flush=True)


def run():
    checkpoint("display and configuration")
    require(config.APP_VERSION == "3.0", "Expected migrated 3.0 configuration")
    require((config.SCREEN_W, config.SCREEN_H) == (320, 240), "Expected 320 x 240")
    require(not config.WINDOWED_DEV_MODE, "Expected framebuffer mode")
    require(config.ROTATE_DEGREES % 90 == 0, "Unexpected display rotation")
    require(config.FPS > 0 and config.NETWORK_TIMEOUT_SEC > 0, "Check clock configuration")
    require(config.TACTICAL_DISABLE_SECONDS > 0, "Expected timed pause")
    checkpoint("saved display settings")
    prefs = settings_store.load(strict=True)
    checkpoint("Pygame initialization")
    pygame.init()
    try:
        pygame.display.set_mode((1, 1))
        checkpoint("bundled fonts")
        theme.Fonts.init()
        checkpoint("touch targets")
        check_input()
        checkpoint("RGB565 conversion")
        screen = pygame.Surface((320, 240))
        packer = main.RGB565Encoder(320, 240)
        # Validate mask order, endian and all 153,600 bytes before touching the service.
        for rgb in ((255, 0, 0), (0, 255, 0), (0, 0, 255), (73, 149, 217)):
            screen.fill(rgb)
            r, g, b = rgb
            v = ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)
            require(bytes(packer.encode(screen)) == struct.pack("=H", v) * (320*240), "RGB565 mismatch")
        require(packer._surface is not None, "Native RGB565 unavailable")
        checkpoint("screens and alerts")
        for state in ({}, sample()):
            for twelve in (True, False):
                state["time_format_12h"] = twelve
                clock = "12:59:59 PM" if twelve else "23:59:59"
                for view, draw in main.SCREEN_DRAW.items():
                    area, _ = theme.draw_frame(screen, 320, 240, view, clock)
                    draw(screen, area, state)
                    require(len(bytes(packer.encode(screen))) == 153600, "Frame size mismatch")
                area, _ = theme.draw_frame(screen, 320, 240, "SETTINGS", clock)
                settings.draw(screen, area, dict(prefs, time_format_12h=twelve))
        area, _ = theme.draw_frame(screen, 320, 240, "TACTICAL", "12:00:00 AM")
        tactical.draw(screen, area, {"pihole_blocking": False})
        red_alert.draw(screen, 320, 240, {})
        yellow_alert.draw(screen, 320, 240, {})
        yellow_alert.draw(screen, 320, 240, dict(pihole_blocking_timer_sec=222,
                                                 pihole_blocking_timer_polled_ts=time.time()))
    finally:
        pygame.quit()
    print("LCARS 3.0 offscreen checks passed.")


if __name__ == "__main__":
    run()
