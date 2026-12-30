"""Regression coverage for irreversible publish boundaries and durable recovery."""
import contextlib,hashlib,json,sqlite3,tempfile,threading,unittest,time
from pathlib import Path
from unittest.mock import Mock,patch
import imagefx
import platform_publishing_tests as publishing_fixtures
import publish_guard
from distribution_service import DistributionService,GROUP_GAP
from distribution_plans import DailyPlans,init_tables
import vision_service
from server import COPY_STYLES

class PublisherRegressions(unittest.TestCase):
    setUp=publishing_fixtures.PlatformPublishingTests.setUp
    publisher=publishing_fixtures.PlatformPublishingTests.publisher
    def test_file_replaced_after_verify_never_clicks(self):
        pub=self.publisher()
        with patch('platform_publishing.Page') as P:
            p=P.return_value;p.tab_id=1;p.snapshot.return_value=self.snapshot
            receipt=pub.verify(self.payload);self.file.write_bytes(b'replaced after review')
            with self.assertRaisesRegex(ValueError,'素材在核对后'):pub.submit(receipt)
            p.click.assert_not_called()

    def test_empty_identity_fails_closed(self):
        pub=self.publisher()
        with pub.app.db_connection() as db:db.execute('UPDATE platform_bindings SET binding=?',(json.dumps({'platform':'douyin','client_id':'client','tab_id':1,'account':''}),))
        with patch('platform_publishing.Page') as P:
            P.return_value.snapshot.return_value=self.snapshot
            with self.assertRaisesRegex(ValueError,'身份未核实'):pub.page('douyin')

    def test_ignored_field_cannot_bypass_dedupe(self):
        pub=self.publisher();binding=pub.binding('douyin')
        self.assertEqual(pub.submission_key(self.payload,binding),pub.submission_key({**self.payload,'short_title':'unused'},binding))

    def test_same_bytes_in_other_task_folder_have_same_submission_key(self):
        pub=self.publisher();binding=pub.binding('douyin')
        other=self.file.parent/'renamed.jpg';other.write_bytes(self.file.read_bytes())
        self.assertEqual(pub.submission_key(self.payload,binding),pub.submission_key({**self.payload,'files':[str(other)]},binding))

