import unittest,json,os,sys,subprocess,tempfile
from contextlib import ExitStack
from unittest.mock import Mock,patch
from pathlib import Path
import server, platform_xhs, platform_xhs_tests
sys.path.insert(0,str(server.XHS_SKILL_DIR/'scripts'))
from xhs import publish as p
OK=dict(permission='仅自己可见',button='可见',menu=False,issue='',success=False)
OPEN={**OK,'menu':True}
EXIT={**OPEN,'hidden':True,'permission_exit':True,'publish_document':123.5}

class Checks(unittest.TestCase):
    def setUp(self):
        self.page=Mock()
        self.page.click_publish_button.return_value={'clicked':True,'method':'test'}
        self.page.evaluate.side_effect=['file:///synthetic',OK]
        self.enterContext(patch.dict(os.environ, XHS_EXPECTED_PUBLISH_TAB='11',XHS_EXPECTED_SCHEDULE='',XHS_EXPECTED_VISIBILITY='仅自己可见'))
        self.enterContext(patch.object(p,'_require_schedule'))
        self.enterContext(patch.object(p,'_captcha_state',return_value={'visible':False}))
        self.enterContext(patch.object(p,'sleep_random'))
        self.enterContext(patch.object(p.time,'sleep'))
    def test_close(self):
        self.page.evaluate.side_effect=[{**OK,'permission':'公开可见'},True,OPEN,OPEN,OPEN,OK]
        p._set_visibility(self.page,'仅自己可见')
        self.page.press_key.assert_called_once_with('Escape')
        self.page.click_element.assert_called_once()
    def test_hidden_permission_exiting_needs_one_frame_and_real_readback(self):
        state={**EXIT}
        def render(selector):
            self.assertEqual(selector,'.d-dropdown')
            state.update(menu=False,permission_exit=False)
            return b'discard-this-image'
        self.page.evaluate.side_effect=lambda js:state.copy()
        self.page.screenshot_element.side_effect=render
        self.assertIsNone(p._set_visibility(self.page,'仅自己可见'))
        self.page.screenshot_element.assert_called_once_with('.d-dropdown')
        self.page.press_key.assert_not_called()
        self.page.click_publish_button.assert_not_called()
        self.page.click_element.assert_not_called()

    def test_hidden_permission_never_requests_a_frame_for_other_states(self):
        for changes in [dict(hidden=False),dict(permission_exit=False),dict(publish_document=None),
                        dict(issue='限制发布'),dict(issue='安全验证'),dict(issue='有平台提示'),
                        dict(button='发布控件被遮挡或在视口外'),dict(success=True),dict(permission='公开可见')]:
            with self.subTest(changes=changes):
                self.page.evaluate.side_effect=[EXIT]+[{**EXIT,**changes}]*10
                with self.assertRaises(p.PublishError):p._set_visibility(self.page,'仅自己可见')
                self.page.screenshot_element.assert_not_called()
        self.page.evaluate.side_effect=[EXIT]*11
        with patch.object(p,'_captcha_state',return_value={'visible':True}):
            with self.assertRaisesRegex(p.PublishError,'安全验证'):p._set_visibility(self.page,'仅自己可见')
        self.page.screenshot_element.assert_not_called()
        self.page.click_publish_button.assert_not_called()

    def test_hidden_permission_frame_never_substitutes_for_guarded_readback(self):
        for changed in [dict(menu=True),dict(permission='公开可见'),dict(publish_document=999),
                        dict(hidden=False),dict(issue='登录失效'),dict(success=True),dict(button='发布控件不可用'),
                        dict(issue='安全验证'),dict(issue='有平台提示'),dict(frame_error=True),dict(empty_frame=True)]:
            with self.subTest(changed=changed):
                self.page.reset_mock()
                state={**EXIT}
                def render(selector):
                    if changed.get('frame_error'):raise RuntimeError('do-not-log-image')
                    state.update(menu=False,permission_exit=False)
                    state.update(changed)
                    return b'' if changed.get('empty_frame') else b'do-not-log-image'
                self.page.screenshot_element.side_effect=render
                self.page.evaluate.side_effect=lambda js:state.copy()
                with self.assertRaises(p.PublishError) as error:p._set_visibility(self.page,'仅自己可见')
                self.assertNotIn('do-not-log-image',str(error.exception))
                self.page.screenshot_element.assert_called_once_with('.d-dropdown')
                self.page.click_publish_button.assert_not_called()
                self.page.press_key.assert_not_called()
                self.page.click_element.assert_not_called()
    def test_open_or_mismatch_stop(self):
        self.page.evaluate.side_effect=[OPEN]*11
        with self.assertRaisesRegex(p.PublishError,'收起'):p._set_visibility(self.page,'仅自己可见')
        self.page.press_key.assert_called_once_with('Escape')
        self.page.evaluate.side_effect=[OK,True]+[OK]*10
        with self.assertRaisesRegex(p.PublishError,'回读'):p._set_visibility(self.page,'公开可见')
        self.page.click_publish_button.assert_not_called()
    def test_guard(self):
        for state in [dict(menu=True),dict(permission='公开可见'),dict(button='遮挡'),dict(issue='安全验证'),
                      dict(issue='登录失效'),dict(issue='限制发布'),dict(success=True)]:
            self.page.evaluate.side_effect=['file:///synthetic',{**OK,**state}]
            with self.assertRaises(p.PublishError):p.click_publish_button(self.page)
        self.page.click_publish_button.assert_not_called()
    def test_postclick(self):
        for state in [dict(issue='登录失效'),dict(issue='限制发布'),dict(issue='平台提示提交失败'),dict(issue='安全验证'),None]:
            self.page.evaluate.side_effect=['file:///synthetic',OK,state]
            with self.assertRaises(p.PublishError):p.click_publish_button(self.page)
            self.page.click_publish_button.assert_called_once()
            self.page.reset_mock()
    def test_timeout(self):
        self.page.evaluate.side_effect=['file:///synthetic',OK,{**OK,'hidden':True}]
        with patch.object(p.time,'monotonic',side_effect=[0,1,2,3,4,5,6,52,53]):
            with self.assertRaisesRegex(p.PublishError,'页面在后台.*无平台提示'):p.click_publish_button(self.page)
        self.page.click_publish_button.assert_called_once()
    def test_success(self):
        self.page.evaluate.side_effect=['file:///synthetic',OK,dict(confirmed=True)]
        self.assertTrue(p.click_publish_button(self.page)['confirmed'])
        self.page.click_publish_button.assert_called_once()

    def test_exact_official_success_page_only_after_this_click(self):
        creator='https://creator.xiaohongshu.com'
        before=creator+'/publish/publish?source=official'
        after=creator+'/publish/success?source=official&bind_status=1'
        def expression(initial):
            page=Mock()
            page.evaluate.return_value={}
            p._publish_page_state(page,initial)
            return page.evaluate.call_args.args[0]
        samples=[
            ('confirmed',before,after,True),
            ('old_page',after,after,False),('old_page_query',after,after+'&other=1',False),
            ('foreign_before','https://fixture.invalid/publish/publish',after,False),
            ('insecure_before',before.replace('https:','http:'),after,False),
            ('foreign_after',before,after.replace('xiaohongshu.com','xiaohongshu.com.invalid'),False),
            ('insecure_after',before,after.replace('https:','http:'),False),
            ('other_path',before,creator+'/new/note-manager',False),
            ('path_suffix',before,creator+'/publish/success/other',False),
            ('just_editor',before,before,False),('missing',before,after,False),
            ('duplicate',before,after,False),('hidden',before,after,False),
            ('hidden_parent',before,after,False),('wrong_heading',before,after,False),
            ('negative',before,after,False),('risk',before,after,False),
            ('login',before,after,False),('restriction',before,after,False),
            ('dialog',before,after,False),('error',before,after,False),
            ('query_without_heading',before,after+'&published=true',False),
        ]
        data=[dict(mode=mode,js=expression(start),url=url) for mode,start,url,_ in samples]
        # Evaluate the production read-only expression in a local JS context.
        script=r"""
        const vm=require('node:vm'),fs=require('node:fs');
        const results=JSON.parse(fs.readFileSync(0,'utf8')).map(({mode,js,url})=>{
          const el=(innerText,off=false)=>({innerText,off,getClientRects:()=>[{}],getBoundingClientRect:()=>({width:90,height:25})});
          const title=el(({wrong_heading:'发布成功啦',negative:'未发布成功'})[mode]||'发布成功',mode==='hidden');
          if(mode==='hidden_parent')title.parentElement=el('',true);
          const notice=({risk:'安全验证',login:'请先登录',restriction:'限制发布',error:'发布失败'})[mode];
          const document={hidden:true,visibilityState:'hidden',querySelectorAll:s=>{
            if(s==='.success-content .success-title'){
              if(['missing','query_without_heading'].includes(mode))return [];
              return mode==='duplicate'?[title,el('发布成功')]:[title];
            }
            if(s.includes('role="dialog"')&&mode==='dialog')return [el('需确认')];
            if(s.includes('role="alert"')&&notice)return [el(notice)];
            return [];
          }};
          return vm.runInNewContext(js,{document,URL,location:new URL(url),performance:{timeOrigin:1},
            getComputedStyle:e=>({display:'block',visibility:'visible',opacity:e.off?'0':'1'})});
        });
        process.stdout.write(JSON.stringify(results));
        """
        results=json.loads(subprocess.run(['node','-e',script],input=json.dumps(data),capture_output=True,
                                          text=True,check=True).stdout)
        for (case,_,_,expected),state in zip(samples,results):
            with self.subTest(case=case):
                self.assertIs(state['confirmed'],expected)
        self.page.evaluate.side_effect=[before,OK,results[0]]
        result=p.click_publish_button(self.page)
        self.assertEqual(result,dict(confirmed=True,method='test'))
        self.page.click_publish_button.assert_called_once()
        self.page.reset_mock()
        self.page.evaluate.side_effect=[before,OK,results[0]]
        with patch.object(p,'_captcha_state',side_effect=[{'visible':False},{'visible':True}]):
            with self.assertRaisesRegex(p.PublishError,'安全验证'):p.click_publish_button(self.page)
        self.page.click_publish_button.assert_called_once()
        self.page.reset_mock()
        self.page.evaluate.side_effect=[before,OK,results[0]]
        self.page.click_publish_button.return_value={'clicked':False}
        with self.assertRaisesRegex(p.PublishError,'未找到发布按钮'):p.click_publish_button(self.page)
        self.page.click_publish_button.assert_called_once()
        self.assertEqual(self.page.evaluate.call_count,2)
    def test_timing(self):
        with tempfile.TemporaryDirectory() as t,patch.object(server,'APP_ROOT',Path(t)):
            server._click_timing(0,"xhs: XHS_TIMING dispatch 450\nhttps://example.invalid/abc\nXHS_TIMING clicked 610\nXHS_TIMING unknown 75")
            data=json.loads((Path(t)/'data/publish-click.log').read_text())
            self.assertEqual(set(data),{'at','total_ms','dispatch_ms','clicked_ms'})
            self.assertEqual(data['clicked_ms'],610)
    def test_failure_detail(self):
        with tempfile.TemporaryDirectory() as t,patch.object(server,'DB_PATH',Path(t)/'t.sqlite'),patch.object(server,'active_profile_dir',return_value='P'),patch.object(server,'run_xhs_cli',return_value={'ok':False,'json':{'error':'已触发发布但未收到平台确认，状态不明（页面在后台） https://example.invalid/abc'}}) as cli:
            server.init_db()
            result=server.click_publish()
            cli.assert_called_once()
            self.assertTrue(result['uncertain'])
            self.assertIn('页面在后台',result['message'])
            self.assertNotIn('example',result['message'])
