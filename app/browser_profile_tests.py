from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import browser_profiles
import server


class BrowserProfileCompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db_patch = patch.object(server, "DB_PATH", Path(self.temp.name) / "test.sqlite3")
        self.db_patch.start()
        self.addCleanup(self.db_patch.stop)
        server.init_db()
        server.db_set_setting("active_chrome_profile", "Profile 1")

    def test_legacy_bridge_never_proves_profile_ownership(self):
        with patch.object(browser_profiles,"ensure_server",return_value={"extension_connected":True}), \
                patch.object(browser_profiles,"select") as select, self.assertRaisesRegex(server.PublishError,"尚未绑定"):
            server.select_profile_connection("Profile 1")
        select.assert_not_called()

    def test_sole_client_is_not_a_pairing(self):
        status={"extension_connected":True,"protocol":2,"clients":["client-1"]}
        with patch.object(browser_profiles,"ensure_server",return_value=status), \
                patch.object(browser_profiles,"select") as select, self.assertRaisesRegex(server.PublishError,"尚未绑定"):
            server.select_profile_connection("Profile 1")
        select.assert_not_called()
        self.assertEqual(server.bridge_client("Profile 1"), "")

    def test_unbound_inactive_profile_never_reuses_current_connection(self):
        with patch.object(browser_profiles, "reuse_single_connection") as reuse:
            with self.assertRaisesRegex(server.PublishError, "尚未绑定"):
                server.select_profile_connection("Default")
        reuse.assert_not_called()

    def test_multiple_clients_never_guess_active_profile_connection(self):
        status = {
            "extension_connected": True,
            "protocol": 2,
            "clients": ["client-1", "client-2"],
        }
        with patch.object(browser_profiles, "ensure_server", return_value=status):
            with self.assertRaisesRegex(server.PublishError, "尚未绑定"):
                server.select_profile_connection("Profile 1")

    def test_status_polling_never_adopts_selected_client(self):
        status = {"extension_connected": True, "protocol": 2, "clients": ["client-1", "client-2"],
                  "selected_client": "client-2"}
        with patch.object(browser_profiles, "ensure_server", return_value=status), patch.object(
            browser_profiles, "select"
        ) as select, patch.object(browser_profiles, "pair") as pair:
            with self.assertRaisesRegex(server.PublishError,"尚未绑定"):
                server._select_profile_connection("Profile 1")
        select.assert_not_called()
        pair.assert_not_called()

    def test_status_polling_never_pairs_even_when_no_client_is_selected(self):
        status = {"extension_connected": True, "protocol": 2, "clients": ["client-1", "client-2"]}
        with patch.object(browser_profiles, "ensure_server", return_value=status), patch.object(
            browser_profiles, "pair"
        ) as pair:
            with self.assertRaisesRegex(server.PublishError, "尚未绑定"):
                server._select_profile_connection("Profile 1")
        pair.assert_not_called()

    def test_pairing_opens_one_window_per_cooldown(self):
        browser_profiles._LAST_PAIR.clear()
        self.addCleanup(browser_profiles._LAST_PAIR.clear)

        def control(method, **params):
            return {"token": "a" * 32} if method == "begin_pair" else {"client_id": "client-9"}

        with patch.object(browser_profiles, "ensure_server"), patch.object(
            browser_profiles, "control", side_effect=control
        ), patch.object(browser_profiles.subprocess, "Popen") as popen, patch.object(
            browser_profiles, "select"
        ), patch.object(browser_profiles, "CHROME", Path("/bin/echo")):
            self.assertEqual(browser_profiles.pair("Profile 1", Path("/tmp")), "client-9")
            with self.assertRaisesRegex(RuntimeError, "刚刚已经打开"):
                browser_profiles.pair("Profile 1", Path("/tmp"))
        self.assertEqual(popen.call_count, 1)

    def test_launcher_failure_is_not_an_extension_timeout(self):
        self.addCleanup(browser_profiles._LAST_PAIR.clear)
        with patch.object(browser_profiles, "ensure_server"), patch.object(
            browser_profiles, "control", return_value={"token": "fake"}
        ), patch.object(browser_profiles, "CHROME", Path("/bin/echo")), patch.object(
            browser_profiles.subprocess, "Popen"
        ) as launch:
            launch.return_value.poll.return_value = -6
            with self.assertRaisesRegex(RuntimeError, "信号 6"):
                browser_profiles.pair("Crash", Path("/tmp"))
            launch.side_effect = PermissionError(13, "denied")
            with self.assertRaisesRegex(RuntimeError, "启动失败"):
                browser_profiles.pair("Denied", Path("/tmp"))

    def test_launcher_handoff_waits_for_extension(self):
        self.addCleanup(browser_profiles._LAST_PAIR.clear)
        with patch.object(browser_profiles, "ensure_server"), patch.object(
            browser_profiles, "control", side_effect=[{"token":"fake"}, {}, {"client_id":"paired"}]
        ), patch.object(browser_profiles, "CHROME", Path("/bin/echo")), patch.object(
            browser_profiles.subprocess, "Popen"
        ) as launch, patch.object(browser_profiles, "select"), patch.object(browser_profiles.time, "sleep"):
            launch.return_value.poll.return_value = 0
            self.assertEqual(browser_profiles.pair("Handoff", Path("/tmp")), "paired")

    def test_first_pairing_works_even_right_after_boot(self):
        browser_profiles._LAST_PAIR.clear()
        self.addCleanup(browser_profiles._LAST_PAIR.clear)

        def control(method, **params):
            return {"token": "b" * 32} if method == "begin_pair" else {"client_id": "client-8"}

        with patch.object(browser_profiles, "ensure_server"), patch.object(
            browser_profiles, "control", side_effect=control
        ), patch.object(browser_profiles.subprocess, "Popen"), patch.object(
            browser_profiles, "select"
        ), patch.object(browser_profiles.time, "monotonic", return_value=5.0), patch.object(
            browser_profiles, "CHROME", Path("/bin/echo")
        ):
            self.assertEqual(browser_profiles.pair("Profile 9", Path("/tmp")), "client-8")

    def test_bound_profile_never_borrows_another_connection(self):
        server.db_set_setting("profile_bridge_client:Profile 1", "client-1")
        with patch.object(browser_profiles, "ensure_server",return_value={"clients":["other"]}), patch.object(browser_profiles, "select", side_effect=RuntimeError("未连接")), patch.object(
            browser_profiles, "reuse_single_connection"
        ) as reuse:
            with self.assertRaisesRegex(server.PublishError, "没有连接"):
                server.select_profile_connection("Profile 1")
        reuse.assert_not_called()

    def test_unbound_connection_cannot_replace_known_identity(self):
        server.db_set_setting("account_identity:Profile 1", {
            "logged_in": True, "status": "verified", "nickname": "摄影师示例—",
            "user_id": "xhs-user-2", "avatar": "",
        })
        other = {
            "logged_in": True, "status": "verified", "nickname": "摄影师示例",
            "user_id": "xhs-user-1", "avatar": "",
        }
        with patch.object(
            browser_profiles,
            "ensure_server",
            return_value={"extension_connected": True, "protocol": 2, "clients": ["client-1"]},
        ), patch.object(browser_profiles, "select"), patch.object(
            server, "read_connected_identity", return_value=other
        ):
            result = server.refresh_account_identity("Profile 1")
        self.assertEqual(result["identity"]["status"], "unavailable")
        self.assertIn("尚未绑定", result["identity"]["error"])
        self.assertEqual(server.account_identity("Profile 1")["user_id"], "xhs-user-2")

    def test_switch_active_profile_verifies_explicit_pairing(self):
        identity = {
            "logged_in": True,
            "status": "verified",
            "nickname": "摄影师示例",
            "user_id": "xhs-user-1",
            "avatar": "",
        }
        with patch.object(server, "chrome_profiles", return_value=[{"dir": "Profile 1"}]), patch.object(
            browser_profiles, "ensure_server", return_value={"extension_connected": True}
        ), patch.object(server, "read_connected_identity", return_value=identity), patch.object(
            browser_profiles, "pair", return_value="paired-A"
        ) as pair:
            result = server.switch_chrome_profile("Profile 1")
        self.assertTrue(result["ready"])
        pair.assert_called_once()
        self.assertEqual(server.bridge_client("Profile 1"),"paired-A")
        self.assertEqual(server.account_identity("Profile 1")["user_id"], "xhs-user-1")

    def test_bound_account_mismatch_rejects_legacy_adopt_request(self):
        server.db_set_setting("profile_bridge_client:Profile 1", "client-1")
        server.db_set_setting("account_identity:Profile 1", {
            "logged_in": True, "status": "verified", "nickname": "旧账号",
            "user_id": "xhs-user-old", "avatar": "",
        })
        observed = {
            "logged_in": True, "status": "verified", "nickname": "新账号",
            "user_id": "xhs-user-new", "avatar": "",
        }
        with patch.object(browser_profiles, "ensure_server"), patch.object(
            browser_profiles, "select"
        ), patch.object(server, "read_connected_identity", return_value=observed):
            with self.assertRaises(server.AccountMismatch) as caught:
                server.refresh_account_identity("Profile 1")
            self.assertEqual(caught.exception.payload()["conflict"]["observed"]["user_id"], "xhs-user-new")
            self.assertEqual(server.account_identity("Profile 1")["user_id"], "xhs-user-old")
            with self.assertRaises(server.AccountMismatch):
                server.refresh_account_identity("Profile 1", adopt=True)
        self.assertEqual(server.account_identity("Profile 1")["user_id"], "xhs-user-old")

    def test_old_snooze_never_adopts_another_id(self):
        server.db_set_setting("profile_bridge_client:Profile 1", "client-1")
        server.db_set_setting("account_identity:Profile 1", {
            "logged_in": True, "status": "verified", "nickname": "旧账号",
            "user_id": "xhs-user-old", "avatar": "",
        })
        observed = {
            "logged_in": True, "status": "verified", "nickname": "新账号",
            "user_id": "xhs-user-new", "avatar": "",
        }
        server.db_set_setting("account_mismatch_snooze:Profile 1","2099-12-31T23:59:59")
        with patch.object(browser_profiles, "ensure_server"), patch.object(
            browser_profiles, "select"
        ), patch.object(server, "read_connected_identity", return_value=observed):
            with self.assertRaises(server.AccountMismatch):
                server.refresh_account_identity("Profile 1")
        self.assertEqual(server.account_identity("Profile 1")["user_id"],"xhs-user-old")

    def test_focus_workspace_opens_profile_specific_url(self):
        with patch.object(browser_profiles, "open_app_tab") as open_tab:
            result = server.focus_account_workspace("Profile 1")
        self.assertTrue(result["ok"])
        self.assertTrue(result["url"].endswith("/?profile=Profile%201"))
        open_tab.assert_called_once()

    def test_minimize_previous_window_skips_unbound_old_client(self):
        with patch.object(browser_profiles, "minimize_window") as minimize:
            self.assertFalse(server.minimize_previous_window("")["ok"])
            self.assertTrue(server.minimize_previous_window("client-old")["ok"])
        minimize.assert_called_once_with("client-old")

    def test_old_extension_without_capabilities_is_refused(self):
        with patch.object(
            browser_profiles, "control", return_value={"capabilities": {"client-1": []}}
        ):
            with self.assertRaisesRegex(RuntimeError, "重新加载扩展"):
                browser_profiles.open_app_tab("http://127.0.0.1:5818/?profile=Profile%201", "client-1")


if __name__ == "__main__":
    unittest.main()
