#!/usr/bin/env python3
"""Argon POD LCARS 3.0. Display directly on the RGB565 framebuffer.

The input loop runs at the configured FPS. Only a visible change triggers
a render. Background data collectors remain active while the panel sleeps.
Red indicates a Pi-hole timeout. Yellow indicates confirmed disabled blocking.
"""
import datetime
import glob
import os
import tempfile
import time
import threading
import traceback
from array import array
from queue import Empty, Queue

import config
import settings_store

# Must be set before pygame.init()
if not config.WINDOWED_DEV_MODE:
    # Use a headless SDL driver for event handling only. The app renders
    # directly to the POD framebuffer (/dev/fb0) below.
    os.environ.setdefault("SDL_VIDEODRIVER", "dummy")
    os.environ.setdefault("SDL_AUDIODRIVER", "dummy")
    os.environ.setdefault("SDL_TOUCH_MOUSE_EVENTS", "1")

try:
    from evdev import InputDevice, ecodes, list_devices
    HAVE_EVDEV = True
except Exception:  # pragma: no cover - optional dependency
    InputDevice = None
    ecodes = None
    list_devices = None
    HAVE_EVDEV = False

import pygame  # noqa: E402

import lcars_theme as t  # noqa: E402
from datahub import DataHub  # noqa: E402
from buttons import ButtonManager, EVT_ANY, EVT_PREV, EVT_NEXT, EVT_DIM, EVT_BRIGHT  # noqa: E402
from screens import (  # noqa: E402
    ops, engineering, tactical, comms, astrometrics, ships_log,
    red_alert, yellow_alert, settings as settings_screen,
)

SCREEN_DRAW = {
    "OPS": ops.draw,
    "ENGINEERING": engineering.draw,
    "TACTICAL": tactical.draw,
    "COMMS": comms.draw,
    "ASTROMETRICS": astrometrics.draw,
    "SHIP'S LOG": ships_log.draw,
}

BRIGHTNESS_ADJUST_STEP = 0.05
CYCLE_ADJUST_STEP = 5
CYCLE_MIN_SEC = 5
CLOCK_STEP_MIN = 15


def is_quiet_hours(now, start_min, end_min):
    """True if now (a datetime) falls in [start_min, end_min) measured
    in minutes-since-midnight, wrapping past midnight."""
    cur_min = now.hour * 60 + now.minute
    if start_min == end_min:
        return False
    if start_min < end_min:
        return start_min <= cur_min < end_min
    return cur_min >= start_min or cur_min < end_min


def format_clock(now, twelve_hour):
    """Header clock text -- 12-hour with AM/PM (no leading zero) or
    24-hour, per the Settings panel's TIME FORMAT toggle."""
    if twelve_hour:
        return now.strftime("%I:%M:%S %p").lstrip("0")
    return now.strftime("%H:%M:%S")


def to_logical_pos(pos):
    """Invert framebuffer rotation after the physical touch calibration."""
    angle = config.ROTATE_DEGREES % 360
    if not angle or config.WINDOWED_DEV_MODE:
        return pos
    w, h = config.SCREEN_W, config.SCREEN_H
    x, y = pos
    if angle == 180:
        return (w - 1 - x, h - 1 - y)
    # The rotated result is scaled to fit the fixed physical framebuffer.
    u, v = x * h // w, y * w // h
    if angle == 90:
        return (w - 1 - v, u)
    if angle == 270:
        return (v, h - 1 - u)
    return pos


