"""Exercise the actual staging, migration and atomic exchange in temporary folders.

All service commands are simulated. Run with /usr/bin/python3 -B -m unittest tests.test_upgrade
from the extracted release. No root access or live hardware is used.
"""
from pathlib import Path
import os
import tempfile
import unittest
from unittest.mock import patch

import lcars_upgrade as inst


SOURCE = b"APP_VERSION = '2.9'  # local\r\nPIHOLE_PASSWORD = 'private demo'\r\nFPS=60\r\n"
MIGRATED = SOURCE.replace(b"'2.9'", b'"3.0"')
PREFS = b'{"carousel_interval_sec": 40,"quiet_hours_start_min": 1290, "custom":true}'


class LocalInstall(inst.Deployment):
    timeout = 0.12
    stable_seconds = 0.012
    poll = 0.002

    def __init__(self, root):
        self.live = root / "argon-lcars"
        self.ready = root / "ready"
        self.payload = root / "package"
        self.live.mkdir()
        self.payload.mkdir()
        self.pid = 100
        self.active = True
        self.history = []
        self.restarts = 0
        self.fault = None
        self.wrong_unit = False
        self.ready.write_text("1")
        for f in inst.FILES:
            (self.payload / f).write_text("# release file\n")
        for folder, filename in (("data", "system_stats.py"), ("screens", "settings.py"),
                                 ("fonts", "app.ttf")):
            (self.payload / folder).mkdir()
            (self.payload / folder / filename).write_text("# sample\n")
        (self.live / "main.py").write_text("# original\n")
        (self.live / "extra-local.txt").write_text("backup me")
        (self.live / "config.py").write_bytes(SOURCE)
        (self.live / "config.py").chmod(0o640)
        (self.live / inst.SETTINGS).write_bytes(PREFS)
        (self.live / inst.SETTINGS).chmod(0o600)

    def ctl(self, *args):
        action = args[0]
        if action == "show":
            command = "other" if self.wrong_unit else str(self.live / "main.py")
            return (f"User=root\nLoadState=loaded\nWorkingDirectory={self.live}\n"
                    f"ActiveState={'active' if self.active else 'inactive'}\nMainPID={self.pid}\n"
                    f"ExecStart={{ path=/usr/bin/python3 ; argv[]=/usr/bin/python3 {command} ; }}\n"
                    f"NRestarts={self.restarts}\n")
        self.history.append(action)
        if action == "stop":
            self.active = False
        elif action == "reset-failed":
            self.restarts = 0
        elif action == "start":
            self.active = True
            self.pid += 1
            new = (self.live / inst.RECEIPT).is_file()
            if new:
                if self.fault == "no_frame":
                    return ""
                if self.fault == "dead":
                    self.active = False
                if self.fault == "restart":
                    self.restarts = 1
                pid = self.pid + (1 if self.fault == "wrong_pid" else 0)
                self.ready.write_text(f"{pid}\n")
            elif self.fault == "bad_old":
                self.active = False
        else:
            raise AssertionError("Unexpected service action")
        return ""


