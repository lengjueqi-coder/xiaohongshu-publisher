"""Exercise the background calendar with an isolated application and a synthetic DOM."""
import json
from pathlib import Path
import subprocess
import unittest
from unittest.mock import Mock, patch
import platform_publishing_tests as base
from platform_bridge import Page,background_session

SLOT='2026-12-29 07:35'

class Calendar(unittest.TestCase):
    publisher=base.PlatformPublishingTests.publisher
    setUp=base.PlatformPublishingTests.setUp

    def run_case(self,mode):
        (Path(self.tmp.name)/'test.sqlite3').unlink(missing_ok=True)
        pub=self.publisher()
        draft={**self.payload,'schedule_time':SLOT,'publish_mode':'scheduled','visibility':'public'}
        snap={**self.snapshot,'risky':False,'radios':['公开','不允许','不同时发布','定时发布'],
              'fields':{**self.snapshot['fields'],'schedule_time':SLOT}}
        page=Mock(platform='douyin',client='client',tab_id=1)
        state=dict(open=True,frozen=True)
        def dom(action,**params):
            if action=='exists':return state['open']
            if action=='read_field':return snap['fields']['schedule_time']
            if action=='finish_douyin_calendar_exit':return False
            raise AssertionError(action)
        def key(action,**params):
            self.assertEqual((action,params),('key',{'key':'Escape'}))
            if not state['frozen'] and mode!='stays_open':state['open']=False
        def render(reason,kind,**params):
            self.assertEqual((reason,kind),('calendar_entry','image'))
            self.assertEqual((params['slot'],params['document']),(SLOT,100))
            if mode=='changed':snap['fields']={**snap['fields'],'schedule_time':'2026-12-29 07:36'}
            if mode=='other_account':snap['account_id']='other'
            if mode=='other_media':snap['media']=['changed']
            if mode=='other_copy':snap['fields']={**snap['fields'],'title':'不同'}
            if mode=='captcha':snap['risky']=True
            if mode=='closed':state['open']=False
            state['frozen']=mode=='frozen'
            return True
        def trigger(**params):
            self.assertEqual(params,{'field':'schedule_time'})
        if mode=='warning':snap['errors']=['官方警告']
        if mode=='wrong_draft':snap['fields']['title']='不同'
        if mode=='missing_manifest':pub.uploads.clear()
        if mode=='wrong_client':page.client='new'
        if mode=='wrong_files':self.file.write_bytes(b'file changed')
        page.dom.side_effect=dom
        page.call.side_effect=key
        page.click.side_effect=trigger
        page.snapshot.side_effect=lambda **kw:dict(snap)
        page.douyin_calendar_entry.side_effect=lambda slot:100 if state['frozen'] else None
        page.request_background_frame.side_effect=render
        with patch('platform_publishing.time.sleep'),patch.object(pub,'_halt'):
            if mode in ('closed','escape'):
                pub._close_douyin_calendar(page,draft)
                self.assertEqual(snap['fields']['schedule_time'],SLOT)
                self.assertFalse(state['open'])
            else:
                with self.assertRaises(ValueError):pub._close_douyin_calendar(page,draft)
            self.assertEqual(page.request_background_frame.call_count,0 if mode in
                ('missing_manifest','wrong_draft','warning','wrong_client','wrong_files') else 1)
            self.assertEqual(page.call.call_count,1 if mode in ('escape','stays_open') else 0)
            self.assertEqual(page.click.call_count,1 if mode=='stays_open' else 0)

    def test_frozen_entry_renders_before_closing(self):
        self.run_case('escape')

    def test_close_completed_on_first_frame(self):
        self.run_case('closed')

    def test_untrusted_or_still_open_never_submits(self):
        for mode in ('wrong_client','missing_manifest','wrong_draft','warning','changed','other_account',
                     'other_copy','other_media','captcha','frozen','stays_open','wrong_files'):
            with self.subTest(mode=mode):self.run_case(mode)

