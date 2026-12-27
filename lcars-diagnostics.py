#!/usr/bin/env python3
"""Argon POD LCARS diagnostics for a Pi Zero 2 W with local Pi-hole.

Run on the Pi in a writable directory as your normal user.
    /usr/bin/python3 lcars-diagnostics.py --guided
    /usr/bin/python3 lcars-diagnostics.py --overnight
Run exactly the same command on each release. Attach the dated TXT file.
For a numeric comparison add --baseline <earlier-report.txt> on a later run.

The default run watches the existing services for 180 seconds. First leave
the Pi untouched. Then the isolated tests run. Guided prompts are optional.
No installs, credential use, framebuffer access, service changes or reboot.
A small number of test requests go to local Pi-hole if detected. Its own log
may record them. Use --no-probes to skip. No results are transmitted.
Time series and summaries never include machine names, IPs, DNS history,
location, paths, credentials, response bodies, process lists or system logs.

A successful test status means that the measurement ran, not that the
result is desirable. Missing counters are explicitly unavailable.
Linux, Python 3.9+. Uses standard library modules and optional Pygame/NumPy.
The font at the bottom is data for the offscreen test. Its license follows.
"""
import argparse
import datetime as dt
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import statistics
import subprocess
import sys
import tempfile
import time

TOOL_VERSION = "1.1"
LABEL = "NCC-1018"
UNITS = {"lcars": "argon-lcars.service", "pihole": "pihole-FTL.service"}
PROC = Path("/proc")
SYS = Path("/sys")
TICKS = os.sysconf("SC_CLK_TCK")
PAGE_KIB = os.sysconf("SC_PAGE_SIZE") / 1024
VERSION_FMT = r"[0-9]{1,3}(?:\.[0-9]{1,3}){1,2}(?:[-.]?(?:rc|beta|alpha)[0-9]{0,3})?"


def note(s):
    print(s, flush=True)


def read(path, limit=65536):
    try:
        with Path(path).open("r", encoding="utf-8", errors="replace") as f:
            return f.read(limit)
    except OSError:
        return ""


def uint(value):
    value = str(value).strip()
    return int(value) if re.fullmatch(r"[0-9]{1,23}", value) else None


def fields(path, keys):
    out = {}
    for row in read(path).splitlines():
        parts = row.split()
        if len(parts) >= 2:
            k = parts[0].rstrip(":")
            if k in keys:
                v = uint(parts[1])
                if v is not None:
                    out[k] = v
    return out


def first_line(cmd, timeout=2):
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           stdin=subprocess.DEVNULL, timeout=timeout, check=False,
                           text=True, errors="replace", env=dict(os.environ, LC_ALL="C"))
        return p.stdout.strip() if not p.returncode else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def setting(path, name, token):
    # Parse a strict literal on a single line. Never import or execute config.
    try:
        with path.open(encoding="utf8", errors="replace") as f:
            matcher = re.compile(r"^\s*" + name + r"\s*=\s*(" + token + r")\s*(?:#.*)?$")
            for i, line in enumerate(f):
                if i > 2000:
                    break
                match = matcher.match(line)
                if match:
                    return match[1].strip("\"'")
    except OSError:
        pass
    return None