class Platform(unittest.TestCase):
    setUp=platform_xhs_tests.XHSDistributionTests.setUp
    prepare=platform_xhs_tests.XHSDistributionTests.prepare
    def test_preserve(self):
        request=self.prepare()
        self.app.click_publish.return_value={'ok':False,'message':'发布控件被遮挡，未点击'}
        with patch('publish_checks.verify',return_value={}):
            result=platform_xhs.submit(self.app,request)
        self.assertEqual(result['status'],'unknown')
        self.assertIn('被遮挡',result['attempts'][-1]['detail'])
        self.assertIn('elapsed_ms',result['attempts'][-1])
        self.app.click_publish.assert_called_once()


class ManagementView(unittest.TestCase):
    """Exercise the exact JS sent to the workbench with a local, time-varying DOM."""
    fixture = r"""
const vm = require('vm'), readline = require('readline');
let clicks=0, tick=0, after=0;
function render(mode) {
  tick++;
  if (clicks) after++;
  const initializing=tick<3 && !clicks;
  const early=clicks && clicks<3; // Filter clicked before the first load completed.
  const switched=clicks && !early && mode!=='reset';
  const active=switched?'已发布':'全部 134';
  const nodes=[];
  function node(parent, cls, text='', style={}) {
    const e={parentElement:parent,className:cls,innerText:text,style,attrs:{},
      matches:q=>q.split(',').some(s=>{
        const part=s.trim().split(/\s+/).pop();
        return part.startsWith('.') && part.slice(1).split('.').every(name=>cls.split(' ').includes(name))
          || part==='[aria-busy="true"]' && e.attrs['aria-busy']==='true';
      }),
      getBoundingClientRect:()=>({width:610,height:177}),
      getClientRects:()=>[1],
      getAttribute:k=>e.attrs[k]||null,
      contains:v=>v===e||!!(v?.parentElement&&e.contains(v.parentElement)),
      closest:q=>e.matches(q)?e:parent?.closest(q),
      querySelectorAll:q=>nodes.filter(n=>n!==e&&e.contains(n)&&n.matches(q)),
      querySelector:q=>e.querySelectorAll(q)[0],
      classList:{contains:key=>cls.split(' ').includes(key)}
    };
    nodes.push(e);
    return e;
  }
  const document=node(null,'root');
  const area=node(document,'notes-container');
  for (const title of ['全部 134','已发布','审核中','未通过']) {
    const tab=node(area,'tab-item'+(title===active?' tab-item--active':''),title);
    tab.click=()=>{if(title!=='已发布'||clicks)throw Error('unexpected click');clicks=tick};
  }
  const panel=node(area,'panel'), pane=node(panel,'d-tabs-pane'), grid=node(pane,'content');
  const loading=initializing||switched&&(mode==='busy'||after<3);
  if(loading)node(panel,'loading d-loading-mask');
  const add=(wrapper, title='山谷',id='a'.repeat(24))=>{
    const badge=mode==='conflict'?'公开可见':'仅自己可见';
    const date='2026-12-28 11:49';
    const card=node(wrapper,'note-card',[badge,title,date,'0'].join('\n'));
    card.attrs['data-impression']=JSON.stringify({noteTarget:{value:{noteId:id}}});
    node(card,'note-card__title',title);
    node(card,'note-card__time',date);
    node(card,'permission_msg',badge);
    if(mode==='review')node(card,'note-card__status','审核中');
  };
  const stale=switched&&(after<4||mode==='flapping'&&after%2);
  for(let i=0;i<12;i++)add(grid,i?'其他'+i:stale?'切换前':'山谷',(10+i).toString(16).padStart(24,'a'));
  if(early||mode==='duplicate'||mode==='reset')
    for(let i=0;i<12;i++)add(grid,i?'其他'+i:'山谷',(10+i).toString(16).padStart(24,'a'));
  if(mode==='hidden'||mode==='twoPanels')
    add(node(panel,'d-tabs-pane','',mode==='hidden'?{opacity:'0'}:{}),'其他面板');
  const location=new URL('https://creator.xiaohongshu.com/new/note-manager');
  return {location,document,getComputedStyle:e=>({display:'flex',opacity:'1',visibility:'visible',...e.style})};
}
readline.createInterface({input:process.stdin}).on('line',line=>{
  const [mode,expr]=JSON.parse(line);
  try { const value=vm.runInNewContext(expr,render(mode));
    console.log(JSON.stringify({value,clicks,after,tick}));
  } catch(e) {console.log(JSON.stringify({error:String(e)}));}
});"""

    def read(self, mode='normal', published=True):
        import publish_checks
        with subprocess.Popen(['node','-e',self.fixture],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                              text=True) as proc:
            def evaluate(expression):
                print(json.dumps([mode,expression]),file=proc.stdin,flush=True)
                self.last=json.loads(proc.stdout.readline())
                self.assertNotIn('error',self.last)
                return self.last['value']
            page=Mock()
            page.evaluate.side_effect=evaluate
            with patch.object(publish_checks,'page_for',return_value=page), patch.object(publish_checks.time,'sleep'):
                try:
                    return publish_checks.read_management(None,published,client='fixture')
                finally:
                    proc.stdin.close()

    def match(self, rows):
        from publish_checks import match_receipt
        return match_receipt(rows,dict(title='山谷',visibility='仅自己可见',expected_work_id='a'*24,
                                     receipt_reference_time='2026-12-28T11:49:10+08:00'))

    def test_filter_waits_for_initial_cards_then_the_new_stable_list(self):
        rows=self.read()
        self.assertEqual(len(rows),12)
        self.assertGreaterEqual(self.last['clicks'],4)
        self.assertGreaterEqual(self.last['after'],5)
        self.assertTrue(all(row['published_context'] for row in rows))
        self.assertEqual(rows[0]['status_text'],'仅自己可见')
        self.assertEqual(self.match(rows)['status'],'published')

    def test_all_remains_unconfirmed_and_hidden_pane_does_not_count(self):
        rows=self.read('hidden',False)
        self.assertEqual(self.last['clicks'],0)
        self.assertEqual(len(rows),12)
        self.assertEqual(rows[0]['status_text'],'仅自己可见')
        self.assertEqual(self.match(rows)['status'],'unconfirmed')
        self.assertEqual(self.match(self.read('hidden'))['status'],'published')

    def test_unstable_or_ambiguous_views_fail_closed(self):
        for mode,filtered in [('reset',True),('duplicate',False),('twoPanels',False),('busy',True),('flapping',True)]:
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                self.read(mode,filtered)

    def test_filter_does_not_override_visibility_or_review(self):
        self.assertEqual(self.match(self.read('conflict'))['status'],'unconfirmed')
        self.assertEqual(self.match(self.read('review'))['status'],'reviewing')
