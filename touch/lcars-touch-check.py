#!/usr/bin/env python3
"""LCARS 3.0 / NCC-1018 • Argon POD touch check, v1.0.

Use in a terminal on the Zero while the screen is awake. No packages needed.
    /usr/bin/python3 -I -B ~/lcars-touch-check.py

This tool reads a second, nonexclusive event stream for the named resistive
panel. It never grabs input, injects events, requests a service change,
writes a file, or uses the network. It does not read the framebuffer.
Only the final results block is needed for troubleshooting.
"""
import collections
import fcntl
import os
from pathlib import Path
import re
import select
import stat
import struct
import sys

# Linux input.h, for Raspberry Pi OS (32-bit and 64-bit).
EVENT = struct.Struct("@llHHi")
ABSINFO = struct.Struct("@iiiiii")
EV_SYN, EV_KEY, EV_ABS = 0, 1, 3
SYN_REPORT, SYN_DROPPED = 0, 3
X, Y, PRESSURE = 0, 1, 24
TOUCH, LEFT = 0x14A, 0x110
PANEL = re.compile(r"(?:ads[ -]?784[356]|xpt[ -]?2046|tsc[ -]?2046)", re.I)
TABS = ("OPS", "ENG", "TAC", "COM", "AST", "LOG")
# Two passes. If the previous attempt failed, skip a target already selected.
PLAN = ("OPS", "COM", "ENG", "AST", "TAC", "LOG",
        "ENG", "LOG", "COM", "TAC", "OPS", "AST")
CONFIG = Path("/opt/argon-lcars/config.py")


class CheckError(Exception):
    pass


def request(code, size):
    return (2 << 30) | (size << 16) | (ord("E") << 8) | code


def query(fd, code, size):
    data = bytearray(size)
    fcntl.ioctl(fd, request(code, size), data, True)
    return data


