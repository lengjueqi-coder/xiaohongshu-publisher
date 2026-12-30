'use strict';
/* 04 固定模板和预览：界面接线。用 Node 跑 distribution.js，不打开浏览器、不联网。
    node --test distribution-ui-tests.cjs */
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const source=fs.readFileSync(path.join(__dirname,'static','distribution.js'),'utf8');
const TEN=['北京舞蹈艺考照','表演生艺考照','27届艺考照','艺考照','艺考妆造','艺考妆','舞蹈生艺考照','北京艺考照','艺考证件照','艺考录制'];
const CONFIRMED=['艺考照','27届艺考照','北京艺考照','艺考妆造','艺考证件照'];

class Element{
  constructor(tag='div'){this.tagName=tag.toUpperCase();this.children=[];this.style={};this.dataset={};this.hidden=false;this.disabled=false;this.value='';this.checked=false;this.open=false;this.attrs={};this.classes=new Set();this._html='';this.textContent='';}
  get classList(){const s=this.classes;return{toggle:(c,f)=>{f?s.add(c):s.delete(c);},add:c=>s.add(c),remove:c=>s.delete(c)};}
  setAttribute(k,v){this.attrs[k]=String(v);} getAttribute(k){return this.attrs[k];}
  append(...n){this.children.push(...n);} prepend(...n){this.children.unshift(...n);} after(){}
  replaceChildren(...n){this.children=n;this._html='';}
  set innerHTML(v){this._html=v;this.children=[];} get innerHTML(){return this._html;}
  scrollIntoView(){} focus(){this.focused=true;} showModal(){this.open=true;} close(){this.open=false;}
  querySelectorAll(sel){return this.children.filter(e=>e&&match(e,sel));}
  querySelector(sel){return this.querySelectorAll(sel)[0]||null;}
  matches(sel){return match(this,sel);} closest(){return null;}
  dispatch(){this.onchange&&this.onchange({target:this});this.oninput&&this.oninput({target:this});}
}
function match(e,sel){
  const m=/^\[([\w-]+)\](:checked)?$/.exec(sel);
  if(!m)return false;
  const key=m[1].replace(/^data-/,'').replace(/-([a-z])/g,(_,c)=>c.toUpperCase());
  return e.dataset[key]!==undefined&&(!m[2]||e.checked);
}
function workspace(respond,profile='Default'){
  const ids=new Map(),dynamic=[];
  const doc={getElementById:id=>{if(!ids.has(id))ids.set(id,new Element());return ids.get(id);},createElement:tag=>new Element(tag),
    body:new Element('body'),addEventListener:()=>{},querySelector:()=>null,
    querySelectorAll:sel=>dynamic.filter(e=>match(e,sel))};
  for(const p of ['xhs','douyin','channels']){
    const target=new Element('input');target.dataset.distTarget=p;target.checked=true;dynamic.push(target);
    const skip=new Element('input');skip.dataset.distAlbumSkip=p;dynamic.push(skip);
  }
  const calls=[];
  const $=id=>ids.get(id);
  async function fetch(url,options){const body=options?.body?JSON.parse(options.body):null;calls.push({url,body});return respond(url,body);}
  const ctx={document:doc,window:null,fetch,state:{activeProfile:profile},log:()=>{},showView:()=>{},confirm:()=>true,
    localStorage:{getItem:()=>null,setItem(){}},setInterval:()=>0,platformWorkspace:{getSettings:()=>({}),active:'douyin'},
    currentPayload:()=>({}),console,Event,encodeURIComponent};
  ctx.window=ctx;
  vm.createContext(ctx);
  vm.runInContext(source,ctx,{filename:'distribution.js'});
  return {$,ids,calls,ui:ctx.distributionUI,ctx};
}
const config=extra=>({root_path:'/demo/11月',daily_count:1,times:['21:00'],mode:'review',copy_mode:'fixed',max_images:9,tags:CONFIRMED,
  use_vision:false,targets:['xhs','douyin','channels'],platform_settings:{},xhs_settings:{},order:'sequential',kind:'all',keyword:'',
  fixed_title:'27届艺考生 × {客户名}',fixed_content:'一路顺风',purpose:'retouched',template_name:'',album_mode:'none',album_general:'',
  album_male:'',album_female:'',album_fallback:'general',album_platform:{},category_map:{},...extra});
function response(extra={}){
  const c=config();
  return async url=>{
    if(url.startsWith('/api/distribution?'))return {ok:true,status:200,json:async()=>({ok:true,batches:[],plan:{config:c,error:'',missing:[]},
      vision:{provider:'openai',protocol:'openai',base_url:'',model:'',max_images:6,has_key:false,video_frames_available:false},personas:{},
      templates:[{name:'艺考',tags:TEN},{name:'艺考照',tags:CONFIRMED}],albums:{official:null,manual:['艺考照女生'],all:['艺考照女生']},
      hosted_template:{title:'27届艺考生 × {客户名}',content:'一路顺风',tags:CONFIRMED,purposes:{retouched:'精修图'},tag_limits:{xhs:10,douyin:5,channels:10}},...extra})};
    return {ok:true,status:200,json:async()=>({ok:true})};
  };
}
const settle=()=>new Promise(r=>setImmediate(r));
const same=(a,b)=>assert.equal(JSON.stringify(a),JSON.stringify(b));
const previewSample=(extra={})=>({id:'a'.repeat(32),empty:false,ready:true,missing:[],purpose:'retouched',purpose_name:'精修图',
  group:{name:'11月1日 客户甲',client_name:'客户甲',relative_path:'11月1日 客户甲',kind:'image',files:['01.jpg','02.jpg']},
  copy:{title:'27届艺考生 × 客户甲',content:'一路顺风'},tags:CONFIRMED,images:[{path:'/tmp/preview/post-00-collage.jpg',name:'post-00-collage.jpg',role:'collage',source:['01.jpg','02.jpg']},{path:'/tmp/preview/post-01.jpg',name:'post-01.jpg',role:'single',source:'01.jpg'}],
  order:['01.jpg','02.jpg'],cover:'',video:'',render:{collage:true},same_source:true,platform_names:['xhs','douyin'],slot:'2026-12-18 21:00',accounts:{xhs:'小红书测试号'},
  album:{mode:'category',category:'female',source:'folder',names:{xhs:'艺考照女生',douyin:'艺考照女生',channels:'艺考照女生'},field:{xhs:'album',douyin:'collection',channels:'collection'}},
  platforms:{xhs:{account:'小红书测试号',account_id:'demo-xhs',title:'27届艺考生 × 客户甲',title_filled:true,content:'一路顺风',tags:CONFIRMED,album:'艺考照女生',schedule_time:'2026-12-18 21:00',short_title:'',note:'',files:['post-00-collage.jpg','post-01.jpg']},
    douyin:{account:'抖音测试号',account_id:'demo-douyin',title:'27届艺考生 × 客户甲',title_filled:true,content:'一路顺风',tags:CONFIRMED,album:'艺考照女生',schedule_time:'2026-12-18 21:00',short_title:'',note:'',files:['post-00-collage.jpg','post-01.jpg']}},
  template:{name:'',source:'manual',title:'27届艺考生 × {客户名}',content:'一路顺风'},effects:{},...extra});

