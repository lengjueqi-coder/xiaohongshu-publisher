"""Use temporary SQLite state and simulated tabs. Never contact an official platform."""
import contextlib
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import unittest
from unittest.mock import patch

from platform_publishing import Publisher, profile_scope


class Fixture:
    def __init__(self, path):
        self.path=path
        self.BROWSER_LOCK=threading.RLock()
        self.active='A'

    @contextlib.contextmanager
    def db_connection(self):
        with contextlib.closing(sqlite3.connect(self.path)) as db, db:
            yield db

    def active_profile_dir(self):
        return self.active

    def account_identity(self, profile):
        return {'nickname':'小红书'+profile, 'user_id':'xhs-'+profile}

    def bridge_client(self, profile):
        return 'bridge-'+profile


class AccountGroups(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app=Fixture(Path(tmp.name)/'test.sqlite3')
        self.publisher=Publisher(self.app)
        self.legacy={'platform':'douyin','account':'抖音A','account_id':'dy-A','client_id':'bridge-A','tab_id':8}
        with self.app.db_connection() as db:
            db.execute('CREATE TABLE platform_bindings(platform TEXT PRIMARY KEY, binding TEXT)')
            db.execute('INSERT INTO platform_bindings VALUES (?,?)', ('douyin',json.dumps(self.legacy)))
        self.publisher.init()

    def bind(self,profile):
        with profile_scope(self.publisher,profile), patch('platform_publishing.tabs') as tabs, patch('platform_publishing.Page') as page:
            tabs.return_value=[{'platform':'douyin','client_id':'bridge-'+profile,'id':8}]
            page.return_value.snapshot.return_value={'account':'抖音'+profile,'account_id':'dy-'+profile}
            result=self.publisher.bind({'platform':'douyin','client_id':'bridge-'+profile,'tab_id':8})
            tabs.assert_called_once_with('bridge-'+profile)
            return result['binding']

    def test_migration_only_applies_to_original_profile(self):
        self.assertEqual(self.publisher.binding('douyin')['account_id'],'dy-A')
        self.app.active='B'
        with self.assertRaisesRegex(ValueError,'请先连接'):
            Publisher(self.app).binding('douyin')
        self.bind('B')
        self.assertEqual(self.publisher.binding('douyin')['account_id'],'dy-B')
        self.assertEqual(self.publisher.binding('douyin','A')['account_id'],'dy-A')

    def test_scoped_bindings_and_uploads_survive_parallel_work(self):
        self.bind('B')
        gate=threading.Barrier(2)
        def work(profile):
            with self.publisher.for_profile(profile):
                gate.wait(timeout=4)
                return self.publisher.binding('douyin')['account_id'],self.publisher._upload_key('douyin',8)
        with ThreadPoolExecutor(max_workers=2) as pool:
            (first,a),(second,b)=pool.map(work,['B','A'])
        self.assertEqual((first,second),('dy-B','dy-A'))
        self.assertNotEqual(a,b)
        self.assertEqual(self.publisher.profile(),'A')

    def test_stale_request_blocked_without_touching_browser(self):
        with patch('platform_publishing.tabs') as tabs, self.assertRaisesRegex(ValueError,'账号组已切换'):
            self.publisher.handle('bind',{'workspace_profile':'B'})
        tabs.assert_not_called()

    def test_new_binding_does_not_invalidate_other_groups_receipts(self):
        with self.app.db_connection() as db:
            for profile in ('A','B'):
                db.execute('INSERT INTO platform_receipts VALUES (?,?,?,?,?,?,?,?,?)',
                           (profile,'douyin','{}',json.dumps({'profile_dir':profile}),'[]','{}','verified',0,''))
        self.bind('B')
        with self.app.db_connection() as db:
            self.assertEqual(dict(db.execute('SELECT id,status FROM platform_receipts')),{'A':'verified','B':'invalidated'})

    def test_background_job_matching_account_must_use_original_profile(self):
        self.bind('B')
        self.app.active='B'
        with self.publisher.for_profile('A'):
            self.assertEqual(self.publisher.binding('douyin')['account_id'],'dy-A')
            self.assertEqual(self.publisher.runtime.__name__,'runtime')
        with patch.object(self.app,'bridge_client',return_value='new-client'):
            with self.assertRaisesRegex(ValueError,'重新连接'):
                self.publisher.binding('douyin')

    def test_runtime_passive_status_is_not_a_login_assertion(self):
        bridge={'clients':['bridge-A'],'capabilities':{'bridge-A':['xhs_background_tabs','platforms_background_v1']}}
        with patch('platform_publishing.browser_profiles.control',return_value=bridge) as control, patch('platform_publishing.Page') as page:
            result=self.publisher.handle('runtime',{})
            self.assertEqual(result['bridge'],'ready')
            self.assertEqual(result['accounts']['xhs']['state'],'saved')
            self.assertEqual(result['accounts']['douyin']['state'],'saved')
            self.assertEqual(result['accounts']['channels']['state'],'unbound')
            control.assert_called_once_with('ping_server')
            page.assert_not_called()

    def test_runtime_reports_legacy_bridge_and_detects_account_change(self):
        bridge={'clients':['bridge-A'],'capabilities':{'bridge-A':['platforms_v1']}}
        with patch('platform_publishing.browser_profiles.control',return_value=bridge), patch('platform_publishing.Page') as page:
            page.return_value.snapshot.return_value={'account_id':'dy-B'}
            data=self.publisher.handle('runtime',{'verify':True})
            self.assertEqual(data['bridge'],'reload')
            self.assertEqual(data['accounts']['douyin']['state'],'changed')
            self.assertEqual(self.publisher.binding('douyin')['account_id'],'dy-A')

    def test_verify_busy_does_not_wait_for_an_upload(self):
        lock=threading.Lock()
        with patch.object(self.app,'BROWSER_LOCK',lock),lock,patch('platform_publishing.browser_profiles.control',return_value={}):
            self.assertTrue(self.publisher.handle('runtime',{'verify':True})['busy'])
