#!/usr/bin/env python3
"""LCARS NCC-1018 | Argon POD on Pi Zero 2 W | touch polarity 1.0

    sudo /usr/bin/python3 -I -B ~/lcars-pod-touch.py check
    sudo /usr/bin/python3 -I -B ~/lcars-pod-touch.py apply
    sudo /usr/bin/python3 -I -B ~/lcars-pod-touch.py undo

Default is a read-only check. No packages, network, service or GPIO writes.
No automatic reboot. 'apply' saves the current tft9341.dtbo beside it as
tft9341.dtbo.ncc1018-backup. It only changes the ADS7846 pen GPIO flag.
'undo' works without a live touchscreen, and requires an exact match to
the expected patched version. Keep the backup for recovery from another Pi.
"""
import argparse
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import re
import stat
import struct
import subprocess
import sys
import tempfile

PENS = (b'pendown-gpio', b'pendown-gpios')
MAX_SIZE = 1024 * 1024
NAME = 'tft9341.dtbo'
BACKUP = NAME + '.ncc1018-backup'


class Stop(Exception):
    pass


def require(ok, message):
    if not ok:
        raise Stop(message)


def read_file(path):
    st = path.lstat()
    require(stat.S_ISREG(st.st_mode) and 0 < st.st_size <= MAX_SIZE,
            f"Expected a small regular file at {path}.")
    return path.read_bytes()


def fdt_nodes(blob):
    """Read FDT v17 node properties and their exact byte positions, no recompile."""
    require(len(blob) >= 56, "Truncated overlay.")
    magic, size, off, names, reserve, version, compat, _, nlen, slen = struct.unpack_from('>10I', blob)
    end = off + slen
    require(magic == 0xd00dfeed and version == 17 and compat <= 17
            and 40 <= reserve <= off - 16 and off % 4 == 0 and slen % 4 == 0
            and off < end <= names < names+nlen <= size <= len(blob),
            "Unrecognized or damaged device tree header.")
    strings = blob[names:names+nlen]
    nodes = {}
    stack = []
    while off < end:
        token, = struct.unpack_from('>I', blob, off)
        off += 4
        if token == 1:
            z = blob.find(b'\0', off, end)
            require(z >= off, "Incomplete node name.")
            name = blob[off:z]
            require((bool(stack) == bool(name)) and b'/' not in name, "Invalid node.")
            stack.append(name)
            key = tuple(stack)
            require(key not in nodes, "Duplicate node.")
            nodes[key] = {}
            off = (z + 4) & ~3
        elif token == 2:
            require(stack, "Unbalanced nodes.")
            stack.pop()
        elif token == 3:
            require(stack and off + 8 <= end, "Truncated property.")
            length, nameoff = struct.unpack_from('>II', blob, off)
            off += 8
            z = strings.find(b'\0', nameoff)
            require(z > nameoff and off+length <= end, "Invalid property.")
            name = strings[nameoff:z]
            props = nodes[tuple(stack)]
            require(name not in props, "Duplicate property.")
            props[name] = (blob[off:off+length], off)
            off = (off + length + 3) & ~3
        elif token == 4:
            continue
        elif token == 9:
            require(not stack and nodes and off == end, "Invalid end marker.")
            return nodes
        else:
            raise Stop("Invalid device tree token.")
    raise Stop("No end marker.")


def panel(props):
    require(b'ti,ads7846' in props.get(b'compatible', b'').split(b'\0'),
            "Expected the ti,ads7846 controller.")
    require(props.get(b'reg') == struct.pack('>I', 1), "Unexpected SPI chip select.")
    require(props.get(b'interrupts') == struct.pack('>II', 17, 2)
            and b'interrupts-extended' not in props, "Expected falling-edge IRQ on GPIO17.")
    for prop, expected in ((b'ti,pressure-max', 1500), (b'ti,x-plate-ohms', 60)):
        raw = props.get(prop, b'')
        require(len(raw) in (2, 4) and int.from_bytes(raw, 'big') == expected,
                f"Expected {prop.decode()}={expected}.")
    found = [k for k in PENS if k in props]
    require(len(found) == 1 and len(props[found[0]]) == 12, "Unexpected pen GPIO property.")
    key = found[0]
    _, pin, flags = struct.unpack('>III', props[key])
    require(pin == 17 and flags in (0, 1), "Unexpected pen GPIO or flags.")
    return key, flags


