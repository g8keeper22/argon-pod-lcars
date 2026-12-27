"""Verify POD discovery with temporary sysfs trees and synthetic Linux ioctls."""
import contextlib
import io
import os
from pathlib import Path
import stat
import struct
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import hardware as hw


class PodTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.lcd = self.root / "sys/bus/spi/devices/spi0.0"
        self.panel = self.lcd.with_name("spi0.1")
        self.dt = self.panel / "of_node"
        self.dt.mkdir(parents=True)
        self.lcd.mkdir(parents=True)
        self.put("compatible", b"ti,ads7846\0")
        self.put("pendown-gpio", struct.pack(">III", 9, 17, 1))
        self.put("interrupts", struct.pack(">II", 17, 2))
        self.put("ti,pressure-max", struct.pack(">H", 1500))
        self.put("ti,x-plate-ohms", struct.pack(">H", 60))
        self.input = self.panel / "input/input3"
        self.input.mkdir(parents=True)
        (self.input / "name").write_text("ADS7846 Touchscreen\n")
        self.devs = {}
        self.event = self.device("event3", self.input, 13, 67)
        self.fb = self.device("fb1", self.lcd, 29, 1)
        self.var = [320, 240, 320, 240, 0, 0, 16, 0, 11, 5, 0, 5, 6, 0, 0, 5, 0] + [0]*23
        self.fixed = [153600, 0, 0, 2, 640]
        self.pressure = 1500
        self.real_stat = os.fstat
        self.patches = contextlib.ExitStack()
        self.addCleanup(self.patches.close)
        self.patches.enter_context(patch.object(hw.os, "fstat", self.fake_stat))
        self.patches.enter_context(patch.object(hw.fcntl, "ioctl", self.fake_ioctl))

    def put(self, prop, value):
        (self.dt / prop).write_bytes(value)

    def device(self, name, target, major, minor):
        isfb = name.startswith("fb")
        node = self.root / "sys/class" / ("graphics" if isfb else "input") / name
        node.mkdir(parents=True)
        (node / "device").symlink_to(target, target_is_directory=True)
        (node / "dev").write_text(f"{major}:{minor}\n")
        device = self.root / ("dev" if isfb else "dev/input") / name
        device.parent.mkdir(parents=True, exist_ok=True)
        device.touch()
        self.devs[device.stat().st_ino] = os.makedev(major, minor)
        return node

    def fake_stat(self, fd):
        s = self.real_stat(fd)
        if s.st_ino in self.devs:
            return SimpleNamespace(st_mode=stat.S_IFCHR, st_rdev=self.devs[s.st_ino])
        return s

    def fake_ioctl(self, fd, cmd, buf, mutable):
        self.assertTrue(mutable)
        self.assertEqual(hw.fcntl.fcntl(fd, hw.fcntl.F_GETFL) & os.O_ACCMODE, os.O_RDONLY)
        expected = 13 if cmd == 0x80184558 else 29
        self.assertEqual(os.major(self.fake_stat(fd).st_rdev), expected)
        if cmd == 0x4600:
            self.assertEqual(len(buf), 160)
            struct.pack_into("=40I", buf, 0, *self.var)
        elif cmd == 0x4602:
            longsize = struct.calcsize("@L")
            self.assertEqual(len(buf), 80 if longsize == 8 else 68)
            struct.pack_into("=4I", buf, 16 + longsize, *self.fixed[:4])
            struct.pack_into("=I", buf, 40 + longsize, self.fixed[4])
        elif cmd == 0x80184558:
            self.assertEqual(len(buf), 24)
            struct.pack_into("=6i", buf, 0, 0, 0, self.pressure, 0, 0, 0)
        else:
            self.fail(f"Unexpected ioctl {cmd:#x}")

    def test_discovery(self):
        # An unrelated active HDMI fb0 must never be selected.
        hdmi = self.root / "sys/devices/hdmi"
        hdmi.mkdir(parents=True)
        self.device("fb0", hdmi, 29, 0)
        self.assertEqual(hw.verify(self.root), "/dev/fb1")
        (self.dt / "pendown-gpio").rename(self.dt / "pendown-gpios")
        self.put("ti,x-plate-ohms", struct.pack(">I", 60))
        self.assertEqual(hw.verify(self.root), "/dev/fb1")
        self.device("fb12", self.lcd, 29, 12)
        with self.assertRaisesRegex(hw.HardwareError, "Multiple"):
            hw.verify(self.root)

    def test_device_minor(self):
        (self.fb / "dev").write_text("29:0")
        with self.assertRaisesRegex(hw.HardwareError, "does not match"):
            hw.verify(self.root)

    def test_missing_panel(self):
        (self.event / "device").unlink()
        with self.assertRaisesRegex(hw.HardwareError, "input device"):
            hw.verify(self.root)

    def test_other_panel_and_event(self):
        self.device("event4", self.input, 13, 68)
        with self.assertRaisesRegex(hw.HardwareError, "single ADS7846"):
            hw.verify(self.root)
        self.put("compatible", b"other\0")
        with self.assertRaisesRegex(hw.HardwareError, "not the ADS"):
            hw.verify(self.root)

    def test_offsets_and_format(self):
        for values, change in ((self.var, {0:240, 1:320, 2:340, 3:100, 4:16, 5:240, 6:32, 7:1,
                                           8:0, 9:6, 10:1, 11:6, 12:5, 14:11, 18:1, 20:2}),
                               (self.fixed, {0:153599, 1:1, 3:3, 4:656})):
            for index, bad in change.items():
                old = values[index]
                with self.subTest(index=index, bad=bad):
                    values[index] = bad
                    with self.assertRaises(hw.HardwareError):
                        hw.verify(self.root)
                values[index] = old

    def test_fbtft_nonstd_marker(self):
        self.var[20] = 1
        self.assertEqual(hw.verify(self.root), "/dev/fb1")
        self.var[8] = 0
        with self.assertRaisesRegex(hw.HardwareError, "RGB565"):
            hw.verify(self.root)

    def test_dt_and_evdev_limits(self):
        for key, bad in (("pendown-gpio", struct.pack(">III", 9, 17, 0)),
                         ("pendown-gpio", struct.pack(">III", 9, 25, 1)),
                         ("interrupts", struct.pack(">II", 17, 1)),
                         ("ti,pressure-max", b"\x00\xff"), ("ti,x-plate-ohms", b"\x00\x3d")):
            old = (self.dt / key).read_bytes()
            with self.subTest(key=key):
                self.put(key, bad)
                with self.assertRaises(hw.HardwareError):
                    hw.verify(self.root)
            self.put(key, old)
        self.pressure = 255
        with self.assertRaisesRegex(hw.HardwareError, "live ADS7846"):
            hw.verify(self.root)
        self.put("pendown-gpios", (self.dt / "pendown-gpio").read_bytes())
        with self.assertRaisesRegex(hw.HardwareError, "single ADS7846 pen"):
            hw.verify(self.root)

    def test_publish(self):
        result = self.root / "chosen"
        with patch.object(hw, "_RESULT", result), patch.object(hw.os, "geteuid", return_value=0), \
                patch.object(hw, "verify", side_effect=[ "/dev/fb1", hw.HardwareError("wait"),
                                                        "/dev/fb0", hw.HardwareError("stale")]), \
                patch.object(hw.time, "sleep"), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(hw.main(["--check"]), 0)
            self.assertFalse(result.exists())
            self.assertEqual(hw.main(["--wait", "30"]), 0)
            self.assertEqual(result.read_text(), "/dev/fb0\n")
            self.assertEqual(hw.main(["--wait", "0"]), 1)
            self.assertEqual(result.read_text(), "/dev/fb0\n")
            with patch.object(hw.os, "replace", side_effect=OSError("Interrupted")):
                with self.assertRaises(OSError):
                    hw._publish("/dev/fb1")
            self.assertEqual(result.read_text(), "/dev/fb0\n")
            self.assertFalse(list(self.root.glob(".lcars-fb-*")))

    def test_root_required(self):
        with patch.object(hw.os, "geteuid", return_value=54321), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit):
                hw.main(["--wait", "0"])


if __name__ == "__main__":
    unittest.main()
