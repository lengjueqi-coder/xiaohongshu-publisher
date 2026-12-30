"""Offline focus checks. No database, extension, HTTP server or browser."""
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import Mock, patch

from platform_publishing import Publisher


class PlatformFocusTests(unittest.TestCase):
    def setUp(self):
        self.app = SimpleNamespace(BROWSER_LOCK=threading.RLock(),
                                   active_profile_dir=Mock(return_value='A'),
                                   bridge_client=Mock(return_value='client-A'))
        self.publisher = Publisher(self.app)
        self.publisher.binding = Mock(return_value=dict(platform='douyin', client_id='client-A',
                                                        tab_id=11, account_id='uid-A'))
        self.publisher._halt = Mock()
        self.tabs = self.enterContext(patch('platform_publishing.tabs'))
        self.snapshot = self.enterContext(patch('platform_publishing.Page.snapshot'))
        self.rpc = self.enterContext(patch('platform_bridge.rpc'))
        self.tab = dict(platform='douyin', client_id='client-A', id=12,
                        url='https://creator.douyin.com/creator-micro/home')
        self.tabs.return_value = [self.tab]
        self.selected = dict(platform='douyin', workspace_profile='A', client_id='client-A', tab_id=12)
        self.bound = dict(platform='douyin', workspace_profile='A')

    def test_explicit_selection_only_focuses_the_chosen_tab(self):
        for platform, url in [('douyin', self.tab['url']), ('channels', 'https://channels.weixin.qq.com/platform')]:
            with self.subTest(platform=platform):
                self.tabs.return_value = [dict(self.tab, platform=platform, url=url, id=i) for i in (12, 13)]
                self.publisher.handle('focus', dict(self.selected, platform=platform))
                self.rpc.assert_called_once_with('client-A', platform, 'focus', tab_id=12, userInitiated=True)
                self.rpc.reset_mock()
        self.publisher.binding.assert_not_called()
        self.snapshot.assert_not_called()

    def test_wrong_or_incomplete_selection_never_falls_back_to_binding(self):
        for change in (dict(workspace_profile='B'), dict(workspace_profile=''), dict(client_id='client-B'),
                       dict(platform='unknown'), dict(tab_id=True), dict(tab_id='12'), dict(tab_id=0)):
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.publisher.handle('focus', dict(self.selected, **change))
        for key in ('workspace_profile', 'tab_id', 'client_id'):
            with self.subTest(missing=key), self.assertRaises(ValueError):
                self.publisher.handle('focus', {k:v for k,v in self.selected.items() if k != key})
        self.publisher.binding.assert_not_called()
        self.rpc.assert_not_called()

    def test_live_tab_must_match_platform_profile_and_official_origin(self):
        for change in (dict(id=33), dict(client_id='client-B'), dict(platform='channels'),
                       dict(url='http://creator.douyin.com/'), dict(url='https://creator.douyin.com.example.org/'),
                       dict(url='https://channels.weixin.qq.com/'), dict(url='')):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, '刷新页面列表'):
                self.tabs.return_value = [dict(self.tab, **change)]
                self.publisher.handle('focus', self.selected)
        self.rpc.assert_not_called()

    def test_rechecks_workspace_and_pairing_after_enumeration(self):
        for prop in ('active_profile_dir', 'bridge_client'):
            def switch(_client):
                getattr(self.app, prop).return_value = 'changed'
                return [self.tab]
            with self.subTest(prop=prop), self.assertRaises(ValueError):
                self.app.active_profile_dir.return_value = 'A'
                self.tabs.side_effect = switch
                self.publisher.handle('focus', self.selected)
        self.rpc.assert_not_called()

    def test_implicit_focus_checks_bound_identity_and_rejects_a_different_account(self):
        self.tabs.return_value = [dict(self.tab, id=11), self.tab]
        self.snapshot.return_value = dict(account_id='uid-A')
        self.publisher.handle('focus', self.bound)
        self.snapshot.assert_called_once_with(fresh_identity=True)
        self.rpc.assert_called_once_with('client-A', 'douyin', 'focus', tab_id=11, userInitiated=True)
        self.rpc.reset_mock()
        self.snapshot.return_value = dict(account_id='uid-B')
        with self.assertRaisesRegex(ValueError, '账号已经变化'):
            self.publisher.handle('focus', self.bound)
        self.rpc.assert_not_called()

    def test_closed_binding_does_not_focus_another_tab(self):
        with self.assertRaisesRegex(ValueError, '原标签页已失效'):
            self.publisher.handle('focus', self.bound)
        self.snapshot.assert_not_called()
        self.rpc.assert_not_called()

    def test_closure_during_snapshot_or_focus_is_a_user_error(self):
        self.tabs.return_value = [dict(self.tab, id=11), self.tab]
        self.snapshot.side_effect = RuntimeError('No tab with id: 11')
        with self.assertRaisesRegex(ValueError, '原标签页已失效'):
            self.publisher.handle('focus', self.bound)
        self.rpc.side_effect = RuntimeError('No tab with id: 12')
        with self.assertRaisesRegex(ValueError, '所选官方标签页已失效'):
            self.publisher.handle('focus', self.selected)


if __name__ == '__main__':
    unittest.main()
