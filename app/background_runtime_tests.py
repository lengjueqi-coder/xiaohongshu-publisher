"""06：临时目录、模拟 launchctl 与 5818 响应。不会启动服务器、浏览器或登录项。"""
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
import json
import os
import plistlib
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

import background_service as supervisor
import mac_runtime
import server


class Supervisor(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.http = stack.enter_context(patch.object(supervisor, 'HTTPConnection'))
        self.conn = self.http.return_value
        self.response = self.conn.getresponse.return_value
        self.response.status = 200
        self.spawn = stack.enter_context(patch.object(supervisor.subprocess, 'run'))

    def test_existing_owner_and_other_install_are_not_restarted(self):
        for root, owner in ((self.root, 'ours'), (self.root / '其他目录', 'occupied')):
            self.response.read.return_value = json.dumps({'ok': True, **supervisor.identity(root)}).encode()
            self.assertEqual(supervisor.supervise_once(self.root), owner)
            self.http.assert_called_with('127.0.0.1', 5818, timeout=2)
            self.conn.request.assert_called_with('GET', '/api/version')
        self.spawn.assert_not_called()

    def test_wrong_pid_or_unknown_service_do_not_start_or_take_over(self):
        self.response.read.return_value = json.dumps({'ok': True, **supervisor.identity(self.root)}).encode()
        self.assertEqual(supervisor.port_owner(self.root, os.getpid()+10), 'occupied')
        for status, body in ((200, b'{}'), (200, b'invalid'), (302, b''), (404, b'')):
            self.response.read.return_value, self.response.status = body, status
            self.assertEqual(supervisor.supervise_once(self.root), 'occupied')
        self.conn.connect.side_effect = TimeoutError
        self.assertEqual(supervisor.supervise_once(self.root), 'occupied')
        self.spawn.assert_not_called()

    def test_connection_refused_only_launches_local_server_once(self):
        self.conn.connect.side_effect = ConnectionRefusedError
        self.assertEqual(supervisor.supervise_once(self.root), 'free')
        self.spawn.assert_called_once_with([sys.executable, str(self.root / 'app/server.py'), '--port', '5818'],
                                           cwd=self.root, start_new_session=True)
        self.conn.close.assert_called_once()


class LoginAgent(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        home = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        stack.enter_context(patch.dict(os.environ, HOME=str(home)))
        stack.enter_context(patch.object(mac_runtime.sys, 'platform', 'darwin'))
        self.root = home / '外置盘 副本'
        self.settings = {}
        self.app = SimpleNamespace(APP_ROOT=self.root, db_get_setting=self.settings.get,
                                   db_set_setting=self.settings.__setitem__)
        self.path = mac_runtime.agent_path()
        self.assertTrue(self.path.is_relative_to(home))
        self.path.parent.mkdir(parents=True)
        for file in ('.venv/bin/python', 'app/server.py', 'app/background_service.py'):
            target = self.root / file
            target.parent.mkdir(parents=True, exist_ok=True)
            target.touch(mode=0o700)
        self.commands = []
        self.loaded = False
        self.failure = None
        self.port = stack.enter_context(patch.object(supervisor, 'port_owner', return_value='ours'))
        stack.enter_context(patch.object(mac_runtime.subprocess, 'run', side_effect=self.launchctl))
        self.awake = stack.enter_context(patch.object(mac_runtime.subprocess, 'Popen'))
        self.awake.return_value.poll.return_value = None
        stack.enter_context(patch.object(mac_runtime, '_AWAKE', None))

    def launchctl(self, args, **kw):
        self.commands.append(args)
        self.assertEqual(args[0], '/bin/launchctl')
        if self.failure == args[1]:
            return subprocess.CompletedProcess(args, 1, '', 'denied')
        if args[1] == 'print':
            if not self.loaded:
                return subprocess.CompletedProcess(args, 113, '', 'Could not find service')
            path = self.root if self.loaded is True else self.root / '其他副本'
            work = Path.home() / 'Library/Logs/XHSAssistant'
            output = (f'path = {self.path}\nprogram = {path}/.venv/bin/python\n'
                      f'arguments = {{\n {path}/.venv/bin/python\n {path}/app/background_service.py\n}}\n'
                      f'working directory = {work}\nstdout path = {work}/background.log\n'
                      f'stderr path = {work}/background.log\nstate = running\npid = 22441')
            return subprocess.CompletedProcess(args, 0, output, '')
        self.assertIn(args[1], ('bootstrap', 'bootout'))
        self.assertEqual(args[2:], [f'gui/{os.getuid()}', str(self.path)])
        self.loaded = args[1] == 'bootstrap'
        return subprocess.CompletedProcess(args, 0, '', '')

    def changes(self):
        return [args[1] for args in self.commands if args[1] != 'print']

    def test_explicit_opt_in_idempotent_save_and_scoped_disable(self):
        self.assertFalse(mac_runtime.status(self.app)['login_start'])
        self.assertFalse(self.path.exists())
        self.awake.assert_not_called()
        result = mac_runtime.configure(self.app, True, True)
        self.assertTrue(result['loaded'] and result['login_start'] and result['prevent_sleep'])
        self.port.assert_called_with(self.root, os.getpid())
        saved = plistlib.loads(self.path.read_bytes())
        self.assertEqual(saved['ProgramArguments'], [str(self.root / '.venv/bin/python'),
                                                     str(self.root / 'app/background_service.py')])
        self.assertTrue(saved['RunAtLoad'] and saved['KeepAlive'])
        local = Path.home() / 'Library/Logs/XHSAssistant'
        self.assertEqual(saved['WorkingDirectory'], str(local))
        self.assertEqual(saved['StandardOutPath'], str(local / 'background.log'))
        self.assertEqual(saved['StandardErrorPath'], str(local / 'background.log'))
        self.assertTrue(result['running'] and result['supervisor_pid'] == 22441)
        self.assertEqual(self.awake.call_args.args[0], ['/usr/bin/caffeinate', '-i', '-w', str(os.getpid())])
        mac_runtime.configure(self.app, True, False)
        self.awake.return_value.terminate.assert_called_once()
        self.port.return_value = 'occupied'
        self.assertFalse(mac_runtime.configure(self.app, False, False)['login_start'])
        mac_runtime.configure(self.app, False, False)
        self.assertEqual(self.changes(), ['bootstrap', 'bootout'])
        self.assertFalse(self.path.exists())

    def test_wrong_port_missing_executable_and_nonboolean_options_fail_closed(self):
        with self.assertRaises(ValueError):
            mac_runtime.configure(self.app, 'false', False)
        for owner in ('free', 'occupied'):
            self.port.return_value = owner
            with self.assertRaisesRegex(ValueError, '5818'):
                mac_runtime.configure(self.app, True, False)
        self.port.return_value = 'ours'
        (self.root / '.venv/bin/python').unlink()
        with self.assertRaisesRegex(ValueError, '安装'):
            mac_runtime.configure(self.app, True, False)
        self.assertFalse(self.path.exists())
        self.assertFalse(self.changes())

    def test_other_plist_corrupt_or_symlink_untouched(self):
        for data in (b'invalid', b'<?xml version="1.0"?><plist><dict>', plistlib.dumps(mac_runtime._spec(self.root.parent))):
            self.path.write_bytes(data)
            for value in (True, False):
                with self.assertRaises(ValueError):
                    mac_runtime.configure(self.app, value, False)
                self.assertEqual(self.path.read_bytes(), data)
        self.path.unlink()
        self.path.symlink_to(self.root / 'app/server.py')
        with self.assertRaisesRegex(ValueError, '符号链接'):
            mac_runtime.configure(self.app, False, False)
        self.assertTrue(self.path.is_symlink())
        self.assertFalse(self.changes())

    def test_unknown_loaded_job_with_or_without_plist_cannot_be_removed(self):
        self.loaded = 'other'
        for present in (False, True):
            if present:
                self.path.write_bytes(plistlib.dumps(mac_runtime._spec(self.root)))
            self.assertTrue(mac_runtime.status(self.app)['warning'])
            for enabled in (False, True):
                with self.assertRaises(ValueError):
                    mac_runtime.configure(self.app, enabled, False)
            self.assertEqual(self.path.exists(), present)
        self.assertFalse(self.changes())

    def test_command_failures_preserve_existing_item_and_never_report_success(self):
        self.failure = 'print'
        with self.assertRaises(ValueError):
            mac_runtime.configure(self.app, True, False)
        self.failure = 'bootstrap'
        with self.assertRaises(ValueError):
            mac_runtime.configure(self.app, True, False)
        self.assertFalse(self.path.exists())
        original = plistlib.dumps(mac_runtime._spec(self.root))
        self.path.write_bytes(original)
        with self.assertRaises(ValueError):
            mac_runtime.configure(self.app, True, False)
        self.assertEqual(self.path.read_bytes(), original)
        self.failure = 'bootout'
        mac_runtime.configure(self.app, True, False)
        with self.assertRaises(ValueError):
            mac_runtime.configure(self.app, False, False)
        self.assertEqual(self.path.read_bytes(), original)


class ServiceLifetime(unittest.TestCase):
    def test_only_one_scheduler_even_with_another_port_and_recovery_only_once(self):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            root = Path(temp)
            stack.enter_context(patch.multiple(server, APP_ROOT=root, DB_PATH=root/'service.sqlite3',
                PREPARED_DIR=root/'prepared', chrome_profiles=Mock(return_value=[])))
            stack.enter_context(patch.object(server.Publisher, 'close_manage_tabs'))
            stack.enter_context(patch.object(mac_runtime, 'apply_awake'))
            init = stack.enter_context(patch.object(server, 'init_db', wraps=server.init_db))
            with server.running_services():
                service, plans = server.distribution_services()
                plans.start()
                service.start()
                with self.assertRaisesRegex(RuntimeError, '已有后台服务'):
                    with server.running_services():
                        self.fail('第二个调度者启动了')
                self.assertEqual(init.call_count, 1)
                for name in ('daily-distribution','distribution-worker'):
                    self.assertEqual(sum(t.name == name for t in threading.enumerate()), 1)
            self.assertFalse(plans.thread.is_alive() or service.thread.is_alive())
            with server.running_services():
                self.assertIsNot(plans, server.DAILY_PLANS)
                self.assertEqual(init.call_count, 2)


if __name__ == '__main__':
    unittest.main()