class TouchInputManager:
    def __init__(self, width, height):
        self.width = width
        self.height = height
        self.events = Queue()
        self._stop = False
        self._device_path = None
        # Pressure floor for accepting a sample. This was 25, which
        # silently dropped light taps -- evtest on real hardware showed
        # legitimate taps landing as low as 43, leaving almost no margin.
        # A value this low only needs to reject genuine noise; the panel
        # reports 0 on release, so anything above a few counts is a real
        # finger.
        self._pressure_threshold = 8
        self._max_samples = 8

    def _find_device(self):
        if not HAVE_EVDEV:
            return None

        candidates = []
        for path in glob.glob('/dev/input/event*'):
            if path not in candidates:
                candidates.append(path)
        for path in glob.glob('/dev/input/by-path/*'):
            real = os.path.realpath(path)
            if real not in candidates:
                candidates.append(real)
        for path in list_devices() or []:
            if path not in candidates:
                candidates.append(path)

        for path in candidates:
            try:
                dev = InputDevice(path)
                name = (dev.name or '').lower()
                abs_caps = dev.capabilities().get(ecodes.EV_ABS, [])
                key_caps = dev.capabilities().get(ecodes.EV_KEY, [])
                dev.close()
                if (
                    ('touch' in name)
                    or ('ads7846' in name)
                    or (ecodes.BTN_TOUCH in key_caps)
                    or (ecodes.ABS_X in abs_caps and ecodes.ABS_Y in abs_caps)
                ):
                    return path
            except Exception:
                continue
        return None

    def start(self):
        threading.Thread(target=self._watch_loop, daemon=True).start()

    def stop(self):
        self._stop = True

    def _clamp(self, value, limit):
        return max(0, min(limit - 1, int(round(value))))

    def _transform(self, raw_x, raw_y):
        # Argon POD fixed calibration for the 270-degree-mounted touchscreen.
        # Based on the official installer: SwapAxes=1 and calibration values
        # 115 3700 3865 155.
        x_raw = raw_y
        y_raw = raw_x

        x = (x_raw - 115.0) / (3700.0 - 115.0) * (self.width - 1)
        y = (3865.0 - y_raw) / (3865.0 - 155.0) * (self.height - 1)

        return (
            self._clamp(x, self.width),
            self._clamp(y, self.height),
        )

    def _watch_loop(self):
        while not self._stop:
            if self._device_path is None:
                self._device_path = self._find_device()
                if self._device_path:
                    print(f"Touch device found: {self._device_path}", flush=True)
                else:
                    time.sleep(1)
                    continue

            try:
                self._poll_loop(self._device_path)
            except Exception:
                traceback.print_exc()
            self._device_path = None
            time.sleep(1)

    def _emit_samples(self, samples):
        if not samples:
            return
        xs = sorted(s[0] for s in samples)
        ys = sorted(s[1] for s in samples)
        mid = len(samples) // 2
        raw_x = xs[mid]
        raw_y = ys[mid]
        self.events.put(self._transform(raw_x, raw_y))

    def _poll_loop(self, device_path):
        dev = InputDevice(device_path)
        try:
            cur_x = 0
            cur_y = 0
            pressure = 0
            touching = False
            samples = []
            fallback = None

            for event in dev.read_loop():
                if self._stop:
                    break

                if event.type == ecodes.EV_ABS:
                    if event.code == ecodes.ABS_X:
                        cur_x = event.value
                    elif event.code == ecodes.ABS_Y:
                        cur_y = event.value
                    elif event.code == ecodes.ABS_PRESSURE:
                        pressure = event.value

                elif event.type == ecodes.EV_KEY and event.code in (ecodes.BTN_TOUCH, ecodes.BTN_LEFT):
                    touching = bool(event.value)
                    if touching:
                        samples = []
                        fallback = None
                    else:
                        if samples:
                            self._emit_samples(samples)
                        elif fallback is not None:
                            # No sample cleared the pressure filter, but the
                            # panel did report a real touch (BTN_TOUCH went
                            # 1 then 0). Emit the last known position rather
                            # than silently dropping the tap -- a slightly
                            # noisier coordinate beats no response at all,
                            # which is what made light taps feel ignored.
                            self._emit_samples([fallback])
                        samples = []
                        fallback = None

                elif event.type == ecodes.EV_SYN and event.code == ecodes.SYN_REPORT:
                    if touching:
                        fallback = (cur_x, cur_y)
                        if pressure >= self._pressure_threshold:
                            samples.append((cur_x, cur_y))
                            if len(samples) > self._max_samples:
                                samples.pop(0)
        finally:
            dev.close()

    def poll(self):
        out = []
        try:
            while True:
                out.append(self.events.get_nowait())
        except Empty:
            pass
        return out


