"""Argon POD LCARS 2.9 → 3.0. Linux / systemd, local files only.

An atomic directory exchange preserves the complete previous installation.
The receipt moves with 3.0 so rollback always selects its matching backup.
No shell commands, user-selected paths or service edits are required.
"""
import argparse
import ast
import ctypes
import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time

UNIT = "argon-lcars.service"
RECEIPT = ".previous-lcars"
SETTINGS = "user_settings.json"
ENV = dict(PATH="/usr/sbin:/usr/bin:/sbin:/bin", HOME="/root", LC_ALL="C.UTF-8",
           PYGAME_HIDE_SUPPORT_PROMPT="1", SDL_VIDEODRIVER="dummy",
           SDL_AUDIODRIVER="dummy", PYTHONDONTWRITEBYTECODE="1")
FILES = ("main.py", "buttons.py", "datahub.py", "lcars_theme.py", "settings_store.py",
         "weather_icons.py", "selftest.py", "LICENSE")
BACKUP_PREFIX = "snapshot-"


class Problem(Exception):
    pass


def require(ok, message):
    if not ok:
        raise Problem(message)


def say(message):
    # A closed SSH terminal must not break a directory exchange or recovery.
    try:
        print(message, flush=True)
    except OSError:
        pass


def ordinary(path):
    require(stat.S_ISREG(path.lstat().st_mode), f"Expected an ordinary file at {path}.")
    return path


def directory(path, private=False):
    info = path.lstat()
    require(stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
            and not info.st_mode & (0o077 if private else 0o022),
            f"Check ownership and permissions of {path}. Expected a protected directory.")


def write(path, data, mode=0o644, group=None):
    with path.open("xb") as dest:
        dest.write(data)
        if group is not None:
            os.fchown(dest.fileno(), -1, group)
        os.fchmod(dest.fileno(), mode)
        os.fsync(dest.fileno())


def sync_dir(path):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def exchange(first, second):
    # On Raspberry Pi OS Trixie with ext4, either both names change or neither does.
    libc = ctypes.CDLL(None, use_errno=True)
    require(hasattr(libc, "renameat2"), "Atomic folder exchange is unavailable.")
    if libc.renameat2(-100, os.fsencode(first), -100, os.fsencode(second), 2) != 0:
        n = ctypes.get_errno()
        raise Problem(f"Cannot exchange the app folders atomically ({os.strerror(n)}).")


def config30(original):
    """Change a single literal without reformatting or printing any private settings."""
    try:
        tree = ast.parse(original)
        assignments = [n for n in ast.walk(tree)
                       if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
                       and n.id == "APP_VERSION"]
        versions = [n.value for n in tree.body if isinstance(n, ast.Assign)
                    and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name)
                    and n.targets[0].id == "APP_VERSION"]
        require(len(assignments) == 1 and len(versions) == 1 and isinstance(versions[0], ast.Constant)
                and versions[0].value == "2.9",
                'This package needs an existing LCARS 2.9 installation. Check APP_VERSION in config.py.')
        node = versions[0]
        require(node.lineno == node.end_lineno, "Expected a single-line APP_VERSION in config.py.")
        lines = original.splitlines(keepends=True)
        line = lines[node.lineno - 1]
        lines[node.lineno - 1] = line[:node.col_offset] + b'"3.0"' + line[node.end_col_offset:]
        result = b"".join(lines)
        compile(result, "config.py", "exec")
        return result
    except (SyntaxError, ValueError, UnicodeError):
        raise Problem("The existing config.py has a syntax or encoding error.") from None


def read_settings(source):
    if not source.exists() and not source.is_symlink():
        return None
    raw = ordinary(source).read_bytes()
    try:
        saved = json.loads(raw)
        require(isinstance(saved, dict), "Expected an object in user_settings.json.")
    except (ValueError, UnicodeError):
        raise Problem("Check user_settings.json. The existing JSON is invalid.") from None
    return raw


def retain(source, target, raw):
    info = source.stat()
    # Keep the old read permissions for existing diagnostics, never add access.
    write(target, raw, stat.S_IMODE(info.st_mode) & 0o644, info.st_gid)


def install_files(source, dest):
    files = [source / f for f in FILES]
    if (source / "README.md").is_file():
        files.append(source / "README.md")
    for folder, pattern in (("data", "*.py"), ("screens", "*.py"), ("fonts", "*.ttf")):
        path = source / folder
        require(stat.S_ISDIR(path.lstat().st_mode), f"Missing package folder {folder}.")
        group = sorted(path.glob(pattern))
        require(group, f"Missing {folder} files. Extract the full release first.")
        files.extend(group)
        (dest / folder).mkdir()
        (dest / folder).chmod(0o755)
    files.extend(p for p in (source / "fonts").iterdir()
                 if p.name.lower().endswith((".txt", ".md")) or p.name.startswith("OFL"))
    for src in files:
        raw = ordinary(src).read_bytes()
        if src.suffix == ".py":
            try:
                compile(raw, str(src), "exec")
            except (SyntaxError, ValueError):
                raise Problem(f"Python check failed for {src.name}. Extract a fresh release.") from None
        write(dest / src.relative_to(source), raw, 0o755 if src.name == "main.py" else 0o644)
    for folder in ("data", "screens", "fonts"):
        sync_dir(dest / folder)
    write(dest / "VERSION", b"3.0\n")