test('固定文案下选择托管用途会显示合集设置，剪辑成片不再按图片数量计算',async()=>{
  const w=workspace(response());
  await settle();
  const purpose=w.$('distPurpose'),box=w.$('distAlbumBox'),template=w.$('distTemplateBox');
  purpose.value='retouched';purpose.onchange({target:purpose});
  assert.equal(w.$('distCopyMode').value,'fixed');
  assert.equal(w.$('distVision').checked,false);
  assert.equal(box.style.display,'');
  assert.equal(template.style.display,'');
  assert.equal(w.$('distKind').disabled,true);
  assert.equal(w.ui.readPlan().purpose,'retouched');
  purpose.value='final';purpose.onchange({target:purpose});
  assert.equal(w.$('distMaxLabel').style.display,'none');
  purpose.value='';purpose.onchange({target:purpose});
  assert.equal(box.style.display,'none');
  assert.equal(w.$('distKind').disabled,false);
});

test('模板话题超过上限时列出原列表等本人删减，保存被拦住且不会截断',async()=>{
  const w=workspace(response());
  await settle();
  w.$('distCopyMode').value='fixed';w.$('distCopyMode').onchange({target:w.$('distCopyMode')});
  w.$('distTemplate').value='艺考';
  w.ui.applyTemplate('艺考');
  const original=w.$('distTemplateOriginal');
  assert.equal(original.hidden,false);
  for(const topic of TEN)assert.ok(original.innerHTML.includes('#'+topic),topic);
  assert.ok(original.innerHTML.includes('超过所选平台每条最多 5 个的上限'));
  assert.ok(original.innerHTML.includes('不会自动截断'));
  same(w.ui.readPlan().tags,TEN);
  assert.equal(w.ui.tagsFeedback(),false);
  const save=w.$('distSave');
  await save.onclick({target:save});
  assert.equal(w.calls.filter(c=>c.url.endsWith('/plan-save')).length,0);
  assert.ok(w.$('distMessage').textContent.includes('不会自动截断'));
  // 点击原列表里的话题即可增删，得到三个平台共用的共同子集
  const chip=name=>original.onclick({target:{closest:()=>({dataset:{chip:name}})}});
  for(const topic of TEN.filter(t=>!CONFIRMED.includes(t)))chip(topic);
  same(w.ui.readPlan().tags,TEN.filter(t=>CONFIRMED.includes(t)));
  assert.equal(w.ui.tagsFeedback(),true);
  await save.onclick({target:save});
  const saved=w.calls.find(c=>c.url.endsWith('/plan-save'));
  assert.equal(saved.body.config.template_name,'艺考');
  assert.equal(saved.body.config.tags.length,5);
});

test('模板在 10 个以内时按原顺序读取；填入已确认话题、手动填写都保留顺序',async()=>{
  const w=workspace(response());
  await settle();
  w.$('distCopyMode').value='fixed';w.$('distCopyMode').onchange({target:w.$('distCopyMode')});
  w.ui.applyTemplate('艺考照');
  same(w.ui.readPlan().tags,CONFIRMED);
  assert.equal(w.$('distTemplateOriginal').hidden,false);
  w.$('distTemplateDefault').onclick();
  same(w.ui.readPlan().tags,CONFIRMED);
  w.$('distTags').value='乙, 甲, 丙';w.$('distTags').oninput({target:w.$('distTags')});
  same(w.ui.readPlan().tags,['乙','甲','丙']);
});

test('已选模板被删后下拉框和状态如实说明，冻结的话题仍保留，不会把模板名当成话题',async()=>{
  const w=workspace(response({templates:[],plan:{config:config({template_name:'艺考照'}),error:'',
    missing:[{key:'template',fix:'template',message:'话题模板「艺考照」已删除或属于其它账号，请重新读取模板或手动填写话题'}]}}));
  await settle();
  const select=w.$('distTemplate');
  assert.ok(select.innerHTML.includes('已删除或属于其它账号'));
  assert.equal(select.value,'艺考照');
  assert.equal(w.$('distTags').value,CONFIRMED.join(', '));
  assert.ok(w.$('distState').textContent.includes('待处理 1 项'));
  assert.ok(w.$('distState').textContent.includes('话题模板「艺考照」已删除或属于其它账号'));
});

test('保存与重载保留用途、模板来源、合集方式和分类记忆',async()=>{
  let stored=null;
  const base=response();
  const w=workspace(async(url,body)=>{if(url.endsWith('/plan-save'))stored=body.config;return url.startsWith('/api/distribution?')?base(url):{ok:true,status:200,json:async()=>({ok:true})};});
  await settle();
  const ui=w.ui;
  ui.fill(config({template_name:'艺考照',album_mode:'category',album_general:'艺考照',album_male:'艺考照男生',album_female:'艺考照女生',album_fallback:'ask',album_platform:{douyin:'none'}}));
  const plan=ui.readPlan();
  same([plan.purpose,plan.template_name,plan.album_mode,plan.album_general,plan.album_male,plan.album_female,plan.album_fallback,plan.album_platform],
    ['retouched','艺考照','category','艺考照','艺考照男生','艺考照女生','ask',{douyin:'none'}]);
  const skip=w.ctx.document.querySelectorAll('[data-dist-album-skip]:checked').map(e=>e.dataset.distAlbumSkip);
  same(skip,['douyin']);
  const save=w.$('distSave');
  await save.onclick({target:save});
  assert.equal(stored?.album_mode,'category',w.$('distMessage').textContent);
  assert.equal(stored.template_name,'艺考照');
  assert.equal('category_map' in stored,false);
  assert.ok(w.$('distAlbumHint').textContent.includes('尚未同步'));
});

