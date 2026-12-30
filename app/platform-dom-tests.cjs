const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, 'static/platform-dom.js'), 'utf8');

function management(platform, {title, status, post, body, capture_album, capture_video, summary}) {
  const element = (value) => ({innerText:value, getClientRects:()=>[{}]});
  const card = {
    ...element(body), getAttribute:()=>null, querySelectorAll:()=>[],
    querySelector(selector) {
      if(selector.includes('info-status-')) return element(status);
      if(selector.includes('title')) return element(title);
      return null;
    },
  };
  if(platform==='douyin')card.__reactFiber$test={memoizedProps:{},return:{memoizedProps:{data:post}}};
  else card.__vue__={$props:{post}};
  const root = {body:element(summary||''),querySelector:()=>null, querySelectorAll:()=>[card]};
  const fn = vm.runInNewContext('('+source+')', {document:root, getComputedStyle:()=>({visibility:'visible'}), URL});
  return fn({action:'management',platform,capture_album,capture_video});
}

test('current Douyin cards preserve native work ID, title and status separately from caption', async()=>{
  const [row]=await management('douyin',{
    title:'填写验证。正文说定时与审核失败',status:'已发布',body:'填写验证。正文说定时与审核失败\n已发布',
    post:{aweme_id:'123456',create_time:1000,share_url:'https://www.iesdouyin.com/share/note/123456/?tracking=private'},
  });
  assert.equal(row.id,'123456');assert.equal(row.created_at,1000);
  assert.equal(row.title,'填写验证。正文说定时与审核失败');assert.equal(row.status_text,'已发布');
  assert.equal(row.url,'https://www.iesdouyin.com/share/note/123456/');
});

test('Channels scheduled wording in the caption is excluded from status text', async()=>{
  const [row]=await management('channels',{
    title:'定时视频验证',body:'定时视频验证\n2026年11月19日 02:33\n分享',
    post:{objectId:'export/actual',createTime:1000,status:1},
  });
  assert.equal(row.id,'export/actual');assert.equal(row.native_status,1);
  assert.equal(row.status_text.includes('定时'),false);
});

test('Channels navigation preserves existing media instead of replacing a draft', async()=>{
  let navigated=false;
  const media={getClientRects:()=>[{}]};
  const root={querySelector:()=>null,querySelectorAll:selector=>selector==='.thumb-item,video'?[media]:[]};
  const fn=vm.runInNewContext('('+source+')',{document:root,getComputedStyle:()=>({visibility:'visible'})});
  await assert.rejects(fn({action:'navigate_empty_channels',platform:'channels',path:'/platform/post/create'}),/已有素材/);
  assert.equal(navigated,false);
});

test('Channels empty-form navigation uses the authenticated official router', async()=>{
  let target='';
  const app={$route:{path:'/platform'},$router:{async push(value){target=value;}}};
  const root={querySelector:selector=>selector==='#app'?{__vue__:app}:null,querySelectorAll:()=>[]};
  const fn=vm.runInNewContext('('+source+')',{document:root,getComputedStyle:()=>({visibility:'visible'})});
  await fn({action:'navigate_empty_channels',platform:'channels',path:'/platform/post/finderNewLifeCreate'});
  assert.equal(target,'/platform/post/finderNewLifeCreate');
});

function clickPoint(rect, covered=false){
  const target={innerText:'发布',className:'',getClientRects:()=>[{}],getAttribute:()=>null,scrollIntoView(){},getBoundingClientRect:()=>rect,contains:hit=>hit===target};
  const root={querySelector:()=>null,querySelectorAll:selector=>selector==='button'?[target]:[],elementFromPoint:()=>covered?{}:target};
  const fn=vm.runInNewContext('('+source+')',{document:root,getComputedStyle:()=>({visibility:'visible'}),innerWidth:500,innerHeight:712});
  return fn({action:'point',platform:'douyin',button:'发布'});
}

test('offscreen publish button never returns a negative click coordinate', async()=>{
  await assert.rejects(clickPoint({left:-194,right:-74,top:600,bottom:632}),/可见区域外/);
});

test('covered publish button stops instead of clicking the overlay', async()=>{
  await assert.rejects(clickPoint({left:20,right:140,top:600,bottom:632},true),/遮挡/);
});

test('partially visible controls use the visible portion only', async()=>{
  const point=await clickPoint({left:-100,right:100,top:600,bottom:632});
  assert.equal(point.x,50);assert.equal(point.y,616);
});

test('Channels selects a track with the row action without triggering preview', async () => {
  let selected = false;
  let hovered = false;
  const row = {
    innerText: '测试曲', getClientRects: () => [{}], matches: s => s === '.bgm-item-wrap',
    dispatchEvent: event => { hovered = event.type === 'mouseenter'; },
    querySelectorAll: s => s === 'button' && hovered ? [{innerText:'选择',click:()=>{ selected = true; }}] : [],
    click() { throw Error('点到了试听'); }
  };
  const root = {querySelector:()=>null, querySelectorAll:()=>[row]};
  class MouseEvent { constructor(type) { this.type = type; } }
  const fn = vm.runInNewContext('('+source+')', {document:root, MouseEvent, getComputedStyle:()=>({visibility:'visible'})});
  await fn({action:'activate', platform:'channels', field:'music', option:'测试曲'});
  assert.equal(selected, true);
});

