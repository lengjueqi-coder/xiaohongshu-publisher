import contextlib
import json
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from platform_publishing import Publisher, TZ, channels_short_title, compare, file_stats, media_stamp, validate, wait_submit_ready


class PlatformPublishingTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.file=(Path(self.tmp.name)/'image.jpg').resolve();self.file.write_bytes(b'media')
        self.payload=dict(platform='douyin',media_type='image',files=[str(self.file)],title='原始标题',content='第一行。\n第二行。',tags=['摄影'],declaration='无需添加自主声明',visibility='private',allow_download=False,publish_mode='immediate',schedule_time='')
        self.snapshot=dict(ready=True,url='https://creator.douyin.com/creator-micro/content/post/image',media_type='image',account='本人',account_id='test-account-1',fields=dict(title='原始标题',content='第一行。\n第二行。  #摄影 ',tags=['#摄影'],declaration='无需添加自主声明',collection='不选择合集',location='不显示位置',music='不添加音乐',activity='不参与活动',hotspot='不关联热点'),image_count=1,media_ready=True,media=['blob:one'],video=None,radios=['仅自己可见','不允许','不同时发布','立即发布'],errors=[])

    def test_cover_preview_never_counts_as_media_fingerprint(self):
        first={'images':[],'video':{'src':'https://preview/a.jpg','preview':True}}
        second={'images':[],'video':{'src':'https://preview/b.jpg','preview':True}}
        self.assertEqual(media_stamp(first),media_stamp(second))
        # 上传中的 blob: 地址在换封面后就消失了，也不能当成“素材被替换”。
        self.assertEqual(media_stamp({'images':[],'video':{'src':'blob:https://creator/x'}}),
                         media_stamp(second))
        self.assertNotEqual(media_stamp({'images':[],'video':{'src':'https://v/1.mp4'}}),
                            media_stamp({'images':[],'video':{'src':'https://v/2.mp4'}}))

    def test_video_without_decoded_duration_relies_on_official_submit_button(self):
        video=(Path(self.tmp.name)/'clip.mp4').resolve();video.write_bytes(b'video')
        payload={**self.payload,**dict(platform='douyin',media_type='video',files=[str(video)],cover=str(self.file))}
        base={**self.snapshot,**dict(media_type='video',video={'src':'https://v.douyin.com/x.mp4','duration':None},
              cover={'src':'https://cover/1.jpg'},radios=['公开','允许','不同时发布','立即发布'],
              buttons=[{'text':'发布','disabled':False}])}
        payload['native_cover']={'src':'https://cover/1.jpg'}
        payload['visibility']='public';payload['allow_download']=True
        checks=compare(payload,base)
        ok=all(x['ok'] for x in checks)
        self.assertTrue(ok,[x for x in checks if not x['ok']])
        blocked={**base,'buttons':[{'text':'发布','disabled':True}]}
        self.assertFalse(all(x['ok'] for x in compare(payload,blocked)))

    def test_exact_caption_and_real_topics_pass(self):
        self.assertTrue(all(x['ok'] for x in compare(self.payload,self.snapshot)))

    def test_text_hashtag_without_native_topic_fails(self):
        self.snapshot['fields']['tags']=[]
        self.assertFalse(all(x['ok'] for x in compare(self.payload,self.snapshot)))

    def test_loss_of_newline_fails(self):
        self.snapshot['fields']['content']='第一行。 第二行。 #摄影'
        self.assertFalse(all(x['ok'] for x in compare(self.payload,self.snapshot)))

    def test_visibility_reset_fails(self):
        self.snapshot['radios'][0]='公开'
        self.assertFalse(all(x['ok'] for x in compare(self.payload,self.snapshot)))

    def test_douyin_repost_requires_an_explicit_origin(self):
        self.payload['declaration'] = '内容为转载信息'
        for origin in ('', 'internal'):
            with self.subTest(origin=origin), self.assertRaisesRegex(ValueError, '站内转载'):
                validate({**self.payload, 'repost_origin': origin})
        self.assertEqual(validate({**self.payload, 'repost_origin': 'external'})['repost_origin'], 'external')

    def test_private_scheduled_is_rejected(self):
        self.payload.update(publish_mode='scheduled',schedule_time='2026-11-19 10:25')
        with self.assertRaisesRegex(ValueError,'恢复为公开'):validate(self.payload)

    def test_channels_does_not_fabricate_private_mode(self):
        self.payload.update(platform='channels',declaration='无需标注')
        with self.assertRaisesRegex(ValueError,'没有私密'):validate(self.payload)

    def test_submit_waits_for_the_official_button_to_unlock(self):
        from unittest.mock import Mock
        page=Mock()
        page.snapshot.side_effect=[{'buttons':[{'text':'发表','disabled':True}]},
                                   {'buttons':[{'text':'发表','disabled':False}]}]
        with patch('platform_publishing.time.sleep'):
            snapshot=wait_submit_ready(page,'channels')
        self.assertEqual(snapshot['buttons'][0]['text'],'发表')

    def test_a_button_that_stays_disabled_is_never_clicked(self):
        from unittest.mock import Mock
        page=Mock();page.snapshot.return_value={'buttons':[{'text':'发表','disabled':True}]}
        with self.assertRaisesRegex(ValueError,'仍在转码'):
            wait_submit_ready(page,'channels',timeout=-1)
        page.click.assert_not_called()

    def test_channels_short_title_symbols_are_replaced_before_filling(self):
        video = Path(self.tmp.name) / 'clip.mp4'
        video.write_bytes(b'video')
        payload = {**self.payload, 'platform': 'channels', 'media_type': 'video', 'files': [str(video)],
                   'declaration': '无需标注', 'visibility': 'public', 'allow_download': True,
                   'short_title': '27届艺考生 × 测试甲'}
        self.assertEqual(validate(payload)['short_title'], '27届艺考生 测试甲')
        self.assertEqual(channels_short_title('27届艺考生 × 测试甲'), '27届艺考生 测试甲')

    def test_long_title_is_not_truncated(self):
        self.payload['title']='中'*21
        with self.assertRaisesRegex(ValueError,'不会自动截断'):validate(self.payload)

    def test_unknown_settings_are_not_ignored(self):
        self.payload['mystery_setting']=True
        with self.assertRaisesRegex(ValueError,'尚未支持'):validate(self.payload)

    def test_false_download_permission_stays_false(self):
        self.assertIs(validate(self.payload)['allow_download'],False)

    def test_schedule_checks_beijing_minute(self):
        now=datetime(2026,11,18,8,0,tzinfo=TZ)
        self.payload.update(visibility='public',publish_mode='scheduled',schedule_time='2026-11-18T10:25')
        self.assertEqual(validate(self.payload,now)['schedule_time'],'2026-11-18 10:25')
        with self.assertRaises(ValueError):validate(self.payload,now+timedelta(minutes=26))

    def test_media_replacement_blocks_verification(self):
        checks=compare(self.payload,self.snapshot,{'images':['blob:other'],'video':''})
        self.assertFalse(next(x['ok'] for x in checks if x['field']=='素材未被替换'))

    def test_video_cover_is_validated_and_compared(self):
        video=Path(self.tmp.name)/'clip.mp4';video.write_bytes(b'video')
        cover=Path(self.tmp.name)/'cover.jpg';cover.write_bytes(b'cover')
        payload={**self.payload,'media_type':'video','files':[str(video)],'cover':str(cover),
                 'native_cover':{'src':'https://cdn/new-cover.jpg'}}
        self.assertEqual(validate(payload)['cover'],str(cover.resolve()))
        with self.assertRaisesRegex(ValueError,'只支持视频'):
            validate({**self.payload,'cover':str(cover)})
        with self.assertRaisesRegex(ValueError,'封面图片不存在'):
            validate({**payload,'cover':str(Path(self.tmp.name)/'missing.jpg')})
        snapshot={**self.snapshot,'media_type':'video','video':{'src':'blob:video','duration':8},
                  'cover':{'src':'https://cdn/new-cover.jpg'}}
        checks=compare(payload,snapshot)
        self.assertTrue(next(x['ok'] for x in checks if x['field']=='独立封面与任务一致'))
        snapshot['cover']={'src':'https://cdn/default-frame.jpg'}
        checks=compare(payload,snapshot)
        self.assertFalse(next(x['ok'] for x in checks if x['field']=='独立封面与任务一致'))

    def test_cover_editor_confirms_and_reads_back_official_cover(self):
        class FakePage:
            def __init__(self,states,ready):
                self.states=list(states);self.ready=list(ready);self.actions=[]
            def background_input(self):self.actions.append('background')
            def dom(self,action,**params):
                self.actions.append(action)
                if action=='cover_state':return self.states.pop(0) if len(self.states)>1 else self.states[0]
                if action=='cover_editor_ready':return self.ready.pop(0) if len(self.ready)>1 else (self.ready[0] if self.ready else False)
                if action=='open_cover_editor':return True
                if action=='cover_confirm_point':return {'x':12,'y':34}
                raise AssertionError(action)
            def call(self,action,**params):
                self.actions.append((action,params))
                return True if action=='evaluate' else None
        pub=self.publisher()
        with patch('platform_publishing.time.sleep'):
            page=FakePage([{'src':'https://cdn/default.jpg'},
                           {'src':'https://cdn/new.jpg','check':'封面检测通过\n暂未发现封面低质问题'}],[False,True,False])
            payload={'platform':'douyin','cover':'/tmp/cover.jpg'}
            pub._ensure_cover(page,payload)
            self.assertEqual(payload['native_cover']['src'],'https://cdn/new.jpg')
            self.assertIn('files',[a[0] if isinstance(a,tuple) else a for a in page.actions])
            self.assertIn('evaluate',[a[0] if isinstance(a,tuple) else a for a in page.actions])
            page=FakePage([{'src':'https://cdn/default.jpg'},{'src':'https://cdn/default.jpg'}],[False,True,False])
            with self.assertRaisesRegex(ValueError,'封面回读失败'):
                pub._ensure_cover(page,{'platform':'douyin','cover':'/tmp/cover.jpg'})

    def publisher(self,bound=True):
        database=Path(self.tmp.name)/'test.sqlite3'
        class App:
            BROWSER_LOCK=threading.RLock()
            @contextlib.contextmanager
            def db_connection(self):
                db=sqlite3.connect(database)
                try:yield db;db.commit()
                finally:db.close()
        pub=Publisher(App());pub.init()
        binding=dict(platform='douyin',client_id='client',tab_id=1,account='本人',account_id='test-account-1')
        if bound:
            with pub.app.db_connection() as db:
                db.execute('INSERT INTO platform_bindings VALUES (?,?)',('douyin',json.dumps(binding)))
            pub.uploads[('douyin',1)]=dict(files=[str(self.file)],stats=file_stats([str(self.file)]),media={'images':['blob:one'],'video':''})
        return pub

    def test_verified_receipt_is_invalidated_when_next_check_fails(self):
        pub=self.publisher()
        with patch('platform_publishing.Page') as P:
            P.return_value.tab_id=1;P.return_value.snapshot.return_value=self.snapshot
            first=pub.verify(self.payload)
            self.snapshot['fields']['title']='已改动'
            second=pub.verify(self.payload)
        self.assertTrue(first['verified']);self.assertFalse(second['verified'])
        with pub.app.db_connection() as db:
            status=db.execute('SELECT status FROM platform_receipts WHERE id=?',(first['receipt'],)).fetchone()[0]
        self.assertEqual(status,'invalidated')

    def test_changed_page_cannot_be_submitted(self):
        pub=self.publisher()
        with patch('platform_publishing.Page') as P:
            P.return_value.tab_id=1;P.return_value.snapshot.return_value=self.snapshot
            first=pub.verify(self.payload)
            self.snapshot['radios'][0]='公开'
            with self.assertRaisesRegex(ValueError,'发生变化'):pub.submit({'receipt':first['receipt']})
            P.return_value.click.assert_not_called()

    def test_uncertain_submit_is_never_retried(self):
        pub=self.publisher()
        with patch('platform_publishing.Page') as P:
            P.return_value.tab_id=1;P.return_value.snapshot.return_value=self.snapshot
            first=pub.verify(self.payload)
            P.return_value.click.side_effect=RuntimeError('connection lost after click')
            result=pub.submit({'receipt':first['receipt']})
            self.assertEqual(result['status'],'unknown')
            with self.assertRaisesRegex(ValueError,'用过或失效'):pub.submit({'receipt':first['receipt']})
            self.assertEqual(P.return_value.click.call_count,1)

    def test_changed_local_file_invalidates_upload(self):
        pub=self.publisher();self.file.write_bytes(b'changed media')
        with patch('platform_publishing.Page') as P:
            P.return_value.tab_id=1;P.return_value.snapshot.return_value=self.snapshot
            with self.assertRaisesRegex(ValueError,'上传记录失效'):pub.verify(self.payload)

    def test_blank_settings_do_not_keep_native_defaults(self):
        self.payload.update(music='',location='',collection='')
        checked=validate(self.payload)
        self.assertEqual(checked['music'],'不添加音乐')
        self.snapshot['fields']['music']='平台自动添加的歌曲'
        self.assertFalse(all(x['ok'] for x in compare(checked,self.snapshot)))

    def test_new_receipt_cannot_repeat_uncertain_submission(self):
        pub=self.publisher()
        with patch('platform_publishing.Page') as P:
            P.return_value.tab_id=1;P.return_value.snapshot.return_value=self.snapshot
            P.return_value.click.side_effect=RuntimeError('lost after click')
            first=pub.verify(self.payload);pub.submit({'receipt':first['receipt']})
            # 结果不明后抖音停发：新的核对在碰发布页之前就被拒绝，直到本人核对并解除。
            with self.assertRaisesRegex(ValueError,'已停发'):pub.verify(self.payload)
            import publish_guard
            publish_guard.release(pub.app,'','douyin',True)
            again=pub.verify(self.payload)
            with self.assertRaisesRegex(ValueError,'已经尝试提交'):pub.submit({'receipt':again['receipt']})
            self.assertEqual(P.return_value.click.call_count,1)

    def test_changing_tab_does_not_reset_duplicate_guard(self):
        pub=self.publisher();d=validate(self.payload);binding=pub.binding('douyin')
        first=pub.submission_key(d,binding)
        self.assertEqual(first,pub.submission_key(d,{**binding,'tab_id':99}))

    def test_channel_shooting_details_are_required(self):
        self.payload.update(platform='channels',declaration='内容为自行拍摄',visibility='public')
        with self.assertRaisesRegex(ValueError,'拍摄日期'):validate(self.payload)

    def test_placeholder_upload_waits_and_can_resume_without_uploading_again(self):
        pub=self.publisher();pub.uploads[('douyin',1)]['pending']=True
        pending={**self.snapshot,'media_ready':False,'media':['none']}
        with patch('platform_publishing.Page') as P,patch('platform_publishing.time.sleep'):
            page=P.return_value;page.tab_id=1
            page.snapshot.side_effect=[pending]*4+[self.snapshot]*4
            result=pub.upload({'platform':'douyin','media_type':'image','files':[str(self.file)]})
            self.assertTrue(result['snapshot']['media_ready'])
            self.assertFalse(any(c.args and c.args[0]=='files' for c in page.call.call_args_list))
        # A restart keeps the verified upload provenance.
        restarted=Publisher(pub.app);restarted.init()
        self.assertEqual(restarted.uploads[('douyin',1)]['media']['images'],['blob:one'])

    def test_loading_image_never_verifies(self):
        self.snapshot['media_ready']=False
        self.assertFalse(all(x['ok'] for x in compare(self.payload,self.snapshot)))

    def test_native_security_challenge_blocks_submit(self):
        pub=self.publisher()
        with patch('platform_publishing.Page') as P:
            P.return_value.tab_id=1;P.return_value.snapshot.return_value=self.snapshot
            r=pub.verify(self.payload);self.snapshot['risky']=True
            with self.assertRaisesRegex(ValueError,'安全验证'):pub.submit(r)
            P.return_value.click.assert_not_called()

    def test_changed_account_blocks_submit(self):
        pub=self.publisher()
        with patch('platform_publishing.Page') as P:
            P.return_value.tab_id=1;P.return_value.snapshot.return_value=self.snapshot
            r=pub.verify(self.payload);self.snapshot['account']='另一个账号'
            with self.assertRaisesRegex(ValueError,'账号已经变化'):pub.submit(r)
            P.return_value.click.assert_not_called()

    def test_native_combined_douyin_title_reconciles_verified_work_id(self):
        pub=self.publisher()
        row=dict(title='原始标题。第一行。第二行。 #摄影',text='原始标题。第一行。第二行。 #摄影\n已发布',id='actual-id',created_at=1001,status_text='已发布')
        with patch('platform_publishing.Page') as P,patch('platform_publishing.rpc') as rpc:
            P.return_value.snapshot.return_value=self.snapshot
            P.return_value.dom.return_value=[row]
            result=pub.read_result('douyin',self.payload,1000)
        self.assertEqual(result['status'],'published')
        self.assertEqual(result['work_id'],'actual-id');rpc.assert_not_called()

    def test_ambiguous_combined_titles_are_not_confirmed(self):
        pub=self.publisher()
        row=dict(title='原始标题。第一行。第二行。 #摄影',text='原始标题。第一行。第二行。 #摄影\n已发布',id='one',created_at=1001,status_text='已发布')
        with patch('platform_publishing.Page') as P:
            P.return_value.snapshot.return_value={**self.snapshot,'url':'https://creator.douyin.com/creator-micro/content/manage'}
            P.return_value.dom.return_value=[row,{**row,'id':'two'}]
            result=pub.read_result('douyin',self.payload,1000)
        self.assertEqual(result['status'],'unknown');self.assertEqual(result['candidates'],2)

    def test_old_same_title_does_not_confirm_new_attempt(self):
        pub=self.publisher()
        with patch('platform_publishing.Page') as P,patch('platform_publishing.time.sleep'):
            P.return_value.snapshot.return_value={**self.snapshot,'url':'https://creator.douyin.com/creator-micro/content/manage'}
            P.return_value.dom.return_value=[dict(title='原始标题。正文',text='已发布',id='old',created_at=50,status_text='已发布')]
            self.assertEqual(pub.read_result('douyin',self.payload,1000)['status'],'unknown')

    def test_caption_does_not_override_native_status(self):
        pub=self.publisher()
        with patch('platform_publishing.Page') as P:
            P.return_value.snapshot.return_value=self.snapshot
            P.return_value.dom.return_value=[dict(title='原始标题',text='定时验证已发布',description=self.payload['content'],id='work',created_at=1001,status_text='审核中')]
            self.assertEqual(pub.read_result('douyin',self.payload,1000)['status'],'submitted')

    def test_channels_authenticated_home_reuses_matching_native_card(self):
        pub=self.publisher()
        b={**pub.binding('douyin'),'platform':'channels'}
        with pub.app.db_connection() as db:db.execute('INSERT INTO platform_bindings VALUES (?,?)',('channels',json.dumps(b)))
        with patch('platform_publishing.Page') as P,patch('platform_publishing.rpc') as rpc:
            P.return_value.snapshot.return_value={**self.snapshot,'url':'https://channels.weixin.qq.com/platform'}
            P.return_value.dom.return_value=[dict(title=self.payload['content'],text=self.payload['content']+' 定时视频验证 #摄影',id='native-work',created_at=1001,native_status=1)]
            result=pub.read_result('channels',{**self.payload,'media_type':'video'},1000)
        self.assertEqual(result['status'],'published');rpc.assert_not_called()

    def test_channels_scheduled_work_is_not_reported_as_published(self):
        pub=self.publisher()
        b={**pub.binding('douyin'),'platform':'channels'}
        with pub.app.db_connection() as db:db.execute('INSERT INTO platform_bindings VALUES (?,?)',('channels',json.dumps(b)))
        row=dict(title=self.payload['content'],text='处理中\n一路顺风\n将于2026年12月14日 02:00发表\n修改并重新发表\n删除',id='native-work',created_at=1001,native_status=1)
        with patch('platform_publishing.Page') as P,patch('platform_publishing.rpc') as rpc:
            P.return_value.snapshot.return_value={**self.snapshot,'url':'https://channels.weixin.qq.com/platform/post/list'}
            P.return_value.dom.return_value=[row]
            result=pub.read_result('channels',{**self.payload,'media_type':'video','publish_mode':'scheduled','schedule_time':'2026-12-14 02:00'},1000)
        self.assertEqual(result['status'],'scheduled');rpc.assert_not_called()

    def channels_publisher(self):
        pub=self.publisher()
        b={**pub.binding('douyin'),'platform':'channels'}
        with pub.app.db_connection() as db:db.execute('INSERT INTO platform_bindings VALUES (?,?)',('channels',json.dumps(b)))
        return pub,b

    def test_open_channels_resets_the_same_tab_without_a_new_one(self):
        pub,b=self.channels_publisher()
        tab=dict(platform='channels',client_id='client',id=1,url='https://channels.weixin.qq.com/platform/post/create')
        with patch('platform_publishing.tabs',return_value=[tab]),patch.object(pub,'_reset',return_value={**self.snapshot,'url':'https://channels.weixin.qq.com/platform/post/finderNewLifeCreate'}) as reset,patch.object(pub,'bind',return_value={'binding':b}) as bind,patch('platform_publishing.rpc') as rpc:
            pub.open({'platform':'channels','media_type':'image','client_id':'client'})
        rpc.assert_not_called()
        self.assertIn('finderNewLifeCreate',reset.call_args.args[1])
        bind.assert_called_once_with({'platform':'channels','client_id':'client','tab_id':1,'expected_account_id':b['account_id']})

    def test_open_channels_resets_a_leftover_draft_in_the_same_tab(self):
        pub,b=self.channels_publisher()
        tab=dict(platform='channels',client_id='client',id=1,url='https://channels.weixin.qq.com/platform/post/create')
        draft={**self.snapshot,'url':'https://channels.weixin.qq.com/platform/post/finderNewLifeCreate','image_count':1,'fields':{'content':'上一组的草稿'}}
        with patch('platform_publishing.tabs',return_value=[tab]),patch.object(pub,'_reset',return_value=draft) as reset,patch.object(pub,'bind',return_value={'binding':b}) as bind,patch('platform_publishing.rpc') as rpc:
            pub.open({'platform':'channels','media_type':'image','client_id':'client'})
        rpc.assert_not_called();bind.assert_called_once()
        self.assertIn('finderNewLifeCreate',reset.call_args.args[1])

    def test_open_reuses_the_fixed_publish_tab_in_place(self):
        pub=self.publisher()
        tab=dict(platform='douyin',client_id='client',id=1,url='https://creator.douyin.com/creator-micro/content/upload')
        with patch('platform_publishing.tabs',return_value=[tab]),patch('platform_publishing.Page') as P,patch.object(pub,'bind',return_value={'binding':pub.binding('douyin')}) as bind,patch('platform_publishing.rpc') as rpc,patch('platform_publishing.time.sleep'):
            P.return_value.call.side_effect=[None,{'path':'/creator-micro/content/upload','state':'complete','file':True}]
            P.return_value.snapshot.return_value={**self.snapshot,'url':tab['url']}
            pub.open({'platform':'douyin','media_type':'image','client_id':'client'})
        rpc.assert_not_called()
        self.assertIn('location.replace',P.return_value.call.call_args_list[0].kwargs['expression'])
        self.assertIn('default-tab=3',P.return_value.call.call_args_list[0].kwargs['expression'])
        bind.assert_called_once_with({'platform':'douyin','client_id':'client','tab_id':1,'expected_account_id':'test-account-1'})

    def test_open_takes_over_the_users_own_publish_page(self):
        pub=self.publisher(bound=False)
        tab=dict(platform='douyin',client_id='client',id=7,url='https://creator.douyin.com/creator-micro/content/upload')
        with patch('platform_publishing.tabs',return_value=[tab]),patch.object(pub,'_reset',return_value={**self.snapshot,'url':tab['url']}),patch.object(pub,'bind',return_value={'binding':{}}) as bind,patch('platform_publishing.rpc') as rpc:
            pub.open({'platform':'douyin','media_type':'image','client_id':'client'})
        rpc.assert_not_called()
        self.assertEqual(bind.call_args.args[0]['tab_id'],7)
        self.assertEqual(pub._saved_tab('douyin','publish'),7)

    def test_open_leaves_the_users_other_douyin_pages_alone(self):
        pub=self.publisher(bound=False)
        home=dict(platform='douyin',client_id='client',id=8,url='https://creator.douyin.com/creator-micro/home')
        with patch('platform_publishing.tabs',return_value=[home]),patch('platform_publishing.Page') as P,patch.object(pub,'bind',return_value={'binding':{}}),patch('platform_publishing.rpc',return_value={'id':9}) as rpc,patch('platform_publishing.time.sleep'):
            pub.open({'platform':'douyin','media_type':'image','client_id':'client'})
        P.return_value.call.assert_not_called()
        self.assertEqual(rpc.call_args.args[2],'open_background')
        self.assertEqual(pub._saved_tab('douyin','publish'),9)

    def test_open_never_takes_over_a_page_logged_into_another_account(self):
        pub=self.publisher(bound=False)
        tab=dict(platform='douyin',client_id='client',id=7,url='https://creator.douyin.com/creator-micro/content/upload')
        with patch('platform_publishing.tabs',return_value=[tab]),patch.object(pub,'_reset',return_value={**self.snapshot,'url':tab['url'],'account':'别人','account_id':'another'}),patch.object(pub,'bind') as bind,patch('platform_publishing.rpc') as rpc:
            with self.assertRaisesRegex(ValueError,'账号与已确认账号不同'):
                pub.open({'platform':'douyin','media_type':'image','client_id':'client','expected_account_id':'test-account-1'})
        bind.assert_not_called();rpc.assert_not_called()

    def test_a_broken_work_tab_is_replaced_once(self):
        pub=self.publisher()
        tab=dict(platform='douyin',client_id='client',id=1,url='https://creator.douyin.com/creator-micro/content/upload')
        with patch('platform_publishing.tabs',return_value=[tab]),patch('platform_publishing.Page') as P,patch.object(pub,'bind',return_value={'binding':{}}) as bind,patch('platform_publishing.rpc',return_value={'id':9}) as rpc,patch('platform_publishing.time.sleep'):
            P.return_value.call.side_effect=RuntimeError('No tab with id: 1.')
            pub.open({'platform':'douyin','media_type':'image','client_id':'client'})
        self.assertEqual(bind.call_args.args[0]['tab_id'],9)
        self.assertEqual(pub._saved_tab('douyin','publish'),9)

    def cleanup_tabs(self):
        return [dict(platform='douyin',client_id='client',id=1,url='https://creator.douyin.com/creator-micro/content/upload'),
                dict(platform='douyin',client_id='client',id=2,url='https://creator.douyin.com/creator-micro/content/upload'),
                dict(platform='douyin',client_id='client',id=3,url='https://creator.douyin.com/creator-micro/content/manage'),
                dict(platform='douyin',client_id='client',id=4,url='https://creator.douyin.com/creator-micro/home')]

    def closing_tabs(self, tabs_):
        """模拟真实关闭：关掉的标签不再出现在下一次列表里。"""
        alive = {t['id']: t for t in tabs_}
        def listing():
            return list(alive.values())
        def close(client, platform, action, tab_id=None, **kw):
            if action == 'close':
                alive.pop(int(tab_id), None)
            return True
        return listing, close

    def test_cleanup_closes_leftover_work_tabs_and_keeps_the_fixed_one(self):
        pub=self.publisher()
        bridge={'capabilities':{'client':['platforms_tabs_v1']}}
        listing,close=self.closing_tabs(self.cleanup_tabs())
        with patch('platform_publishing.tabs',side_effect=listing),patch('platform_publishing.browser_profiles.control',return_value=bridge),patch('platform_publishing.rpc',side_effect=close) as rpc:
            result=pub.cleanup_tabs()
        self.assertEqual([c['tab_id'] for c in result['closed']],[2,3])
        self.assertEqual(result['message'],'已关闭 2 个多余的官方标签')
        closed={c.kwargs['tab_id'] for c in rpc.call_args_list}
        # 用户自己开着的首页不动；固定发布页也不动。
        self.assertEqual(closed,{2,3})
        self.assertTrue(all(c.args[2]=='close' for c in rpc.call_args_list))

    def test_cleanup_keeps_one_page_when_the_bound_tab_is_gone(self):
        pub=self.publisher()
        bridge={'capabilities':{'client':['platforms_tabs_v1']}}
        tabs_=[dict(platform='douyin',client_id='client',id=11,url='https://creator.douyin.com/creator-micro/content/upload'),
               dict(platform='douyin',client_id='client',id=12,url='https://creator.douyin.com/creator-micro/content/upload')]
        listing,close=self.closing_tabs(tabs_)
        with patch('platform_publishing.tabs',side_effect=listing),patch('platform_publishing.browser_profiles.control',return_value=bridge),patch('platform_publishing.rpc',side_effect=close) as rpc:
            result=pub.cleanup_tabs()
        self.assertEqual([c['tab_id'] for c in result['closed']],[12])
        self.assertNotIn(11,{c.kwargs.get('tab_id') for c in rpc.call_args_list})

    def test_cleanup_never_closes_the_tab_the_user_is_looking_at(self):
        pub=self.publisher()
        bridge={'capabilities':{'client':['platforms_tabs_v1']}}
        tabs_=[dict(platform='douyin',client_id='client',id=1,url='https://creator.douyin.com/creator-micro/content/upload'),
               dict(platform='douyin',client_id='client',id=2,url='https://creator.douyin.com/creator-micro/content/upload',active=True),
               dict(platform='douyin',client_id='client',id=3,url='https://creator.douyin.com/creator-micro/content/manage')]
        listing,close=self.closing_tabs(tabs_)
        with patch('platform_publishing.tabs',side_effect=listing),patch('platform_publishing.browser_profiles.control',return_value=bridge),patch('platform_publishing.rpc',side_effect=close) as rpc:
            result=pub.cleanup_tabs()
        self.assertEqual([c['tab_id'] for c in result['closed']],[3])
        self.assertEqual([c['tab_id'] for c in result['kept']],[2])

    def test_cleanup_can_run_again_without_closing_anything(self):
        pub=self.publisher()
        bridge={'capabilities':{'client':['platforms_tabs_v1','xhs_cleanup']},'closed':[]}
        with patch('platform_publishing.tabs',return_value=[self.cleanup_tabs()[0]]),patch('platform_publishing.browser_profiles.control',return_value=bridge),patch('platform_publishing.rpc') as rpc:
            result=pub.cleanup_tabs()
        self.assertEqual(result['closed'],[])
        self.assertEqual(result['message'],'没有多余发布页需要清理')
        rpc.assert_not_called()

    def test_cleanup_requires_the_reloaded_extension(self):
        pub=self.publisher()
        with patch('platform_publishing.tabs',return_value=self.cleanup_tabs()),patch('platform_publishing.browser_profiles.control',return_value={'capabilities':{'client':[]}}):
            with self.assertRaisesRegex(ValueError,'重新加载'):
                pub.cleanup_tabs()

    def test_manage_tab_is_closed_once_nothing_is_left_to_check(self):
        pub=self.publisher()
        pub._save_tab('douyin','manage',5)
        bridge={'capabilities':{'client':['platforms_tabs_v1']}}
        with patch('platform_publishing.browser_profiles.control',return_value=bridge),patch('platform_publishing.rpc') as rpc:
            self.assertEqual(pub.close_manage_tabs(),1)
        rpc.assert_called_once_with('client','douyin','close',tab_id=5)
        self.assertIsNone(pub._saved_tab('douyin','manage'))

    def test_stale_douyin_manager_refreshes_once_without_publish(self):
        pub=self.publisher()
        row=dict(title='原始标题',description=self.payload['content'],text='已发布',id='new',created_at=1001,status_text='已发布')
        with patch('platform_publishing.Page') as P,patch('platform_publishing.time.sleep'):
            page=P.return_value
            page.snapshot.return_value={**self.snapshot,'url':'https://creator.douyin.com/creator-micro/content/manage'}
            page.dom.side_effect=[[],[row]]
            result=pub.read_result('douyin',self.payload,1000)
            self.assertEqual(result['work_id'],'new');page.call.assert_called_once();page.click.assert_not_called()

    def test_douyin_work_with_play_data_counts_as_published(self):
        pub=self.publisher()
        row=dict(title='原始标题。第一行。第二行。#摄影',description=self.payload['content'],text='原始标题。第一行。第二行。#摄影 2026年12月13日 21:34 播放 13',id='new',created_at=1001,status_text='播放 13')
        with patch('platform_publishing.Page') as P,patch('platform_publishing.time.sleep'):
            page=P.return_value
            page.snapshot.return_value={**self.snapshot,'url':'https://creator.douyin.com/creator-micro/content/manage'}
            page.dom.return_value=[row]
            self.assertEqual(pub.read_result('douyin',self.payload,1000)['status'],'published')

    def test_unrelated_or_unidentifiable_work_remains_unknown(self):
        pub=self.publisher()
        row=dict(title='原始标题',text='已发布',description=self.payload['content'],id='new',created_at=1001,status_text='已发布')
        for change in ({'id':''},{'created_at':0},{'created_at':100000},{'description':'其他正文'}):
            with self.subTest(change=change),patch('platform_publishing.Page') as P,patch('platform_publishing.time.sleep'):
                page=P.return_value
                page.snapshot.return_value={**self.snapshot,'url':'https://creator.douyin.com/creator-micro/content/manage'}
                page.dom.return_value=[{**row,**change}]
                self.assertEqual(pub.read_result('douyin',self.payload,1000)['status'],'unknown')