def preflight(stage):
    # Dependency check and dry render share one interpreter to limit memory use.
    test = """
import importlib.util, runpy, sys
for module in ("pygame", "requests", "psutil", "evdev", "RPi.GPIO"):
    try:
        found = importlib.util.find_spec(module)
    except ImportError:
        found = None
    if not found:
        if module in ("pygame", "requests"):
            sys.exit("Missing dependency: " + module)
        print("Missing optional dependency: " + module, file=sys.stderr)
runpy.run_path("selftest.py", run_name="__main__")
"""
    job = subprocess.run(["/usr/bin/python3", "-B", "-c", test], cwd=stage,
                         stdin=subprocess.DEVNULL, capture_output=True, env=ENV, timeout=90)
    for module, feature in (("RPi.GPIO", "physical buttons"), ("evdev", "touch input"),
                            ("psutil", "some system statistics")):
        if ("Missing optional dependency: " + module).encode() in job.stderr.splitlines():
            say(f"Warning: {module} is unavailable. This affects {feature}.")
    if job.returncode:
        # Never include config.py lines, responses or user preferences in this output.
        missing = re.search(rb"^Missing dependency: ([a-zA-Z0-9_.]+)$", job.stderr, re.M)
        if missing:
            raise Problem(f"Missing Python dependency {missing[1].decode()} in /usr/bin/python3.")
        error = re.findall(rb"^([a-zA-Z]+(?:Error|Exception)):", job.stderr, re.M)
        detail = f" ({error[-1].decode()})" if error else ""
        reports = re.findall(rb"^LCARS_CHECK ([A-Za-z0-9 ]{1,50})$", job.stdout, re.M)
        step = reports[-1].decode() if reports else "module imports"
        raise Problem(f"Offscreen check failed during {step}{detail}. The live display is untouched.")