test('Channels cover confirm picks the official primary button when the wrapper also matches', async () => {
  const button = (className, rect) => ({
    innerText: '确认', className, getClientRects: () => [{}], scrollIntoView() {},
    getBoundingClientRect: () => rect,
  });
  const dialog = {
    outerHTML: '', getClientRects: () => [{}], innerText: '编辑封面',
    querySelectorAll: s => s === 'button' ? [
      button('weui-desktop-btn_wrp', {left:1,top:1,width:10,height:10}),
      button('weui-desktop-btn weui-desktop-btn_primary', {left:100,top:200,width:60,height:30}),
    ] : [],
  };
  const shadow = {querySelector:()=>dialog, querySelectorAll:()=>[dialog]};
  const root = {querySelector:s=>s==='wujie-app'?{shadowRoot:shadow}:null, querySelectorAll:()=>[]};
  const fn = vm.runInNewContext('('+source+')', {document:root, getComputedStyle:()=>({visibility:'visible'}), URL});
  const point = await fn({action:'cover_confirm_point', platform:'channels'});
  assert.equal(point.x,130);assert.equal(point.y,215);
});

test('Channels native non-text description does not become spurious caption',async()=>{
  const [row]=await management('channels',{title:'摄影花絮',body:'摄影花絮\n将于2026年12月26日 04:00发表',
    post:{desc:{},objectId:'1234',createTime:123456,status:1}});
  assert.equal(row.description,'');
  assert.equal(row.id,'1234');
  assert.match(row.status_text,/04:00/);
});

test('Douyin form submits once and refuses an open calendar or foreground tab',async()=>{
  let count=0, blocked=false;
  const button={innerText:'发布',tagName:'BUTTON',disabled:false,className:'',getAttribute:()=>null,
    scrollIntoView(){},getClientRects:()=>[{}],getBoundingClientRect:()=>({left:5,right:125,top:10,bottom:50}),
    click(){count++},contains(hit){return hit===button}};
  const doc={hidden:true,querySelector:()=>null,querySelectorAll:s=>s==='button'||(blocked&&s.includes('.semi-datepicker'))?[button]:[],
    elementFromPoint:()=>button};
  const fn=vm.runInNewContext('('+source+')',{document:doc,getComputedStyle:()=>({visibility:'visible'}),
    innerWidth:1440,innerHeight:900,location:{origin:'https://creator.douyin.com',pathname:'/creator-micro/content/post/image'}});
  const submit=()=>fn({platform:'douyin',action:'submit_douyin',button:'发布'});
  await submit();assert.equal(count,1);
  blocked=true;await assert.rejects(submit(),/遮挡状态/);
  blocked=false;doc.hidden=false;await assert.rejects(submit(),/遮挡状态/);
  assert.equal(count,1);
});

test('Douyin compatibility probe never focuses or clicks title, even with an open calendar',async()=>{
  for(const closesAfter of [0,3,Infinity]){
    let ticks=0,clicks=0;
    const title={getClientRects:()=>[{}],focus(){},dispatchEvent(){},click(){clicks++}};
    const doc={querySelector:()=>null,querySelectorAll:s=>{
      if(s==='.semi-datepicker')return ticks<closesAfter?[title]:[];
      if(s.includes('semi-datepicker-day')||s.includes('日期和时间'))return [];
      if(s.includes('作品标题'))return [title];
      throw Error('unexpected target '+s);
    }};
    const fn=vm.runInNewContext('('+source+')',{document:doc,MouseEvent:class {},
      getComputedStyle:()=>({visibility:'visible'}),setTimeout:callback=>{ticks++;callback()}});
    const closed=await fn({platform:'douyin',action:'close_douyin_calendar'});
    assert.equal(closed,closesAfter===0);
    assert.equal(clicks,0);
    assert.equal(ticks,0);
  }
});

test('Douyin schedule trigger must be unique and unobstructed',async()=>{
  let clicks=0;
  const field={getClientRects:()=>[{}],className:'',value:'2026-12-27 23:35',getAttribute:()=>null,
    matches:()=>true,focus(){},scrollIntoView(){},getBoundingClientRect:()=>({left:10,right:110,top:10,bottom:40}),
    contains:e=>e===field,click(){clicks++}};
  let inputs=[field,field],hit=field;
  const doc={querySelector:()=>null,querySelectorAll:s=>s.includes('日期和时间')?inputs:[],elementFromPoint:()=>hit};
  const fn=vm.runInNewContext('('+source+')',{document:doc,getComputedStyle:()=>({visibility:'visible'}),innerWidth:1100,innerHeight:900});
  const trigger=()=>fn({action:'form_control',platform:'douyin',field:'schedule_time'});
  await assert.rejects(trigger(),/找不到官方设置/);
  inputs=[field];hit={};await assert.rejects(trigger(),/遮挡/);
  assert.equal(clicks,0);hit=field;await trigger();
  assert.equal(clicks,1);assert.equal(field.value,'2026-12-27 23:35');
});