def local_pihole(path):
    """Allow loopback checks only for an explicitly local host.

    Compare a numeric LAN address to the Pi's assigned IPv4 addresses.
    No host name lookups or packets to the LAN. Never return the address.
    """
    host = setting(path, "PIHOLE_HOST", r"""['"](?:localhost|[0-9]{1,3}(?:\.[0-9]{1,3}){3})['"]""")
    if host in ("localhost", "127.0.0.1"):
        return True
    if not host:
        return False
    import ipaddress
    try:
        addr = ipaddress.IPv4Address(host)
        if not any(addr in ipaddress.IPv4Network(lan) for lan in
                   ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")):
            return False
        tool = shutil.which("ip", path="/usr/sbin:/sbin:/usr/bin:/bin")
        if not tool:
            return False
        interfaces = json.loads(first_line([tool, "-j", "-4", "addr", "show"]))
        return any(info.get("family") == "inet" and info.get("local") == host
                   for iface in interfaces for info in iface.get("addr_info", []))
    except (ValueError, TypeError, AttributeError, RecursionError):
        return False


def configuration(root):
    path = root / "config.py"
    cfg = {}
    cfg["app_version"] = setting(path, "APP_VERSION", r"""['"]""" + VERSION_FMT + r"""['"]""")
    for name in ("SCREEN_W", "SCREEN_H", "FPS", "REFRESH_SYSTEM", "REFRESH_PIHOLE",
                 "CAROUSEL_INTERVAL_SEC", "NETWORK_TIMEOUT_SEC", "PIHOLE_PORT"):
        cfg[name] = uint(setting(path, name, r"[0-9]{1,5}"))
    if not cfg["app_version"]:
        v = read(root/"VERSION",80).strip()
        if re.fullmatch(VERSION_FMT,v):
            cfg["app_version"] = v
    cfg["local"] = local_pihole(path)
    cfg["https"] = setting(path,"PIHOLE_USE_HTTPS",r"True|False") == "True"
    cfg["fb"] = setting(path, "FRAMEBUFFER", r"""['"]/dev/fb[0-9]{1,2}['"]""")
    selected = read(Path("/run/argon-lcars-framebuffer"), 80).strip()
    if root == Path("/opt/argon-lcars") and re.fullmatch(r"/dev/fb[0-9]{1,2}", selected):
        cfg["fb"] = selected
    cfg["carousel"] = setting(path, "CAROUSEL_ENABLED", r"True|False")
    cfg["quiet_enabled"] = setting(path, "QUIET_HOURS_ENABLED", r"True|False")
    # Store no schedule or other personal config values in the report.
    try:
        saved = json.loads(read(root / "user_settings.json", 8192))
        if not isinstance(saved, dict):
            saved = {}
    except (ValueError, RecursionError):
        saved = {}
    cycle = saved.get("carousel_interval_sec")
    if type(cycle) is int and 0 < cycle <= 86400:
        cfg["CAROUSEL_INTERVAL_SEC"] = cycle
    for k in ("start", "end"):
        key = "quiet_hours_" + k + "_min"
        value = saved.get(key)
        if type(value) is not int:
            hour = uint(setting(path, "QUIET_HOURS_" + k.upper(), r"\d\d?"))
            value = hour * 60 if hour is not None else None
        cfg[k] = value if value is not None and 0 <= value < 1440 else None
    return cfg


def quiet(cfg):
    if cfg["quiet_enabled"] == "False":
        return False
    a, b = cfg["start"], cfg["end"]
    if None in (a, b) or not cfg["quiet_enabled"]:
        return None
    t = time.localtime()
    m = t.tm_hour * 60 + t.tm_min
    return a <= m < b if a <= b else (m >= a or m < b)


def percentile(values):
    return sorted(values)[math.ceil(len(values)*.95)-1]


def timing_stats(ms):
    if not ms:
        return {"n": 0}
    return {"n": len(ms), "median_ms": round(statistics.median(ms), 5),
            "p95_ms": round(percentile(ms), 5), "max_ms": round(max(ms), 5),
            "mean_ms": round(statistics.fmean(ms), 5)}


def mem():
    return fields(PROC/"meminfo", {"MemAvailable", "MemTotal", "SwapTotal", "SwapFree"})


def cpu():
    try:
        p = read(PROC/"stat", 2048).splitlines()[0].split()
        values = list(map(int,p[1:9]))
        return sum(values), values[3] + values[4]
    except (IndexError, ValueError):
        return None


def throttle():
    cmd = shutil.which("vcgencmd")
    if cmd:
        line = first_line([cmd, "get_throttled"])
        match = re.fullmatch(r"throttled=(0x[0-9a-fA-F]{1,8})", line)
        if match:
            return int(match[1], 16)
    return None


def throttle_info(flags):
    if not flags:
        return {"status":"unavailable", "reason":"vcgencmd missing or inaccessible"}
    active = ["undervoltage", "frequency_capped", "throttled", "temperature_limit"]
    any_seen = 0
    for f in flags:
        any_seen |= f
    def decode(value):
        return [name for i, name in enumerate(active) if value & (1 << i)]
    return {"status":"ok", "sample_count": len(flags), "first_mask":hex(flags[0]),
            "last_mask":hex(flags[-1]), "sampled_active": decode(any_seen),
            "historical_since_boot":decode(flags[-1] >> 16),
            "new_history_flags":decode((flags[-1] & ~flags[0]) >> 16)}


def service(name):
    # One service per request, limiting the properties to numbers and states.
    keys = ("MainPID", "ActiveState", "NRestarts","ActiveEnterTimestampMonotonic",
            "ExecMainStartTimestampMonotonic", "InactiveExitTimestampMonotonic",
            "WorkingDirectory")
    out = first_line(["systemctl", "show", "--no-pager", "-p", ",".join(keys), UNITS[name]])
    props = dict(l.split("=",1) for l in out.splitlines() if "=" in l)
    pid = uint(props.get("MainPID")) or None
    life = props.get("ActiveState")
    if life not in {"active","activating","deactivating","failed","inactive","reloading"}:
        life = "unavailable"
    start = uint(props.get("ExecMainStartTimestampMonotonic"))
    ready = uint(props.get("ActiveEnterTimestampMonotonic"))
    job = uint(props.get("InactiveExitTimestampMonotonic"))
    d = {"systemd":life, "pid_found":bool(pid),"systemd_auto_restarts":uint(props.get("NRestarts")),
         "main_start_after_boot_s":round(start / 1e6,3) if start else None,
         "systemd_activation_ms":round((ready-job)/1e3,2) if ready and job and ready>=job else None}
    return pid, d, props.get("WorkingDirectory","")


def discover_root(explicit, workdir):
    if explicit:
        return Path(explicit).expanduser().resolve()
    if workdir.startswith("/") and (Path(workdir)/"config.py").is_file():
        return Path(workdir)
    return Path("/opt/argon-lcars")


def proc_read(pid, pss=False):
    if not pid:
        return {}
    base = PROC/str(pid)
    stat = read(base/"stat").rpartition(") ")[2].split()
    if len(stat) < 22:
        return {}
    try:
        out = {"start":int(stat[19]), "ticks":int(stat[11])+int(stat[12]),
               "threads":int(stat[17])}
    except ValueError:
        return {}
    m = fields(base/"status", {"VmRSS","RssAnon","VmHWM","VmSwap"})
    for k, v in [("VmRSS","rss_mib"),("RssAnon","anon_mib"),("VmHWM","lifetime_hwm_mib"),
                 ("VmSwap","swap_mib")]:
        if k in m:
            out[v] = m[k]/1024
    if pss:
        p = fields(base/"smaps_rollup", {"Pss"}).get("Pss")
        if p is not None:
            out["pss_mib"] = p/1024
    return out


def framebuffer(cfg):
    # Passive sysfs counters for the display's own SPI device only.
    name = Path(cfg["fb"] or "/dev/fb0").name
    base = SYS/"class/graphics"/name
    info = {"framebuffer_present":base.is_dir(),
            "bits_per_pixel":uint(read(base/"bits_per_pixel")),
            "line_bytes":uint(read(base/"stride"))}
    size = read(base/"virtual_size").strip()
    if re.fullmatch(r"\d{1,5},\d{1,5}",size):
        info["virtual_pixels"] = size.replace(",", "x")
    dev = base/"device"
    counter = None
    try:
        if dev.exists():
            node = dev.resolve()
            for target in (node, *node.parents):
                if re.fullmatch(r"spi[0-9]+\.[0-9]+",target.name):
                    testfile = target/"statistics/bytes_tx"
                    if uint(read(testfile)) is not None:
                        counter = testfile
                    break
    except (RuntimeError, OSError):
        pass
    info["spi_counter_available"] = counter is not None
    return info, counter


def dns_probe():
    # One ordinary A query for the Pi-hole local name. No history is read.
    import socket
    import struct
    qid = os.urandom(2)
    query = qid + struct.pack("!HHHHH", 0x100,1,0,0,0) + b"\x02pi\x04hole\x00\x00\x01\x00\x01"
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.settimeout(1.2)
        sock.connect(("127.0.0.1",53))
        sock.send(query)
        packet = sock.recv(4096)
    if len(packet)<12 or packet[:2]!=qid:
        return "invalid_reply"
    flags, qd, count = struct.unpack("!HHH",packet[2:8])
    if not flags & 0x8000 or qd != 1 or flags & 0x0200:
        return "invalid_or_truncated"
    if flags & 15:
        return "rcode_" + str(flags & 15)
    return "answered" if count else "empty_answer"


def api_probe(cfg):
    import http.client
    # Fixed loopback only. No cookies, redirects, proxies, password or SID.
    cls = http.client.HTTPSConnection if cfg["https"] else http.client.HTTPConnection
    conn = cls("127.0.0.1",cfg["PIHOLE_PORT"],timeout=1.5)
    try:
        conn.request("GET","/api/info/version",headers={"Connection":"close","Accept":"application/json"})
        resp = conn.getresponse()
        raw = resp.read(65536)
        if resp.status==200:
            try:
                d = json.loads(raw)
                if isinstance(d,dict) and 'version' in d:
                    return "version_ok"
            except (ValueError,RecursionError):
                pass
            return "unexpected_200"
        return "http_"+str(int(resp.status))
    finally:
        conn.close()


class Probes:
    def __init__(self,cfg,disabled):
        self.cfg = cfg
        self.reason = "Disabled by option" if disabled else None
        if not self.reason and not cfg["local"]:
            self.reason = "No local Pi-hole configuration confirmed"
        self.rows = {"local_dns":[], "api_get":[]}
        self.valid_port = bool(cfg["PIHOLE_PORT"] and 1 <= cfg["PIHOLE_PORT"] <= 65535)
        # On long runs load the HTTP and DNS libraries before the first
        # sample, so the monitor's imports cannot resemble overnight growth.
        if not self.reason and cfg.get("long_window"):
            import http.client, socket

    def once(self, offset):
        if self.reason:
            return
        # Load clients before starting timers to exclude first-use import cost.
        import http.client, socket
        for k, func in (("local_dns",dns_probe),("api_get",lambda:api_probe(self.cfg))):
            if k=="api_get" and not self.valid_port:
                continue
            a = time.perf_counter_ns()
            try:
                status = func()
            except (TimeoutError,socket.timeout):
                status = "timeout"
            except ConnectionRefusedError:
                status = "connection_refused"
            except (OSError,http.client.HTTPException,ValueError):
                status = "transport_error"
            self.rows[k].append((offset,status,(time.perf_counter_ns()-a)/1e6))

    def results(self):
        if self.reason:
            return {"status":"skipped", "reason":self.reason}
        from collections import Counter
        out = {"scope":"Local DNS A test and unauthenticated API version GET. No login. HTTP 401/403 are restricted responses, not successful calls."}
        for k, trials in self.rows.items():
            ok = "answered" if k=="local_dns" else "version_ok"
            successes = [ms for _,v,ms in trials if v==ok]
            detail = dict(attempts=len(trials), replies=dict(Counter(v for _,v,_ in trials)),
                          successes=timing_stats(successes))
            if k=="api_get":
                detail["restricted_replies"] = timing_stats([t for _,v,t in trials if v in ("http_401","http_403")])
            if trials:
                # Indicate when the test saw a failure, not a network event log.
                failed = [round(t) for t, v, _ in trials if v!=ok]
                if failed:
                    detail["first_unsuccessful_offset_s"] = failed[0]
                    detail["last_unsuccessful_offset_s"] = failed[-1]
                detail["first_result"] = trials[0][1]
                detail["last_result"] = trials[-1][1]
                detail["failed_then_successful_intervals"] = sum(a[1]!=ok and b[1]==ok for a,b in zip(trials,trials[1:]))
            detail["status"] = "ok" if trials and len(successes)==len(trials) else "check" if trials else "skipped"
            out[k] = detail
        out["status"] = "ok" if all(out[k]["status"]=="ok" for k in self.rows) else "partial"
        return out



def stats(seq):
    if not seq:
        return None
    return dict(n=len(seq), first=round(seq[0],3), last=round(seq[-1],3),
                mean=round(statistics.fmean(seq),3), low=round(min(seq),3),
                p95=round(percentile(seq),3), peak=round(max(seq),3))


def add_rate(data, key, now, prior, elapsed):
    if elapsed>0 and now is not None and prior is not None and now>=prior:
        data[key] = (now-prior)/elapsed


class Monitor:
    """Sample a running Pi, with bounded storage even for an entire night."""
    def __init__(self,cfg,seconds,initial):
        self.cfg, self.seconds = cfg, seconds
        self.step = max(1, math.ceil(seconds/1200))
        self.flags = []
        self.summaries = {}
        self.minute = []
        self.elapsed = 0
        self.prev_cpu = self.prev_spi = self.prev_write = self.prev_quiet = None
        self.prev_proc = {}
        self.first_vm = self.latest_vm = {}
        self.units = initial
        self.episode = {k:None for k in UNITS}
        self.changes = dict.fromkeys(UNITS,0)
        self.missing = dict.fromkeys(UNITS,0)
        self.sample_count = 0
        self.fb_info,self.spi = framebuffer(cfg)
        self.last_systemd = self.last_fw = self.last_pss = -1e6
        self.bulk = {}
        self.rowset = {}
        self.bucket = -1
        self.quiet_s = self.awake_s = self.unknown_s = 0.
        self.since = time.monotonic()
        self.ushift = (cfg["SCREEN_W"] or 320)*(cfg["SCREEN_H"] or 240)*2

    def sample(self,last=False):
        from array import array
        now = time.monotonic()-self.since
        gap = now-self.elapsed
        self.elapsed = now
        signal_quiet = quiet(self.cfg)
        mode = "unknown" if signal_quiet is None else "quiet" if signal_quiet else "awake"
        row = {}
        memory = mem()
        if "MemAvailable" in memory:
            row["available_mib"] = memory["MemAvailable"]/1024
        if "SwapFree" in memory and "SwapTotal" in memory:
            row["swap_used_mib"] = (memory["SwapTotal"]-memory["SwapFree"])/1024
        if "MemTotal" in memory:
            self.summaries["linux_ram_mib"] = round(memory["MemTotal"]/1024,2)
        if "SwapTotal" in memory:
            self.summaries["swap_capacity_mib"] = round(memory["SwapTotal"]/1024,2)
        self.latest_vm = fields(PROC/"vmstat", {"pswpin","pswpout","oom_kill"})
        if not self.sample_count:
            self.first_vm = self.latest_vm.copy()
        tmp = uint(read(SYS/"class/thermal/thermal_zone0/temp"))
        if tmp is not None and 0<tmp<150000:
            row["temperature_c"] = tmp/1000
        freq = uint(read(SYS/"devices/system/cpu/cpu0/cpufreq/scaling_cur_freq"))
        if freq:
            row["cpu_mhz"] = freq/1000
        cur = cpu()
        if cur and self.prev_cpu and cur[0]>self.prev_cpu[0]:
            elapsed_ticks = cur[0]-self.prev_cpu[0]
            idle = cur[1]-self.prev_cpu[1]
            row["system_cpu_pct"] = min(100.,max(0.,100*(1.-idle/elapsed_ticks)))
        self.prev_cpu = cur
        if self.sample_count and gap>0:
            if self.prev_quiet==mode and mode=="quiet":
                self.quiet_s += gap
            elif self.prev_quiet==mode and mode=="awake":
                self.awake_s += gap
            else:
                self.unknown_s += gap
        if self.spi:
            tx = uint(read(self.spi))
            add_rate(row, "panel_spi_tx_Bps", tx, self.prev_spi, gap)
            self.prev_spi = tx
        pss = now-self.last_pss>=30 or last
        if pss:
            self.last_pss = now
        if not self.sample_count:
            self.last_systemd = now
        refresh = now-self.last_systemd>=60 or last
        if refresh:
            self.last_systemd = now
        for name in UNITS:
            pid, meta, _ = self.units[name]
            current = proc_read(pid,pss)
            if refresh or (pid and not current):
                self.units[name] = service(name)
                pid, meta, _ = self.units[name]
                current = proc_read(pid,pss)
            prev = self.prev_proc.get(name, {})
            if not current:
                self.missing[name]+=1
                self.prev_proc[name] = {}
                if name=="lcars":
                    self.prev_write = None
                continue
            ident = (pid,current["start"])
            if self.episode[name] and ident!=self.episode[name]:
                self.changes[name]+=1
            self.episode[name] = ident
            current["pid"] = pid
            current["sample_time"] = time.monotonic()
            proc_gap = current["sample_time"]-prev.get("sample_time",current["sample_time"])
            for field in ("threads","rss_mib","anon_mib","pss_mib","lifetime_hwm_mib","swap_mib"):
                if field in current:
                    row[name+"_"+field] = current[field]
            same = (prev.get("pid"),prev.get("start"))==ident
            if same and proc_gap>0 and current["ticks"]>=prev["ticks"]:
                row[name+"_cpu_pct"] = 100*(current["ticks"]-prev["ticks"])/TICKS/proc_gap
            if name=="lcars":
                writes = fields(PROC/str(pid)/"io",{"wchar"}).get("wchar")
                if same:
                    add_rate(row,"lcars_all_writes_Bps",writes,self.prev_write,proc_gap)
                self.prev_write = writes
            self.prev_proc[name] = current
        for k in ("panel_spi_tx_Bps","lcars_all_writes_Bps"):
            if k in row:
                label = "spi" if k.startswith("panel") else "app"
                if self.prev_quiet==mode:
                    row[label+"_"+mode+"_frame_equiv_per_s"] = row[k]/self.ushift
        if self.prev_quiet==mode:
            for k in ("system_cpu_pct","lcars_cpu_pct"):
                if k in row and mode!="unknown":
                    row[k+"_"+mode] = row[k]
        self.prev_quiet = mode
        self.sample_count += 1
        for key, val in row.items():
            self.bulk.setdefault(key,array("d")).append(val)
        # Store at most 25 trend points. Separate these from the main summary.
        bucket = int(now / max(10, self.seconds/24))
        if bucket != self.bucket or last:
            self.bucket = bucket
            self.minute.append([int(round(now)),mode]+[round(row[k],2) if k in row else None
                for k in ("available_mib","swap_used_mib","lcars_rss_mib","pihole_rss_mib","temperature_c")])
            self.minute = self.minute[-26:]
        if now-self.last_fw >= max(30,self.step) or last:
            flag = throttle()
            if flag is not None:
                self.flags.append(flag)
            self.last_fw = now

    def result(self):
        info = dict(self.summaries)
        info.update(measured_s=round(self.elapsed,2), interval_target_s=self.step, samples=self.sample_count,
                    scheduled_quiet_s=round(self.quiet_s,2), scheduled_awake_s=round(self.awake_s,2),
                    transition_or_unknown_s=round(self.unknown_s,2), logical_cpus=os.cpu_count())
        for key,title in [("pswpin","swap_in_kib"),("pswpout","swap_out_kib"),("oom_kill","system_oom_kills")]:
            before,after = self.first_vm.get(key),self.latest_vm.get(key)
            info[title] = round((after-before)*(1 if key=="oom_kill" else PAGE_KIB),2) if None not in (before,after) and after>=before else None
        table = {}
        for field in ("system_cpu_pct","temperature_c","cpu_mhz","available_mib","swap_used_mib",
                      "panel_spi_tx_Bps","lcars_all_writes_Bps"):
            table[field]=None
        for name in UNITS:
            info[name+"_samples_missing"] = self.missing[name]
            info[name+"_observed_process_changes"] = self.changes[name]
            for field in ("cpu_pct","rss_mib","anon_mib","swap_mib","lifetime_hwm_mib","pss_mib","threads"):
                table[name+"_"+field]=None
            rss = self.bulk.get(name+"_rss_mib")
            if rss and len(rss)>=6 and not self.changes[name]:
                n = max(2,len(rss)//6)
                info[name+"_rss_late_minus_early_median_mib"] = round(statistics.median(rss[-n:])-statistics.median(rss[:n]),3)
        table.update({k:stats(v) for k,v in self.bulk.items()})
        info["monitor_peak_rss_mib"] = round(__import__("resource").getrusage(0).ru_maxrss/1024,2)
        info["fw_throttle"] = throttle_info(self.flags)
        info["panel"] = dict(self.fb_info,bytes_per_rgb565_frame=self.ushift)
        return info,table,list(self.minute)


def run_worker(kind,root):
    if os.geteuid()==0:
        return {"status":"skipped", "reason":"Use an ordinary account for isolated tests"}
    free = mem().get("MemAvailable")
    # Conservative guard only for the optional second interpreter. The running
    # dashboard and DNS service continue to have priority.
    guard = (64 if kind=="graphics" else 24)*1024
    if free is not None and free<guard:
        return {"status":"skipped","reason":"Low available RAM for an extra process",
                "available_mib":round(free/1024,2), "worker_guard_mib":guard//1024}
    cmd = [sys.executable,"-I","-B",str(Path(__file__).resolve()),"--worker",kind,
           "--app-dir",str(root)]
    try:
        p = subprocess.run(cmd,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL,text=True,timeout=50)
        if p.returncode==0:
            obj = json.loads(p.stdout)
            if isinstance(obj,dict) and "status" in obj:
                return obj
    except subprocess.TimeoutExpired:
        return {"status":"skipped","reason":"Worker timeout"}
    except (ValueError,OSError):
        pass
    return {"status":"error","reason":"Isolated worker unavailable"}


def worker(kind,root):
    if os.geteuid()==0:
        return 1
    import contextlib, io
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            res = (graphics_suite if kind=="graphics" else simulation_suite)(root)
        print(json.dumps(res,allow_nan=False))
    except Exception as exc:
        print(json.dumps({"status":"error","reason":type(exc).__name__}))
    return 0



def graphics_suite(app_dir):
    """Worker only. Time a fixed workload separately from live service sampling."""
    import os
    import random
    import resource
    import sys
    import time
    from array import array
    from pathlib import Path

    os.environ.update(PYGAME_HIDE_SUPPORT_PROMPT="1", SDL_VIDEODRIVER="dummy",
                      SDL_AUDIODRIVER="dummy", OPENBLAS_NUM_THREADS="1",
                      OMP_NUM_THREADS="1")
    try:
        import pygame
    except Exception:
        return {"status": "skipped", "reason": "Pygame unavailable to this Python"}
    numpy_preloaded = "numpy" in sys.modules
    try:
        import numpy as np
    except Exception:
        np = None

    def skip(reason):
        return {"status": "skipped", "reason": reason}

    def measure(funcs, count):
        # Rotate order to balance warm-up, scheduler and temperature effects.
        timings = {k: [] for k in funcs}
        order = list(funcs.items())
        for i in range(count + 6):
            for name, func in order:
                start = time.perf_counter_ns()
                func()  # Dispose of each returned buffer view before another blit.
                elapsed = (time.perf_counter_ns() - start) / 1e6
                if i >= 6:
                    timings[name].append(elapsed)
            order.reverse()
        return {k: dict(status="ok", **timing_stats(v)) for k, v in timings.items()}

    size = w, h = 320, 240
    src = pygame.Surface(size, 0, 32, (0xff0000, 0xff00, 0xff, 0))
    result = {
        "scope": "Synthetic 320x240. No device writes, SPI or input latency.",
        "pygame": pygame.version.ver,
        "numpy": np.__version__ if np is not None else None,
        "numpy_loaded_before_explicit_import": numpy_preloaded,
        "source_bytes": src.get_pitch() * h,
    }

    def conversion():
        dst = pygame.Surface(size, 0, 16, (0xf800, 0x07e0, 0x001f, 0))
        if dst.get_pitch() != 2 * w:
            return {"status": "failed", "reason": "Padded RGB565 rows"}
        def native():
            dst.blit(src, (0, 0))
            return memoryview(dst.get_buffer()).cast("B")

        def numpy_29():
            raw = pygame.image.tostring(src, "RGB")
            arr = np.frombuffer(raw, dtype=np.uint8).reshape(h, w, 3)
            r = arr[:, :, 0].astype(np.uint16)
            g = arr[:, :, 1].astype(np.uint16)
            b = arr[:, :, 2].astype(np.uint16)
            packed = ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)
            return packed.astype(np.uint16).tobytes()

        funcs = {"native": native}
        if np is not None:
            funcs["numpy_29"] = numpy_29
        rng = random.Random(1018)
        tiles = [bytes(c) for c in [(0, 0, 0), (255, 255, 255), (255, 0, 0),
                 (0, 255, 0), (0, 0, 255), (255, 204, 153), (7, 3, 7), (8, 4, 8)]]
        tiles.extend(rng.randbytes(3072) for _ in range(3))
        # Reference matches the app's native-endian RGB565 specification. It
        # works without NumPy, including on future builds that omit NumPy.
        for index, rgb in enumerate(tiles, 1):
            repeats = w * h * 3 // len(rgb)
            src.blit(pygame.image.fromstring(rgb * repeats, size, "RGB"), (0, 0))
            expected = array("H", (((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)
                                    for r, g, b in zip(rgb[::3], rgb[1::3], rgb[2::3]))).tobytes() * repeats
            for name, func in funcs.items():
                if func() != expected:
                    return {"status": "failed", "byte_match": False,
                            "reason": "RGB565 reference mismatch", "method": name,
                            "first_failed_frame": index}
        del expected
        data = measure(funcs, 100)
        data.update(status="ok" if np is not None else "partial", byte_match=True,
                    frames_checked=len(tiles), reusable_buffer_bytes=dst.get_pitch() * h,
                    reference="Independent RGB565 packing, 8 solids and 3 tiled patterns")
        if np is None:
            data["numpy_29"] = skip("NumPy unavailable")
        # Trace one conversion separately. SDL-native and untracked allocator
        # activity is excluded. This is not the resident size of the live app.
        try:
            import tracemalloc
            for name, func in funcs.items():
                tracemalloc.start()
                try:
                    func()
                    data[name]["traced_peak_bytes"] = tracemalloc.get_traced_memory()[1]
                finally:
                    tracemalloc.stop()
        except Exception:
            data["allocation_tracking"] = "unavailable"
        return data

    try:
        result["rgb565"] = conversion()
    except Exception:
        result["rgb565"] = {"status": "failed", "reason": "RGB565 test could not run"}
    try:
        overlay = pygame.Surface(size, pygame.SRCALPHA)
        overlay.fill((0, 0, 0, 127))
        def dim():
            src.blit(overlay, (0, 0))
        result.update(measure({"dim_overlay": dim}, 60))
        result["dim_overlay"].update(cached_bytes=overlay.get_pitch() * h, alpha=127)
        del overlay
    except Exception:
        result["dim_overlay"] = skip("Alpha blit unavailable")

    def font_test(key):
        pygame.font.init()
        if key == "bebas_neue":
            # Unmodified SIL OFL font in memory. Same font on both releases.
            import io,base64,zlib
            stream=io.BytesIO(zlib.decompress(base64.b64decode(_BEBAS_NEUE)))
            font=pygame.font.Font(stream,16)
        else:
            face=Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
            if not face.is_file():
                return skip("DejaVu Sans Bold unavailable")
            font=pygame.font.Font(str(face),16)
        def labels():
            for i, label in enumerate(("OPERATIONS", "ENGINEERING", "ASTROMETRICS",
                                       "MEMORY", "54.1%", "12:59:59 PM")):
                src.blit(font.render(label, True, (255, 204, 153)), (0, 30 * i))
        return dict(measure({"batch": labels}, 40)["batch"],
                    labels_per_batch=6, size_px=16)

    fonts = result["fonts"] = {}
    for key in ["dejavu_bold", "bebas_neue"]:
        try:
            fonts[key] = font_test(key)
        except Exception:
            fonts[key] = skip("Font test unavailable")
    result["worker_peak_rss_mib"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024, 2)
    stages = [result["rgb565"], result["dim_overlay"], *fonts.values()]
    result["status"] = ("failed" if result["rgb565"]["status"] == "failed"
                        else "ok" if all(s["status"] == "ok" for s in stages)
                        else "partial")
    return result



def simulation_suite(app_dir):
    """Exercise reviewed LCARS routines against a fake clock, inputs and Pi-hole.

    Only the exact reviewed source bytes below can run in this worker. Never
    import the app, settings or config. Changed or future code is skipped.
    """
    import ast
    import collections
    import datetime as dt
    import gc
    import hashlib
    import threading
    import time
    import tracemalloc
    from types import SimpleNamespace as NS

    known_29 = {
        "main.py": "db5a1165e77b640d121383345659e86023363a4d93bc37745bbc06334119fa10",
        "data/pihole.py": "f4b295d49caaf9eee3f8a3829436080bd9db6e6db758d4d703193422cd0bd4fa",
        "lcars_theme.py": "31a4e8c682b70c1042f7c578b7d04d95e77cf9e05e79c411159769ada7216962",
        "screens/settings.py": "5ad5689038dec5a8c777e5a08ce8bc236eb9d25a568531c3ccaeeec4351bda00",
        "screens/ships_log.py": "dd76b8ea1c6135f819e931c27d4079fbc707e9b19364c400a444ea547756234d",
    }

    known_30 = {
        "main.py": "7a6408ffa911b29d831e66ba4a515da8155ad00d84f65e4476d5f29c571da64a",
        "data/pihole.py": "9d421c805ed6c1ed1797ffe9496fd8ce80a393bd23ef97ea810d8f4ce37f291b",
        "lcars_theme.py": "dcc29ba212b765ff12fa65802fba352284deaa3fba87d59e5eb6a253039fc1a7",
        "screens/settings.py": "89b69f8da5c2f70d95d8672fd3fdc84b569407c47f6b8960f2b210cb8d586760",
        "screens/ships_log.py": "4b8a2b0e71432397dfc0e7eb9979945e368e46b8799787b06fd045e6df6ac6be",
    }

    class Unsupported(Exception):
        pass

    def verified_bytes(name):
        path = app_dir / name
        if path.is_symlink() or not path.is_file():
            raise Unsupported()
        with path.open('rb') as f:
            src = f.read(131073)
        if len(src) > 131072:
            raise Unsupported()
        src = src.replace(b'\r\n', b'\n')
        return src, hashlib.sha256(src).hexdigest()

    try:
        _, identity = verified_bytes("main.py")
        if identity == known_30["main.py"]:
            known, version = known_30, "3.0"
        elif identity == known_29["main.py"]:
            known, version = known_29, "2.9"
        else:
            raise Unsupported()
    except (Unsupported, OSError):
        return {"status": "unsupported",
                "reason": "Different or unreadable main.py. No simulation run."}

    def load(name, funcs, scope, constants=False):
        src, digest = verified_bytes(name)
        if digest != known[name]:
            raise Unsupported()
        nodes = []
        for a in ast.parse(src).body:
            if isinstance(a, (ast.ClassDef, ast.FunctionDef)) and a.name in funcs:
                nodes.append(a)
            elif constants and isinstance(a, ast.Assign):
                target = a.targets[0]
                if version == "2.9":
                    if isinstance(target, ast.Name) and target.id not in scope:
                        nodes.append(a)
                else:
                    # Only the constants used by the selected functions.
                    fields = target.elts if isinstance(target, ast.Tuple) else [target]
                    if all(isinstance(f, ast.Name) and f.id in constants for f in fields):
                        ast.literal_eval(a.value)
                        nodes.append(a)
        # No imports or entry points. Compile just the selected nodes from the
        # verified bytes. The simulation has a mock clock, panel and HTTP calls.
        scope.update(__name__='lcars_fixture', __builtins__={
            '__build_class__': __build_class__, 'Exception': Exception, 'dict': dict,
            'range': range, 'len': len, 'tuple': tuple, 'sorted': sorted, 'int': int,
            'round': round, 'min': min, 'max': max, 'isinstance': isinstance,
            'float': float, 'enumerate': enumerate, 'TypeError': TypeError, 'ValueError': ValueError,
            'OverflowError': OverflowError, 'KeyError': KeyError, 'str': str, 'bool': bool})
        exec(compile(ast.Module(body=nodes, type_ignores=[]), '<fixture>', 'exec'), scope)
        return NS(**scope)

    def check_client():
        gate, lock = threading.Barrier(5, timeout=2), threading.Lock()
        calls = busy = peak = 0
        down = False

        def post(*args, **kwargs):
            nonlocal calls, busy, peak
            with lock:
                calls += 1
                busy += 1
                peak = max(peak, busy)
            time.sleep(.05)
            with lock:
                busy -= 1
            return NS(status_code=200, raise_for_status=lambda: None,
                      json=lambda: {'session': {'valid': True, 'sid': 'test', 'validity': 1800}})

        def get(*args, **kwargs):
            if down:
                raise TimeoutError()
            return NS(status_code=200, raise_for_status=lambda: None,
                      json=lambda: {'queries': {'total': 17}})

        cfg = NS(PIHOLE_USE_HTTPS=False, PIHOLE_HOST='test.invalid', PIHOLE_PORT=80,
                 PIHOLE_VERIFY_TLS=True, PIHOLE_PASSWORD='dummy')
        client = load('data/pihole.py', {'PiHoleClient'}, dict(
            config=cfg, requests=NS(post=post, get=get, RequestException=TimeoutError),
            time=NS(time=time.time, monotonic=time.monotonic), math=NS(isfinite=math.isfinite),
            threading=NS(Lock=threading.Lock))).PiHoleClient()
        success = []

        def worker():
            try:
                gate.wait()
                success.append(client.summary()['total'] == 17)
            except Exception:
                success.append(False)

        threads = [threading.Thread(target=worker, daemon=True) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(3)
        if any(t.is_alive() for t in threads):
            raise RuntimeError()
        out = dict(status='ok', cold_workers=5, stub_login_delay_ms=50,
                   cold_login_calls=calls, concurrent_login_peak=peak,
                   successful_initial_reads=sum(success))
        down = True
        client.summary()
        gc.collect()
        tracemalloc.start()
        try:
            failures = sum(client.summary() is None for _ in range(500))
            gc.collect()
            current, max_mem = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
        down = False
        out.update(mock_timeouts=500, unavailable_responses=failures,
                   next_read_recovered=(client.summary() or {}).get('total') == 17,
                   timeout_loop_python_retained_bytes=current, timeout_loop_python_peak_bytes=max_mem,
                   memory_scope='Traced allocations in the mocked summary loop only. No real HTTP or service RSS.')
        return out

    def check_display():
        class Stop(Exception):
            pass

        def noop(*args, **kwargs):
            pass

        class Rect(collections.namedtuple('Bounds', 'x y w h')):
            right = property(lambda s: s.x + s.w)
            center = property(lambda s: (s.x+s.w//2, s.y+s.h//2))
            def inflate(self, w, h):
                return Rect(self.x-w//2, self.y-h//2, self.w+w, self.h+h)
            def collidepoint(self, pos):
                return self.x <= pos[0] < self.right and self.y <= pos[1] < self.y+self.h

        def stamp():
            return 1_000_000 + tick/20

        def update(kind):
            nonlocal view
            view = kind

        def stop_after_tick(rate):
            nonlocal tick
            tick += 1
            if tick == (10 if inputs and not startup and start.hour == 12 else 1200):
                raise Stop()

        def get():
            # First ten seconds without a reply in startup mode.
            last = None if startup == 'offline' or (startup and tick < 200) else 1_000_000 + 5*(tick//100)
            return dict(pihole_last_contact_ts=last, pihole_blocking=True if last else None)

        def snapshot(version):
            v = tick // 60 + tick // 100
            if v == version:
                return v, None
            state = get()
            state.update(pihole_last_seen=state["pihole_last_contact_ts"], system={"sequence":tick//60})
            return v, state

        def save(data):
            edited.extend(key for key in data if data[key] != defaults[key])

        def touches():
            return [inputs[tick]] if tick in inputs else []

        def draw_frame(surface, w, h, name, *args, **kwargs):
            update(name)
            return theme.content_rect_for(w, h), None

        defaults = dict(quiet_hours_start_min=1380, quiet_hours_end_min=360,
                        brightness_default=1., carousel_interval_sec=30, time_format_12h=True)
        cfg = NS(SCREEN_W=320, SCREEN_H=240, FRAMEBUFFER=None, WINDOWED_DEV_MODE=False,
                 FPS=20, ROTATE_DEGREES=0, QUIET_HOURS_ENABLED=True, CAROUSEL_ENABLED=True, TOUCH_ENABLED=True,
                 RED_ALERT_ON_BLOCKING_DISABLED=True, RED_ALERT_FLASH_HZ=2,
                 RED_ALERT_SNOOZE_SEC=30, NETWORK_TIMEOUT_SEC=30, QUIET_HOURS_WAKE_PEEK_SEC=20,
                 BRIGHTNESS_MIN=.15, BRIGHTNESS_MAX=1., BRIGHTNESS_STEP=.15)
        pg = NS(Rect=Rect, init=noop, event=NS(get=lambda: []), SRCALPHA=0,
                Surface=lambda *a: NS(fill=(lambda c: update('black')) if len(a)==1 else noop, blit=noop),
                time=NS(Clock=lambda: NS(tick=stop_after_tick)),
                display=NS(set_mode=noop, set_caption=noop))
        theme = load('lcars_theme.py', {'nav_button_rects', 'content_rect_for'}, dict(pygame=pg), {'SCREENS', 'BLACK'})
        theme.Fonts, theme.draw_frame = NS(init=noop), draw_frame
        panel = load('screens/settings.py', {'_row_rect', 'minus_button_rect', 'plus_button_rect',
                                             'back_button_rect', 'hit_test'}, dict(pygame=pg),
                     {'ROW_H', 'BTN_W', 'BTN_H', 'ROW_LABELS'})
        panel.draw = noop
        log = load('screens/ships_log.py', {'settings_button_rect'}, dict(pygame=pg), version == '2.9')
        ns = dict(config=cfg, pygame=pg, t=theme, time=NS(time=stamp), ships_log=log,
                  datetime=NS(datetime=NS(now=lambda: NS(hour=start.hour, minute=0,
                        strftime=lambda fmt: (start+dt.timedelta(seconds=tick/20)).strftime(fmt)))),
                  settings_store=NS(load=defaults.copy, save=save), settings_screen=panel,
                  red_alert=NS(draw=lambda *a: update('red')), SCREEN_DRAW=dict.fromkeys(theme.SCREENS, noop),
                  FramebufferWriter=lambda *a: NS(present=lambda s: frames.append((tick, view))),
                  TouchInputManager=lambda *a: NS(start=noop, poll=touches),
                  ButtonManager=lambda: NS(start=noop, poll=lambda: []),
                  DataHub=lambda: NS(start=noop, get=get, version=lambda: tick//60 + tick//100),
                  tactical=NS(action_button_rect=noop))
        if version == '2.9':
            main = load('main.py', {'main', 'is_quiet_hours', 'format_clock', 'rect_hit', 'to_logical_pos'}, ns, True).main
        else:
            ns['mark_ready'] = noop
            ns['time'].monotonic = stamp
            ns['datetime'].datetime.fromtimestamp = lambda ts: ns['datetime'].datetime.now()
            app = load('main.py', {'display_loop', 'is_quiet_hours', 'format_clock', 'to_logical_pos',
                                   'adjust_setting', 'health_alert', 'render_key'}, ns,
                       {'BRIGHTNESS_ADJUST_STEP', 'CYCLE_ADJUST_STEP', 'CYCLE_MIN_SEC',
                        'CLOCK_STEP_MIN', 'VISIBLE_FIELDS'})

            def main():
                surface = pg.Surface((320, 240))
                surface.get_size = lambda: (320, 240)
                app.display_loop(surface, ns['FramebufferWriter'](), NS(snapshot_since=snapshot),
                                 ns['ButtonManager'](), ns['TouchInputManager']())

        def run(hour, events=None, boot=False):
            nonlocal tick, start, inputs, startup, frames, view, edited
            start = dt.datetime(2024, 1, 1, hour)
            tick, inputs, startup = 0, events or {}, boot
            frames, view, edited = [], None, []
            try:
                main()
            except Stop:
                return frames

        tick = start = inputs = startup = frames = view = edited = None
        day = run(12)
        quiet = run(23)
        cold = run(12, boot=True)
        offline = run(12, boot='offline')
        wake = run(23, {20: (100, 100)})
        red = next((i/20 for i, screen in cold if screen == 'red'), None)
        seen = next((i/20 for i, screen in cold if i >= 200 and screen == 'OPS'), None)
        nav = theme.nav_button_rects(320, 240)
        nav = nav[1:] + nav[:1]  # Test OPS last, so every tap must switch screens.
        buttons = run(12, {i+1: rect.center for i, (_, rect) in enumerate(nav)})
        shown = dict(buttons)
        def screen_at(i):
            return shown[max(k for k in shown if k <= i)]
        centers = sum(screen_at(i+1) == name for i, (name, _) in enumerate(nav))
        content = theme.content_rect_for(320, 240)
        gear = log.settings_button_rect(content).center
        keys = ['quiet_hours_start_min', 'quiet_hours_end_min', 'brightness_default',
                'carousel_interval_sec', 'time_format_12h']
        hits = {}
        log_center = dict(nav)[theme.SCREENS[-1]].center
        defaults['brightness_default'] = .70  # Both +/- can move from this value.
        for side, make_btn in [('minus',panel.minus_button_rect),('plus',panel.plus_button_rect)]:
            for sample in ('center', 'top_inset_2px'):
                for i, key in enumerate(keys):
                    button = make_btn(content, i)
                    pos = button.center if sample == 'center' else (button.center[0], button.y + 2)
                    run(12, {1: log_center, 2: gear, 3: pos})
                    if edited != [key]:
                        hits.setdefault(side + '_' + sample, []).append(i+1)
        return dict(status='ok', fixture='60 simulated seconds, 20 Hz, aligned 3/5 s system and API updates',
                    normal_frames_60s=len(day), quiet_frames_60s=len(quiet),
                    first_red_s=red, false_red_before_first_reply=red is not None and red < 10,
                    first_red_if_no_reply_s=next((n/20 for n, v in offline if v=='red'), None),
                    simulated_first_reply_s=10, ops_after_reply_s=seen,
                    awake_at_1s=(20, 'OPS') in wake,
                    blank_after_peek=any(i>=420 and v=='black' for i,v in wake),
                    nav_centers_matching=centers, nav_centers_tested=len(nav),
                    misrouted_settings_rows=hits, settings_rows_tested=5,
                    settings_checks='Plus and minus centers and 2px below top edge. Row 1 is sleep time.')

    result = {'scope': f'Offline test of reviewed {version} sources only. Simulated inputs and defaults, no real device I/O.'}
    for key, test in [('display', check_display), ('pihole', check_client)]:
        try:
            result[key] = test()
        except (Unsupported, OSError):
            result[key] = {'status': 'unsupported', 'reason': 'Different or unreadable source. No simulation run.'}
        except Exception as exc:
            result[key] = {'status': 'error', 'reason': type(exc).__name__}
    states = [result[k]['status'] for k in ('display', 'pihole')]
    result['status'] = states[0] if states[0] == states[1] else 'partial'
    return result



def guided_suite(app_dir):
    """Only the operator touches the device. Keep choices and numbers, never raw input."""
    out = {"status": "skipped"}
    answers = {"y": "pass", "n": "fail", "-": None}
    class Finish(Exception):
        pass

    def ask(prompt):
        answer = input(prompt + "  ").strip().lower()
        if answer == "q":
            raise Finish
        return answer

    def group(prompt, keys):
        while True:
            s = ask(prompt).replace(" ", "")
            if not s or s == "-":
                return
            if s == "y" or s == "yes":
                s = "y" * len(keys)
            if len(keys) == 1 and s == "no":
                s = "n"
            if len(s) == len(keys) and all(c in answers for c in s):
                out.update({k: answers[c] for k, c in zip(keys, s) if c != "-"})
                return
            print("Type y if all passed, or one y, n or - per item. Enter skips.")

    def number(prompt, low, high):
        while True:
            s = ask(prompt)
            if not s or s == "-":
                return None
            try:
                n = float(s)
                if low <= n <= high:
                    return round(n, 3)
            except ValueError:
                pass
            print(f"Enter a number from {low} to {high}, or Enter to skip.")

    print("\nOptional checks on the POD. These are your observations.")
    print("Use y for all passed or one letter per item (y pass, n fail, - unknown).")
    print("Press Enter to skip a question or q to finish. Skip controls during an alert.")
    try:
        print("\nTouchscreen test. Start on LOG, then tap just the left navigation labels in order.")
        print("Leave blocking controls alone. A pass means one tap opened the correct page.")
        group("OPS ENG TAC COM AST LOG  [y or six marks, e.g. yynyyy]",
              ["tap_" + k for k in ("ops", "eng", "tac", "com", "ast", "log")])
        print("\nTouchscreen test. Settings save immediately. Skip if unsure.")
        print("1. On LOG, tap SETTINGS. Note the original CYCLE TIME and brightness.")
        print("2. Tap + on CYCLE TIME once. Only the cycle time should increase by 5 seconds.")
        print("3. Tap - on that row once to restore the original time. Check both values.")
        print("4. Tap BACK. Stop early if a different setting changes.")
        print("Type y if all four worked, or four marks in order. Example yn-- if + failed")
        print("and you stopped. Enter skips all four.")
        group("Open / + / - / Back  [y or four marks]",
              ["settings_open", "settings_plus", "settings_minus", "settings_back"])
        print("\nPhysical button test. Start on OPS and press these four buttons on the POD.")
        print("1 = previous page, 4 = next page, 2 = dim, 3 = brighten.")
        print("Return brightness to normal. Skip any unavailable direction with a dash.")
        print("Type y if all four worked, or four marks. Example yy-- for navigation only.")
        group("1 previous / 4 next / 2 dim / 3 brighten  [y or four marks]",
              ["button_1_prev", "button_4_next", "button_2_dim", "button_3_bright"])
        while True:
            s = ask("How did touchscreen taps feel? [p prompt / d delayed / m missed or erratic]")
            if not s or s == "-":
                break
            if s in ("p", "d", "m"):
                out["touch_feel"] = {"p": "prompt", "d": "delayed", "m": "missed_or_erratic"}[s]
                break
        print("Optional timing from slow-motion video. Count frame intervals from stylus")
        print("release to the first visible change. Use capture rate, not playback rate.")
        fps = number("Capture rate in frames per second, if known [Enter skips]", 1, 2000)
        if fps is not None:
            frames = number("Elapsed frame intervals", 0, fps * 60)
            if frames is not None:
                out.update(touch_capture_fps=fps, touch_frame_intervals=frames,
                           observed_touch_ms=round(frames * 1000 / fps, 2))

        print("\nPrior observations only. No need to reboot, wait for night or disrupt DNS.")
        group("During quiet hours, did one tap wake the display? [y/n]",
              ["quiet_wake"])
        group("At a normal cold boot, did the dashboard open without a false Red Alert? [y/n]",
              ["boot_without_false_red"])
        group("After a real outage, did live readings return without intervention? [y/n]",
              ["outage_auto_recovery"])
        for key, prompt in (("observed_boot_s", "Power on to first usable dashboard"),
                            ("observed_recovery_s", "Service restored to first fresh reading")):
            seconds = number(prompt + " in seconds, if timed", 0, 86400)
            if seconds is not None:
                out[key] = seconds
    except (Finish, EOFError, KeyboardInterrupt):
        print("\nFinished guided checks.")
        if len(out) > 1:
            out["status"] = "partial"
    else:
        if len(out) > 1:
            out["status"] = "ok"
    return out



def dig(obj, key):
    for part in key.split("."):
        if not isinstance(obj,dict):
            return None
        obj = obj.get(part)
    return obj


def comparison_values(report):
    fields = {
        "system_cpu_avg_pct":"metrics.system_cpu_pct.mean",
        "lcars_cpu_avg_pct":"metrics.lcars_cpu_pct.mean",
        "pihole_cpu_avg_pct":"metrics.pihole_cpu_pct.mean",
        "available_ram_min_mib":"metrics.available_mib.low",
        "available_ram_avg_mib":"metrics.available_mib.mean",
        "lcars_cpu_peak_pct":"metrics.lcars_cpu_pct.peak",
        "lcars_threads_max":"metrics.lcars_threads.peak",
        "spi_observed_avg_Bps":"metrics.panel_spi_tx_Bps.mean",
        "lcars_rss_mean_mib":"metrics.lcars_rss_mib.mean",
        "lcars_rss_peak_mib":"metrics.lcars_rss_mib.peak",
        "pihole_rss_mean_mib":"metrics.pihole_rss_mib.mean",
        "temperature_max_c":"metrics.temperature_c.peak",
        "swap_in_kib":"monitor.swap_in_kib",
        "swap_out_kib":"monitor.swap_out_kib",
        "dns_median_ms":"local_checks.local_dns.successes.median_ms",
        "api_median_ms":"local_checks.api_get.successes.median_ms",
        "numpy_median_ms":"graphics.rgb565.numpy_29.median_ms",
        "native_median_ms":"graphics.rgb565.native.median_ms",
        "overlay_median_ms":"graphics.dim_overlay.median_ms",
        "dejavu_batch_median_ms":"graphics.fonts.dejavu_bold.median_ms",
        "bebas_batch_median_ms":"graphics.fonts.bebas_neue.median_ms",
        "observed_touch_ms":"guided.observed_touch_ms",
    }
    return {k:dig(report, path) for k,path in fields.items()}


def display(value):
    if value is None:
        return "unavailable"
    if isinstance(value,bool):
        return "yes" if value else "no"
    if isinstance(value,(list,tuple)):
        return ", ".join(map(str,value)) or "none"
    return str(value)


def describe(out, obj, indent=""):
    for k,v in obj.items():
        if isinstance(v,dict) and v:
            out.append(indent+k)
            describe(out,v,indent+"  ")
        else:
            out.append(f"{indent}{k} = {display(v) if v!={} else 'none'}")


def previous_data(path):
    if not path:
        return None
    if not path.is_file():
        raise ValueError("No such earlier report")
    content = read(path,128*1024)
    if not content.startswith("ARGON POD LCARS  /  DIAGNOSTICS"):
        raise ValueError("Expected an earlier report from this diagnostic")
    values = {}
    for k,v in re.findall(r"^([a-z_0-9]+) = (-?\d+(?:\.\d+)?)$",content,re.M):
        if len(v)<24:
            values[k]=float(v)
    return values


def format_report(report, baseline):
    head = report["run"]
    lines = ["ARGON POD LCARS  /  DIAGNOSTICS  /  "+LABEL,
             "LCARS "+head["version"]+"   |   "+head["started_local"]+"   |   "+head["state"],
             "Keep this one report for comparison. No credentials or logs required.",
             "", "[Run]"]
    describe(lines, head)
    lines += ["","[Key measurements]"]
    vals = comparison_values(report)
    describe(lines,vals)
    if baseline is not None:
        lines.extend(["","[Difference from earlier report]","Current minus earlier in the same units. CPU changes are percentage points."])
        if baseline.get("target_s")!=head["target_s"]:
            lines.append("CAUTION   Observation lengths differ.")
        for k,v in vals.items():
            if v is not None and k in baseline:
                lines.append(f"delta_{k} = {v-baseline[k]:+.5f}")
    lines.extend(["","[Review notes]"])
    warnings = []
    mon = report["monitor"]
    for k in UNITS:
        if mon[k+"_samples_missing"]:
            warnings.append(k+" main process unavailable during some or all samples.")
        if mon[k+"_observed_process_changes"]:
            warnings.append(k+" main process changed during the run. Treat memory trends separately.")
    if dig(report,"graphics.rgb565.byte_match") is False:
        warnings.append("Pixel mismatch in synthetic test. Do not switch converters based on timing.")
    if mon.get("fw_throttle",{}).get("sampled_active"):
        warnings.append("A firmware power, frequency or temperature flag was active.")
    if mon.get("system_oom_kills"):
        warnings.append("A system out-of-memory kill occurred during sampling.")
    if mon["scheduled_quiet_s"]>0:
        warnings.append("Sampling includes the quiet schedule. A manual wake may briefly light the panel.")
    if dig(report,"local_checks.status")=="partial":
        warnings.append("Check local test replies. Restricted endpoints are not proof of a Pi-hole outage.")
    if dig(report, "graphics.rgb565.byte_match") is True:
        warnings.append("Synthetic RGB565 test frames matched the independent reference.")
    if not mon["panel"]["spi_counter_available"]:
        warnings.append("No accessible panel SPI byte counter. No SPI speed inferred.")
    if mon.get("swap_in_kib") or mon.get("swap_out_kib"):
        warnings.append("Swap traffic was observed. Check available memory and compare with the other run.")
    if dig(report,"simulation.display.first_red_s")==0:
        warnings.append("Simulation only. Red Alert appeared before the first delayed reply at startup.")
    if dig(report,"simulation.display.misrouted_settings_rows"):
        warnings.append("Simulation only. One or more taps inside the Settings buttons selected a different row.")
    if (dig(report,"simulation.pihole.concurrent_login_peak") or 0)>1:
        warnings.append("Simulation only. Cold-start callers issued overlapping login requests.")
    if report["simulation"].get("status") in ("unsupported","partial"):
        warnings.append("One or more source simulations did not match this build. Live data is independent.")
    if any(v=="fail" for v in report["guided"].values()):
        warnings.append("Review the failed items under Operator observations.")
    if not warnings:
        warnings.append("See individual measurements and unavailable checks below.")
    lines.extend("- "+s for s in warnings)
    lines += ["","[Live system and processes]"]
    describe(lines,mon)
    lines += ["","[Measured samples]",
              "CPU uses percent of the whole machine for system and percent of one core for processes.",
              "RSS includes shared pages. PSS apportions them when permissions allow. HWM is lifetime peak.",
              "Bps = bytes/second. Counters describe observed traffic, never peak SPI capacity or write latency.",
              "App write counts include all descriptors. Frame equivalents are byte estimates, not FPS.",
              "Quiet and awake labels follow the configured schedule, not physical backlight detection.",
              "","metric                                 n     first      last      mean       low       p95      peak"]
    for k,v in report["metrics"].items():
        if v is None:
            lines.append(f"{k:<36}   unavailable")
        else:
            nums=" ".join(f"{v[field]:>9.2f}" for field in ("first","last","mean","low","p95","peak"))
            lines.append(f"{k:<35} {v['n']:>4} {nums}")
    lines += ["","[Selected samples in time order]",
              "elapsed_s  scheduled  available_MiB  swap_MiB   LCARS_RSS   FTL_RSS    temp_C"]
    for t,mode,*data in report["trend"]:
        vals=" ".join("         -" if elem is None else f"{elem:10.2f}" for elem in data)
        lines.append(f"{t:9}  {mode:9}   {vals}")
    lines.extend(["","[Systemd at start and end]",
                  "Activation times come from systemd. Only an observed boot time includes first usable screen."])
    describe(lines,report["services"])
    for name,key in [("Local live probes","local_checks"),("Offscreen graphics","graphics"),
                     ("Isolated source simulations","simulation"),("Operator observations","guided")]:
        lines.extend(["","["+name+"]"])
        describe(lines,report[key])
    lines.extend(["","[Interpretation]",
                  "An ok status means a check ran. Unsupported, unavailable and skipped are not zero.",
                  "The benchmark worker is separate from the running app and starts after live measurements.",
                  "Its own memory includes libraries. Traced bytes exclude untracked native allocations.",
                  "An RSS change alone is not proof of a leak. Compare similar run lengths and schedules.",
                  "Guided responses come from the operator. No reboots, outages or hardware writes were issued.",
                  "Only reviewed 2.9 and 3.0 code can run in simulations. Other builds still get the generic tests.",
                  "No screen captures, network names, query lists, configuration dumps or login data are included.",
                  "END OF REPORT",""])
    return "\n".join(lines)


def reserve(folder, prefix):
    for i in range(1000):
        where = folder / (prefix + (f"-{i}" if i else "") + ".txt")
        try:
            fd = os.open(where,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
            os.close(fd)
            return where
        except FileExistsError:
            continue
    raise FileExistsError("Too many runs with identical timestamp")


def replace_report(path, text):
    # A complete checkpoint remains readable even if SSH drops mid-soak.
    keep = None
    try:
        with tempfile.NamedTemporaryFile(mode="w",dir=path.parent,prefix=".lcars-sample-",
                                         encoding="utf8",delete=False) as f:
            keep = Path(f.name)
            f.write(text)
        os.replace(keep,path)
    finally:
        if keep:
            keep.unlink(missing_ok=True)


def command_line():
    p = argparse.ArgumentParser(description="LCARS diagnostics for Raspberry Pi OS. Run as a normal user.",
        epilog="Example   /usr/bin/python3 lcars-diagnostics.py --guided")
    span = p.add_mutually_exclusive_group()
    span.add_argument("--seconds",type=int,default=180,metavar="N",help="Observation window, 2 to 86400 seconds (default 180)")
    span.add_argument("--overnight",action="store_true",help="Watch 8 hours, checkpoint every 5 minutes, no interaction")
    p.add_argument("--guided",action="store_true",help="Prompt for optional observations after automatic checks")
    p.add_argument("--baseline",type=Path,metavar="TXT",help="Also compare with an earlier report")
    p.add_argument("--app-dir",type=Path,help="App folder if different from service WorkingDirectory or /opt/argon-lcars")
    p.add_argument("--label",help="Version if auto-detection is unavailable, e.g. 3.0")
    p.add_argument("--out-dir",type=Path,default=Path.cwd(),help="Existing report directory (default current directory)")
    p.add_argument("--no-probes",action="store_true",help="No local HTTP or DNS requests")
    p.add_argument("--no-graphics",action="store_true",help="Skip the isolated graphics benchmark")
    p.add_argument("--worker",choices=("graphics","simulation"),help=argparse.SUPPRESS)
    a=p.parse_args()
    if a.label and not re.fullmatch(VERSION_FMT,a.label):
        p.error("--label must be a version such as 2.9")
    if a.overnight:
        if a.guided:
            p.error("Use --guided during a daytime run instead.")
        a.seconds=8*3600
    if not 2<=a.seconds<=86400:
        p.error("--seconds must be in 2..86400")
    return a


def main():
    a=command_line()
    if a.worker:
        return worker(a.worker,a.app_dir or Path("/opt/argon-lcars"))
    if not sys.platform.startswith('linux'):
        note("Run this check on the Raspberry Pi.")
        return 2
    if os.geteuid()==0:
        note("Please run without sudo as the ordinary account on the Pi.")
        return 2
    try:
        baseline = previous_data(a.baseline)
    except ValueError as exc:
        note(str(exc))
        return 2
    services = {k:service(k) for k in UNITS}
    root = discover_root(a.app_dir, services["lcars"][2])
    cfg = configuration(root)
    detected = cfg["app_version"]
    version = a.label or detected or "unknown"
    start = dt.datetime.now().astimezone()
    try:
        dst = reserve(a.out_dir.resolve(), "LCARS-"+version+"-"+start.strftime("%Y%m%d-%H%M%S"))
    except OSError:
        note("No writable report folder. Try adding --out-dir ~")
        return 2
    info = {"tool":TOOL_VERSION,"version":version, "installed_config_version":detected,
            "label_override":bool(a.label), "started_local":start.strftime("%Y-%m-%d %H:%M:%S %z"),
            "python": ".".join(str(x) for x in sys.version_info[:3]), "bits":64 if sys.maxsize>2**32 else 32,
            "target_s":a.seconds,"guided_requested":a.guided,"state":"sampling"}
    for k in ("SCREEN_W","SCREEN_H","FPS","REFRESH_SYSTEM","REFRESH_PIHOLE","NETWORK_TIMEOUT_SEC",
              "CAROUSEL_INTERVAL_SEC","carousel","quiet_enabled"):
        info[k.lower()] = cfg[k]
    initial = {k:v[1] for k,v in services.items()}
    report = {"run":info,"services":{"start":initial},"graphics":{"status":"pending"},
              "simulation":{"status":"pending"},"guided":{"status":"not requested" if not a.guided else "pending"}}
    cfg["long_window"] = a.seconds>=900
    probes = Probes(cfg, a.no_probes)
    note(f"Argon POD   {LABEL}   |   LCARS {version}   |   {a.seconds} s observation")
    note("Report will be saved to "+str(dst))
    if not detected:
        note("No readable version. If needed, supply --app-dir or --label.")
    if not initial["lcars"]["pid_found"]:
        note("LCARS service process not detected. Its process statistics may be unavailable.")
    if quiet(cfg):
        note("Quiet schedule is active. Repeat in daytime for an active display baseline.")
    if not probes.reason:
        note("Local DNS and API checks use loopback only. No passwords or authenticated calls.")
    note("Leave the Pi running normally without tapping it until sampling finishes.")
    mon = Monitor(cfg,a.seconds,services)
    def save(state):
        info["state"]=state
        report["monitor"],report["metrics"],report["trend"]=mon.result()
        report["services"]["end_of_sample"]={k:v[1] for k,v in mon.units.items()}
        report["local_checks"]=probes.results()
        replace_report(dst,format_report(report,baseline))
    def stop(*ignored):
        raise KeyboardInterrupt
    signal.signal(signal.SIGINT,stop)
    signal.signal(signal.SIGTERM,stop)
    if hasattr(signal,"SIGHUP") and signal.getsignal(signal.SIGHUP)!=signal.SIG_IGN:
        signal.signal(signal.SIGHUP,stop)
    try:
        mon.sample()
        save("sampling")
        progress = max(15,min(900,a.seconds//6))
        next_status = progress
        next_save = 300
        next_test = 300
        next_sample = mon.step
        while True:
            end = min(a.seconds,next_sample)
            time.sleep(max(0,mon.since+end-time.monotonic()))
            last=time.monotonic()-mon.since>=a.seconds
            mon.sample(last)
            if last:
                break
            if mon.elapsed>=next_status:
                note(f"Sampled {round(mon.elapsed)} of {a.seconds} seconds.")
                next_status+=progress
            if mon.elapsed>=next_save:
                save("sampling")
                next_save+=300
            if a.seconds>=900 and mon.elapsed>=next_test:
                if mon.units["pihole"][0]:
                    probes.once(round(mon.elapsed))
                next_test+=300
            next_sample = (math.floor((time.monotonic()-mon.since)/mon.step)+1)*mon.step
        save("sample complete")
        if not probes.reason:
            if mon.units["pihole"][0]:
                note("Checking local Pi-hole responses.")
                for i in range(5):
                    probes.once(round(time.monotonic()-mon.since))
                    if i<4:
                        time.sleep(.2)
            elif not probes.rows["api_get"]:
                probes.reason="Local Pi-hole service not detected"
        note("Checking isolated app behavior against simulated inputs.")
        report["simulation"]=run_worker("simulation",root)
        note("Checking pixel conversions, font batches and the dim overlay offscreen.")
        report["graphics"]=({"status":"skipped","reason":"Disabled by option"} if a.no_graphics
                            else run_worker("graphics",root))
        for key in ("simulation","graphics"):
            note(key.capitalize()+" checks   "+report[key]["status"])
        save("automatic checks finished")
        if a.guided:
            if sys.stdin.isatty():
                report["guided"] = guided_suite(root)
            else:
                report["guided"] = {"status":"skipped","reason":"No interactive terminal"}
        save("finished")
    except KeyboardInterrupt:
        note("Interrupted. Keeping data collected so far.")
        save("interrupted")
    except Exception as exc:
        info["error_type"]=type(exc).__name__
        note("A check failed. Saving the available results.")
        save("incomplete")
    note("\n"+info["state"].capitalize()+". Attach this one text file in the chat:")
    note(str(dst))
    values = comparison_values(report)
    note("Lowest available RAM (MiB)   "+display(values["available_ram_min_mib"]))
    note("LCARS mean RSS (MiB)         "+display(values["lcars_rss_mean_mib"]))
    note("Overall mean CPU (%)         "+display(values["system_cpu_avg_pct"]))
    return 0 if info["state"]=="finished" else 1


# Bebas Neue Regular, unmodified font. Copyright and license apply to font data only.
# Copyright © 2010 by Dharma Type.
#
# This Font Software is licensed under the SIL Open Font License, Version 1.1.
# This license is copied below, and is also available with a FAQ at:
# http://scripts.sil.org/OFL
#
#
# -----------------------------------------------------------
# SIL OPEN FONT LICENSE Version 1.1 - 26 February 2007
# -----------------------------------------------------------
#
# PREAMBLE
# The goals of the Open Font License (OFL) are to stimulate worldwide
# development of collaborative font projects, to support the font creation
# efforts of academic and linguistic communities, and to provide a free and
# open framework in which fonts may be shared and improved in partnership
# with others.
#
# The OFL allows the licensed fonts to be used, studied, modified and
# redistributed freely as long as they are not sold by themselves. The
# fonts, including any derivative works, can be bundled, embedded,
# redistributed and/or sold with any software provided that any reserved
# names are not used by derivative works. The fonts and derivatives,
# however, cannot be released under any other type of license. The
# requirement for fonts to remain under this license does not apply
# to any document created using the fonts or their derivatives.
#
# DEFINITIONS
# "Font Software" refers to the set of files released by the Copyright
# Holder(s) under this license and clearly marked as such. This may
# include source files, build scripts and documentation.
#
# "Reserved Font Name" refers to any names specified as such after the
# copyright statement(s).
#
# "Original Version" refers to the collection of Font Software components as
# distributed by the Copyright Holder(s).
#
# "Modified Version" refers to any derivative made by adding to, deleting,
# or substituting -- in part or in whole -- any of the components of the
# Original Version, by changing formats or by porting the Font Software to a
# new environment.
#
# "Author" refers to any designer, engineer, programmer, technical
# writer or other person who contributed to the Font Software.
#
# PERMISSION & CONDITIONS
# Permission is hereby granted, free of charge, to any person obtaining
# a copy of the Font Software, to use, study, copy, merge, embed, modify,
# redistribute, and sell modified and unmodified copies of the Font
# Software, subject to the following conditions:
#
# 1) Neither the Font Software nor any of its individual components,
# in Original or Modified Versions, may be sold by itself.
#
# 2) Original or Modified Versions of the Font Software may be bundled,
# redistributed and/or sold with any software, provided that each copy
# contains the above copyright notice and this license. These can be
# included either as stand-alone text files, human-readable headers or
# in the appropriate machine-readable metadata fields within text or
# binary files as long as those fields can be easily viewed by the user.
#
# 3) No Modified Version of the Font Software may use the Reserved Font
# Name(s) unless explicit written permission is granted by the corresponding
# Copyright Holder. This restriction only applies to the primary font name as
# presented to the users.
#
# 4) The name(s) of the Copyright Holder(s) or the Author(s) of the Font
# Software shall not be used to promote, endorse or advertise any
# Modified Version, except to acknowledge the contribution(s) of the
# Copyright Holder(s) and the Author(s) or with their explicit written
# permission.
#
# 5) The Font Software, modified or unmodified, in part or in whole,
# must be distributed entirely under this license, and must not be
# distributed under any other license. The requirement for fonts to
# remain under this license does not apply to any document created
# using the Font Software.
#
# TERMINATION
# This license becomes null and void if any of the above conditions are
# not met.
#
# DISCLAIMER
# THE FONT SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND,
# EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO ANY WARRANTIES OF
# MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT
# OF COPYRIGHT, PATENT, TRADEMARK, OR OTHER RIGHT. IN NO EVENT SHALL THE
# COPYRIGHT HOLDER BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY,
# INCLUDING ANY GENERAL, SPECIAL, INDIRECT, INCIDENTAL, OR CONSEQUENTIAL
# DAMAGES, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING
# FROM, OUT OF THE USE OR INABILITY TO USE THE FONT SOFTWARE OR FROM
# OTHER DEALINGS IN THE FONT SOFTWARE.
_BEBAS_NEUE=b"""
eNrsvQd4XMXVNz7n3u2qu6u+krzSqmslqxfXVXPBvUumWLIld8tGlsGmGFNswBAwPRAgEAghCSRrE1MdWoCYZrppAQxJCAFC
QlNo1n6/OfdukyWbhPd7vuf//F+t587cqWfOOXPOmXPnXgsSQthxMYjEya1tk5LOSzpRCAWZon/y7Fnzbht9BZLj/iRE9gWT
5y1o/nrs3v1CpM8WwuqeNW901ep5J/9RCLoJlTqXrevasHhmXL0QsV4hjKctO6XfHfdgxnT014/yc5ZvWLHuxrqk54Uof0yI
+OQVXRs3ID8R7TMRW1as3bJ8zCHPc0Ic3y3E9vdX9nR122/+eSvKV6K8biUyjIfUatwjT+StXNe/ec8D5T2YwO1CmG9bu35Z
16gNvoeFUNG/+pd1XZs3qI0JGaifh/ru3q51PZvElejLjPqG8zas39jfkPrNQiFyAUfsnA19PRsuuq33QcD7Feo/LUhQICAS
EAv6VEwXZtEpjEBOkZgvfoQa58YnCxU/lKvnDb6M64zA6MBotUTmRP7Re5wDtHpenXHvkoRxX4oE9QNZcvDGe2+T8evbb/8M
bRvUEnUXbs0aCfCn0rm0C6MKZafSjvtpWkwnidl0K3JjTCZFUYwKcSsRHrl1ytwZwifivgrosN1NJ7mFkOQUyj5ln8SIBrvI
5QaxGFOlZ+kFodBL9Dqub9CbKFdEHLijA6njxQm4LhGrcF0j/orr38QHuH4kvsT135QqiK6iq3D9Mf0Y1920G9cn6SlcZb8q
+j2EMb/fX5r2U57ApL4QItAZTole/LpFt5yFPhfEgQGknwgMBAbEJPwmiol0euAh2h7YG7xXXbREzacFEo/3iv1z23cTXdLh
p/sswiKWbdgtzM17wZ3ZBlEi0z7bWEO1wWNJNhtsesZEpV4pNWUaOSOm+fcJQI5VGLcBQzHISWj+PXCu/WTOfXK2rbvz6II5
7X7fBe3yvrt1d5G8v9citAzR2uHaXSiz7rdsE2TwXbBsfrBA/vls45VaJd+UajTEl9xLge1+w492K6L1LmO3SbTKpSBa9N9G
cZa4SFwjbhG/FQ+QjVIol5bRevoDPacUKTWKT7WrWWqxeqL6M/U36t3qo+rH6lcGgyHRkGkoMtQYfIbphmsM+wz7jfnGSuN4
41TjAuMZxgeMfzS+Zfy78UsTmeJM6aZ8U6VpvGmT6WzTb0z3m54w/dP0rTnV7DGPNo81LzVfbn7Y/Iz5c3PAEmNJtbRbui0/
tfzaco/lD5bnLG9a/mb53DrZOs+6xPpz61vWv9vybP22R20HbG/Y3o/piTk55szYxbHLY/tit8Y+FPt2XEKcK+7WOH/cvrgP
4wbilfj4+Iz4gviq+AnxF8VfE39L/GPxXySIhNiEtIS8hFkJ/QnbEi5O+HHCrQnPJrye8NeETxO+TqREa6I9MT0xJ7E4sTKx
MbEpcWrinMSOxK7EVYknJ25JPDvxwsTLEq9NvDnxl4m7E+9LfCTxycQXEl9PfDfx74mfJn5tJ7vVbren23PsxfZKe6O9yT7V
PsfeYe+yr7KfbN9iP9t+of0y+7X2m+2/tO+232d/xP6k/QX76/Z37X+3f2r/2kEOq8PuSHfkOIodlY5GR5NjhmOB40RHj2Od
Y5PjTMd2x48cVzlucPzccadjr+P3jscdzzpecbzl+KvjH44vHYedRmecM9mZ5cx3ljlrneOdbc4ZzgXOE509znXOTc4zndud
P3Je5bzB+XPnnc69zt87H3c+63zF+Zbzr85/OL90Hk4yJsUlJSdlJeUnlSXVJo1PakuakbQg6fPkMckbkvemxKVUp/SmXJby
19QzU3enZabtTPt1ekL61vQd6ZekX51+Y/pt6b9Jvzv9wfQn0g9kmDOKMk53JbpaXHdmikx35lmZL2bZskqzzsiOz27K/mX2
t6MyRm0e9ZRbcXvc/TnGnMacm3I+zbXnrs99OPcbj8uzPs+Y15h3S95Afkr+KflP5h/K/1eBKEgscBdUFPgKZhd0Fmwo2F6w
u+CFwrjCysKFhacXvlk0rmh+0Zainxd9U+woLi4+ofji4oMlWSUTS7pKtpScXXJdyV0lz5R8UPKv0tLShaWXl/pL3/JavGO8
Hd7Tvdd6fxv5KxtddmnZh+VXjo4fvXD046OfrYiryK8YV7Gs4oyKH1c8UfFh5YTKeZUrKndVPlD5UVVn1S+qDlZ9Vd1b/XxN
XE1yTVbNxJoNNdfW3FxbXPtS3a/qPq9Pr1/WMLNhoNHT+PSYK8bmj71u7JvjssbVjesYt3Xcp+Pzx186/vMJd034+4RPJyZP
rJw4c+Kaibsm/n7i2xMDvmbfeb6nfX9rym6a3/RUc1JzRfOM5iXNJzef3ry9+dLma5tvab6z+Z7mR5qfbn6l+Z3mvzd/rv2w
xhPE/VJeG6xI+9UMPU0iSTXpaUXEQ3NpaVU0KA/raYPIU67X00aRoZyjp00iV+nU02YxV4nX0xaRSx/raWtE2iZ6aauejhEl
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
P0Pn/5Xep7/RB/R3+pA+oo/pH/QJ/ZP+RZ/SZ/Q5fUFf0gD9G1bC1+JHkADvirdhE1wC2dki3mGP81vidfqGvqXvDDMXTJ9u
alra13NKj7lpXdeyvvW95qb1K9b39qwxN7V1LdvU32Pe1Luqsq2iKqZl2aq+ZZvWLV/bs9nW0r2+v2vZsp7eflPrsi60QtS3
vqtfr9xkauM+TW1caGsLVTe36aO06aNwg8q2mMnh3mVeRWVVlW1yqJlhytKuvpgp4TrK1ONMUzW4p+o9TtV6NE3tX7W2uydG
dlLRVFNRXVEZc9zQzqvrTNN5dqbpDKGe22yYjiE1mGoqTDO1KjMjqtTUqm29K0yzeOi4WSs39a7o6tu0bm3Xpn7zLA2QmFkb
13ZtXBmBvNo601ytq7kRXSF3HufGzBsCXlVlg9awrkKLG9sM84EA0/yI5nVVet0mvW6TaYEG1YIoqBbo6Fmgoce4oG8VJrCA
kWRapAGwKAyAdVH3qp6+no2rNpoWrejrOqUnpiNcaOrgLNNibmZbHOaCLo0WXfpgXTp1u3oieag6ZlkEDy0Lt+4OzQu1mk09
GvP0aMzTE2aeHr37nijmmRSz4gjmqbatCDPPSsk8KyOmsYoHsK4ql5ssbO6VVavNq/S+V+lstIoxpOG4ul5jp7omZqfVR7BT
feyaFX09Pb1ru3q7Vy0zrdWovTaSt1oMa8O8VWnq1TDf2yXPPvat37Cyx9QbyWd1ag/ItF6j6Pooiq7X+Wz9EXxWb+rTRu6L
5LN600ZtsI1H8FmjzjuVhn7JX/2R/FWt12nW6zSbNmnQbIqCZpOOt006f21i/tqk8dep2sCnRvDXqSH+OlXjry0RhNmi8ddp
Gn+dFqa8BKW6sUaLmxq1uLnFfFpP3/rytctNGFpG/afKO0v/ShADCfPy9Zv6OF51CpdvXLVZlm/ENHplomfVipX9skLvKu5A
9ltV0VChx5V6XKXH1Xpco8e1elynx/V63KDHjVaGT7oQLBJCTkgYZcKmQSmTVoZTS0lIuZ6Eletp0HJSg5crMsSc4jHkZp/H
4IQcQyb0MWRSG0NLyTG4nhyD62ljcFIbgyvyGDKlzaee8VJR0dyox1V6rOOlXsdLvY6Xeh0v9Tpe6nW81HP7qsraaj2usQJy
HndlLEOspTfGSEj1dCyDqN9o4za12pavWrGpr6cb60DrukIHpUInWYU+dEWD3kQnbUWzoW1T33rtRpsP4kkc68sCca2lZ92G
/i0be/o1QKu0CVVV1OkTrzVJ5l3L629SwyStfWVlvR5XW3s29kOw9Pd06zl1ekcaJqvAwRy36Bytg1ldUW/llbBs/bqlVl4M
MqWXNcdocUt511p9ZWjTlXl6XKfHTVZeiBGt9TVUqbeo0mtW1euxDkF1rR7r5dV6eTWXt1Voc22bNKmV515RUSGPKgiv2y8W
tLd1uN3T7hXxc6b5TfMWt/trXP6ijs7l7p0L2v1Kfpd2yHeZZ6krJ8cvOvyixdO6B3uXls7mMj95/e7O5WV+xevJ8eSU+VWv
u/suNSlZNLf4nS3uzs7m3UpSS/PufLXFr7TM3+z2x3qQaOnq9htmb96jKAq68ef0ZObI3D3xydSc6UbS07zHSU6UefxidntP
x54UUnhAg9evlvqTW9rleP6Ulha9gsvd7fY/PNtvKFi8p4jiWtqWtflNbe05fjW/Y+7x7ajs2tnu9s+ejSwfavsbZKqho8O9
W6sNiIqQpd+5/RWyvELWfHh2uxvY2Nnl9ttmt3cixy3LbDJVJ1N1na7Ojo4OF7Dlj21Z5hdz2/1imqycg3vXNH+2TGVP67o3
USyTNe41iqUdHd1dHX4q7ejQZ9Dh7sZ8PM0dZX6j1w0IDPldmJO5ZXa73+xp9ls8zaAAmnSW+U2MbmDC3b3bvLTZLQvldF0a
+PLqN3S2LfMbS3JQ2OLe6d6JsXZXGPOBoTntnbNdXXM72j0dOR1uv29eO8pcEi86KGV+s9dvbSndgw0lY92CW0+zB+ziae7y
K0uX+2kZAPGbS8r8Vq9bQhuPaRnEUrfswe/r7JBVOlsZWpt3jzVetLQ1l+SEGCfGG81IsVovVAoQAHt+p7ttp6dLEpWRLVyS
IH63C0AGoQRpPV2t2hBxIzT356GVcIWnFtko3ssTuisuVqhtGMXlyekoARMneHcrSpu/u6u1zJ/oRVW325/QcpzsAAlQyJ8o
7+biLpHpZUdHiYwUN3CwDCP77S2d7p2dbr8daCvzO7zT5rfvNnS3duT543o8m8v8Tu+0Oe3T5mmZrhzkOzk/ybtbOFoWtO92
OFr81NXst5fKJQfWat6dIC+JuPgpBbRQ82e375bow3ybd4LCGDaxJMeDZsG0SyuXTbCSZU4HZjIZ8E9GbjSxRiDhbiGcHuCr
xS8m7MH2mKmV7MUWVWmb3+53eJrdbf54sF+cBywHVkxCTidguCctjbCZc4rm5maJiSQAgrLdSZZS/0WlrlzgLQWTTS4t86d6
d5OM04B4Gad7d6syzvDuNsjY5d1tlHGmd7dJxlne3WYZZ3t3W2Q8yrvbKuNSrydICL+pEyj3uMv9dKJcNmV+b0RhSqjwZK2w
LKKwIFTYpxW6vcKfUDrShOVc92pzlRONnF8O5ucGXLmYn4w9mJ+M8zA/GedjfjIuwPxkXIj5ybgI85NxMeYn4xLMT8blXvc4
5tzRXgyb1umG9KPOFqYtVmO5ZN4Kr390qX80FmYl1sRk9whk9XQ1eKSEP2oNl5x9VZDWu+NNbZL1/JUlu42U3NYO6ShnWR2B
npHq1HjdtQx5LXrT6rQdOSbW77CwyHyR8jvt/ZwJnobdNZQs51oHfGACw8OPVdPVUOav95anjivzNxyrKjh8Gao3gkQiJd9d
7p4sZQNQO3XnzsmeyRAm7dCAEL9QTQ1EyUnA8BgIsRR/KqoZIFfzudruWNHsj2kp7dlZ7nG7x+1En2Ojq7nLtf78JqwGvbbb
3ymFi29O+10Gt9HtustQYMzoaJYi1wbp7eEWnkmdflPL0HXbKcWepp4MLZ3dHr8R2hXFhpYuF9KdUuQNbdMF0KAIPJNAYw9G
mCRVl62FR0F/wwzi0YSrCYsYxDCC4YxH9IoeJRD5EggVV12khscCI4wL4sKNXGOBjgvPOKBpfKjIb+PySZ7JclBJxQkhFMrJ
aJj2i/nt5e5x0OwSej3TLeHSSeE35eNuaqQRoxFxOG7XqeWRLD8xApKWILk6paUzdMpBEvsgP8olFif5U1vaZ7ugXN3jOsp3
V1AS1m1TVOlc1+yo0uZh2x6tRYvXP6b0aAO2ev1jS3cCNsljmNSIVUHQcn8FWrTxlCV/FmiY74Kl1qxNXTKoB8unHCtP63+S
d7cNSifY5D9k6cn/U1ws5yTl2DgPRFUEv+R06HBOhgAeUxrEyhTcjS3N8eh40WcTQsFUoCBZW/YwS7DCneX+Oqzy40bIn4bu
KMnpr0d6utffiGiGxGIb0O2eBA0cxNZMr2Ro/wwkZ3n3CDEJidlIkEzM8e4hzpmLBOfMk3UmIzFf1pGJBbKOTCyUdWRikfcu
+foaUu1IEac6vHeRlrcYKS3veFmPZOoEWY9TJ8p6nDpJ1uPUEjlmGxKdckyZ6JJjysRSOaZMLJN1piDRLevIRI+sIxPLZR2Z
WMFwtSK1kuGSqVUMl0ytZrhkag3DJVNrGS6ZWsdwyVQvwyVT64HjcSECbuA7vw/Jk7VkE5J9Eul814y7jdC1ep1+LSnrbOI6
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
f9pc+p0ahmmONtuO3d7XeNSmtG3kttLrFN9QB1KlSKeT04bNTd5RfUzHJiWdNLk12vPUNnk4yi4+4Qj3k2nxrJFJLYah9Esh
SrcwRYP5b0RxwJxQ/gH9XLJcX2djHaXLZx6QAyJZlRJyulQiMOy2RUlu6jJqosHuyM8pDPpgzLq0rK0OSoHaet7vz5yxaO5c
l/Y3tR+W+dLfu3bMgtrIzjsxL/vEuw/frn8rly1Xs3D50uRelv1jQfEsrV828Ty1OdKLcNZGmr+xV2nv7o5unSBG+7wG+aYa
+0cs2MsaTUuE3L2K4NYlQSToe1f54MCpuSV45yo7/8f06b3Tp6N76fkYfJzGQrt16x7/Tsb0Gl0Caae+5fMLObJb3Kex/Wgh
Hergc4OCeGuQXTVWkxtp3VNjsyqsiHV2r5DNjJJJv287X+WwTcDeI7bRfapu4cbsHZLD7dKnWj0Sf0u0SHw/F82/oyT2C6N5
tVEjhsQUeK+TZfIanffuDj0z6WTeW6PznobBfPDkOrZcsKfQvBigvLpUPl/zshcLBorT4zRCH0oTtdqeFLHj3DK/N8vlylrN
/hgl5fB7eW53npJ9+MMFx2NM7pupdnLU066h+a+MkP9SVP6cUP6zI9R/LiL/RxH5L+ieHq1+cyhfewomcbCOcZArKnxlcVBR
mo9PUI/JqLD7FtplKVjYyyycK3I9zqT8IqlOCFgwH+HPK4hEFK0b05Ae9utVT5/FOMPG8cNJ7XFpWSHnXqlbPX5uGIlhiHeF
ID4YNfOlofxX9ZlIKveF13F4s6bvY536jlr+VE/s+inKlJ7VlwOUd5VRh1v172Qr2aE9pgnTlztk9MSOcxYH2PFF7jG1vuQv
YXWlUrO5RqlcMvnCKqVK9vu+ksGhlV4bLBL8fwWjf6bNmfoTslQxXP5LUflzQvnPjlD/Of3tkRhcLmKrc5Qv02ZW1WFcF047
SzO1OrW6XjovCj1mz84t/ccp01duOat/tjJ3JS2nhe+9N/irweu++EL/bjhLaKvI8mWYsU8Ziln0yZhVNXTYPZds3zRNmbZm
ey+V0OWDAaLB3sGDgJt7YrjP1deExptD81+Kyp8Tyn92hPrP6d5Jp+7Dt0ovklGe+IXVqzA/6yJd+qh1uQ6TVWKingW7Kj0b
zzxKDc88M/jgUhroXjpok7LXGfKYX6BDfB9DMDT/5aj8OaH8A3p+8Nm6IgxRz6oVPs8ZeW8acm+OeubNp6mjyq1Rz7jZp8qS
cJ0+XkxE+S7tKX/EU2T5/yqI4LNbrh8fvuf+E0JW8Jlcnhi+Z3js4edQ0PryVF/k8ypFYiTqPkm/X6fXTx5SnhL1XEsRqeGn
Njx+2lGe6pzEXxSPLndFPfWRJ/NDTzy4PCvqyYgiT4VH3Y8acu8ecp8T9cRFkf9bdtS9Z0j9vKgnLorI13cT63R4CqJ8eYp8
MhHxpEJ+yzzkn2f8FUf59xVRMuS+NMrPL99FifTvK/JUZ9AXzuOVh/B3B9+PDpdzfxVh/zOXVw57H/R/K6I6yu+tyP/zNcLf
LU8uRvq5FXkWJsK/rYj6KL+2Ihp0fGl+d0VURfm35RlTWR70ayva/5AS8jsrYmzQ+8v+ZvmOwQj37DWW/39ApLdYERNC+LiC
608M7Qa1e9/w5SF6NolIH64imoeUt0T5bBXROqS8LUSfTr6fFCr/lO8nh+8Zf1PCPkYunxrlc1TEcXwPqURfSiuAnm6U/oup
G8WQetOifJKKmK7fL9TvZ0TUl3ieGfYZMd/NivKlKfL77lH3c4bcz43yySli3pDy+VE+OEUsiPK9KWIh3wd9bor0ZUX4tuRZ
t0ifliLfhZP3ui9LvnMW8u/w/fEi0t+jiBOGlJ+o96d5YBRxUth7wOVLorwJ7AuPuu+K8iooYml418T9LYvaRyuie8h9j36/
Tq+/fEj5iqjdmSJWRu3KFLEqBM/ZPP7qsOXM92uG3K+NsKxl/+tCekcr79XvW/T79VGWuKL/rz9BC1zR/4egoFWr6P+bUPh+
45D7/ijrWNH/R6Nw+SlR1rAiTo2yghWxWb9fp4+/RUTanIo4LcrWVMTpIfj7uP4ZYUuM78+MsswUsXXI/VlRFp0inTdR5Wfr
/9ORZsEp4pywpcP350ZZPoo4b8j99iiLSRE7hpSfH7ZPuL8LouwYRVw45H5nlD2jiIvYh50tDorPwD8Z0GuF4imfLZPMplQy
mJXp0/yp2EzK45zYA/aJoONVCJNZmFbBbrFarMtiyGw2dNmMisHgM8gNaDnalGltgJLv1chXE6pvMBvNBuPR2hm7bGQ0+ngD
muGCMVBYkJ/n8rhys7MwiXRnrjM3OdbmKnVIV2JdvXz0bmIvCns9YR2bPMg1IS+p2oz9elth63HZjsTmnsqqsaqSVt5ozvfk
rHj5ZZpRVW4YP1atzU9KjbOuH1M7+G1FrS9vspKVZS3Y2Cpx5wHu/s1PR9JhddT6qvRTnau0sxTLzPyQRLrNfdpDkqxMV0Z8
enya/qDEYkvVwQz6h6W3g+HFbksCt7i+vroaIS/Pgb/VEqoxtT+pHcMXX+ktpUmpt6QmSWjCpz1VWJjNe428XZrmrwQ57PL/
P+ENA1vNaQSU22WT7ZF5Hb4Yg8FgNpjtiQazfCzuzNHPfw6e/12L0iKf+nbTy4Ne/n9VBG3AzD3SLs9JxlDTgp7o1Bly360u
kU+I0tSZKQX2gsJEkzmztL6afVyhyZqlt6S2Tpsyu3+TPbmzS/Ol/zm/dPY1afbGRnvaNd1Kxeq5j0n/82Nz14xWurtL5jd9
09b2TdP8Ej47EuikjfQFrNT+vbERJ91cEop06fJJky4AQxfgQ8podLGbRPpxU/UqRGqX3AyGio/aGGxntXvszlyelLPanqQ7
EDxgKungL+6tcY3q7U6oGpXWS18M3tyYk0fzBmNrMrKv1/5PJ7ob8MbIHZ1BUfSdTPoMHV/6aQvZte6fkr/jxtHt43rn99Ku
7u7BDbRrcMP/o6dz/F6FoMrg7pG/M0ViBZ8t0PdhzpB/raqurh6I+cPG0Y25ccf1KikzE/M92s68kPXsE5A/MzWCZfLHuahP
riHd962qhiXa4R+XL0srVrcNW95xjz3d4yiS2/h6LPq6Os1pKpc9T1O6NbCqsCcsrJgwfnRWZuNKef5m/LTK3BcGH50+bU1T
0wlVZZ62aa3yEI7vtFk1TfkJ3ZEnh0aLvXsLpUzS+cuLFa4ajH3S903SEy2fksmVbzB1CZOJPffmpRYILK85yHBlEW2wZLYd
o5GvXKsv5/x9GoAz5emW0aLc48jPyc91Sp9kxBMCzQ8XTEVgRzt+q0mg/nnSn5xbkF+Uk5OdXrty3sxZcwuKSgvmzbEtnt84
oc3jbawo7s4tqs7LbSrPn7+4Y356Y1uCkjilYcL8Dm13SeeCO2zg9Crf6Fg+tQzoaZrJiL26fM1erNS27ky5mJiY+Jh46UJM
lB6oek8tn0rAOqq1e9R3X9y/uaamV1l7Vje9PljYfdafyT74T0mXAtClF+OMElv3JstDiiG6qIoUwtv0pzMm3Jj4URTzSv4Q
FJdFVFfkk5ej1tcQPEpke+z2HM8QBOtyzCPPp5mrQyL9NO2U18okyn3YqozyjZvA7sX6ia2tN7S1mej87l9Uz51544Lj+X/Y
wqz6+GRyvjh1r52MzG9xmJc8iKbKA2uqMJpU46rwYpe+WUOXPGntlQulUKuobjtGzQ5fcia2zpn5mXk5o+RxZTBMnlWeJ5DC
IXxuTS6bIfpJqs7TFt4uz6+NylayJo+bEBYZq+8+fkFcUltBxY7xc2eeCcnRekZb2xmtus5YC4qZWPLJAw7Rfhzpd9LOyBA7
cDwk3qbj7tigtHd3Hr5V6ttMYKcf2MnEnrpCtPqakkyKARiCnhVYJoaoqRqNmuqFBCwszMqCnVBRONpbklWQlZ/rRheuMqsm
CdlKiNRMobXgCM02nNrUkVvgyVk0Z86i1oLcjnlj8DcBf7aO+RNqJicpzpaarPkdHfOzuguUpMk1WBP0y0n1k/Bv8IFZLbPw
T3okMI+1ISrH6NyrUVkTJ6CU9BwxH6pdEHS80g1LI6isi4Rj1DySyiwXMqLkgkdz1wc1QsS8+yNJPGfh7WMklaMJDAVx9d20
AjQGpaN2iKR5XuRTgs+lhUqjHpX3abzjkOXuT+V9EuqfwPc5n8v7+ODOlnID8l5SvZvvPQPR/ecdDlrwC7k8/0N5n6GvIYUK
BoP3K/m+8Du5xjyBveLftH2o1qyP0JoNR2pNa5BXjlwKHXV1NTUIefibNqbuX3Vj+DLR+40X/+QXEQMPiafodBix0RqzVqqw
OvZcJhqsusaUCvO840qL48snkaMyzT3YytLuITEAmFlbJgyjLetD2rBuWG0ZVR7UllZXaepRtaWnILuwMNvuzGuurYb1VjEq
ZftTCRVtJUXjPGmp3uL8usaGmtIZ1bnF6bET+a2DveIzQFkGXVmg68qEY+vK+rCMbWBd6fgeunJIo2PryugGuq4sE16PI491
pXVYXTm8qmQGWFTbDKs8OS3NVeJwaBhKS6+srQYL5Jd4UzOLRqVPrMjKTPW6UiRHOD2lMUrylPy6MdIHGngIturpx9SStTM0
ikVqSWuUlqyv9Ziv337W9JycSaS0JUykssGXJs6+9Le/Za7ZC645PUpHOo6tI2uHoPZYOjK6fqSOlIehoxAb1JH11VE68nig
En/NcfeeblScxQWFjMX0rNLSbq/XGpi4Nqe2cjkQJ72rmNPX4DEpO5t8E2wWbGDsZOAjMVACCpQA5qQtaHkkRu2SJ9gb1JlD
xGBBnsWari3pY+q6E+rXVAPCJKfiKCsolLsxXuj/2DimzhTjTRt1QkFN5Sws+NJZXu+sUmmdeLBev6TTh9N1tVLX1Wm6DhA4
5YFw1bP7khfXT6JxE8cPni01nRuz/AazTMcOq0xqOodxeE1XH6HpILXy8jIyhMgry/MWF2Z4MnJHZaGLtFJrUHpB0UXpuSFq
LiUs0xpLSxtravhaqP9NG1vraU1T0nyptWPH1qb6kGz11I4l++jc0fj3YtXoKvzjfclezD5Eoxgio9zpkAL45f+7aeTjW0G5
hPmOQKP8giCNhtVUyUkRNFoUSaDq+jX5Go0i6SMp9hEIBDJpemAAekDbPZVIhart3b/H3umYWsA2rBbACE/RviO0QMTzq/C+
KVILzAtpAfQwQHLPdJwmWDOCWkDhpbkqasfkCumAI0u/935pOA1QdTQNMAAN8AR49rdRGqBkiAYwCfnK1qqQjI7eK0kZVTpU
/h+tSVDDREj/o1Q/UvZb/qdkv+37yH4h3/Mdbockj1psj1QAx9ghRcv+2UNk/wB4Re6PTouS/SVDZL8BmwSDcUVIpkehtXSo
5D9K7SPkvuW/kvu2EeX+AOS+ZjNP9I2LlPsacKuC8j8s9b3DSX3LD5H6tqNLfYDyJckdDla4LvXlF+W0dR7e30TJ/DPDMn8A
Mv8JXeY3+ybqMj8omEKyP2pvM5LEt/xPSHzb95f4A5h5iDoREj+CKrrkD8p773Dy3vJD5L3t6PJeDOje2lTtNIEKIa9ST2jT
qAwn7uu+h7gfOFLcS3kP0j+lDJX3qqoskc6ykeW9Epb3aDTAPrIpmhhND8p7cIJqWBZyhcn3YzNC4v6Iwghp7/yPpT2NKO55
Tz/ATw/KxB1R8r54BIufICzIvDzkvzIExX3JSOb+MC2CumEYW//I2sMK+7r/EWE/cExhL6U9H1kZVtobhGHHEKcYDZX2zpGk
PUWKe7YNIO/ZH7Y5St4Xj2DrBzEV9HNJt3fJSIb+kZWHk/Z1/7m0HxhJ2mM2X+sekgm+scNY+ZAnECJGtSdo7pfT8MK+7r8W
9gMjC3vIeqzNL4d4s4C8HSGXlhhO2ithaY8ZfqMEpT2s5KEWvkVOkIxR8ukowr7uBwv7ge8n7PmEDKR9mDrD2vcC1BH8foIm
hQzDC/u6/1rYD4ws7CHraYH4t5o/1MczMcLH4zvSuh/hcdxQcU8LRpD3S8RTqusI+368dL1M0OW9bRh5vycs75eIAUA9opdn
YsiLM2FYL09UeVDq2/4rqX/Z0aQ+sPsZ4PwP/TwTw34C3/f28wxpdGw/T3SDI8W/LYuJ/MPFv2SD7yP/l4DlXMf09IyfoVEt
Uv7bjib/fztE/oMmAxjnP/T1jB+C3mP5eqLrH6EFIpH7/bWAxOSRagBaAHP6Gnx2bF/PxAhfj284q9+Wri3t/0oRSPiOpgmW
iC+B+WF8PeOlr2eCZvfbhmiCP4U0AWb5DWZ5TF/PxAhfj29kyz8oxX6QMqAF318bAP4vw1Q6mrdnYtjb4xvO+tep9N8pBEml
kTQCBc7ByK8e5RsA5Lls0uCnk/SvAMilu4pPz8n3hz20mDL49O8E0k4tjQkMKD3DlE/Uywu4/AmUTxm2XPZ/yjDtfXp5LpfL
9lOHLZfjrxumfWuwPZcf2b41Aj6t/bRhyz2h8hlHlutfVLhCrA5hM/gBGg2bcsUXr8Yfn8+4gGuaxNi92uLQnoXbpVdKOTn4
lY8CuYVJ1CyocFbHXt2GqpYrx+yZkbe6vnr1knO1U7LiCvobn3aR+jb4FZMIf1rwPR/5Uk4QIvrb6sF/rGbv3wV6e5uYsdei
a7EY3mSBfQ3yTQT5rmloxya/FOZLQ5lhxzBFHfc4wm/VJ3ucGrwYMi9v9fhqOeq5Em5Vnj6mVxhzZhEj32vQz4AYVUXDYOhr
GxKLwTBq9erb+J/2p52SFTfp7/qPkoYChV+qCmPAob0bYK+2mz3yPFFVb/zcWGDhx5Q3+Kd3Zq0WET2pR+nJ4QjjUq2vTrV7
alavVuLnxvcq+1YPvvjOO4N/0k6G0yL+ykqOOEl7HO8J7VgN+Lc14vBG+PM7Lvn9reDedeRq8twNLBpnESMnbNGYjjBpeKqb
UkflZWS6XJkr586aPS+nyJ3eaVy9+s/5Ld7q44rzcnLyprfJsx7lC2pLG10FsyRO5ZPIdsZEBPxG+RxdQgZsbIh6YG1YKvSn
sXkRtfBv67DVAD+gL9Y/pQIGMWvgai/WaJ+Fke/b8MRqq79dvdp45BSUuSNOgdclFYOrrwAwab5k1viLdFgEzQqKOl4K8iMP
0mP1EVnpBe17CFxf/g8S1CXtN5rDH4u35ana9iKIYs/ylpaKCoSPtKiihd+0ockkz4vHi0xfenwcf+rQbFDlfyghRRC2Q8mE
fpz1hfWphdXm+lRzqrnQPGH1tZmXJi1OujTz2tVTZsygMzbkLGi98cbWBTkbas8/X2hvJ9DF6FdaNpN9rWajosZLO0BVViYm
WFWKtSkiBoa2ieRhjTiKiSmIgWbJHJU5KjvLlZGeNuQTM3bLqNJ6rCkO1WYOcm2Y5Tfx5Hf+cGmqtFQ6qyxV9kX2yQjVlmon
QvKi5MnJix5wTnbun3nPzJvxh2j//v2Ucs89wbdqzhhRwxA0DGUtGfx4iVQxx64vNZJ1CSVp1UnUBg6IT5VPsMaKfPlhlyck
UIdcp/IAm6JKijmFPPwTfMENRAO99ZfukTpj8uR5uS4XjFlXbtWkefTJvEmLXXmDjjzXYu251QHxDo+S6xulff9f7uVUlflC
ni8Q6hx07+YXbaqDnxWrDX1pzKP3PU+OU+TKo0/Q86R5g455k2T/yej/W/SfIxp8tanBXbMK6btK7pigIGArwNTskOsedoLR
YJRzyhHu0px8e3LwlWeMWcvGe3B2QQOH53j5BBgTGRMqGxJdGePHZ7gSG6oa6u/1pC9O99xb37B4VNHVkxyKY9LVRaN4zumA
KcAw8Rvs7HJVpNOG5NMDKY+AAaORMWDskh8CnwNQckrdmpBmODRbK4gJCUcyQwWMpIegqAzCVRQJQgRoEpqxOp3NTIGQVgOd
F+nyWFFnDVVtY++eMuVu5ZPFh68MUfH1UB8aFVcwFfn7D0skFUN9yJ1oLYIHXdxdpKxd/N0hxgp5xZe061iSJP1Pf6Jd8r2q
YH2FtmjfcqVK8tJFR2tvz0nOIe/gy3TR4mCLL75Hiy8GYyNa7PoeLXYNbgi2CNxG3sCAtLp3m7pbR2q12yRak3XobLMxuxJY
C1dCayvUQ9qzwwuokK2aODHp7hj5RaGg+ZAkT97CsjHw1zKwwdNsG6fMVnZE5UIjOKSOZo2gmzj1IUtnfPWD8gKzYbM0HaTN
Q29QGfuc4uT3fczy/WmabpBeIuwou2WvkLOyR7udlUw9HyKu16Li8dUleauv5KvSyJ1uZksIvRbqvY4wF5XfoZaw50fMJSo3
ai7OEeYC7RWcjdRVb4hredxM6djWPiwkN/XdQp+H9hJiJPQMN++53hBXcNvhrcqwEy5kVYazQlalMwI+Bo3flnsfVvp+LPMY
kefLsaryZPp0/h6PWKS9S65K5TjL4dCNK8CXyjhO9cTPmN3YOHvK9NkNDbPp/5R2JcBtHed5dx/wHi4eAAiAOIkbIMAbBMBb
j6RIWRTES5Rk0DpMSpFISqJ1OoqqyqwryXUcN+44djxOJk5sp+44jWs3dVI7bpO6HteZWOkkaVRP4plm3IzSNJmkTd2ZTGOB
/f99DyBI6qATie8BeNhd7P57/P+//7/fP724ePo0XISfqbtG+9VSU3KLQdJQzbpyQdcTsGRRJEQ0ika9DhcbC1ohstlYygHM
Cu9mKDyX28zv104XfwQ9i6+RL/HfAF4uqOd+V49ui5nP27K68lpy3DDI/QLPHZGDGsrWZOcCwZgSV8EilGpkhiK2b+e1wJNu
MJISqge6Q64R+Fjnp7BpmTQO4wKu6HF39zm42Gvvvfce37/4IXm8xA2LMugKN1RyQGpIm1j+BV0EOTNAnpZNXhcjGms1yO94
YsGJ2H7AN/Ac5gpSKHCWkjNnUaR1K77xwXWJ8cS/cKCUB4dQfF0iDZ6XB2aF24l5tVQqjKkQHQEScCLIKD9TvQ5kNKR6G2bh
M3oaUpFjivZ0TXd2d3dOd/XQ12L9/YX/leX+zqHdptx2066hD4Z2mQYHTLuH/PwE48v0BJNAJoqRYXmwqtKkE7UiIy57jRXW
AoHlKiRGRtw2xtU/bj1UgKbzHGh6Bg3QEyAkxTzRWEM9ygrZLJ70BtlMwR6SQGhCAY2DEpXkbGBrdV0WS1dr2heJ+NKtZe8f
8Xpra+G6lvZGY550a7fV2t2a9sSiXuX9aeXrWi+OtfDyt+hR9jOSRFuh3co0rJ4wLeUQEatgUBgH2gUqa7WcyqgKUO2YO2hz
B2s4+y2hZpRAM4pUVUAXiwgoQPXPdPXOdXbGM4MZTuS5bBbf93ZNV5l2DTalezfFNiXSe7r6pyp6e007B2vcfT3h3mRmb8/m
3SaMGOYA7eAM9wR/V9ENOtC/VtSeJCZiNJpOSlQANRKof1hPqYESE27/osMtjCJQZIzGitlKWlHRUFEEh+ksy09MxqUPUYDc
peQFjeNDZ8ZzM4qbeDIRiwQD/jqzFRRWmKDWKhCOUb5SACxSqyFIlL1ifpWrLBdxIHkmxscn5hCV40n4h69zE+jlfBIGdh51
lEA84vdH7oaP5xAPYKAL/Z1hrsNI+AMYCUHSQDJkVt5fCaJgDa0weNBshkhCgqTZDUPaSJlBYAuV1EAqqKFivsrEqI4SSZX8
pf16KmmksabGMNS7MdOUSdaHGsIN2DqfVxX9q3Ve9J5IlSFLrvJ9x5m5CqBp5V1+OB4f7uvqmwlGkrFsGt4dRhSiQBKBqL3O
g/T1g8PDw6Ouc1WZITMzb+u0949X7h4fp28H47XR4POF/6iLuloif4Oj3wO3c1yj6ZO70bS2Dc82XQa5lyKqNLSHSVQV2XQ6
vv4ikDHRTbhdVuTtQbMlYBARvhh7ARrDBc+ALWR3QOdUMuhMz55k/Ysv1if30DunrGJ3t6Z5c/CHl2jnTl94Z9i3c6cnurNp
KFz4J9VrAVaTN0mcLL4M1ZGKvDQKsxHof1JLqahQugyWSJJ0+6F2UR33ReYJ6dJtUuZlk9lqtoesUbNNj2oYLiwxqH8TWzvS
YNpiW6BPUrZAqLFN2DPidFRPjY5PzqE+bLdWnTvsqf9W4ZV9ttFGc9XOppa++JY779pZ34JqcWw4EdrZPhnm5/3VEcboYyVE
BTwl5UC8NgP6AMAoEyQ+deZ0FLRhArPnsJark8RgiBo4SCnODj6IjFx/VOaHCo9QnBWhP8vn85P3ncmx3JH7du3du3fx+NDW
Ifqxwm+ptvAAvMUof03UB3z2czeVWUVFrm5aWqKfW+J8mdD7OF80I2uh5BLkuVdJyHXK5FTh2lRRp3RD2WcYLgmIEc2olu2G
ZV+Dm7DcFoULKNOOlUG6qnMBq/+Fy5dH4Y9mRx94YPRBHi0vS8/QS7esK0jJbgS4p5cwAmScfJ0ieqyRiF/Ra2kbiglZh6rs
xxfm0wsL/O/Ify0eSx9bTC/iH5TvJo9AvZPqrhha7Eqaj4oGjFrhbnU3SLOqBWhegFrgeHl0YeEsVubswgJLLvSM9i5wW/I1
eoRe5WVvRKcK2Pj/CB0uvMqvq6NT2LYI+QQ9wlpANz667cVKblrXCILmOCry+hMweUVlEOHkJXS3xKUfHWJWjOEc0QiaS5BU
f/mWKUF+KNuswFmOg41fXAzmV2g6faDtsX9Mj6bV12tQw+lpvEEZGZAO5hjG8BO/IgrQB9ZsLK21aTPf/z5tK3yHavP58Ysj
F3lvvUyniykZpkxHbJLDFqdtkLZz5OI4JOUn/p+kH2Fo4TAgBREHFPpYwpPma8aEg48J5feQiKk33+S/idc2WR4/MnLEOsox
DJ6kezdeIoVKRdIRiirZ3jffVAvE69tKoYUr2ENh8ixdYH4FuQk79ZJGBcyjh3FhkshueCHS3fBL0niRyDqdD88mrkwEWHLC
58+fH4Wr8OqvF0dPnhxdHFVOWH6DXqTXiRMosl0eQWydqBOklxiF+ueA446kqMgBNGHU4oYGg9+fJ1pJ1OZBYpREDaLTa9FM
qRUnwhH+P6gTfUlrBtc/EFUQeMfBgXdAmoGVUJJu+o2pLh0x+9xum9FcW9u5sQ/08XSzyWw2OkPJ4ps/WvcEkXeoDVr6HLS0
g+vJKo4QNtFJ2Va+O5JfaSjFxZ4ybFIQ5xDqz9bfoeJUXl8ZxJSDVe04rENa0qdIXvai8QCnj6os8GlmUy0Iq5/nX1bBd2kA
2SQNFt6n07jO/SvHmKEvcKQMkQR4W+2aou5ELoHaQ+9VtUXeKIyMIoWeHvnkNPxjrxV+/fzzKMe4yMtsHmaSEyTyDBmRt7R5
bToNwqtTxMBDZK15g6QXtLAE5/kbLZvRCfCJTcTjaMeLZ+LppgZXzBUN+tGOB6Q0is7SvqsjlSluvwIdQ0DOTAbW1mhRLteo
MjoMGCT5oVxua/OAV+Meat2mvNW6hlqjkWpDBQgH/ngsQNNws9dZKk1VtqD75QNbtsw0Nidbi68TUZCd/YFUNJpicGu3uZ02
e50f25ohdvYX7LPERnzQ2s1yv1HPYJUN+0xUK7Aa0DKEHLDQERu9lfZRV1cXq4uG66MY5oZrH5kV1UPkegflDbLVOOxcUKD2
VKa3d+KT+YXJzs3FN/Ro+2D3/oz3l3AVrrYPTsk7Tt71qamenr7iG8ai3fP9Q+1H+b3wFt8nzyzvoneyX0IbsnI72uQrGAb9
RZeVnBL4lJVve2rwiwkFMzsUDmGVFdRdFazVFuUqnhgad9kdjcNy3GVxw8vzhoPGNnZmaKvhgKHt+kNDWxXLHj85zah7NY4Q
t7BR0rp8N/08x7zyy16EnsOIVoyjXRA0NhGmcCoROZVyOLiV3rP46CJ77YNn2W+u6/iO5t38DKaRtMpNqLlLCqIwrIi5m7I/
i9mKhTqsAs4RK+InOV95hS68/9JL7xce76Pb6bbZg4WvFr56kKN7f4O+zX0bE3IMqYN7ppShqCCsm37c8UXkji8pK6Jr7Rj8
dP8jU1+7B2Zg4QpbuC5wnAzlHDejnhLy8J8AneqAV3xCtsCAYjpQwoMBj8C0oPiUHMvXoRNoRaKd11FRoxHzpROPomYC/QbX
wxLcLHVetvlhuPuT/kQ0zF0cLNGIHlphT2ezfKimslmccpIUy6pzUxJwXsJghsdVrCYVoHqt3JWrZQbq8WQ19BDVTY6OTFGn
uDOX1uq1bmdao6Mdhqcd53Jj8v01scCgRTDu3DUme6sLn95x56H+Tzpdgyfc7bDyoUU2wb1XEZW3HjjQN7e9aOa7HUam1RkY
/BZdQGzFGdxxadpeQfV6YcYkseJuRy33qhcJtFK3YKRaA8Us8zfPIqdukJqf88YsxRgIUZ5NmjGVnOujiYTHg5jAiVSirbnR
U++JhwKID+ywmaurKrmvVaVura8VGjxWvBPIbfywCmisT4fDYbJc7pmV7cr8FVr+4UYvXd9M7214pQH+Cksrzzcpj0AMQJoK
5TTNkn6yjbyn0DWpE6sErclQKVDjaspaK6CXjMKMWV8tacqp2wrEMoHyLRoWqqi2kmLG+VtnlDtvmOcGVFYyS5hZKFI6MzDQ
0VGk9sC2gZEtQx39HXJvdyKbyLQ235DyNR+K8m2rPkVLqfwb6JG31dd3sWc22j3rOkrtLkZsMAOuQG9VwWxskRvLzusgayk5
9gFvqa4mpLqu2ldrh8SVUVF0JDVRlcPYFfbSBypnVOUvwC9p5VPT008dOMDvYxe2bLkwptwN+549dOjZfcp9eOTSjh2XRpS7
ai8+DzVCG7xLduh1kqApiQ6ESw5cHgapQQhZY5Kj5pngM88Ej4DoQPfRucIThSfo3DvvvMP9xEgDO8BmQbvgsctQ+AXpg6Cy
ACLWDRaomhpCanw1XqcDTX7AE6K4OmXUdhZl2RouKaTTqpjwt3OdXcdGuj978WLX4UF/vCeeiNc1dB4aGDjUefr0Ez1bj3Y+
mYz3xv3+ONbJufwG+zz7CcyLYWrZ9qIXLQJeqhcGugOCVl9FqTZFoTI5GP6x8u8M5d+tfszUx/m8Uh52oygQESUEotcK+nmT
AQOuUAnnnKTTSXncQZgxUp2km1B/qG1VJgNmogYtNeTJzXPCYnaDTMAQDCihkxvnginm7OggpGO4Y2hTL9AhEw6HrNFwJFIB
SoO9OKRUgSVUBMzMKuwhJUgqnK9KfRCEJUhj2cT4I2AR9tTXPrfjuY9+6v6+fMOEyKqaAo2tzGg+3FfD9Hu9tCZWP/uRiw+d
Od0z06Zrnu1plAy0tsbp0eipw9bz9Wfue/ujn798/BO9A3XeTZ0m+0c+1dtZ+Fm19cEdsyfeeOH8g77o3XVOGt6032S3e4M7
q1xO7FVE4nsYeHeCpMk35UqRalkDrO1RKuqRq5oVp3GQGISToL4A09Uz7cKKV4gRVntxxiAxUYyKxZUvgRlAvljaQA656VaJ
CSTiOaQZQ4mj1CaThCTTyfbmRqh2Pe7GRAKNJvWEUdn5/aI12L4yARBVXBGYs+nil3f3RZOxyOTkhfNubyCQPFpXp9Et6hiz
NIf26hPRoMdpmBzdmh0xs+otHRU8QFYyHhwdPXjNF7HYAwH/wU1P17dsCflwpruWn6J/yjFGMeYGClOEN41dJEpQRxrhzkhR
xTsoWKyqIry9kBiMHZx6bbJnkrY2jLamJu/64N/ZlespviYsP0Y/ButLlgySx2X9YG9LjYaUECH8q2HIKXQk1R4qc7h2KyJS
YA0G+Q0SysG1O+/rE0E3II4QzIFIyF/ncYWsEoZsWQXzW9yBX4teLZbtwyuA5BaenK++jo/unKvzeusirVP94VjEu3tiovxB
1LN7IuFLxP1wHRmT405fJOh1h8ze0a7ksI2BVNc/NSb7qsof25l7EzymY/WeYLRSx+8g85VzkG7yK9T2VnbidbgTr4O5j04+
TKOgOIlajThPJBOsYJIexCDOaoyc1Rg4q3ErfdG1UoCoky58qBLkbiWzbul3yA29EvT7keH5u/1d2Uw7CFy4rV/G/iqA4aPu
ehsWWIaAESry9mKQwpuyx57Ozo6OzjvQY/SOzo6bM8vhTd2v98hyTzjR0vJ2c3NPR/cmaF15f3TCGJ/j+vfeGIic6P5atHCs
kEOv0+CyrQO66MT5G5CjuwtJMSB3DXYPdnZk081NQf+HJ4WwCgdkJSqBjQfSU97elCSLp7uy7Z5a/ahGqHW7ckfstVZ7+OaU
ob/JduqHHczUFk/Faow2Tyro+fL/ODwVLucpsoZGKPXvlqeg9QLQppwwOkmjA3pIMJIk7bxBIYyBE0bPCZNMIGHaWhKpZKo+
HousIovp9gISkAQ9cDdGgr2nT5yI547brbdu+a+O1x9/5mdOl8Pl/EMeR/hO1so1Xwdpl1trqg0crRnmhIBapVbDreS78VUx
K4NqiQGC+CaeHu0haM7H0BEcCXklWNCOre9sHX5lvp7F5wdYJpNhvey8LBfepQffe6/wWVpV+G+8ECOTvkW3AK2NUAN13+sW
UqYJVHeTw2S3VHMvOVEdW5YyT7lyy+mjIyPpNFz2ujq73eez07eUz+mRbT678hC5yZXlDhoT/Lf2uzGHrkxPC/4PapFLrOTY
oM+QOWRTSsAyCsffKhzncRue4lYpHgeuzGag1SrnFVdFSSztlZpDjy8tHYQ/+sz+V1/df/0DxCcG+eKPgYp+YNXH5MqEVS9p
mEZEQHmmmpb8uDOKWjvB4w+aMjP6LBJamHQD14Ik0NVLN03DTe2xCPxOnTXeIIrKyVER9PFM1rzi915uq7Ski5bML+VMoifa
HMltGcp9tdpuMy/khmJmm73akNscFzVVk7W11DeUyw3Znn7wYF2t09e3dXOOfmt/pc/p9P1dGb2sqIuUtvQPSxTNknqknF6v
OBDoR8t39MvMR6XtZphVQEZOSLjl9/8caQk3dR9EcHKf2kYyJueSAT8sitVV3N2hKEeVbWMQrAn0PfBt9AvkygLTTPhgbPka
fY1ALi/xWOI1XFkon/O2gILBp+zXpmAFsOIJDr7DKHGwRJp54fBh/nf9Mzo9i5zfcseFpo7MU/lfSKbE2cELC0adYebPZ2a+
ODv7xRm99A+SiaWzcsdAjp6S3tBVtqYXjMZvSrim1ePmLR9rThKBTzl5q47HjJFEaBRwPUmDqzsIu1odLGcqMrlOx/br1cBg
LpfJBMtY1BVxheu8JqepNoqRu0wqjHsxclf4luCK9R+fZHtPLLB99EtrYRbZa4Ud9MvXNzPt9d8euwHi4jxHXLTRcdbGXoc2
pMl/ysa2JiZo4hRmW06RijslKjKMDrK0SlQz6FHspRhTpOTgoFMdHGaNKHdNuhXtqOsGBaB4tpES5O41mUvC3QZyo8xNSLq9
taWxAcSJKDQxHLTWB60m0V12wmdtoJLykDNrV+Gt7YOBgDOU8La3tKYG/P7acL23vfXR8mWZjjc12GEg1notII8k081JoyHg
t7trHO3RxjQ9umq5JnT52/SXJM137rfjal3yBDP9LiaCsl1+QfELMyYWWhrRL+ye5WXyAHtfwZmliHzNlu9nPycXhAm+6kY4
r3DdwEmsuOjyUlVf/guzs0/OzgoThw4dgjZ8B8pp4+Xc1iMRC2g7eBByQr4LkK9H2LexfI7Q/WeHdwj7TiHV3oCc928sJ7pd
Gc4eUXIy/ptv8Zwbb7Pi7dVzz9z2H8EFBZ06BXW4Aj2XWuO/Z/rQ/nvFfoofampkuw7dhSWfgzpehjpuxJqDhIlJofa5yR2p
FDYym71RCaXIE4jJy9i9Zkt5Cdi8y5h/ck7Yl81iHT7OfkruhRIqyISiY7igabUKqY6X8TGNyuscXJi5tO6bvGxSwmNaghat
+ossGkutrNEdPaxf43TUujT9rLeD/bSv022zuTs2YW89x35M8sIjv580w24izURTaBpKRSstlkq82I9TkUgKr7S1utqKF461
M0CJh4TZ38eOKNzUjviQtcFjcVfpzTqTxZAu/yBIyXqDXquz2PzFN1ibh9n75BTM4Q3OtVPXrgkDo5DvezAimoQ/LK0zirOq
ssbbi+o3Y3w9wSCblI27eeHYp6ufoynSXBo9ik2/KRlzhfcIvXJmD9bye8uDpGn5B+tWtdrfc1WTlNliCO9Jxh7YMynjbz2x
fIzsI5WklnxRGakYdQh9FYAxYDR2rQI2oRywJVTLicUDkhHOpDDaUByTCxq2dNv03GOiLKl26aZpVUfKWuLgsYXQkRLbIK6N
KlQMN5QpBRRqxfhCj64EE9qSxuBC0Na/hraOgnRhJnlO10q1F1F/r1WMfie57MxNbTMC+jiDdu5U7YFL677Ly0YloFC4RqMO
GxG3/1LlEXTqmnMNoWK8nEf9vnTYHVJj5ECdHqPN5Ah9eKMj8sjVq/ThfZCvmbaS73LP99vnC9gC36VPF/ahCzxdzi//hDzH
3oGc4ldgEWhLStRBn6OetsJPJPZvtusBSDO2fI28xK6upAlBmpdotKfwQ3bVdT2Bdsu/Zz/nOPcYQeX/iBJb4CL7KT3On/2g
9Ow0pFviz/6l9OzTy8foXhh1Av0RWV6X7vuldOfh2VnkjfRK6dlb8KyBP/tO6dlZeJbhef951bPX+bPvlp4VeTjGSio++0uo
yx14yoO+W3r2BfZjugNWToxQVHx2D7QN46tgdCL+jJD/B0hb4fg=
"""


if __name__ == "__main__":
    sys.exit(main())