class NativeTopicCommitTests(unittest.TestCase):
    def page(self):
        from platform_bridge import Page
        return Page(dict(platform='douyin',client_id='client',tab_id=1))

    def test_topic_uses_exact_native_option_and_checks_committed_node(self):
        page=self.page()
        def dom(action,**kwargs):
            if action=='topic_exists':return True
            if action=='snapshot':return {'fields':{'tags':['#摄影']}}
        with patch.object(page,'background_input'),patch.object(page,'call'),patch.object(page,'click') as click,patch.object(page,'snapshot',return_value={'fields':{'content':''}}),patch.object(page,'dom',side_effect=dom) as actions,patch('platform_bridge.time.sleep'):
            page.editor('准确正文',['摄影'])
            click.assert_called_once_with(field='content')
            self.assertTrue(any(c.args==('activate',) and c.kwargs.get('text')=='摄影' for c in actions.call_args_list))

    def test_missing_topic_node_stops_after_one_rewrite(self):
        page=self.page()
        with patch.object(page,'_editor_once',side_effect=ValueError('官方话题尚未成为有效节点')) as fill:
            with self.assertRaisesRegex(ValueError,'有效节点'):page.editor('正文',['摄影'])
            self.assertEqual(fill.call_count,2)

    def test_background_input_stays_attached_to_the_bound_tab(self):
        from platform_bridge import background_session
        page=self.page()
        with patch('platform_bridge.rpc') as rpc, self.assertRaises(ValueError):
            with background_session():
                page.background_input()
                self.page().background_input()
                page.call('insert_text',text='定向输入')
                raise ValueError('test')
        calls=rpc.call_args_list
        self.assertEqual([c.args[2] for c in calls],['background_begin','insert_text','background_end'])
        self.assertEqual(len({c.kwargs['session'] for c in calls}),1)
        self.assertTrue(all(c.kwargs['tab_id']==1 for c in calls))

    def test_old_extension_requires_reload_before_background_open(self):
        from platform_bridge import rpc
        with patch('platform_bridge.browser_profiles.control',return_value={'capabilities':{'client':['platforms_v1']}}),patch('platform_bridge.connect') as connect:
            with self.assertRaisesRegex(ValueError,'重新加载'):
                rpc('client','douyin','open_background',url='https://creator.douyin.com')
            connect.assert_not_called()

    def test_new_draft_cannot_rebind_an_automatic_task_to_another_account(self):
        from unittest.mock import Mock
        pub=Publisher(Mock())
        with patch('platform_publishing.Page') as P,patch('platform_publishing.tabs',return_value=[{'platform':'douyin','client_id':'client','id':2}]):
            P.return_value.snapshot.return_value={'account':'另一个账号','account_id':'another'}
            with self.assertRaisesRegex(ValueError,'新发布页的账号'):
                pub.bind({'platform':'douyin','client_id':'client','tab_id':2,'expected_account_id':'original'})
            pub.app.db_connection.assert_not_called()


if __name__=='__main__':unittest.main()