test('Douyin distinguishes a collapsed date input from detached and expanded panels',async()=>{
  const field={getClientRects:()=>[{}]};
  let expanded=false,grid=false,detached=false,days=false;
  const box={...field,contains:e=>!detached&&e===field,querySelectorAll:()=>[field],
    matches:()=>expanded,querySelector:()=>grid?{}:null};
  const doc={querySelector:()=>null,querySelectorAll:s=>s==='.semi-datepicker'?[box]:
    s.includes('日期和时间')?[field]:days&&s.includes('semi-datepicker-day')?[field]:[]};
  const fn=vm.runInNewContext('('+source+')',{document:doc,getComputedStyle:()=>({visibility:'visible'})});
  const open=()=>fn({platform:'douyin',action:'exists',selector:'.semi-datepicker'});
  assert.equal(await open(),false);
  expanded=true;assert.equal(await open(),true);expanded=false;
  grid=true;assert.equal(await open(),true);grid=false;
  detached=true;assert.equal(await open(),true);detached=false;
  days=true;assert.equal(await open(),true);days=false;
  doc.activeElement=field;assert.equal(await open(),true);
});

test('Only the exact Douyin date exit animation may finish on the bound background post',async()=>{
  const slot='2026-12-27 23:35';
  let finishes=0,exiting=true;
  const field={getClientRects:()=>[{}],value:slot};
  const box={getClientRects:()=>[{}],classList:{contains:name=>exiting&&name==='semi-semi-tooltip-zoomOut'},
    querySelectorAll:s=>s==='.semi-datepicker'?[field]:[],getAnimations:()=>[a]};
  const a={animationName:'semi-tooltip-zoomOut',effect:{target:box},playState:'running',finish(){finishes++}};
  const doc={hidden:true,querySelector:()=>null,querySelectorAll:s=>s.includes('日期和时间')?[field]:s==='.semi-popover-wrapper-show'?[box]:[]};
  const location={origin:'https://creator.douyin.com',pathname:'/creator-micro/content/post/image'};
  const fn=vm.runInNewContext('('+source+')',{document:doc,location,getComputedStyle:()=>({visibility:'visible'})});
  const finish=()=>fn({action:'finish_douyin_calendar_exit',platform:'douyin',media_type:'image',slot});
  doc.hidden=false;await assert.rejects(finish(),/不一致/);doc.hidden=true;
  field.value+='1';await assert.rejects(finish(),/不一致/);field.value=slot;
  exiting=false;assert.equal(await finish(),false);exiting=true;
  a.effect.target=field;await assert.rejects(finish(),/未找到/);a.effect.target=box;
  assert.equal(finishes,0);assert.equal(await finish(),true);
  assert.equal(finishes,1);assert.equal(field.value,slot);
});

test('Channels finishes only a transparent outgoing declaration list belonging to the confirmed field',async()=>{
  const slot='无需标注',visible={getClientRects:()=>[{}]};
  let count=0,exiting=true,opacity='0',selected=slot;
  const label={innerText:'视频标注'};
  const select={querySelector:s=>s==='.select-display'?{innerText:slot}:null,contains:e=>e===panel};
  const row={...visible,querySelector:s=>s==='.label'?label:s==='.mark-tag-select'?select:null};
  const panel={...visible,matches:s=>exiting&&s.includes('zoom-in-top-leave-active'),
    querySelectorAll:s=>s==='.mark-tag-option.is-selected'?[{...visible,innerText:selected}]:[],
    getAnimations:()=>[transition]};
  const transition={playState:'running',transitionProperty:'opacity',effect:{target:panel},finish(){count++}};
  let panels=[panel];
  const shadow={querySelectorAll:s=>s==='.form-item'?[row]:s==='.mark-tag-options'?panels:[]};
  const doc={hidden:true,querySelector:s=>s==='wujie-app'?{shadowRoot:shadow}:null};
  const location={origin:'https://channels.weixin.qq.com',pathname:'/platform/post/finderNewLifeCreate'};
  const fn=vm.runInNewContext('('+source+')',{document:doc,location,getComputedStyle:()=>({visibility:'visible',opacity})});
  const finish=()=>fn({action:'finish_channels_declaration_exit',platform:'channels',value:slot,media_type:'image'});
  doc.hidden=false;await assert.rejects(finish(),/发布页/);doc.hidden=true;
  panels=[panel,panel];await assert.rejects(finish(),/不唯一/);panels=[panel];
  selected='其他声明';await assert.rejects(finish(),/声明/);selected=slot;
  exiting=false;await assert.rejects(finish(),/退出/);exiting=true;
  opacity='1';await assert.rejects(finish(),/退出/);opacity='0';
  transition.effect.target=select;await assert.rejects(finish(),/动画/);transition.effect.target=panel;
  assert.equal(count,0);assert.equal(await finish(),true);assert.equal(count,1);
  panels=[];assert.equal(await finish(),false);assert.equal(count,1);
});

