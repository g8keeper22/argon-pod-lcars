"""Offline runtime checks. Run in the release folder with
/usr/bin/python3 -B -m unittest tests.test_runtime

No display device, GPIO, DNS or real HTTP operations are used.
"""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import datetime
import io
import struct
import threading
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from tests.fixture import install_config

install_config()
import main
from data import pihole
from datahub import DataHub


def response(code, data):
    return NS(status_code=code, json=lambda: data)


def auth(sid):
    return response(200, {"session": {"valid": True, "sid": sid, "validity": 1200}})


class ClientTest(unittest.TestCase):
    def setUp(self):
        self.client = pihole.PiHoleClient()
        self.http = self.enterContext(patch.object(pihole, "requests"))
        self.http.RequestException = OSError

    def test_five_workers_share_one_login_and_one_renewal(self):
        # Synchronize all 401 responses so all workers reject the first SID.
        rejected = threading.Barrier(5, timeout=5)
        self.http.post.side_effect = [auth("first"), auth("second")]

        def get(url, **kwargs):
            self.assertNotIn("sid", (kwargs.get("params") or {}))
            sid = kwargs["headers"]["X-FTL-SID"]
            if sid == "first":
                rejected.wait()
                return response(401, {})
            self.assertEqual(sid, "second")
            return response(200, {"queries": {"total": 7}})

        self.http.get.side_effect = get
        with ThreadPoolExecutor(max_workers=5) as pool:
            results = list(pool.map(lambda _: self.client.summary(), range(5)))
        self.assertEqual([r["total"] for r in results], [7] * 5)
        self.assertEqual(self.http.post.call_count, 2)
        self.assertEqual(self.http.get.call_count, 10)

    def test_unavailable_login_backoff_and_recovery(self):
        self.http.post.side_effect = [OSError, auth("retry")]
        self.http.get.return_value = response(200, {"blocking": "enabled"})
        with patch.object(pihole, "time") as clock:
            clock.monotonic.return_value = 100
            for _ in range(5):
                self.assertEqual(self.client.blocking_status(), (None, None))
            self.assertEqual(self.http.post.call_count, 1)
            clock.monotonic.return_value = 102
            self.assertEqual(self.client.blocking_status(), (True, None))

    def test_post_renews_on_401_but_never_retries_ambiguous_result(self):
        self.http.post.side_effect = [
            auth("first"), response(401, {}), auth("second"), response(204, {}), OSError,
        ]
        self.assertTrue(self.client.set_blocking(False, timer=300))
        self.assertEqual(self.http.post.call_args.kwargs["json"], {"blocking": False, "timer": 300})
        self.assertFalse(self.client.set_blocking(True))
        self.assertEqual(self.http.post.call_count, 5)

    def test_unknown_timer_and_server_outage(self):
        self.http.post.return_value = auth("valid")
        self.http.get.side_effect = [OSError] * 500 + [
            response(200, {"blocking": False, "timer": "nan"}),
            response(200, {"blocking": "disabled", "timer": "18.2"}),
            response(200, {"blocking": True, "timer": 100}),
        ]
        for _ in range(500):
            self.assertEqual(self.client.blocking_status(), (None, None))
        self.assertEqual(self.client.blocking_status(), (False, None))
        self.assertEqual(self.client.blocking_status(), (False, 18.2))
        self.assertEqual(self.client.blocking_status(), (True, None))
        self.http.post.assert_called_once()


