"""Read-only boot planner checks using the actual NCC-1018 overlay and a temporary Pi root."""
import contextlib
import hashlib
import io
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

import podboot as boot


# These offsets belong to the exact verified file and are intentionally independent
# of the DT parser. They must never be used by the installer on an existing DTBO.
IMAGE = Path(boot.__file__).resolve().parent / 'overlay/NCC-1018.dtbo'
DIGEST = '8a56d0bfe6a18e7d6d5c7cfb87148c6dc102d659cce0cba30bad3fbbe7d35df9'
FLAG, PRESSURE = 947, 976
POD = b'dtoverlay=tft9341:rotate=270,swapxy=1'
ENABLED = b'dtparam=spi=on\n' + POD + b'\n'
STOCK = (b'# Raspberry Pi OS\n#dtparam=spi=on\ndtparam=audio=on\n'
         b'dtoverlay=vc4-kms-v3d\narm_64bit=1\n[cm4]\notg_mode=1\n'
         b'[cm5]\ndtoverlay=dwc2,dr_mode=host\n[all]\n')


def change(blob, offset, value):
    assert 0 <= offset <= len(blob) - len(value)
    return blob[:offset] + value + blob[offset + len(value):]


def variant(data, flag, pressure):
    data = change(data, FLAG, bytes([flag]))
    return change(data, PRESSURE, struct.pack('>H', pressure))


class BootTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.real = IMAGE.read_bytes()

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.fw = self.root / 'boot/firmware'
        self.files = self.fw / 'overlays'
        self.files.mkdir(parents=True)
        self.cfg = self.fw / 'config.txt'
        self.panel = self.files / 'tft9341.dtbo'
        self.cfg.write_bytes(STOCK)

    def snapshot(self):
        tree = {}
        for path in self.root.rglob('*'):
            if path.is_symlink():
                tree[path] = ('link', path.readlink())
            elif path.is_dir():
                tree[path] = ('directory',)
            else:
                tree[path] = ('file', path.read_bytes(), path.stat().st_mtime_ns)
        return tree

    def plan(self):
        before = self.snapshot()
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                return boot.plan(self.root)
        finally:
            self.assertEqual(before, self.snapshot(), 'Boot planning must never write files')

    def test_verified_image(self):
        self.assertEqual(len(self.real), 2305)
        self.assertEqual(hashlib.sha256(self.real).hexdigest(), DIGEST)
        self.assertEqual(boot.reference(), self.real)
        self.assertEqual(boot.inspect(self.real), (1, 1500, FLAG, PRESSURE))
        self.assertEqual(struct.unpack_from('>II', self.real, 900), (17, 2))
        self.assertEqual(struct.unpack_from('>II', self.real, 940), (17, 1))
        self.assertEqual(struct.unpack_from('>H', self.real, 960)[0], 60)
        self.assertEqual(struct.unpack_from('>H', self.real, PRESSURE)[0], 1500)

    def test_all_historical_combinations(self):
        for flag, pressure, changed in (
            (0, 255, {FLAG, PRESSURE, PRESSURE+1}),
            (1, 255, {PRESSURE, PRESSURE+1}),
            (0, 1500, {FLAG}),
            (1, 1500, set()),
        ):
            with self.subTest(flag=flag, pressure=pressure):
                src = variant(self.real, flag, pressure)
                self.assertEqual(boot.inspect(src), (flag, pressure, FLAG, PRESSURE))
                data = boot.normalize(src)
                self.assertEqual(data, self.real)
                self.assertEqual(boot.normalize(data), data)
                self.assertEqual({i for i, (x, y) in enumerate(zip(src, data)) if x != y}, changed)

    def test_keep_existing_custom_fps(self):
        # A custom display refresh rate must survive both touch changes.
        custom = change(self.real, 676, struct.pack('>I', 20))
        old = variant(custom, 0, 255)
        self.panel.write_bytes(old)
        self.cfg.write_bytes(ENABLED)
        plan = self.plan()
        self.assertEqual(plan['overlay'], (self.panel, old, custom))
        self.assertEqual(plan['firmware'], (self.cfg, ENABLED, ENABLED))

    def test_reject_unrecognized_hardware(self):
        for field, offset, wrong in (
            ('display model', 548, b'ilitek,ili9341'),
            ('display chip select', 576, struct.pack('>I', 1)),
            ('reset pin', 728, struct.pack('>I', 25)),
            ('reset polarity', 732, struct.pack('>I', 0)),
            ('data command pin', 752, struct.pack('>I', 24)),
            ('data command polarity', 756, struct.pack('>I', 1)),
            ('touch model', 844, b'ti,ads7843'),
            ('touch chip select', 868, struct.pack('>I', 0)),
            ('interrupt pin', 900, struct.pack('>I', 18)),
            ('interrupt edge', 904, struct.pack('>I', 1)),
            ('pen pin', 940, struct.pack('>I', 19)),
            ('pen flags', FLAG, b'\x03'),
            ('plate', 960, b'\x00\x3d'),
            ('pressure', PRESSURE, b'\x00\xfe'),
        ):
            with self.subTest(field=field):
                wrong_blob = change(self.real, offset, wrong)
                with self.assertRaises(boot.Problem):
                    boot.normalize(wrong_blob)
                self.panel.write_bytes(wrong_blob)
                with self.assertRaises(boot.Problem):
                    self.plan()

    def test_reject_missing_properties_and_invalid_headers(self):
        for blob in (b'', b'<!DOCTYPE html>', self.real[:-1], b'oops'+self.real[4:],
                     change(self.real, 56, b'\xff'*4),
                     self.real.replace(b'pendown-gpio', b'notapen-gpio'),
                     self.real.replace(b'swapxy\0', b'noaxes\0'),
                     self.real.replace(b'rotate\0', b'rotati\0')):
            with self.subTest(length=len(blob)):
                self.panel.write_bytes(blob)
                with self.assertRaises(boot.Problem):
                    self.plan()

    def test_bundled_integrity(self):
        with patch.object(boot, 'HERE', self.root):
            with self.assertRaises(boot.Problem):
                self.plan()
            (self.root / 'overlay').mkdir()
            (self.root / 'overlay/NCC-1018.dtbo').write_bytes(change(self.real, 679, b'\x18'))
            with self.assertRaises(boot.Problem):
                self.plan()

    def test_fresh_plan_then_repair_is_idempotent(self):
        plan = self.plan()
        self.assertEqual(plan['overlay'], (self.panel, None, self.real))
        target, previous, new = plan['firmware']
        self.assertEqual((target, previous), (self.cfg, STOCK))
        self.assertTrue(new.startswith(STOCK))
        tail = new[len(STOCK):].splitlines()
        self.assertIn(b'[all]', tail)
        self.assertEqual(tail.count(POD), 1)
        self.assertEqual(tail.count(b'dtparam=spi=on'), 1)
        self.assertLess(tail.index(b'[all]'), tail.index(b'dtparam=spi=on'))
        self.assertLess(tail.index(b'dtparam=spi=on'), tail.index(POD))
        # Only this test fixture performs the commit.
        for path, _, data in plan.values():
            path.write_bytes(data)
        second = self.plan()
        for name, (path, old, new) in second.items():
            with self.subTest(file=name):
                self.assertEqual(old, new)
                self.assertEqual(old, path.read_bytes())

    def test_correct_settings_existing_forms(self):
        for sep in (b':', b','):
            for settings in (b'rotate=270,swapxy=1', b'swapxy=1,rotate=270',
                             b'rotate=270,swapxy=1,speed=16000000'):
                with self.subTest(separator=sep, args=settings):
                    raw = (b'[all]\r\n  dtparam = spi=on  # ready\r\n'
                           b'  dtoverlay = tft9341' + sep + settings + b'  # keep comment\r\n'
                           b'dtoverlay=gpio-ir,gpio_pin=23')
                    self.assertEqual(boot.config_plan(raw), raw)
                    self.cfg.write_bytes(raw)
                    plan = self.plan()
                    self.assertEqual(plan['firmware'], (self.cfg, raw, raw))
                    self.assertEqual(plan['overlay'], (self.panel, None, self.real))

    def test_partial_configuration(self):
        cases = (
            (b'dtparam=spi=on', [POD]),
            (b'dtparam=i2c_arm=on,spi=on\r\n', [POD]),
            (POD, [b'dtparam=spi=on']),
            (b'#dtparam=spi=off\r\n#' + POD + b'\r\n', [b'dtparam=spi=on', POD]),
            (b'# disabled before\n#dtoverlay=ads7846\n# notes \xe2\x80\x94 untouched',
             [b'dtparam=spi=on', POD]),
        )
        for raw, extra in cases:
            with self.subTest(config=raw):
                new = boot.config_plan(raw)
                self.assertTrue(new.startswith(raw))
                self.assertEqual([line for line in new[len(raw):].splitlines()
                                  if line.startswith(b'dt')], extra)
                self.assertEqual(boot.config_plan(new), new)
                if b'\r\n' in raw:
                    self.assertNotIn(b'\n', new.replace(b'\r\n', b''))

    def test_reject_conflicting_boot_directives(self):
        for raw in (b'', b'abc\0def', b'overlay_prefix=other/', b'os_prefix=other/',
                    b'dtparam=spi=off', b'dtparam=i2c_arm=on,spi=false',
                    ENABLED + POD, POD.replace(b'270', b'90'), POD+b',rotate=270',
                    POD.replace(b'swapxy=1', b'swapxy=0'), b'dtoverlay=tft9341',
                    b'dtoverlay=ads7846,penirq=17', b'dtoverlay=piscreen',
                    b'dtoverlay=pitft28-resistive', b'dtoverlay=spi0-2cs',
                    b'dtoverlay=waveshare32b', b'dtoverlay=fbtft,spi0-0,ili9340'):
            with self.subTest(raw=raw):
                self.cfg.write_bytes(raw)
                with self.assertRaises(boot.Problem):
                    self.plan()

    def test_boot_alias_and_conflicting_files(self):
        alias = self.root / 'boot/overlays'
        alias.symlink_to('firmware/overlays', target_is_directory=True)
        self.panel.write_bytes(self.real)
        self.assertEqual(self.plan()['overlay'], (self.panel, self.real, self.real))
        alias.unlink()
        alias.mkdir()
        (alias / self.panel.name).write_bytes(self.real)
        with self.assertRaises(boot.Problem):
            self.plan()

    def test_missing_and_linked_files(self):
        self.cfg.unlink()
        with self.assertRaises(boot.Problem):
            self.plan()
        self.cfg.symlink_to(self.root / 'other-config')
        with self.assertRaises(boot.Problem):
            self.plan()
        self.cfg.unlink()
        self.cfg.write_bytes(STOCK)
        self.panel.symlink_to(IMAGE)
        with self.assertRaises(boot.Problem):
            self.plan()
        self.panel.unlink()
        self.files.rmdir()
        with self.assertRaises(boot.Problem):
            self.plan()

    def test_kernel_drivers(self):
        modules = self.root / 'lib/modules' / boot.os.uname().release
        modules.mkdir(parents=True)
        with self.assertRaises(boot.Problem):
            boot.kernel_check(self.root)
        lcd = self.root / 'sys/module/fb_ili9340'
        lcd.mkdir(parents=True)
        with self.assertRaises(boot.Problem):
            boot.kernel_check(self.root)
        (modules / 'modules.builtin').write_text('kernel/drivers/input/touchscreen/ads7846.ko\n')
        boot.kernel_check(self.root)
        lcd.rmdir()
        (modules / 'kernel/drivers/staging/fbtft').mkdir(parents=True)
        (modules / 'kernel/drivers/staging/fbtft/fb_ili9340.ko.xz').touch()
        boot.kernel_check(self.root)


if __name__ == '__main__':
    unittest.main()

class Conditional(unittest.TestCase):
    def test_unrelated_model_sections_and_external_includes(self):
        for src in (b'[pi5]\n'+POD,b'[pi4]\ndtparam=spi=on',b'include extras.txt'):
            with self.assertRaises(boot.Problem):
                boot.config_plan(src)