test('Channels reads hidden native date, hour, minute, inner and outer values and blocks a changed slot at the final point',async()=>{
  const requested='2026-12-27 23:35';
  const visible={getClientRects:()=>[{}]},plain=textContent=>({textContent});
  const hour=plain('23'),minute=plain('35'),day=plain('27'),inner={value:'23:35'};
  let open=false,duplicate=false;
  const picker={querySelectorAll:s=>{
    if(s.includes('panel__label'))return [plain('2026年'),plain('12月')];
    if(s.includes('table'))return [day];
    if(s.includes('time__hour'))return [hour];
    if(s.includes('time__minute'))return duplicate?[minute,minute]:[minute];
    if(s.includes('请选择时间'))return [inner];
    if(s.includes('picker__dd'))return open?[visible]:[];
    throw new Error('unexpected selector '+s);
  }};
  const field={...visible,value:requested,closest:s=>s.includes('date-time')?picker:null};
  const button={...visible,innerText:'发表',tagName:'BUTTON',className:'',getAttribute:()=>null,
    scrollIntoView(){},getBoundingClientRect:()=>({left:10,right:80,top:10,bottom:50}),contains:e=>e===button,
    click(){throw Error('point must never click')}};
  const label={...visible,innerText:'定时',querySelector:()=>({checked:true})};
  const opposite={...visible,innerText:'不定时',querySelector:()=>({checked:false})};
  const shadow={querySelectorAll:s=>s.includes('请选择发表时间')?[field]:s==='button'?[button]:s==='label'?[label,opposite]:[],
      elementFromPoint:()=>button};
  const doc={hidden:true,querySelector:s=>s==='wujie-app'?{shadowRoot:shadow}:null};
  const location={origin:'https://channels.weixin.qq.com',pathname:'/platform/post/finderNewLifeCreate'};
  const fn=vm.runInNewContext('('+source+')',{document:doc,location,getComputedStyle:()=>({visibility:'visible'}),innerWidth:1100,innerHeight:900});
  const read=()=>fn({action:'channels_schedule',platform:'channels'});
  const submitPoint=()=>fn({action:'point',platform:'channels',button:'发表',schedule_time:requested,media_type:'image'});
  assert.deepEqual({...await read()},{outer:requested,date:'2026-12-27',inner:'23:35',hour:'23',minute:'35',closed:true});
  assert.equal((await submitPoint()).x,45);
  for(const [element,prop,bad] of [[minute,'textContent','00'],[hour,'textContent','22'],[day,'textContent','28'],
                                    [inner,'value','23:00'],[field,'value','2026-12-27 23:00']]){
    const old=element[prop];element[prop]=bad;
    await assert.rejects(submitPoint(),/定时/);element[prop]=old;
  }
  duplicate=true;await assert.rejects(submitPoint(),/定时/);duplicate=false;
  open=true;await assert.rejects(submitPoint(),/定时/);open=false;
  location.pathname='/platform/post/create';await assert.rejects(submitPoint(),/定时/);
  assert.equal((await fn({action:'point',platform:'channels',button:'发表'})).x,45);
});

test('Douyin management exposes only typed permission evidence for this card, never a status code',async()=>{
  const rowFor=async status=>(await management('douyin',{
    title:'山间测试',body:'山间测试\n播放 0',status:'',
    post:{aweme_id:'1234567890123456789',create_time:1000,status_value:141,
      status:{aweme_id:'1234567890123456789',allow_share:true,author:'not-for-export',...status}},
  }))[0];
  for(const is_private of [true,false]){
    const flags={is_private,self_see:is_private,private_status:is_private?1:0};
    const row=await rowFor(flags);
    assert.deepEqual({...row.native_visibility},flags);
    assert.equal(row.native_status,undefined);
    assert.equal(row.status_value,undefined);
    assert(!JSON.stringify(row).includes('not-for-export'));
  }
  assert.equal((await rowFor({})).native_visibility,undefined);
  assert.equal((await rowFor({private_status:1})).native_visibility,null);
  assert.equal((await rowFor({private_status:0,self_see:false,is_private:'false'})).native_visibility,null);
  assert.equal((await rowFor({private_status:0,self_see:false,is_private:false,aweme_id:'other'})).native_visibility,null);
});

