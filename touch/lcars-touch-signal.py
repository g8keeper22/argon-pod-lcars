#!/usr/bin/env python3
"""NCC-1018 / Argon POD touch signal check. Run on the Pi Zero 2 W.

    /usr/bin/python3 -I -B ~/lcars-touch-signal.py

Read-only: does not change LCARS, the GPIO setup, device tree or services.
Reads the touchscreen without taking exclusive control. Optional pinctrl
'get' snapshots and per-device counters can be unavailable on some kernels.
No coordinates, system identifiers, other input streams or logs are saved.
"""
import subprocess
import time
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
SYN_DROPPED = 3
X, Y, PRESSURE = 0, 1, 24
TOUCH = 0x14A
PANEL = re.compile(r"(?:ads[ -]?784[356]|xpt[ -]?2046|tsc[ -]?2046)", re.I)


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


def read(path):
    try:
        return path.read_bytes()
    except OSError:
        return b""


def cells(node, key):
    raw = read(node / key) if node else b""
    if not raw or len(raw) % 4:
        return ()
    return struct.unpack(">" + "I" * (len(raw) // 4), raw)


def prop(node, key):
    raw = read(node / key) if node else b""
    return int.from_bytes(raw, "big") if len(raw) in (2, 4) else "-"


def locate(event, root=Path("/sys/class/input"), devices=Path("/sys/bus/spi/devices")):
    # Only the panel's own SPI device. The parent bus also carries LCD traffic.
    input_path = (root / event / "device").resolve()
    for parent in input_path.parents:
        if re.fullmatch(r"spi\d+\.\d+", parent.name):
            return parent
    matches = [d for d in devices.glob("spi*.*")
               if re.fullmatch(r"spi\d+\.\d+", d.name)
               and PANEL.search(read(d / "of_node/compatible").decode(errors="ignore"))]
    return matches[0] if len(matches) == 1 else None


def describe(spi):
    node = spi / "of_node" if spi else None
    gpio = cells(node, "pendown-gpios") or cells(node, "pendown-gpio")
    irq = cells(node, "interrupts")
    ext = cells(node, "interrupts-extended")
    if len(ext) == 3:
        irq = ext[1:]
    pin = None
    pen = "unknown"
    if len(gpio) == 3:
        _, pin, flag = gpio
        pen = f"GPIO{pin} active-{'low' if flag & 1 else 'high'} (flags {flag})"
    trigger = "unknown"
    if len(irq) == 2:
        edge = {1: "rising", 2: "falling", 3: "both", 4: "high", 8: "low"}
        trigger = f"{irq[0]} {edge.get(irq[1], irq[1])}"
    info = [f"Pen {pen} | IRQ spec {trigger}",
            "DT " + " ".join(f"{k}={prop(node, 'ti,'+k)}" for k in
               ("pressure-max", "x-plate-ohms", "debounce-max", "debounce-tol", "debounce-rep"))]
    return pin, info


def level(pin):
    # GPIO numbering for a Pi Zero 2 W. Never claim, switch or pull a pin.
    if pin is None or not 0 <= pin <= 27:
        return "-"
    for binary in ("/usr/bin/pinctrl", "/usr/bin/raspi-gpio"):
        if not os.path.isfile(binary):
            continue
        try:
            res = subprocess.run([binary, "get", str(pin)], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                 timeout=0.24, env={"LC_ALL": "C", "PATH": "/usr/bin:/bin"})
        except (OSError, subprocess.TimeoutExpired):
            continue
        if res.returncode == 0:
            m = re.search(rb"\|\s*(hi|lo)\b|\blevel=([01])\b", res.stdout, re.I)
            if m:
                return "H" if (m[1] or m[2]).lower() in (b"hi", b"1") else "L"
    return "-"


def irq_count(path=Path("/proc/interrupts")):
    lines = read(path).decode(errors="ignore").splitlines()
    count = len(re.findall(r"\bCPU\d+\b", lines[0])) if lines else 0
    if not count:
        return None
    hits = []
    for line in lines[1:]:
        if not PANEL.search(line) or not re.match(r"^\s*\d+:", line):
            continue
        nums = line.split(":", 1)[1].split()[:count]
        if len(nums) == count and all(n.isdecimal() for n in nums):
            hits.append(sum(map(int, nums)))
    return hits[0] if len(hits) == 1 else None


def messages(spi):
    val = read(spi / "statistics/messages").strip() if spi else b""
    return int(val) if val.isdigit() else None


def delta(a, b):
    return "-" if a is None or b is None or b < a else str(b - a)


class Events:
    def __init__(self):
        self.start = None
        self.ms = []
        self.dropped = self.unpaired = False
        self.reset()

    def reset(self):
        self.down = self.up = self.axes = 0
        self.peak = None

    def event(self, sec, usec, kind, code, val):
        if kind == EV_SYN and code == SYN_DROPPED:
            self.dropped = True
        if self.dropped:
            return
        if kind == EV_KEY and code == TOUCH and val in (0, 1):
            stamp = sec * 1_000_000 + usec
            if val:
                self.down += 1
                if self.start is not None:
                    self.unpaired = True
                self.start = stamp
            else:
                self.up += 1
                if self.start is not None and stamp >= self.start:
                    self.ms.append(round((stamp - self.start) / 1000))
                else:
                    self.unpaired = True
                self.start = None
        elif kind == EV_ABS and code in (X, Y, PRESSURE):
            self.axes += 1
            if code == PRESSURE:
                self.peak = val if self.peak is None else max(val, self.peak)


def listen(fd, events, until):
    while True:
        remaining = until - time.monotonic()
        if remaining <= 0 or not select.select([fd], [], [], remaining)[0]:
            break
        drain(fd, events)
    drain(fd, events)


STEPS = (
    ("Rest", 2, "Hands OFF the screen. Wait for HOLD."),
    ("OPS", 4, "HOLD the OPS tab on the left. Keep holding until LIFT."),
    ("Lift1", 3, "LIFT now. Leave the screen alone until the next HOLD."),
    ("CPU", 4, "HOLD the middle of the CPU LOAD bar. Keep holding until LIFT."),
    ("Lift2", 2, "LIFT now. Leave the screen alone."),
)


def capture(fd, spi, pin):
    e = Events()
    out = ["Phase   sec  Pin   IRQ    SPI  last1s   D/U  axes  peak"]
    drain(fd)
    initially_down = bit(query(fd, 0x18, 64), TOUCH)
    last_irq, last_spi = irq_count(), messages(spi)
    for name, sec, cue in STEPS:
        e.reset()
        print(cue, flush=True)
        end = time.monotonic() + sec
        listen(fd, e, end - 1.0)
        late = messages(spi)
        a = level(pin)
        listen(fd, e, end - 0.5)
        b = level(pin)
        listen(fd, e, end)
        irq, tx = irq_count(), messages(spi)
        peak = "-" if e.peak is None else str(e.peak)
        out.append(f"{name:<6} {sec:>3}   {a+b} {delta(last_irq, irq):>5} "
                   f"{delta(last_spi, tx):>6} {delta(late, tx):>7} "
                   f"{e.down:>3}/{e.up:<2} {e.axes:>4} {peak:>5}")
        last_irq, last_spi = irq, tx
    out.append("Linux contact ms = " + (", ".join(map(str, e.ms[:12])) or "none")
               + (" (first 12)" if len(e.ms) > 12 else ""))
    if initially_down:
        out.append("WARNING Linux already reported a press before the first cue.")
    if e.dropped:
        out.append("WARNING input overflow. Event counts incomplete.")
    if e.unpaired or e.start is not None:
        out.append("WARNING unmatched press or release.")
    out.append("Pin = two H/L snapshots. IRQ = interrupts. SPI = touch messages.")
    out.append("last1s = SPI in final second. D/U = presses/releases. - = unavailable.")
    return out


def main():
    event = find_panel()
    spi = locate(event)
    pin, info = describe(spi)
    fd = open_panel(event)
    try:
        lo, hi = axis(fd, PRESSURE)[1:3]
        print("NCC-1018 touch signal check. About 15 seconds.")
        print("Use button 1 or 4 to bring up OPS. Keep LCARS running.")
        print("Two holds, same gentle pressure. No page change is expected.")
        print("If a page changes or an alert appears, lift off and press Ctrl+C.")
        input("When OPS is visible, hands off the screen and press Enter on the keyboard. ")
        rows = capture(fd, spi, pin)
    finally:
        os.close(fd)
    print("\n--- LCARS TOUCH SIGNAL 1.0 / NCC-1018 ---")
    print(f"Kernel {os.uname().release} | {event} | {spi.name if spi else '-'} | pressure {lo}/{hi}")
    print(*info, *rows, sep="\n")
    print("--- END TOUCH SIGNAL ---")


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nStopped.")
    except PermissionError:
        sys.exit("No permission to read the panel. Run with sudo /usr/bin/python3 -I -B ~/lcars-touch-signal.py")
    except (CheckError, OSError) as exc:
        sys.exit(f"Check stopped. {exc}")
