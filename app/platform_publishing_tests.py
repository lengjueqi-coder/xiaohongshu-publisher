import contextlib
import json
import sqlite3
import tempfile
import threading
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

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

    def test_channels_schedule_2335_outer_value_alone_never_confirms_2300(self):
        slot='2026-12-27 23:35'
        payload={**self.payload,'platform':'channels','visibility':'public','publish_mode':'scheduled',
                 'declaration':'无需标注','schedule_time':slot}
        native=dict(outer=slot,inner='23:35',date='2026-12-27',hour='23',minute='35',closed=True)
        fields={**self.snapshot['fields'],'declaration':'无需标注','schedule_time':slot}
        snapshot={**self.snapshot,'url':'https://channels.weixin.qq.com/platform/post/finderNewLifeCreate',
                  'radios':['定时'],'fields':fields}
        mutations=[None,{},dict(native,minute='00'),dict(native,inner='23:00'),dict(native,closed=False),
                   dict(native,outer=slot[:-2]+'00'),dict(native,date='2026-12-28'),dict(native,hour='00')]
        for selected in mutations:
            with self.subTest(selected=selected):
                fields['schedule_native']=selected
                self.assertFalse(all(c['ok'] for c in compare(payload,snapshot)))
        fields['schedule_native']=native
        self.assertTrue(all(c['ok'] for c in compare(payload,snapshot)))
        fields.pop('schedule_native')
        snapshot['radios']=['不定时']
        self.assertTrue(all(c['ok'] for c in compare({**payload,'publish_mode':'immediate','schedule_time':''},snapshot)))

    def test_channels_selected_minute_reverts_after_verified_before_submit_no_claim(self):
        pub=self.publisher()
        binding={**pub.binding('douyin'),'platform':'channels'}
        with pub.app.db_connection() as db:db.execute('INSERT INTO platform_bindings VALUES (?,?)',('channels',json.dumps(binding)))
        pub.uploads[('channels',1)]=pub.uploads[('douyin',1)]
        when=(datetime.now(TZ)+timedelta(days=1)).replace(hour=23,minute=35,second=0,microsecond=0)
        slot=when.strftime('%Y-%m-%d %H:%M')
        payload=validate({**self.payload,'platform':'channels','visibility':'public','publish_mode':'scheduled',
                          'declaration':'无需标注','schedule_time':slot})
        native=dict(outer=slot,inner='23:35',date=slot[:10],hour='23',minute='35',closed=True)
        fields={**self.snapshot['fields'],'declaration':'无需标注','schedule_time':slot,'schedule_native':native}
        snapshot={**self.snapshot,'url':'https://channels.weixin.qq.com/platform/post/finderNewLifeCreate',
                  'radios':['定时'],'fields':fields,'buttons':[{'text':'发表','disabled':False}]}
        page=Mock(platform='channels',client='client',tab_id=1)
        page.snapshot.return_value=snapshot
        page.click.side_effect=AssertionError('不得点击发表')
        with patch('platform_publishing.Page',return_value=page),patch('platform_publishing.wait_submit_ready'):
            result=pub.verify(payload)
            self.assertTrue(result['verified'],result['checks'])
            native['minute']='00'
            with self.assertRaisesRegex(ValueError,'分钟|定时|时间'):
                pub.submit(result)
            page.click.assert_not_called()
        with pub.app.db_connection() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM platform_attempts').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT status FROM platform_receipts WHERE id=?',(result['receipt'],)).fetchone()[0],'verified')
        native['minute']='35'
        page.click.side_effect=None
        page.snapshot.side_effect=lambda **kw: snapshot if not page.click.called else {'url':'/platform/post/finderNewLifePostList'}
        with patch('platform_publishing.Page',return_value=page),patch('platform_publishing.time.sleep'):
            fresh=pub.verify(payload)
            self.assertEqual(pub.submit(fresh)['status'],'submitted')
            page.click.assert_called_once_with(button='发表',schedule_time=slot,media_type='image')

    def test_douyin_stalled_exit_one_background_frame_rechecks_operator_and_exact_slot(self):
        pub=self.publisher()
        slot='2026-12-27 23:35'
        payload=dict(platform='douyin',media_type='image',publish_mode='scheduled',schedule_time=slot)
        for result in ('closed','stuck','changed','operator_changed','already_finished'):
            with self.subTest(result=result),patch('platform_publishing.time.sleep'),patch.object(pub,'_halt'):
                page=Mock(platform='douyin',client='client',tab_id=1)
                state={'open':True,'time':slot,'account_id':'test-account-1'}
                page.snapshot.side_effect=lambda **kw:{**self.snapshot,'account_id':state['account_id'],
                    'fields':{**self.snapshot['fields'],'schedule_time':state['time']}}
                def dom(action,**params):
                    if action=='exists':return state['open']
                    if action=='read_field':return state['time']
                    if action=='finish_douyin_calendar_exit':
                        if result=='already_finished':raise RuntimeError('抖音日期浮层退出动画：官方控件未找到')
                        return True
                    raise AssertionError(action)
                def render(*args,**kwargs):
                    state['open']=result=='stuck'
                    if result=='changed':state['time']='2026-12-27 23:36'
                    if result=='operator_changed':state['account_id']='other'
                    return True
                page.dom.side_effect=dom;page.request_background_frame.side_effect=render
                if result in ('closed','already_finished'):pub._close_douyin_calendar(page,payload)
                else:
                    with self.assertRaisesRegex(ValueError,'仍打开|变化|不一致'):
                        pub._close_douyin_calendar(page,payload)
                page.request_background_frame.assert_called_once()
                page.click.assert_not_called();page.call.assert_not_called()

    def test_channels_hidden_video_wakes_only_on_verified_pending_blob_and_keeps_readiness_checks(self):
        pub=self.publisher()
        binding={**pub.binding('douyin'),'platform':'channels'}
        with pub.app.db_connection() as db:db.execute('INSERT INTO platform_bindings VALUES (?,?)',('channels',json.dumps(binding)))
        clip=Path(self.tmp.name).resolve()/'post.mp4';clip.write_bytes(b'clip')
        request=dict(platform='channels',media_type='video',files=[str(clip)])
        for result in ('decoded','stalled','risky','wrong_tab'):
            with self.subTest(result=result):
                pub.uploads.pop(('channels',1),None)
                page=Mock(platform='channels',client='client',tab_id=1)
                state={'sent':False,'duration':None,'clock':0}
                def call(action,**kwargs):
                    if action=='files':state['sent']=True
                    else:self.assertEqual(action,'evaluate')
                    return True
                def snap(**kw):
                    return dict(url='https://channels.weixin.qq.com/platform/post/create',media_type='video',
                        ready=bool(state['duration']),account='本人',account_id='test-account-1',
                        risky=result=='risky' and state['sent'],errors=[],image_count=0,buttons=[],
                        video={'src':'blob:https://channels.weixin.qq.com/one','duration':state['duration']} if state['sent'] else None)
                def frame(*args,**kwargs):
                    self.assertTrue(state['sent'])
                    if result=='decoded':state['duration']=8
                    return True
                page.call.side_effect=call;page.snapshot.side_effect=snap
                page.request_background_frame.side_effect=frame
                if result=='wrong_tab':page.tab_id=2
                def tick(seconds):state['clock']+=seconds*20
                with patch('platform_publishing.Page',return_value=page),patch('platform_publishing.time.sleep',side_effect=tick),patch('platform_publishing.time.monotonic',side_effect=lambda:state['clock']):
                    if result=='decoded':
                        self.assertTrue(pub.upload(request)['snapshot']['ready'])
                        self.assertNotIn('pending',pub.uploads[('channels',1)])
                    else:
                        with self.assertRaisesRegex(ValueError,'解码|安全验证|原标签|绑定'):
                            pub.upload(request)
                        if result=='wrong_tab':self.assertNotIn(('channels',page.tab_id),pub.uploads)
                        else:self.assertTrue(pub.uploads[('channels',page.tab_id)]['pending'])
                        if result=='stalled':
                            restarted=Publisher(pub.app);restarted.init()
                            with self.assertRaisesRegex(ValueError,'解码'):restarted.upload(request)
                            self.assertTrue(restarted.uploads[('channels',page.tab_id)]['frame_requested'])
                self.assertEqual(page.request_background_frame.call_count,1 if result in ('decoded','stalled') else 0)
                self.assertEqual(sum(c.args[0]=='files' for c in page.call.call_args_list),0 if result=='wrong_tab' else 1)
                page.click.assert_not_called()

    def test_channels_timeout_only_suggests_viewing_verified_hidden_upload(self):
        pub=self.publisher()
        binding={**pub.binding('douyin'),'platform':'channels'}
        with pub.app.db_connection() as db:db.execute('INSERT INTO platform_bindings VALUES (?,?)',('channels',json.dumps(binding)))
        clip=Path(self.tmp.name).resolve()/'post.mp4'
        request=dict(platform='channels',media_type='video',files=[str(clip)])
        key=('channels',1)
        for case in ('hidden','no_match','unavailable','account','tab','route','risky','error','draft','enabled','file','manifest'):
            with self.subTest(case=case):
                pub.uploads.pop(key,None)
                clip.write_bytes(b'clip')
                page=Mock(platform='channels',client='client',tab_id=1)
                state={'clock':0,'sent':False}
                def call(action,**kwargs):
                    if action=='files':state['sent']=True
                    else:self.assertEqual(action,'evaluate')
                    return True
                def snap(**kw):
                    s=dict(url='https://channels.weixin.qq.com/platform/post/create',media_type='video',
                        ready=True,account='本人',account_id='test-account-1',risky=False,errors=[],
                        fields={'content':''},image_count=0,media=[],video=None,buttons=[dict(text='发表',disabled=True)])
                    if state['sent']:
                        if case=='account':s['account_id']='different'
                        if case=='tab':page.tab_id=2
                        if case=='route':s['url']+='/other'
                        if case=='risky':s['risky']=True
                        if case=='error':s['errors']=['官方上传失败']
                        if case=='draft':s['fields']['content']='其他草稿'
                        if case=='enabled':s['buttons'][0]['disabled']=False
                        if case=='file':clip.write_bytes(b'changed')
                        if case=='manifest':pub.uploads[key]['files']=['another.mp4']
                    return s
                page.call.side_effect=call;page.snapshot.side_effect=snap
                page.channels_hidden_upload_pending.return_value=case!='no_match'
                if case=='unavailable':page.channels_hidden_upload_pending.side_effect=RuntimeError('private-probe-error')
                def tick(seconds):state['clock']+=seconds*100
                with patch('platform_publishing.Page',return_value=page),patch('platform_publishing.time.sleep',side_effect=tick),patch('platform_publishing.time.monotonic',side_effect=lambda:state['clock']):
                    with self.assertRaises(ValueError) as error:pub.upload(request)
                message=str(error.exception)
                self.assertNotIn('private-probe-error',message)
                self.assertEqual('查看官方页' in message,case=='hidden')
                if case=='hidden':
                    self.assertGreaterEqual(state['clock'],300)
                    for word in ('时长','只重试这个平台','未点击发布'):self.assertIn(word,message)
                self.assertEqual(page.channels_hidden_upload_pending.call_count,int(case in ('hidden','no_match','unavailable')))
                self.assertTrue(pub.uploads[key]['pending'])
                self.assertEqual([c.args[0] for c in page.call.call_args_list],['evaluate','files'])
                page.click.assert_not_called();page.request_background_frame.assert_not_called()

    def test_channels_hidden_upload_probe_only_reads_on_the_original_session(self):
        from platform_bridge import Page,background_session
        page=Page(dict(platform='channels',client_id='client',tab_id=1))
        other=Page(dict(platform='channels',client_id='client',tab_id=2))
        with patch('platform_bridge.rpc',return_value=True) as rpc:
            self.assertFalse(page.channels_hidden_upload_pending())
            with background_session():
                page.background_input()
                self.assertFalse(other.channels_hidden_upload_pending())
                self.assertTrue(page.channels_hidden_upload_pending())
                self.assertTrue(rpc.call_args.kwargs['readOnly'])
                self.assertEqual(rpc.call_args.kwargs['tab_id'],1)
                rpc.return_value={'data':'private'}
                self.assertFalse(page.channels_hidden_upload_pending())
            self.assertEqual([c.args[2] for c in rpc.call_args_list],['background_begin','evaluate','evaluate','background_end'])

    def test_douyin_calendar_already_exiting_does_not_reopen_trigger_or_send_escape(self):
        pub=self.publisher()
        slot='2026-12-27 23:35'
        for result in ('closed','stuck','time_changed'):
            with self.subTest(result=result),patch('platform_publishing.time.sleep'):
                page=Mock(platform='douyin',client='client',tab_id=1)
                page.snapshot.return_value=self.snapshot
                state={'open':True,'time':slot,'finishes':0}
                def dom(action,**params):
                    if action=='exists':return state['open']
                    if action=='read_field':return state['time']
                    if action=='finish_douyin_calendar_exit':
                        self.assertEqual(params,dict(slot=slot,media_type='image'))
                        state['finishes']+=1
                        state['open']=result=='stuck'
                        if result=='time_changed':state['time']='2026-12-27 23:36'
                        return True
                    raise AssertionError(action)
                page.dom.side_effect=dom
                payload=dict(platform='douyin',media_type='image',publish_mode='scheduled',schedule_time=slot)
                if result=='closed':pub._close_douyin_calendar(page,payload)
                else:
                    with self.assertRaisesRegex(ValueError,'仍打开|时间字段发生变化'):
                        pub._close_douyin_calendar(page,payload)
                self.assertEqual(state['finishes'],1)
                page.call.assert_not_called();page.click.assert_not_called()

    def test_douyin_calendar_escape_closes_only_bound_publish_page_without_changing_2335(self):
        pub=self.publisher()
        page=Mock(platform='douyin',client='client',tab_id=1)
        page.snapshot.return_value={**self.snapshot,'media_type':'image',
            'url':'https://creator.douyin.com/creator-micro/content/post/image'}
        state={'open':True,'time':'2026-12-27 23:35'}
        def dom(action,**params):
            if action=='finish_douyin_calendar_exit':return False
            if action=='exists' and params.get('selector')=='.semi-datepicker':return state['open']
            if action=='read_field' and params.get('field')=='schedule_time':return state['time']
            raise AssertionError((action,params))
        def send(action,**params):
            self.assertEqual((action,params),('key',{'key':'Escape'}))
            state['open']=False
            return True
        page.dom.side_effect=dom;page.call.side_effect=send
        pub._close_douyin_calendar(page,{'platform':'douyin','media_type':'image',
                                         'publish_mode':'scheduled','schedule_time':'2026-12-27 23:35'})
        self.assertFalse(state['open'])
        self.assertEqual(state['time'],'2026-12-27 23:35')
        page.call.assert_called_once_with('key',key='Escape')
        page.click.assert_not_called()

    def test_douyin_calendar_one_exact_trigger_click_fallback_closes_after_escape_noop(self):
        pub=self.publisher()
        page=Mock(platform='douyin',client='client',tab_id=1)
        page.snapshot.return_value={**self.snapshot,'media_type':'image',
            'url':'https://creator.douyin.com/creator-micro/content/post/image'}
        state={'open':True,'time':'2026-12-27 23:35'}
        def dom(action,**params):
            if action=='finish_douyin_calendar_exit':return False
            if action=='exists' and params.get('selector')=='.semi-datepicker':return state['open']
            if action=='read_field' and params.get('field')=='schedule_time':return state['time']
            raise AssertionError((action,params))
        def click(**locator):
            self.assertEqual(locator,{'field':'schedule_time'})
            state['open']=False
        page.dom.side_effect=dom;page.click.side_effect=click
        page.call.return_value=True
        pub._close_douyin_calendar(page,{'platform':'douyin','media_type':'image',
                                         'publish_mode':'scheduled','schedule_time':'2026-12-27 23:35'})
        self.assertFalse(state['open'])
        self.assertEqual(state['time'],'2026-12-27 23:35')
        page.call.assert_called_once_with('key',key='Escape')
        page.click.assert_called_once_with(field='schedule_time')

    def test_douyin_calendar_time_change_after_escape_stops_before_trigger_click(self):
        pub=self.publisher()
        page=Mock(platform='douyin',client='client',tab_id=1)
        page.snapshot.return_value={**self.snapshot,'media_type':'image',
            'url':'https://creator.douyin.com/creator-micro/content/post/image'}
        state={'open':True,'time':'2026-12-27 23:35','reads':0}
        def dom(action,**params):
            if action=='finish_douyin_calendar_exit':return False
            if action=='exists' and params.get('selector')=='.semi-datepicker':return state['open']
            if action=='read_field' and params.get('field')=='schedule_time':
                state['reads']+=1
                return '2026-12-27 23:36' if state['reads']>=2 else state['time']
            raise AssertionError((action,params))
        page.dom.side_effect=dom;page.call.return_value=True
        with self.assertRaisesRegex(ValueError,'时间字段发生变化'):
            pub._close_douyin_calendar(page,{'platform':'douyin','media_type':'image',
                                             'publish_mode':'scheduled','schedule_time':'2026-12-27 23:35'})
        page.call.assert_called_once_with('key',key='Escape')
        page.click.assert_not_called()

    def test_douyin_calendar_refuses_wrong_bound_publish_url_before_escape(self):
        pub=self.publisher()
        page=Mock(platform='douyin',client='client',tab_id=1)
        page.snapshot.return_value={**self.snapshot,'media_type':'image',
            'url':'https://creator.douyin.com/creator-micro/content/post/video'}
        with self.assertRaisesRegex(ValueError,'地址不匹配'):
            pub._close_douyin_calendar(page,{'platform':'douyin','media_type':'image',
                                             'publish_mode':'scheduled','schedule_time':'2026-12-27 23:35'})
        page.call.assert_not_called();page.click.assert_not_called()

    def _outside_calendar(self,pub,mode):
        slot='2026-12-29 07:35'
        payload={**self.payload,'visibility':'public','publish_mode':'scheduled','schedule_time':slot}
        snap={**self.snapshot,'calendar_document':123.5,'risky':False,
              'fields':{**self.snapshot['fields'],'schedule_time':slot},
              'radios':['公开','不允许','不同时发布','定时发布']}
        state=dict(open=True,entry=mode=='both_frames',exit=False,blur=0)
        page=Mock(platform='douyin',client='client',tab_id=1)
        page.snapshot.side_effect=lambda **kw:dict(snap)
        page.douyin_calendar_entry.side_effect=lambda slot:123.5 if state['entry'] else None
        def dom(action,**kw):
            if action=='read_field':return snap['fields']['schedule_time']
            if action=='exists':return state['open']
            if action=='finish_douyin_calendar_exit':return state['exit']
            if action!='blur_douyin_calendar':raise AssertionError(action)
            self.assertEqual(kw,dict(slot=slot,media_type='image',document=123.5))
            state['blur']+=1
            if mode=='reject':raise RuntimeError('遮挡')
            if mode=='changed':snap['fields']={**snap['fields'],'schedule_time':'2026-12-29 07:36'}
            if mode=='copy':snap['fields']={**snap['fields'],'title':'其他'}
            if mode=='media':snap['media']=['different']
            if mode=='account':snap['account_id']='other'
            if mode=='page':snap['calendar_document']=987.5
            if mode=='alert':snap['errors']=['有提示']
            if mode=='radio':snap['radios']=['公开','不允许','不同时发布','立即发布']
            state['exit']=mode in ('both_frames','exit','stuck_exit')
            state['open']=state['exit'] or mode=='stuck'
            return mode!='unreadable'
        def render(reason,kind,**kw):
            if reason=='calendar_entry':state['entry']=False
            elif reason=='calendar':state['open']=mode=='stuck_exit'
            else:raise AssertionError(reason)
        def trigger(**kw):
            self.assertEqual(kw,dict(field='schedule_time'))
            if mode=='before_page':snap['calendar_document']=321
            if mode=='before_risk':snap['risky']=True
            if mode=='before_radio':snap['radios']=snap['radios']+['立即发布']
            if mode=='before_media':snap['media']=['different']
            if mode=='before_copy':snap['fields']={**snap['fields'],'title':'其他'}
            if mode=='before_alert':snap['errors']=['有提示']
        page.dom.side_effect=dom;page.click.side_effect=trigger;page.request_background_frame.side_effect=render
        with patch('platform_publishing.time.sleep'),patch.object(pub,'_halt'):
            if mode in ('closed','exit','both_frames'):
                pub._close_douyin_calendar(page,payload)
                self.assertFalse(state['open'])
                self.assertEqual(snap['fields']['schedule_time'],slot)
            else:
                with self.assertRaises(ValueError):pub._close_douyin_calendar(page,payload)
        self.assertEqual(state['blur'],0 if mode.startswith('before_') else 1)
        frames=[c.args[0] for c in page.request_background_frame.call_args_list]
        self.assertEqual(frames,{'both_frames':['calendar_entry','calendar'],'exit':['calendar'],'stuck_exit':['calendar']}.get(mode,[]))
        page.click.assert_called_once_with(field='schedule_time')
        page.call.assert_called_once_with('key',key='Escape')

    def test_douyin_outside_title_blur_then_exit_only_once(self):
        pub=self.publisher()
        for mode in ('closed','exit','both_frames'):
            with self.subTest(mode=mode):self._outside_calendar(pub,mode)

    def test_douyin_outside_title_requires_exact_draft_account_and_actual_close(self):
        pub=self.publisher()
        for mode in ('before_page','before_risk','before_radio','before_media','before_copy','before_alert',
                     'reject','changed','copy','media','account','page','alert','radio','stuck','stuck_exit','unreadable'):
            with self.subTest(mode=mode):self._outside_calendar(pub,mode)

    def test_douyin_frozen_video_needs_the_bound_identity_ready_preview_and_clean_redraw(self):
        pub=self.publisher()
        slot='2026-12-29 09:20'
        path=Path(self.tmp.name)/'video.mp4'
        draft={**self.payload,'files':[str(path)],'media_type':'video','visibility':'public',
               'schedule_time':slot,'publish_mode':'scheduled'}
        for mode in ('ok','upload','notice','changed','wrong_media','different_document','warning','challenge',
                     'changed_copy','unknown','other_page','wrong_operator','disabled','file_changed','attempted'):
            with self.subTest(mode=mode),patch('platform_publishing.time.sleep'),patch.object(pub,'_halt'):
                path.write_bytes(b'video')
                before={**self.snapshot,'calendar_document':123.5,'risky':mode=='challenge','media_type':'video',
                  'url':'https://creator.douyin.com/creator-micro/content/post/video',
                  'radios':['公开','不允许','不同时发布','定时发布'],'errors':['警告'] if mode=='warning' else [],
                  'fields':{**self.snapshot['fields'],'schedule_time':slot},
                  'video':dict(src='blob:original',duration=None),'media':[],'image_count':0,
                  'buttons':[dict(text='发布',disabled=mode=='disabled')]}
                pub.uploads[('douyin',1)]=dict(files=draft['files'],stats=file_stats(draft['files']),
                     media=media_stamp(before),pending=mode=='upload')
                if mode=='file_changed':path.write_bytes(b'other')
                if mode=='other_page':before['url']=self.snapshot['url']
                if mode=='wrong_operator':before['account_id']='changed'
                if mode=='attempted':
                    with pub.app.db_connection() as db:
                        db.execute("INSERT INTO platform_attempts VALUES (?,?,?)",(pub.submission_key(draft,pub.binding('douyin')),'prior',1))
                state=dict(rendered=False,opened=True)
                page=Mock(platform='douyin',client='client',tab_id=1)
                def inspect(slot,kind,*,after=None):
                    self.assertEqual((slot,kind),('2026-12-29 09:20','video'))
                    if not state['rendered']:return 123.5
                    self.assertEqual(after,123.5)
                    if mode=='notice':raise ValueError('成功提示未消退')
                    return None if mode=='unknown' else 123.5
                def render(reason,kind,**kw):
                    self.assertEqual((reason,kind,kw),('calendar_entry','video',dict(slot=slot,document=123.5)))
                    state['rendered']=True
                    if mode=='changed':before['fields']={**before['fields'],'schedule_time':'2026-12-29 09:21'}
                    if mode=='wrong_media':before['video']=dict(src='blob:other',duration=None)
                    if mode=='different_document':before['calendar_document']=124.5
                    if mode=='changed_copy':before['fields']={**before['fields'],'title':'changed'}
                    return True
                def key(action,**kw):
                    self.assertTrue(state['rendered'])
                    self.assertEqual((action,kw),('key',dict(key='Escape')))
                    state['opened']=False
                page.dom.side_effect=lambda action,**kw:state['opened'] if action=='exists' else slot if action=='read_field' else False
                page.snapshot.side_effect=lambda **kw:dict(before)
                page.call.side_effect=key
                page.douyin_calendar_entry.side_effect=inspect
                page.request_background_frame.side_effect=render
                if mode=='ok':
                    pub._close_douyin_calendar(page,draft)
                    page.call.assert_called_once_with('key',key='Escape')
                else:
                    with self.assertRaises(ValueError):pub._close_douyin_calendar(page,draft)
                    page.call.assert_not_called()
                self.assertEqual(page.request_background_frame.call_count,
                    int(mode in ('ok','notice','changed','wrong_media','different_document','changed_copy','unknown')))
                page.click.assert_not_called()

    def test_bound_video_frame_is_discarded_before_checking_the_upload_notice(self):
        from platform_bridge import Page,background_session
        for mode in ('clean','cleared','pending','other_doc','bad','wrong_slot','login','no_frame'):
            with self.subTest(mode=mode),background_session(),patch('platform_bridge.time.sleep'):
                events=[]
                def rpc(client,platform,action,**kw):
                    self.assertEqual((client,platform,kw.get('tab_id')),('client','douyin',1))
                    events.append(action)
                    if action=='screenshot':return {} if mode=='no_frame' else {'data':'discard-only'}
                    if action=='evaluate':
                        self.assertTrue(kw.get('readOnly'))
                        if 'douyin_video_calendar' in kw['expression']:
                            if mode=='login':return False
                            if 'screenshot' not in events:return 123.5
                            if mode=='bad':return False
                            if mode=='wrong_slot':raise RuntimeError('wrong slot')
                            if mode=='other_doc':return 456
                            if mode=='pending' or (mode=='cleared' and events.count('evaluate')==3):return 'waiting'
                        return 123.5
                    return True
                with patch('platform_bridge.rpc',side_effect=rpc):
                    page=Page(dict(platform='douyin',client_id='client',tab_id=1))
                    page.background_input()
                    def inspect():
                        page.request_background_frame('calendar_entry','video',slot='2026-12-29 09:20',document=123.5)
                        return page.douyin_calendar_entry('2026-12-29 09:20','video',after=123.5)
                    if mode in ('clean','cleared'):self.assertEqual(inspect(),123.5)
                    else:
                        with self.assertRaises(ValueError) as failure:inspect()
                        self.assertNotIn('discard-only',str(failure.exception))
                    self.assertEqual(events.count('screenshot'),int(mode!='login'))
                    self.assertFalse(set(events)-{'background_begin','evaluate','screenshot'})
                    if mode=='pending':self.assertEqual(events.count('evaluate'),8)

    def test_douyin_calendar_that_stays_open_never_claims_or_clicks_submit(self):
        from datetime import datetime,timedelta
        from platform_publishing import TZ
        import time
        from unittest.mock import Mock
        pub=self.publisher()
        when=(datetime.now(TZ)+timedelta(hours=3)).replace(minute=35,second=0,microsecond=0)
        slot=when.strftime('%Y-%m-%d %H:%M')
        payload=validate({**self.payload,'visibility':'public','publish_mode':'scheduled','schedule_time':slot})
        binding=pub.binding('douyin');token='calendar-open-receipt'
        with pub.app.db_connection() as db:
            db.execute('INSERT INTO platform_receipts (id,platform,payload,binding,checks,media,status,created_at) VALUES (?,?,?,?,?,?,?,?)',
                (token,'douyin',json.dumps(payload),json.dumps(binding),'[]',
                 json.dumps({'images':['blob:one'],'video':''}),'verified',time.time()))
        page=Mock(platform='douyin',client='client',tab_id=1)
        page.snapshot.return_value={**self.snapshot,'url':'https://creator.douyin.com/creator-micro/content/post/image',
            'media_type':'image','fields':{**self.snapshot['fields'],'schedule_time':slot},
            'radios':['公开','不允许','不同时发布','定时发布'],
            'buttons':[{'text':'发布','disabled':False}]}
        page.dom.side_effect=lambda action,**params: True if action=='exists' else slot if action=='read_field' else False
        page.call.return_value=True
        with patch('platform_publishing.Page',return_value=page),patch('platform_publishing.wait_submit_ready',return_value=page.snapshot.return_value),patch('platform_publishing.time.sleep'):
            with self.assertRaisesRegex(ValueError,'日期面板仍打开'):
                pub.submit({'receipt':token})
        page.call.assert_called_once_with('key',key='Escape')
        page.click.assert_called_once_with(field='schedule_time')
        with pub.app.db_connection() as db:
            self.assertEqual(db.execute('SELECT status FROM platform_receipts WHERE id=?',(token,)).fetchone()[0],'verified')
            self.assertEqual(db.execute('SELECT COUNT(*) FROM platform_attempts').fetchone()[0],0)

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

    def test_douyin_native_permission_conflicts_precede_play_counts_and_labels(self):
        pub=self.publisher()
        private=dict(is_private=True,self_see=True,private_status=1)
        public=dict(is_private=False,self_see=False,private_status=0)
        cases=[
            ('public',private,'播放 0','unknown'),
            ('public',private,'公开\n已发布','unknown'),
            ('private',public,'私密\n播放量 13','unknown'),
            ('private',private,'公开\n已发布','unknown'),
            ('private',private,'公开，私密\n播放 0','unknown'),
            ('private',private,'仅自己可见、公开可见\n播放 7','unknown'),
            ('public',public,'私密\n已发布','unknown'),
            ('friends',private,'好友可见\n播放 0','unknown'),
            ('private',{**private,'self_see':False},'私密\n已发布','unknown'),
            ('public',{**public,'private_status':1},'播放量 13','unknown'),
            ('private',{'private_status':1},'播放 0','unknown'),
            ('private',{**private,'private_status':True},'播放 0','unknown'),
            ('private',{**private,'is_private':1},'播放 0','unknown'),
            ('public',None,'播放 0','unknown'),
            ('private',private,'','submitted'),
            ('public',public,'','submitted'),
            ('private',private,'审核中\n播放 0','submitted'),
            ('private',private,'播放量 13','published'),
            ('public',public,'播放量 13','published'),
        ]
        with patch('platform_publishing.Page') as P:
            page=P.return_value
            page.snapshot.return_value=self.snapshot
            for scope,native,label,expected in cases:
                with self.subTest(scope=scope,native=native,label=label):
                    row=dict(title=self.payload['title'],description=self.payload['content'],
                             id='same-work',text=label,created_at=1001,native_status=141,
                             native_visibility=native)
                    page.dom.return_value=[row]
                    result=pub.read_result('douyin',{**self.payload,'visibility':scope},1000)
                    self.assertEqual(result['status'],expected)
                    self.assertEqual(result['work_id'],'same-work')
                    if expected=='unknown':self.assertIn('可见范围',result['message'])
            page.click.assert_not_called()
        self.assertEqual(self.file.read_bytes(),b'media')

    def assert_douyin_visibility(self,pub,page,row):
        # 保留只显示发布状态或播放数的原卡片。它不能证明私密，但仍能确认公开任务。
        page.dom.return_value=[row]
        missing=pub.read_result('douyin',self.payload,1000)
        self.assertEqual(missing['status'],'unknown')
        self.assertEqual(missing['work_id'],row['id'])
        self.assertIn('可见范围',missing['message'])
        self.assertEqual(self.file.read_bytes(),b'media')
        public={**self.payload,'visibility':'public'}
        self.assertEqual(pub.read_result('douyin',public,1000)['status'],'published')
        def labeled(label):
            return {**row,'status_source':'label','status_text':label+'\n'+row['status_text'],
                    'text':row['text']+'\n'+label}
        for label in ('公开','好友可见','仅自己可见\n公开'):
            with self.subTest(label=label):
                page.dom.return_value=[labeled(label)]
                self.assertEqual(pub.read_result('douyin',self.payload,1000)['status'],'unknown')
                self.assertEqual(self.file.read_bytes(),b'media')
        page.dom.return_value=[labeled('仅自己可见')]
        self.assertEqual(pub.read_result('douyin',public,1000)['status'],'unknown')
        result=pub.read_result('douyin',self.payload,1000)
        page.click.assert_not_called()
        return result

    def test_native_combined_douyin_title_reconciles_verified_work_id(self):
        pub=self.publisher()
        row=dict(title='原始标题。第一行。第二行。 #摄影',text='原始标题。第一行。第二行。 #摄影\n已发布',id='actual-id',created_at=1001,status_text='已发布')
        with patch('platform_publishing.Page') as P,patch('platform_publishing.rpc') as rpc:
            P.return_value.snapshot.return_value=self.snapshot
            result=self.assert_douyin_visibility(pub,P.return_value,row)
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
        with patch('platform_publishing.Page') as P,patch('platform_publishing.time.sleep'), \
             patch.object(pub,'_work_tab',return_value=(P.return_value,None,5)):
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
        with patch('platform_publishing.Page') as P,patch('platform_publishing.rpc') as rpc, \
             patch('platform_publishing.time.time',return_value=1002):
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
        url='https://creator.douyin.com/creator-micro/content/manage'
        pub._save_tab('douyin','manage',5)
        row=dict(title='原始标题',description=self.payload['content'],text='已发布',id='new',created_at=1001,status_text='已发布')
        publish=Mock()
        publish.snapshot.return_value={**self.snapshot,'url':url}
        publish.dom.return_value=[]
        manager=Mock(platform='douyin',client='client',tab_id=5)
        manager.snapshot.return_value=dict(url=url,account='本人',account_id='test-account-1')
        manager.dom.return_value=[row]
        probe=dict(path='/creator-micro/content/manage',state='complete')
        manager.call.side_effect=[1000,{**probe,'timeOrigin':1000},{**probe,'timeOrigin':2000}]
        tab=dict(platform='douyin',client_id='client',id=5,url=url)
        with patch('platform_publishing.Page',side_effect=[publish,manager]),patch('platform_publishing.time.sleep'), \
             patch.object(pub,'_tabs',return_value=[tab]),patch('platform_publishing.rpc') as rpc:
            result=pub.read_result('douyin',self.payload,1000)
        self.assertEqual(result['work_id'],'new')
        self.assertEqual(manager.call.call_count,3)  # 先导航，再等旧文档被替换。
        self.assertEqual(sum('location.replace' in c.kwargs['expression'] for c in manager.call.call_args_list),1)
        rpc.assert_not_called()
        publish.call.assert_not_called()
        publish.click.assert_not_called()
        manager.click.assert_not_called()

    def test_due_receipts_use_fresh_manager_and_keep_original_work_id(self):
        pub,_=self.channels_publisher()
        when='2026-12-14 02:00'
        target=int(datetime.fromisoformat(when).replace(tzinfo=TZ).timestamp())
        attempted=target-10800
        item=dict(title='原始标题',description=self.payload['content'],id='original',created_at=attempted)
        for platform,kind,url in [
            ('douyin','image','https://creator.douyin.com/creator-micro/content/manage'),
            ('channels','image','https://channels.weixin.qq.com/platform/post/finderNewLifePostList'),
            ('channels','video','https://channels.weixin.qq.com/platform/post/list'),
        ]:
            with self.subTest(platform=platform,kind=kind):
                payload={**self.payload,'platform':platform,'media_type':kind,'visibility':'public',
                         'publish_mode':'scheduled','schedule_time':when,
                         'verified_slot':target,'expected_work_id':'original'}
                publish,manager=Mock(),Mock()
                publish.snapshot.return_value={**self.snapshot,'url':url}
                publish.dom.return_value=[{**item,'text':'将于'+when+'发表'}]
                manager.snapshot.return_value={**self.snapshot,'url':url}
                with patch.object(pub,'page',return_value=publish),patch('platform_publishing.time.sleep'), \
                     patch('platform_publishing.time.time',return_value=target+1), \
                     patch.object(pub,'_work_tab',return_value=(manager,None,5)) as work:
                    manager.dom.return_value=[{**item,'text':'已发布'}]
                    self.assertEqual(pub.read_result(platform,payload,attempted)['status'],'published')
                    work.assert_called_once_with(platform,'client',url,'manage',allow_user_tab=False)
                    manager.dom.return_value=[{**item,'text':'已发布','id':'other'}]
                    mismatch=pub.read_result(platform,payload,attempted)
                    self.assertEqual(mismatch['status'],'unknown')
                    self.assertIn('编号与原编号不同',mismatch['message'])
                    self.assertNotIn('work_id',mismatch)
                    diagnostic_id='export/ABC_dE-fG1234'
                    candidate={**item,'text':'2026年12月14日 02:00','id':diagnostic_id}
                    manager.dom.return_value=[candidate]
                    diagnostic=pub.read_result(platform,payload,attempted)
                    self.assertEqual(diagnostic['status'],'unknown')
                    self.assertNotIn('work_id',diagnostic)
                    self.assertEqual(diagnostic_id in diagnostic['match_issue'],
                                     platform=='channels' and kind=='image')
                    for ambiguous in ([candidate,candidate],[{**candidate,'text':'已发表'}],
                                      [{**candidate,'text':'2026年12月14日 02:01'}],
                                      [{**candidate,'id':diagnostic_id+'?extra=1'}]):
                        manager.dom.return_value=ambiguous
                        diagnostic=pub.read_result(platform,payload,attempted)
                        self.assertEqual(diagnostic['status'],'unknown')
                        self.assertNotIn('work_id',diagnostic)
                        self.assertNotIn('候选号',diagnostic['match_issue'])
                    for overrides,reason in [({'id':''},'未读到编号'),({'title':'其他'},'标题或正文'),
                                             ({'text':'发布于2026年12月14日 02:01'},'时间未通过')]:
                        manager.dom.return_value=[{**item,'text':'已发布',**overrides}]
                        mismatch=pub.read_result(platform,payload,attempted)
                        self.assertEqual(mismatch['status'],'unknown')
                        self.assertIn(reason,mismatch['message'])
                        self.assertNotIn('work_id',mismatch)
                    manager.dom.return_value=[{**item,'text':'将于'+when+'发表'}]
                    self.assertEqual(pub.read_result(platform,payload,attempted)['status'],'scheduled')
                    manager.snapshot.return_value={**self.snapshot,'url':url,'account_id':'other'}
                    with self.assertRaisesRegex(ValueError,'账号'):
                        pub.read_result(platform,payload,attempted)
                publish.call.assert_not_called()
                publish.click.assert_not_called()
                manager.click.assert_not_called()

    def test_management_refresh_skips_drafts_active_tabs_and_personal_tabs(self):
        pub=self.publisher()
        url='https://creator.douyin.com/creator-micro/content/manage'
        personal=dict(platform='douyin',client_id='client',id=8,url=url)
        for change in [{'url':self.snapshot['url']},{'active':True},{'id':1}]:
            with self.subTest(change=change):
                former={**personal,'id':5,**change}
                pub._save_tab('douyin','manage',former['id'])
                with patch.object(pub,'_tabs',return_value=[personal,former]),patch('platform_publishing.time.sleep'), \
                     patch('platform_publishing.rpc',return_value={'id':9}) as rpc, \
                     patch('platform_publishing.Page',side_effect=lambda b:Mock(tab_id=b['tab_id'],platform='douyin',client='client')) as pages:
                    _,_,tab=pub._work_tab('douyin','client',url,'manage',allow_user_tab=False)
                self.assertEqual(tab,9)
                rpc.assert_called_once_with('client','douyin','open_background',url=url)
                self.assertNotIn(8,[call.args[0]['tab_id'] for call in pages.call_args_list])

    def test_douyin_work_with_play_data_counts_as_published(self):
        pub=self.publisher()
        row=dict(title='原始标题。第一行。第二行。#摄影',description=self.payload['content'],text='原始标题。第一行。第二行。#摄影 2026年12月13日 21:34 播放 13',id='new',created_at=1001,status_text='播放 13')
        with patch('platform_publishing.Page') as P,patch('platform_publishing.time.sleep'):
            page=P.return_value
            page.snapshot.return_value={**self.snapshot,'url':'https://creator.douyin.com/creator-micro/content/manage'}
            result=self.assert_douyin_visibility(pub,page,row)
            self.assertEqual(result['status'],'published')
            self.assertEqual(result['work_id'],'new')

    def test_unrelated_or_unidentifiable_work_remains_unknown(self):
        pub=self.publisher()
        row=dict(title='原始标题',text='已发布',description=self.payload['content'],id='new',created_at=1001,status_text='已发布')
        for change in ({'id':''},{'created_at':0},{'created_at':100000},{'description':'其他正文'}):
            with self.subTest(change=change),patch('platform_publishing.Page') as P,patch('platform_publishing.time.sleep'), \
                 patch.object(pub,'_work_tab',return_value=(P.return_value,None,5)):
                page=P.return_value
                page.snapshot.return_value={**self.snapshot,'url':'https://creator.douyin.com/creator-micro/content/manage'}
                page.dom.return_value=[{**row,**change}]
                self.assertEqual(pub.read_result('douyin',self.payload,1000)['status'],'unknown')