test('Channels albums expose only the original ordered media identities and verified rich text nodes',async()=>{
  const title='三组风景',content='天空\n远山',tags=['#插画','#艺术'];
  const body=title+'\n将于2026年12月28日 00:55发表';
  const rich=[{insert:title},{attributes:{header:1},insert:'\n'},{insert:content+' '},
    {attributes:{topic_ref:tags[0]},insert:tags[0]},{insert:' '},
    {attributes:{topic_ref:tags[1]},insert:tags[1]},{insert:' \n'},{insert:'\n\n'}];
  const post={objectId:'export/fixture_schedule',objectType:7,status:1,visibleType:1,
    createTime:1798382307,effectiveTime:1798390500,
    desc:{mediaType:2,description:rich.map(x=>x.insert).join(''),
      finderNewlifeDesc:{richTextTitle:title,richTextJson:JSON.stringify(rich)},
      media:[1,2,3].map(i=>({md5sum:'11111111-1111-4111-8111-11111111111'+i,fileSize:String(100+i),
        width:1200,height:1600,mediaType:2,thumbUrl:'do-not-export',url:'do-not-export'}))}};
  assert.equal((await management('channels',{title,post,body}))[0].album,undefined);
  const read=async()=>JSON.parse(JSON.stringify((await management('channels',{title,post,body,capture_album:true}))[0]));
  const row=await read();
  assert.equal(row.album.effective_time,post.effectiveTime);
  assert.equal(row.album.caption,title+'\n'+content+' '+tags.join(' '));
  assert.deepEqual(row.album.topics,tags);
  assert.deepEqual(row.album.media.map(m=>m.uuid),post.desc.media.map(m=>m.md5sum));
  assert(!JSON.stringify(row).includes('do-not-export'));
  for(const change of [
    r=>{r[3].attributes={};},r=>{r[3].attributes.topic_ref='#假话题';},
    r=>{r[1].attributes.header=2;},r=>{r[2].insert='天空远山 ';},r=>{r[2].insert={image:'do-not-export'};},
  ]){
    const copy=JSON.parse(JSON.stringify(rich));change(copy);
    post.desc.finderNewlifeDesc.richTextJson=JSON.stringify(copy);
    assert(!((await read()).album));
  }
  post.desc.finderNewlifeDesc.richTextJson='invalid';
  assert(!((await read()).album));
  post.desc.finderNewlifeDesc.richTextJson=JSON.stringify(rich);
  delete post.effectiveTime;
  assert.equal((await read()).album.effective_time,null);
});

test('Channels management returns an independently displayed image count only on one clear header',async()=>{
  const row=async summary=>(await management('channels',{summary,capture_album:true,title:'山间',
    body:'山间\n2026年12月28日 00:55\n分享',post:{objectId:'export/fixture_published'}}))[0];
  assert.equal((await row('图文管理\n图文 (11)\n发表图文')).album_total,11);
  for(const summary of ['视频 (11)','图文 (11)\n图文 (11)','已发表图文 (11)','图文','图文 (0)'])
    assert(!(await row(summary)).album_total);
});

test('workbench retains original reservation ID and displays the linked publication ID safely',()=>{
  const code=fs.readFileSync(path.join(__dirname,'static/distribution.js'),'utf8');
  const start=code.indexOf('function officialEvidence(');
  const show=vm.runInNewContext('('+code.slice(start,code.indexOf('function payloadFor(',start)).trim()+')',
    {URL,esc:s=>String(s).replaceAll('<','&lt;')});
  const result={work_id:'old_id',published_work_id:'new_id<script>'};
  const html=show({platform:'channels',result});
  assert.match(html,/预约.*old_id/);assert.match(html,/发表.*new_id/);assert(!html.includes('<script>'));
  assert.equal(show({platform:'douyin',result:{work_id:'original'}}),'作品 ID original');
});