class FrameTest(unittest.TestCase):
    def test_native_and_software_match(self):
        encoder = main.RGB565Encoder(320, 240)
        source = main.pygame.Surface((320, 240))
        colors = [(0, 0, 0), (42, 147, 241), (255, 255, 255), (255, 0, 0),
                  (0, 0, 255), (0, 255, 0), (9, 5, 8)]
        self.assertIsNotNone(encoder._surface)
        for use_native in (True, False):
            if not use_native:
                encoder._surface = None
            for r, g, b in colors:
                source.fill((r, g, b))
                value = ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)
                with encoder.encode(source) as packed:
                    self.assertEqual(packed.tobytes(), struct.pack("=H", value) * (320 * 240))
            self.assertEqual(encoder._surface is not None, use_native)

    def test_short_writes(self):
        class ShortFile(io.BytesIO):
            def write(self, data):
                return super().write(data[:3])

        stream = ShortFile()
        writer = main.FramebufferWriter.__new__(main.FramebufferWriter)
        writer._fh = stream
        writer.encoder = NS(encode=lambda s: memoryview(s))
        writer.present(b"first___")
        writer.present(b"second__")
        self.assertEqual(stream.getvalue(), b"second__")
        with patch.object(stream, "write", return_value=0):
            with self.assertRaises(OSError):
                writer.present(b"no space")

    def test_snapshot_is_stable(self):
        hub = DataHub()
        v1, one = hub.snapshot_since(None)
        self.assertEqual(hub.snapshot_since(v1), (v1, None))
        hub._update({"pihole_blocking": True, "pihole_last_seen": 10})
        v2, two = hub.snapshot_since(v1)
        self.assertNotEqual(v1, v2)
        self.assertIsNone(one["pihole_blocking"])
        self.assertTrue(two["pihole_blocking"])
        self.assertEqual(two["pihole_last_seen"], 10)

    def test_hidden_updates_do_not_redraw(self):
        for view, keys in main.VISIBLE_FIELDS.items():
            def key(state):
                return main.render_key(view, 1, 1, state, {"time_format_12h": False})
            self.assertEqual(key({}), key({"pihole_last_seen": 12}))
            if view == "SHIP'S LOG":
                self.assertEqual(key({}), key({"system": {"cpu_pct": 85}}))
                self.assertNotEqual(key({}), key({"system": {"uptime": "1h 30m"}}))
            for field in keys:
                self.assertNotEqual(key({}), key({field: "new data"}))
        self.assertEqual(main.render_key("quiet", 0, .8, {}, {}),
                         main.render_key("quiet", 12, 1, {"system": True}, {"other": True}))


