#!/usr/bin/env python3
"""LCARS 3.0 / NCC-1018 • complete Argon POD installer for Raspberry Pi OS."""
import argparse
from contextlib import contextmanager
import datetime
import ast
import fcntl
import hashlib
import importlib.util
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

HERE = Path(__file__).resolve().parent
if __name__ == '__main__':
    sys.path.insert(0, str(HERE))

import configure
import hardware
import podboot
import lcars_upgrade as core
from lcars_upgrade import Problem, ordinary, require, write, say, directory, sync_dir, UNIT, SETTINGS

MARKER = '.lcars-deployment'
POD = 'argonpodd.service'
PACKAGES = {'pygame':'python3-pygame', 'psutil':'python3-psutil', 'requests':'python3-requests',
            'evdev':'python3-evdev', 'RPi.GPIO':'python3-rpi.gpio'}
record_format = r'pod-[0-9]{8}-[0-9]{6}-[a-z0-9_]{8}'


def digest(data):
    return None if data is None else hashlib.sha256(data).hexdigest()


def check_package():
    count=0
    seen=set()
    for row in ordinary(HERE/'MANIFEST.sha256').read_text('ascii').splitlines():
        h,sep,rel=row.partition('  ')
        require(sep and rel not in seen and not Path(rel).is_absolute() and '..' not in Path(rel).parts,
                "Invalid package manifest.")
        p=HERE/rel
        require(p.resolve().is_relative_to(HERE) and digest(ordinary(p).read_bytes())==h,
                f"Package file changed or missing: {rel}. Extract a clean copy.")
        seen.add(rel)
        count+=1
    require({'launch.py','hardware.py','main.py','overlay/NCC-1018.dtbo','argon-lcars.service',
             'install.py','install.sh','podboot.py','configure.py','lcars_upgrade.py'} <= seen,
            "Incomplete manifest.")
    for folder in ('fonts','data','screens'):
        require(all(str(f.relative_to(HERE)) in seen for f in (HERE/folder).iterdir() if f.is_file()),
                f"Unexpected file in {folder}. Extract the release in an empty folder.")
    say(f"Package verified. {count} files.")


def missing():
    result=[]
    for name, package in PACKAGES.items():
        try:
            found=importlib.util.find_spec(name)
        except ImportError:
            found=None
        if found is None:
            result.append(package)
    return result


def dependencies(check):
    need=missing()
    if not need:
        return True
    say("Missing packages: " + ' '.join(need))
    if check:
        return False
    env=dict(core.ENV, DEBIAN_FRONTEND='noninteractive')
    for args in (['update'], ['install','--no-remove','--no-install-recommends','--no-upgrade','-y',*need]):
        result=subprocess.run(['/usr/bin/apt-get',*args], env=env, umask=0o022)
        require(result.returncode==0, "APT failed. Check package sources and network access.")
    importlib.invalidate_caches()
    require(not missing(), "Python dependencies are still missing. Resolve APT errors first.")
    return True


def version(data):
    try:
        tree=ast.parse(data)
        matches=[n for n in tree.body if isinstance(n,ast.Assign) and len(n.targets)==1
                 and isinstance(n.targets[0],ast.Name) and n.targets[0].id=='APP_VERSION']
        if len(matches)==1 and isinstance(matches[0].value,ast.Constant):
            return matches[0].value.value
    except (UnicodeError,SyntaxError,ValueError):
        pass
    raise Problem("The version in config.py is unreadable. No settings were replaced.")


def atomic(path, old, data, mode=0o644):
    """Stage and read back a file before the same-filesystem rename."""
    require(podboot.load(path)==old, f"Unexpected file change at {path}.")
    if old == data:
        return
    if data is None:
        path.unlink()
    else:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.lcars-',delete=False) as out:
            tmp=Path(out.name)
            try:
                if stat.S_IMODE(os.fstat(out.fileno()).st_mode) != mode:
                    try:
                        os.fchmod(out.fileno(),mode)
                    except PermissionError:
                        # FAT can impose a shared mode for all files in /boot.
                        if path.name not in ('config.txt',podboot.OVERLAY):
                            raise
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
                out.close()
                require(podboot.load(tmp)==data and podboot.load(path)==old,
                        f"Staging verification failed at {path}.")
                os.replace(tmp,path)
            finally:
                tmp.unlink(missing_ok=True)
    podboot.sync_dir(path.parent)
    require(podboot.load(path)==data, f"Final verification failed at {path}.")