class Upgrade(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.app = LocalInstall(self.root)
        self.live = self.app.live
        log = patch.object(inst, "say")
        self.addCleanup(log.stop)
        self.log = log.start()
        check = patch.object(inst, "preflight")
        self.addCleanup(check.stop)
        self.check = check.start()

    def assert_original(self):
        self.assertEqual((self.live / "main.py").read_text(), "# original\n")
        self.assertEqual((self.live / "config.py").read_bytes(), SOURCE)
        self.assertEqual((self.live / inst.SETTINGS).read_bytes(), PREFS)
        self.assertEqual((self.live / "extra-local.txt").read_text(), "backup me")
        self.assertTrue(self.app.active)

    def test_dry_run(self):
        self.app.run("upgrade", True)
        self.assert_original()
        self.check.assert_called_once()
        self.assertEqual(self.app.history, [])
        self.assertEqual(list(self.app.store.iterdir()), [])

    def test_upgrade_and_restore(self):
        self.app.run("upgrade")
        backup = self.app.store / (self.live / inst.RECEIPT).read_text().strip() / "app"
        self.assertEqual(self.app.store.stat().st_mode & 0o777, 0o700)
        self.assertEqual(backup.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual((backup / "config.py").read_bytes(), SOURCE)
        self.assertEqual((backup / inst.SETTINGS).read_bytes(), PREFS)
        self.assertEqual((self.live / "config.py").read_bytes(), MIGRATED)
        self.assertEqual((self.live / inst.SETTINGS).read_bytes(), PREFS)
        self.assertEqual((self.live / "config.py").stat().st_mode & 0o777, 0o640)
        self.assertEqual((self.live / inst.SETTINGS).stat().st_mode & 0o777, 0o600)
        self.assertEqual((self.live / "VERSION").read_text().strip(), "3.0")
        self.assertEqual(self.app.history, ["stop","reset-failed","start"])
        self.assertNotIn("private demo", str(self.log.mock_calls))
        with self.assertRaises(inst.Problem):
            self.app.run("upgrade")
        (self.live / inst.SETTINGS).write_text("{}")
        self.app.run("rollback")
        self.assert_original()
        self.assertEqual((backup / inst.SETTINGS).read_text(), "{}")
        with self.assertRaises(inst.Problem):
            self.app.run("rollback")

    def test_existing_inactive_30_can_roll_back(self):
        self.app.run("upgrade")
        self.app.active = False
        (self.live / "config.py").unlink()
        (self.live / "main.py").unlink()
        self.app.run("rollback")
        self.assert_original()

    def test_no_saved_preferences(self):
        (self.live / inst.SETTINGS).unlink()
        self.app.run("upgrade")
        self.assertFalse((self.live / inst.SETTINGS).exists())
        self.app.run("rollback")
        self.assertFalse((self.live / inst.SETTINGS).exists())

    def test_broken_30_recovers(self):
        for failure in ("no_frame", "wrong_pid", "dead", "restart"):
            with self.subTest(failure=failure):
                self.app.fault = failure
                with self.assertRaisesRegex(inst.Problem, "2.9 is running again"):
                    self.app.run("upgrade")
                self.assert_original()
        self.assertEqual(len(list(self.app.store.iterdir())), 4)

    def test_failed_downgrade_reinstates_30(self):
        self.app.run("upgrade")
        self.app.fault = "bad_old"
        with self.assertRaisesRegex(inst.Problem, "3.0 is running again"):
            self.app.run("rollback")
        self.assertEqual((self.live / "config.py").read_bytes(), MIGRATED)
        self.assertTrue(self.app.active)

    def test_mismatched_service(self):
        self.app.wrong_unit = True
        with self.assertRaises(inst.Problem):
            self.app.run("upgrade")
        self.assert_original()
        self.assertEqual(self.app.history, [])

    def test_bad_settings(self):
        (self.live / inst.SETTINGS).write_bytes(b"{")
        with self.assertRaises(inst.Problem):
            self.app.run("upgrade")
        self.assertEqual(self.app.history, [])

    def test_changed_while_testing(self):
        self.check.side_effect = lambda _: (self.live / inst.SETTINGS).write_bytes(b'{}')
        with self.assertRaisesRegex(inst.Problem, "Settings changed"):
            self.app.run("upgrade")
        self.assertEqual((self.live / inst.SETTINGS).read_bytes(), b"{}")
        self.assertEqual((self.live / "config.py").read_bytes(), SOURCE)
        self.assertTrue(self.app.active)

    def test_preflight_failure(self):
        self.check.side_effect = inst.Problem("render failed")
        with self.assertRaisesRegex(inst.Problem, "render failed"):
            self.app.run("upgrade")
        self.assert_original()
        self.assertEqual(self.app.history, [])
        self.assertFalse(list(self.app.store.iterdir()))

    def test_unsupported_filesystem_does_not_stop_the_display(self):
        with patch.object(inst, "exchange", side_effect=inst.Problem("No folder exchange")):
            with self.assertRaisesRegex(inst.Problem, "No folder exchange"):
                self.app.run("upgrade")
        self.assert_original()
        self.assertEqual(self.app.history, [])
        self.assertFalse(list(self.app.store.iterdir()))

    def test_lock_contention(self):
        self.app.store.mkdir(mode=0o700)
        fd = os.open(self.app.store, os.O_RDONLY)
        try:
            inst.fcntl.flock(fd, inst.fcntl.LOCK_EX)
            with self.assertRaisesRegex(inst.Problem, "Another"):
                self.app.run("upgrade")
        finally:
            os.close(fd)
        self.assert_original()
        self.assertEqual(self.app.history, [])

    def test_refuses_wrong_or_ambiguous_versions(self):
        for invalid in (b'APP_VERSION="3.0"', SOURCE + SOURCE, b'MISSING=True',
                        b'APP_VERSION = get_version()', b'APP_VERSION="2.9"\nsyntax='):
            with self.assertRaises(inst.Problem):
                inst.config30(invalid)

    def test_nonliteral_or_damaged_receipt_never_selects_arbitrary_folder(self):
        self.app.run("upgrade")
        (self.live / inst.RECEIPT).write_text("../package\n")
        self.app.history.clear()
        with self.assertRaises(inst.Problem):
            self.app.run("rollback")
        self.assertEqual(self.app.history, [])
        self.assertTrue(self.app.active)


class Preflight(unittest.TestCase):
    def test_noninteractive_child(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            for mod in ("pygame", "requests", "psutil", "evdev"):
                (path / (mod + ".py")).touch()
            (path / "RPi").mkdir()
            (path / "RPi" / "__init__.py").touch()
            (path / "RPi" / "GPIO.py").touch()
            job = path / "selftest.py"
            job.write_text('import os\nassert os.environ["SDL_VIDEODRIVER"] == "dummy"\n')
            inst.preflight(path)
            (path / "RPi" / "GPIO.py").unlink()
            with patch.object(inst, "say") as say:
                inst.preflight(path)
                self.assertIn("RPi.GPIO is unavailable", str(say.mock_calls))
            job.write_text('raise ValueError("private demo")\n')
            with patch.object(inst, "say"), self.assertRaisesRegex(inst.Problem, "ValueError") as e:
                inst.preflight(path)
            self.assertNotIn("private demo", str(e.exception))


if __name__ == "__main__":
    unittest.main()
