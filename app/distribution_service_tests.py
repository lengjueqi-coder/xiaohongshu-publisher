"""Offline test of the scheduled Channels video hand-off. All records are synthetic."""
import contextlib
import copy
import json
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock,patch

from distribution_service import DistributionService
from platform_publishing import Publisher,TZ,file_stats,compare,media_stamp
from platform_bridge import channels_schedule_target


class ChannelsVideoPublication(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root=Path(temp.name)
        class App:
            BROWSER_LOCK=threading.RLock()
            def active_profile_dir(self):return 'studio'
            def bridge_client(self,profile):return 'bridge'
            @contextlib.contextmanager
            def db_connection(self):
                with contextlib.closing(sqlite3.connect(root/'test.sqlite3')) as db,db:yield db
        self.app=App()
        self.pub=Publisher(self.app);self.pub.init()
        self.service=DistributionService(self.app,self.pub)
        self.binding=dict(platform='channels',client_id='bridge',profile_dir='studio',account_id='author-1',account='本人',tab_id=6)
        self.slot='2030-12-28 00:55'
        self.target=int(datetime.fromisoformat(self.slot).replace(tzinfo=TZ).timestamp())
        self.attempt=self.target-8300
        self.now=self.target+600
        self.video=root/'fixture.mp4'
        self.video.write_bytes(b'local-test')
        self.task=dict(platform='channels',media_type='video',files=[str(self.video)],title='清晨',short_title='云海',
            tags=['风景','摄影'],content='山间',publish_mode='scheduled',schedule_time=self.slot,
            visibility='public',declaration='无需标注',collection='不选择合集',activity='不参与活动',location='不显示位置')
        self.old='export/scheduled_0'
        self.new='export/published_1'
        self.caption='山间 #风景 #摄影'
        self.shown='2030年12月28日 00:55'
        self.native=dict(short_title='云海',caption='山间 #风景  #摄影 ',width=1080,height=1920,length=13,
                         visible_type=1,effective_time=None)
        status=self.shown+'\n33\n1\n分享\n评论管理\n删除'
        self.card=dict(id=self.new,created_at=self.target+20,native_status=1,video_total=1,
                       title=self.caption,text=self.caption+'\n'+status,status_text=status,status_source='card',description='',
                       channels_video=self.native)
        self.rows=[self.card]
        self.manager=Mock()
        self.manager.dom.side_effect=lambda action,**kwargs:copy.deepcopy(self.rows)
        self.manager.snapshot.return_value=dict(account_id='author-1',account='本人',errors=[],risky=False,
                                                url='https://channels.weixin.qq.com/platform/post/list')
        self.enterContext(patch.object(self.pub,'page',return_value=self.manager))
        self.enterContext(patch.object(self.pub,'_work_tab',return_value=(self.manager,None,6)))
        self.enterContext(patch('platform_publishing.time.sleep'))
        self.enterContext(patch('platform_publishing.time.time',side_effect=lambda:self.now))
        self.meta=dict(size=(2160,3840),duration=13.57)
        self.enterContext(patch('imageio_ffmpeg.read_frames',side_effect=lambda *a,**kw:(m for m in [self.meta])))
        sha=file_stats([str(self.video)])[0][-1]
        source=dict(hashes=[sha],video_checks={'channels':dict(sha256=sha,cover='')})
        form=dict(media_type='video',fields=dict(self.task,content=self.caption,tags=['#风景','#摄影'],
                  schedule_native=channels_schedule_target(self.slot)),radios=['定时'],video={'src':'blob:fixture','duration':14})
        self.checks=compare(self.task,form,media_stamp(form))
        self.assertTrue(all(c['ok'] for c in self.checks))
        with self.app.db_connection() as db:
            self.pub._save_binding(db,self.binding)
            db.execute("INSERT INTO distribution_batches (id,request_id,profile,state,created_at,updated_at) VALUES ('b','r','studio','submitted',?,?)",(self.attempt,self.attempt))
            db.execute("INSERT INTO distribution_steps VALUES ('b','channels',?,?,'submitted','token','',?)",
                       (json.dumps(self.task),json.dumps(self.binding),self.attempt))
            db.execute("INSERT INTO media_sources VALUES ('b',?,'{}','')",(json.dumps(source),))
            db.execute("INSERT INTO media_claims VALUES ('studio','channels',?,'batch:b')",(sha,))
            db.execute("INSERT INTO platform_receipts VALUES ('token','channels',?,?,?,?,'submitted',?,'')",
                       (json.dumps(self.task),json.dumps(self.binding),json.dumps(self.checks),json.dumps(dict(media_stamp(form),reviewed_video='blob:test')),self.attempt-20))
            db.execute("INSERT INTO platform_attempts VALUES (?,'token',?)",(self.pub.submission_key(self.task,self.binding),self.attempt))
        self.set_previous(dict(status='unknown',work_id=self.old,verified_slot=self.target))

    def set_previous(self,prior):
        with self.app.db_connection() as db:
            db.execute("INSERT OR REPLACE INTO distribution_results VALUES ('b','channels',?)",(json.dumps(prior),))

    def read(self):
        return self.service.reconcile('b','channels')['batches'][0]['steps'][0]

    def unmarked(self):
        with self.app.db_connection() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM published_marks').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT count(*) FROM media_claims').fetchone()[0],1)
        self.manager.click.assert_not_called()

    def request(self):
        step=self.read()
        review=step['result']['video_candidate']
        return dict(id='b',profile_dir='studio',platform='channels',confirmed=True,review_key=review['review_key'],
                    step_updated_at=step['updated_at'],published_work_id=self.new)

    def test_review_then_reread_preserves_both_ids(self):
        request=self.request()
        self.unmarked()
        previous=self.manager.dom.call_count
        step=self.service.confirm_channels_video(request)['batches'][0]['steps'][0]
        self.assertGreaterEqual(self.manager.dom.call_count,previous+2)
        self.assertEqual(step['state'],'published')
        self.assertEqual(step['result']['work_id'],self.old)
        self.assertEqual(step['result']['verified_slot'],self.target)
        self.assertEqual(step['result']['published_work_id'],self.new)
        self.assertTrue(step['result']['publication']['confirmed'])
        self.assertNotIn('video_candidate',step['result'])
        with self.app.db_connection() as db:
            evidence=json.loads(db.execute("SELECT evidence FROM published_marks WHERE batch='b'").fetchone()[0])
            self.assertEqual((evidence['work_id'],evidence['published_work_id']),(self.old,self.new))
        with self.assertRaises(ValueError):self.service.confirm_channels_video(request)
        self.manager.click.assert_not_called()

    def assert_pending(self):
        step=self.read()
        self.assertNotEqual(step['state'],'published')
        self.assertEqual(step['result'].get('work_id'),self.old)
        self.assertNotIn('published_work_id',step['result'])
        self.assertNotIn('video_candidate',step['result'])
        self.unmarked()

    def test_wrong_work_metadata_or_conflicting_list_never_offers_manual_link(self):
        for target,changes in [(self.card,dict(video_total=6)),(self.card,dict(id='bogus')),
                (self.card,dict(native_status=2)),(self.card,dict(title='山间')),
                (self.card,dict(created_at=self.target+60)),(self.card,dict(created_at=self.target-1)),
                (self.native,dict(width=1081)),(self.native,dict(length=14)),(self.native,dict(effective_time=self.target)),
                (self.native,dict(short_title='晚霞')),(self.native,dict(caption='山间 #风景 #北京')),
                (self.native,dict(caption='山间 #摄影 #风景')),(self.native,dict(visible_type=2)),
                (self.native,dict(caption='山间 #风景   #摄影')),(self.native,dict(caption='山间 #风景 #摄影 #其他')),
                (self.native,dict(caption='山间 #风景 #摄影  ')),(self.meta,dict(duration=12.99)),
                (self.meta,dict(size=(2160,3839)))]:
            with self.subTest(changes=changes),patch.dict(target,changes):
                self.assert_pending()
        for issue in ('审核中','处理中','审核未通过','已下架','违规','申诉中','未发表','不可访问',
                      '将于2030年12月28日 00:55发表','2030年12月28日 00:56','仅自己可见'):
            body=self.card['status_text']+'\n'+issue
            with self.subTest(issue=issue),patch.dict(self.card,status_text=body,text=self.caption+'\n'+body):
                self.assert_pending()
        for other in [dict(id='export/other_123'),dict(id=self.new),dict(id=''),
                      dict(id=self.old,created_at=self.attempt,title='另一标题',native_status=0)]:
            self.rows=[dict(self.card,video_total=2),dict(self.card,video_total=2,**other)]
            with self.subTest(other=other):self.assert_pending()

    def test_no_auto_promotion_and_explicit_confirmation_only(self):
        self.assertEqual(self.read()['state'],'submitted')
        self.assertEqual(self.read()['state'],'submitted')
        self.unmarked()
        req=self.request()
        with self.assertRaises(ValueError):
            self.service.resolve(dict(id='b',platform='channels',confirmed=True,state='published'))
        for change in (dict(confirmed=False),dict(confirmed=1),dict(review_key='fake'),
                       dict(published_work_id='export/other_work'),dict(step_updated_at=0),dict(platform='douyin'),
                       dict(video_candidate={'review_key':'fake'}),dict(publication={}),dict(profile_dir='wrong')):
            with self.subTest(change=change),self.assertRaises(ValueError):
                self.service.confirm_channels_video({**req,**change})
        self.unmarked()

    def test_stale_or_changed_official_fields_do_not_apply(self):
        req=self.request()
        with patch.object(self.app,'active_profile_dir',return_value='other'),self.assertRaises(ValueError):
            self.service.confirm_channels_video(req)
        with patch.dict(self.manager.snapshot.return_value,account_id='other'),self.assertRaises(ValueError):
            self.service.confirm_channels_video(req)
        for field,change in ((self.card,dict(id='export/other_id')),(self.card,dict(created_at=self.target+21)),
                (self.native,dict(short_title='other')),(self.native,dict(length=12)),(self.native,dict(visible_type=0))):
            with self.subTest(change=change),patch.dict(field,change),self.assertRaises(ValueError):
                self.service.confirm_channels_video(req)
        self.rows=[]
        with self.assertRaises(ValueError):self.service.confirm_channels_video(req)
        self.unmarked()

    def test_both_samples_must_be_complete_and_stable(self):
        self.rows=[dict(self.card,video_total=2),dict(self.card,video_total=2,id='export/other_id',created_at=self.target-800)]
        counter=0
        def unstable(*args,**kw):
            nonlocal counter
            counter+=1
            rows=copy.deepcopy(self.rows)
            if counter%2==1:rows[-1]['title']='变更'
            return rows
        self.manager.dom.side_effect=unstable
        self.assert_pending()
        self.manager.dom.side_effect=lambda *a,**kw:copy.deepcopy(self.rows)
        req=self.request()
        self.manager.dom.side_effect=unstable
        with self.assertRaises(ValueError):self.service.confirm_channels_video(req)
        self.unmarked()

    def test_empty_original_or_unsupported_proofs_are_not_a_match(self):
        for value in [dict(verified_slot=self.target-60),dict(verified_slot=None),dict(reservation_conflict=True),
                      dict(video_reservation={'work_id':self.old}),dict(published_work_id='export/conflict'),
                      dict(status='rejected')]:
            self.set_previous({**dict(status='unknown',work_id=self.old,verified_slot=self.target),**value})
            with self.subTest(value=value):self.assert_pending()
        with patch.object(self.pub,'read_result',return_value=dict(status='published',work_id=self.old,
                    published_work_id=self.new,publication={'confirmed':True})):
            self.assert_pending()
        with patch.object(self.pub,'read_result',return_value=dict(status='unknown',video_candidate={'review_key':'fake'})):
            self.assert_pending()

    def test_existing_receipt_or_missing_attempt_prevents_link(self):
        req=self.request()
        with self.app.db_connection() as db:
            db.execute("INSERT INTO distribution_results VALUES ('other','channels',?)",(json.dumps({'work_id':self.new}),))
        with self.assertRaises(ValueError):self.service.confirm_channels_video(req)
        self.assert_pending()
        with self.app.db_connection() as db:
            db.execute("DELETE FROM distribution_results WHERE batch_id='other'")
            db.execute("UPDATE platform_attempts SET fingerprint='unrelated'")
        self.assert_pending()
        with self.app.db_connection() as db:
            db.execute("DELETE FROM platform_attempts")
        with self.assertRaises(ValueError):self.read()
        self.unmarked()

    def test_stale_media_claims_or_checks_block_link(self):
        req=self.request()
        with self.app.db_connection() as db:db.execute("UPDATE platform_receipts SET checks='[]'")
        with self.assertRaises(ValueError):self.service.confirm_channels_video(req)
        self.assert_pending()
        with self.app.db_connection() as db:db.execute("UPDATE platform_receipts SET checks=?",(json.dumps(self.checks),))
        self.video.write_bytes(b'changed')
        self.assert_pending()
        self.video.write_bytes(b'local-test')
        with self.app.db_connection() as db:db.execute('DELETE FROM media_claims')
        self.assertNotIn('video_candidate',self.read()['result'])

    def test_scheduled_card_is_retained_across_empty_reads(self):
        self.set_previous({})
        self.now=self.target-300
        status='将于'+self.shown+'发表\n修改并重新发表\n删除'
        self.rows=[dict(self.card,id=self.old,created_at=self.attempt+4,status_text=status,
                   text=self.caption+'\n'+status,channels_video=dict(self.native,effective_time=self.target))]
        step=self.read()
        self.assertEqual(step['state'],'scheduled')
        old=step['result']['video_reservation']
        self.assertEqual(old['effective_time'],self.target)
        self.assertEqual(old['length'],13)
        self.now=self.target+600
        self.rows=[]
        missing=self.read()['result']
        self.assertEqual(missing['video_reservation'],old)
        self.assertEqual(missing['official_text'],self.caption+'\n'+status)
        self.rows=[self.card]
        proof=self.request()
        self.unmarked()
        post=self.service.confirm_channels_video(proof)['batches'][0]['steps'][0]
        self.assertEqual(post['result']['video_reservation'],old)

    def test_claim_or_receipt_changes_before_commit_cannot_mark(self):
        req=self.request()
        original=self.service.set_step
        def late(*a,**kw):
            with self.app.db_connection() as db:
                db.execute("UPDATE platform_receipts SET checks='[]' WHERE id='token'")
            return original(*a,**kw)
        with patch.object(self.service,'set_step',side_effect=late),self.assertRaises(ValueError):
            self.service.confirm_channels_video(req)
        self.unmarked()

    def test_legacy_reservation_text_must_match_if_present(self):
        for text in [self.caption+'\n将于2030年12月28日 00:56发表','山谷\n将于'+self.shown+'发表',self.caption+'\n审核中']:
            with self.subTest(text=text):
                self.set_previous(dict(status='scheduled',work_id=self.old,verified_slot=self.target,official_text=text))
                self.assert_pending()
        self.set_previous(dict(status='scheduled',work_id=self.old,verified_slot=self.target,
                               official_text=self.caption+'\n将于'+self.shown+'发表\n删除'))
        self.assertEqual(self.request()['published_work_id'],self.new)
        self.unmarked()

    def test_no_reuse_of_pending_candidate_id_or_same_account_wrong_profile(self):
        with self.app.db_connection() as db:
            db.execute("INSERT INTO distribution_results VALUES ('other','channels',?)",
                       (json.dumps(dict(video_candidate=dict(published_work_id=self.new))),))
        self.assert_pending()
        with self.app.db_connection() as db:
            db.execute("DELETE FROM distribution_results WHERE batch_id='other'")
            db.execute("UPDATE platform_receipts SET binding=?",(json.dumps(dict(self.binding,client_id='alt-client')),))
        self.assert_pending()

    def test_original_binding_can_recover_after_a_restart_but_never_change_account(self):
        with self.app.db_connection() as db:
            self.pub._save_binding(db,dict(self.binding,tab_id=72))
        self.assertEqual(self.request()['published_work_id'],self.new)
        with self.app.db_connection() as db:
            self.pub._save_binding(db,dict(self.binding,tab_id=73,account_id='new-account'))
        with self.assertRaises(ValueError):self.read()
        self.unmarked()

    def test_review_refuses_mislabeled_or_truncated_lists_on_confirm(self):
        self.rows=[dict(self.card,video_total=2),dict(self.card,video_total=2,id='export/other_work',created_at=self.target-120)]
        req=self.request()
        self.rows[1]['id']='export/other_work_2'
        with self.assertRaises(ValueError):self.service.confirm_channels_video(req)
        self.rows=[self.card]
        with self.assertRaises(ValueError):self.service.confirm_channels_video(req)
        self.unmarked()

    def test_conflicting_new_reservation_is_not_a_legacy_receipt(self):
        self.set_previous({})
        self.now=self.target-300
        status='将于'+self.shown+'发表\n修改并重新发表\n删除'
        self.rows=[dict(self.card,id=self.old,created_at=self.attempt+4,status_text=status,
                   text=self.caption+'\n'+status,channels_video=dict(self.native,effective_time=self.target-60))]
        original=self.read()['result']
        self.assertTrue(original['reservation_conflict'])
        self.now=self.target+600
        self.rows=[self.card]
        self.assert_pending()

    def counts(self,numbers='1110\n3\n0\n3\n9'):
        status=self.shown+'\n'+numbers+'\n置顶\n分享\n评论管理\n修改描述和封面\n可见权限\n删除'
        return dict(self.card,status_text=status,text=self.caption+'\n'+status)

    def test_counts_change_after_review_keeps_original_and_confirmed_card_text(self):
        self.rows=[self.counts()]
        req=self.request()
        self.rows=[self.counts('1112\n4\n1\n5\n11')]
        result=self.service.confirm_channels_video(req)['batches'][0]['steps'][0]['result']
        self.assertEqual(result['status'],'published')
        self.assertEqual(result['work_id'],self.old)
        self.assertEqual(result['published_work_id'],self.new)
        self.assertEqual(result['publication']['official_text'],self.counts()['text'])
        self.assertEqual(result['publication']['confirmed_official_text'],self.rows[0]['text'])
        self.assertNotIn('1112',result['publication']['official_text'])

    def test_live_changes_within_each_pair_do_not_modify_raw_rows(self):
        counter=0
        def read(*args,**kwargs):
            nonlocal counter
            counter+=1
            return [self.counts(str(1110+counter)+'\n3\n0\n3\n9')]
        self.manager.dom.side_effect=read
        req=self.request()
        first=counter
        result=self.service.confirm_channels_video(req)['batches'][0]['steps'][0]['result']
        self.assertGreater(counter,first)
        self.assertEqual(result['publication']['official_text'],self.counts(str(1110+first)+'\n3\n0\n3\n9')['text'])
        self.assertEqual(result['publication']['confirmed_official_text'],self.counts(str(1110+counter)+'\n3\n0\n3\n9')['text'])

    def test_only_exact_integer_lines_can_differ(self):
        self.rows=[self.counts()]
        req=self.request()
        for block in ('1112\n3\n0\n3','1112\n3\n0\n3\n9\n10','1112\n3\n审核中\n3\n9',
                      '-1\n3\n0\n3\n9','1.2\n3\n0\n3\n9','1112次\n3\n0\n3\n9',
                      '1112 \n3\n0\n3\n9','１１２０\n3\n0\n3\n9'):
            self.rows=[self.counts(block)]
            with self.subTest(block=block),self.assertRaises(ValueError):
                self.service.confirm_channels_video(req)
        for old,new in [('置顶','取消置顶'),('删除','删除\n举报'),('00:55','00:54'),('分享','审核中\n分享')]:
            row=self.counts('1112\n3\n0\n3\n9')
            self.rows=[dict(row,text=row['text'].replace(old,new),status_text=row['status_text'].replace(old,new))]
            with self.subTest(old=old),self.assertRaises(ValueError):self.service.confirm_channels_video(req)
        self.unmarked()

    def test_unrelated_card_and_list_order_are_still_compared_exactly(self):
        first=dict(self.counts(),video_total=2)
        other=dict(self.counts(),id='export/other_work',video_total=2,created_at=self.target-120)
        self.rows=[first,other]
        req=self.request()
        self.rows=[other,first]
        with self.assertRaises(ValueError):self.service.confirm_channels_video(req)
        self.rows=[first,dict(other,text=other['text'].replace('1110','1112'),
                              status_text=other['status_text'].replace('1110','1112'))]
        with self.assertRaises(ValueError):self.service.confirm_channels_video(req)
        self.unmarked()

    def test_numeric_caption_is_never_a_counter_and_inputs_are_retained(self):
        import receipt_policy as receipts
        original='1110\n3\n0\n3\n9'
        task=dict(self.task,content=original)
        def sample(counts,body=original):
            row=self.counts(counts)
            title=body+' #风景 #摄影'
            return [dict(row,title=title,text=title+'\n'+row['status_text'],
                         channels_video=dict(self.native,caption=title))]
        first=sample(original)
        second=sample('1112\n3\n0\n3\n9')
        untouched=copy.deepcopy([first,second])
        def pair(rows):
            return receipts.video_read_pair(first,rows,task,self.attempt,self.now,self.old,self.target)
        card,compared=pair(second)
        self.assertEqual(card['official_text'],second[0]['text'])
        self.assertTrue(compared[0]['text'][0].startswith(original+' #风景 #摄影\n'))
        self.assertEqual([first,second],untouched)
        self.assertIsNone(pair(sample(original,'1112\n3\n0\n3\n9')))
        for index in range(5):
            values=original.splitlines()
            values[index]='22'
            self.assertIsNotNone(pair(sample('\n'.join(values))))
        for key in ('status_text','text'):
            changed=copy.deepcopy(second)
            changed[0][key]=first[0][key]
            self.assertIsNone(pair(changed))

    def test_counters_do_not_hide_another_native_change(self):
        self.rows=[self.counts()]
        req=self.request()
        updated=self.counts('1112\n3\n0\n3\n9')
        for change in (dict(id='export/other_work'),dict(native_status=2),dict(created_at=self.target+21),
                       dict(channels_video=dict(self.native,short_title='新的')),dict(video_total=9)):
            self.rows=[dict(updated,**change)]
            with self.subTest(change=change),self.assertRaises(ValueError):
                self.service.confirm_channels_video(req)
        self.unmarked()
