"""Isolated test defaults. Never connect to a network or the physical panel in tests."""
import sys
from types import ModuleType


def install_config():
    config = ModuleType('config')
    config.PIHOLE_HOST = '127.0.0.1'
    config.PIHOLE_PORT = 80
    config.PIHOLE_USE_HTTPS = False
    config.PIHOLE_VERIFY_TLS = True
    config.PIHOLE_PASSWORD = ''
    config.LATITUDE = 0.0
    config.LONGITUDE = 0.0
    config.ALTITUDE_M = 20
    config.TIMEZONE = 'UTC'
    config.WEATHER_UNITS = 'imperial'
    config.FRAMEBUFFER = '/dev/fb0'
    config.SCREEN_W = 320
    config.SCREEN_H = 240
    config.FPS = 60
    config.ROTATE_DEGREES = 0
    config.WINDOWED_DEV_MODE = False
    config.REFRESH_SYSTEM = 3
    config.REFRESH_PIHOLE = 5
    config.REFRESH_TOPS = 30
    config.REFRESH_WEATHER = 600
    config.REFRESH_ISS = 300
    config.REFRESH_MOON_SUN = 3600
    config.REFRESH_HISTORY = 300
    config.REFRESH_CONFIG = 600
    config.REFRESH_CONFIG_RETRY = 15
    config.REFRESH_QUERIES = 4
    config.NETWORK_TIMEOUT_SEC = 30
    config.CAROUSEL_ENABLED = True
    config.CAROUSEL_INTERVAL_SEC = 40
    config.TACTICAL_DISABLE_SECONDS = 300
    config.RED_ALERT_ON_BLOCKING_DISABLED = True
    config.RED_ALERT_FLASH_HZ = 2
    config.BTN_1 = 16
    config.BTN_2 = 20
    config.BTN_3 = 21
    config.BTN_4 = 26
    config.DEBOUNCE_SEC = 0.05
    config.RED_ALERT_SNOOZE_SEC = 30
    config.TOUCH_ENABLED = True
    config.BRIGHTNESS_DEFAULT = 1.0
    config.BRIGHTNESS_MIN = 0.15
    config.BRIGHTNESS_MAX = 1.0
    config.BRIGHTNESS_STEP = 0.15
    config.QUIET_HOURS_ENABLED = True
    config.QUIET_HOURS_START = 23
    config.QUIET_HOURS_END = 6
    config.QUIET_HOURS_WAKE_PEEK_SEC = 20
    config.CLOCK_12_HOUR = True
    config.APP_VERSION = '3.0'
    sys.modules["config"] = config
    return config