class DurableBatches(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.db=self.root/'test.db';self.image=self.root/'one.jpg';self.image.write_bytes(b'original')
        outer=self
        class App:
            APP_ROOT=outer.root;BROWSER_LOCK=threading.RLock();PublishError=RuntimeError
            freeze_payload=staticmethod(imagefx.hosted_freeze)
            @contextlib.contextmanager
            def db_connection(self):
                db=sqlite3.connect(outer.db)
                try:yield db;db.commit()
                finally:db.close()
            def active_profile_dir(self):return 'profile'
        self.app=App();self.pub=Mock();self.pub.binding.return_value={'platform':'douyin','account_id':'123','account':'test','client_id':'client','tab_id':1}
        self.service=DistributionService(self.app,self.pub)
        self.payload={'platform':'douyin','media_type':'image','title':'测试','content':'内容','files':[str(self.image)],'tags':[],'declaration':'无需添加自主声明','visibility':'public'}
    def create(self,id='id',paused=True):return self.service.create({'request_id':id,'targets':{'douyin':dict(self.payload)},'paused':paused})['batches'][0]
    def test_confirmation_freezes_material_and_replayed_request_creates_no_duplicate(self):
        first=self.create();self.image.write_bytes(b'changed by editor')
        second=self.create()
        self.assertEqual(first['id'],second['id']);frozen=Path(first['steps'][0]['payload']['files'][0]);self.assertEqual(frozen.read_bytes(),b'original')

    def test_confirmation_freezes_independent_cover(self):
        video=self.root/'clip.mp4';video.write_bytes(b'video')
        cover=self.root/'clip-cover.jpg';cover.write_bytes(b'cover')
        payload={**self.payload,'media_type':'video','files':[str(video)],'cover':str(cover)}
        batch=self.service.create({'request_id':'cover','targets':{'douyin':dict(payload)},'paused':True})['batches'][0]
        step=batch['steps'][0]['payload']
        frozen=Path(step['cover'])
        self.assertNotEqual(frozen,cover)
        self.assertEqual(frozen.read_bytes(),b'cover')
        self.assertTrue(frozen.is_file())

    def test_sync_preserves_reviewed_files_through_directory_alias(self):
        import server
        from PIL import Image
        alias=self.root/'alias'
        stage=self.root/'staging'
        stage.mkdir()
        alias.symlink_to(stage,target_is_directory=True)
        self.app.APP_ROOT=alias
        self.app.require_active_profile=lambda draft:'profile'
        self.app.account_identity=lambda profile:{'user_id':'xhs-one'}
        self.app.validate_note_image_count=server.validate_note_image_count
        self.app.freeze_payload=server.freeze_payload
        Image.new('RGB',(8,8),'white').save(self.image)
        draft={'images':[str(self.image)],'title':'标题','content':'正文','tags':[]}
        with patch.object(server,'account_setting',side_effect=lambda key,default=None,profile_dir=None:default):
            result=self.service.create({'request_id':'aliased','sync_from':'xhs','prepare_only':True,
                'targets':{'xhs':{'media_type':'image','payload':draft},'douyin':self.payload}})
        xhs,dy=result['batches'][0]['steps']
        frozen=xhs['payload']['payload']
        server.verify_frozen_images(frozen)
        self.assertEqual(frozen['images'],dy['payload']['files'])
        self.assertEqual(list((alias/'data'/'distribution'/xhs['batch_id']).glob('*.jpg')),[])
    def test_groups_are_paced_like_a_person(self):
        item=self.create(paused=False);self.pub.prepare.return_value={'verified':True,'receipt':'token'}
        self.pub.submit.return_value={'status':'submitted','message':'ok'}
        self.assertEqual(self.service.next_group_in(),0)
        self.service.execute(item['id'])
        self.assertGreaterEqual(self.service.next_group_in(),GROUP_GAP[0]-60)
        self.assertGreaterEqual(GROUP_GAP[0],480)
        restarted=DistributionService(self.app,self.pub)
        self.assertAlmostEqual(restarted.next_group_in(),self.service.next_group_in(),delta=1)

    def test_a_platform_that_refused_to_submit_is_not_reported_as_submitted(self):
        item=self.create(paused=False)
        self.pub.prepare.return_value={'verified':True,'receipt':'token'}
        self.pub.submit.return_value={'status':'failed','message':'小红书要求扫码验证，已停发：官方要求安全验证'}
        self.service.execute(item['id'])
        row=self.service.snapshot(batch_id=item['id'])['batches'][0]
        self.assertEqual(row['state'],'attention')
        self.assertIn('未提交平台',row['message'])
        self.assertEqual(row['steps'][0]['state'],'failed')

    def test_human_pause_waits_only_in_a_real_run(self):
        with patch.object(self.service,'stop') as stop:
            self.service._human_pause(3,6)
            stop.wait.assert_not_called()
            self.app.db_get_setting=lambda key,default=None:False
            self.service._human_pause(3,6)
            self.assertTrue(3<=stop.wait.call_args.args[0]<=6)
            self.app.db_get_setting=lambda key,default=None:True
            stop.wait.reset_mock()
            self.service._human_pause(3,6)
            stop.wait.assert_not_called()

    def test_worker_waits_for_the_gap_before_the_next_group(self):
        item=self.create(paused=False)
        self.service.next_group_at=time.monotonic()+GROUP_GAP[1]
        self.service.start()
        self.addCleanup(self.service.stop.set)
        deadline=time.monotonic()+2
        while time.monotonic()<deadline and not self.service.thread.is_alive():time.sleep(.01)
        time.sleep(.1)
        self.pub.prepare.assert_not_called()
        self.assertEqual(self.service.snapshot(batch_id=item['id'])['batches'][0]['state'],'queued')
        self.assertGreater(self.service.next_group_in(),GROUP_GAP[0])

    def test_restart_does_not_repeat_inflight_click(self):
        item=self.create(paused=False);self.service.set_step(item['id'],'douyin','submitting')
        restarted=DistributionService(self.app,self.pub)
        self.assertEqual(restarted.snapshot(batch_id=item['id'])['batches'][0]['steps'][0]['state'],'unknown')
        with self.assertRaisesRegex(ValueError,'先核对'):restarted.resume(item['id'])
        self.pub.submit.assert_not_called()
    def test_definite_preclick_rejection_is_retryable(self):
        item=self.create(paused=False);self.pub.prepare.return_value={'verified':True,'receipt':'token'};self.pub.submit.side_effect=ValueError('expired before click')
        self.service.execute(item['id']);result=self.service.snapshot(batch_id=item['id'])['batches'][0]
        self.assertEqual(result['steps'][0]['state'],'failed');self.service.resume(item['id'])
        self.assertEqual(self.service.snapshot(batch_id=item['id'])['batches'][0]['state'],'queued')
    def test_postclick_unknown_prevents_second_execution(self):
        item=self.create(paused=False);self.pub.prepare.return_value={'verified':True,'receipt':'token'};self.pub.submit.return_value={'status':'unknown','message':'connection after click'}
        self.service.execute(item['id']);self.service.execute(item['id']);self.assertEqual(self.pub.submit.call_count,1)
    def test_changed_account_rejected_before_prepare(self):
        item=self.create(paused=False);self.pub.binding.return_value={'account_id':'different'};self.service.execute(item['id']);self.pub.prepare.assert_not_called();self.pub.submit.assert_not_called()

    def test_account_changed_since_confirmation_never_creates_batch(self):
        with self.assertRaisesRegex(ValueError,'账号已切换'):
            self.service.create({'request_id':'review','targets':{'douyin':self.payload},'expected_accounts':{'douyin':'old'}})
        self.assertEqual(self.service.snapshot()['batches'],[])

    def test_retry_of_failed_prefill_waits_for_publication_confirmation(self):
        batch=self.service.create({'request_id':'review','targets':{'douyin':self.payload},'prepare_only':True})['batches'][0]['id']
        self.pub.prepare.side_effect=[ValueError('page loading'),{'verified':True,'receipt':'review'},{'verified':True,'receipt':'submit'}]
        self.service.execute(batch)
        self.service.resume(batch)
        self.service.execute(batch)
        self.assertEqual(self.service.snapshot(batch_id=batch)['batches'][0]['state'],'paused')
        self.pub.submit.assert_not_called()
        self.service.resume(batch)
        self.pub.submit.return_value={'status':'submitted','message':'received'}
        self.service.execute(batch)
        self.pub.submit.assert_called_once_with({'receipt':'submit'})

    def test_continue_remaining_skips_unknown_platform(self):
        item=self.create(paused=False);self.service.set_step(item['id'],'douyin','unknown');self.service.set_batch(item['id'],'attention')
        self.service.resume(item['id'],remaining_only=True);self.service.execute(item['id'])
        self.pub.prepare.assert_not_called();self.pub.submit.assert_not_called()
        self.assertEqual(self.service.snapshot(batch_id=item['id'])['batches'][0]['state'],'attention')

    def test_oversized_image_is_compressed_for_channels(self):
        import os
        from PIL import Image
        big=self.root/'big.jpg'
        Image.frombytes('RGB',(4800,3600),os.urandom(4800*3600*3)).save(big,'JPEG',quality=98)
        self.assertGreater(big.stat().st_size,20*1024**2)
        item=self.service.create({'request_id':'big','targets':{'douyin':{**self.payload,'files':[str(big)]}},'paused':True})['batches'][0]
        frozen=Path(item['steps'][0]['payload']['files'][0])
        self.assertLessEqual(frozen.stat().st_size,20*1024**2)
        self.assertTrue(frozen.is_file())

    def test_retry_recompresses_the_frozen_image_for_the_platform_limit(self):
        import os
        from PIL import Image
        Image.frombytes('RGB',(4800,3600),os.urandom(4800*3600*3)).save(self.image,'JPEG',quality=98)
        # 旧上限下制作的成品仍与清单一致，重试时才按新上限压缩。
        with patch('distribution_service.IMAGE_LIMIT',50*1024**2):
            item=self.create(paused=False)
        frozen=Path(item['steps'][0]['payload']['files'][0])
        self.assertGreater(frozen.stat().st_size,20*1024**2)
        self.service.check_render(item,'douyin')
        self.service.set_step(item['id'],'douyin','failed');self.service.set_batch(item['id'],'attention')
        self.service.resume(item['id'],platforms=['douyin'])
        retried=self.service.snapshot(batch_id=item['id'])['batches'][0]
        self.service.check_render(retried,'douyin')
        step=retried['steps'][0]
        self.assertEqual(step['state'],'queued')
        self.assertLessEqual(Path(step['payload']['files'][0]).stat().st_size,20*1024**2)
        self.assertGreater(self.image.stat().st_size,20*1024**2)

    def test_retry_updates_render_digest_after_lowering_the_platform_limit(self):
        import os
        from PIL import Image
        import distribution_service
        big=self.root/'big2.jpg'
        Image.frombytes('RGB',(4800,3600),os.urandom(4800*3600*3)).save(big,'JPEG',quality=98)
        item=self.service.create({'request_id':'limit','targets':{'douyin':{**self.payload,'files':[str(big)]}},'paused':True})['batches'][0]
        frozen=Path(item['steps'][0]['payload']['files'][0])
        self.assertLessEqual(frozen.stat().st_size,20*1024**2)
        self.service.set_step(item['id'],'douyin','failed');self.service.set_batch(item['id'],'attention')
        # 平台上限下调后重试：同一张图先压到新的上限以内，加工记录跟着更新，仍然只有这一份成品。
        lowered=frozen.stat().st_size//2
        real=distribution_service.fit_image
        with patch.object(distribution_service,'fit_image',side_effect=lambda path,limit=lowered:real(path,lowered)):
            self.service.resume(item['id'],platforms=['douyin'])
        snapshot=self.service.snapshot(batch_id=item['id'])['batches'][0]
        step=snapshot['steps'][0]
        self.assertLessEqual(Path(step['payload']['files'][0]).stat().st_size,lowered)
        self.assertEqual(snapshot['render']['outputs'][0]['sha256'],hashlib.sha256(Path(step['payload']['files'][0]).read_bytes()).hexdigest())

    def test_frozen_image_replaced_by_another_picture_blocks_retry(self):
        # 03 返修：直接复制的成品同样按摘要核对。被换成别的图片后不能带着它补发，也不会被当成“大图”重新压缩。
        import os
        from PIL import Image
        item=self.create(paused=False)
        big=self.root/'big3.jpg'
        Image.frombytes('RGB',(4800,3600),os.urandom(4800*3600*3)).save(big,'JPEG',quality=98)
        frozen=Path(item['steps'][0]['payload']['files'][0])
        frozen.write_bytes(big.read_bytes())
        self.service.set_step(item['id'],'douyin','failed');self.service.set_batch(item['id'],'attention')
        with self.assertRaisesRegex(ValueError,'与加工记录不一致'):
            self.service.resume(item['id'],platforms=['douyin'])
        self.service.set_batch(item['id'],'queued')
        self.service.execute(item['id'])
        self.assertEqual(self.service.snapshot(batch_id=item['id'])['batches'][0]['steps'][0]['state'],'failed')
        self.pub.prepare.assert_not_called()

    def test_retry_rejects_replaced_frozen_image_before_recompression(self):
        item=self.create(paused=False)
        frozen=Path(item['steps'][0]['payload']['files'][0])
        frozen.write_bytes(b'replaced after review')
        self.service.set_step(item['id'],'douyin','failed')
        self.service.set_batch(item['id'],'attention')
        with patch('distribution_service.fit_image') as fit:
            with self.assertRaisesRegex(ValueError,'与加工记录不一致'):
                self.service.resume(item['id'],platforms=['douyin'])
            fit.assert_not_called()
        unchanged=self.service.snapshot(batch_id=item['id'])['batches'][0]
        self.assertEqual(unchanged['state'],'attention')
        self.assertEqual(unchanged['render'],item['render'])
        self.pub.submit.assert_not_called()

    def test_retry_only_the_platform_that_failed(self):
        item=self.create(paused=False)
        self.service.set_step(item['id'],'douyin','failed')
        self.service.set_batch(item['id'],'attention')
        with self.assertRaisesRegex(ValueError,'没有这些平台'):
            self.service.resume(item['id'],platforms=['xhs'])
        self.service.resume(item['id'],platforms=['douyin'])
        states={s['platform']:s['state'] for s in self.service.snapshot(batch_id=item['id'])['batches'][0]['steps']}
        self.assertEqual(states['douyin'],'queued')

    def test_retry_never_resends_a_platform_that_already_published(self):
        item=self.create(paused=False)
        self.service.set_step(item['id'],'douyin','published')
        self.service.set_batch(item['id'],'attention')
        with self.assertRaisesRegex(ValueError,'不会重发'):
            self.service.resume(item['id'],platforms=['douyin'])
        self.assertEqual(self.service.snapshot(batch_id=item['id'])['batches'][0]['steps'][0]['state'],'published')

    def test_manual_batch_approval_only_touches_checked_drafts(self):
        second_file=self.root/'two.jpg';second_file.write_bytes(b'second original')
        kept=self.service.create({'request_id':'manual-batch:keep','targets':{'douyin':dict(self.payload)},'paused':True})['batches'][0]
        other=self.service.create({'request_id':'manual-batch:other','targets':{'douyin':{**self.payload,'files':[str(second_file)]}},'paused':True})['batches'][0]
        result=self.service.approve_many('profile',[kept['id']])
        self.assertEqual(result['approved'],1)
        self.assertEqual(self.service.snapshot(batch_id=kept['id'])['batches'][0]['state'],'queued')
        self.assertEqual(self.service.snapshot(batch_id=other['id'])['batches'][0]['state'],'paused')
        with self.assertRaisesRegex(ValueError,'不存在'):
            self.service.approve_many('profile',[other['id'],'missing-id'])
        self.assertEqual(self.service.snapshot(batch_id=other['id'])['batches'][0]['state'],'paused')

    def test_approval_rejects_non_batch_tasks_and_keeps_them_paused(self):
        draft=self.service.create({'request_id':'preview:x','targets':{'douyin':dict(self.payload)},'paused':True})['batches'][0]
        with self.assertRaisesRegex(ValueError,'手动批量'):
            self.service.approve_many('profile',[draft['id']])
        self.assertEqual(self.service.snapshot(batch_id=draft['id'])['batches'][0]['state'],'paused')
        self.pub.prepare.assert_not_called()

    def test_same_source_bytes_cannot_be_claimed_by_two_batches_and_cancel_releases(self):
        first=self.create(id='one')
        with self.assertRaisesRegex(ValueError,'已使用或已预留'):
            self.service.create({'request_id':'two','targets':{'douyin':dict(self.payload)},'paused':True})
        self.assertEqual(len(self.service.snapshot('profile')['batches']),1)
        self.service.cancel(first['id'])
        again=self.create(id='three')
        self.assertEqual(again['state'],'paused')

    def test_cancel_releases_reserved_schedule_slot(self):
        with self.app.db_connection() as db:
            db.execute('CREATE TABLE IF NOT EXISTS distribution_slots (profile TEXT NOT NULL,slot TEXT NOT NULL,batch_id TEXT NOT NULL,PRIMARY KEY(profile,slot))')
            db.execute('CREATE TABLE IF NOT EXISTS distribution_materials (profile TEXT, fingerprint TEXT, folder TEXT, batch_id TEXT, PRIMARY KEY(profile,fingerprint))')
            db.execute('CREATE TABLE IF NOT EXISTS distribution_assets (profile TEXT, sha256 TEXT, batch_id TEXT)')
        group={'fingerprint':'fp-1','folder':str(self.root),'hashes':[hashlib.sha256(self.image.read_bytes()).hexdigest()],'slot':'2026-12-20 10:00'}
        batch=self.service.create({'request_id':'slot','targets':{'douyin':dict(self.payload)},'paused':True},
                                   reservation=group)['batches'][0]
        with self.app.db_connection() as db:
            self.assertEqual(db.execute('SELECT slot FROM distribution_slots').fetchall(),[('2026-12-20 10:00',)])
        self.service.cancel(batch['id'])
        with self.app.db_connection() as db:
            self.assertEqual(db.execute('SELECT slot FROM distribution_slots').fetchall(),[])

    def test_result_check_never_pulls_a_queued_batch_back(self):
        item=self.create(paused=False);self.pub.prepare.return_value={'verified':True,'receipt':'token'}
        self.service.set_step(item['id'],'douyin','submitted')
        with self.app.db_connection() as db:db.execute("UPDATE distribution_batches SET state='queued' WHERE id=?",(item['id'],))
        self.service.aggregate(item['id'])
        self.assertEqual(self.service.snapshot(batch_id=item['id'])['batches'][0]['state'],'queued')

    def test_cross_platform_claim_is_per_platform(self):
        self.app.require_active_profile=lambda draft:'profile'
        self.app.account_identity=lambda profile:{'user_id':'xhs-one'}
        self.app.validate_note_image_count=lambda images,require_one=False:None
        self.app.freeze_payload=lambda payload,task_dir=None:dict(payload)
        self.service.create({'request_id':'xhs-only','targets':{'xhs':{'media_type':'image','payload':{'images':[str(self.image)],'title':'标题','content':'正文','tags':[]}}},'paused':True})
        # Already occupied for 小红书, still available for 抖音.
        second=self.service.create({'request_id':'douyin-only','targets':{'douyin':dict(self.payload)},'paused':True})['batches'][0]
        self.assertEqual(second['state'],'paused')
        with self.assertRaisesRegex(ValueError,'抖音 已使用或已预留'):
            self.service.create({'request_id':'douyin-twice','targets':{'douyin':dict(self.payload)},'paused':True})

    def test_sync_with_reservation_compares_original_bytes(self):
        import hashlib,server
        with self.app.db_connection() as db:init_tables(db)
        from PIL import Image
        self.app.require_active_profile=lambda draft:'profile'
        self.app.account_identity=lambda profile:{'user_id':'xhs-one'}
        self.app.validate_note_image_count=server.validate_note_image_count
        self.app.freeze_payload=server.freeze_payload
        Image.new('RGB',(8,8),'white').save(self.image)
        original=hashlib.sha256(self.image.read_bytes()).hexdigest()
        draft={'images':[str(self.image)],'title':'标题','content':'正文','tags':[]}
        with patch.object(server,'account_setting',side_effect=lambda key,default=None,profile_dir=None:default):
            result=self.service.create({'request_id':'reserved','sync_from':'xhs',
                'targets':{'xhs':{'media_type':'image','payload':draft},'douyin':{**self.payload,'files':[str(self.image)]}}},
                reservation={'hashes':[original],'fingerprint':'fp','folder':str(self.image.parent),'slot':None})
        self.assertEqual(len(result['batches'][0]['steps']),2)
        with self.app.db_connection() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM media_claims').fetchone()[0],2)

    def test_official_reconciliation_retains_work_id_and_completes_batch(self):
        item=self.create();self.service.set_step(item['id'],'douyin','submitted',receipt='attempt')
        with self.app.db_connection() as db:
            db.execute('CREATE TABLE platform_attempts (receipt TEXT, created_at REAL)')
        with self.assertRaisesRegex(ValueError,'实际提交时间'):
            self.service.reconcile(item['id'],'douyin')
        with self.app.db_connection() as db:
            db.execute('INSERT INTO platform_attempts VALUES (?,?)',('attempt',123456))
        self.pub.read_result.return_value={'status':'published','message':'official match','work_id':'actual-work-id'}
        r=self.service.reconcile(item['id'],'douyin')['batches'][0]
        self.assertEqual(r['state'],'published');self.assertEqual(r['steps'][0]['result']['work_id'],'actual-work-id')
        self.assertEqual(self.pub.read_result.call_args.args[2],123456)
        self.pub.submit.assert_not_called()

class VisionProtocols(unittest.TestCase):
    def configuration(self,protocol):return {'provider':'custom','protocol':protocol,'base_url':'https://example.com/v1','model':'vision','api_key':'private-key','max_images':2}
    def test_chat_image_and_secret_only_in_authorization(self):
        response=Mock(ok=True);response.json.return_value={'choices':[{'message':{'content':'{"color":"red"}'}}]}
        with patch('vision_service.requests.post',return_value=response) as post:
            self.assertEqual(vision_service.invoke(self.configuration('openai'),'prompt',['encoded'])['color'],'red')
            kwargs=post.call_args.kwargs;self.assertNotIn('private-key',json.dumps(kwargs['json']));self.assertEqual(kwargs['headers']['Authorization'],'Bearer private-key')
            self.assertEqual(kwargs['json']['messages'][0]['content'][1]['type'],'image_url')
    def test_gemini_native_uses_inline_frames_and_header_key(self):
        response=Mock(ok=True);response.json.return_value={'candidates':[{'content':{'parts':[{'text':'{"color":"red"}'}]}}]}
        with patch('vision_service.requests.post',return_value=response) as post:
            vision_service.invoke(self.configuration('gemini'),'prompt',['encoded']);self.assertIn('inline_data',post.call_args.kwargs['json']['contents'][0]['parts'][1]);self.assertNotIn('private-key',post.call_args.args[0])
    def test_responses_protocol_reads_output_text(self):
        response=Mock(ok=True);response.json.return_value={'output':[{'content':[{'type':'output_text','text':'{"color":"red"}'}]}]}
        with patch('vision_service.requests.post',return_value=response) as post:
            self.assertEqual(vision_service.invoke(self.configuration('responses'),'prompt',['encoded']),{'color':'red'})
            self.assertTrue(post.call_args.args[0].endswith('/responses'))
    def test_missing_key_does_not_call_provider(self):
        c=self.configuration('openai');c['api_key']=''
        with patch('vision_service.requests.post') as post:
            with self.assertRaisesRegex(ValueError,'密钥'):vision_service.invoke(c,'test')
            post.assert_not_called()
    def test_switching_api_host_never_reuses_old_service_secret(self):
        app=Mock();app.db_get_setting.return_value=self.configuration('openai')
        changed=vision_service.config(app,{'base_url':'https://other-provider.com/v1'})
        self.assertEqual(changed['api_key'],'')
        same=vision_service.config(app,{'model':'another-vision-model'})
        self.assertEqual(same['api_key'],'private-key')
    def test_redirect_or_quota_failure_never_includes_secret(self):
        response=Mock(ok=False,status_code=429)
        with patch('vision_service.requests.post',return_value=response):
            with self.assertRaisesRegex(ValueError,'HTTP 429') as error:vision_service.invoke(self.configuration('openai'),'test')
        self.assertNotIn('private-key',str(error.exception))

class OriginalProtection(unittest.TestCase):
    """写库失败只能回收本次新建的临时目录；客户的原件目录一个字节都不能动。"""
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name);self.db=self.root/'test.db'
        outer=self
        class App:
            APP_ROOT=outer.root/'app';BROWSER_LOCK=threading.RLock();PublishError=RuntimeError
            freeze_payload=staticmethod(imagefx.hosted_freeze)
            @contextlib.contextmanager
            def db_connection(self):
                db=sqlite3.connect(outer.db)
                try:yield db;db.commit()
                except Exception:db.rollback();raise
                finally:db.close()
            def active_profile_dir(self):return 'profile'
        self.app=App();self.app.APP_ROOT.mkdir()
        self.pub=Mock();self.pub.binding.return_value={'platform':'douyin','account_id':'123','account':'test','client_id':'client','tab_id':1}
        self.service=DistributionService(self.app,self.pub)
        # 原件目录放在客户自己的位置，和软件的临时目录不在同一棵目录树里。
        self.client=self.root/'客户原片'/'张三';self.client.mkdir(parents=True)
        for name in ('a.jpg','b.jpg','发布文案.json'):(self.client/name).write_bytes(name.encode()*3)
        self.payload={'platform':'douyin','media_type':'image','title':'测试','content':'内容','files':[str(self.client/'a.jpg'),str(self.client/'b.jpg')],'tags':[],'declaration':'无需添加自主声明','visibility':'public'}
        # 之前批次留下的临时目录，不属于本次创建。
        self.staging=self.app.APP_ROOT/'data'/'distribution';self.earlier=self.staging/'earlier-batch';self.earlier.mkdir(parents=True);(self.earlier/'keep.jpg').write_bytes(b'earlier')
    def originals(self):return {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in self.client.iterdir()}
    def create(self,**extra):return self.service.create({'request_id':'one','targets':{'douyin':dict(self.payload)},**extra})
    def assert_only_this_staging_dir_was_reclaimed(self):
        self.assertEqual(sorted(p.name for p in self.staging.iterdir()),['earlier-batch']);self.assertTrue((self.earlier/'keep.jpg').is_file())
        with self.app.db_connection() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM distribution_batches').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM media_claims').fetchone()[0],0)
    def test_failed_statement_keeps_originals_and_reclaims_only_this_staging_dir(self):
        # 最后一句写库失败：这时原件目录已经参与来源识别，旧代码会把它当成临时目录整个删掉。
        before=self.originals()
        with self.app.db_connection() as db:
            db.execute("CREATE TRIGGER fail_media_sources BEFORE INSERT ON media_sources BEGIN SELECT RAISE(ABORT,'模拟写库失败'); END")
        with self.assertRaises(sqlite3.IntegrityError):self.create()
        self.assertTrue(self.client.is_dir());self.assertEqual(self.originals(),before)
        self.assert_only_this_staging_dir_was_reclaimed()
    def test_failed_commit_keeps_originals_and_reclaims_only_this_staging_dir(self):
        before=self.originals();real=self.app.db_connection
        @contextlib.contextmanager
        def locked():
            with real() as db:
                yield db
                if db.in_transaction:raise sqlite3.OperationalError('database is locked')   # 有写入的事务在提交那一刻失败
        self.app.db_connection=locked
        with self.assertRaises(sqlite3.OperationalError):self.create()
        self.assertTrue(self.client.is_dir());self.assertEqual(self.originals(),before)
        self.assert_only_this_staging_dir_was_reclaimed()
    def test_successful_create_keeps_originals_and_remembers_their_folder(self):
        before=self.originals();item=self.create()['batches'][0]
        self.assertEqual(self.originals(),before);self.assertEqual(item['state'],'queued')
        # 来源识别照旧：没传 source_info 时按原件所在目录回推。
        self.assertEqual(item['source']['folder'],str(self.client.resolve()));self.assertEqual([Path(p).name for p in item['source']['files']],['a.jpg','b.jpg'])
        self.assertEqual(sorted(p.name for p in self.staging.iterdir()),sorted(['earlier-batch',item['id']]))
        # 03 起成品统一放在本批次的 reviewed/post 里，不再直接放在批次目录下；原件照旧不动。
        frozen=Path(item['steps'][0]['payload']['files'][0]);self.assertEqual(frozen.parent,self.staging/item['id']/'reviewed'/'post');self.assertEqual(frozen.read_bytes(),b'a.jpg'*3)
    def test_source_info_from_the_plan_entry_is_kept_as_is(self):
        before=self.originals();given={'folder':str(self.client),'files':['a.jpg','b.jpg'],'cover':'cover.jpg','client':'张三'}
        item=self.create(source_info=given)['batches'][0]
        self.assertEqual(item['source'],given);self.assertEqual(self.originals(),before)
    def test_cleanup_only_takes_the_folder_named_after_this_batch(self):
        inside=self.staging/'客户原片';inside.mkdir();(inside/'a.jpg').write_bytes(b'keep')   # 原件目录即使恰好放在临时根目录下
        link=self.staging/'linked';link.symlink_to(inside,target_is_directory=True)
        for not_mine in ('', '.', '..', '../distribution', 'earlier-batch/..'):DistributionService._discard_staging(self.staging,not_mine)
        DistributionService._discard_staging(self.staging,'linked')
        self.assertEqual([p.name for p in inside.iterdir()],['a.jpg']);self.assertTrue(link.is_symlink());self.assertTrue((self.earlier/'keep.jpg').is_file())
        mine=self.staging/'ab12';mine.mkdir();(mine/'copy.jpg').write_bytes(b'copy')
        DistributionService._discard_staging(self.staging,'ab12');self.assertFalse(mine.exists())

