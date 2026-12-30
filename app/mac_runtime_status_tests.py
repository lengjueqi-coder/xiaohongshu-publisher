"""离线核对 macOS 登录项。只读写临时 plist，模拟 launchctl，不启动服务。"""
from contextlib import ExitStack
import os
from pathlib import Path
import plistlib
from subprocess import CompletedProcess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import mac_runtime as runtime


class LoginStatus(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        temp = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        stack.enter_context(patch.dict(os.environ, HOME=str(temp)))
        root = temp / "外置盘 副本"
        root.mkdir()
        settings = {}
        self.app = SimpleNamespace(APP_ROOT=root, db_get_setting=settings.get, db_set_setting=settings.__setitem__)
        self.path = temp / "agent.plist"
        self.path.write_bytes(plistlib.dumps(runtime._spec(root)))
        stack.enter_context(patch.object(runtime.sys, "platform", "darwin"))
        stack.enter_context(patch.object(runtime, "agent_path", return_value=self.path))
        stack.enter_context(patch.object(runtime, "apply_awake"))
        self.ctl = stack.enter_context(patch.object(runtime, "_launchctl"))
        self.absent = CompletedProcess([], 113, "", "Could not find service")
        self.header = (
            f"gui/501/{runtime.LABEL} = {{\n"
            f"\tpath = {self.path}\n"
            f"\tprogram = {root}/.venv/bin/python\n"
            f"\targuments = {{\n\t\t{root}/.venv/bin/python\n\t\t{root}/app/background_service.py\n\t}}\n"
        )

    def report(self, *lines, spec=None):
        spec = spec or runtime._spec(self.app.APP_ROOT)
        paths = (f"working directory = {spec['WorkingDirectory']}",
                 f"stdout path = {spec['StandardOutPath']}", f"stderr path = {spec['StandardErrorPath']}")
        stdout = self.header + "".join("\t" + line + "\n" for line in paths + lines) + "}\n"
        return CompletedProcess([], 0, stdout, "")

    def test_spawn_failure_is_registered_but_not_running(self):
        self.ctl.return_value = self.report("state = spawn scheduled", "last exit code = 78: EX_CONFIG")
        data = runtime.status(self.app)
        self.ctl.assert_called_once()
        self.assertTrue(data["loaded"] and data["login_start"])
        self.assertFalse(data["running"])
        self.assertIsNone(data["supervisor_pid"])
        self.assertIn("78", data["warning"])
        self.assertIn("日志", data["warning"])
        self.assertEqual(runtime._inspect(self.app.APP_ROOT), (True, True))

    def test_running_process_takes_precedence_over_past_failure(self):
        self.ctl.return_value = self.report("state = running", "pid = 31415", "last exit code = 78: EX_CONFIG",
                                           "resource coalition = {", "\tstate = active", "}")
        data = runtime.status(self.app)
        self.assertTrue(data["loaded"] and data["running"])
        self.assertEqual(data["supervisor_pid"], 31415)
        self.assertFalse(data["warning"])

    def test_partial_ambiguous_and_nested_values_never_count_as_running(self):
        cases = [(), ("pid = 45",), ("state = running",), ("state = waiting", "pid = 45"),
                 ("state = running", "pid = 0"), ("state = running", "pid = -1"),
                 ("state = running", "pid = 45", "pid = 46"),
                 ("state = running", "pid = 45", "state = waiting"),
                 ("resource coalition = {", "\tstate = running", "\tpid = 45", "}")]
        for lines in cases:
            with self.subTest(lines=lines):
                self.ctl.return_value = self.report(*lines)
                data = runtime.status(self.app)
                self.assertFalse(data["running"])
                self.assertTrue(data["loaded"] and data["warning"])

    def test_saved_but_not_loaded(self):
        self.ctl.return_value = self.absent
        data = runtime.status(self.app)
        self.assertTrue(data["login_start"])
        self.assertFalse(data["loaded"] or data["running"] or data["warning"])

    def test_wrong_installation_stays_locked_even_if_running(self):
        self.header = self.header.replace("外置盘 副本", "另一个副本")
        self.ctl.return_value = self.report("state = running", "pid = 45")
        data = runtime.status(self.app)
        self.assertFalse(data["loaded"] or data["running"])
        self.assertTrue(data["warning"])
        with self.assertRaises(ValueError):
            runtime.configure(self.app, False, False)
        self.assertTrue(self.path.is_file())
        self.assertTrue(all(call.args[0] == "print" for call in self.ctl.call_args_list))

    def test_disable_can_unload_a_registered_failed_agent(self):
        self.ctl.side_effect = [self.report("state = spawn scheduled", "last exit code = 78: EX_CONFIG"),
                                CompletedProcess([], 0, "", ""), self.absent, self.absent]
        data = runtime.configure(self.app, False, False)
        self.assertEqual([c.args[0] for c in self.ctl.call_args_list], ["print", "bootout", "print", "print"])
        self.assertFalse(self.path.exists())
        self.assertFalse(data["login_start"] or data["loaded"] or data["running"] or data["warning"])

    def legacy(self, *, loaded=True):
        root = self.app.APP_ROOT
        for relative in (".venv/bin/python", "app/background_service.py", "app/server.py"):
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.touch(mode=0o700)
        self.old = runtime._spec(root, legacy=True)
        self.assertEqual(self.old["WorkingDirectory"], str(root))
        self.assertEqual(self.old["StandardOutPath"], str(root / "data/background.log"))
        self.original = plistlib.dumps(self.old, fmt=plistlib.FMT_BINARY)
        self.path.write_bytes(self.original)
        self.job = self.old if loaded else None
        self.actions = []
        self.fail = None
        self.ctl.side_effect = self.fake_ctl
        port = patch.object(runtime.background_service, "port_owner", return_value="ours")
        self.port = port.start()
        self.addCleanup(port.stop)

    def fake_ctl(self, action, *args):
        if action == "print":
            if self.job is None:
                return self.absent
            if self.job == self.old:
                return self.report("state = spawn scheduled", "last exit code = 78: EX_CONFIG", spec=self.job)
            return self.report("state = running", "pid = 1234", spec=self.job)
        self.assertIn(action, ("bootstrap", "bootout"))
        self.assertEqual(args, (f"gui/{os.getuid()}", str(self.path)))
        self.actions.append(action)
        if action == self.fail:
            self.fail = None
            return CompletedProcess([], 1, "", "denied")
        self.job = plistlib.loads(self.path.read_bytes()) if action == "bootstrap" else None
        return CompletedProcess([], 0, "", "")

    def test_loaded_legacy_migrates_once_on_explicit_save(self):
        self.legacy()
        self.assertIn("迁移", runtime.status(self.app)["warning"])
        self.assertFalse(self.actions)
        data = runtime.configure(self.app, True, False)
        self.assertTrue(data["running"])
        self.assertEqual(data["supervisor_pid"], 1234)
        local = Path.home() / "Library/Logs/XHSAssistant"
        self.assertTrue(local.is_dir())
        self.assertFalse((self.app.APP_ROOT / "data").exists())
        self.assertEqual(self.job, {**self.old, "WorkingDirectory": str(local),
                                   "StandardOutPath": str(local / "background.log"),
                                   "StandardErrorPath": str(local / "background.log")})
        runtime.configure(self.app, True, False)
        self.assertEqual(self.actions, ["bootout", "bootstrap"])

    def test_unloaded_legacy_migrates_without_bootout(self):
        self.legacy(loaded=False)
        self.assertTrue(runtime.configure(self.app, True, False)["running"])
        self.assertEqual(self.actions, ["bootstrap"])

    def test_legacy_can_be_disabled_without_installing_new_item(self):
        self.legacy()
        self.assertEqual(runtime._inspect(self.app.APP_ROOT), (True, True))
        self.assertFalse(runtime.configure(self.app, False, False)["login_start"])
        self.assertFalse(self.path.exists())
        self.assertEqual(self.actions, ["bootout"])
        self.assertFalse((Path.home() / "Library/Logs/XHSAssistant").exists())

    def test_failed_bootstrap_restores_bytes_and_registration(self):
        self.legacy()
        self.fail = "bootstrap"
        with self.assertRaisesRegex(ValueError, "注册"):
            runtime.configure(self.app, True, True)
        self.assertEqual(self.actions, ["bootout", "bootstrap", "bootstrap"])
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(self.job, self.old)
        self.assertFalse(self.app.db_get_setting("prevent_sleep", False))

    def test_failed_bootout_keeps_legacy_configuration(self):
        self.legacy()
        self.fail = "bootout"
        with self.assertRaisesRegex(ValueError, "停用"):
            runtime.configure(self.app, True, False)
        self.assertEqual(self.actions, ["bootout"])
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(self.job, self.old)

    def test_migration_rejects_mixed_spec_or_other_installs(self):
        self.legacy()
        for changes in ({"WorkingDirectory": runtime._spec(self.app.APP_ROOT)["WorkingDirectory"]},
                        {"StandardOutPath": "/tmp/other"}, {"KeepAlive": 1}, {"Extra": True},
                        {"ProgramArguments": ["other", "app/background_service.py"]}):
            with self.subTest(changes=changes):
                contents = plistlib.dumps({**self.old, **changes})
                self.path.write_bytes(contents)
                for enabled in (True, False):
                    with self.assertRaises(ValueError):
                        runtime.configure(self.app, enabled, False)
                self.assertEqual(self.path.read_bytes(), contents)
        self.assertFalse(self.actions)

    def test_migration_rejects_disk_and_loaded_path_disagreement(self):
        self.legacy()
        self.job = runtime._spec(self.app.APP_ROOT)
        for enabled in (True, False):
            with self.assertRaisesRegex(ValueError, "归属"):
                runtime.configure(self.app, enabled, False)
        self.assertFalse(self.actions)
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_unsafe_logs_or_unverified_port_cannot_displace_old_job(self):
        self.legacy()
        self.port.return_value = "occupied"
        with self.assertRaisesRegex(ValueError, "5818"):
            runtime.configure(self.app, True, False)
        self.port.return_value = "ours"
        logdir = Path.home() / "Library/Logs/XHSAssistant"
        logdir.parent.mkdir(parents=True)
        logdir.symlink_to(self.app.APP_ROOT)
        with self.assertRaisesRegex(ValueError, "符号链接"):
            runtime.configure(self.app, True, False)
        logdir.unlink()
        logdir.mkdir()
        (logdir / "background.log").symlink_to(self.path)
        with self.assertRaisesRegex(ValueError, "日志路径"):
            runtime.configure(self.app, True, False)
        self.assertFalse(self.actions)
        self.assertEqual(self.job, self.old)
        self.assertEqual(self.path.read_bytes(), self.original)


if __name__ == "__main__":
    unittest.main()