def bit(data, key):
    return bool(data[key // 8] & (1 << (key % 8)))


def axis(fd, code):
    return ABSINFO.unpack(query(fd, 0x40 + code, ABSINFO.size))


def find_panel(root=Path("/sys/class/input")):
    hits = []
    for node in root.glob("event[0-9]*"):
        if not re.fullmatch(r"event[0-9]+", node.name):
            continue
        try:
            name = (node / "device/name").read_text(errors="replace").strip()
            if PANEL.search(name):
                hits.append(node.name)
        except OSError:
            continue
    if not hits:
        raise CheckError("No ADS7846-compatible POD panel found. No input device was opened.")
    if len(hits) != 1:
        raise CheckError("Multiple possible POD panels found. No input device was opened.")
    return hits[0]


def open_panel(node):
    fd = os.open("/dev/input/" + node, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    try:
        if not stat.S_ISCHR(os.fstat(fd).st_mode):
            raise CheckError("Expected a Linux touch device.")
        name = bytes(query(fd, 6, 128)).split(b"\0")[0].decode(errors="ignore")
        if not PANEL.search(name):
            raise CheckError("Touch panel changed while connecting. Try again.")
        keys = query(fd, 0x20 + EV_KEY, 64)
        axes = query(fd, 0x20 + EV_ABS, 8)
        if not bit(keys, TOUCH) or not all(bit(axes, c) for c in (X, Y, PRESSURE)):
            raise CheckError("The selected panel does not report single-touch X, Y and pressure.")
        return fd
    except BaseException:
        os.close(fd)
        raise


def rotation():
    # Same orientation as the application. Never execute or print config.
    try:
        with CONFIG.open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                found = re.fullmatch(r"\s*ROTATE_DEGREES\s*=\s*(-?\d{1,3})\s*(?:#.*)?", line.strip())
                if found and int(found[1]) % 90 == 0:
                    return int(found[1]) % 360
    except OSError:
        pass
    return None


def project(raw_x, raw_y, angle):
    x = min(319, max(0, round((raw_y-115.0)/(3700.0-115.0)*319)))
    y = min(239, max(0, round((3865.0-raw_x)/(3865.0-155.0)*239)))
    if angle == 180:
        return 319-x, 239-y
    if angle in (90, 270):
        u, v = x*240//320, y*320//240
        return (319-v, u) if angle == 90 else (v, 239-u)
    return x, y


def tab_at(x, y):
    if 4 <= x < 60:
        row, within = divmod(y-34, 33)
        if 0 <= row < 6 and within < 30:
            return TABS[row]
    return "outside"


def upper_median(nums):
    v = sorted(nums)
    return v[len(v)//2]


class Trial:
    """Replay the stock 3.0 touch filter on this reader's event stream."""
    def __init__(self, axes, angle):
        self.axes = dict(axes)
        self.angle = angle
        self.down = self.up = self.seen = self.frames = 0
        self.drop = self.incomplete = False
        self.start = self.duration = self.last = self.peak = None
        self.good = collections.deque(maxlen=8)
        self.points = []

    def event(self, sec, usec, kind, code, value):
        if kind == EV_SYN and code == SYN_DROPPED:
            self.drop = True
        if self.drop:
            return
        if kind == EV_ABS and code in self.axes:
            self.axes[code] = value
            self.seen += 1
        elif kind == EV_KEY and code in (TOUCH, LEFT):
            t = sec * 1000000 + usec
            if value:
                if self.start is not None:
                    self.incomplete = True
                self.down += 1
                self.start = t
                self.last = None
                self.good.clear()
            else:
                self.up += 1
                if self.start is None:
                    self.incomplete = True
                else:
                    self.duration = max(0, round((t-self.start)/1000))
                    if self.last is None:
                        self.incomplete = True
                    else:
                        raw = tuple(upper_median(p[i] for p in self.good) for i in (0, 1)) if self.good else self.last
                        self.points.append((project(*raw, self.angle), bool(self.good)))
                self.start = None
        elif kind == EV_SYN and code == SYN_REPORT and self.start is not None:
            self.frames += 1
            self.last = self.axes[X], self.axes[Y]
            p = self.axes[PRESSURE]
            self.peak = p if self.peak is None else max(p, self.peak)
            if p >= 8:
                self.good.append(self.last)

    def result(self):
        if self.drop:
            return "overflow"
        if self.down > 1 or self.up > 1:
            return "multiple"
        if not self.down and not self.up:
            return "axes-only" if self.seen else "no-event"
        if self.incomplete or self.start is not None or len(self.points) != 1:
            return "partial"
        return "complete"


def drain(fd, trial=None):
    for _ in range(128):
        try:
            buf = os.read(fd, EVENT.size * 64)
        except BlockingIOError:
            return
        if not buf or len(buf) % EVENT.size:
            raise CheckError("Panel disconnected or returned an incomplete data packet.")
        if trial is not None:
            for packet in EVENT.iter_unpack(buf):
                trial.event(*packet)
    raise CheckError("Too much input. Lift the stylus and restart the test.")


def collect(fd, angle, prompt):
    drain(fd)
    if bit(query(fd, 0x18, 64), TOUCH):
        raise CheckError("The driver still reports a press. Lift off the screen and try again.")
    tr = Trial({key:axis(fd, key)[0] for key in (X, Y, PRESSURE)}, angle)
    print(prompt, end="", flush=True)
    while True:
        ready, _, _ = select.select([fd, sys.stdin], [], [])
        if fd in ready:
            drain(fd, tr)
        if sys.stdin not in ready:
            continue
        answer = sys.stdin.readline()
        if not answer:
            return None, "q"
        drain(fd, tr)
        answer = answer.strip().lower()
        if answer in ("", "y", "n", "w", "s", "q"):
            return tr, answer
        print("Enter = opened, n = no change, w = wrong tab, s = skip, q = finish.  ", end="", flush=True)


def summary(node, limits, angle, records):
    def fmt(value):
        return str(value) if value is not None else "-"
    print("\n--- LCARS TOUCH CHECK 1.0 / NCC-1018 ---")
    print("Panel", node, "  Rotation", angle if angle is not None else "0 assumed",
          "  ABS_PRESSURE min/max", f"{limits[1]}/{limits[2]}")
    print("Tab  Seen    Linux      D/U   ms   Peak   XY       Map      Filter")
    opened = good = matches = no_events = 0
    for tab, answer, tr in records:
        status = tr.result()
        observed = {"n":"missed", "w":"wrong"}.get(answer, "opened")
        opened += observed == "opened"
        no_events += status == "no-event"
        point = mapped = filt = "-"
        if status == "complete":
            good += 1
            (x, y), strong = tr.points[0]
            point = f"{x},{y}"
            mapped = tab_at(x, y)
            matches += mapped == tab
            filt = "median" if strong else "fallback"
        count = f"{tr.down}/{tr.up}"
        print(f"{tab:4} {observed:7} {status:10} {count:4} {fmt(tr.duration):>4}   "
              f"{fmt(tr.peak):>4}   {point:8} {mapped:8} {filt}")
    print(f"Attempts {len(records)} | Opened {opened} | No event {no_events} | "
          f"Complete {good} | Mapped to intended tab {matches}")
    print("D/U = press/release count. ms = contact time. Peak = raw pressure code.")
    print("XY and Map estimate the stock 3.0 app's selection from Linux events.")
    print("--- END TOUCH CHECK ---")


def main():
    if not sys.stdin.isatty():
        print("Use an interactive terminal on the Zero or ssh -t.")
        return 1
    records = []
    try:
        node = find_panel()
        fd = open_panel(node)
    except PermissionError:
        print("Permission denied reading the panel. On the Zero, run")
        print("sudo /usr/bin/python3 -I -B ~/lcars-touch-check.py")
        return 1
    except (CheckError, OSError) as exc:
        print(exc)
        return 1
    try:
        angle = rotation()
        limits = axis(fd, PRESSURE)
        print("NCC-1018   /   12 single taps   /   read-only touch check")
        print("Keep LCARS running and awake. Start on LOG. No alerts or Settings.")
        print("Tap the center of the named left tab ONCE. Lift, wait one second,")
        print("then answer on the keyboard. Count a miss even if a second tap would work.")
        print("Enter = it opened, n = no change, w = wrong page. Confirm letters with Enter.")
        print("s = skip if the tab is already active or you accidentally tapped twice.")
        print("q = finish early. Pause the test if an alert or the carousel interrupts.")
        input("\nWhen LOG is on screen, lift off the panel and press Enter to begin. ")
        try:
            for i, tab in enumerate(PLAN, 1):
                trial, answer = collect(fd, angle, f"{i:2d}/12  Tap {tab} once   [Enter / n / w / s / q]  ")
                if answer == "q":
                    break
                if answer != "s":
                    records.append((tab, answer, trial))
        except (CheckError, OSError) as exc:
            print("\nTest stopped.", exc)
        except KeyboardInterrupt:
            print("\nEnded early.")
        if records:
            summary(node, limits, angle, records)
        else:
            print("No attempts recorded.")
        return 0
    finally:
        os.close(fd)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled.")
    except OSError as exc:
        print("Panel read failed.", exc)
        sys.exit(1)