test('Channels multi-topic spacing is normalized only between verified adjacent topic nodes',async()=>{
  const title='山间  清晨', content='天空  与云\n山谷  练习', topics=['#天空','#山谷','#云朵','#早晨','#摄影'];
  const post={objectId:'export/schedule_fixture',objectType:7,visibleType:1,status:1,
    createTime:1798482017,effectiveTime:1798500900,
    desc:{mediaType:2,finderNewlifeDesc:{richTextTitle:title},media:Array.from({length:6},(_,i)=>({
      md5sum:'22222222-2222-4222-8222-22222222222'+i,fileSize:String(3000+i),width:1242,height:1652,mediaType:2}))}};
  const body=title+'\n将于2026年12月29日 07:35发表';
  function native(spaces){
    const nodes=[{insert:title},{attributes:{header:1},insert:'\n'},{insert:content+' '}];
    topics.forEach((tag,i)=>{
      if(i)nodes.push({insert:spaces[i-1]});
      nodes.push({attributes:{topic_ref:tag},insert:tag});
    });
    return [...nodes,{insert:' '},{insert:'\n\n'}];
  }
  const text=nodes=>nodes.map(n=>n.insert).join('');
  const read=async(nodes,desc=text(nodes))=>{
    post.desc.description=desc;
    post.desc.finderNewlifeDesc.richTextJson=JSON.stringify(nodes);
    const [row]=await management('channels',{title,post,body,capture_album:true});
    return JSON.parse(JSON.stringify(row)).album;
  };
  for(const spaces of [['  ','  ','  ','  '],[' ','  ',' ','  '],[' ',' ',' ',' ']]){
    const nodes=native(spaces);
    const album=await read(nodes);
    assert.ok(album);
    assert.equal(album.caption,title+'\n'+content+' '+topics.join(' '));
    assert.equal(album.title,title);
    assert.deepEqual(album.topics,topics);
    assert.equal(album.effective_time,post.effectiveTime);
    assert.equal(album.visible_type,1);
    assert.deepEqual(album.media,post.desc.media.map(m=>({uuid:m.md5sum,width:m.width,height:m.height,size:+m.fileSize})));
    assert.equal(post.desc.description,text(nodes));
  }
  const make=()=>native(['  ','  ','  ','  ']);
  for(const separator of ['','   ','\t','\n','\u00a0',' \u00a0',' \t','\u200b ','正文 ',' #手写 ']){
    const nodes=make();nodes[6].insert=separator;
    assert.equal(await read(nodes),undefined,JSON.stringify(separator));
  }
  for (const change of [
    n=>delete n[5].attributes,n=>n[7].attributes.topic_ref='#伪造',
    n=>n[9].insert='#修改',n=>n[11].attributes={},
    n=>n[2].insert=content,n=>n[2].insert=content+' #正文伪话题 ',
    n=>n[0].insert=title+'改',n=>n[1].attributes.header=2,n=>n.push({insert:'字'}),
  ]){
    const nodes=make();change(nodes);
    assert.equal(await read(nodes),undefined);
  }
  const nodes=make();
  assert.equal(await read(nodes,text(nodes).replace('  #',' #')),undefined);
  assert.equal(await read(nodes,text(nodes).replace('山谷  练习','山谷  练习改')),undefined);
  const literal=make();literal[2].insert=content+'  ';
  assert.equal((await read(literal)).caption,title+'\n'+content+'  '+topics.join(' '));
  post.effectiveTime=String(post.effectiveTime);
  assert.equal(await read(nodes),undefined);
  post.effectiveTime=1798500900;
  post.desc.media[3].fileSize='3003byte';
  assert.equal(await read(nodes),undefined);
});