class BridgeCalendar(unittest.TestCase):
    script=r"""
const vm=require('vm');
const js=JSON.parse(require('fs').readFileSync(0,'utf8'));
function test(mode) {
  const el=(innerText='')=>({getClientRects:()=>[{}],innerText});
  const input={...el(),value:mode==='input'?'2026-12-29 07:36':'2026-12-29 07:35'};
  const wrapper={...el(),contains:()=>mode==='inside',matches:s=>mode!=='other'&&s==='.semi-animated.semi-semi-tooltip-bounceIn',
    querySelectorAll:s=>s==='.semi-datepicker'?[el()]:s==='.semi-datepicker-switch-date'?[el(mode==='date'?'2026-12-30':'2026-12-29')]:
      s==='.semi-datepicker-switch-time'?[el(mode==='minute'?'07:36':'07:35')]:[]};
  const document={visibilityState:mode==='foreground'?'visible':'hidden',timeline:{currentTime:mode==='running'?125:0},
    querySelectorAll:s=>s==='.semi-popover-wrapper-show'?(mode==='duplicate'?[wrapper,wrapper]:[wrapper]):
      s==='input[placeholder="日期和时间"]'?[input]:s.includes('[role=alert]')&&mode==='warning'?[el()]:[]};
  const location={origin:'https://creator.douyin.com',pathname:'/creator-micro/content/post/'+(mode==='not_image'?'video':'image')};
  const getComputedStyle=e=>({opacity:mode!=='shown'&&e===wrapper?'0':'1',visibility:'visible'});
  return vm.runInNewContext(js,{document,location,performance:{timeOrigin:177},getComputedStyle});
}
const keys=['good','input','minute','date','duplicate','inside','foreground','warning','not_image','running','other','shown'];
console.log(JSON.stringify(Object.fromEntries(keys.map(k=>[k,test(k)]))));
"""

    def page(self):
        return Page(dict(platform='douyin',client_id='local',tab_id=10))

    def test_precise_browser_predicate(self):
        page=self.page()
        with patch('platform_bridge.rpc',return_value=177) as bridge,background_session():
            page.background_input()
            self.assertEqual(page.douyin_calendar_entry(SLOT),177)
            expression=bridge.call_args.kwargs['expression']
            self.assertIs(bridge.call_args.kwargs['readOnly'],True)
        proc=subprocess.run(['node','-e',self.script],input=json.dumps(expression),text=True,capture_output=True)
        self.assertEqual(proc.returncode,0,proc.stderr)
        data=json.loads(proc.stdout)
        self.assertEqual(data.pop('good'),177)
        for key in ('running','other','shown'):
            self.assertIsNone(data.pop(key))
        for key,value in data.items():
            self.assertIs(value,False,key)

    def test_same_document_required_and_no_saved_pixels(self):
        for mode in ('ok','changed_before','changed_after','no_frame','warning','no_session'):
            with self.subTest(mode=mode):
                page=self.page()
                actions=[]
                def rpc(client,platform,action,**params):
                    actions.append(action)
                    if action=='evaluate':
                        self.assertIs(params.get('readOnly'),True)
                        if 'screenshot' in actions:return 178 if mode=='changed_after' else 177
                        if mode=='warning':return False
                        return 178 if mode=='changed_before' else 177
                    if action=='screenshot':return {} if mode=='no_frame' else {'data':'not_for_storage'}
                    return True
                def render():
                    return page.request_background_frame('calendar_entry','image',slot=SLOT,document=177)
                with patch('platform_bridge.rpc',side_effect=rpc),background_session():
                    if mode!='no_session':page.background_input()
                    if mode=='ok':
                        self.assertIs(render(),True)
                    else:
                        with self.assertRaises(ValueError) as failure:render()
                        self.assertNotIn('not_for_storage',str(failure.exception))
                self.assertEqual(actions.count('screenshot'),int(mode in ('ok','no_frame','changed_after')))
                self.assertFalse(set(actions)-{'background_begin','evaluate','screenshot','background_end'})
