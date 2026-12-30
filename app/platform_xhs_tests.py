import contextlib
import json
import html
import re
import os
import subprocess
import sys
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import platform_xhs


class XHSDistributionTests(unittest.TestCase):
    @unittest.skipUnless(os.environ.get('RUN_BROWSER_TESTS') == '1', '独立浏览器测试，需设置 RUN_BROWSER_TESTS=1')
    @unittest.skipUnless(Path('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome').is_file(), '本机无 Chrome')
    def test_gallery_input_replacement_and_rich_paragraphs_in_chrome(self):
        from publish_checks import FORM_STATE,validate_state
        scripts=Path(__file__).parent/'vendor/xiaohongshu-skills/scripts'
        with patch.object(sys,'path',[str(scripts),*sys.path]):
            from xhs.publish import _image_input_selector
        page=Mock()
        _image_input_selector(page,True)
        first=page.evaluate.call_args.args[0]
        _image_input_selector(page,False)
        next_input=page.evaluate.call_args.args[0]
        fixture=Path(self.temp.name)/'editor.html'
        fixture.write_text("""<!doctype html><meta charset="utf-8">
            <input id="initial" type="file" class="upload-input" accept="image/*">
            <style>.content-hide{display:none}</style>
            <div class="post-time-wrapper"><label class="d-switch" aria-checked="false"><input type="checkbox">定时发布</label></div>
            <div role="combobox"><span class="select-placeholder">选择合集</span></div>
            <div class="tiptap ProseMirror" contenteditable="true"><p>第一段正文</p><p>第二段正文</p>
              <p><a class="tiptap-topic" data-topic="摄影">#摄影<span class="content-hide">[话题]#</span></a>&nbsp;</p>
              <p class="is-empty"><br class="ProseMirror-trailingBreak"></p></div><pre id="out"></pre>
            <script>const first=document.querySelector(FIRST).id;
            document.getElementById('initial').remove();
            document.body.insertAdjacentHTML('beforeend','<input id="cover" type="file" accept=".jpg,.jpeg,.png,.webp"><input id="gallery" type="file" accept=".jpg,.jpeg,.png,.webp" multiple>');
            const gallery=document.querySelector(NEXT).id;
            document.getElementById('gallery').remove();
            const missing=NEXT;
            const official=FORM;
            const editor=document.querySelector('.tiptap');
            editor.className='ql-editor';
            editor.innerHTML='<p>首行</p><p><br></p><p>三 行<br>四行</p><p><span class="ql-topic">#&nbsp;摄影[话题]#</span></p>';
            const state=FORM;
            document.getElementById('out').textContent=JSON.stringify({first,gallery,missing,state,official});
            </script>""".replace('FIRST',first).replace('NEXT',next_input).replace('FORM',FORM_STATE),encoding='utf-8')
        chrome='/Applications/Google Chrome.app/Contents/MacOS/Google Chrome'
        output=subprocess.run([chrome,'--headless','--disable-background-networking','--no-first-run',
                               '--user-data-dir='+self.temp.name+'/chrome','--dump-dom',fixture.as_uri()],
                              text=True,capture_output=True,timeout=30,check=True).stdout
        result=json.loads(html.unescape(re.search(r'<pre id="out">(.*?)</pre>',output,re.S)[1]))
        self.assertEqual((result['first'],result['gallery'],result['missing']),('initial','gallery',''))
        official={**result['official'],'original':False,'visibility':'公开可见'}
        native_draft={'content':'第一段正文\n第二段正文','original':False,'tags':['摄影'],'album':''}
        self.assertIs(official['schedule_on'], False)
        validate_state(official,native_draft)
        self.assertEqual(official['topics'],['摄影'])
        with self.assertRaisesRegex(ValueError,'正文'):
            validate_state(official,{**native_draft,'content':'第一段正文第二段正文'})
        state={**result['state'],'original':False,'visibility':'公开可见'}
        draft={'content':'首行\n\n三 行\n四行','original':False,'tags':['摄影']}
        validate_state(state,draft)
        with self.assertRaisesRegex(ValueError,'正文'):
            validate_state(state,{**draft,'content':'首行\n三 行\n四行'})

    def test_native_source_details_and_modal_must_match(self):
        from publish_checks import validate_state
        draft = dict(title='标题', content='正文', visibility='公开可见', original=False,
                     declaration='内容来源声明：来源转载', repost_source='测试媒体')
        state = {**draft, 'declaration':'来源转载', 'source_note':'信息转载于测试媒体'}
        validate_state(state, draft)
        for change in [{'source_note':'信息转载于其他媒体'}, {'source_dialog':True}]:
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, '来源声明'):
                validate_state({**state, **change}, draft)
        self_shot = {**draft, 'declaration':'内容来源声明：自主拍摄', 'shooting_date':'2026-10-07', 'shooting_location':'北京市'}
        validate_state({**state, 'declaration':'自主拍摄', 'source_note':'拍摄于2026-10-07，北京市'}, self_shot)

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        path=Path(self.temp.name);self.image=path/'test.jpg';self.image.write_bytes(b'test')
        @contextlib.contextmanager
        def connection():
            db=sqlite3.connect(path/'test.db')
            try:yield db;db.commit()
            finally:db.close()
        self.app=Mock();self.app.db_connection=connection
        self.app.require_active_profile.return_value='Profile1'
        self.app.account_identity.return_value={'user_id':'account-one'}
        self.app.select_profile_connection.return_value='bridge-A'
        self.app.now_iso.return_value='2026-11-18T02:00'
        self.app.db_get_setting.return_value={'submit_dwell_seconds':0}
        self.payload={'profile_dir':'Profile1','title':'测试标题','content':'测试正文','images':[str(self.image)],'tags':[]}
        self.app.prepare_publish.return_value={'history_id':7,'verification_payload':{**self.payload,'native_image_refs':['preview-1'],'expected_client':'bridge-A','work_tab_id':1}}
        self.app.manual_pending.return_value={'history_id':7}
        self.app.click_publish.return_value={'ok':True}
        # 工作页是否干净由扩展现场决定；单元测试只验流程，固定成“干净空白页”。
        patcher = patch.object(platform_xhs, 'work_page_state', return_value={'empty':True,'tab':1})
        patcher.start();self.addCleanup(patcher.stop)

    def prepare(self):
        return platform_xhs.prepare(self.app,{'media_type':'image','payload':self.payload})

    def test_prepare_never_submits(self):
        self.assertTrue(self.prepare()['verified'])
        self.app.click_publish.assert_not_called()
        self.app.verify_prepared_publish.assert_called_once()

    def test_video_requires_a_video_asset(self):
        with self.assertRaisesRegex(ValueError,'视频或图片素材'):
            platform_xhs.prepare(self.app,{'media_type':'video','payload':self.payload})
        self.app.prepare_publish.assert_not_called()

    def test_final_check_does_not_append_mentions_again(self):
        r=self.prepare()
        with patch('publish_checks.verify') as verify:
            result=platform_xhs.submit(self.app,r)
            self.assertEqual(result['status'],'submitted')
            self.assertFalse(verify.call_args.kwargs['apply_mentions'])
        self.app.clear_manual_pending.assert_called_once_with(7,'Profile1')

    def test_uncertain_result_cannot_be_retried(self):
        r=self.prepare();self.app.click_publish.side_effect=RuntimeError('lost response')
        with patch('publish_checks.verify'):
            self.assertEqual(platform_xhs.submit(self.app,r)['status'],'unknown')
            with self.assertRaisesRegex(ValueError,'已失效或已提交'):platform_xhs.submit(self.app,r)
        self.app.click_publish.assert_called_once()
        self.app.clear_manual_pending.assert_not_called()

    CAPTCHA={'ok':False,'message':'小红书要求安全验证（扫码验证），请先用小红书 App 扫码通过验证；本次没有提交，不会产生重复笔记'}

    def halted(self):
        import publish_guard
        return publish_guard.status(self.app,'Profile1','xhs')

    def test_captcha_halts_without_any_overlay_action_or_screenshot(self):
        r=self.prepare();self.app.click_publish.return_value=self.CAPTCHA
        with patch('publish_checks.verify'), patch('account_identity._bridge_call') as bridge:
            result=platform_xhs.submit(self.app,r)
        bridge.assert_not_called()
        self.assertEqual(result['status'],'failed')
        self.assertIn('已停发',result['message']);self.assertIn('不会自动再次提交',result['message'])
        self.app.click_publish.assert_called_once()
        self.app.prepare_publish.assert_called_once()
        self.app.clear_manual_pending.assert_not_called()
        self.assertEqual(self.halted()['category'],'verification')
        with self.app.db_connection() as db:
            status,attempts=db.execute('SELECT status,attempts FROM platform_xhs_receipts WHERE id=?',(r['receipt'],)).fetchone()
        self.assertEqual(status,'failed')
        self.assertEqual([(a['action'],a.get('result')) for a in json.loads(attempts)],
                         [('submit',None),('stop','verification')])

    def test_captcha_blocks_new_batches_until_the_user_releases(self):
        import publish_guard
        r=self.prepare();self.app.click_publish.return_value=self.CAPTCHA
        with patch('publish_checks.verify'):
            platform_xhs.submit(self.app,r)
        self.app.prepare_publish.reset_mock()
        with self.assertRaisesRegex(publish_guard.Halted,'已停发'):self.prepare()
        self.app.prepare_publish.assert_not_called()
        with self.assertRaisesRegex(ValueError,'明确确认'):publish_guard.release(self.app,'Profile1','xhs',False)
        self.assertIsNotNone(self.halted())
        publish_guard.release(self.app,'Profile1','xhs',True)
        self.assertIsNone(self.halted())

    def test_conflicting_account_stops_before_page_or_draft_access(self):
        self.app.check_task_identity.side_effect=ValueError('账号不同')
        with self.assertRaisesRegex(ValueError,'账号不同'):self.prepare()
        platform_xhs.work_page_state.assert_not_called()
        self.app.prepare_publish.assert_not_called()

    def test_unrelated_or_restored_draft_never_gets_reset(self):
        for state in ({'empty':True,'restored':True},{'empty':False},{'loaded':False}):
            platform_xhs.work_page_state.return_value=state
            with self.assertRaisesRegex(ValueError,'保留原草稿'):self.prepare()
        self.app.prepare_publish.assert_not_called()
        self.app.clear_manual_pending.assert_not_called()

    def test_repaired_client_cannot_inherit_reviewed_page(self):
        r=self.prepare()
        self.app.select_profile_connection.return_value='different-client'
        with self.assertRaisesRegex(ValueError,'关联已变化'):platform_xhs.submit(self.app,r)
        self.app.click_publish.assert_not_called()

    def test_changed_media_blocks_before_click(self):
        r=self.prepare();self.image.write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError,'素材已变化'):platform_xhs.submit(self.app,r)
        self.app.click_publish.assert_not_called()

    def test_previous_submission_blocks_new_batch(self):
        r=self.prepare()
        with patch('publish_checks.verify'):platform_xhs.submit(self.app,r)
        with self.assertRaisesRegex(ValueError,'已经尝试发布'):self.prepare()

    def test_frozen_batch_paths_cannot_bypass_previous_submission(self):
        self.payload['source_images'] = ['old/source.jpg']
        self.payload['frozen_images'] = [{'path':'old/upload.jpg'}]
        with patch('publish_checks.verify'):platform_xhs.submit(self.app,self.prepare())
        other = self.image.with_name('second.jpg')
        other.write_bytes(self.image.read_bytes())
        self.payload.update(images=[str(other)],source_images=['new/source.jpg'],frozen_images=[{'path':'new/upload.jpg'}])
        with self.assertRaisesRegex(ValueError,'已经尝试发布'):self.prepare()

    def test_legacy_unknown_receipt_migrates_without_reading_old_paths(self):
        with self.app.db_connection() as db:
            db.execute("""CREATE TABLE platform_xhs_receipts (id TEXT PRIMARY KEY, payload TEXT, prepared TEXT,
                binding TEXT, fingerprint TEXT, status TEXT, created_at REAL, message TEXT DEFAULT '')""")
            old_payload = {**self.payload,'media_type':'image','images':['/removed/task.jpg']}
            binding = {'user_id':'account-one','files':platform_xhs.file_stats([str(self.image)])}
            db.execute("INSERT INTO platform_xhs_receipts VALUES (?,?,?,?,?,'unknown',123,'')",
                       ('old',json.dumps(old_payload),'{}',json.dumps(binding),'old-key'))
        with self.assertRaisesRegex(ValueError,'已经尝试发布'):self.prepare()
        with self.app.db_connection() as db:
            row = db.execute("SELECT fingerprint,status,attempted_at FROM platform_xhs_receipts").fetchone()
        self.assertNotEqual(row[0],'old-key')
        self.assertEqual(row[1:],('unknown',None))

    def test_images_body_and_each_official_setting_must_match(self):
        from publish_checks import validate_state
        draft = dict(title='标题',content='第一段\n第二段',tags=['摄影'],images=['a','b'],
                     native_image_refs=['ref-a','ref-b'],album='摄影',location='',original=False)
        state = {**draft,'content':'第一段\n第二段 #摄影','image_count':2,'visibility':'公开可见','topics':['摄影']}
        validate_state(state,draft)
        for change in [{'content':'第一段第二段 #摄影'}, {'native_image_refs':['ref-b','ref-a']},
                       {'native_image_refs':['ref-a','ref-c']}, {'location':'北京'},
                       {'album':'','location':'摄影'}, {'album':None}]:
            with self.subTest(change=change),self.assertRaises(ValueError):
                validate_state({**state,**change},draft)