class RGB565Encoder:
    """Reuse one packed surface, with a software fallback for odd strides."""

    MASKS = (0xF800, 0x07E0, 0x001F, 0)
    FORMAT_ERRORS = (pygame.error, AttributeError, TypeError, ValueError, BufferError,
                     NotImplementedError)

    def __init__(self, width, height):
        self.size = width, height
        self._surface = None
        self._pixels = None
        try:
            surface = pygame.Surface(self.size, 0, 16, self.MASKS)
            if surface.get_pitch() == width * 2 and surface.get_masks() == self.MASKS:
                self._surface = surface
        except self.FORMAT_ERRORS:
            pass

    def encode(self, source):
        """Return a byte view. Release it before the next frame is converted."""
        if source.get_size() != self.size:
            source = pygame.transform.scale(source, self.size)
        if self._surface is not None:
            try:
                self._surface.blit(source, (0, 0))
                return memoryview(self._surface.get_buffer()).cast("B")
            except self.FORMAT_ERRORS:
                self._surface = None

        if self._pixels is None:
            self._pixels = array("H", [0]) * (self.size[0] * self.size[1])
        raw = pygame.image.tostring(source, "RGB")
        for pixel, offset in enumerate(range(0, len(raw), 3)):
            self._pixels[pixel] = ((raw[offset] >> 3) << 11
                                   | (raw[offset+1] >> 2) << 5
                                   | (raw[offset+2] >> 3))
        return memoryview(self._pixels).cast("B")


class FramebufferWriter:
    def __init__(self, device, width, height):
        self.encoder = RGB565Encoder(width, height)
        self._fh = open(device, "r+b", buffering=0)

    def present(self, surface):
        with self.encoder.encode(surface) as pixels:
            self._fh.seek(0)
            offset = 0
            while offset < len(pixels):
                sent = self._fh.write(pixels[offset:])
                if not sent:
                    raise OSError("Incomplete framebuffer write")
                offset += sent

    def close(self):
        self._fh.close()


def mark_ready():
    """Publish only after the first complete frame reaches the device."""
    if os.geteuid() != 0:
        return
    with tempfile.NamedTemporaryFile(mode="w", encoding="ascii", prefix=".argon-lcars-",
                                     dir="/run", delete=False) as f:
        f.write(f"{os.getpid()}\n")
    os.replace(f.name, "/run/argon-lcars-ready")


def health_alert(state, now, started):
    """Use a monotonic clock so boot-time NTP corrections cannot cause alerts."""
    seen = state.get("pihole_last_seen")
    if now - (seen if seen is not None else started) >= config.NETWORK_TIMEOUT_SEC:
        return "red"
    if config.RED_ALERT_ON_BLOCKING_DISABLED and state.get("pihole_blocking") is False:
        return "yellow"
    return None


# Snapshot members are replaced, never modified in place by the data workers.
VISIBLE_FIELDS = {
    "OPS": ("system",),
    "ENGINEERING": ("pihole_summary", "pihole_blocking", "pihole_gravity_last_update",
                    "pihole_history"),
    "TACTICAL": ("pihole_blocking", "pihole_latency_ms", "pihole_upstream_dns",
                 "pihole_top_blocked", "pihole_top_allowed", "pihole_top_client"),
    "COMMS": ("pihole_recent_queries",),
    "ASTROMETRICS": ("weather", "moon", "iss"),
    "SHIP'S LOG": ("pihole_versions",),
    "yellow": ("pihole_blocking_timer_sec", "pihole_blocking_timer_polled_ts"),
}


def render_key(view, wall, brightness, state, settings):
    if view == "quiet":
        return ("quiet",)
    if view == "red":
        return (view, brightness, int(wall * config.RED_ALERT_FLASH_HZ) % 2)
    if view == "SETTINGS":
        fields = tuple(settings.items())
    else:
        fields = tuple(state.get(key) for key in VISIBLE_FIELDS[view])
        if view == "SHIP'S LOG":
            # The CPU and network counters change frequently, but are hidden here.
            system = state.get("system") or {}
            fields += tuple(system.get(k) for k in ("boot_time", "hostname", "pi_model", "uptime"))
    return (view, brightness, int(wall), settings["time_format_12h"], fields)


