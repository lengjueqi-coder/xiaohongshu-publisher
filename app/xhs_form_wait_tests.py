import unittest
from unittest.mock import patch
from platform_xhs import work_page_state


class WorkPageWait(unittest.TestCase):
    def read(self, *states):
        with patch('platform_xhs.browser_profiles.supports', return_value=True), \
             patch('platform_xhs.time.sleep'), \
             patch('platform_xhs.account_identity._bridge_call',side_effect=[{'id':81},*states]) as call:
            self.bridge = call
            return work_page_state('client')

    def test_slow_upload_entry(self):
        self.assertTrue(self.read({}, {'loaded':False}, {'loaded':True,'empty':True})['empty'])
        self.assertEqual([x.args[1]['tabId'] for x in self.bridge.call_args_list[1:]], [81]*3)
        self.assertEqual([x.args[0] for x in self.bridge.call_args_list].count('xhs_owned_tab'), 1)

    def test_protect_existing_media_and_login(self):
        for key in ('media','restored'):
            self.assertFalse(self.read({key:True,'empty':False})['empty'])
        with self.assertRaisesRegex(ValueError,'登录已过期'):
            self.read({'url':'https://creator.xiaohongshu.com/login'})

    def test_loading_is_not_empty(self):
        with self.assertRaisesRegex(ValueError,'尚未读到'):
            self.read(*[{'loaded':False}]*41)

    def test_tab_changed_no_fallback(self):
        with self.assertRaisesRegex(RuntimeError,'标签已变化'):
            self.read({},RuntimeError('标签已变化'))