if __name__=='__main__':unittest.main()

class DailyPlanChecks(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name);self.db=self.root/'data.db'
        outer=self
        class App:
            APP_ROOT=outer.root;BROWSER_LOCK=threading.RLock();PublishError=RuntimeError
            freeze_payload=staticmethod(imagefx.hosted_freeze)
            @contextlib.contextmanager
            def db_connection(self):
                db=sqlite3.connect(outer.db)
                try:yield db;db.commit()
                finally:db.close()
            def active_profile_dir(self):return 'profile'
            def account_setting(self,key,default=None,profile=None):return default
            def profile_prompt_block(self,profile):return 'confirmed persona'
            def db_get_setting(self,key,default=None):
                with self.db_connection() as db:
                    db.execute('CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT)')
                    row=db.execute('SELECT value FROM settings WHERE key=?',(key,)).fetchone()
                return json.loads(row[0]) if row else default
            def db_set_setting(self,key,value):
                with self.db_connection() as db:
                    db.execute('CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT)')
                    db.execute('INSERT OR REPLACE INTO settings VALUES (?,?)',(key,json.dumps(value)))
        self.app=App();self.publisher=Mock();self.publisher.binding.return_value={'account_id':'user','account':'test'}
        self.app.COPY_STYLES = COPY_STYLES
        self.service=DistributionService(self.app,self.publisher);self.plans=DailyPlans(self.app,self.service)
        with self.app.db_connection() as db:db.execute('CREATE TABLE automation_plans(profile_dir TEXT,enabled INTEGER)')
        folder=self.root/'materials'/'one';folder.mkdir(parents=True)
        f=folder/'image.jpg';f.write_bytes(b'image');import os;os.utime(f,(time.time()-120,time.time()-120))
        (folder/'发布文案.json').write_text(json.dumps({'title':'测试文案','content':'这是一条人工确认的文案'},ensure_ascii=False))
        self.config={'root_path':str(folder.parent),'targets':['douyin'],'copy_mode':'sidecar','daily_count':1,'times':['21:00']}
    def test_preview_never_runs_until_confirmed_and_material_not_selected_twice(self):
        self.plans.save('profile',self.config);result=self.plans.build('profile')['batches'][0]
        self.assertEqual(result['state'],'paused');self.publisher.prepare.assert_not_called()
        self.assertEqual(self.plans.scan('profile'),[])
    def test_automatic_daily_count_is_bounded(self):
        self.plans.save('profile', {**self.config, 'daily_count': 3, 'times': ['10:00', '16:00', '21:00']})
        with self.assertRaisesRegex(ValueError, '1～3'):
            self.plans.save('profile', {**self.config, 'daily_count': 4, 'times': ['10:00', '13:00', '16:00', '21:00']})
        with self.assertRaisesRegex(ValueError, '三个时刻'):
            self.plans.save('profile', {**self.config, 'daily_count': 3})
    def test_vision_is_optional_without_api_key(self):
        self.plans.save('profile',{**self.config,'use_vision':False})
        self.app.db_get_setting=lambda key,default=None:default
        with self.assertRaisesRegex(ValueError,'密钥'):self.plans.save('profile',{**self.config,'use_vision':True})
    def test_incomplete_file_is_not_picked(self):
        import os
        f=self.root/'materials'/'one'/'image.jpg';os.utime(f,None)
        self.plans.save('profile',self.config);self.assertEqual(self.plans.scan('profile'),[])

    def test_excess_photos_wait_for_next_group_and_rename_does_not_repeat(self):
        import os
        folder=self.root/'materials'/'one'
        for i in range(3):
            p=folder/f'{i}.jpg';p.write_bytes(f'image {i}'.encode());os.utime(p,(time.time()-120,time.time()-120))
        self.plans.save('profile',{**self.config,'max_images':2})
        self.assertEqual([len(g['files']) for g in self.plans.scan('profile')],[2,2])
        result=self.plans.build('profile')['batches'][0]
        for name in ('0.jpg','1.jpg'):(folder/name).rename(folder/('renamed'+name))
        groups=self.plans.scan('profile');self.assertEqual(sum(len(g['files']) for g in groups),2)
        self.service.cancel(result['id'])
        self.assertEqual(sum(len(g['files']) for g in self.plans.scan('profile')),4)
        self.assertEqual(self.plans.build('profile')['batches'][0]['state'],'paused')

    def test_daily_scheduler_reserves_each_slot_once_and_uses_native_schedule(self):
        from datetime import datetime,timedelta
        from platform_publishing import TZ
        self.plans.save('profile',self.config);self.plans.enabled('profile',True)
        at=(datetime.now(TZ)+timedelta(days=1)).replace(hour=17,minute=0,second=0,microsecond=0)
        self.plans.tick(at);self.plans.tick(at)
        r=self.service.snapshot('profile')['batches'];self.assertEqual(len(r),1)
        self.assertEqual(r[0]['state'],'paused');d=r[0]['steps'][0]['payload']
        self.assertEqual(d['publish_mode'],'scheduled');self.assertTrue(d['schedule_time'].endswith('21:00'))
        self.pub_submit_never()

    def test_daily_plan_pauses_after_unknown_submit(self):
        self.plans.save('profile',self.config);self.plans.enabled('profile',True)
        batch=self.plans.build('profile',automatic=True)['batches'][0]
        self.publisher.prepare.return_value={'verified':True,'receipt':'token'}
        self.publisher.submit.return_value={'status':'unknown','message':'SMS needed'}
        self.service.execute(batch['id'])
        self.assertFalse(self.plans.get('profile')['config']['enabled'])
        self.assertEqual(self.publisher.submit.call_count,1)

    def test_material_change_during_ai_generation_creates_no_task(self):
        self.plans.save('profile',{**self.config,'copy_mode':'ai'})
        source=self.root/'materials'/'one'/'image.jpg'
        def generate(*args):
            source.write_bytes(b'new image saved while model was running')
            return {'title':'新文案','content':'依据拍摄事实生成的正文'}
        with patch('distribution_plans.vision_service.generate',side_effect=generate):
            with self.assertRaisesRegex(ValueError,'生成文案期间素材发生变化'):self.plans.build('profile',automatic=True)
        self.assertEqual(self.service.snapshot('profile')['batches'],[])
        self.publisher.prepare.assert_not_called()

    def test_material_reservation_conflict_rolls_back_queued_batch(self):
        self.plans.save('profile',self.config);group=self.plans.scan('profile')[0]
        with self.app.db_connection() as db:db.execute('INSERT INTO distribution_assets VALUES (?,?,?)',('profile',group['hashes'][0],'other-task'))
        with self.assertRaises(sqlite3.IntegrityError):
            self.service.create({'request_id':'conflict','targets':{'douyin':{'platform':'douyin','media_type':'image','title':'标题','content':'正文','files':group['files'],'tags':[],'declaration':'无需添加自主声明'}},'source_key':group['fingerprint']},reservation={**group,'slot':None})
        self.assertEqual(self.service.snapshot('profile')['batches'],[])

    def pub_submit_never(self):self.publisher.submit.assert_not_called()

    def test_single_run_makes_exactly_one_group_and_never_enables_the_plan(self):
        self.plans.save('profile',{**self.config,'mode':'automatic'})
        # 02A：没有本人确认过的自动提交授权时，单次运行只停在待确认，不自动提交。
        self.assertFalse(publish_guard.auto_submit_allowed(self.app,'profile'))
        result=self.plans.build_once('profile')
        self.assertEqual(len(result['batches']),1)
        self.assertEqual(result['batches'][0]['state'],'paused')
        self.pub_submit_never()
        self.service.cancel(result['batches'][0]['id'])
        publish_guard.grant_auto_submit(self.app,'profile')
        result=self.plans.build_once('profile')
        self.assertEqual(len(result['batches']),1)
        self.assertEqual(result['batches'][0]['state'],'queued')
        self.assertTrue(result['batches'][0]['steps'][0]['payload']['publish_mode']=='immediate')
        with self.assertRaisesRegex(ValueError,'仍在处理'):
            self.plans.build_once('profile')
        self.assertFalse(self.plans.get('profile')['config']['enabled'])
        self.assertEqual(self.plans.scan('profile'),[])

    def test_single_run_without_automatic_consent_only_creates_a_paused_draft(self):
        self.plans.save('profile',{**self.config,'mode':'automatic'})
        result=self.plans.build_once('profile')
        self.assertEqual(result['batches'][0]['state'],'paused')
        self.assertFalse(publish_guard.auto_submit_allowed(self.app,'profile'))
        self.assertFalse(self.plans.get('profile')['config']['enabled'])
        self.publisher.prepare.assert_not_called()
        self.publisher.submit.assert_not_called()

    def test_single_run_keeps_draft_mode_paused(self):
        self.plans.save('profile',self.config)
        result=self.plans.build_once('profile')
        self.assertEqual(result['batches'][0]['state'],'paused')
        self.publisher.prepare.assert_not_called()

    def test_single_run_can_repeat_after_the_previous_group_submitted(self):
        import os
        self.plans.save('profile',{**self.config,'mode':'automatic'})
        publish_guard.grant_auto_submit(self.app,'profile')
        first=self.plans.build_once('profile')['batches'][0]['id']
        with self.app.db_connection() as db:
            db.execute("UPDATE distribution_batches SET state='submitted' WHERE id=?",(first,))
        second=self.root/'materials'/'two';second.mkdir()
        f=second/'image.jpg';f.write_bytes(b'image-two');os.utime(f,(time.time()-120,time.time()-120))
        (second/'发布文案.json').write_text(json.dumps({'title':'测试文案','content':'第二组文案'},ensure_ascii=False))
        result=self.plans.build_once('profile')
        self.assertNotEqual(result['batches'][0]['id'],first)
        self.assertEqual(len(result['batches'][0]['steps']),1)

    def test_single_run_rejects_occupied_or_past_slot(self):
        from datetime import datetime,timedelta
        from platform_publishing import TZ
        self.plans.save('profile',self.config)
        past=(datetime.now(TZ)-timedelta(hours=3)).strftime('%Y-%m-%d %H:%M')
        with self.assertRaisesRegex(ValueError,'不可用|提前'):
            self.plans.build_once('profile',past)
        self.assertEqual(self.service.snapshot('profile')['batches'],[])