def adjust_setting(settings, row, direction):
    if row in (0, 1):
        key = ("quiet_hours_start_min", "quiet_hours_end_min")[row]
        settings[key] = (settings[key] + direction * CLOCK_STEP_MIN) % 1440
    elif row == 2:
        new_value = settings["brightness_default"] + direction * BRIGHTNESS_ADJUST_STEP
        settings["brightness_default"] = round(max(
            config.BRIGHTNESS_MIN, min(config.BRIGHTNESS_MAX, new_value)), 2)
    elif row == 3:
        settings["carousel_interval_sec"] = max(
            CYCLE_MIN_SEC, settings["carousel_interval_sec"] + direction * CYCLE_ADJUST_STEP)
    elif row == 4:
        settings["time_format_12h"] = not settings["time_format_12h"]


def display_loop(surface, fb, hub, buttons, touch):
    width, height = surface.get_size()
    settings = settings_store.load()
    content = t.content_rect_for(width, height)
    nav = t.nav_button_rects(width, height)
    tactical_btn = tactical.action_button_rect(content)
    log_btn = ships_log.settings_button_rect(content)

    clock = pygame.time.Clock()
    started = last_advance = time.monotonic()
    screen_index = 0
    settings_open = False
    brightness = settings["brightness_default"]
    overlay = overlay_brightness = None
    awake_until = 0.0
    muted_alert = None
    muted_until = 0.0
    view = None
    last_key = None
    state = {}
    version = None
    first_frame = True

    def handle_touch(pos, now):
        # Act only on the view that was actually displayed before this tap.
        nonlocal screen_index, settings_open, brightness, muted_alert, muted_until
        if view in ("red", "yellow"):
            if view == "yellow" and yellow_alert.resume_button_rect(width, height).collidepoint(pos):
                hub.enable_blocking_async()
            muted_alert, muted_until = view, now + config.RED_ALERT_SNOOZE_SEC
            return

        for name, rect in nav:
            if rect.collidepoint(pos):
                screen_index = t.SCREENS.index(name)
                settings_open = False
                return

        if view == "SETTINGS":
            hit = settings_screen.hit_test(content, pos)
            if hit == "back":
                settings_open = False
            elif hit is not None:
                row, direction = hit
                new_values = settings.copy()
                adjust_setting(new_values, row, direction)
                if settings_store.save(new_values) is not False:
                    settings.update(new_values)
                    if row == 2:
                        brightness = settings["brightness_default"]
        elif view == "TACTICAL" and tactical_btn.collidepoint(pos):
            if state.get("pihole_blocking") is True:
                hub.disable_blocking_async(config.TACTICAL_DISABLE_SECONDS)
        elif view == "SHIP'S LOG" and log_btn.collidepoint(pos):
            settings_open = True

    while True:
        now = time.monotonic()
        wall = time.time()
        moment = datetime.datetime.fromtimestamp(wall)
        scheduled = config.QUIET_HOURS_ENABLED and is_quiet_hours(
            moment, settings["quiet_hours_start_min"], settings["quiet_hours_end_min"])
        blanked = scheduled and now >= awake_until
        touch_pos = None
        for event in pygame.event.get():
            if event.type == pygame.QUIT:
                return
            if event.type == pygame.KEYDOWN:
                if event.key == pygame.K_ESCAPE:
                    return
                buttons.feed_key(event.key)
            elif event.type == pygame.MOUSEBUTTONDOWN and config.TOUCH_ENABLED:
                if config.WINDOWED_DEV_MODE or not HAVE_EVDEV:
                    touch_pos = event.pos
        taps = touch.poll() if config.TOUCH_ENABLED and not config.WINDOWED_DEV_MODE else []
        if taps:
            # Coalesce a burst rather than activating a control on the next screen.
            touch_pos = taps[0]
        presses = buttons.poll()
        if touch_pos is not None or presses:
            last_advance = now
            if scheduled:
                awake_until = now + config.QUIET_HOURS_WAKE_PEEK_SEC
            if not blanked and view != "quiet":
                if touch_pos is not None:
                    handle_touch(to_logical_pos(touch_pos), now)
                for evt in presses:
                    if evt == EVT_ANY and view in ("red", "yellow"):
                        muted_alert, muted_until = view, now + config.RED_ALERT_SNOOZE_SEC
                    elif evt in (EVT_PREV, EVT_NEXT):
                        delta = 1 if evt == EVT_NEXT else -1
                        screen_index = (screen_index + delta) % len(t.SCREENS)
                        settings_open = False
                    elif evt == EVT_DIM:
                        brightness = max(config.BRIGHTNESS_MIN, brightness - config.BRIGHTNESS_STEP)
                    elif evt == EVT_BRIGHT:
                        brightness = min(config.BRIGHTNESS_MAX, brightness + config.BRIGHTNESS_STEP)
                if settings_open:
                    # A sleep time change may place us inside quiet hours immediately.
                    awake_until = now + config.QUIET_HOURS_WAKE_PEEK_SEC
        elif (config.CAROUSEL_ENABLED and not settings_open
              and now - last_advance >= settings["carousel_interval_sec"]):
            screen_index = (screen_index + 1) % len(t.SCREENS)
            last_advance = now

        if scheduled and now >= awake_until:
            view = "quiet"
        else:
            if view == "quiet":
                brightness = settings["brightness_default"]
                last_advance = now
            version, fresh = hub.snapshot_since(version)
            if fresh is not None:
                state = fresh
            alert = health_alert(state, now, started)
            if alert != muted_alert or now >= muted_until:
                muted_alert = None
            if alert and alert != muted_alert:
                view = alert
            else:
                view = "SETTINGS" if settings_open else t.SCREENS[screen_index]

        key = render_key(view, wall, brightness, state, settings)
        if key != last_key:
            if view == "quiet":
                surface.fill(t.BLACK)
            else:
                state["time_format_12h"] = settings["time_format_12h"]
                if view == "red":
                    red_alert.draw(surface, width, height, state)
                elif view == "yellow":
                    yellow_alert.draw(surface, width, height, state)
                else:
                    clock_str = format_clock(moment, settings["time_format_12h"])
                    area, _ = t.draw_frame(surface, width, height, view, clock_str, alert=False)
                    if view == "SETTINGS":
                        settings_screen.draw(surface, area, settings)
                    else:
                        SCREEN_DRAW[view](surface, area, state)
                if brightness < 1.0:
                    if overlay is None:
                        overlay = pygame.Surface((width, height), pygame.SRCALPHA)
                    if brightness != overlay_brightness:
                        overlay.fill((0, 0, 0, int((1 - brightness) * 255)))
                        overlay_brightness = brightness
                    surface.blit(overlay, (0, 0))
            if fb is None:
                pygame.display.flip()
            else:
                output = surface
                if config.ROTATE_DEGREES:
                    output = pygame.transform.rotate(surface, config.ROTATE_DEGREES)
                fb.present(output)
                if first_frame:
                    mark_ready()
                    first_frame = False
            last_key = key
        clock.tick(config.FPS)


def main():
    if (config.SCREEN_W, config.SCREEN_H) != (320, 240):
        raise ValueError("NCC-1018 requires the 320 x 240 Argon POD display")
    pygame.init()
    t.Fonts.init()
    fb = None
    touch = TouchInputManager(config.SCREEN_W, config.SCREEN_H)
    hub = DataHub()
    buttons = ButtonManager()
    try:
        if config.WINDOWED_DEV_MODE:
            surface = pygame.display.set_mode((config.SCREEN_W, config.SCREEN_H))
            pygame.display.set_caption("Argon POD LCARS / NCC-1018")
        else:
            pygame.display.set_mode((1, 1))
            surface = pygame.Surface((config.SCREEN_W, config.SCREEN_H))
            fb = FramebufferWriter(config.FRAMEBUFFER, config.SCREEN_W, config.SCREEN_H)
            if config.TOUCH_ENABLED:
                touch.start()
        hub.start()
        buttons.start()
        display_loop(surface, fb, hub, buttons, touch)
    finally:
        hub.stop()
        buttons.stop()
        touch.stop()
        if fb is not None:
            fb.close()
        pygame.quit()


if __name__ == "__main__":
    main()
