"""Generate a complete LCARS 3.0 configuration in memory on the target Pi."""
import getpass
import ipaddress
import math
from pathlib import Path
import re
import warnings
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


_DISPLAY = r'''
# The POD overlay rotates the image and swaps the touch axes. Keep this at zero.
SCREEN_W = 320
SCREEN_H = 240
FPS = 60
ROTATE_DEGREES = 0
WINDOWED_DEV_MODE = False
TOUCH_ENABLED = True

# The startup hardware check identifies the 320 x 240 SPI framebuffer.
# Offline checks have no live panel, so retain a plain default as well.
FRAMEBUFFER = '/dev/fb0'
try:
    with open('/run/argon-lcars-framebuffer', encoding='ascii') as _file:
        _panel = _file.read(32).removesuffix('\n')
except FileNotFoundError:
    pass
else:
    import re as _re
    if not _re.fullmatch(r'/dev/fb(?:0|[1-9][0-9]?)', _panel):
        raise ValueError('Invalid POD framebuffer selection')
    FRAMEBUFFER = _panel

# BCM pin numbers for the four physical controls.
BTN_1 = 16
BTN_2 = 20
BTN_3 = 21
BTN_4 = 26
DEBOUNCE_SEC = 0.05

# Background polling intervals in seconds.
REFRESH_SYSTEM = 3
REFRESH_PIHOLE = 5
REFRESH_TOPS = 30
REFRESH_QUERIES = 4
REFRESH_HISTORY = 300
REFRESH_CONFIG = 600
REFRESH_CONFIG_RETRY = 15
REFRESH_WEATHER = 600
REFRESH_ISS = 300
REFRESH_MOON_SUN = 3600

# Pi-hole controls and alerts.
NETWORK_TIMEOUT_SEC = 30
TACTICAL_DISABLE_SECONDS = 300
RED_ALERT_ON_BLOCKING_DISABLED = True
RED_ALERT_FLASH_HZ = 2
RED_ALERT_SNOOZE_SEC = 30

# On-screen Settings take priority over these initial preferences.
CAROUSEL_ENABLED = True
CAROUSEL_INTERVAL_SEC = 40
CLOCK_12_HOUR = True
QUIET_HOURS_ENABLED = True
QUIET_HOURS_START = 23
QUIET_HOURS_END = 6
QUIET_HOURS_WAKE_PEEK_SEC = 20
BRIGHTNESS_DEFAULT = 1.0
BRIGHTNESS_MIN = 0.15
BRIGHTNESS_MAX = 1.0
BRIGHTNESS_STEP = 0.15
'''


def _render(*, host='127.0.0.1', port=80, https=False, password='',
            lat=None, lon=None, zone='UTC', units='imperial'):
    # All wizard values are serialized as Python literals, including the password.
    head = f'''# LCARS 3.0 / NCC-1018. Keep this file private.
APP_VERSION = '3.0'

PIHOLE_HOST = {host!r}
PIHOLE_PORT = {port!r}
PIHOLE_USE_HTTPS = {https!r}
PIHOLE_VERIFY_TLS = True
PIHOLE_PASSWORD = {password!a}

# Leave both coordinates at None to skip weather and ISS lookups.
LATITUDE = {lat!r}
LONGITUDE = {lon!r}
ALTITUDE_M = 20
TIMEZONE = {zone!r}
WEATHER_UNITS = {units!r}
'''
    data = (head + _DISPLAY).encode('utf-8')
    compile(data, 'config.py', 'exec')
    return data


def default_config():
    """Return a credential-free sample for offline preflight only."""
    return _render()


def _host(value):
    if '%' in value:
        raise ValueError
    bracketed = value.startswith('[') and value.endswith(']')
    try:
        addr = ipaddress.ip_address(value[1:-1] if bracketed else value)
    except ValueError:
        labels = value.removesuffix('.').split('.')
        if (len(value) > 253 or re.fullmatch(r'[0-9.]+', value)
                or not all(re.fullmatch(r'[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?', x)
                           for x in labels)):
            raise ValueError from None
        return value.lower()
    if addr.version == 6:
        return f'[{addr}]'
    if bracketed:
        raise ValueError
    return str(addr)


def _port(value):
    if not re.fullmatch(r'[0-9]{1,5}', value) or not 1 <= int(value) <= 65535:
        raise ValueError
    return int(value)


def _zone(value):
    try:
        return ZoneInfo(value).key
    except (ZoneInfoNotFoundError, OSError, UnicodeError):
        raise ValueError from None


def _pi_zone():
    try:
        return _zone(str(Path('/etc/localtime').resolve().relative_to('/usr/share/zoneinfo')))
    except (OSError, ValueError):
        return 'UTC'


def _coordinate(value, limit):
    number = float(value)
    if not math.isfinite(number) or abs(number) > limit:
        raise ValueError
    return number


def _ask(prompt, convert, error, default=''):
    while True:
        answer = input(prompt + (f' [{default}] ' if default else ' ')).strip() or default
        try:
            return convert(answer)
        except ValueError:
            print(error)


def _https(value):
    if value.lower() not in ('yes', 'y', 'no', 'n'):
        raise ValueError
    return value.lower() in ('yes', 'y')


def _units(value):
    if value.upper() not in ('F', 'C'):
        raise ValueError
    return 'imperial' if value.upper() == 'F' else 'metric'


def fresh_config():
    """Ask for this Pi's settings. The installer writes the bytes privately."""
    print('Use an existing Pi-hole v6. Press Enter for the bracketed defaults.')
    print('For Pi-hole on this Zero, leave the address at 127.0.0.1.')
    host = _ask('Pi-hole IP address or hostname', _host,
                'Use only the address, without a protocol, port or path.', '127.0.0.1')
    local = host in ('localhost', '127.0.0.1', '[::1]')
    https = _ask('Use HTTPS with certificate verification?', _https,
                 'Enter y or n.', 'n' if local else 'y')
    if not local and not https:
        print('Remote HTTP sends your Pi-hole password without encryption.')
    port = _ask('Pi-hole web port', _port, 'Enter a port from 1 to 65535.',
                '443' if https else '80')
    with warnings.catch_warnings():
        warnings.simplefilter('error', getpass.GetPassWarning)
        try:
            password = getpass.getpass('Pi-hole v6 password (hidden) ')
        except getpass.GetPassWarning:
            raise RuntimeError('A terminal with hidden input is required. Reconnect with ssh -t.') from None

    print('Weather and ISS lookups send coordinates to Open-Meteo and g7vrd.')
    print('Use approximate coordinates or press Enter at latitude to skip both.')
    lat = _ask('Latitude (-90 to 90)', lambda v: _coordinate(v, 90) if v else None,
               'Enter a latitude from -90 to 90 or press Enter to skip.')
    lon = None
    zone = _pi_zone()
    units = 'imperial'
    if lat is not None:
        lon = _ask('Longitude (-180 to 180, west is negative)', lambda v: _coordinate(v, 180),
                   'Enter a longitude from -180 to 180.')
        zone = _ask('Weather time zone', _zone, 'Use a time zone such as Europe/London.', zone)
        units = _ask('Weather temperature (F/C)', _units, 'Enter F or C.', 'F')
    return _render(host=host, port=port, https=https, password=password, lat=lat,
                   lon=lon, zone=zone, units=units)