class ChannelsAlbumReceiptTests(unittest.TestCase):
    """Only local frozen media, a temporary ledger and synthetic official cards."""
    def setUp(self):
        import distribution_service
        from PIL import Image
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        root=Path(self.tmp.name).resolve()
        class App:
            BROWSER_LOCK=threading.RLock()
            def active_profile_dir(self):return 'studio'
            def bridge_client(self,profile):return 'bridge'
            @contextlib.contextmanager
            def db_connection(self):
                db=sqlite3.connect(root/'local.sqlite3')
                try:yield db;db.commit()
                finally:db.close()
        self.app=App()
        self.pub=Publisher(self.app);self.pub.init()
        self.service=distribution_service.DistributionService(self.app,self.pub)
        self.binding=dict(platform='channels',profile_dir='studio',account_id='author-1',account='本人',client_id='bridge',tab_id=5)
        self.url='https://channels.weixin.qq.com/platform/post/finderNewLifePostList'
        self.slot='2026-12-28 00:55'
        self.target=int(datetime.fromisoformat(self.slot).replace(tzinfo=TZ).timestamp())
        self.attempt=self.target-8200
        self.now=self.target-1800
        files=[]
        for i in range(5):
            path=root/f'photo-{i}.png';Image.new('RGB',(21+i,31+i),(i,20,45)).save(path);files.append(str(path))
        self.task=dict(platform='channels',media_type='image',files=files,title='晨曦',content='山间\n云海',
                       tags=['自然'],visibility='public',declaration='无需标注',publish_mode='scheduled',schedule_time=self.slot)
        stats=file_stats(files)
        media=[dict(uuid=f'11111111-1111-4111-8111-11111111111{i}',size=s[1],width=21+i,height=31+i)
               for i,s in enumerate(stats)]
        self.card=dict(id='export/fixture_schedule',title='晨曦',description='',native_status=1,created_at=self.attempt+4,
                       text='晨曦\n将于2026年12月28日 00:55发表\n修改并重新发表\n删除',status_source='card',
                       album=dict(title='晨曦',caption='晨曦\n山间\n云海 #自然',topics=['#自然'],visible_type=1,
                                  effective_time=self.target,media=media))
        self.rows=[self.card]
        self.manager=Mock()
        self.manager.dom.side_effect=lambda action,**kw:self.rows
        self.manager.snapshot.return_value=dict(url=self.url,account_id='author-1',account='本人',risky=False,errors=[])
        self.enterContext(patch.object(self.pub,'page',return_value=self.manager))
        self.enterContext(patch.object(self.pub,'_work_tab',return_value=(self.manager,None,6)))
        self.enterContext(patch('platform_publishing.time.sleep'))
        self.enterContext(patch('platform_publishing.time.time',side_effect=lambda:self.now))
        self.render=dict(outputs=[dict(sha256=s[-1]) for s in stats],originals=[dict(sha256=s[-1]) for s in stats])
        with self.app.db_connection() as db:
            self.pub._save_binding(db,self.binding)
            db.execute("INSERT INTO distribution_batches (id,request_id,profile,state,created_at,updated_at) VALUES ('batch','request','studio','submitted',?,?)",(self.attempt,self.attempt))
            db.execute("INSERT INTO distribution_steps VALUES ('batch','channels',?,?,'submitted','token','',?)",
                       (json.dumps(self.task),json.dumps(self.binding),self.attempt))
            db.execute("INSERT INTO distribution_renders VALUES ('batch',?)",(json.dumps(self.render),))
            for s in stats:db.execute("INSERT INTO media_claims VALUES ('studio','channels',?,'batch:batch')",(s[-1],))
            checks=[dict(field=k,ok=True,expected=v,actual=v) for k,v in [
                ('标题','晨曦'),('正文与换行','山间\n云海 #自然'),('已识别话题',['#自然']),('图片数量',5),
                ('北京时间',self.slot),('视频号定时选中日期',self.slot[:10]),('视频号定时选中小时','00'),
                ('视频号定时选中分钟','55'),('视频号定时面板已收起',True)]]
            db.execute("INSERT INTO platform_receipts VALUES ('token','channels',?,?,?,'{}','submitted',?,'')",
                       (json.dumps(self.task),json.dumps(self.binding),json.dumps(checks),self.attempt-90))
            db.execute("INSERT INTO platform_attempts VALUES (?,'token',?)",(self.pub.submission_key(self.task,self.binding),self.attempt))

    def check(self):
        return self.service.reconcile('batch','channels')['batches'][0]['steps'][0]


    def _synthetic_album_dimensions(self, filespec):
        """Rebuild only this temporary fixture, never a real photo or ledger."""
        from PIL import Image
        root=Path(self.tmp.name).resolve()
        files=[];media=[]
        for i,(size,w,h,shown_w,shown_h) in enumerate(filespec):
            path=root/f'card-{i}.png'
            Image.new('RGB',(w,h),(i,20,45)).save(path)
            self.assertLess(path.stat().st_size,size)
            # Match the observed byte counts while using wholly synthetic pixels.
            with path.open('ab') as f:f.truncate(size)
            files.append(str(path))
            media.append(dict(uuid=f'11111111-1111-4111-8111-11111111111{i}',size=size,width=shown_w,height=shown_h))
        self.task['files']=files
        self.card['album']['media']=media
        digests=[stat[-1] for stat in file_stats(files)]
        self.assertEqual(len(set(digests)),len(media))
        self.render['outputs']=self.render['originals']=[dict(sha256=value) for value in digests]
        with self.app.db_connection() as db:
            db.execute("DELETE FROM media_claims WHERE owner='batch:batch'")
            db.executemany("INSERT INTO media_claims VALUES ('studio','channels',?,'batch:batch')",[(s,) for s in digests])
            db.execute("UPDATE distribution_steps SET payload=? WHERE batch_id='batch'",(json.dumps(self.task),))
            db.execute("UPDATE distribution_renders SET render=? WHERE batch_id='batch'",(json.dumps(self.render),))
            checks=json.loads(db.execute("SELECT checks FROM platform_receipts WHERE id='token'").fetchone()[0])
            for check in checks:
                if check['field']=='图片数量':check['actual']=check['expected']=len(media)
            db.execute("UPDATE platform_receipts SET payload=?,checks=? WHERE id='token'",
                       (json.dumps(self.task),json.dumps(checks)))
            db.execute("UPDATE platform_attempts SET fingerprint=? WHERE receipt='token'",
                       (self.pub.submission_key(self.task,self.binding),))
        return digests

    _portrait_fixture=((487916,1242,1652,1242,1652),(1066549,1536,2304,1365,2048),
                       (1074958,1536,2304,1365,2048),(987540,1536,2086,1508,2048),
                       (1074572,1537,2328,1352,2048),(1003904,1536,2132,1475,2048))

    def test_portrait_2048_ordered_six_match_reservation_and_publication(self):
        import distribution_service
        digests=self._synthetic_album_dimensions(self._portrait_fixture)
        step=self.check()
        self.assertEqual(step['state'],'scheduled',step['message'])
        proof=step['result']['reservation']
        self.assertEqual(proof['dimension_rule'],'portrait_2048_floor')
        self.assertEqual(proof['frozen_dimensions'],[[w,h] for _,w,h,_,_ in self._portrait_fixture])
        self.assertEqual(proof['frozen_sha256'],digests)
        self.assertEqual(proof['media'],self.card['album']['media'])
        self.assertEqual(proof['work_id'],self.card['id'])
        self.assertEqual(proof['verified_slot'],self.target)
        self.assertEqual(self.check()['result']['reservation'],proof)
        self.service=distribution_service.DistributionService(self.app,self.pub)
        self.now=self.target+120
        row=self.posted_card()
        self.rows=[row]
        row['album']['media'][2]['width']+=1
        self.assertNotEqual(self.check()['state'],'published')
        self.assertEqual(self.check()['result']['reservation'],proof)
        row['album']['media'][2]['width']-=1
        step=self.check()
        self.assertEqual(step['state'],'published',step['message'])
        result=step['result']
        self.assertEqual(result['work_id'],self.card['id'])
        self.assertEqual(result['published_work_id'],row['id'])
        self.assertEqual(result['verified_slot'],self.target)
        self.assertEqual(result['reservation'],proof)
        for name in ('media','frozen_sha256','account_id','receipt','verified_slot','dimension_rule','frozen_dimensions'):
            self.assertEqual(result['publication'][name],proof[name])
        self.manager.click.assert_not_called()

    _second_portrait_fixture=((260828,1242,1652,1242,1652),(2550072,4102,5470,1535,2048),
                              (3037994,4398,5863,1536,2048),(3306849,4715,6286,1536,2048),
                              (2526544,4092,5455,1536,2048),(2455435,3990,5321,1535,2048))

    def test_portrait_2048_second_album_requires_floor_before_and_after_publish(self):
        digests=self._synthetic_album_dimensions(self._second_portrait_fixture)
        step=self.check()
        self.assertEqual(step['state'],'scheduled',step['message'])
        proof=step['result']['reservation']
        self.assertEqual(proof['dimension_rule'],'portrait_2048_floor')
        self.assertEqual(proof['frozen_dimensions'],[[w,h] for _,w,h,_,_ in self._second_portrait_fixture])
        self.assertEqual(proof['frozen_sha256'],digests)
        self.assertEqual(proof['media'],self.card['album']['media'])
        self.assertEqual(self.check()['result']['reservation'],proof)
        self.now=self.target+120
        row=self.posted_card()
        self.rows=[row]
        for i in (1,5):
            row['album']['media'][i]['width']=1536
            invalid=self.check()
            self.assertNotEqual(invalid['state'],'published')
            self.assertNotIn('published_work_id',invalid['result'])
            self.assertEqual(invalid['result']['reservation'],proof)
            row['album']['media'][i]['width']=1535
        step=self.check()
        self.assertEqual(step['state'],'published',step['message'])
        result=step['result']
        self.assertEqual(result['reservation'],proof)
        self.assertEqual(result['work_id'],self.card['id'])
        self.assertEqual(result['published_work_id'],row['id'])
        self.assertEqual(result['verified_slot'],self.target)
        for key in ('dimension_rule','frozen_dimensions','media','frozen_sha256','receipt','account_id','verified_slot'):
            self.assertEqual(result['publication'][key],proof[key])
        self.manager.click.assert_not_called()

    def test_portrait_2048_second_album_rejects_rounding_up_either_or_both(self):
        self._synthetic_album_dimensions(self._second_portrait_fixture)
        m=self.card['album']['media']
        for a,b in ((1536,1535),(1535,1536),(1536,1536)):
            with self.subTest(widths=(a,b)):
                m[1]['width'],m[5]['width']=a,b
                self.assertNotIn('reservation',self.check()['result'])
        self.manager.click.assert_not_called()

    def test_portrait_2048_rejects_wrong_order_partial_scaling_and_small_changes(self):
        import copy
        self._synthetic_album_dimensions(self._portrait_fixture)
        original=copy.deepcopy(self.card['album']['media'])
        for mut in ('order','size','width','height','original','partial','uuid','small','swap'):
            with self.subTest(mut=mut):
                m=copy.deepcopy(original)
                if mut=='order':m[1],m[2]=m[2],m[1]
                if mut=='size':m[1]['size']+=1
                if mut=='width':m[3]['width']+=1
                if mut=='height':m[3]['height']-=1
                if mut=='original':m[0].update(width=1540,height=2048)
                if mut=='partial':m[1].update(width=1536,height=2304)
                if mut=='uuid':m[1]['uuid']=m[0]['uuid']
                if mut=='small':m[0]['width']-=1
                if mut=='swap':m[1].update(width=2048,height=1365)
                self.card['album']['media']=m
                self.assertNotIn('reservation',self.check()['result'])

    def test_portrait_2048_rejects_indistinguishable_metadata(self):
        self._synthetic_album_dimensions([(500000,1242,1652,1242,1652),
              (900000,1536,2304,1365,2048),(900000,1800,2700,1365,2048)])
        self.assertNotIn('reservation',self.check()['result'])

    def test_portrait_2048_accepts_only_integer_floor_width(self):
        # 1538*2048/2304 = 1367.111..., 1534*2048/2304 = 1363.555..., 1537*2048/4096 = 768.5
        self._synthetic_album_dimensions([(500000,1538,2304,1367,2048),
              (800000,1534,2304,1364,2048),(900000,1537,4096,769,2048)])
        m=self.card['album']['media']
        self.assertNotIn('reservation',self.check()['result'])
        m[1]['width']=1363
        self.assertNotIn('reservation',self.check()['result'])
        m[2]['width']=768
        self.assertIn('reservation',self.check()['result'])

    def test_portrait_2048_no_implicit_rotation_or_landscape_rescale(self):
        self._synthetic_album_dimensions([(500000,1242,1652,1242,1652),
              (800000,2304,1536,2048,1365),(900000,1536,2304,1365,2048)])
        self.assertNotIn('reservation',self.check()['result'])

    def test_portrait_2048_preserves_unscaled_originals_even_if_large(self):
        original=[(size,w,h,w,h) for size,w,h,_,_ in self._portrait_fixture]
        self._synthetic_album_dimensions(original)
        proof=self.check()['result']['reservation']
        self.assertEqual(proof['media'],self.card['album']['media'])

    def test_capture_before_due_preserved_across_empty_reads_and_restart(self):
        import distribution_service
        step=self.check()
        proof=step['result']['reservation']
        self.assertEqual(step['state'],'scheduled')
        self.assertEqual(proof['work_id'],self.card['id'])
        self.assertEqual(proof['receipt'],'token')
        self.assertEqual(proof['batch_id'],'batch')
        self.assertEqual(proof['account_id'],'author-1')
        self.assertEqual(proof['effective_time'],self.target)
        self.assertEqual(proof['verified_slot'],self.target)
        self.assertEqual(proof['shown_time'],'2026年12月28日 00:55')
        self.assertEqual(proof['caption'],self.card['album']['caption'])
        self.assertEqual(proof['topics'],['#自然'])
        self.assertEqual([m['uuid'] for m in proof['media']],[m['uuid'] for m in self.card['album']['media']])
        self.assertEqual(proof['frozen_sha256'],[s[-1] for s in file_stats(self.task['files'])])
        self.now+=30
        self.assertEqual(self.check()['result']['reservation'],proof)
        self.service=distribution_service.DistributionService(self.app,self.pub)
        self.rows=[]
        for _ in range(2):
            self.now+=60
            step=self.check()
            self.assertEqual(step['result']['reservation'],proof)
            self.assertEqual(step['result']['work_id'],self.card['id'])
            self.assertEqual(step['result']['verified_slot'],self.target)
            self.assertNotIn('published_work_id',step['result'])
            self.assertNotEqual(step['state'],'published')
        self.manager.click.assert_not_called()

    def test_existing_verified_schedule_can_add_missing_proof_without_changing_ids(self):
        with self.app.db_connection() as db:
            prior=dict(status='scheduled',work_id=self.card['id'],verified_slot=self.target)
            db.execute("INSERT INTO distribution_results VALUES ('batch','channels',?)",(json.dumps(prior),))
            db.execute("UPDATE distribution_steps SET state='scheduled'")
        result=self.check()['result']
        self.assertEqual(result['reservation']['work_id'],prior['work_id'])
        self.assertEqual(result['verified_slot'],prior['verified_slot'])

    def test_conflicting_evidence_for_same_schedule_never_replaces_the_original(self):
        proof=self.check()['result']['reservation']
        media=self.card['album']['media']
        media[0]['uuid'],media[1]['uuid']=media[1]['uuid'],media[0]['uuid']
        result=self.check()['result']
        self.assertEqual(result['reservation'],proof)
        self.assertTrue(result['reservation_conflict'])
        self.assertEqual(result['status'],'unknown')
        self.rows=[]
        self.assertTrue(self.check()['result']['reservation_conflict'])

    def test_malformed_mismatched_and_late_scheduled_cards_never_freeze(self):
        import copy
        for fault in ('caption','topic','wrong_slot','native_time','wrong_order','duplicate','missing',
                      'few','width','bytes','visibility','invalid_id','approval','late','duplicate_card'):
            with self.subTest(fault=fault):
                row=copy.deepcopy(self.card);album=row['album'];media=album['media']
                self.now=self.target-1200
                if fault=='caption':album['caption']=album['caption'].replace('间\n','间')
                if fault=='topic':album['topics']=[]
                if fault=='wrong_slot':row['text']=row['text'].replace('00:55','00:00')
                if fault=='native_time':album['effective_time']+=60
                if fault=='wrong_order':media.reverse()
                if fault=='duplicate':media[1]['uuid']=media[0]['uuid']
                if fault=='missing':media[0]['uuid']=''
                if fault=='few':del media[2:]
                if fault=='width':media[0]['width']+=1
                if fault=='bytes':media[4]['size']+=1
                if fault=='visibility':album['visible_type']=0
                if fault=='invalid_id':row['id']=''
                if fault=='approval':row['text']+='\n审核中'
                if fault=='late':self.now=self.target
                self.rows=[row,row] if fault=='duplicate_card' else [row]
                step=self.check()
                self.assertNotIn('reservation',step['result'])
                self.assertNotEqual(step['state'],'published')

    def test_missing_claim_or_changed_file_or_receipt_cannot_create_proof(self):
        paths=self.task['files']
        with self.app.db_connection() as db:
            db.execute("UPDATE platform_receipts SET status='unknown'")
        self.assertNotIn('reservation',self.check()['result'])
        with self.app.db_connection() as db:
            db.execute("UPDATE platform_receipts SET status='submitted'")
        original=Path(paths[0]).read_bytes()
        Path(paths[0]).write_bytes(b'changed')
        self.assertNotIn('reservation',self.check()['result'])
        Path(paths[0]).write_bytes(original)
        with self.app.db_connection() as db:db.execute("DELETE FROM media_claims")
        self.assertNotIn('reservation',self.check()['result'])


    def posted_card(self):
        import copy
        card=copy.deepcopy(self.card)
        card.update(id='export/fixture_published',created_at=self.target+17,album_total=1,
                    text='晨曦\n2026年12月28日 00:55\n0\n0\n0\n置顶\n分享\n评论管理\n修改描述和封面\n可见权限\n删除')
        card['album']['effective_time']=None
        return card

    def test_only_verified_album_transition_can_add_second_id_and_mark_both(self):
        import distribution_service
        proof=self.check()['result']['reservation']
        self.rows=[]
        self.now=self.target+300
        self.assertEqual(self.check()['result']['reservation'],proof)
        self.service=distribution_service.DistributionService(self.app,self.pub)
        published=self.posted_card()
        self.rows=[published]
        step=self.check()
        self.assertEqual(step['state'],'published',step.get('message'))
        result=step['result']
        self.assertEqual(result['work_id'],proof['work_id'])
        self.assertEqual(result['reservation'],proof)
        self.assertEqual(result['verified_slot'],self.target)
        self.assertEqual(result['published_work_id'],published['id'])
        self.assertEqual(result['publication']['media'],proof['media'])
        self.assertEqual(result['publication']['created_at'],self.target+17)
        self.assertEqual(result['publication']['shown_time'],'2026年12月28日 00:55')
        self.assertEqual(result['publication']['verified_slot'],self.target)
        self.assertEqual(result['publication']['list_count'],1)
        self.assertTrue(result['publication']['original_absent'])
        self.assertNotIn('receipt_warning',step)
        self.assertNotIn('_album',result)
        with self.app.db_connection() as db:
            marks=db.execute("SELECT evidence FROM published_marks WHERE batch='batch'").fetchall()
            self.assertEqual(len(marks),1)
            evidence=json.loads(marks[0][0])
            self.assertEqual(evidence['work_id'],proof['work_id'])
            self.assertEqual(evidence['published_work_id'],published['id'])
            self.assertEqual(evidence['receipt'],'token')
            self.assertEqual(db.execute('SELECT count(*) FROM media_claims').fetchone()[0],5)
        with self.assertRaises(ValueError):self.check()
        self.manager.click.assert_not_called()

    def test_incomplete_or_conflicting_album_transition_keeps_pinned_id_and_claims(self):
        import copy
        proof=self.check()['result']['reservation']
        for case in ('early','wrong_day','wrong_minute','wrong_timestamp','missing_display_time','new_schedule',
                     'duplicate_card','missing_total','incomplete_list','duplicate_title','missing_id',
                     'wrong_uuid','reordered','wrong_size','wrong_width','wrong_height','caption','wrong_topic',
                     'private','rejected','hidden','review','status_only','pending','changed_native','changing_list'):
            with self.subTest(case=case):
                self.now=self.target-1 if case=='early' else self.target+900
                row=self.posted_card()
                self.rows=[row]
                album=row['album']
                if case=='wrong_day':row['text']=row['text'].replace('28日','27日')
                if case=='wrong_minute':row['text']=row['text'].replace('00:55','00:54')
                if case=='wrong_timestamp':row['created_at']=self.target+60
                if case=='missing_display_time':row['text']='晨曦\n已发表\n分享\n评论管理'
                if case=='new_schedule':album['effective_time']=self.target
                if case=='duplicate_card':self.rows=[row,row];row['album_total']=2
                if case=='missing_total':row.pop('album_total')
                if case=='incomplete_list':row['album_total']=11
                if case=='duplicate_title':
                    row['album_total']=2
                    self.rows+=[{**row,'id':'export/fixture_second','album':None}]
                if case=='missing_id':row['id']=''
                if case=='wrong_uuid':album['media'][0]['uuid']='22222222-1111-4111-8111-111111111111'
                if case=='reordered':album['media'].reverse()
                if case in ('wrong_size','wrong_width','wrong_height'):album['media'][1][case[6:]]+=1
                if case=='caption':album['caption']=album['caption'].replace('间\n','间')
                if case=='wrong_topic':album['topics']=['#美食']
                if case=='private':album['visible_type']=2
                if case=='rejected':row['text']+='\n审核未通过'
                if case=='hidden':row['text']+='\n已隐藏'
                if case=='review':row['text']+='\n审核中'
                if case=='status_only':row['text']='晨曦\n2026年12月28日 00:55'
                if case=='pending':row['text']=self.card['text']
                if case=='changed_native':row['native_status']=0
                if case=='changing_list':
                    def changing(action,**kw):
                        result=copy.deepcopy(self.rows)
                        self.rows[0]['id']+='X'
                        return result
                    self.manager.dom.side_effect=changing
                step=self.check()
                self.assertNotEqual(step['state'],'published')
                self.assertEqual(step['result']['work_id'],proof['work_id'])
                self.assertEqual(step['result']['reservation'],proof)
                self.assertNotIn('published_work_id',step['result'])
                self.assertNotIn('_album',step['result'])
        self.manager.click.assert_not_called()
        with self.app.db_connection() as db:
            self.assertFalse(db.execute('SELECT 1 FROM published_marks').fetchall())
            self.assertEqual(db.execute('SELECT count(*) FROM media_claims').fetchone()[0],5)

    def test_duplicate_receipt_and_previous_conflict_and_unanchored_ids_block_transition(self):
        proof=self.check()['result']['reservation']
        self.now=self.target+90
        row=self.posted_card()
        self.rows=[row]
        for case in ('missing_proof','wrong_account','different_receipt','other_task','slot','changed_original',
                     'unverified','conflict','claimed_elsewhere','missing_claim'):
            with self.subTest(case=case):
                prev=dict(work_id=proof['work_id'],verified_slot=self.target,status='scheduled',reservation=dict(proof))
                if case=='missing_proof':prev.pop('reservation')
                if case=='wrong_account':prev['reservation']['account_id']='other'
                if case=='different_receipt':prev['reservation']['receipt']='new'
                if case=='other_task':prev['reservation']['batch_id']='other'
                if case=='slot':prev['reservation']['effective_time']-=60
                if case=='changed_original':prev['reservation']['work_id']='export/fixture_other'
                if case=='unverified':prev.pop('verified_slot')
                if case=='conflict':prev['reservation_conflict']=True
                with self.app.db_connection() as db:
                    db.execute("UPDATE distribution_results SET result=? WHERE batch_id='batch'",(json.dumps(prev),))
                    db.execute("DELETE FROM distribution_results WHERE batch_id='other'")
                    if case=='claimed_elsewhere':db.execute("INSERT INTO distribution_results VALUES ('other','channels',?)",(json.dumps(dict(work_id=row['id'])),))
                    if case=='missing_claim':db.execute("DELETE FROM media_claims")
                step=self.check()
                self.assertNotEqual(step['state'],'published')
                self.assertEqual(step['result']['work_id'],proof['work_id'])
                self.assertNotIn('published_work_id',step['result'])
        self.manager.click.assert_not_called()

    def test_original_still_listed_and_wrong_operator_do_not_authorize_a_new_id(self):
        proof=self.check()['result']['reservation']
        self.now=self.target+900
        self.rows=[{**self.card,'album_total':2},{**self.posted_card(),'album_total':2}]
        step=self.check()
        self.assertNotEqual(step['state'],'published')
        self.assertNotIn('published_work_id',step['result'])
        self.assertEqual(step['result']['reservation'],proof)
        self.rows=[self.posted_card()]
        self.manager.snapshot.return_value['account_id']='someone-else'
        with self.assertRaisesRegex(ValueError,'账号'):self.check()
        self.manager.click.assert_not_called()

    def test_fully_loaded_eleven_card_list_links_only_one_exact_album(self):
        proof=self.check()['result']['reservation']
        self.now=self.target+900
        posted={**self.posted_card(),'album_total':11}
        self.rows=[dict(id='export/fixture_other_'+str(i),title='其他作品'+str(i),
                        album_total=11,created_at=self.attempt-i,text='其他作品') for i in range(10)]
        self.rows.insert(3,posted)
        step=self.check()
        self.assertEqual(step['state'],'published')
        self.assertEqual(step['result']['work_id'],proof['work_id'])
        self.assertEqual(step['result']['published_work_id'],posted['id'])
        self.assertEqual(step['result']['publication']['list_count'],11)
        self.assertEqual(step['result']['publication']['stable_reads'],2)

    def test_other_platform_reader_or_raw_replacement_cannot_inject_publication(self):
        proof=self.check()['result']['reservation']
        self.now=self.target+900
        card=self.posted_card()
        for extra in [dict(work_id=card['id']), dict(work_id=proof['work_id'],published_work_id=card['id']),
                      dict(work_id=proof['work_id'],publication=card),dict(work_id=card['id'],_album=[card])]:
            with self.subTest(keys=tuple(extra)):
                with patch.object(self.pub,'read_result',return_value=dict(status='published',**extra)):
                    step=self.check()
                self.assertNotEqual(step['state'],'published')
                self.assertEqual(step['result']['work_id'],proof['work_id'])
                self.assertEqual(step['result']['reservation'],proof)
                self.assertNotIn('published_work_id',step['result'])

    def test_concurrent_claim_after_manager_read_prevents_alias_and_folder_mark(self):
        proof=self.check()['result']['reservation']
        self.now=self.target+900
        row=self.posted_card()
        self.rows=[row]
        write=self.service.set_step
        def add_race(*args,**kwargs):
            self.assertEqual(kwargs['result']['published_work_id'],row['id'])
            with self.app.db_connection() as db:
                db.execute("INSERT INTO distribution_results VALUES ('other','channels',?)",
                           (json.dumps(dict(work_id='other-reservation',published_work_id=row['id'])),))
            return write(*args,**kwargs)
        with patch.object(self.service,'set_step',side_effect=add_race):
            step=self.check()
        self.assertNotEqual(step['state'],'published')
        self.assertEqual(step['result']['reservation'],proof)
        self.assertNotIn('published_work_id',step['result'])
        with self.app.db_connection() as db:
            self.assertFalse(db.execute('SELECT 1 FROM published_marks').fetchall())