def inspect_overlay(blob):
    nodes = fdt_nodes(blob)
    matches = [(path, p) for path, p in nodes.items()
               if b'__overlay__' in path and b'ti,ads7846' in p.get(b'compatible', (b'',))[0].split(b'\0')]
    require(len(matches) == 1, "Expected exactly one ADS7846 overlay node.")
    path, p = matches[0]
    key, flags = panel({k: v[0] for k, v in p.items()})
    position = p[key][1] + 11
    require(blob[position] == flags, "Flag position mismatch.")
    return key, flags, position


def corrected(blob):
    key, flags, pos = inspect_overlay(blob)
    require(flags == 0, "Source must have active-high GPIO17.")
    result = blob[:pos] + b'\x01' + blob[pos+1:]
    require(inspect_overlay(result) == (key, 1, pos)
            and len(blob) == len(result)
            and sum(a != b for a, b in zip(blob, result)) == 1, "One-byte verification failed.")
    return result


def boot_overlay(root):
    candidates = [root / 'boot/firmware/overlays' / NAME, root / 'boot/overlays' / NAME]
    present = [p for p in candidates if p.exists()]
    require(present, "Cannot locate the Argon tft9341 overlay.")
    require(all(p.samefile(present[0]) for p in present), "Two different Argon overlays found.")
    require(not present[0].is_symlink(), "Overlay file itself is a symlink.")
    return present[0]


def check_live(root, overlay):
    model = (root/'proc/device-tree/model').read_bytes()
    require(model.startswith(b'Raspberry Pi Zero 2 W'), "Expected a Raspberry Pi Zero 2 W.")
    firmware = root/'boot/firmware'
    cfg = firmware/'config.txt' if (firmware/'config.txt').is_file() else root/'boot/config.txt'
    conf = cfg.read_bytes()
    settings = [line.split(b'#', 1)[0].strip() for line in conf.splitlines()]
    lines = [line for line in settings if re.match(rb'dtoverlay\s*=\s*tft9341(?:[,:]|$)', line)]
    require(len(lines) == 1, "Expected one tft9341 line in the boot configuration.")
    require(not any(re.match(rb'(?:overlay_prefix|os_prefix)\s*=\s*\S', s) for s in settings),
            "Custom firmware paths need manual review.")
    require((cfg.parent/'overlays'/NAME).samefile(overlay), "Unexpected firmware path.")
    n = root/'sys/bus/spi/devices/spi0.1/of_node'
    props = {}
    for k in PENS + (b'compatible', b'reg', b'interrupts', b'interrupts-extended',
                     b'ti,pressure-max', b'ti,x-plate-ohms'):
        path = n / k.decode()
        if path.is_file():
            props[k] = path.read_bytes()
    return panel(props)


