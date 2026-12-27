"""Operations. The right hand column shares a baseline across all five gauges."""
import math

import pygame
import lcars_theme as t


def _number(value):
    if isinstance(value, (float, int)) and math.isfinite(value):
        return value
    return None


def _severity(value, warning=60, critical=85):
    if value is None:
        return 0
    return 2 if value >= critical else 1 if value >= warning else 0


def _trend(surface, y, recent, baseline):
    if recent is None or baseline is None:
        return
    if recent > baseline * 1.15:
        pygame.draw.polygon(surface, t.SCARLET, [(250, y+13), (254, y+6), (258, y+13)])
    elif recent < baseline * .85:
        pygame.draw.polygon(surface, t.BLUE, [(250, y+6), (254, y+13), (258, y+6)])
    else:
        pygame.draw.rect(surface, t.PEACH, (250, y+8, 8, 3))


def _network(surface, x, title, speed, color):
    is_up = title == "UP"
    value = "N/A" if speed is None else f"{speed:.1f} Mbps"
    wide = len(value) >= 10 and not is_up
    t.label(surface, x, 202, title, 12 if wide else 14, color, max_w=22 if wide else 27, cache=True)
    t.label(surface, x+75, 202, value, 13, t.PEACH, "right",
            max_w=56 if is_up else 50 if wide else 45, mixed=True)
    # 10 Mbps spans the ten segments. The readout continues beyond full scale.
    t.meter(surface, x, 209, 75, 8, min(100, max(0, speed or 0)*10), color, blocks=10)


def draw(surface, content_rect, hub_state):
    system = hub_state.get("system") or {}
    cpu = _number(system.get("cpu_pct"))
    ram = _number(system.get("ram_pct"))
    disk = _number(system.get("disk_pct"))
    temp = _number(system.get("temp_c"))
    temp_f = _number(system.get("temp_f"))
    if temp is None and temp_f is not None:
        temp = (temp_f - 32) / 1.8
    if temp_f is None and temp is not None:
        temp_f = temp * 1.8 + 32
    thermal = min(100, max(0, (temp-30)*2)) if temp is not None else None
    loads = system.get("load_avg")
    loads = loads if isinstance(loads, (list, tuple)) else ()
    load = _number(loads[0]) if loads else None
    baseline = _number(loads[2]) if len(loads) > 2 else None
    cores = _number(system.get("cpu_count"))
    load_pct = min(100, 100*load/cores) if load is not None and cores and cores > 0 else None

    # A full disk has different thresholds from CPU, memory, temperature and load.
    severity = max(_severity(cpu), _severity(ram), _severity(disk, 90, 97),
                   _severity(thermal), _severity(load_pct))
    status = ("NOMINAL", "ELEVATED", "CRITICAL")[severity]
    if not severity and any(n is None for n in (cpu, ram, disk)):
        status = "PENDING"
    status_color = (t.BLUE, t.AMBER, t.SCARLET)[severity]
    avail = _number(system.get("ram_available"))
    total = _number(system.get("ram_total"))
    if avail is None and total and ram is not None:
        avail = max(0, total * (1 - ram / 100))
    used = _number(system.get("disk_used"))
    capacity = _number(system.get("disk_total"))
    storage = (f"{used / 2**30:.1f} / {capacity / 2**30:.1f} GB"
               if used is not None and capacity else "N/A")
    rows = (
        ("CPU LOAD", cpu, t.ORANGE, "SYSTEM " + status),
        ("MEMORY", ram, t.LAVENDER, None),
        ("STORAGE", disk, t.PEACH, storage),
        ("CORE TEMP", thermal, t.PERIWINKLE, f"{temp_f:.0f}°F" if temp_f is not None else "N/A"),
        ("SYSTEM LOAD", load_pct, t.SALMON, f"{load:.2f} / {cores} CORES" if load_pct is not None else "N/A"),
    )
    for i, (title, value, color, detail) in enumerate(rows):
        y = 30 + 31*i
        t.label(surface, 70, y+14, title, 17, color, cache=True)
        if i == 1 and avail is not None:
            t.label(surface, 188, y+14, f"{avail/2**20:.0f}", 14, t.LIGHT, "right", max_w=44)
            t.label(surface, 208, y+14, "MiB", 13, t.LIGHT, "right", mixed=True, cache=True)
            t.label(surface, 258, y+14, "AVAILABLE", 14, t.LIGHT, "right", max_w=47, cache=True)
        else:
            x = 245 if i == 4 else 258
            t.label(surface, x, y+14, detail or "N/A", 14, status_color if i == 0 else t.LIGHT,
                    "right", max_w=x-149)
        if i == 4:
            _trend(surface, y, load, baseline)
        percent = f"{value:.1f}%" if value is not None else "N/A"
        level = _severity(value, 90, 97) if i == 2 else _severity(value)
        fill = (color, t.AMBER, t.SCARLET)[level]
        t.label(surface, 316, y+20, percent, 20, fill, "right", max_w=53)
        t.meter(surface, 70, y+18, 188, 7, min(100, max(0, value or 0)), fill)

    t.cap(surface, 70, 188, 82, 30, t.PEACH)
    count = system.get("proc_count")
    count = "N/A" if count is None else str(count)
    wide = len(count) > 3
    t.label(surface, 78, 208, "PROCESSES", 13, t.BLACK, max_w=39 if wide else 44, cache=True)
    t.label(surface, 147, 209, count, 15 if wide else 18, t.BLACK, "right", max_w=28 if wide else 23)
    network = system.get("network") or {}
    if network:
        _network(surface, 159, "UP", _number(network.get("up_mbps")), t.LAVENDER)
        _network(surface, 241, "DOWN", _number(network.get("down_mbps")), t.BLUE)
    else:
        t.label(surface, 237, 208, "NETWORK  /  MEASURING", 15, t.BLUE, "center", cache=True)