function douyinFocusedTime(mode='ok',toast='none'){
  const events=[],slot='2026-12-29 07:35',origin=123.5;
  const el=(v='')=>({innerText:v,textContent:v,children:[],isConnected:true,getClientRects:()=>[{}],
    querySelectorAll:()=>[],matches:()=>false,closest:()=>null,contains:()=>false,
    getBoundingClientRect:()=>({left:242,right:316,top:650,bottom:670,width:74,height:20})});
  const row=el(),field={...el(),value:slot,matches:s=>mode!=='wrongInput'&&s.includes('日期和时间'),
    closest:s=>s.includes('row-')?row:null};
  const panel={...el(),matches:s=>mode!=='exiting'&&s.includes('semi-semi-tooltip-bounceIn'),
    getAnimations:()=>mode==='running'?[{playState:'running'}]:[],
    querySelectorAll:s=>s==='.semi-datepicker'?[el()]:s==='.semi-datepicker-switch-date'?[el(mode==='day'?'2026-12-30':'2026-12-29')]:
      s==='.semi-datepicker-switch-time'?[el(mode==='minute'?'07:36':'07:35')]:[]};
  const labels=['立即发布','定时发布'].map((v,i)=>{
    const checkbox=mode.startsWith('box')&&!(mode==='boxMixed'&&i===0);
    const label={...el(v),parentElement:mode==='anotherRow'||mode==='boxOtherRow'?el():row};
    const input={type:checkbox?'checkbox':'radio',value:String(mode==='boxFlipped'?1-i:i),
      className:mode==='boxClass'?'ordinary':'radio-native-p6VBGt',parentElement:mode==='boxWrapped'?el():label,
      checked:i?!['unchecked','boxNeither'].includes(mode):['both','boxBoth'].includes(mode),
      disabled:mode==='boxDisabled',indeterminate:mode==='boxIndeterminate',
      // Real page keeps the original checked attribute on the immediate option.
      getAttribute:key=>key==='checked'&&!i?'':null};
    label.getAttribute=key=>key!=='data-checked'||!checkbox||mode==='boxMissing'?null:
      String(mode==='boxConflict'?i===0:mode==='boxLateConflict'&&events.length?false:input.checked);
    label.querySelector=s=>s==='input[type=radio]'&&checkbox?null:input;
    label.querySelectorAll=()=>mode==='boxDuplicate'?[input,{...input}]:[input];
    return label;
  });
  row.querySelectorAll=()=>[...labels.map(e=>e.querySelector('input')),...(mode==='boxThird'?[{}]:[])];
  if(mode==='boxLabel')labels.push(labels[1]);
  const title={...el('发布时间'),onclick:mode==='handler'?()=>{}:null,parentElement:{matches:()=>true,children:[{}]},children:mode==='nested'?[el()]:[],
      closest:()=>mode==='interactive'?{}:null,dispatchEvent:event=>{
        assert.equal(event.clientX,279);assert.equal(event.clientY,660);assert.equal(event.bubbles,true);
        assert.equal(event.buttons,event.type==='mousedown'?1:0);events.push(event.type);
        if(mode==='otherFocus')doc.activeElement=el();
        if(mode==='moved')title.getBoundingClientRect=()=>({left:252,right:326,top:650,bottom:670,width:74,height:20});
        if(mode==='timeChanged')field.value='2026-12-29 07:36';
        return true;
      }};
  const video=mode.startsWith('boxVideo');
  const svg={...el(),matches:s=>mode!=='boxVideoWrongSvg'&&s.includes('svg'),children:[{matches:s=>s==='path'}]};
  const icon={...el(mode==='boxVideoIconText'?'帮助':''),matches:s=>mode!=='boxVideoButton'&&s.includes('icon-'),
    children:[svg],dispatchEvent:()=>assert.fail('icon was touched')};
  if(video||mode==='boxImageIcon')title.parentElement.children=mode==='boxVideoOrder'?[icon,title]:
    mode==='boxVideoExtra'?[title,icon,el()]:[title,icon];
  const message=el(toast==='error'?'极速上传失败':toast==='extra'?'极速上传成功，上传时间8秒 提交失败':'极速上传成功，上传时间8秒');
  const notice={...message,contains:e=>e===message&&toast!=='detached',
    matches:s=>s==='.semi-toast.semi-toast-success'&&toast!=='wrongClass'};
  const doc={hidden:mode!=='visible',visibilityState:mode==='visible'?'visible':'hidden',
      activeElement:mode==='unfocused'?el():field,timeline:{currentTime:mode==='frozen'?0:77},
      querySelector:()=>null,elementFromPoint:()=>mode==='boxVideoIconHit'?icon:mode==='covered'||(mode==='lateCover'&&events.length)?el():title,
      querySelectorAll:s=>s==='.semi-toast'?(toast==='none'||toast==='missing'?[]:toast==='duplicate'?[notice,notice]:[notice]):
        s==='.semi-toast-content'?(toast==='none'?[]:toast==='twoMessages'?[message,message]:[message]):
        s.includes('日期和时间')?(mode==='twoInputs'?[field,field]:[field]):
        s==='.semi-popover-wrapper-show'?(mode==='twoPanels'?[panel,panel]:[panel]):
        s.includes('title-content-')?(mode==='twoLabels'?[title,title]:[title]):
        s==='label'?labels:s.includes('captcha')&&(mode==='challenge'||toast==='captcha')?[el()]:[]};
  function HTMLElement(){}
  HTMLElement.prototype.blur=function(){
    assert.equal(this,field);events.push('blur');
    if(mode!=='stillFocused')doc.activeElement=null;
  };
  const getComputedStyle=e=>({visibility:'visible',opacity:e===panel&&(mode==='transparent'||doc.timeline.currentTime===0)||e===notice&&toast!=='shown'?'0':'1',
     cursor:e===title&&mode==='pointer'?'pointer':'auto',pointerEvents:'auto'});
  const location={origin:'https://creator.douyin.com',pathname:'/creator-micro/content/post/'+(mode==='wrongUrl'||video?'video':'image')};
  const fn=vm.runInNewContext('('+source+')',{document:doc,location,window:{},HTMLElement,
    performance:{timeOrigin:mode==='reload'?456:origin},innerWidth:1540,innerHeight:970,getComputedStyle,
    MouseEvent:class{constructor(type,opt){Object.assign(this,{type},opt)}}});
  const inspect=(after=null)=>{
    doc.timeline.currentTime=after?502:0;
    return fn({action:'douyin_video_calendar',platform:'douyin',slot,document:after});
  };
  return {events,field,inspect,run:()=>fn({action:'blur_douyin_calendar',platform:mode==='wrongPlatform'?'channels':'douyin',
    media_type:video?'video':'image',slot,document:origin})};
}

test('Douyin focused date blurs only through its unique inert time heading with no click',async()=>{
  const f=douyinFocusedTime();
  assert.equal(await f.run(),true);
  assert.deepEqual(f.events,['mousedown','blur','mouseup']);
  assert.equal(f.field.value,'2026-12-29 07:35');
});