class PageResetTests(unittest.TestCase):
    """原标签复位只用模拟时钟、绑定和页面，不启动浏览器。"""
    def setUp(self):
        from platform_bridge import URLS
        self.url=URLS['douyin']['image']
        self.pub=Publisher(Mock())
        self.pub.profile=Mock(return_value='P')
        self.pub.binding=Mock(return_value=dict(platform='douyin',client_id='C',tab_id=9,account_id='A'))
        self.pub._halt=Mock()
        self.page=Mock(platform='douyin',client='C',tab_id=9)
        self.snapshot=dict(account_id='A',url=self.url.split('?')[0],fields={},image_count=0)
        self.page.snapshot.return_value=self.snapshot
        self.now=0
        def advance(seconds):
            self.now+=seconds
        timer=self.enterContext(patch('platform_publishing.time'))
        timer.sleep.side_effect=advance
        timer.monotonic.side_effect=lambda:self.now
        self.probe=dict(path='/creator-micro/content/upload',state='complete',timeOrigin=2000,
                        file=True,image=True,video=False)
        self.ready_at=0
        def call(action,**params):
            self.assertEqual(action,'evaluate')
            if 'location.replace' in params['expression']:
                return 1000
            self.assertEqual(params['expression'],self.pub.LOAD_PROBE)
            if isinstance(self.probe,Exception):
                raise self.probe
            if self.now<self.ready_at:
                return {**self.probe,'state':'interactive'}
            return self.probe
        self.page.call.side_effect=call

    def test_complete_after_45742ms_without_a_second_navigation(self):
        self.ready_at=45.742
        self.assertEqual(self.pub._reset(self.page,self.url),self.snapshot)
        self.assertGreaterEqual(self.now,self.ready_at)
        self.assertLessEqual(self.now,75)
        self.assertEqual(sum('location.replace' in c.kwargs['expression'] for c in self.page.call.call_args_list),1)
        self.page.snapshot.assert_called_with(fresh_identity=True)
        self.page.click.assert_not_called()

    def test_timeout_reason_and_generation_or_upload_mismatch(self):
        normal=self.probe
        for value,reason in [
            (dict(path='/unrelated'),'目标路径'),(dict(timeOrigin=1000),'旧文档'),
            (dict(timeOrigin=None),'文档代次'),(dict(state='interactive'),'加载状态'),
            (dict(file=False),'上传控件'),(dict(image=False,video=True),'图文上传控件'),
            (RuntimeError('private contents https://example.invalid/'),'读取原标签')]:
            with self.subTest(reason=reason):
                self.probe=value if isinstance(value,Exception) else {**normal,**value}
                self.now=0
                with self.assertRaisesRegex(ValueError,reason) as error:
                    self.pub._reset(self.page,self.url,timeout=2)
                self.assertNotIn('example.invalid',str(error.exception))
                self.assertEqual(self.now,2)
        self.page.click.assert_not_called()

    def test_same_tab_account_and_draft_are_required(self):
        self.page.tab_id=8
        with self.assertRaisesRegex(ValueError,'资料'):
            self.pub._reset(self.page,self.url)
        self.page.tab_id=9
        self.page.snapshot.return_value={**self.snapshot,'fields':{'content':'未发布草稿'}}
        with self.assertRaisesRegex(ValueError,'草稿'):
            self.pub._reset(self.page,self.url)
        self.page.call.assert_not_called()
        self.page.snapshot.side_effect=[self.snapshot,{**self.snapshot,'account_id':'B'}]
        with self.assertRaisesRegex(ValueError,'账号已经变化'):
            self.pub._reset(self.page,self.url)
        self.page.click.assert_not_called()

    def test_wait_is_bounded(self):
        self.ready_at=76
        with self.assertRaisesRegex(ValueError,'75 秒'):
            self.pub._reset(self.page,self.url)
        self.assertEqual(self.now,75)