class XHSReadbackChecks(unittest.TestCase):
    def test_title_cannot_prove_review_state_or_privacy(self):
        from publish_checks import match_receipt
        for title in ['已发布','审核中','仅自己可见','定时发布','草稿']:
            card={'title':title,'text':title+'\n2026-11-18 23:50','time':'2026-11-18 23:50'}
            result=match_receipt([card],{'title':title,'receipt_reference_time':'2026-11-18T23:50'})
            self.assertEqual(result['status'],'unconfirmed')

    def test_published_filter_and_stable_note_id_confirm_private_publication(self):
        from publish_checks import match_receipt
        row={'title':'视频验证','text':'仅自己可见\n视频验证\n2026-11-18 23:50\n0','private':True,'time':'2026-11-18 23:50','note_id':'a'*24,'published_context':True}
        payload={'title':'视频验证','visibility':'仅自己可见','receipt_reference_time':'2026-11-18T23:50'}
        self.assertEqual(match_receipt([row],payload)['status'],'published')
        row['published_context']=False
        self.assertEqual(match_receipt([row],payload)['status'],'unconfirmed')

    def test_video_replacement_and_schedule_separator_are_checked(self):
        from publish_checks import validate_state
        payload={'title':'标题','content':'正文','media_type':'video','images':[],'native_video_src':'blob:one','visibility':'仅自己可见','original':False,'schedule_time':'2026-11-19 09:30'}
        state={'title':'标题','content':'正文','video':{'src':'blob:one','duration':8},'visibility':'仅自己可见','original':False,'schedule':'2026-11-19T09:30','schedule_on':True}
        validate_state(state,payload)
        with self.assertRaisesRegex(ValueError,'视频在核对后发生变化'):validate_state({**state,'video':{'src':'blob:other','duration':8}},payload)