def sanity(blob):
    # Independent structural check on Pis with the device tree compiler.
    if Path('/usr/bin/dtc').is_file():
        result = subprocess.run(['/usr/bin/dtc', '-I', 'dtb', '-O', 'dts', '-o', '-', '-'],
                                input=blob, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                timeout=6, env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'})
        require(result.returncode == 0, "Device tree compiler rejected the overlay.")


def sync_dir(parent):
    fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        try:
            os.fsync(fd)
        except OSError:
            os.sync()
    finally:
        os.close(fd)


def write_checked(f, data):
    require(f.write(data) == len(data), "Incomplete write.")
    f.flush()
    os.fsync(f.fileno())


def save_backup(path, data):
    try:
        f = path.open('xb')
    except FileExistsError:
        require(read_file(path) == data, "Existing backup is different. It was preserved.")
    else:
        with f:
            write_checked(f, data)
        sync_dir(path.parent)
    require(read_file(path) == data, "Backup verification failed.")
    print("Verified backup", path)


def install(path, before, after, backup, original):
    # Same-directory replacement. Never truncate a live boot file.
    with tempfile.NamedTemporaryFile(prefix='ncc1018-', suffix='.tmp', dir=path.parent,
                                     delete=False) as stage:
        tmp = Path(stage.name)
        try:
            mode = stat.S_IMODE(path.lstat().st_mode) & 0o777
            if stat.S_IMODE(os.fstat(stage.fileno()).st_mode) != mode:
                os.fchmod(stage.fileno(), mode)
            write_checked(stage, after)
            stage.close()
            require(read_file(tmp) == after, "Staged copy did not verify.")
            require(read_file(path) == before and read_file(backup) == original,
                    "Overlay or backup changed during staging.")
            os.replace(tmp, path)
            sync_dir(path.parent)
            require(read_file(path) == after, "Final verification failed. Check the backup.")
        finally:
            tmp.unlink(missing_ok=True)


@contextmanager
def directory_lock(parent, action):
    fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        mode = fcntl.LOCK_SH if action == 'check' else fcntl.LOCK_EX
        fcntl.flock(fd, mode | fcntl.LOCK_NB)
        yield
    finally:
        os.close(fd)


def run(root, action):
    path = boot_overlay(root)
    backup = path.with_name(BACKUP)
    with directory_lock(path.parent, action):
        current = read_file(path)
        key, flag, _ = inspect_overlay(current)
        print(f"Boot overlay {path} | {key.decode()} | GPIO17 active-{'low' if flag else 'high'}")
        if action == 'undo':
            old = read_file(backup)
            patched = corrected(old)
            if current == old:
                print("The saved original is already on disk.")
                return
            require(current == patched, "Overlay has changed since the fix. Refusing to overwrite it.")
            sanity(old)
            install(path, current, old, backup, old)
            print("RESTORED. Original overlay verified. Reboot to load it.")
            return
        livekey, liveflag = check_live(root, path)
        require(livekey == key, "Live and boot pen property names differ.")
        print(f"Live GPIO17 active-{'low' if liveflag else 'high'} | falling IRQ | pressure 1500 | plate 60")
        if flag:
            if liveflag:
                print("Active-low already loaded. Run the touch signal check.")
            else:
                print("Disk is active-low, live is active-high. No further changes made.")
                if backup.exists() and corrected(read_file(backup)) == current:
                    print("Backup and one-byte patch verified. If already rebooted, report the mismatch.")
            return
        require(liveflag == 0, "Live polarity differs from the boot file. Review before changing.")
        new = corrected(current)
        sanity(current)
        sanity(new)
        if backup.exists() or backup.is_symlink():
            require(read_file(backup) == current, "Existing backup is different. It was preserved.")
        if action == 'check':
            print("Eligible for a one-byte polarity change. Check only. No changes made.")
            return
        save_backup(backup, current)
        install(path, current, new, backup, current)
        print("READY TO REBOOT. Verified one byte changed. GPIO17 will be active-low.")
        print("No automatic reboot. Use sudo reboot when a short Pi-hole outage is OK.")


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description="NCC-1018 Argon POD GPIO17 polarity check and repair")
    parser.add_argument('action', nargs='?', default='check', choices=('check', 'apply', 'undo'))
    action = parser.parse_args().action
    try:
        require(action == 'check' or os.geteuid() == 0, "Use sudo to apply or undo.")
        run(Path('/'), action)
    except (Stop, OSError, subprocess.SubprocessError, struct.error, KeyboardInterrupt) as exc:
        sys.exit(f"STOP. Do not reboot. Share this message. {exc}")