class ChannelsMinuteTests(unittest.TestCase):
    def test_channels_closed_or_unreadable_calendar_never_clicks_month_arrows(self):
        from platform_bridge import Page,channels_schedule_target
        current='2026-12-28 00:00';requested='2026-12-28 01:35'
        for month in ([],[2026],[2026,0],[2026,None],None):
            with self.subTest(month=month):
                page=Page(dict(platform='channels',client_id='client',tab_id=1))
                def dom(action,**params):
                    if action=='calendar_month':return month
                    if action=='channels_schedule':return channels_schedule_target(current)
                    if action=='radio_checked':return params['value']=='定时'
                    if action=='read_field':return current
                    raise AssertionError(action)
                with patch.object(page,'background_input'),patch.object(page,'click') as click,patch.object(page,'dom',side_effect=dom),patch('platform_bridge.time.sleep'):
                    with self.assertRaisesRegex(ValueError,'日历.*00:00.*01:35.*未提交'):page.schedule(requested)
                    click.assert_called_once_with(field='schedule_time')

    def test_channels_delayed_calendar_waits_and_uses_right_month_only_when_visible(self):
        from platform_bridge import Page,channels_schedule_target
        page=Page(dict(platform='channels',client_id='client',tab_id=1))
        slot='2027-01-01 01:35'
        months=iter([[],[],[2026,12],[],[2027,1]])
        def dom(action,**params):
            if action=='calendar_month':return next(months,[2027,1])
            if action=='channels_schedule':return channels_schedule_target(slot)
            if action=='exists':return True
            if action=='radio_checked':return params['value']=='定时'
            if action=='read_field':return slot
            raise AssertionError(action)
        with patch.object(page,'background_input'),patch.object(page,'click') as click,patch.object(page,'dom',side_effect=dom),patch('platform_bridge.time.sleep'):
            page.schedule(slot)
            arrows=[c.kwargs['selector'] for c in click.call_args_list if 'icon__' in c.kwargs.get('selector','')]
            self.assertEqual(len(arrows),1)
            self.assertTrue(arrows[0].endswith('icon__right'))

    def test_native_hour_and_minute_are_clicked_and_verified_after_blur(self):
        from platform_bridge import Page
        for result,clock in [('ok','23:35'),('ok','00:05'),('ok','23:00'),('ok','10:59'),
                             ('rounded','23:35'),('inner','23:35'),('unreadable','23:35'),('open','23:35')]:
            slot='2026-12-27 '+clock
            with self.subTest(result=result,clock=clock):
                page=Page(dict(platform='channels',client_id='client',tab_id=1))
                state=dict(outer=slot,inner='23:00',date=slot[:10],hour='00',minute='00',closed=False)
                actions=[]
                def click(**params):
                    selector=params.get('selector','')
                    if '__time__hour' in selector:state['hour']=params['text'];actions.append('hour')
                    if '__time__minute' in selector:state['minute']=params['text'];actions.append('minute')
                    if params.get('field') in ('title','short_title'):
                        actions.append('blur')
                        state['closed']=result!='open'
                        state['inner']='23:00' if result=='inner' else clock
                        if result=='rounded':state['minute']='00'
                def dom(action,**params):
                    if action=='calendar_month':return [2026,12]
                    if action=='exists':return True
                    if action=='radio_checked':return params['value']=='定时'
                    if action=='read_field':return slot
                    if action=='channels_schedule':return None if result=='unreadable' else dict(state)
                    if action=='text':raise AssertionError('不能写入原生时间文本框')
                    raise AssertionError(action)
                with patch.object(page,'background_input'),patch.object(page,'click',side_effect=click),patch.object(page,'dom',side_effect=dom),patch('platform_bridge.time.sleep'):
                    if result=='ok':page.schedule(slot)
                    else:
                        with self.assertRaisesRegex(ValueError,'时间|定时|分钟'):page.schedule(slot)
                self.assertEqual(actions,['hour','minute','blur'])