@contextmanager
def protected():
    old={s:signal.signal(s,signal.SIG_IGN) for s in (signal.SIGHUP,signal.SIGINT,signal.SIGTERM)}
    try:
        yield
    finally:
        for s,state in old.items():
            signal.signal(s,state)


class Installer(core.Deployment):
    def __init__(self, root=Path('/')):
        self.root=root
        self.payload=HERE
        self.live=root/'opt/argon-lcars'
        self.ready=root/'run/argon-lcars-ready'
        self.unit=root/'etc/systemd/system'/UNIT
        self.paths={'unit':self.unit,'firmware':root/podboot.BOOT/'config.txt',
                    'overlay':root/podboot.BOOT/'overlays'/podboot.OVERLAY}

    def system(self,*args):
        p=subprocess.run(['/usr/bin/systemctl','--no-pager','--no-ask-password',*args],
                         stdin=subprocess.DEVNULL,capture_output=True,timeout=110,
                         env=core.ENV,text=True)
        require(p.returncode==0, 'systemctl failed: '+' '.join(args)+'.')
        return p.stdout

    def ctl(self,*args):
        return self.system(*args,UNIT)

    def service(self,name=UNIT):
        data=self.system('show','--property=LoadState,UnitFileState,ActiveState,FragmentPath,DropInPaths',name)
        return dict(x.split('=',1) for x in data.splitlines() if '=' in x)

    def platform(self):
        dt=self.root/'proc/device-tree'
        require((dt/'model').read_bytes().startswith(b'Raspberry Pi Zero 2 W'),
                "This installer is for Raspberry Pi Zero 2 W with Argon POD.")
        require(re.search(r'(?m)^VERSION_CODENAME=["\x27]?trixie["\x27]?\s*$',
                          (self.root/'etc/os-release').read_text()),
                "Expected Raspberry Pi OS Trixie.")
        require((self.root/'run/systemd/system').is_dir(), "systemd must be running.")
        require(self.root!=Path('/') or (self.root/podboot.BOOT).is_mount(),
                "The firmware partition is not mounted at /boot/firmware.")
        podboot.kernel_check(self.root)
        directory(self.live.parent)
        directory(self.unit.parent)
        require(not self.payload.is_relative_to(self.live),"Unpack the installer outside /opt/argon-lcars.")

    def audit(self,action):
        fresh=action=='fresh'
        require(not self.live.is_symlink(), "The application path must not be a link.")
        if fresh:
            require(not self.live.exists(), "LCARS is already installed. Use upgrade or repair.")
        else:
            directory(self.live)
        raw=None if fresh else podboot.load(self.live/'config.py')
        prefs=None if fresh else core.read_settings(self.live/SETTINGS)
        if not fresh:
            if raw is None:
                require(action=='repair' and (self.live/'VERSION').read_bytes().strip()==b'3.0',
                        "Missing config.py. Restore a known copy first.")
                say("Missing 3.0 config.py. The wizard will recreate it. Existing Settings are retained.")
            else:
                expected='3.0' if action=='repair' else '2.9'
                require(version(raw)==expected, f"{action} expects LCARS {expected}.")
                require(ordinary(self.live/'config.py').stat().st_uid==os.geteuid()
                        and not (self.live/'config.py').stat().st_mode & 0o022,
                        "Check config.py ownership and write permissions.")
        original=podboot.load(self.unit)
        svc=self.service()
        require(svc.get('LoadState') in ('loaded','not-found','bad-setting','error')
                and not svc.get('DropInPaths'),"Review the custom or masked LCARS unit before installing.")
        active=svc.get('ActiveState')=='active'
        enabled=svc.get('UnitFileState')=='enabled'
        require(svc.get('ActiveState') in ('active','inactive','failed'),
                "Wait for the display service to finish starting or stopping.")
        if fresh:
            require(original is None and svc.get('LoadState')=='not-found',
                    "An existing LCARS unit was found. Use repair for a 3.0 installation.")
        if original is not None:
            require(not fresh and any(s in original for s in
                    (b'/opt/argon-lcars/main.py',b'/opt/argon-lcars/launch.py')),
                    "Unrecognized display service. Review it before replacing.")
        else:
            require(svc.get('LoadState')=='not-found', "Unexpected LCARS service location.")
        if action=='repair':
            expected=[HERE/f for f in (*core.FILES, 'launch.py','hardware.py')]
            expected.extend(f for sub in ('data','screens','fonts') for f in (HERE/sub).iterdir() if f.is_file())
            changes=[]
            for f in expected:
                dest=self.live / f.relative_to(HERE)
                if not dest.resolve().is_relative_to(self.live) or not dest.is_file() or dest.is_symlink() or dest.read_bytes()!=f.read_bytes():
                    changes.append(f.name)
            if original!=(HERE/UNIT).read_bytes():
                changes.append(UNIT)
            say("Files to refresh: "+', '.join(changes) if changes else "Application files and unit match this package.")
        if action=='upgrade':
            require(active and original is not None,"Upgrade requires a running LCARS 2.9 service.")
        require(not svc.get('FragmentPath') or svc['FragmentPath']==str(self.unit),
                "Unexpected LCARS unit path.")
        pod=self.service(POD)
        other={'active':pod.get('ActiveState')=='active','enabled':pod.get('UnitFileState')=='enabled'}
        if any(other.values()):
            say("Argon's menu daemon owns the same buttons. It will be stopped and disabled.")
        files=podboot.plan(self.root)
        files['unit']=(self.unit,original,ordinary(HERE/UNIT).read_bytes())
        pending=any(old!=new for k,(_,old,new) in files.items() if k!='unit')
        if not pending:
            try:
                fb=hardware.verify(self.root)
                say(f"Live display and touch verified on {fb}.")
            except hardware.HardwareError as exc:
                # Changing the unit to require an invalid panel could break a working setup.
                raise Problem(f"Boot files already match. Check the connected panel and reboot if a prior change is pending. {exc}") from None
        return dict(mode=action,files=files,active=active,enabled=enabled,other=other,
                    pending=pending,config=raw,prefs=prefs)

    def prepare(self,plan,stage,cfg):
        stage.mkdir(mode=0o700)
        core.install_files(HERE,stage)
        for f in ('launch.py','hardware.py'):
            write(stage/f,ordinary(HERE/f).read_bytes())
        write(stage/'config.py',cfg,0o600)
        if plan['prefs'] is not None:
            write(stage/SETTINGS,plan['prefs'],0o600)
        if plan['mode']=='repair':
            old=podboot.load(self.live/core.RECEIPT)
            if old is not None:
                write(stage/core.RECEIPT,old,0o600)
        # Keep the package directory readable for the diagnostic. Config remains private.
        stage.chmod(0o755)
        core.preflight(stage)
        test="import config; assert config.TOUCH_ENABLED is True and config.ROTATE_DEGREES == 0; assert (config.BTN_1,config.BTN_2,config.BTN_3,config.BTN_4)==(16,20,21,26)"
        result=subprocess.run(['/usr/bin/python3','-B','-c',test],cwd=stage,env=core.ENV,
                              capture_output=True,stdin=subprocess.DEVNULL,timeout=20)
        require(result.returncode==0, "Check config.py. Expected touch enabled, zero app rotation and POD buttons.")
        sync_dir(stage)

    def backup(self,plan,record):
        info={k:plan[k] for k in ('mode','active','enabled','other','pending')}
        info['files']={}
        for k,(p,old,new) in plan['files'].items():
            require(podboot.load(p)==old, f"{p} changed while installing.")
            mode=stat.S_IMODE(p.stat().st_mode)&0o777 if old is not None else 0o644
            info['files'][k]={'before':digest(old),'after':digest(new),'mode':mode}
            if old is not None:
                write(record/(k+'.before'),old,0o600)
                require((record/(k+'.before')).read_bytes()==old,"Backup verification failed.")
        write(record/'backup.json',json.dumps(info,indent=2).encode(),0o600)
        write(record/'app'/MARKER,(record.name+'\n').encode('ascii'),0o600)
        sync_dir(record/'app')
        sync_dir(record)
        sync_dir(self.store)
        return info

    def restore(self,record,info,swapped=True,manual=False):
        # Validate all selected targets before changing any of them.
        restore=[]
        for k,p in self.paths.items():
            saved=info['files'][k]
            before=podboot.load(record/(k+'.before')) if saved['before'] is not None else None
            require(digest(before)==saved['before'], "Backup verification failed for "+k)
            if saved['before']==saved['after']:
                continue
            now=podboot.load(p)
            require(digest(now) in (saved['after'],saved['before']),
                    f"{p} has since been edited. No automatic overwrite.")
            if now!=before:
                restore.append((p,now,before,saved['mode']))
        fresh=info['mode']=='fresh'
        app=record/'app'
        if swapped:
            require((self.live/MARKER).read_text().strip()==record.name, "The backup no longer matches.")
            if not fresh:
                directory(app)
            else:
                require(not app.exists(),"Recovery folder is already occupied.")
        if swapped and self.service().get('LoadState')=='loaded':
            self.ctl('stop')
            if not info['enabled']:
                self.ctl('disable')
        for args in restore:
            atomic(*args)
        if swapped:
            if fresh:
                os.rename(self.live,app)
            else:
                core.exchange(self.live,app)
            sync_dir(record)
            sync_dir(self.live.parent)
        self.system('daemon-reload')
        if info['enabled']:
            self.ctl('enable')
        if info['other']['enabled']:
            self.system('enable',POD)
        if info['other']['active']:
            self.system('start',POD)
        if info['active']:
            self.ctl('start')
        if manual:
            say("RESTORED. The displaced app is retained in "+str(record))
            if info['pending']:
                say("Reboot to reload the previous display overlay.")

    def commit(self,plan,record):
        info=self.backup(plan,record)
        say("Verified backup folder: "+str(record))
        stage=record/'app'
        swapped=False
        try:
            if plan['active']:
                self.ctl('stop')
            if plan['mode']!='fresh':
                require(podboot.load(self.live/'config.py')==plan['config'] and
                        core.read_settings(self.live/SETTINGS)==plan['prefs'],
                        "Preferences changed during staging. Run again without editing Settings.")
            if plan['other']['active']:
                self.system('stop',POD)
            if plan['other']['enabled']:
                self.system('disable',POD)
            if plan['mode']=='fresh':
                require(not self.live.exists(),"Installation appeared during preflight.")
                os.rename(stage,self.live)
            else:
                core.exchange(self.live,stage)
            swapped=True
            sync_dir(self.live.parent)
            sync_dir(record)
            for k in ('overlay','firmware','unit'):
                path,old,new=plan['files'][k]
                atomic(path,old,new,info['files'][k]['mode'])
            self.system('daemon-reload')
            self.ctl('enable')
            if not plan['pending']:
                self.start_and_verify('3.0')
        except BaseException:
            say("Deployment failed. Restoring the previous app, boot files and service state.")
            try:
                self.restore(record,info,swapped)
            except BaseException as failure:
                raise Problem(f"Recovery needs attention. Do not reboot. Keep {record}. {failure}") from None
            say("Previous files restored. No reboot requested.")
            raise
        if plan['pending']:
            say("READY TO REBOOT. LCARS will start after reboot. Run sudo reboot when ready.")
            say("The reboot temporarily interrupts any local Pi-hole service.")
        else:
            say("LCARS 3.0 is active. First frame and stable service verified. No reboot needed.")

    def deploy(self,action,check):
        self.platform()
        plan=self.audit(action)
        have=dependencies(True) if check else None
        cfg=plan['config']
        if cfg is None:
            cfg=configure.default_config() if check else configure.fresh_config()
        elif action=='upgrade':
            cfg=core.config30(cfg)
        if check:
            if have:
                with tempfile.TemporaryDirectory(prefix='lcars-check-') as folder:
                    self.prepare(plan,Path(folder)/'app',cfg)
                say("Offscreen checks passed.")
            else:
                say("Full setup will install the missing packages before the offscreen tests.")
            say("Compatibility checks passed. No changes made. " +
                ("Setup will require a reboot." if plan['pending'] else "No boot change needed."))
            return
        dependencies(False)
        self.store.mkdir(mode=0o700,exist_ok=True)
        directory(self.store,private=True)
        prefix='pod-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S-')
        record=Path(tempfile.mkdtemp(prefix=prefix,dir=self.store))
        staged=False
        try:
            if action!='fresh':
                require(self.live.stat().st_dev==record.stat().st_dev,
                        "App and backup folder must share a filesystem.")
                with tempfile.TemporaryDirectory(dir=record) as a,tempfile.TemporaryDirectory(dir=record) as b:
                    core.exchange(a,b)
            self.prepare(plan,record/'app',cfg)
            say("Offscreen checks passed.")
            with protected():
                staged=True
                self.commit(plan,record)
        finally:
            if not staged:
                shutil.rmtree(record)

    def undo(self):
        directory(self.live)
        directory(self.store,private=True)
        name=ordinary(self.live/MARKER).read_text('ascii').strip()
        require(re.fullmatch(record_format,name), "Invalid backup receipt.")
        record=self.store/name
        directory(record,private=True)
        info=json.loads(ordinary(record/'backup.json').read_bytes())
        require(info['mode'] in ('fresh','upgrade','repair'), "Unknown backup type.")
        with protected():
            self.restore(record,info,True,True)

    def verify(self):
        self.platform()
        files=podboot.plan(self.root)
        require(all(a==b for _,a,b in files.values()), "Boot settings differ. Run repair --check.")
        device=hardware.verify(self.root)
        require(version(ordinary(self.live/'config.py').read_bytes())=='3.0',"Expected LCARS 3.0.")
        require(not missing(),"Missing Python packages. Run repair --check.")
        status=self.status()
        pid=status.get('MainPID','0')
        require(status.get('ActiveState')=='active' and pid.isdecimal() and int(pid)>1
                and self.ready.read_text().strip()==pid,
                "Waiting for LCARS. Check sudo systemctl status argon-lcars --no-pager and retry.")
        require(self.service().get('UnitFileState')=='enabled',"LCARS is not enabled for startup.")
        say(f"VERIFIED. LCARS 3.0 • NCC-1018 • {device} • 320x240 RGB565 • active and enabled.")
        say("GPIO17 active-low, falling IRQ, pressure 0 to 1500 and 60-ohm plate verified.")
        say("Check one physical tap and the ENG query count. Verification makes no Pi-hole requests.")


