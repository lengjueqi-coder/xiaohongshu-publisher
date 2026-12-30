"""An unavailable Chrome page must never become a reason to skip an account."""
import unittest
from pathlib import Path
from unittest.mock import patch

import account_identity as identity


ERROR = 'Cannot access contents of the page. Extension manifest must request permission to access the respective host.'
MANAGER = 'https://creator.xiaohongshu.com/new/note-manager'
USER = {'logged_in': True, 'user_id': 'studio-A', 'nickname': 'Original'}
TARGET = {'id': 4, 'window_id': 7, 'active': False, 'url': MANAGER, 'discarded_manager': True}
PEER = {'id': 3, 'window_id': 7, 'active': False, 'url': MANAGER}
PUBLISHED = {'id': 6, 'window_id': 7, 'active': False, 'url': 'https://creator.xiaohongshu.com/publish/publish'}


class DiscardedManagerTests(unittest.TestCase):
    def exercise(self, *, error=ERROR, target=None, peers=None, lists=None, supported=True,
                 before=None, after=None, ack=None, retry_error=None, login=False):
        target = TARGET if target is None else target
        peers = [PEER, PUBLISHED] if peers is None else peers
        self.reads, self.reloads, self.yielded = [], [], []
        self.list_count = 0

        def control(method, **params):
            self.assertEqual(params.get('_client'), 'original-client')
            if method == 'list_tabs':
                self.list_count += 1
                row = {**target}
                if self.reloads:
                    row['discarded_manager'] = False
                return (lists or {}).get(self.list_count, [*peers, row])
            self.assertEqual(method, 'evaluate')
            self.assertIs(params['readOnly'], True)
            tab = params['tabId']
            self.reads.append(tab)
            if self.reloads and tab == target['id']:
                self.assertIn('document.wasDiscarded === true', params['expression'])
                self.assertIn("document.visibilityState === 'hidden'", params['expression'])
                self.assertIn(f'location.href === "{MANAGER}"', params['expression'])
            else:
                self.assertNotIn('wasDiscarded', params['expression'])
            if tab == target['id'] and (not self.reloads or retry_error):
                if not self.reloads and error:
                    raise RuntimeError(error)
                if self.reloads:
                    raise RuntimeError(retry_error)
            value = ((after if self.reloads else before) or {}).get(tab, USER)
            if isinstance(value, Exception):
                raise value
            return value

        def recover(method, params, *, timeout, client):
            self.assertEqual(method, 'xhs_reload_discarded_manager')
            self.assertEqual(params, {'tabId': 4, 'windowId': 7})
            self.assertEqual(client, 'original-client')
            self.assertLessEqual(timeout, 70)
            self.reloads.append(4)
            self.assertEqual(len(self.reloads), 1)
            if isinstance(ack, Exception):
                raise ack
            return {'id': 4, 'window_id': 7, 'restored': True} if ack is None else ack

        with patch.object(identity.browser_profiles, 'control', side_effect=control), \
                patch.object(identity.browser_profiles, 'supports', return_value=supported) as caps, \
                patch.object(identity, '_bridge_call', side_effect=recover):
            if login:
                return identity.read_connected_identity(Path('.'), client='original-client')
            self.yielded.extend(identity.account_pages('original-client'))
            if error:
                caps.assert_called_once_with('original-client', 'xhs_reload_discarded_manager_v1')
            else:
                caps.assert_not_called()
        return self.yielded

    def blocked(self, count=0, **kwargs):
        with self.assertRaises((RuntimeError, identity.IdentityUnavailable)):
            self.exercise(**kwargs)
        self.assertEqual(len(self.reloads), count)
        self.assertFalse(self.yielded, 'never use a partial identity sample after an access failure')

    def test_full_resample_once_and_only_fresh_results(self):
        changed = dict(USER, nickname='Current')
        self.assertEqual(self.exercise(after={3: changed}), [changed, USER, USER])
        self.assertEqual(self.reads, [3, 6, 4, 3, 6, 4])
        self.assertEqual(self.reloads, [4])
        self.assertEqual(self.exercise(login=True)['user_id'], 'studio-A')

    def test_legacy_extension_still_reads_and_never_navigates(self):
        self.assertEqual(self.exercise(error=None, supported=False), [USER] * 3)
        self.assertFalse(self.reloads)
        with self.assertRaisesRegex(identity.IdentityUnavailable, r'重载.*1\.4\.1'):
            self.exercise(supported=False, target=PEER | {'id': 4})
        self.assertFalse(self.reloads)

    def test_other_errors_and_ineligible_tabs_never_reload(self):
        for error in [ERROR + ' more', 'Execution context was destroyed.', 'Cannot access contents of the page.']:
            with self.subTest(error=error):
                self.blocked(error=error)
        for item in [{'active': True}, {'active': None}, {'window_id': 0}, {'discarded_manager': False},
                     {'url': PUBLISHED['url']}, {'url': MANAGER + '?draft=1'}, {'url': MANAGER + '/'},
                     {'url': MANAGER.replace('note-manager', 'home')}, {'url': 'https://www.xiaohongshu.com/'}]:
            with self.subTest(item=item):
                self.blocked(target=TARGET | item)

    def test_relist_stability_including_redirect_and_window(self):
        for item in [{'id': 8}, {'window_id': 9}, {'active': True}, {'url': PUBLISHED['url']},
                     {'discarded_manager': False}]:
            with self.subTest(item=item):
                self.blocked(lists={2: [PEER, PUBLISHED, TARGET | item]})
        self.blocked(lists={2: [PEER, TARGET, TARGET]})
        self.blocked(lists={2: [PEER, PUBLISHED]})
        self.blocked(count=1, lists={3: [PEER, PUBLISHED, TARGET | {'url': PUBLISHED['url']}]})
        self.blocked(count=1, lists={4: [PEER, PUBLISHED, TARGET | {'active': True}]})

    def test_account_risk_conflict_and_missing_anchor(self):
        self.blocked(peers=[])
        self.blocked(peers=[PEER], before={3: {'logged_in': None}})
        for bad in [None, {'risky': True}, {'conflict': True}, {'logged_in': False}, USER | {'user_id': 'different'},
                    {'logged_in': True, 'user_id': '0'}, RuntimeError(ERROR)]:
            with self.subTest(bad=bad):
                self.blocked(before={3: bad})
                self.blocked(count=1, after={4: bad})
                self.blocked(count=1, after={3: bad})
        self.blocked(count=1, after={k: USER | {'user_id': 'different'} for k in [3, 4, 6]})

    def test_recovery_failure_is_final(self):
        for ack in [{}, {'id': 4, 'window_id': 7, 'restored': 1}, {'id': 7, 'window_id': 7, 'restored': True},
                    {'id': 4, 'window_id': 9, 'restored': True}, identity.IdentityUnavailable('still asleep')]:
            with self.subTest(ack=ack):
                self.blocked(count=1, ack=ack)
        self.blocked(count=1, retry_error=ERROR)

    def test_client_is_required(self):
        with patch.object(identity.browser_profiles, 'control') as call:
            with self.assertRaises(identity.IdentityUnavailable):
                list(identity.account_pages(''))
            call.assert_not_called()
