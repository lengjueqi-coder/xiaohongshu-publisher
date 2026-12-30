import hosted_fx_tests
import unittest,json
from unittest.mock import patch
import platform_xhs,publish_guard,server
from platform_publishing import file_stats

class GuardedPending(unittest.TestCase):
    setUp=hosted_fx_tests.Watermarks.setUp
    hosted=hosted_fx_tests.Watermarks.hosted
    fx=hosted_fx_tests.Watermarks.fx
    build_materials=hosted_fx_tests.Watermarks.build_materials
    def fixture(self):
        cfg=self.fx(self.logo,'测试','retouched',targets=['xhs'])
        self.plans.save('Default',cfg)
        self.old=self.plans.build_once('Default')['batches'][0]
        self.plans.save('Default',{**cfg,'purpose':'behind'})
        self.new=self.plans.build_once('Default')['batches'][0]
        old_request=self.old['steps'][0]['payload']
        self.newrequest=self.new['steps'][0]['payload']
        prior={**old_request['payload'],'work_tab_id':10,'expected_client':'client'}
        self.binding=dict(profile_dir='Default',user_id='xhs-1',files=file_stats(self.newrequest['payload']['images']))
        oldbinding={**self.binding,'files':file_stats(prior['images'])}
        self.state=dict(tab=11,empty=True,restored=False,media=False,loaded=True,url='https://creator.xiaohongshu.com/publish/publish?source=official')
        self.hist=server.record_history(prior,'unknown')
        server.db_set_setting('manual_pending:Default',dict(history_id=self.hist))
        platform_xhs.init(server)
        with server.db_connection() as db:
            db.execute("""INSERT INTO platform_xhs_receipts(id,payload,prepared,binding,fingerprint,status,created_at)
                        VALUES('pending',?,?,?,'orig','unknown',1)""",(json.dumps(prior),json.dumps(dict(history_id=self.hist)),json.dumps(oldbinding)))
            db.execute("UPDATE distribution_steps SET state='unknown',receipt='pending' WHERE batch_id=?",(self.old['id'],))
            db.execute("UPDATE distribution_steps SET state='preparing' WHERE batch_id=?",(self.new['id'],))
            db.execute("UPDATE distribution_batches SET state='running' WHERE id=?",(self.new['id'],))
        publish_guard.protect_unresolved(server)
        publish_guard.release(server,'Default','xhs',True)
    def attempt(self,**change):
        values=dict(app=server,request=self.newrequest,binding=self.binding,client='client',state=self.state)
        platform_xhs._detach_reviewed_page(**{**values,**change})
    def test_detach_only_verified_pair(self):
        self.fixture()
        for variant in [dict(state={**self.state,k:v}) for k,v in
                [('restored',True),('media',True),('empty',False),('loaded',False),('tab',10),('url','other')]] + [
                dict(client='changed'),dict(binding={**self.binding,'user_id':'other'}),dict(request={})]:
            self.attempt(**variant)
            self.assertEqual(server.manual_pending('Default')['history_id'],self.hist)
        self.attempt()
        self.assertIsNone(server.manual_pending('Default'))
        self.assertEqual(self.service.snapshot(batch_id=self.old['id'])['batches'][0]['steps'][0]['state'],'unknown')
        with server.db_connection() as db:
            self.assertEqual(db.execute("SELECT status FROM publish_history WHERE id=?",(self.hist,)).fetchone()[0],'unknown')
            self.assertEqual(db.execute("SELECT status FROM platform_xhs_receipts WHERE id='pending'").fetchone()[0],'unknown')
            self.assertEqual(db.execute("SELECT COUNT(*) FROM media_claims WHERE owner=?",('batch:'+self.old['id'],)).fetchone()[0],4)
    def test_block_unreviewed_or_new_halts(self):
        self.fixture()
        publish_guard.halt(server,'Default','xhs','unknown')
        self.attempt()
        self.assertIsNotNone(server.manual_pending('Default'))
        publish_guard.release(server,'Default','xhs',True)
        with server.db_connection() as db:db.execute("DELETE FROM publish_halt_reviews WHERE kind='step'")
        self.attempt()
        self.assertIsNotNone(server.manual_pending('Default'))
    def test_block_incomplete_claims(self):
        self.fixture()
        with server.db_connection() as db:db.execute("DELETE FROM media_claims WHERE owner=?",('batch:'+self.old['id'],))
        self.attempt()
        self.assertIsNotNone(server.manual_pending('Default'))
    def test_block_if_manual_or_not_running(self):
        self.fixture()
        with server.db_connection() as db:db.execute("UPDATE distribution_batches SET state='paused' WHERE id=?",(self.new['id'],))
        self.attempt()
        self.assertIsNotNone(server.manual_pending('Default'))

import platform_xhs_tests
class Readback(unittest.TestCase):
    setUp=platform_xhs_tests.XHSDistributionTests.setUp
    prepare=platform_xhs_tests.XHSDistributionTests.prepare
    def test_verified_fields_are_in_transaction_before_click(self):
        import hashlib
        r=self.prepare()
        form={'url':'https://example.org','title':'测试标题','content':'测试正文\n第二行','topics':['话题'],
              'image_count':1,'native_image_refs':['blob:https://example.org/one'],'visibility':'仅自己可见',
              'declaration':'不声明','activities':[],'schedule':'','schedule_on':False}
        def before_click(hist):
            with self.app.db_connection() as db:
                status,prepared=db.execute('SELECT status,prepared FROM platform_xhs_receipts WHERE id=?',(r['receipt'],)).fetchone()
                self.assertEqual(status,'submitting')
                actual=json.loads(prepared)['form_readback']
                self.assertEqual(actual['content'],form['content'])
                self.assertEqual(actual['topics'],form['topics'])
                self.assertNotIn('https',json.dumps(actual))
                self.assertEqual(actual['image_order_sha256'],[hashlib.sha256(form['native_image_refs'][0].encode()).hexdigest()])
            return {'ok':True}
        self.app.click_publish.side_effect=before_click
        with patch('publish_checks.verify',return_value=form):
            result=platform_xhs.submit(self.app,r)
        self.assertEqual(result['status'],'submitted',result)