def main():
    parser=argparse.ArgumentParser(description="NCC-1018 • LCARS 3.0 installation and recovery")
    modes=parser.add_subparsers(dest='mode',required=True)
    for action,help in (('fresh','new installation on Raspberry Pi OS'),('upgrade','upgrade LCARS 2.9'),
                        ('repair','reinstall 3.0 files and check the display')):
        modes.add_parser(action,help=help).add_argument('--check',action='store_true',
                                                       help='compatibility checks only')
    modes.add_parser('verify',help='check the running app and physical interfaces')
    modes.add_parser('undo',help='reverse the last full installer operation')
    args=parser.parse_args()
    try:
        require(os.geteuid()==0,'Run sudo bash install.sh followed by a mode.')
        os.umask(0o077)
        check_package()
        inst=Installer()
        directory(inst.live.parent)
        fd=os.open(inst.live.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
        try:
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            if args.mode=='undo':
                inst.undo()
            elif args.mode=='verify':
                inst.verify()
            else:
                inst.deploy(args.mode,args.check)
        finally:
            os.close(fd)
    except (EOFError,KeyboardInterrupt):
        say("Setup cancelled.")
        return 2
    except (OSError,RuntimeError,Problem,ValueError,subprocess.SubprocessError,
            hardware.HardwareError,KeyError,TypeError) as exc:
        say(f"STOP. Do not reboot on this message. {exc}")
        return 1
    return 0

if __name__=='__main__':
    sys.exit(main())