test('Douyin does not blur or press on mismatched calendar, identity, radio, surface or hit target',async()=>{
  for(const mode of ['wrongPlatform','wrongUrl','reload','visible','unfocused','frozen','day','minute','wrongInput',
      'twoInputs','twoPanels','twoLabels','unchecked','both','anotherRow','covered','challenge','nested','interactive',
      'pointer','transparent','exiting','running','handler']){
    const f=douyinFocusedTime(mode);
    await assert.rejects(f.run(),undefined,mode);
    assert.deepEqual(f.events,[],mode);
  }
  for(const mode of ['otherFocus','timeChanged','lateCover','moved','stillFocused']){
    const f=douyinFocusedTime(mode);
    await assert.rejects(f.run(),undefined,mode);
    assert.deepEqual(f.events,mode==='stillFocused'?['mousedown','blur']:['mousedown'],mode);
  }
});


test('Douyin native checkbox pair uses live checked and matching label state despite stale HTML',async()=>{
  const f=douyinFocusedTime('box');
  assert.equal(await f.run(),true);
  assert.deepEqual(f.events,['mousedown','blur','mouseup']);
  assert.equal(f.field.value,'2026-12-29 07:35');
});

test('Douyin rejects ambiguous, mixed, stale or invalid schedule controls before outside press',async()=>{
  for(const mode of ['boxMixed','boxConflict','boxMissing','boxOtherRow','boxFlipped','boxClass','boxWrapped',
      'boxNeither','boxBoth','boxDisabled','boxIndeterminate','boxDuplicate','boxThird','boxLabel']){
    const f=douyinFocusedTime(mode);
    await assert.rejects(f.run(),undefined,mode);
    assert.deepEqual(f.events,[],mode);
  }
  const f=douyinFocusedTime('boxLateConflict');
  await assert.rejects(f.run());
  assert.deepEqual(f.events,['mousedown']);
});


test('Douyin video schedule permits the separate native help glyph but targets only the text',async()=>{
  const f=douyinFocusedTime('boxVideo');
  assert.equal(await f.run(),true);
  assert.deepEqual(f.events,['mousedown','blur','mouseup']);
  assert.equal(f.field.value,'2026-12-29 07:35');
  for (const mode of ['boxVideoIconHit','boxVideoWrongSvg','boxVideoIconText','boxVideoButton','boxVideoOrder','boxVideoExtra','boxImageIcon']){
    const bad=douyinFocusedTime(mode);
    await assert.rejects(bad.run(),undefined,mode);
    assert.deepEqual(bad.events,[],mode);
  }
});


test('Dy video: only one invisible exact success notice may wait for a frame. No action before disappearance',async()=>{
  for(const toast of ['none','exact']){
    const f=douyinFocusedTime('boxVideo',toast);
    assert.equal(await f.inspect(),123.5);
    assert.equal(await f.inspect(123.5),toast==='none'?123.5:'waiting');
    assert.deepEqual(f.events,[]);
  }
  for(const toast of ['shown','wrongClass','missing','twoMessages','duplicate','extra','error','detached','captcha']){
    const f=douyinFocusedTime('boxVideo',toast);
    assert.equal(await f.inspect(),false,toast);
    assert.equal(await f.inspect(123.5),false,toast);
    assert.deepEqual(f.events,[]);
  }
  const f=douyinFocusedTime('boxVideo','none');
  assert.equal(await f.inspect(456),false);
  assert.equal(await douyinFocusedTime('box','exact').inspect(),false);
  assert.equal(await douyinFocusedTime('boxVideo','none').inspect(654),false);
});

test('Channels video evidence only includes the native short title and publication facts',async()=>{
  const media={mediaType:4,width:1080,height:1920,videoPlayLen:13,thumbUrl:'do-not-copy'};
  const desc={description:'山间 #风景  #摄影 ',shortTitle:[{shortTitle:'云海'}],mediaType:4,media:[media]};
  const post={objectId:'export/fixture',objectType:0,status:1,visibleType:1,createTime:12345,desc};
  const read=async(summary='视频 (6)',capture_video=true)=>(await management('channels',{
    post,capture_video,summary,title:'山间 #风景 #摄影',body:'山间 #风景 #摄影\n分享'}))[0];
  const row=await read();
  assert.equal(row.video_total,6);
  assert.deepEqual(JSON.parse(JSON.stringify(row.channels_video)),{
    short_title:'云海',caption:desc.description,width:1080,height:1920,length:13,visible_type:1,effective_time:null});
  assert.equal(JSON.stringify(row).includes('do-not-copy'),false);
  assert.equal((await read('图文 (6)')).video_total,undefined);
  assert.equal((await read('视频 (6)\n视频 (6)')).video_total,undefined);
  assert.equal((await read('视频 (6)',false)).channels_video,undefined);
  post.effectiveTime=12346;
  assert.equal((await read()).channels_video.effective_time,12346);
  for(const [item,key,val] of [[desc,'shortTitle',[]],[desc,'shortTitle',[{},{}]],[post,'objectType',7],
     [media,'mediaType',2],[media,'width',0],[desc,'media',[media,media]],[desc,'mediaType',2],
     [media,'videoPlayLen','13'],[post,'effectiveTime',null]]){
    const old=item[key];item[key]=val;
    assert.equal((await read()).channels_video,undefined);
    item[key]=old;
  }
});