test('预览展示实际成品、文案、话题、合集、账号和时刻，并标明四个动作',async()=>{
  let confirmations=0;
  const w=workspace(async(url)=>url.startsWith('/api/distribution?')?(await response()(url)):({ok:true,status:200,json:async()=>({preview:previewSample()})}));
  await settle();
  await w.ui.runPreview();
  const panel=w.$('distPreviewPanel');
  assert.equal(panel.hidden,false);
  const html=panel.innerHTML;
  for(const text of ['不上传、不占用、不改名、不排期、不发布','27届艺考生 × 客户甲','一路顺风','#艺考照 #27届艺考照 #北京艺考照 #艺考妆造 #艺考证件照',
    '艺考照女生','小红书：艺考照女生','抖音：艺考照女生','小红书测试号','抖音测试号','2026-12-18 21:00','post-00-collage.jpg','拼图','已核对：小红书、抖音的正文、话题和图片完全一致','确认这一组（占用，不上传）','仅填写（上传后停下）','提交（上传并定时发布）','启用托管'])
    assert.ok(html.includes(text),text);
  assert.ok(html.includes('/api/image/thumb?path='));assert.ok(html.includes('/api/image?path='));
  assert.ok(html.includes('文件夹名明确标注'));
  assert.ok(html.includes('缺失项：无'));
  const click=action=>panel.onclick({target:{id:'',closest:sel=>sel==='[data-preview-action]'?{dataset:{previewAction:action}}:null}});
  await click('fill');await settle();
  let call=w.calls.find(c=>c.url.endsWith('/plan-preview-confirm'));
  same([call.body.action,call.body.confirmed],[ 'fill',false]);
  assert.equal(call.body.preview_id,'a'.repeat(32));
  w.ctx.confirm=()=>{confirmations++;return false;};
  await click('submit');
  assert.equal(w.calls.filter(c=>c.url.endsWith('/plan-preview-confirm')).length,1);
  w.ctx.confirm=()=>true;
  await w.ui.runPreview();
  const press=(action,disabled=false)=>panel.onclick({target:{id:'',closest:s=>s==='[data-preview-action]'?{dataset:{previewAction:action},disabled}:null}});
  await press('submit');await settle();
  call=w.calls.filter(c=>c.url.endsWith('/plan-preview-confirm')).pop();
  same([call.body.action,call.body.confirmed],['submit',true]);
  assert.equal(panel.hidden,true);
});

test('有缺失项时预览列出缺口并提供重新读取、指定分类、设置合集和连接账号入口',async()=>{
  const missing=[{key:'template',fix:'template',message:'话题模板「艺考照」已删除或属于其它账号，请重新读取模板或手动填写话题'},
    {key:'category',fix:'category',message:'没有找到可靠的男生/女生标记'},{key:'album_male',fix:'album',message:'请填写男生合集的名称'},
    {key:'account',fix:'account',platform:'channels',message:'请先连接并确认视频号账号'}];
  const w=workspace(async url=>({ok:true,status:200,json:async()=>({ok:true,plan:{config:config(),error:'',missing:[]},
    vision:{provider:'openai',protocol:'openai',base_url:'',model:'',max_images:6,has_key:false},personas:{},templates:[],albums:{official:null,manual:[],all:[]},
    hosted_template:{tags:CONFIRMED,tag_limits:{xhs:10,douyin:5,channels:10}},preview:previewSample({ready:false,missing})})}));
  await settle();
  await w.ui.runPreview();
  const panel=w.$('distPreviewPanel');
  assert.ok(panel.innerHTML.includes('还缺 4 项'));
  for(const text of ['重新读取模板','data-preview-category','记住','设置合集','去连接账号'])assert.ok(panel.innerHTML.includes(text),text);
  assert.ok(panel.innerHTML.includes('disabled'));
  const click=(sel,value,disabled=false)=>panel.onclick({target:{id:'',closest:s=>s===sel?{dataset:{previewAction:value},disabled}:null}});
  await click('[data-preview-action]','confirm',true);await settle();
  assert.equal(w.calls.filter(c=>c.url.endsWith('/plan-preview-confirm')).length,0);
  panel.querySelector=()=>null;
  const w2=workspace(async url=>({ok:true,status:200,json:async()=>({ok:true,plan:{config:config(),error:'',missing:[]},
    vision:{provider:'openai',protocol:'openai',base_url:'',model:'',max_images:6,has_key:false},personas:{},templates:[],albums:{official:null,manual:[],all:[]},
    hosted_template:{tags:CONFIRMED,tag_limits:{}},preview:previewSample({ready:false,missing})})}));
  await settle();await w2.ui.runPreview();
  const panel2=w2.$('distPreviewPanel');
  panel2.querySelector=()=>null;
  panel2.onclick({target:{id:'',closest:s=>s==='[data-gap]'?{dataset:{gap:'category'}}:null}});await settle();
  assert.ok(w2.$('distMessage').textContent.includes('请先选择男生或女生'));
  panel2.querySelector=sel=>sel==='[data-preview-category]'?{value:'female'}:null;
  panel2.onclick({target:{id:'',closest:s=>s==='[data-gap]'?{dataset:{gap:'category'}}:null}});
  await settle();
  const posted=w2.calls.find(c=>c.url.endsWith('/plan-category'));
  same(posted.body,{profile_dir:'Default',client:'客户甲',category:'female'});
});

test('关闭预览会取消它；从预览启用托管先保存规则再确认启用',async()=>{
  const w=workspace(async url=>({ok:true,status:200,json:async()=>({ok:true,preview:previewSample(),plan:{config:config(),error:'',missing:[]},
    vision:{provider:'openai',protocol:'openai',base_url:'',model:'',max_images:6,has_key:false},personas:{},templates:[],albums:{official:null,manual:[],all:[]},
    hosted_template:{tags:CONFIRMED,tag_limits:{}}})}));
  await settle();
  await w.ui.runPreview();
  w.$('distPreviewPanel').onclick({target:{id:'distPreviewClose',closest:()=>null}});
  await settle();
  same(w.calls.find(c=>c.url.endsWith('/plan-preview-cancel')).body.preview_id,'a'.repeat(32));
  assert.equal(w.$('distPreviewPanel').hidden,true);
  await w.ui.enableHosting();
  const urls=w.calls.map(c=>c.url);
  assert.ok(urls.indexOf('/api/distribution/plan-save')<urls.indexOf('/api/distribution/plan-enable'));
  assert.equal(w.calls.find(c=>c.url.endsWith('/plan-enable')).body.auto_submit_confirmed,true);
});