class Deployment:
    stable_seconds = 8
    timeout = 50
    poll = 0.5

    def __init__(self):
        self.payload = Path(__file__).resolve().parent
        self.live = Path("/opt/argon-lcars")
        self.ready = Path("/run/argon-lcars-ready")

    @property
    def store(self):
        return self.live.parent / ".argon-lcars-backups"

    def ctl(self, *args):
        result = subprocess.run(["/usr/bin/systemctl", "--no-pager", "--no-ask-password",
                                 *args, UNIT], env=ENV, stdin=subprocess.DEVNULL,
                                text=True, capture_output=True, timeout=120)
        require(result.returncode == 0, f"systemctl {args[0]} failed for {UNIT}.")
        return result.stdout

    def status(self):
        raw = self.ctl("show", "--property=LoadState,WorkingDirectory,User,ExecStart,"
                       "ActiveState,MainPID,NRestarts")
        return dict(row.split("=", 1) for row in raw.splitlines() if "=" in row)

    def verify_target(self, upgrading):
        directory(self.live.parent)
        directory(self.live)
        status = self.status()
        require(status.get("LoadState") == "loaded" and status.get("User") in ("", "root")
                and status.get("WorkingDirectory") == str(self.live)
                and str(self.live / "main.py") in status.get("ExecStart", "").split(),
                f"Expected the standard root {UNIT} unit for {self.live}.")
        if upgrading:
            ordinary(self.live / "main.py")
            ordinary(self.live / "config.py")
            require(status.get("ActiveState") == "active" and int(status.get("MainPID", 0)) > 1,
                    "Start your existing 2.9 installation first. It needs to be running for this upgrade.")
            require(not self.payload.is_relative_to(self.live), "Extract the new release outside the live app.")
            require(not (self.live / RECEIPT).exists(), "LCARS 3.0 is already installed.")

    def start_and_verify(self, version):
        # No other service is stopped or restarted.
        self.ready.unlink(missing_ok=True)
        self.ctl("reset-failed")
        self.ctl("start")
        deadline = time.monotonic() + self.timeout
        since = None
        first_pid = None
        while time.monotonic() < deadline:
            status = self.status()
            pid = status.get("MainPID", "0")
            require(status.get("ActiveState") == "active" and pid.isdecimal() and int(pid) > 1
                    and status.get("NRestarts", "0") == "0" and first_pid in (None, pid),
                    f"LCARS {version} stopped or restarted at startup.")
            first_pid = pid
            frame = version == "2.9"
            if not frame:
                try:
                    frame = ordinary(self.ready).read_bytes().strip() == pid.encode()
                except FileNotFoundError:
                    pass
            if frame:
                if since is None:
                    since = time.monotonic()
                if time.monotonic() - since >= self.stable_seconds:
                    return
            else:
                since = None
            time.sleep(self.poll)
        raise Problem(f"LCARS {version} did not confirm a stable startup in time.")

    def replace(self, other, upgrading, captured=None):
        before, after = ("2.9", "3.0") if upgrading else ("3.0", "2.9")
        swapped = False
        try:
            say(f"Stopping {UNIT} briefly. Waiting for LCARS {after} to start.")
            self.ctl("stop")
            if upgrading:
                require((self.live / "config.py").read_bytes() == captured[0]
                        and read_settings(self.live / SETTINGS) == captured[1],
                        "Settings changed during preflight. Retry without editing settings.")
            exchange(self.live, other)
            swapped = True
            sync_dir(other.parent)
            sync_dir(self.live.parent)
            self.start_and_verify(after)
        except BaseException as original:
            say(f"Startup or deployment failed. Restoring LCARS {before}.")
            try:
                if swapped:
                    self.ctl("stop")
                    exchange(self.live, other)
                    sync_dir(other.parent)
                    sync_dir(self.live.parent)
                self.start_and_verify(before)
            except BaseException as failure:
                raise Problem(f"Recovery needs attention. Retained both folders, {self.live} and {other}. "
                              f"Check sudo systemctl status {UNIT}. Reason: {failure}") from None
            raise Problem(f"LCARS {before} is running again. Reason: {original}") from None
        say(f"LCARS {after} started successfully. Previous {before} installation is in {other}.")

    def prepare(self, record):
        original = self.live / "config.py"
        raw = ordinary(original).read_bytes()
        config = config30(raw)
        prefs = read_settings(self.live / SETTINGS)
        stage = record / "app"
        stage.mkdir()
        # Preserve the existing top-level folder permissions as well.
        info = self.live.stat()
        os.chown(stage, -1, info.st_gid)
        stage.chmod(stat.S_IMODE(info.st_mode) & 0o755)
        install_files(self.payload, stage)
        retain(original, stage / "config.py", config)
        if prefs is not None:
            retain(self.live / SETTINGS, stage / SETTINGS, prefs)
        write(stage / RECEIPT, (record.name + "\n").encode(), 0o600)
        sync_dir(stage)
        sync_dir(record)
        sync_dir(self.store)
        say("Checking dependencies and rendering offscreen with your existing settings.")
        preflight(stage)
        return stage, (raw, prefs)

    def run(self, action, check=False):
        upgrading = action == "upgrade"
        directory(self.live.parent)
        self.store.mkdir(mode=0o700, exist_ok=True)
        directory(self.store, private=True)
        fd = os.open(self.store, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise Problem("Another LCARS installer is running.") from None
            self.verify_target(upgrading)
            if not upgrading:
                receipt = self.live / RECEIPT
                require(receipt.is_file(), "No matching LCARS 3.0 backup receipt.")
                name = ordinary(receipt).read_text("ascii").strip()
                require(re.fullmatch(r"snapshot-[0-9]{8}-[0-9]{6}-[a-z0-9_]{8}", name),
                        "Invalid backup receipt.")
                record = self.store / name
                directory(record, private=True)
                other = record / "app"
                directory(other)
                ordinary(other / "main.py")
                config30(ordinary(other / "config.py").read_bytes())
                return self.replace(other, False)

            prefix = BACKUP_PREFIX + datetime.datetime.now().strftime("%Y%m%d-%H%M%S-")
            record = Path(tempfile.mkdtemp(dir=self.store, prefix=prefix))
            prepared = False
            try:
                with tempfile.TemporaryDirectory(dir=record) as a, tempfile.TemporaryDirectory(dir=record) as b:
                    exchange(a, b)
                require(self.live.stat().st_dev == record.stat().st_dev,
                        "The app and backup folders must share a filesystem.")
                stage, captured = self.prepare(record)
                if check:
                    say("Preflight passed. The running LCARS 2.9 service was left untouched.")
                    return
                prepared = True
            finally:
                if not prepared:
                    shutil.rmtree(record)
            # After this point the record may contain the ONLY copy of the previous
            # deployment. Never remove it, even if startup or recovery fails.
            say(f"Preflight passed. Backup location: {stage}")
            self.replace(stage, True, captured)
        finally:
            os.close(fd)


def main():
    args = argparse.ArgumentParser(description="Upgrade an existing 2.9 installation or restore its backup.")
    actions = args.add_subparsers(dest="action", required=True)
    up = actions.add_parser("upgrade")
    up.add_argument("--check", action="store_true", help="Run preflight without switching versions.")
    actions.add_parser("rollback")
    opts = args.parse_args()
    if os.geteuid() != 0:
        say(f"Run sudo bash {opts.action}.sh from the extracted package.")
        return 2
    os.umask(0o077)
    # Complete the short transaction even if the operator disconnects.
    for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, signal.SIG_IGN)
    try:
        Deployment().run(opts.action, getattr(opts, "check", False))
    except (Problem, OSError, UnicodeError, ValueError, subprocess.SubprocessError) as exc:
        say(f"LCARS installer: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit("Run sudo bash install.sh from the full package with fresh, upgrade, repair, verify or undo.")
