"""Temporary filesystem only. No service, apt, Pi-hole, firmware or hardware calls."""
import contextlib
import io
import os
from pathlib import Path
import json
import shutil
import tempfile
import unittest
from unittest.mock import patch
import configure
import install as it
import podboot

DEFAULT=b'# OS\ndtoverlay=vc4-kms-v3d\n[cm4]\notg_mode=1\n[all]\n'
PREFS=b'{"brightness_default":0.75,"carousel_interval_sec":40,"extension":true}\n'
OLD=b'[Unit]\nDescription=old\n[Service]\nExecStart=/usr/bin/python3 /opt/argon-lcars/main.py\n'
class Sandbox(it.Installer):
    poll=.001
    stable_seconds=.001
    timeout=.5
    def __init__(self,root):
        super().__init__(root)
        for d in ('opt','boot/firmware/overlays','etc/systemd/system','sys/module/ads7846',
                  'sys/module/fb_ili9340','proc/device-tree','run/systemd/system'):
            (root/d).mkdir(parents=True)
        (root/'proc/device-tree/model').write_bytes(b'Raspberry Pi Zero 2 W Rev 1.0\0')
        (root/'etc/os-release').write_bytes(b'VERSION_CODENAME=trixie\n')
        self.paths['firmware'].write_bytes(DEFAULT)
        self.actions=[]
        self.states={it.UNIT:[False,False],it.POD:[False,False]}
        self.failed=None
        self.pid=20
    def system(self,*args):
        act,service=args[0],args[-1]
        if act=='show':
            valid=service==it.POD or self.unit.exists()
            active,enabled=self.states[service]
            vals=dict(LoadState='loaded' if valid else 'not-found',
                      ActiveState='active' if active else 'inactive',
                      UnitFileState='enabled' if enabled else 'disabled',
                      MainPID=str(self.pid) if active else '0',NRestarts='0',
                      FragmentPath=str(self.unit) if valid else '',DropInPaths='')
            return ''.join(f'{k}={v}\n' for k,v in vals.items())
        if act=='daemon-reload':
            self.actions.append('reload')
            return ''
        assert service in self.states, args
        self.actions.append((act,service))
        if act==self.failed:
            self.failed=None
            raise it.Problem('Injected failure')
        if act=='start':
            self.pid+=1
            if service==it.UNIT:self.ready.write_text(str(self.pid)+'\n')
        if act in ('stop','start'):
            self.states[service][0]=act=='start'
        elif act in ('enable','disable'):
            self.states[service][1]=act=='enable'
        else:
            assert act=='reset-failed'
        return ''
    def previous(self,v='2.9'):
        self.live.mkdir()
        self.unit.write_bytes(OLD)
        self.paths['firmware'].write_bytes(DEFAULT+b'dtparam=spi=on\n'+podboot.ARGS+b'\n')
        self.paths['overlay'].write_bytes(podboot.reference())
        (self.live/'main.py').write_text('# old')
        (self.live/'VERSION').write_text(v+'\n')
        (self.live/it.SETTINGS).write_bytes(PREFS)
        cfg=configure.default_config().replace(b"'3.0'",repr(v).encode()).replace(b"PASSWORD = ''",b"PASSWORD = 'demo-password'")
        (self.live/'config.py').write_bytes(cfg)
        self.states[it.UNIT]=[True,True]
        return cfg

