"""Verify offline diagnostics and the local-only probe gate."""
from pathlib import Path
import runpy
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
DIAG = runpy.run_path(str(ROOT / "lcars-diagnostics.py"))["main"].__globals__


class Diagnostics(unittest.TestCase):
    def test_reviewed_30_sources(self):
        result = DIAG["simulation_suite"](ROOT)
        self.assertEqual(result["status"], "ok", result)
        display = result["display"]
        self.assertEqual(display["quiet_frames_60s"], 1)
        self.assertTrue(display["blank_after_peek"])
        self.assertTrue(display["awake_at_1s"])
        self.assertFalse(display["false_red_before_first_reply"])
        self.assertEqual(display["first_red_if_no_reply_s"], 30)
        self.assertFalse(display["misrouted_settings_rows"])
        self.assertEqual(display["nav_centers_matching"], 6)
        self.assertEqual(result["pihole"]["cold_login_calls"], 1)
        self.assertTrue(result["pihole"]["next_read_recovered"])

    def test_skip_unrecognized_main(self):
        with TemporaryDirectory() as path:
            path = Path(path)
            (path / "main.py").write_text("raise AssertionError('do not execute')")
            self.assertEqual(DIAG["simulation_suite"](path)["status"], "unsupported")

    def test_only_confirmed_local_host(self):
        # A LAN literal must be assigned to this machine. The probe target
        # remains loopback even after the match.
        with TemporaryDirectory() as path:
            cfg = Path(path) / "config.py"
            def config(host):
                cfg.write_text(f'PIHOLE_HOST = "{host}"\nPIHOLE_PORT = 80\n')
                parsed = DIAG["configuration"](cfg.parent)
                self.assertNotIn(host, str(parsed))
                return parsed
            with patch.object(DIAG["shutil"], "which", return_value="/usr/sbin/ip"), \
                    patch.dict(DIAG, first_line=lambda cmd: addresses(cmd)):
                def addresses(cmd):
                    self.assertEqual(cmd, ["/usr/sbin/ip", "-j", "-4", "addr", "show"])
                    return '[{"addr_info":[{"family":"inet","local":"192.168.70.2"}]}]'
                self.assertTrue(config("127.0.0.1")["local"])
                self.assertTrue(config("localhost")["local"])
                matched = config("192.168.70.2")
                self.assertTrue(matched["local"])
                with patch("http.client.HTTPConnection") as http, patch("socket.socket") as sock:
                    http.return_value.getresponse.return_value.status = 401
                    stream = sock.return_value.__enter__.return_value
                    stream.recv.return_value = b""
                    DIAG["Probes"](matched, False).once(0)
                    stream.connect.assert_called_once_with(("127.0.0.1", 53))
                    http.assert_called_once_with("127.0.0.1", 80, timeout=1.5)
                for host in ("192.168.70.3", "8.8.8.8", "192.168.70.999", "demo.invalid"):
                    self.assertFalse(config(host)["local"])
            with patch.object(DIAG["shutil"], "which", return_value=None):
                self.assertFalse(config("192.168.70.2")["local"])


if __name__ == "__main__":
    unittest.main()
