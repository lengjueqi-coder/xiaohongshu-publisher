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
        bridge={'clients':['bridge-A'],'capabilities':{'bridge-A':['xhs_background_tabs','platforms_background_v1','quiet_tabs_v2','no_cookies_v1','tabs_report_v1']}}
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
        available = [{'platform':'douyin', 'id':8, 'client_id':'bridge-A','url':'https://creator.douyin.com/'}]
        with patch('platform_publishing.browser_profiles.control',return_value=bridge), patch('platform_publishing.Page') as page, patch('platform_publishing.tabs',return_value=available):
            page.return_value.snapshot.return_value={'account_id':'dy-B'}
            data=self.publisher.handle('runtime',{'verify':True})
            self.assertEqual(data['bridge'],'reload')
            self.assertEqual(data['accounts']['douyin']['state'],'changed')
            self.assertEqual(self.publisher.binding('douyin')['account_id'],'dy-A')

    def test_verify_busy_does_not_wait_for_an_upload(self):
        lock=threading.Lock()
        with patch.object(self.app,'BROWSER_LOCK',lock),lock,patch('platform_publishing.browser_profiles.control',return_value={}):
            self.assertTrue(self.publisher.handle('runtime',{'verify':True})['busy'])


class ReconnectTests(unittest.TestCase):
    """Only temporary SQLite and fake extension responses, including tab enumeration."""
    def setUp(self):
        AccountGroups.setUp(self)
        self.original = self.publisher.binding('douyin')
        self.tab = dict(platform='douyin', client_id='bridge-A', id=27,
                        url='https://creator.douyin.com/creator-micro/home')
        self.bridge = dict(clients=['bridge-A','bridge-B'], capabilities={
            'bridge-A':['platforms_v1','platforms_background_v1','xhs_background_tabs','tabs_report_v1','no_cookies_v1']})
        self.xhs = []
        def control(method, **kwargs):
            if method=='ping_server':
                return self.bridge
            self.assertEqual(kwargs['_client'],'bridge-A')
            if method=='list_tabs':
                return self.xhs
            self.assertEqual(method,'evaluate')
            self.assertEqual(kwargs['tabId'],66)
            return dict(logged_in=True,user_id='xhs-A')
        for name in ('browser_profiles.control','tabs','Page','rpc'):
            mock = patch('platform_publishing.'+name)
            setattr(self,name.split('.')[-1],mock.start())
            self.addCleanup(mock.stop)
        self.control.side_effect=control
        self.tabs.return_value=[self.tab]
        self.Page.return_value.snapshot.return_value=dict(account='抖音A', account_id='dy-A')

    def runtime(self, verify=True):
        return self.publisher.handle('runtime', {'workspace_profile':'A','verify':verify})

    def test_reopened_page_repairs_only_the_original_tab_reference(self):
        with self.app.db_connection() as db:
            db.execute('INSERT INTO platform_receipts VALUES (?,?,?,?,?,?,?,?,?)',
                       ('r','douyin','{}',json.dumps(self.original),'[]','{}','verified',0,''))
            db.execute('CREATE TABLE publish_jobs (profile_dir TEXT,status TEXT,payload TEXT)')
            db.execute("INSERT INTO publish_jobs VALUES ('A','draft','untouched')")
        self.tabs.return_value += [dict(self.tab, id=28, client_id='bridge-B')]
        before=self.publisher.handle('tabs',{})
        self.assertEqual(before['saved_bindings']['douyin'],self.original)
        self.assertNotIn('douyin',before['bindings'])
        self.assertEqual(before['accounts']['douyin']['state'],'closed')
        self.Page.assert_not_called()
        result=self.runtime()['accounts']['douyin']
        self.assertEqual(result['state'],'verified')
        self.assertTrue(result['recovered'])
        self.assertFalse(result['expired'])
        self.assertEqual(self.publisher.binding('douyin'),dict(self.original,tab_id=27))
        self.assertEqual(self.publisher.handle('tabs',{})['bindings']['douyin']['tab_id'],27)
        self.Page.assert_called_once_with(dict(self.original,tab_id=27))
        self.Page.return_value.snapshot.assert_called_once_with(fresh_identity=True)
        self.Page.return_value.call.assert_not_called()
        self.rpc.assert_not_called()
        with self.app.db_connection() as db:
            self.assertEqual(db.execute('SELECT status,binding FROM platform_receipts').fetchone(),
                             ('verified',json.dumps(self.original)))
            self.assertEqual(db.execute('SELECT * FROM publish_jobs').fetchall(),[('A','draft','untouched')])

    def test_channels_reconnect_uses_the_channels_id_and_no_other_candidate(self):
        binding = dict(self.original,platform='channels',account='同名',account_id='wx-A')
        with self.app.db_connection() as db:
            self.publisher._save_binding(db,binding)
        self.tabs.return_value=[dict(self.tab,platform='channels',url='https://channels.weixin.qq.com/platform')]
        self.Page.return_value.snapshot.return_value=dict(account='同名',account_id='wx-A')
        result = self.runtime()['accounts']
        self.assertEqual(result['douyin']['state'],'closed')
        self.assertTrue(result['channels']['recovered'])
        self.assertEqual(self.publisher.binding('channels'),dict(binding,tab_id=27))

    def test_no_tab_wrong_profile_unofficial_url_or_many_tabs_never_reassign(self):
        cases = [([], 'closed'), ([dict(self.tab,client_id='bridge-B')], 'closed'),
                 ([dict(self.tab,url='https://creator.douyin.com.example.org/evil')], 'closed'),
                 ([self.tab,dict(self.tab,id=52)], 'ambiguous')]
        for listed, state in cases:
            with self.subTest(available=listed):
                self.tabs.return_value=listed
                result=self.runtime()['accounts']['douyin']
                self.assertEqual(result['state'],state)
                self.assertIn('请',result['detail'])
                self.assertEqual(self.publisher.binding('douyin'),self.original)
        self.Page.assert_not_called()
        self.rpc.assert_not_called()

    def test_failures_keep_the_reason_after_one_minute_even_when_restarted(self):
        cases=[({'account_id':'dy-B','account':'抖音A'},'changed'),
               ({'account':'抖音A'},'unreadable'), ({'account_id':'dy-A','risky':True},'verification'),
               ({'account_id':'dy-A','url':'https://creator.douyin.com/login'},'login')]
        for snapshot, reason in cases:
            with self.subTest(reason=reason):
                self.Page.return_value.snapshot.return_value=snapshot
                result=self.runtime()['accounts']['douyin']
                self.assertEqual(result['state'],reason)
                with patch('platform_publishing.time.time',return_value=result['checked_at']+61):
                    later=Publisher(self.app).runtime()['accounts']['douyin']
                self.assertEqual(later['last_result'],reason)
                self.assertEqual(later['state'],reason)
                self.assertTrue(later['expired'])
                self.assertEqual(self.publisher.binding('douyin'),self.original)

    def test_expired_success_does_not_look_verified_or_reopen_pages(self):
        when=self.runtime()['accounts']['douyin']['checked_at']
        self.control.reset_mock()
        self.Page.reset_mock()
        self.tabs.reset_mock()
        with patch('platform_publishing.time.time',return_value=when+61):
            info=self.runtime(False)['accounts']['douyin']
        self.assertEqual((info['state'],info['last_result']),('expired','verified'))
        self.control.assert_called_once_with('ping_server')
        self.tabs.assert_not_called()
        self.Page.assert_not_called()

    def test_conflicting_manual_binding_cannot_replace_account_even_with_spoofed_expected_id(self):
        self.Page.return_value.snapshot.return_value=dict(account='抖音A',account_id='dy-B')
        for expected in ('','dy-B'):
            with self.assertRaisesRegex(ValueError,'原账号'):
                self.publisher.handle('bind',dict(platform='douyin',tab_id=27,client_id='bridge-A',expected_account_id=expected))
        self.assertEqual(self.publisher.binding('douyin'),self.original)

    def test_reset_cannot_touch_an_unverified_replacement_page(self):
        with patch.object(self.publisher,'_work_tab') as reset:
            with self.assertRaisesRegex(ValueError,'核对登录'):
                self.publisher.handle('open',dict(platform='douyin',client_id='bridge-A'))
            self.Page.return_value.snapshot.return_value=dict(account='抖音A',account_id='dy-B')
            with self.assertRaisesRegex(ValueError,'原账号'):
                self.publisher.handle('open',dict(platform='douyin',client_id='bridge-A'))
            reset.assert_not_called()
        self.rpc.assert_not_called()

    def test_original_tab_disappears_during_the_read_and_recovers_once(self):
        self.tabs.side_effect=[[dict(self.tab,id=8)],[self.tab],[self.tab]]
        self.Page.return_value.snapshot.side_effect=[
            RuntimeError('No tab with id: 8.'),dict(account_id='dy-A',account='抖音A')]
        self.assertTrue(self.runtime()['accounts']['douyin']['recovered'])
        self.assertEqual(self.tabs.call_count,3)
        self.assertEqual(self.publisher.binding('douyin')['tab_id'],27)

    def test_original_tab_disappears_before_reset_without_touching_the_new_one(self):
        self.tabs.side_effect=[[dict(self.tab,id=8)],[self.tab]]
        with patch.object(self.publisher,'_reset') as reset:
            with self.assertRaisesRegex(ValueError,'标签页已失效'):
                self.publisher.handle('open',dict(platform='douyin',client_id='bridge-A'))
            reset.assert_not_called()
        self.rpc.assert_not_called()
        self.assertEqual(self.publisher.binding('douyin'),self.original)

    def test_busy_and_timeout_do_not_establish_a_login(self):
        lock=threading.Lock()
        with patch.object(self.app,'BROWSER_LOCK',lock),lock:
            info=self.runtime()
            self.assertTrue(info['busy'])
            self.assertEqual(info['accounts']['douyin']['state'],'busy')
        self.Page.assert_not_called()
        self.tabs.assert_not_called()
        self.Page.return_value.snapshot.side_effect=TimeoutError('服务忙')
        self.assertEqual(self.runtime()['accounts']['douyin']['state'],'busy')
        self.assertEqual(self.publisher.binding('douyin'),self.original)

    def test_unpaired_and_client_mismatch_cannot_list_other_profiles_or_rebind(self):
        for client, state in [('', 'unpaired'),('bridge-B','wrong_profile')]:
            with patch.object(self.app,'bridge_client',return_value=client):
                info=self.runtime()
                self.assertEqual(info['accounts']['douyin']['state'],state)
                if not client:
                    self.assertFalse(self.publisher.handle('tabs',{})['tabs'])
                with self.assertRaises(ValueError):
                    self.publisher.handle('bind',dict(platform='douyin',tab_id=27,client_id='bridge-A'))
        self.tabs.assert_not_called()
        self.Page.assert_not_called()

    def test_switching_workspaces_during_read_never_changes_the_original_binding(self):
        def change(**kwargs):
            self.app.active='B'
            return dict(account='抖音A',account_id='dy-A')
        self.Page.return_value.snapshot.side_effect=change
        with self.assertRaisesRegex(ValueError,'原绑定'):
            self.runtime()
        self.assertEqual(self.publisher.binding('douyin','A'),self.original)
        with self.assertRaisesRegex(ValueError,'请先连接'):
            self.publisher.binding('douyin','B')

    def test_xhs_reads_only_existing_official_tab_by_explicit_id(self):
        self.assertEqual(self.runtime()['accounts']['xhs']['state'],'missing')
        self.xhs=[dict(id=55,url='https://elsewhere.invalid/'),dict(id=66,url='https://creator.xiaohongshu.com/')]
        self.assertEqual(self.runtime()['accounts']['xhs']['state'],'verified')
        self.assertEqual([c.args for c in self.control.call_args_list].count(('evaluate',)),1)

    def test_activity_counts_exclude_archived_plans_and_other_workspaces(self):
        with self.app.db_connection() as db:
            db.execute('CREATE TABLE distribution_plans (profile TEXT,config TEXT,error TEXT,archived INTEGER)')
            config=json.dumps(dict(enabled=True,targets=['douyin']))
            db.executemany('INSERT INTO distribution_plans VALUES (?,?,?,?)',
                           [('A',config,'',0), ('A',config,'ignore',1),('B',config,'ignore',0)])
            db.execute('CREATE TABLE distribution_batches (id TEXT,profile TEXT,state TEXT)')
            db.execute('CREATE TABLE distribution_steps (batch_id TEXT,platform TEXT,state TEXT)')
            db.executemany('INSERT INTO distribution_batches VALUES (?,?,?)',
                           [('1','A','queued'),('2','A','attention'),('3','B','queued')])
            db.executemany('INSERT INTO distribution_steps VALUES (?,?,?)',
                           [('1','douyin','queued'),('2','douyin','unknown'),('3','douyin','queued')])
        self.assertEqual(self.runtime(False)['activity']['douyin'],dict(hosted=1,pending=1,issues=1))
