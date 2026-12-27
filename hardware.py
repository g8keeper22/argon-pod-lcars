#!/usr/bin/env python3
"""Read-only POD device checks. Only --wait publishes the selected path in /run."""
import argparse
import fcntl
import os
from pathlib import Path
import re
import stat
import struct
import sys
import tempfile
import time

# Linux fb.h structures. Native unsigned long and natural alignment are
# essential for fb_fix_screeninfo on 32- and 64-bit Raspberry Pi OS.
_FIXED = struct.Struct("@16sLIIIIHHHILIIHHH0L")
_VARIABLE = struct.Struct("@40I")
_ABSINFO = struct.Struct("@6i")
_RESULT = Path("/run/argon-lcars-framebuffer")


class HardwareError(Exception):
    """The running kernel has not exposed a compatible Argon POD."""


def _require(condition, reason):
    if not condition:
        raise HardwareError(reason)


def _child_of(node, parent):
    try:
        return (node / "device").resolve(strict=True).is_relative_to(parent)
    except FileNotFoundError:
        return False


def _open(node, path):
    """Match /dev to the kernel's major/minor before accepting an ioctl."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        info = os.fstat(fd)
        dev = f"{os.major(info.st_rdev)}:{os.minor(info.st_rdev)}"
        _require(stat.S_ISCHR(info.st_mode) and (node / "dev").read_text().strip() == dev,
                 f"{path.name} does not match its sysfs device")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _get(fd, code, layout):
    raw = bytearray(layout.size)
    fcntl.ioctl(fd, code, raw, True)
    return layout.unpack(raw)


def _screen(root, node):
    fd = _open(node, root / "dev" / node.name)
    try:
        var = _get(fd, 0x4600, _VARIABLE)  # FBIOGET_VSCREENINFO
        fix = _get(fd, 0x4602, _FIXED)     # FBIOGET_FSCREENINFO
    finally:
        os.close(fd)
    _require(var[0:3] == (320, 240, 320) and var[3] >= 240 and var[4:6] == (0, 0),
             "expected visible 320x240 starting at offset 0,0")
    # Linux fbtft-core sets nonstd=1 even for its explicit RGB565 layout.
    # Allow that value only with the actual bit fields and SPI checks.
    _require(var[6:8] == (16, 0) and var[8:17] == (11, 5, 0, 5, 6, 0, 0, 5, 0)
             and var[18] == 0 and var[20] in (0, 1), "expected RGB565 bit layout")
    _require(fix[3] == 0 and fix[5] == 2, "expected packed truecolor pixels")
    _require(fix[9] == 640 and fix[2] >= 153600, "expected 640-byte stride and space for a frame")


def _display(root):
    # Restrict to the POD's SPI chip select. A 320x240 HDMI mode can coexist.
    bus = (root / "sys/bus/spi/devices/spi0.0").resolve(strict=True)
    matches, errors = [], []
    for node in sorted((root / "sys/class/graphics").glob("fb[0-9]*")):
        if not re.fullmatch(r"fb[0-9]{1,2}", node.name) or not _child_of(node, bus):
            continue
        try:
            _screen(root, node)
        except (OSError, HardwareError) as exc:
            errors.append(f"{node.name} {exc}")
        else:
            matches.append("/dev/" + node.name)
    _require(matches, "No usable POD framebuffer on spi0.0. " + " ".join(errors))
    _require(len(matches) == 1, "Multiple compatible framebuffers on spi0.0")
    return matches[0]


def _touch(root):
    bus = (root / "sys/bus/spi/devices/spi0.1").resolve(strict=True)
    dt = bus / "of_node"
    _require(b"ti,ads7846" in (dt / "compatible").read_bytes().split(b"\0"),
             "spi0.1 is not the ADS7846")
    keys = [dt / key for key in ("pendown-gpio", "pendown-gpios") if (dt / key).exists()]
    _require(len(keys) == 1, "expected a single ADS7846 pen GPIO property")
    pen = keys[0].read_bytes()
    _require(len(pen) == 12 and pen[4:] == struct.pack(">II", 17, 1),
             "ADS7846 needs active-low GPIO17")
    _require((dt / "interrupts").read_bytes() == struct.pack(">II", 17, 2)
             and not (dt / "interrupts-extended").exists(), "expected falling-edge IRQ on GPIO17")
    for key, expected in (("ti,pressure-max", 1500), ("ti,x-plate-ohms", 60)):
        value = (dt / key).read_bytes()
        _require(len(value) in (2, 4) and int.from_bytes(value, "big") == expected,
                 f"expected {key}={expected}")
    events = [node for node in (root / "sys/class/input").glob("event[0-9]*")
              if re.fullmatch(r"event[0-9]+", node.name) and _child_of(node, bus)
              and re.search(r"ads[ -]?7846", (node / "device/name").read_text(), re.I)]
    _require(len(events) == 1, "expected a single ADS7846 input device on spi0.1")
    fd = _open(events[0], root / "dev/input" / events[0].name)
    try:
        # EVIOCGABS(ABS_PRESSURE) confirms the running driver's range.
        axis = _get(fd, 0x80184558, _ABSINFO)
        _require(axis[1:3] == (0, 1500), "live ADS7846 pressure range must be 0 to 1500")
    finally:
        os.close(fd)


def verify(root=Path("/")):
    """Return /dev/fbN for exactly one usable POD panel, or raise HardwareError."""
    try:
        panel = _display(Path(root))
        _touch(Path(root))
        return panel
    except (OSError, RuntimeError, ValueError, struct.error) as exc:
        raise HardwareError(str(exc)) from exc


def _publish(panel):
    with tempfile.NamedTemporaryFile("w", dir=_RESULT.parent, prefix=".lcars-fb-",
                                     encoding="ascii", delete=False) as fh:
        tmp = Path(fh.name)
        try:
            fh.write(panel + "\n")
            fh.flush()
            os.fchmod(fh.fileno(), 0o644)
            os.fsync(fh.fileno())
            fh.close()
            os.replace(tmp, _RESULT)
        finally:
            tmp.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check the LCARS 3.0 POD display and touch")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--check", action="store_true", help="check once without writing (default)")
    modes.add_argument("--wait", type=int, metavar="SECONDS",
                       help="wait up to this many seconds and publish the device path as root")
    args = parser.parse_args(argv)
    if args.wait is not None:
        if not 0 <= args.wait <= 300:
            parser.error("--wait expects 0 to 300 seconds")
        if os.geteuid() != 0:
            parser.error("--wait needs root to publish the framebuffer path")
    end = time.monotonic() + (args.wait or 0)
    while True:
        try:
            panel = verify()
            break
        except HardwareError as exc:
            remaining = end - time.monotonic()
            if remaining <= 0:
                print(f"POD hardware check failed. {exc}", file=sys.stderr)
                return 1
            time.sleep(min(0.5, remaining))
    if args.wait is not None:
        try:
            _publish(panel)
        except OSError as exc:
            print(f"Could not publish the POD framebuffer. {exc}", file=sys.stderr)
            return 1
    print(f"POD verified. {panel} 320x240 RGB565. ADS7846 GPIO17 active-low, falling IRQ, "
          "pressure 0 to 1500, plate 60 ohms.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