test('返修：成片预览显示真实封面，视频号只填短标题，单平台不再说三平台一致',async()=>{
  const sample=previewSample({purpose:'final',purpose_name:'剪辑成片',images:[],order:['客户戊成片.mp4'],
    video:'/tmp/素材/11月4日 客户戊/成片/客户戊成片.mp4',cover:'/tmp/素材/11月4日 客户戊/成片/客户戊成片-封面.jpg',render:{},
    album:{mode:'general',category:'general',source:'configured',names:{xhs:'艺考照',douyin:'艺考照',channels:'艺考照'},field:{xhs:'album',douyin:'collection',channels:'collection'}},
    platform_names:['xhs','douyin','channels'],
    platforms:{xhs:{account:'小红书测试号',title:'27届艺考生 × 客户戊',title_filled:true,content:'一路顺风',tags:CONFIRMED,album:'艺考照',schedule_time:'2026-12-18 21:00',short_title:'',note:'',files:['客户戊成片.mp4']},
      douyin:{account:'抖音测试号',title:'27届艺考生 × 客户戊',title_filled:true,content:'一路顺风',tags:CONFIRMED,album:'艺考照',schedule_time:'2026-12-18 21:00',short_title:'',note:'',files:['客户戊成片.mp4']},
      channels:{account:'视频号演示号',title:'',title_filled:false,content:'一路顺风',tags:CONFIRMED,album:'艺考照',schedule_time:'2026-12-18 21:00',short_title:'27届艺考生 客户戊',note:'视频号没有标题输入框：只填短标题（× 换成空格），标题不单独填写',files:['客户戊成片.mp4']}}});
  const w=workspace(async url=>({ok:true,status:200,json:async()=>({ok:true,plan:{config:config(),error:'',missing:[]},
    vision:{provider:'openai',protocol:'openai',base_url:'',model:'',max_images:6,has_key:false},personas:{},templates:[],albums:{official:null,manual:[],all:[]},
    hosted_template:{tags:CONFIRMED,tag_limits:{}},preview:sample})}));
  await settle();
  await w.ui.runPreview();
  const html=w.$('distPreviewPanel').innerHTML;
  assert.ok(html.includes('src="/api/image/thumb?path=' + encodeURIComponent(sample.cover) + '"'));
  assert.ok(html.includes('href="/api/image?path=' + encodeURIComponent(sample.cover) + '"'));
  assert.ok(html.includes('短标题：27届艺考生 客户戊'));
  assert.ok(html.includes('完整标题不填写'));
  assert.ok(html.includes('已核对：小红书、抖音、视频号的正文、话题和成片完全一致'));
  assert.ok(html.includes('实际成品（1 个视频）')&&html.includes('<video controls')&&html.includes('/video/preview/'+sample.id));
  sample.cover='';
  await w.ui.runPreview();
  const bare=w.$('distPreviewPanel').innerHTML;
  assert.ok(bare.includes('无独立封面')&&bare.includes('<video controls'));
  assert.ok(!bare.includes('/api/image')&&!bare.includes('0 张')&&!bare.includes('poster='));
  assert.ok(!html.includes('三个平台的标题'));
  assert.ok(html.includes('实际填写的标题'));
});

test('返修：短标题超限时逐项说明，合集按平台列出，单平台如实说明，原方式 AI 文案不预览',async()=>{
  const broken=previewSample({ready:false,platform_names:['xhs','douyin'],same_source:false,slot:'',
    album:{mode:'none',category:null,source:'',names:{xhs:'',douyin:''},field:{xhs:'album',douyin:'collection'}},
    platforms:{xhs:{account:'小红书测试号',title:'27届艺考生 × 客户甲',title_filled:true,content:'一路顺风',tags:CONFIRMED,album:'',schedule_time:'',short_title:'',note:'',files:['01.jpg']},
      douyin:{account:'抖音测试号',title:'',title_filled:false,content:'一路顺风',tags:CONFIRMED,album:'',schedule_time:'',short_title:'',note:'视频号短标题须为 6～16 字',files:['01.jpg'],error:true}},
    missing:[{key:'copy',fix:'copy',message:'视频号短标题须为 6～16 字'}]});
  const w=workspace(async url=>({ok:true,status:200,json:async()=>({ok:true,plan:{config:config(),error:'',missing:[]},
    vision:{provider:'openai',protocol:'openai',base_url:'',model:'',max_images:6,has_key:false},personas:{},templates:[],albums:{official:null,manual:[],all:[]},
    hosted_template:{tags:CONFIRMED,tag_limits:{}},preview:url.includes('plan-preview')&&w.ai?{id:'',empty:true,local_only:true,ready:false,missing:[],platforms:{},images:[],message:'预览只在本机完成，不上传也不调用 AI。'}:broken})}));
  w.ai=false;
  await settle();
  await w.ui.runPreview();
  let html=w.$('distPreviewPanel').innerHTML;
  assert.ok(html.includes('视频号短标题须为 6～16 字'));
  assert.ok(html.includes('小红书、抖音均为「不选择合集」'));
  assert.ok(html.includes('不会改为立即发布'));
  w.ai=true;
  await w.ui.runPreview();
  html=w.$('distPreviewPanel').innerHTML;
  assert.ok(html.includes('不上传也不调用 AI'));
  assert.ok(!html.includes('data-preview-action'));
  assert.equal(w.ui.preview,null);
  const single=previewSample({platform_names:['douyin'],album:{mode:'category',category:'female',source:'folder',names:{douyin:'艺考照女生'},field:{douyin:'collection'}},
    platforms:{douyin:{account:'抖音测试号',title:'27届艺考生 × 客户甲',title_filled:true,content:'一路顺风',tags:CONFIRMED,album:'艺考照女生',schedule_time:'2026-12-18 21:00',short_title:'',note:'',files:['post-01.jpg']}}});
  const w3=workspace(async url=>({ok:true,status:200,json:async()=>({ok:true,plan:{config:config(),error:'',missing:[]},
    vision:{provider:'openai',protocol:'openai',base_url:'',model:'',max_images:6,has_key:false},personas:{},templates:[],albums:{official:null,manual:[],all:[]},
    hosted_template:{tags:CONFIRMED,tag_limits:{}},preview:single})}));
  await settle();await w3.ui.runPreview();
  html=w3.$('distPreviewPanel').innerHTML;
  assert.ok(html.includes('本次只有抖音一个平台'));
  assert.ok(html.includes('抖音：艺考照女生'));
});