class ChannelsDeclarationExitTests(unittest.TestCase):
    def test_stalled_channels_exit_allows_one_frame_only_after_original_animation(self):
        from platform_bridge import Page
        payload=dict(platform='channels',media_type='image',declaration='无需标注')
        for status in ('closed','still_open','wrong_value','already_finished'):
            with self.subTest(status=status):
                page=Page(dict(platform='channels',client_id='client',tab_id=1))
                state={'open':True,'value':'无需标注'}
                def dom(action,**params):
                    if action=='read_field':return state['value']
                    if action=='exists':return state['open']
                    if action=='finish_channels_declaration_exit':
                        if status=='already_finished':raise RuntimeError('视频号声明退出动画无法确认，未操作')
                        return True
                    raise AssertionError(action)
                def wake():
                    state['open']=status=='still_open'
                    if status=='wrong_value':state['value']='含AI生成内容'
                callback=Mock(side_effect=wake)
                with patch.object(page,'dom',side_effect=dom),patch.object(page,'click') as click,patch('platform_bridge.time.sleep'):
                    if status in ('closed','already_finished'):page.declaration(payload,on_stalled=callback)
                    else:
                        with self.assertRaisesRegex(ValueError,'声明'):page.declaration(payload,on_stalled=callback)
                    callback.assert_called_once_with();click.assert_not_called()

    def test_background_frame_never_uses_focus_and_never_returns_capture(self):
        from platform_bridge import Page,background_session
        page=Page(dict(platform='channels',client_id='client',tab_id=1))
        for status in ('ok','not_eligible','navigation_changed','capture_failed'):
            with self.subTest(status=status):
                actions=[]
                def rpc(client,platform,action,**kwargs):
                    actions.append(action)
                    self.assertEqual((client,platform,kwargs['tab_id']),('client','channels',1))
                    if action=='screenshot':
                        if status=='capture_failed':raise RuntimeError('do-not-log-payload')
                        return {'data':'do-not-log-payload'}
                    if action=='evaluate':
                        if status=='not_eligible':return None
                        return 124 if status=='navigation_changed' and 'screenshot' in actions else 123
                    return True
                with patch('platform_bridge.rpc',side_effect=rpc),background_session():
                    page.background_input()
                    if status=='ok':self.assertIs(page.request_background_frame('declaration','image'),True)
                    else:
                        with self.assertRaises(ValueError) as error:page.request_background_frame('declaration','image')
                        self.assertNotIn('do-not-log-payload',str(error.exception))
                self.assertEqual(actions.count('screenshot'),0 if status=='not_eligible' else 1)
                self.assertNotIn('focus',actions)

    def test_unchanged_declaration_with_stuck_exit_requires_real_disappearance(self):
        from platform_bridge import Page
        payload=dict(platform='channels',media_type='image',declaration='无需标注')
        for result in ('closed','stuck','changed','absent'):
            with self.subTest(result=result):
                page=Page(dict(platform='channels',client_id='client',tab_id=1))
                state={'finishes':0,'open':result!='absent'}
                def dom(action,**params):
                    if action=='read_field' and params['field']=='declaration':
                        return '其他声明' if result=='changed' and state['finishes'] else '无需标注'
                    if action=='exists' and params['selector']=='.mark-tag-options':
                        return state['open']
                    if action=='finish_channels_declaration_exit':
                        self.assertEqual(params,dict(media_type='image',value='无需标注'))
                        state['finishes']+=1
                        state['open']=result=='stuck'
                        return True
                    raise AssertionError((action,params))
                with patch.object(page,'dom',side_effect=dom),patch.object(page,'click') as click,patch.object(page,'call') as send,patch('platform_bridge.time.sleep'):
                    if result in ('closed','absent'):page.declaration(payload)
                    else:
                        with self.assertRaisesRegex(ValueError,'声明'):
                            page.declaration(payload)
                    self.assertEqual(state['finishes'],0 if result=='absent' else 1)
                    click.assert_not_called();send.assert_not_called()


class NativeTopicCommitTests(unittest.TestCase):
    def page(self):
        from platform_bridge import Page
        return Page(dict(platform='douyin',client_id='client',tab_id=1))

    def test_topic_uses_exact_native_option_and_checks_committed_node(self):
        page=self.page()
        def dom(action,**kwargs):
            if action=='topic_exists':return True
            if action=='snapshot':return {'fields':{'content':'准确正文','tags':['#摄影']}}
        with patch.object(page,'background_input'),patch.object(page,'call'),patch.object(page,'click') as click,patch.object(page,'snapshot',return_value={'fields':{'content':''}}),patch.object(page,'dom',side_effect=dom) as actions,patch('platform_bridge.time.sleep'):
            page.editor('准确正文',['摄影'])
            click.assert_not_called()
            self.assertEqual([c.kwargs.get('clear') for c in actions.call_args_list if c.args==('focus_editor',)],[True,False])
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