class DisplayTest(unittest.TestCase):
    """Run the production display loop with a deterministic clock and input."""
    def replay(self, seconds, taps=None, buttons=None, hour=12, blocking=True,
               first_contact=0, updates=None):
        taps, buttons, updates = taps or {}, buttons or {}, updates or {}
        epoch = datetime.datetime(2026, 1, 2, hour).timestamp()
        fps = 60
        ticks = 0
        settings = dict(quiet_hours_start_min=23*60, quiet_hours_end_min=6*60,
                        brightness_default=1.0, carousel_interval_sec=40, time_format_12h=True)
        frames, writes = [], []
        shown = None
        hub = DataHub()
        hub.disable_blocking_async = Mock()
        hub.enable_blocking_async = Mock()
        hub._set("pihole_blocking", None)

        def elapsed():
            return ticks / fps

        def tick(rate):
            nonlocal ticks
            self.assertEqual(rate, fps)
            ticks += 1
            if ticks % (3*fps) == 0:
                hub._set("system", {"voltage": ticks})
            if elapsed() >= first_contact and ticks % (5*fps) == 0:
                hub._update({"pihole_blocking": blocking, "pihole_last_seen": elapsed()})
            if ticks in updates:
                hub._update(updates[ticks])

        if not first_contact:
            hub._update({"pihole_blocking": blocking, "pihole_last_seen": 0})

        def draw(name):
            nonlocal shown
            shown = name
            return main.t.content_rect_for(320, 240), None

        def events():
            return [NS(type=main.pygame.QUIT)] if ticks >= seconds * fps else []

        surface = NS(get_size=lambda: (320, 240), fill=lambda _: draw("quiet"),
                     blit=lambda *_: None)
        display = NS(present=lambda _: frames.append((ticks, shown)))
        touch = NS(poll=lambda: [taps[ticks]] if ticks in taps else [])
        gpio = NS(poll=lambda: buttons.get(ticks, []))

        with ExitStack() as stack:
            def replace(owner, key, value):
                return stack.enter_context(patch.object(owner, key, value))
            replace(main, "time", NS(monotonic=elapsed, time=lambda: epoch+elapsed()))
            replace(main.pygame.time, "Clock", lambda: NS(tick=tick))
            replace(main.pygame.event, "get", events)
            replace(main.t, "draw_frame", lambda s, w, h, view, *a, **kw: draw(view))
            replace(main, "SCREEN_DRAW", dict.fromkeys(main.t.SCREENS, lambda *a: None))
            replace(main.red_alert, "draw", lambda *a: draw("red"))
            replace(main.yellow_alert, "draw", lambda *a: draw("yellow"))
            replace(main.settings_screen, "draw", lambda *a: None)
            replace(main.settings_store, "load", lambda: settings)
            replace(main.settings_store, "save", lambda obj: writes.append(obj.copy()))
            ready = replace(main, "mark_ready", Mock())
            main.display_loop(surface, display, hub, gpio, touch)
            ready.assert_called_once()
        return frames, writes, hub

    def test_blank_once_and_peek(self):
        self.assertEqual(self.replay(60, hour=23)[0], [(0, "quiet")])
        for inp in ({"taps": {60: (10, 201)}},
                    {"buttons": {60: [main.EVT_ANY, main.EVT_NEXT]}}):
            frames, _, _ = self.replay(24, hour=23, **inp)
            self.assertEqual(frames[1], (60, "OPS"))
            self.assertEqual(frames[-1], (21*60, "quiet"))

    def test_grace_and_real_red_alert(self):
        frames, _, _ = self.replay(35, first_contact=10)
        self.assertFalse(any(name == "red" for _, name in frames))
        frames, _, _ = self.replay(40, first_contact=35)
        self.assertEqual(next(t for t, name in frames if name == "red"), 30*60)
        self.assertEqual(dict(frames)[35*60], "OPS")

    def test_tactical_guard_and_automatic_pause(self):
        taps = {2: (20, 111), 3: (241, 100), 4: (266, 90)}
        _, _, hub = self.replay(2, taps=taps)
        hub.disable_blocking_async.assert_called_once_with(300)
        _, _, hub = self.replay(2, taps=taps, blocking=None)
        hub.disable_blocking_async.assert_not_called()
        frames, _, hub = self.replay(2, taps={1: (110, 160)}, blocking=False)
        self.assertEqual(frames[:2], [(0, "yellow"), (1, "OPS")])
        hub.enable_blocking_async.assert_called_once()

    def test_navigation_cycle_time_touch_and_back(self):
        taps = {1: (20, 210), 2: (281, 163), 3: (283, 127), 4: (87, 127), 5: (120, 193)}
        frames, writes, _ = self.replay(2, taps=taps)
        self.assertEqual([w["carousel_interval_sec"] for w in writes], [45, 40])
        self.assertTrue(all(w["brightness_default"] == 1 for w in writes))
        self.assertEqual(dict(frames)[5], "SHIP'S LOG")

    def test_buttons_and_carousel(self):
        btns = {1: [main.EVT_ANY, main.EVT_PREV], 2: [main.EVT_ANY, main.EVT_NEXT],
                3: [main.EVT_ANY, main.EVT_DIM], 4: [main.EVT_ANY, main.EVT_BRIGHT]}
        frames, _, _ = self.replay(41, buttons=btns)
        self.assertEqual(frames[:5], [(0, "OPS"), (1, "SHIP'S LOG"), (2, "OPS"),
                                      (3, "OPS"), (4, "OPS")])
        self.assertEqual(frames[-1][1], "ENGINEERING")


if __name__ == "__main__":
    unittest.main()