// 06 用内存计划和模拟请求检查表单、版本与确认流程。状态读取每次都返回独立副本。
function named(id,extra={}){
  return {plan_id:id,name:'计划 '+id,version:4,archived:false,config:config({enabled:false,...extra}),missing:[]};
}
function planWorkspace(plans=[],intercept=()=>null,windows=[]){
  const reply=data=>({ok:true,json:async()=>structuredClone(data)});
  const w=workspace(async(url,body)=>{
    if(url.startsWith('/api/distribution?'))return response({profile_dir:new URL(url,'https://example.invalid').searchParams.get('profile_dir'),plans:structuredClone(plans),schedule_windows:[...windows]})(url);
    const operation=url.split('/').pop();
    const override=await intercept(operation,body);
    if(override)return reply(override);
    if(operation==='plan-preview')return reply({preview:previewSample({purpose:body.config.purpose})});
    if(operation==='build-many')return reply({batches:[],message:'已生成批量预览'});
    if(!['plan-save','plan-enable','plan-category','plan-archive'].includes(operation))return reply({message:'完成'});
    let plan=plans.find(p=>p.plan_id===body.plan_id);
    if(operation==='plan-save'&&body.plan_id===''){
      plan=named('new-'+(plans.length+1));
      plan.version=0;plans.push(plan);
    }
    if(!plan||plan.version!==body.version)throw Error('模拟后端拒绝错误的 ID 或版本');
    plan.version++;
    if(operation==='plan-save'){
      plan.config={...body.config,enabled:false};
      plan.name=body.name;
    }
    if(operation==='plan-enable')plan.config.enabled=body.enabled;
    if(operation==='plan-archive')plan.archived=true;
    return reply({plan});
  });
  w.click=id=>w.$(id).onclick({target:w.$(id)});
  const choose=(id,dataset)=>w.$(id).onclick({target:{closest:()=>({dataset})}});
  w.create=newPurpose=>choose('distNewPlans',{newPurpose});
  w.pick=planId=>choose('distPlanList',{planId});
  w.sent=route=>w.calls.filter(c=>c.url.endsWith('/'+route)).map(c=>c.body);
  return w;
}

test('08V 单组确认仅携带预览编号和已保存版本，取消不授权，启动不走循环或手动建批',async()=>{
  const plans=[named('a',{mode:'automatic'})];
  const w=planWorkspace(plans,(action,body)=>{
    if(action!=='plan-host-preview')return;
    const plan=plans[0];
    plan.version++;
    plan.config.enabled=true;
    plan.config.only_preview={id:body.preview_id,client:'客户甲',slot:'2026-12-18 21:00',targets:['xhs','douyin']};
    return {plan};
  });
  await settle();
  await w.ui.runPreview();
  same(w.sent('plan-preview')[0].config,{});
  assert.match(w.$('distPreviewPanel').innerHTML,/仅托管预览这一组/);
  let prompt='';
  w.ctx.confirm=m=>{prompt=m;return false;};
  await w.ui.previewAction('host-preview');
  for(const s of ['客户甲','demo-xhs','demo-douyin','实际上传','官方定时','2026-12-18 21:00','人机验证','营销限制'])assert.ok(prompt.includes(s),s);
  assert.equal(w.sent('plan-host-preview').length,0);
  w.ctx.confirm=()=>true;
  await w.ui.previewAction('host-preview');
  const [sent]=w.sent('plan-host-preview');
  same([sent.plan_id,sent.version,sent.preview_id,sent.auto_submit_confirmed],['a',4,'a'.repeat(32),true]);
  assert.equal(w.ui.preview,null);
  assert.equal(w.$('distEnable').disabled,true);
  assert.equal(w.$('distPause').disabled,false);
  assert.match(w.$('distState').textContent,/仅本组.*客户甲.*完成后停止/);
  assert.match(w.$('distPlanTotal').textContent,/单组托管 1 组/);
  assert.doesNotMatch(w.$('distPlanList').innerHTML,/视频号/);
  for(const op of ['plan-save','plan-enable','plan-preview-confirm','plan-run-once','plan-build','create'])assert.equal(w.sent(op).length,0);
  plans[0].version++;
  plans[0].config.enabled=false;
  delete plans[0].config.only_preview;
  plans[0].error='单组托管已停止，预览时段已错过';
  await w.ui.load();
  assert.match(w.$('distState').textContent,/已暂停.*预览时段已错过/);
  assert.equal(w.$('distPause').disabled,true);
});

