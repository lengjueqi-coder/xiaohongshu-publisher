"""Offline synthetic XHS tests. The app and Bridge only operate on these fixtures."""
import contextlib,copy,json,sqlite3,sys,tempfile,time,unittest
from pathlib import Path
from unittest.mock import Mock,patch
import platform_xhs as x
import publish_checks as checks

REAL_PAGE_FOR=checks.page_for
SKILL=Path(x.__file__).parent/'vendor/xiaohongshu-skills'
sys.path.insert(0,str(SKILL/'scripts'))
URL='https://creator.xiaohongshu.com/publish/publish?source=fixture'
SLOT='2030-12-30 07:35'

class Frame(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        self.root=Path(tmp.name)
        @contextlib.contextmanager
        def connection():
            db=sqlite3.connect(self.root/'fixture.db')
            try:yield db;db.commit()
            finally:db.close()
        self.app=Mock(XHS_SKILL_DIR=SKILL,db_connection=connection,PublishError=RuntimeError)
        self.app.require_active_profile.return_value='test'
        self.app.select_profile_connection.return_value='test-bridge'
        self.app.account_identity.return_value={'user_id':'user'}
        self.app.manual_pending.return_value={'history_id':5}
        self.app.now_iso.return_value='2030-12-30T01:00'
        self.app.db_get_setting.side_effect=lambda key,default=None:{'submit_dwell_seconds':0} if key=='human_pace' else default
        self.app.click_publish.return_value={'ok':True}
        self.enterContext(patch.object(x.time,'sleep'))
        self.enterContext(patch.object(x.material_catalog,'remaining_targets',return_value=['xhs']))
        self.page=Mock()
        self.page_for=self.enterContext(patch.object(checks,'page_for',return_value=self.page))
        self.page.screenshot_element.side_effect=self.frame
        self.page.evaluate.side_effect=self.read
        self.timeline=0
        self.material=self.root/'a.jpg'
        self.material.write_bytes(b'isolated-image')
        self.payload=dict(title='测试',content='正文',tags=[],profile_dir='test',expected_client='test-bridge',
                work_tab_id=7,expected_user_id='user',media_type='image',images=[str(self.material)],
                publish_mode='scheduled',schedule_time=SLOT,visibility='公开可见',original=False)
        self.form=dict(url=URL,title='测试',content='正文',topics=[],image_count=1,native_image_refs=['fixture-ref'],
                video=None,cover=None,submit_ready=True,visibility='公开可见',schedule=SLOT,schedule_on=True,
                original=False,risky=False,alerts=[],source_dialog=False)
        self.surface=dict(permission='公开可见',menu=False,permission_exit=False,publish_document=123.5,button='可见',
                          issue='',hidden=True,success=False,success_title=False)
        self.probe=dict(captcha=False,scheduled=True)
        self.on_frame=lambda:None
        x.init(self.app)
    def prepare(self):
        effective={**self.payload,'native_image_refs':self.form['native_image_refs']}
        files=self.payload['images']
        if self.payload['media_type']=='video':
            effective.update(native_video_src='blob:fixture',native_cover='blob:cover')
            files=[self.payload['video_path'],self.payload['cover']]
        binding=dict(profile_dir='test',user_id='user',files=x.file_stats(files))
        self.key=x.submission_key(self.payload,binding)
        prepared=dict(history_id=5,verification_payload=effective)
        with self.app.db_connection() as db:
            db.execute("INSERT INTO platform_xhs_receipts(id,payload,prepared,binding,fingerprint,status,created_at) VALUES('id',?,?,?,?, 'verified',?)",
                (json.dumps(self.payload),json.dumps(prepared),json.dumps(binding),self.key,time.time()))
    def receipt(self):
        with self.app.db_connection() as db:
            return db.execute("SELECT status,attempted_at,attempts,prepared FROM platform_xhs_receipts WHERE id='id'").fetchone()
    def frame(self,selector):
        self.assertEqual(self.receipt()[:3],('verified',None,'[]'))
        self.app.click_publish.assert_not_called()
        self.timeline=405701.6
        self.on_frame()
        return b'screenshot-data-to-discard'
    def read(self,js):
        if js==checks.FORM_STATE:return copy.deepcopy(self.form)
        return copy.deepcopy(dict(timeline=self.timeline,surface=self.surface,form=self.form,**self.probe))
    def send(self):
        return x.submit(self.app,{'receipt':'id'})
    def test_frozen_form_gets_one_frame_then_one_original_submit(self):
        self.prepare()
        self.assertEqual(self.send()['status'],'submitted')
        self.page.screenshot_element.assert_called_once_with('xhs-publish-btn')
        self.app.click_publish.assert_called_once_with(5)
        self.assertGreaterEqual(self.app.check_task_identity.call_count,2)
        self.assertGreaterEqual(self.app.require_schedule_lead.call_count,2)
        for call in self.page_for.call_args_list:
            self.assertEqual(call.kwargs,dict(expected_tab=7,client='test-bridge'))
        status,attempted,attempts,stored=self.receipt()
        self.assertEqual(status,'submitted');self.assertGreater(attempted,0)
        self.assertEqual([r['action'] for r in json.loads(attempts)],['submit','stop'])
        self.assertEqual(json.loads(stored)['form_readback']['schedule'],SLOT)
        self.assertNotIn('screenshot-data-to-discard',stored+attempts)
        with self.assertRaises(ValueError):self.send()
        self.page.screenshot_element.assert_called_once();self.app.click_publish.assert_called_once()
    def test_document_change_after_frame_stops_before_attempt(self):
        self.prepare()
        self.on_frame=lambda:self.surface.update(publish_document=333)
        with self.assertRaises(ValueError):self.send()
        self.page.screenshot_element.assert_called_once()
        self.app.click_publish.assert_not_called()
        self.assertEqual(self.receipt()[:3],('verified',None,'[]'))
    def assertStopped(self,frames=0):
        with self.assertRaises((ValueError,self.app.PublishError)):self.send()
        self.assertEqual(self.page.screenshot_element.call_count,frames)
        self.app.click_publish.assert_not_called()
        self.app.clear_manual_pending.assert_not_called()
        self.assertEqual(self.receipt()[:3],('verified',None,'[]'))
    def test_no_effect_on_positive_timeline(self):
        self.timeline=0.01
        self.prepare()
        self.assertEqual(self.send()['status'],'submitted')
        self.page.screenshot_element.assert_not_called()
        self.app.check_task_identity.assert_called_once()
        self.app.click_publish.assert_called_once()
    def test_no_probe_for_immediate(self):
        self.payload.update(publish_mode='immediate',schedule_time='')
        self.form.update(schedule='',schedule_on=False)
        self.prepare()
        self.assertEqual(self.send()['status'],'submitted')
        self.page.evaluate.assert_called_once_with(checks.FORM_STATE)
        self.page.screenshot_element.assert_not_called()
    def test_no_probe_for_private(self):
        self.form.update(visibility='仅自己可见')
        self.payload.update(visibility='仅自己可见')
        self.prepare()
        self.assertEqual(self.send()['status'],'submitted')
        self.page.evaluate.assert_called_once_with(checks.FORM_STATE)
        self.page.screenshot_element.assert_not_called()
    def test_no_duplicate_after_uncertain_click(self):
        self.prepare()
        self.app.click_publish.side_effect=TimeoutError()
        self.assertEqual(self.send()['status'],'unknown')
        with self.assertRaises(ValueError):self.send()
        self.page.screenshot_element.assert_called_once()
        self.app.click_publish.assert_called_once()
        self.app.clear_manual_pending.assert_not_called()
    def test_no_frame_after_a_prior_attempt(self):
        self.prepare()
        for attempted,log in ((time.time(),'[]'),(None,'[{}]')):
            with self.app.db_connection() as db:
                db.execute("UPDATE platform_xhs_receipts SET attempted_at=?,attempts=? WHERE id='id'",(attempted,log))
            with self.assertRaises(ValueError):self.send()
            self.assertEqual(self.receipt()[:3],('verified',attempted,log))
        self.page.screenshot_element.assert_not_called()
        self.app.click_publish.assert_not_called()
    def test_no_frame_on_invalid_clock(self):
        self.prepare()
        for value in (None,False,'0',-1,float('nan'),float('inf')):
            with self.subTest(value=value):
                self.timeline=value
                self.assertStopped()
    def test_no_frame_or_click_on_invalid_surface_form_or_binding(self):
        self.prepare()
        for obj,mutations in [(self.probe,[dict(captcha=True),dict(captcha=None),dict(scheduled=False)]),
           (self.surface,[dict(hidden=False),dict(hidden=None),dict(publish_document=None),dict(publish_document=False),
            dict(permission='仅自己可见'),dict(issue='安全验证'),dict(issue='限制发布'),dict(issue='登录失效'),dict(issue='平台提示需核对'),
            dict(button='发布控件被遮挡或在视口外'),dict(permission_exit=True),dict(menu=True),dict(success_title=True),dict(success=True)]),
           (self.form,[dict(risky=True),dict(alerts=['警示']),dict(source_dialog=True),dict(visibility='仅自己可见'),
             dict(submit_ready=False),dict(schedule_on=False),dict(schedule='2030-12-30 07:36'),dict(topics=['话题']),
             dict(image_count=0),dict(native_image_refs=['changed']),dict(title='不同稿'),dict(content='改动')])]:
            for mutation in mutations:
                with self.subTest(mutation=mutation),patch.dict(obj,mutation):self.assertStopped()
        with patch.object(self.app.select_profile_connection,'return_value','other'):self.assertStopped()
        with patch.object(self.app.account_identity,'return_value',{'user_id':'other'}):self.assertStopped()
        with patch.object(self.app.manual_pending,'return_value',{'history_id':22}):self.assertStopped()
        self.app.require_schedule_lead.side_effect=ValueError('too late')
        self.assertStopped()
    def test_after_frame_all_fields_and_binding_are_rechecked(self):
        self.prepare()
        for obj,mutations in [(self.probe,[dict(captcha=True),dict(scheduled=False)]),
            (self.surface,[dict(issue='安全验证'),dict(button='遮挡'),dict(menu=True),dict(hidden=False),dict(permission='仅自己可见')]),
            (self.form,[dict(url=URL+'2'),dict(risky=True),dict(schedule_on=False),dict(schedule='2030-12-30 07:36'),
             dict(title='标题不同'),dict(native_image_refs=['changed']),dict(alerts=['提示']),dict(activities=['变更']),
             dict(submit_ready=False)])]:
            for mutation in mutations:
                with self.subTest(mutation=mutation),patch.dict(obj,{}):
                    self.timeline=0
                    self.page.screenshot_element.reset_mock()
                    self.on_frame=lambda:obj.update(mutation)
                    self.assertStopped(1)
        for obj,key,value in [(self.app.account_identity,'return_value',{'user_id':'other'}),
                (self.app.manual_pending,'return_value',{'history_id':11}),
                (self.app.select_profile_connection,'return_value','other'),
                (self.app.require_schedule_lead,'side_effect',ValueError('too late')),
                (self.app.check_task_identity,'side_effect',ValueError('not verified'))]:
            with self.subTest(value=value):
                old=getattr(obj,key)
                self.timeline=0
                self.page.screenshot_element.reset_mock()
                self.on_frame=lambda:setattr(obj,key,value)
                try:self.assertStopped(1)
                finally:setattr(obj,key,old)
    def test_file_changed_after_frame(self):
        self.prepare()
        self.on_frame=lambda:self.material.write_bytes(b'changed')
        self.assertStopped(1)
    def test_failed_render_does_not_retry(self):
        self.prepare()
        self.on_frame=lambda:setattr(self,'timeline',0)
        self.assertStopped(1)
    def test_empty_or_unavailable_frame(self):
        self.prepare()
        for effect in (TimeoutError(),ConnectionError(),lambda selector:b''):
            with self.subTest(effect=effect):
                self.page.screenshot_element.reset_mock()
                self.page.screenshot_element.side_effect=effect
                self.assertStopped(1)
    def test_switched_tab_or_active_page_is_rejected_by_bound_bridge(self):
        self.prepare()
        self.page.evaluate.side_effect=[copy.deepcopy(self.form),ConnectionError('wrong work tab')]
        self.assertStopped()
        self.page.evaluate.side_effect=[copy.deepcopy(self.form),self.read('probe'),ConnectionError('wrong work tab')]
        self.assertStopped(1)
    def video(self):
        video=self.root/'fixture.mp4';video.write_bytes(b'local fixture')
        self.payload.update(media_type='video',images=[],video_path=str(video),cover=str(self.material),allow_copy=True)
        self.form.update(image_count=0,native_image_refs=[],video=dict(src='blob:fixture',duration=None),
                         cover=dict(src='blob:cover'),allow_copy=None)
        self.prepare()
    def test_video_without_decoded_duration_rechecks_original_src_and_cover(self):
        self.video()
        self.assertEqual(self.send()['status'],'submitted')
        self.app.click_publish.assert_called_once_with(5)
        self.page.screenshot_element.assert_called_once_with('xhs-publish-btn')
    def test_video_changed_or_no_ready_control(self):
        self.video()
        for invalid in [dict(submit_ready=False),dict(video=None),dict(video={'src':'changed'}),dict(cover={'src':'changed'})]:
            with self.subTest(invalid=invalid),patch.dict(self.form,invalid):self.assertStopped()
            with self.subTest(invalid=invalid),patch.dict(self.form,{}):
                self.on_frame=lambda:self.form.update(invalid)
                self.assertStopped(1)
                self.timeline=0
                self.page.screenshot_element.reset_mock()
    # Execute the exact production expressions against a synthetic DOM in Node, without a browser.
    NODE=r"""
const fs=require('fs')
const {js,timeline,mode}=JSON.parse(fs.readFileSync(0,'utf8'))
global.window=global
global.__xhsAssistantPreviewIds=new Map([['fixture-src','fixture-ref']])
global.location=new URL(mode==='wrongpage'?'https://creator.xiaohongshu.com/new/home':'https://creator.xiaohongshu.com/publish/publish?source=fixture')
if (mode==='success') location.searchParams.set('published','true')
if (mode==='restore') location.searchParams.set('from','tab_switch')
global.getComputedStyle=e=>({display:'block',visibility:'visible',opacity:'1',pointerEvents:'auto',backgroundImage:'none'})
global.Node={TEXT_NODE:3,ELEMENT_NODE:1}
const el=(extra={})=>({getAttribute:()=>null,getClientRects:()=>[1],getBoundingClientRect:()=>({x:1,y:1,width:680,height:90}),
 querySelector:()=>null,querySelectorAll:()=>[],matches:()=>false,closest:()=>null,innerText:'',...extra})
const attrs={'submit-text':mode==='immediate'?'发布':'定时发布','submit-disabled':mode==='disabled'?'true':'false','submit-loading':mode==='loading'?'true':'false'}
const host=el({getAttribute:k=>attrs[k],contains:e=>e===host})
const text={nodeType:3,nodeValue:'正文'}
const editor=el({nodeType:1,childNodes:[text],children:[]})
const schedule=el({querySelector:s=>el({checked:true})})
const auth=el({innerText:'公开可见'})
const entries={
 'xhs-publish-btn':mode==='duplicates'?[host,host]:[host],
 'div.permission-card-wrapper div.d-select-content':[auth],
 'div.d-input input':[el({value:'测试'})],
 '.custom-switch-card':[el({innerText:'原创声明',querySelector:()=>el({querySelector:()=>el({checked:false})})})],
 '.post-time-wrapper .d-switch':[schedule],
 '.date-picker-container input':[el({value:'2030-12-30 07:35'})],
 '.img-preview-area .pr':[el({querySelector:()=>({src:'fixture-src'})})],
 '.captcha-modal':mode==='captcha'?[el({innerText:'安全验证'})]:[],
}
const all=s=>s.startsWith('.ql-editor')?[editor]:(entries[s]||[])
global.document={timeline:{currentTime:timeline},hidden:mode!=='visible',visibilityState:mode==='visible'?'visible':'hidden',
 querySelectorAll:all,querySelector:s=>all(s)[0]||null,elementFromPoint:(x,y)=>mode==='blocked'?el():host}
Object.defineProperty(global,'performance',{value:{timeOrigin:123.5}})
process.stdout.write(JSON.stringify(Function('"use strict";return ('+js+')')()))
"""
    def js_node(self,js,mode='ok'):
        import subprocess
        r=subprocess.run(['node','-e',self.NODE],input=json.dumps(dict(js=js,timeline=self.timeline,mode=mode)),
                         text=True,capture_output=True,timeout=8)
        if r.returncode:raise AssertionError(r.stderr[:800])
        return json.loads(r.stdout)
    def test_real_javascript_guard_checks_host_captcha_document_and_timeline(self):
        self.prepare()
        self.page.evaluate.side_effect=self.js_node
        self.assertEqual(self.send()['status'],'submitted')
        self.page.screenshot_element.assert_called_once_with('xhs-publish-btn')
        probes=[c.args[0] for c in self.page.evaluate.call_args_list if c.args[0]!=checks.FORM_STATE]
        self.assertEqual(len(probes),2)
        self.assertEqual(self.js_node(probes[0]),dict(timeline=405701.6))
        self.assertEqual(self.js_node(probes[1])['surface']['publish_document'],123.5)
        self.timeline=0
        for mode in ('disabled','loading','duplicates','immediate'):
            self.assertFalse(self.js_node(probes[0],mode)['scheduled'])
        for mode in ('success','restore'):self.assertIsNone(self.js_node(probes[0],mode))
        for mode in ('wrongpage','visible'):
            self.assertIsNone(self.js_node(probes[0],mode)['surface']['publish_document'])
        self.assertTrue(self.js_node(probes[0],'captcha')['captcha'])
        self.assertNotEqual(self.js_node(probes[0],'blocked')['surface']['button'],'可见')
    def test_real_bridge_routes_only_to_original_tab_and_client(self):
        import base64
        from xhs.bridge import BridgePage
        calls=[]
        def stub(page,method,params=None):
            calls.append(method)
            self.assertEqual(page.client_id,'test-bridge')
            self.assertEqual(page.expected_tab,7)
            self.assertEqual(page.scope,'publish')
            if method=='ping_server':
                return dict(clients=['test-bridge'],capabilities={'test-bridge':['quiet_tabs_v2','xhs_background_tabs']})
            if method=='xhs_owned_tab':
                self.assertEqual(params,{'scope':'publish','create':False})
                return dict(id=7)
            self.assertEqual(params['tabId'],7)
            self.assertEqual(params['scope'],'publish')
            if method=='evaluate':return self.read(params['expression'])
            if method=='screenshot_element':
                return {'data':base64.b64encode(self.frame(params['selector'])).decode()}
            self.fail(method)
        self.prepare()
        with patch.object(checks,'page_for',REAL_PAGE_FOR),patch.object(BridgePage,'_request',stub):
            self.assertEqual(self.send()['status'],'submitted')
        self.assertEqual(calls,['ping_server','xhs_owned_tab','evaluate','ping_server','xhs_owned_tab','evaluate','screenshot_element','evaluate'])
        self.app.click_publish.assert_called_once_with(5)
