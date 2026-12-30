"""同日补排不能改动原平台预约，不能触碰未决回执。"""
import contextlib,json,sqlite3,threading,unittest
from datetime import datetime
from unittest.mock import Mock,patch
from types import SimpleNamespace
import distribution_plans as plans
from distribution_service import DistributionService

class Clock(datetime):
    @classmethod
    def now(cls,tz=None):return cls(2026,12,26,5,tzinfo=tz)
class Rebooking(unittest.TestCase):
    def setUp(self):
        self.db=sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        @contextlib.contextmanager
        def conn():
            with self.db:yield self.db
        self.service=DistributionService(SimpleNamespace(db_connection=conn,active_profile_dir=lambda:'P'),Mock())
        self.enterContext(patch('distribution_service.datetime',Clock))
        self.enterContext(patch('distribution_plans.datetime',Clock))
        self.db.execute("""INSERT INTO distribution_batches(id,request_id,profile,state,created_at,updated_at,plan_id,plan_day)
             VALUES ('b','test','P','attention',1,1,'daily','2026-12-26')""")
        self.db.execute("INSERT INTO distribution_slots VALUES ('P','2026-12-26 04:00','b')")
        self.db.execute('CREATE TABLE platform_xhs_receipts (id TEXT PRIMARY KEY,status TEXT)')
        self.db.execute("INSERT INTO platform_xhs_receipts VALUES ('abc','not_received')")
        for p in ('douyin','channels','xhs'):
            d=dict(title='标题',publish_mode='scheduled',schedule_time='2026-12-26 04:00')
            if p=='xhs':d={'payload':d}
            self.db.execute("INSERT INTO distribution_steps VALUES ('b',?,?,'{}',?,?,'',1)",
                (p,json.dumps(d),'scheduled' if p=='channels' else 'failed',{'channels':'s','douyin':'','xhs':'abc'}[p]))
        self.db.commit()
        self.req=dict(id='b',updated_at=1,platforms=['xhs','douyin'],slot='2026-12-26 08:00',confirmed=True)
    def test_rebook_preserves_existing_and_waits_for_approval(self):
        b=self.service.rebook(self.req)['batches'][0]
        self.assertEqual(b['state'],'attention')
        st={s['platform']:s for s in b['steps']}
        self.assertEqual(st['channels']['payload']['schedule_time'],'2026-12-26 04:00')
        self.assertEqual(st['channels']['receipt'],'s')
        self.assertEqual(st['xhs']['payload']['payload']['schedule_time'],self.req['slot'])
        self.assertEqual(st['douyin']['payload']['schedule_time'],self.req['slot'])
        self.assertEqual(st['douyin']['state'],'failed')
        self.assertFalse(self.service._confirmed_schedule_expired(b))
        self.assertTrue(plans._daily_available(self.db,'P','daily',2,'2026-12-26','2026-12-26 09:00'))
        self.assertFalse(plans._daily_available(self.db,'P','daily',1,'2026-12-26','2026-12-26 09:00'))
        with self.assertRaises(ValueError):self.service.rebook(self.req)
    def test_unconfirmed_and_wrong_scope(self):
        for diff in [dict(confirmed=False),dict(updated_at=2),dict(platforms=['xhs']),dict(slot='2026-12-26 06:59'),dict(slot='2026-12-27 08:00')]:
            with self.assertRaises(ValueError):self.service.rebook({**self.req,**diff})
    def test_unknown_or_receipt_blocks_both(self):
        for state in ['unknown','submitting','submitted','reviewing','scheduled','published']:
            self.db.execute("UPDATE distribution_steps SET state=? WHERE platform='xhs'",(state,))
            self.db.commit()
            with self.assertRaises(ValueError):self.service.rebook(self.req)
    def test_unconfirmed_receipt_rolls_back(self):
        self.db.execute("UPDATE platform_xhs_receipts SET status='unknown'")
        self.db.commit()
        with self.assertRaises(ValueError):self.service.rebook(self.req)
        self.assertEqual(self.db.execute('select count(*) from distribution_rebookings').fetchone()[0],0)
        self.assertIn('04:00',self.db.execute("select payload from distribution_steps where platform='douyin'").fetchone()[0])

    def _submitted_channels(self):
        # 回查暂时找不到原作品时，仍保留上次核实的作品号和预约分钟。
        slot=int(datetime(2026,12,26,4,tzinfo=plans.TZ).timestamp())
        result=dict(status='unknown',work_id='wx-123',verified_slot=slot)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS platform_receipts (id TEXT PRIMARY KEY,platform TEXT,status TEXT);
            INSERT OR REPLACE INTO platform_receipts VALUES ('s','channels','submitted'),('d','douyin','not_received');
            UPDATE platform_xhs_receipts SET status='not_received' WHERE id='abc';
            UPDATE distribution_steps SET state='submitted',receipt='s' WHERE platform='channels';
            UPDATE distribution_steps SET receipt='d' WHERE platform='douyin';
            UPDATE distribution_steps SET receipt='abc' WHERE platform='xhs';
            DELETE FROM distribution_results;
        """)
        self.db.execute("INSERT INTO distribution_results VALUES ('b','channels',?)",(json.dumps(result),))
        self.db.commit()

    def test_rebook_two_failed_platforms_preserves_submitted_channels(self):
        self._submitted_channels()
        original=self.service.snapshot(batch_id='b')['batches'][0]
        self.assertTrue(original['can_rebook'])
        channels=next(s for s in original['steps'] if s['platform']=='channels')
        with self.assertRaises(ValueError):
            self.service.rebook({**self.req,'platforms':['xhs','douyin','channels']})
        b=self.service.rebook(self.req)['batches'][0]
        self.assertEqual(b['state'],'attention')
        steps={s['platform']:s for s in b['steps']}
        self.assertEqual(steps['channels'],channels)
        self.assertEqual(steps['xhs']['payload']['payload']['schedule_time'],self.req['slot'])
        self.assertEqual(steps['douyin']['payload']['schedule_time'],self.req['slot'])
        for platform in self.req['platforms']:
            self.assertEqual(steps[platform]['state'],'failed')
        self.assertFalse(self.service._confirmed_schedule_expired(b))
        self.assertEqual([r[0] for r in self.db.execute("SELECT slot FROM distribution_slots ORDER BY slot")],
                         ['2026-12-26 04:00',self.req['slot']])
        self.assertEqual([tuple(r) for r in self.db.execute(
            "SELECT platform,old_receipt FROM distribution_rebookings ORDER BY platform")],
            [('douyin','d'),('xhs','abc')])
        self.assertEqual(self.db.execute("SELECT status FROM platform_receipts WHERE id='s'").fetchone()[0],'submitted')
        self.service.publisher.submit.assert_not_called()

    def test_rebook_requires_evidence_for_submitted_channels_and_both_failures(self):
        for change in [
            "UPDATE distribution_steps SET state='unknown' WHERE platform='channels'",
            "UPDATE distribution_steps SET receipt='' WHERE platform='channels'",
            "DELETE FROM platform_receipts WHERE id='s'",
            "UPDATE platform_receipts SET platform='douyin' WHERE id='s'",
            "UPDATE platform_receipts SET status='unknown' WHERE id='s'",
            "DELETE FROM distribution_results",
            "UPDATE distribution_results SET result=json_remove(result,'$.work_id')",
            "UPDATE distribution_results SET result=json_remove(result,'$.verified_slot')",
            "UPDATE distribution_results SET result=json_set(result,'$.verified_slot',json_extract(result,'$.verified_slot')+60)",
            "UPDATE distribution_steps SET receipt='' WHERE platform='douyin'",
            "UPDATE distribution_steps SET receipt='' WHERE platform='xhs'",
            "UPDATE platform_receipts SET platform='channels' WHERE id='d'",
            "UPDATE platform_receipts SET status='submitted' WHERE id='d'",
            "UPDATE platform_xhs_receipts SET status='unknown'",
            """INSERT INTO distribution_results VALUES ('b','xhs','{"work_id":"note-1"}')""",
        ]:
            with self.subTest(change=change):
                self._submitted_channels()
                self.db.execute(change)
                self.db.commit()
                b=self.service.snapshot(batch_id='b')['batches'][0]
                self.assertFalse(b['can_rebook'])
                before=list(self.db.iterdump())
                with self.assertRaises(ValueError):self.service.rebook(self.req)
                self.assertEqual(list(self.db.iterdump()),before)