test('08V 草稿模式和未保存修改均不能启动仅托管这一组',async()=>{
  const w=planWorkspace([named('a')]);
  await settle();
  await w.ui.runPreview();
  assert.doesNotMatch(w.$('distPreviewPanel').innerHTML,/仅托管预览这一组/);
  await assert.rejects(w.ui.previewAction('host-preview'),/全自动/);
  w.$('distMode').value='automatic';
  await w.ui.runPreview();
  assert.match(w.$('distPreviewPanel').innerHTML,/host-preview"[^>]*disabled/);
  await assert.rejects(w.ui.previewAction('host-preview'),/保存/);
  assert.equal(w.sent('plan-host-preview').length,0);
});

test('06 空账号从每日精修一组开始，三端分别选中，另建花絮和成片沿用根目录且独立保存',async()=>{
  const plans=[], w=planWorkspace(plans);
  await settle();
  assert.equal(w.$('distName').value,'精修图');
  assert.equal(w.$('distEnable').disabled,true);
  assert.equal(w.$('distArchive').disabled,true);
  assert.equal(w.$('distTemplateBox').hidden,false);
  assert.equal(w.$('distAlbumBox').hidden,false);
  w.$('distRoot').value='/demo/root';
  await w.click('distSave');
  w.create('behind');
  assert.equal(w.$('distRoot').value,'/demo/root');
  w.$('distName').value='花絮照 午后';
  w.$('distOrder').value='latest';
  await w.click('distSave');
  w.create('final');
  assert.equal(w.$('distMaxLabel').hidden,true);
  assert.equal(w.$('distKind').value,'video');
  await w.click('distSave');
  same(plans.map(p=>[p.name,p.config.purpose,p.config.order]),[
    ['精修图','retouched','sequential'],['花絮照 午后','behind','latest'],['剪辑成片','final','sequential']]);
  for(const c of plans.map(p=>p.config)){
    same(c.targets,['xhs','douyin','channels']);
    same(c.tags,CONFIRMED);
    same([c.root_path,c.enabled,c.mode,c.daily_count,c.copy_mode],['/demo/root',false,'review',1,'fixed']);
  }
  assert.equal(new Set(plans.map(p=>p.config.times[0])).size,3);
  same(w.sent('plan-save').map(b=>[b.plan_id,b.version]),[['',0],['',0],['',0]]);
  assert.equal(w.sent('plan-enable').length,0);
  w.pick('new-2');
  assert.equal(w.$('distOrder').value,'latest');
  w.$('distName').value='花絮照 <下午>';
  w.$('distTimes').value='16:30';
  await w.click('distSave');
  await w.ui.load();
  same(w.sent('plan-save').slice(-1).map(b=>[b.plan_id,b.version]),[['new-2',1]]);
  assert.equal(w.$('distName').value,'花絮照 <下午>');
  assert.match(w.$('distPlanList').innerHTML,/花絮照 &lt;下午&gt;/);
  assert.equal(w.$('distTimes').value,'16:30');
  assert.equal(plans[0].name,'精修图');
});

test('06 启动、暂停、归档只作用于选定版本，确认取消无请求，运行中禁改且允许预览',async()=>{
  const plans=[named('a',{enabled:true,times:['20:00']}),named('b',{mode:'automatic',purpose:'behind'})];
  const w=planWorkspace(plans);
  await settle();
  w.pick('b');
  let message='';
  w.ctx.confirm=m=>{message=m;return false;};
  await w.click('distEnable');
  assert.match(message,/计划 b/);
  assert.match(message,/全自动会实际提交/);
  assert.match(message,/平台按所选北京时间安排公开/);
  assert.match(message,/暂停托管不会撤销/);
  assert.equal(w.sent('plan-enable').length,0);
  w.ctx.confirm=()=>true;
  await w.click('distEnable');
  assert.equal(w.$('distPlanFields').disabled,true);
  assert.equal(w.$('distPause').disabled,false);
  for(const id of ['distSave','distEnable','distArchive','distBuild','distRunOnce'])assert.equal(w.$(id).disabled,true,id);
  assert.match(w.$('distPlanTotal').textContent,/每天 2 [/] 5 组/);
  await w.ui.runPreview();
  assert.match(w.$('distPreviewPanel').innerHTML,/data-preview-action="submit" disabled/);
  await assert.rejects(w.ui.previewAction('submit'),/暂停/);
  await w.click('distPause');
  same(w.sent('plan-enable').map(b=>[b.plan_id,b.version,b.enabled]),[['b',4,true],['b',5,false]]);
  assert.equal(w.sent('plan-enable')[0].auto_submit_confirmed,true);
  assert.equal(w.$('distArchive').disabled,false);
  w.ctx.confirm=()=>false;
  await w.click('distArchive');
  assert.equal(w.sent('plan-archive').length,0);
  w.ctx.confirm=()=>true;
  await w.click('distArchive');
  same(w.sent('plan-archive'),[{profile_dir:'Default',plan_id:'b',version:6}]);
  assert.equal(plans[0].config.enabled,true);
  assert.equal(plans[0].version,4);
  assert.match(w.$('distArchivedList').innerHTML,/计划 b/);
  assert.doesNotMatch(w.$('distPlanList').innerHTML,/计划 b/);
  assert.equal(w.$('distName').value,'计划 a');
});

test('06 预览后保存和确认启用使用新版本，未保存计划可从预览创建',async()=>{
  const plans=[named('a')],w=planWorkspace(plans);
  await settle();
  w.create('behind');
  await w.ui.runPreview();
  same(w.sent('plan-preview').map(b=>[b.plan_id,b.version]),[['',0]]);
  await w.ui.previewAction('enable');
  same(w.sent('plan-enable').map(b=>[b.plan_id,b.version]),[['new-2',1]]);
  assert.equal(plans[1].config.enabled,true);
  assert.equal(plans[0].config.enabled,false);
  assert.equal(w.ui.preview,null);
});

test('06 切计划、切账号、修改表单后不能沿用旧预览，迟到的预览结果被舍弃',async()=>{
  let release;
  const pending=new Promise(resolve=>{release=resolve;});
  const w=planWorkspace([named('a'),named('b')],(op,body)=>op==='plan-preview'&&body.plan_id==='a'?pending:null);
  await settle();
  const waiting=w.ui.runPreview();
  w.pick('b');
  release({preview:previewSample()});
  await waiting;
  assert.equal(w.ui.preview,null);
  await w.ui.runPreview();
  assert.match(w.$('distPreviewPanel').innerHTML,/计划 b/);
  w.$('distTimes').value='15:45';
  w.$('distPlanFields').oninput();
  assert.equal(w.ui.preview,null);
  assert.equal(w.$('distRunOnce').disabled,true);
  await assert.rejects(w.ui.previewAction('submit'),/预览/);
  w.ctx.confirm=()=>false;
  w.pick('a');
  assert.equal(w.$('distName').value,'计划 b');
  w.ctx.confirm=()=>true;
  await w.ui.runPreview();
  w.ctx.state.activeProfile='OTHER';
  await assert.rejects(w.ui.previewAction('submit'),/账号/);
  await w.ui.load();
  assert.equal(w.$('distPreviewPanel').hidden,true);
  assert.equal(w.sent('plan-preview-confirm').length,0);
});

test('06 双窗口轮询保留未保存内容，版本冲突时拦截提交直到重新读取',async()=>{
  const plans=[named('a'),named('b')],w=planWorkspace(plans);
  await settle();
  w.pick('b');
  w.$('distName').value='修改中';
  await w.ui.load();
  assert.equal(w.$('distName').value,'修改中');
  plans[1].name='另一窗口改名';plans[1].version++;
  await w.ui.load();
  assert.equal(w.$('distSave').disabled,true);
  assert.match(w.$('distEditHint').textContent,/其他窗口/);
  await w.click('distSave');
  assert.equal(w.sent('plan-save').length,0);
  await w.click('distRefresh');
  assert.equal(w.$('distName').value,'另一窗口改名');
  await w.click('distSave');
  same(w.sent('plan-save').map(b=>[b.plan_id,b.version]),[['b',5]]);
});

test('06 预览关闭、记住分类、仅填写和单发都传当前计划版本，取消立即执行不发请求',async()=>{
  const w=planWorkspace([named('a'),named('b')]);
  await settle();
  w.pick('b');
  await w.ui.runPreview();
  const panel=w.$('distPreviewPanel');
  panel.onclick({target:{id:'distPreviewClose',closest:()=>null}});
  await settle();
  await w.ui.runPreview();
  panel.querySelector=()=>({value:'female'});
  panel.onclick({target:{closest:s=>s==='[data-gap]'?{dataset:{gap:'category'}}:null}});
  await settle();
  await w.ui.previewAction('fill');
  await w.click('distBuild');
  let prompt='';
  w.ctx.confirm=m=>{prompt=m;return false;};
  await w.click('distRunOnce');
  assert.match(prompt,/计划 b/);
  assert.match(prompt,/发布方式为立即发布/);
  assert.match(prompt,/仅生成 1 组待确认任务，不上传、不提交/);
  assert.equal(w.sent('plan-run-once').length,0);
  w.ctx.confirm=()=>true;
  await w.click('distRunOnce');
  for(const [route,version] of [['plan-preview-cancel',4],['plan-category',4],['plan-preview-confirm',5],['plan-build',5],['plan-run-once',5]]){
    same(w.sent(route).map(b=>[b.plan_id,b.version]),[['b',version]]);
  }
  same(w.sent('plan-preview').map(b=>[b.plan_id,b.version]),[['b',4],['b',4],['b',5]]);
});

test('06 批量可生成 15 组，临时设置不会污染当前计划及未保存的修改',async()=>{
  const w=planWorkspace([named('a'),named('b',{order:'latest'})]);
  await settle();
  w.pick('b');
  w.$('distKeyword').value='日常';
  await w.click('distBatchTab');
  assert.equal(w.$('distPlanManager').hidden,true);
  assert.equal(w.$('distSingleControls').hidden,true);
  w.$('distOrder').value='sequential';w.$('distKeyword').value='临时';
  await w.click('distBuildMany');
  const batch=w.sent('build-many')[0];
  same([batch.count,batch.config.order,batch.config.keyword],[15,'sequential','临时']);
  assert.equal(w.sent('plan-save').length,0);
  await w.click('distDailyTab');
  same([w.$('distName').value,w.ui.readPlan().order,w.ui.readPlan().keyword],['计划 b','latest','日常']);
  assert.equal(w.$('distRunOnce').disabled,true);
});

test('08Q 部分确认可取消、防连点，剩余预览必须重新勾选',async()=>{
  const batches=['one','two','three'].map(id=>({id,state:'paused',created_at:1,
    steps:[{platform:'douyin',state:'queued',binding:{account:'合成账号'},payload:{
      title:id,content:'测试',schedule_time:'2027-01-03 12:00'}}]}));
  const w=workspace(async(url,body)=>{
    if(url.endsWith('/build-many'))return {ok:true,json:async()=>({batches,message:'核对预览'})};
    if(url.endsWith('/approve-many')){
      batches.filter(b=>body.ids.includes(b.id)).forEach(b=>b.state='queued');
      return {ok:true,json:async()=>({approved:body.ids.length})};
    }
    return response({batches})(url);
  });
  await settle();
  await w.ui.openBatch('/demo',['douyin'],'sequential');
  await w.$('distBuildMany').onclick({target:w.$('distBuildMany')});
  const list=w.$('distRecordList'),confirm=()=>w.$('distApprove').onclick();
  // 内存控件不解析 HTML，按真实选择构造三个复选框。
  for(const {id} of batches){
    const box=new Element('input');
    box.dataset.approve=id;box.checked=id!=='two';list.append(box);
    list.onchange({target:box});
  }
  const calls=()=>w.calls.filter(c=>c.url.endsWith('/approve-many')).map(c=>c.body.ids);
  w.ctx.confirm=()=>false;
  await confirm();
  same(calls(),[]);
  w.ctx.confirm=()=>true;
  await Promise.all([confirm(),confirm()]);
  same(calls(),[['one','three']]);
  assert.match(w.$('distReviewMessage').textContent,/剩余 1 条尚未勾选/);
  assert.match(list.innerHTML,/data-approve="two"/);
  assert.doesNotMatch(list.innerHTML,/data-approve="(?:one|three)"|data-approve="two"[^>]*checked/);
  assert.ok(w.$('distApprove').disabled);
  const box=new Element('input');box.dataset.approve='two';list.append(box);
  w.$('distSelectAll').onchange({target:{checked:true}});
  await confirm();
  same(calls(),[['one','three'],['two']]);
  assert.equal(w.$('distReview').style.display,'none');
});

test('06 各入口只提供顺序和最新选材，旧随机规则显示迁移提示',async()=>{
  const index=fs.readFileSync(path.join(__dirname,'templates','index.html'),'utf8');
  const automation=fs.readFileSync(path.join(__dirname,'static','automation.js'),'utf8');
  for(const [text,id,ordered] of [[source,'distOrder','sequential'],[index,'folderOrderSelect','sequential'],
    [index,'batchFolderOrder','sequential'],[index,'host_selection','ordered'],[automation,'auto_selection','ordered']]){
    const markup=text.split('id="'+id+'"')[1].split('</select>')[0];
    same([...markup.matchAll(/<option value="([^"]+)"/g)].map(m=>m[1]),[ordered,'latest']);
  }
  const w=planWorkspace([{...named('a',{order:'random'}),migration_note:'已将随机选材迁移为按顺序选材'}]);
  await settle();
  assert.match(w.$('distState').textContent,/随机选材迁移/);
  assert.equal(w.ui.readPlan().order,'sequential');
  await w.ui.openBatch('/demo',['xhs'],'random');
  assert.equal(w.ui.readPlan().order,'sequential');
});

test('等待单独继续的步骤可只重试该平台，取消确认不会提交',async()=>{
  const steps=[{platform:'xhs',state:'published'},{platform:'douyin',state:'deferred'},{platform:'channels',state:'unknown'}];
  const w=workspace(response({batches:[{id:'draft01',state:'attention',created_at:1,steps}]}));
  await settle();
  const list=w.$('distRecordList');
  assert.match(list.innerHTML,/等待单独继续/);
  assert.match(list.innerHTML,/data-retry="draft01" data-platform="douyin">只重试这个平台/);
  assert.equal((list.innerHTML.match(/data-retry=/g)||[]).length,1);
  const retry=()=>list.onclick({target:{closest:()=>({dataset:{retry:'draft01',platform:'douyin'}})}});
  w.ctx.confirm=()=>false;
  retry();await settle();
  assert.equal(w.calls.filter(c=>c.url.endsWith('/resume')).length,0);
  w.ctx.confirm=()=>true;
  retry();await settle();
  same(w.calls.find(c=>c.url.endsWith('/resume')).body,{profile_dir:'Default',id:'draft01',remaining_only:true,platforms:['douyin']});
});

test('06 画像常用时段可多选，三组可共用时段，预览、保存、重新进入和启用确认都保留所选范围',async()=>{
  const windows=['09:00-10:00','12:30-14:00','18:00-20:00'];
  const plans=[named('a'),named('b')],w=planWorkspace(plans,undefined,windows);
  await settle();
  const change=(id,value)=>{w.$(id).value=value;w.$(id).onchange();};
  assert.equal(w.$('distWindowBox').hidden,true);
  change('distTimeMode','windows');
  change('distCount','3');
  assert.equal(w.$('distTimesLabel').hidden,true);
  assert.equal(w.$('distWindowBox').hidden,false);
  const choices=w.$('distWindows').children.map(l=>l.children[0]);
  same(choices.map(c=>c.value),windows);
  for(const c of [choices[0],choices[2]]){c.checked=true;c.onchange();}
  const expected=[windows[0],windows[2]];
  assert.match(w.$('distWindowHint').textContent,/安排 3 组/);
  await w.ui.runPreview();
  await w.click('distSave');
  for(const c of [w.sent('plan-preview')[0].config,plans[0].config]){
    same([c.time_mode,c.windows,c.times,c.daily_count],['windows',expected,[],3]);
  }
  w.pick('b');
  assert.equal(w.$('distTimeMode').value,'fixed');
  w.pick('a');
  assert.match(w.$('distPlanList').innerHTML,/时段内随机/);
  same(w.ui.readPlan().windows,expected);
  await w.click('distBatchTab');
  assert.equal(w.$('distWindowBox').hidden,true);
  assert.equal(w.$('distThreeGroups').disabled,true);
  const batch=w.ui.readPlan();
  same([batch.time_mode,batch.windows,batch.daily_count,batch.times.length],['fixed',[],2,2]);
  await w.click('distDailyTab');
  same(w.ui.readPlan().windows,expected);
  let message='';
  w.ctx.confirm=m=>{message=m;return false;};
  await w.click('distEnable');
  assert.match(message,/每天 3 组，北京时间 时段内随机 09:00-10:00 \/ 18:00-20:00/);
  assert.equal(w.sent('plan-enable').length,0);
  change('distTimeMode','fixed');
  const fixed=w.ui.readPlan();
  same([fixed.time_mode,fixed.windows,fixed.times.length],['fixed',[],3]);
});

test('06 画像移除时段时停止使用对应预览并提示重新选择，空列表不会回落为立即执行',async()=>{
  const windows=['09:00-10:00'];
  const w=planWorkspace([named('a',{time_mode:'windows',windows:[...windows],times:[]})],undefined,windows);
  await settle();
  await w.ui.runPreview();
  windows.pop();
  await w.ui.load();
  assert.match(w.$('distWindowHint').textContent,/画像中已没有 09:00-10:00/);
  assert.equal(w.ui.preview,null);
  await w.click('distEnable');
  assert.equal(w.sent('plan-enable').length,0);
  const missing=w.$('distWindows').children[0].children[0];
  missing.checked=false;missing.onchange();
  assert.match(w.$('distWindowHint').textContent,/至少勾选一个/);
  await w.click('distSave');
  assert.equal(w.sent('plan-save').length,0);
  windows.push('15:00-16:00');
  await w.ui.load();
  const replacement=w.$('distWindows').children[0].children[0];
  replacement.checked=true;replacement.onchange();
  await w.click('distSave');
  same(w.sent('plan-save')[0].config.windows,['15:00-16:00']);
});

test('06 每日托管显示实际调度状态并能跳到后台设置',async()=>{
  const scheduler={running:true,last_scan_at:Date.UTC(2026,11,17,17,3,2)/1000};
  const w=workspace(response({scheduler}));
  await settle();
  assert.match(w.$('distScheduler').textContent,/运行中.*01:03:02.*北京时间/);
  w.$('distRuntime').onclick();
  assert.ok(w.$('autoRuntime').focused);
  scheduler.running=false;
  await w.ui.load();
  assert.match(w.$('distScheduler').textContent,/未就绪/);
});

test('06 静态演示仅在内存保存、启停和归档，没有实际提交路径',async()=>{
  const demo=fs.readFileSync(path.join(__dirname,'..','验收','06-每日托管','隔离演示.html'),'utf8');
  assert.match(demo,/connect-src 'none'/);
  const piece=demo.match(/<script>([\s\S]*?)<\/script>/)[1];
  const ctx={structuredClone,document:{createElement:()=>new Element()}};
  ctx.window=ctx;
  vm.runInNewContext(piece,ctx);
  const w=workspace((url,body)=>ctx.fetch(url,{body:JSON.stringify(body)}),'演示账号');
  await settle();
  const click=id=>w.$(id).onclick({target:w.$(id)});
  await click('distChooseRoot');
  assert.equal(w.$('distRoot').value,'/演示目录/合成素材');
  await click('distSave');
  await click('distEnable');
  assert.match(w.$('distPlanTotal').textContent,/每天 1 [/] 5 组/);
  await click('distPause');
  await click('distArchive');
  assert.match(w.$('distArchivedTitle').textContent,/1/);
  await assert.rejects(ctx.fetch('/api/distribution/plan-run-once'),/已阻止/);
  const result=await ctx.api('/api/automation/runtime',{login_start:true,prevent_sleep:false});
  assert.equal(result.runtime.pid,'模拟');
  assert.equal(result.runtime.loaded,true);
});

test('预约尚未到点只提供回查，未决作品号仍显示且不提供未接收操作',async()=>{
  const steps=[{platform:'xhs',state:'scheduled',publication_pending:true,payload:{schedule_time:'2026-12-20 00:00'}},
    {platform:'douyin',state:'unknown',publication_pending:true,result:{work_id:'keep-123'}}];
  const w=workspace(response({batches:[{id:'pending01',state:'submitted',created_at:1,steps}]}));
  await settle();
  const html=w.$('distRecordList').innerHTML;
  assert.match(html,/定时待发布/);
  assert.match(html,/作品 ID keep-123/);
  assert.match(html,/读取官方作品结果/);
  assert.doesNotMatch(html,/已在官方确认发布|已核实官方未接收|只重试/);
});

test('旧批次异常覆盖旧成功提示，保留原编号并且不会出现重试', async()=>{
  const steps=[{platform:'xhs',state:'published',message:'已发布',result:{work_id:'old-id'},receipt_warning:'历史标记早于预约时间'}];
  const w=workspace(response({batches:[{id:'old01',state:'published',created_at:1,steps,message:'将在所选时间发表',
    marks:[{platform:'xhs',first_day:'26.12.17'}],receipt_warning:'历史发布标记待复核'}]}));
  await settle();
  const html=w.$('distRecordList').innerHTML;
  assert.match(html,/历史记录待复核/);
  assert.match(html,/历史标记早于预约时间/);
  assert.match(html,/作品 ID old-id/);
  assert.doesNotMatch(html,/将在所选时间发表|已核实发布|小红书 已发布|只重试/);
});
