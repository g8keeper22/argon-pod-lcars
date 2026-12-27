"""Load 2.9 preferences and atomically replace the JSON after a Settings tap."""
import json
import math
import os
from pathlib import Path
import stat
import sys
import tempfile

import config

_PATH = Path(__file__).resolve().with_name("user_settings.json")


def _defaults():
    return {
        "quiet_hours_start_min": config.QUIET_HOURS_START * 60,
        "quiet_hours_end_min": config.QUIET_HOURS_END * 60,
        "brightness_default": config.BRIGHTNESS_DEFAULT,
        "carousel_interval_sec": config.CAROUSEL_INTERVAL_SEC,
        "time_format_12h": config.CLOCK_12_HOUR,
    }


def _valid(k, v):
    if k == "time_format_12h":
        return type(v) is bool
    if k == "brightness_default":
        return type(v) in (float, int) and math.isfinite(v) and 0 <= v <= 1
    if k == "carousel_interval_sec":
        return type(v) is int and v > 0
    return type(v) is int and 0 <= v < 1440


def _read():
    try:
        with open(_PATH, encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            raise ValueError("Settings must be a JSON object")
        return data
    except FileNotFoundError:
        return {}


def load(strict=False):
    result = _defaults()
    try:
        saved = _read()
        for key in result:
            if key in saved:
                if _valid(key, saved[key]):
                    result[key] = saved[key]
                elif strict:
                    raise ValueError(f"Invalid preference {key}")
    except (OSError, ValueError, OverflowError):
        if strict:
            raise
        print("LCARS could not load a preference. Using defaults.", file=sys.stderr)
    return result


def save(settings):
    dest = Path(_PATH)
    tmp = None
    try:
        values = _read()
        values.update(settings)
        mode = 0o644
        if dest.exists():
            mode = stat.S_IMODE(dest.stat().st_mode) & 0o644
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf8", prefix=".user-settings-",
                                         dir=dest.parent, delete=False) as handle:
            tmp = Path(handle.name)
            json.dump(values, handle, allow_nan=False)
            handle.write("\n")
            handle.flush()
            if dest.exists() and os.geteuid() == 0:
                os.fchown(handle.fileno(), -1, dest.stat().st_gid)
            os.fchmod(handle.fileno(), mode)
            os.fsync(handle.fileno())
        os.replace(tmp, dest)
        return True
    except (OSError, ValueError, TypeError):
        print("LCARS could not save Settings. Existing preferences were retained.", file=sys.stderr)
        return False
    finally:
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
