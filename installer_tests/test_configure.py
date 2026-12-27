"""Configuration contract for clean installs. No network or real passwords."""
import ast
import contextlib
import getpass
import io
from pathlib import Path
from unittest.mock import patch, mock_open
import unittest
import warnings

import configure


def load(data, selection=None):
    namespace = {}
    opener = mock_open(read_data=selection or '')
    if selection is None:
        opener.side_effect = FileNotFoundError()
    with patch('builtins.open', opener):
        exec(compile(data, 'config.py', 'exec'), namespace)
    opener.assert_called_once_with('/run/argon-lcars-framebuffer', encoding='ascii')
    return namespace


def wizard(answers, password=''):
    buf = io.StringIO()
    with patch('builtins.input', side_effect=answers), \
            patch.object(getpass, 'getpass', return_value=password) as get, \
            contextlib.redirect_stdout(buf):
        data = configure.fresh_config()
    get.assert_called_once()
    return data, buf.getvalue()


class ConfigureTests(unittest.TestCase):
    def test_defaults(self):
        cfg = load(configure.default_config())
        self.assertEqual(cfg['APP_VERSION'], '3.0')
        self.assertEqual(cfg['PIHOLE_HOST'], '127.0.0.1')
        self.assertEqual(cfg['PIHOLE_PASSWORD'], '')
        self.assertIsNone(cfg['LATITUDE'])
        self.assertIsNone(cfg['LONGITUDE'])
        self.assertEqual(cfg['FRAMEBUFFER'], '/dev/fb0')
        self.assertEqual((cfg['SCREEN_W'], cfg['SCREEN_H'], cfg['ROTATE_DEGREES']), (320, 240, 0))
        self.assertEqual([cfg['BTN_'+str(i)] for i in range(1, 5)], [16, 20, 21, 26])
        self.assertTrue(cfg['TOUCH_ENABLED'])
        self.assertFalse(cfg['WINDOWED_DEV_MODE'])
        self.assertTrue(cfg['PIHOLE_VERIFY_TLS'])

    def test_dynamic_fb(self):
        data = configure.default_config()
        for s in ('/dev/fb1\n', '/dev/fb0', '/dev/fb12\n'):
            self.assertEqual(load(data, s)['FRAMEBUFFER'], s.strip())
        for bad in ('/dev/fbz', '/dev/fb00', '/dev/fb1/other', '/dev/fb1\n/dev/fb0', ''):
            with self.assertRaises(ValueError):
                load(data, bad)

    def test_safe_credential_entry(self):
        password = "pass ' \\x41 \nAPP_VERSION = '99'\n\t😃   "
        data, output = wizard(['', '', '', ''], password)
        cfg = load(data)
        self.assertNotIn('APP_VERSION', output)
        self.assertEqual(cfg['PIHOLE_PASSWORD'], password)
        self.assertEqual(cfg['APP_VERSION'], '3.0')
        self.assertFalse(cfg['PIHOLE_USE_HTTPS'])
        self.assertEqual(cfg['PIHOLE_PORT'], 80)
        self.assertIsNone(cfg['LATITUDE'])
        self.assertIsNone(cfg['LONGITUDE'])
        self.assertEqual(sum(isinstance(n, ast.Assign) and n.targets[0].id == 'APP_VERSION'
                             for n in ast.parse(data).body), 1)

    def test_bad_host_inputs_and_metric_location(self):
        data, _ = wizard(['http://sample.invalid', 'x/admin', 'x:88', 'user@x', '127.0.9.999',
                          'host.local', 'maybe', '', '0', '65536', '', 'NaN', '91', '-90',
                          '', 'inf', '-181', '180', '../../tmp', 'UTC', 'x', 'c'])
        cfg = load(data)
        self.assertEqual(cfg['PIHOLE_HOST'], 'host.local')
        self.assertTrue(cfg['PIHOLE_USE_HTTPS'])
        self.assertEqual(cfg['PIHOLE_PORT'], 443)
        self.assertEqual(cfg['LATITUDE'], -90)
        self.assertEqual(cfg['LONGITUDE'], 180)
        self.assertEqual(cfg['TIMEZONE'], 'UTC')
        self.assertEqual(cfg['WEATHER_UNITS'], 'metric')

    def test_ipv6_remote_http_and_zero_latitude(self):
        data, output = wizard(['2001:db8::1', 'n', '8080', '0', '0', 'UTC', ''])
        cfg = load(data)
        self.assertEqual(cfg['PIHOLE_HOST'], '[2001:db8::1]')
        self.assertFalse(cfg['PIHOLE_USE_HTTPS'])
        self.assertEqual(cfg['PIHOLE_PORT'], 8080)
        self.assertEqual(cfg['LATITUDE'], 0)
        self.assertEqual(cfg['LONGITUDE'], 0)
        self.assertEqual(cfg['WEATHER_UNITS'], 'imperial')
        self.assertIn('without encryption', output)

    def test_no_echo_fallback(self):
        def insecure(*args):
            warnings.warn('echo unavailable', getpass.GetPassWarning)
            self.fail('the password should never be echoed')
        with patch('builtins.input', side_effect=['', '', '']), \
                patch.object(getpass, 'getpass', side_effect=insecure), \
                contextlib.redirect_stdout(io.StringIO()), \
                self.assertRaisesRegex(RuntimeError, 'terminal'):
            configure.fresh_config()


if __name__ == '__main__':
    unittest.main()