class TestDeploy(unittest.TestCase):
    def setUp(self):
        s=contextlib.ExitStack()
        self.addCleanup(s.close)
        self.logs=s.enter_context(contextlib.redirect_stdout(io.StringIO()))
        self.temp=s.enter_context(tempfile.TemporaryDirectory())
        self.inst=Sandbox(Path(self.temp))
        self.p=self.inst.paths
        self.live=self.inst.live
        s.enter_context(patch.object(it,'missing',return_value=[]))
        s.enter_context(patch.object(it.hardware,'verify',return_value='/dev/fb1'))
        self.wizard=s.enter_context(patch.object(it.configure,'fresh_config',return_value=configure.default_config()))
        if os.environ.get('LCARS_TEST_RENDER_PATH'):
            s.enter_context(patch.dict(it.core.ENV,{'PYTHONPATH':os.environ['LCARS_TEST_RENDER_PATH']}))
    def snapshot(self):
        return {str(x.relative_to(self.inst.root)):x.read_bytes() for x in self.inst.root.rglob('*') if x.is_file()}
    def test_fresh_check_and_install_and_undo(self):
        before=self.snapshot()
        self.inst.deploy('fresh',True)
        self.assertFalse(self.inst.actions)
        self.assertEqual(before,self.snapshot())
        self.wizard.assert_not_called()
        self.inst.deploy('fresh',False)
        self.wizard.assert_called_once()
        self.assertEqual(self.p['overlay'].read_bytes(),podboot.reference())
        self.assertTrue(self.p['firmware'].read_bytes().startswith(DEFAULT))
        self.assertTrue(self.p['firmware'].read_bytes().endswith(podboot.ARGS+b'\n'))
        for f in ('main.py','hardware.py','launch.py','selftest.py','fonts/BebasNeue-Regular.ttf'):
            self.assertTrue((self.live/f).is_file())
        self.assertEqual((self.live/'config.py').stat().st_mode & 0o777,0o600)
        self.assertEqual(self.inst.states[it.UNIT],[False,True])
        self.inst.ctl('start')
        self.inst.verify()
        with self.assertRaises(it.Problem):
            self.inst.deploy('fresh',False)
        self.inst.undo()
        self.assertFalse(self.live.exists() or self.p['overlay'].exists() or self.p['unit'].exists())
        self.assertEqual(self.p['firmware'].read_bytes(),DEFAULT)
        self.assertEqual(self.inst.states[it.UNIT],[False,False])
    def test_upgrade_live(self):
        old=self.inst.previous()
        before=self.snapshot()
        self.inst.deploy('upgrade',True)
        self.assertEqual(before,self.snapshot())
        self.assertFalse(self.inst.actions)
        self.inst.deploy('upgrade',False)
        self.assertEqual((self.live/'config.py').read_bytes(),it.core.config30(old))
        self.assertEqual((self.live/it.SETTINGS).read_bytes(),PREFS)
        self.assertTrue('demo-password' not in self.logs.getvalue())
        self.assertEqual(self.inst.states[it.UNIT],[True,True])
        self.inst.verify()
        self.inst.undo()
        self.assertEqual(self.p['unit'].read_bytes(),OLD)
        self.assertEqual((self.live/'config.py').read_bytes(),old)
        self.assertEqual((self.live/it.SETTINGS).read_bytes(),PREFS)
        self.assertEqual(self.inst.states[it.UNIT],[True,True])
    def test_upgrade_with_old_pressure_and_polarity(self):
        self.inst.previous()
        old=bytearray(podboot.reference())
        old[947]=0
        old[976:978]=b'\0\xff'
        self.p['overlay'].write_bytes(old)
        self.inst.deploy('upgrade',False)
        self.assertEqual(self.p['overlay'].read_bytes(),podboot.reference())
        self.assertIn("READY TO REBOOT",self.logs.getvalue())
        self.inst.undo()
        self.assertEqual(self.p['overlay'].read_bytes(),old)
    def test_repair_keeps_30_config_prefs_even_if_service_missing(self):
        old=self.inst.previous('3.0')
        self.inst.states[it.UNIT]=[False,False]
        self.inst.unit.unlink()
        (self.live/'main.py').unlink()
        self.inst.deploy('repair',False)
        self.assertEqual((self.live/'config.py').read_bytes(),old)
        self.assertEqual((self.live/it.SETTINGS).read_bytes(),PREFS)
        self.assertTrue((self.live/'main.py').exists() and self.inst.unit.exists())
        self.wizard.assert_not_called()
        self.inst.verify()
    def test_old_button_conflict_and_upgrade_with_one_change(self):
        self.inst.previous('3.0')
        self.inst.states[it.POD]=[True,True]
        old=bytearray(podboot.reference())
        old[947]=0
        self.p['overlay'].write_bytes(old)
        self.inst.deploy('repair',False)
        self.assertEqual(self.inst.states[it.POD],[False,False])
        self.assertEqual(self.p['overlay'].read_bytes(),podboot.reference())
        self.inst.undo()
        self.assertEqual(self.p['overlay'].read_bytes(),old)
        self.assertEqual(self.inst.states[it.POD],[True,True])
    def test_cancel_before_apt_and_live_changes(self):
        before=self.snapshot()
        self.wizard.side_effect=KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.inst.deploy('fresh',False)
        self.assertEqual(self.snapshot(),before)
    def test_failure_during_first_start_restores_app_and_unit(self):
        cfg=self.inst.previous()
        self.inst.failed='start'
        with self.assertRaises(it.Problem):
            self.inst.deploy('upgrade',False)
        self.assertEqual(self.inst.unit.read_bytes(),OLD)
        self.assertEqual((self.live/'config.py').read_bytes(),cfg)
        self.assertEqual((self.live/'main.py').read_text(),'# old')
        self.assertEqual(self.inst.states[it.UNIT],[True,True])
    def test_failure_enabling_restores_fresh_firmware(self):
        self.inst.failed='enable'
        with self.assertRaises(it.Problem):
            self.inst.deploy('fresh',False)
        self.assertEqual(self.p['firmware'].read_bytes(),DEFAULT)
        self.assertFalse(self.p['overlay'].exists() or self.live.exists() or self.inst.unit.exists())
    def test_missing_setup_config_repair(self):
        self.inst.previous('3.0')
        (self.live/'config.py').unlink()
        self.inst.deploy('repair',False)
        self.assertEqual((self.live/'config.py').read_bytes(),configure.default_config())
        self.wizard.assert_called_once()
    def test_invalid_preferences_do_not_disturb_app(self):
        self.inst.previous('3.0')
        (self.live/it.SETTINGS).write_bytes(b'{broken')
        with self.assertRaises(it.Problem):self.inst.deploy('repair',False)
        self.assertFalse(self.inst.actions)
    def test_wrong_mode_or_hardware(self):
        self.inst.previous('3.0')
        for action in ('fresh','upgrade'):
            with self.assertRaises(it.Problem):self.inst.deploy(action,False)
        (self.inst.root/'proc/device-tree/model').write_bytes(b'Pi 5')
        with self.assertRaises(it.Problem):self.inst.deploy('repair',False)
        self.assertFalse(self.inst.actions)
    def test_undo_refuses_conflicting_boot_file(self):
        self.inst.deploy('fresh',False)
        self.p['firmware'].write_bytes(self.p['firmware'].read_bytes()+b'custom=1\n')
        before=self.snapshot()
        n=len(self.inst.actions)
        with self.assertRaises(it.Problem):self.inst.undo()
        self.assertEqual(before,self.snapshot())
        self.assertEqual(n,len(self.inst.actions))

if __name__=='__main__':
    unittest.main()

class DependencyTests(unittest.TestCase):
    def test_missing_apt_plan_and_no_changes_in_preview(self):
        with patch.object(it,'missing',return_value=['python3-pygame']),patch.object(it.subprocess,'run') as proc:
            self.assertFalse(it.dependencies(True))
            proc.assert_not_called()

    def test_apt_install_only_missing(self):
        with patch.object(it,'missing',side_effect=[['python3-rpi.gpio','python3-evdev'],[]]),patch.object(it.subprocess,'run') as proc:
            proc.return_value.returncode=0
            self.assertTrue(it.dependencies(False))
            self.assertEqual(proc.call_count,2)
            self.assertEqual(proc.call_args_list[0].args[0],['/usr/bin/apt-get','update'])
            args=proc.call_args_list[1].args[0]
            self.assertIn('--no-remove',args)
            self.assertEqual(args[-2:],['python3-rpi.gpio','python3-evdev'])

    def test_apt_error_stops(self):
        with patch.object(it,'missing',return_value=['python3-evdev']),patch.object(it.subprocess,'run') as proc:
            proc.return_value.returncode=100
            with self.assertRaises(it.Problem):it.dependencies(False)
            self.assertEqual(proc.call_count,1)