class XHSScheduledImageTab(unittest.TestCase):
    """Exercise the real submit guard in Node, without a browser or account."""
    DOM = r"""
const state=JSON.parse(require('fs').readFileSync(0,'utf8'))
global.window=global
global.location=new URL(state.form.url)
global.__xhsAssistantPreviewIds=new Map(state.ids.map((id,i)=>[String(i),id]))
global.getComputedStyle=()=>({display:'block',visibility:'visible',opacity:'1'})
const host={getAttribute:key=>key==='submit-text'?'定时发布':'false'}
const dialog={getBoundingClientRect:()=>({width:100,height:50}),innerText:state.prompt}
const videos=(state.players||[]).map(v=>({...v,getBoundingClientRect:()=>({width:v.width,height:v.height})}))
global.document={timeline:{currentTime:state.timeline},querySelectorAll:s=>s==='video'?videos:
 s==='xhs-publish-btn'?[host]:s.includes('.d-modal-wrapper')&&state.prompt?[dialog]:[]}
process.stdout.write(JSON.stringify(Function('formData','surfaceData','return ('+state.js+')')(state.form,state.surface)))
"""

    def setUp(self):
        import publish_checks
        scripts=Path(__file__).parent/'vendor/xiaohongshu-skills/scripts'
        self.enterContext(patch.object(sys,'path',[str(scripts),*sys.path]))
        import xhs.publish as publish
        self.enterContext(patch.object(publish_checks,'FORM_STATE','formData'))
        self.enterContext(patch.object(publish,'_PUBLISH_SURFACE','surfaceData'))
        self.enterContext(patch.object(publish,'_CAPTCHA_JS','({visible:false})'))
        self.page=Mock()
        self.enterContext(patch.object(publish_checks,'page_for',return_value=self.page))
        self.enterContext(patch.object(platform_xhs,'_submission_binding',return_value='bridge'))
        self.enterContext(patch.object(platform_xhs.publish_guard,'ensure_allowed'))
        self.enterContext(patch.object(platform_xhs.time,'sleep'))
        self.app=Mock()
        self.payload=dict(title='测试',content='原稿',media_type='image',images=['1','2'],tags=['摄影'],
            publish_mode='scheduled',schedule_time='2030-12-31 13:00',visibility='公开可见',original=False,
            profile_dir='test',expected_client='bridge',expected_user_id='user',work_tab_id=8)
        self.refs=['88eae4a5-2370-4233-be40-467b98230df3','8bc51144-638d-4fcc-ba56-d601833373c8']
        self.effective={**self.payload,'native_image_refs':self.refs}
        self.actual=dict(url='https://creator.xiaohongshu.com/publish/publish?from=tab_switch',
            title='测试',content='原稿 #摄影',topics=['摄影'],image_count=2,native_image_refs=self.refs,
            schedule=self.payload['schedule_time'],schedule_on=True,visibility='公开可见',original=False,
            submit_ready=True,alerts=[],risky=False,source_dialog=False)
        surface=dict(hidden=True,publish_document=123.25,issue='',button='可见',menu=False,permission_exit=False,
            success=False,success_title=False,permission='公开可见')
        self.state=dict(timeline=0,form=self.actual.copy(),surface=surface,ids=self.refs,prompt='')
        self.page.evaluate.side_effect=self.read
        self.page.screenshot_element.side_effect=self.frame
        self.after=lambda:None
        self.filled=dict(self.payload,schedule_time='2030-12-31T13:00')

    def read(self,js):
        result=subprocess.run(['node','-e',self.DOM],input=json.dumps(dict(self.state,js=js)),
                              capture_output=True,text=True,timeout=8,check=True)
        return json.loads(result.stdout)

    def frame(self,selector):
        self.state['timeline']=222.5
        self.after()
        return b'discard'

    def check(self,attempt=None,*,status='verified',actions='[]'):
        row=(None,None,None,status,platform_xhs.time.time(),attempt,actions)
        platform_xhs._check_scheduled_render(self.app,self.payload,
            dict(history_id=6,verification_payload=self.effective,payload=self.filled),
            dict(profile_dir='test',user_id='user'),'bridge',self.effective,self.actual,row)
        self.app.click_publish.assert_not_called()

    def test_verified_image_tab_switch_one_frame(self):
        self.check()
        self.page.screenshot_element.assert_called_once_with('xhs-publish-btn')
        self.assertEqual(self.page.evaluate.call_count,2)

    def test_native_datetime_separator_on_both_routes(self):
        self.effective['schedule_time']='2030-12-31T13:00'
        for switch in ('&from=tab_switch',''):
            with self.subTest(switch=switch):
                self.actual['url']='https://creator.xiaohongshu.com/publish/publish?source=fixture'+switch
                self.state['form']=self.actual.copy()
                self.state['timeline']=0
                self.page.screenshot_element.reset_mock()
                self.check()
                self.page.screenshot_element.assert_called_once()

    def test_task_times_accept_only_the_same_complete_minute(self):
        for switch in ('&from=tab_switch',''):
            self.actual['url']='https://creator.xiaohongshu.com/publish/publish?source=fixture'+switch
            self.state['form']=self.actual.copy()
            for value in ('2030-12-31T13:01','2030-12-30T13:00','2030-12-31T13:00:01',
                          '2030-12-31T13:00:00','2030-12-31T13:00Z','2030-12-31T13:00 ',
                          '2030-02-31T13:00','2030-12-31T13:00+08:00',None):
                for target in (self.payload,self.effective,self.filled):
                    with self.subTest(switch=switch,value=value),patch.dict(target,schedule_time=value):
                        with self.assertRaises(ValueError):self.check()
                        self.page.screenshot_element.assert_not_called()
                        self.app.click_publish.assert_not_called()

    def test_live_switch_still_checks_original_refs_and_never_repaints(self):
        self.state['timeline']=45
        self.check()
        for target, changes in [(self.state,dict(ids=[])),(self.state,dict(prompt='恢复草稿')),
                                (self.state['form'],dict(url=self.actual['url']+'&published=true'))]:
            with self.subTest(changes=changes),patch.dict(target,changes),self.assertRaises(ValueError):
                self.check()
        self.page.screenshot_element.assert_not_called()

    def test_switched_page_stops_before_frame(self):
        for target,changes in [
            (self.state,dict(ids=[])),(self.state,dict(prompt='恢复草稿')),
            (self.state,dict(prompt='离开编辑')), (self.state,dict(prompt='暂存离开')),
            (self.state['form'],dict(url=self.actual['url']+'&published=false')),
            (self.state['form'],dict(url=self.actual['url']+'&from=tab_switch')),
            (self.state['form'],dict(native_image_refs=self.refs[::-1])),
            (self.effective,dict(title='另一份稿件')),(self.effective,dict(content='其他正文')),
            (self.effective,dict(schedule_time='2030-12-31 13:01')),
            (self.payload,dict(content='不同批次')),(self.payload,dict(media_type='video'))]:
            with self.subTest(changes=changes),patch.dict(target,changes),self.assertRaises(ValueError):
                self.check()
        with self.assertRaises(ValueError):
            self.check(attempt=1)
        self.page.screenshot_element.assert_not_called()
        self.app.click_publish.assert_not_called()

    def test_same_document_and_form_after_frame(self):
        for target,changes in [
            (self.state['surface'],dict(publish_document=123.26)),(self.state,dict(prompt='继续编辑')),
            (self.state,dict(ids=[])),(self.state,dict(timeline=0)),
            (self.state['form'],dict(url=self.actual['url']+'&published=1')),
            (self.state['form'],dict(native_image_refs=self.refs[::-1])),
            (self.state['form'],dict(schedule='2030-12-31 13:01'))]:
            with self.subTest(changes=changes),patch.dict(target,{}):
                self.state['timeline']=0
                self.page.screenshot_element.reset_mock()
                self.after=lambda:target.update(changes)
                with self.assertRaises(ValueError):self.check()
                self.page.screenshot_element.assert_called_once()
                self.app.click_publish.assert_not_called()



    def configure_video(self):
        self.src='blob:https://creator.xiaohongshu.com/88eae4a5-2370-4233-be40-467b98230df3'
        self.payload.update(media_type='video',images=[],video_path='original.mp4')
        self.effective=dict(self.payload,native_video_src=self.src)
        self.filled=self.effective.copy()
        self.actual.update(url='https://creator.xiaohongshu.com/publish/publish?source=fixture&from=tab_switch',
                           native_image_refs=[],image_count=0,video=dict(src=self.src,duration=None))
        self.state.update(ids=[],form=self.actual.copy(),players=[
            dict(src=self.src,currentSrc=self.src,width=w,height=h,error=None,readyState=0) for w,h in [(0,0),(250,390),(0,0),(0,0)]])

    def test_switched_video_same_blob_in_four_elements_requests_one_frame(self):
        self.configure_video()
        self.check()
        self.page.screenshot_element.assert_called_once_with('xhs-publish-btn')
        self.assertEqual(self.page.evaluate.call_count,2)
        self.app.click_publish.assert_not_called()
        self.page.screenshot_element.reset_mock()
        self.check()
        self.page.screenshot_element.assert_not_called()

    def test_video_entry_is_still_dirty_and_attempted_receipts_cannot_reenter(self):
        self.configure_video()
        initial=r'''
          const js=require('fs').readFileSync(0,'utf8');
          global.getComputedStyle=()=>({display:'block',visibility:'visible',opacity:'1'});
          const el={innerText:'上传视频',getBoundingClientRect:()=>({width:90,height:24})};
          global.document={querySelector:()=>null,querySelectorAll:s=>s==='div,span,li,a'?[el]:[]};
          global.location=new URL('https://creator.xiaohongshu.com/publish/publish?from=tab_switch');
          process.stdout.write(JSON.stringify(Function('return ('+js+')')()));
        '''
        page=json.loads(subprocess.run(['node','-e',initial],input=platform_xhs._PAGE_STATE_PROBE,
                            text=True,capture_output=True,timeout=8,check=True).stdout)
        self.assertTrue(page['loaded'])
        self.assertTrue(page['restored'])
        self.assertFalse(page['empty'])
        for kwargs in [dict(status='unknown'),dict(status='submitted'),dict(status='submitting'),
                       dict(actions='[{}]'),dict(attempt=0)]:
            with self.subTest(kwargs=kwargs),self.assertRaises(ValueError):self.check(**kwargs)
        self.page.screenshot_element.assert_not_called()
        self.app.click_publish.assert_not_called()

    def test_switched_video_evidence_required_before_frame(self):
        self.configure_video()
        other='blob:https://creator.xiaohongshu.com/'+self.refs[1]
        for target,changes in [
                (self.filled,dict(native_video_src=other)),(self.filled,dict(video_path='changed.mp4')),
                (self.payload,dict(video_path='changed.mp4')),(self.payload,dict(cover='changed.png')),
                (self.effective,dict(native_video_src='')),(self.actual,dict(image_count=1)),
                (self.actual,dict(native_image_refs=self.refs)),(self.effective,dict(images=['cover.png'])),
                (self.payload,dict(expected_client='other')),(self.payload,dict(work_tab_id=9)),
                (self.state,dict(players=[])),(self.state,dict(prompt='恢复草稿')),
                (self.state,dict(prompt='离开编辑')),(self.state['surface'],dict(issue='审核中')),
                (self.state['form'],dict(url=self.actual['url']+'&published=false')),
                (self.state['form'],dict(url=self.actual['url']+'&draft_id=1')),
                (self.state['form'],dict(schedule_on=False)),(self.state['form'],dict(submit_ready=False)),
                (self.state['players'][3],dict(src=other)),(self.state['players'][0],dict(error=True)),
                (self.state['players'][1],dict(width=0)),(self.state['players'][0],dict(width=250,height=300)),
                (self.state['players'][0],dict(currentSrc=other))]:
            with self.subTest(changes=changes),patch.dict(target,changes),self.assertRaises(ValueError):
                self.check()
        with self.assertRaises(ValueError):self.check(attempt=5)
        self.page.screenshot_element.assert_not_called()
        self.app.click_publish.assert_not_called()

    def test_switched_video_same_untrusted_src_still_rejected(self):
        for src in ['blob:https://example.org/'+self.refs[0],'blob:https://creator.xiaohongshu.com/not-an-upload', 'blob:null/'+self.refs[0],
                    'https://creator.xiaohongshu.com/'+self.refs[0]]:
            self.configure_video()
            for task in [self.filled,self.effective]:task['native_video_src']=src
            self.actual['video']['src']=src
            for player in self.state['players']:player.update(src=src,currentSrc=src)
            with self.subTest(src=src),self.assertRaises(ValueError):self.check()
        self.page.screenshot_element.assert_not_called()

    def test_switched_video_rechecks_hidden_players_form_and_document_after_frame(self):
        self.configure_video()
        for target,changes in [(self.state['players'][0],dict(error=True)),
                (self.state['players'][2],dict(src='blob:null/'+self.refs[1])),
                (self.state['form'],dict(video=dict(src=self.src,duration=5))),
                (self.state['form'],dict(schedule='2030-12-31 13:01')),
                (self.state['surface'],dict(publish_document=999)),
                (self.state['surface'],dict(success=True)),(self.state,dict(prompt='暂存离开'))]:
            with self.subTest(changes=changes),patch.dict(target,{}):
                self.state['timeline']=0
                self.page.screenshot_element.reset_mock()
                self.after=lambda:target.update(changes)
                with self.assertRaises(ValueError):self.check()
                self.page.screenshot_element.assert_called_once()
                self.app.click_publish.assert_not_called()


if __name__=='__main__':unittest.main()
