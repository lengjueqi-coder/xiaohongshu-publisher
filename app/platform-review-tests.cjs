const test = require('node:test');
const assert = require('node:assert/strict');
const { webcrypto } = require('node:crypto');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, 'static/platforms.js'), 'utf8');
const platforms = ['xhs', 'douyin', 'channels'];
const draft = {
  profile_dir: 'Profile A', images: ['/fixtures/01.jpg', '/fixtures/02.jpg'], title: '印样',
  content: '同一份正文', tags: ['摄影'], publish_mode: 'immediate', schedule_time: '',
  visibility: '公开可见', allow_copy: true, mentions: [], activities: []
};

function storage() {
  const values = new Map();
  return {getItem: key => values.get(key) ?? null, setItem: (key, value) => values.set(key, value),
    removeItem: key => values.delete(key)};
}

function accountStatuses(){
  return Object.fromEntries(Object.entries({douyin:'dy-A',channels:'wx-A',xhs:'xhs-A'}).map(([p,account_id])=>
    [p,{state:'verified',expires_at:Date.now()/1000+60,account_id}]));
}

function page({session = storage(), confirm = () => true, onRequest = () => {}} = {}) {
  const requested = [], captions = [];
  const bindings = {douyin: {account: '抖音 A', account_id:'dy-A'}, channels: {account:'视频号 A', account_id:'wx-A'}};
  const state = {activeProfile:'Profile A', accounts:[{dir:'Profile A', identity:{nickname:'小红书 A', user_id:'xhs-A'}}]};
  const toggles = platforms.map(target => ({dataset:{target}, checked:false}));
  const publish = {dataset:{action:'publish'}};
  const recheck = {dataset:{action:'recheck'}};
  const elements = new Map();
  const element = id => {
    if (!elements.has(id)) elements.set(id, {
      style:{}, classList:{add(){},remove(){}}, querySelector: () => ({}),
      querySelectorAll: selector => selector === '[data-target]' ? toggles : selector === '[data-action]' ? [publish,recheck] : []
    });
    return elements.get(id);
  };
  const document = {getElementById:element, querySelectorAll:()=>[], body:{dataset:{}}};
  const window = {confirm(caption) { captions.push(caption); return confirm({bindings,state}); },
    distributionUI:{attach(){},showRecords(){}}};
  async function fetch(url, options) {
    const body = options?.body ? JSON.parse(options.body) : null;
    requested.push({url, body});
    const result = await onRequest(url, body);
    if (result) return result;
    if (url === '/api/version') return response({xhs_sync_review:true});
    if (url === '/api/platforms/tabs') return response({bindings, tabs:[],accounts:accountStatuses()});
    if (url === '/api/distribution/create') return response({batches:[{id:'batch-1',state:'running'}]});
    throw Error('Unexpected test route '+url);
  }
  vm.runInNewContext(source, {document, window, fetch, state, crypto:webcrypto, TextEncoder,
    setTimeout:()=>0, clearTimeout:()=>{},
    currentPayload:()=>structuredClone(draft), sessionStorage:session, localStorage:storage()});
  return {ui:window.platformWorkspace, window, state, toggles, publish, recheck, requested, captions, element};
}

function response(body, ok=true) { return {ok, json:async()=>body}; }
const created = p => p.requested.filter(r => r.url === '/api/distribution/create').map(r => r.body);
const fromXhs = (p, prepareOnly=false) => p.ui.fromXhs(['douyin','channels'], structuredClone(draft), false, prepareOnly);

test('原页关闭时保留账号和候选页，重新核对只读且不创建任务', async () => {
  const original={account:'同名',account_id:'dy-A',tab_id:1,client_id:'A'};
  let restored=false;
  const p=page({onRequest(url){
    if(url!=='/api/platforms/tabs')return;
    const account=restored?{state:'verified',detail:'已恢复关联'}:{state:'closed',detail:'原标签页已失效，请重新核对'};
    return response({tabs:[{platform:'douyin',client_id:'A',id:82,title:'重新打开的官方后台'}],
      saved_bindings:{douyin:original},bindings:restored?{douyin:{...original,tab_id:82}}:{},
      accounts:{douyin:account}});
  }});
  p.window.runtimeStatus={refresh:async verify=>{
    assert.equal(verify,true);
    restored=true;
    return {accounts:{douyin:{state:'verified',detail:'已恢复关联'}}};
  }};
  p.ui.select('douyin');
  await new Promise(resolve=>setImmediate(resolve));
  const panel=p.element('pagePlatforms');
  assert.match(panel.innerHTML,/同名 · dy-A/);
  assert.match(panel.innerHTML,/原标签页已失效/);
  assert.match(panel.innerHTML,/重新打开的官方后台/);
  assert.doesNotMatch(panel.innerHTML,/尚未连接官方发布页/);
  p.recheck.onclick();
  await new Promise(resolve=>setImmediate(resolve));
  assert.match(panel.innerHTML,/已恢复关联/);
  assert.ok(p.requested.every(r=>r.url==='/api/platforms/tabs'));
  assert.deepEqual(created(p),[]);
});

test('官方账号冲突时直接显示原因并停止创建分发任务', async () => {
  const p=page({onRequest(url){
    if(url==='/api/platforms/tabs')return response({bindings:{},tabs:[],
      accounts:{...accountStatuses(),douyin:{state:'changed',detail:'请切回原账号再核对'}}});
  }});
  await assert.rejects(fromXhs(p),/请切回原账号再核对/);
  assert.deepEqual(created(p),[]);
});

test('手工多端确认列出小红书合集和北京时间，取消不入队',async()=>{
  const p=page({confirm:()=>false});
  await p.ui.fromXhs(['douyin'],{...draft,album:'艺考照',publish_mode:'scheduled',schedule_time:'2026-12-18T15:27'});
  assert.match(p.captions[0],/小红书 · 小红书 A · xhs-A · 公开可见 · 艺考照/);
  assert.match(p.captions[0],/北京时间 2026-12-18 15:27/);
  assert.equal(created(p).length,0);
});

test('confirmation freezes the three displayed account IDs and the reviewed post', async () => {
  const p = page({confirm({bindings,state}) {
    state.activeProfile = 'Profile B';
    state.accounts[0].identity.user_id = 'xhs-B';
    bindings.douyin.account_id = 'dy-B';
    return true;
  }});
  await fromXhs(p);
  assert.equal(p.captions.length, 1);
  for (const id of ['xhs-A','dy-A','wx-A']) assert.ok(p.captions[0].includes(id));
  const [sent] = created(p);
  assert.deepEqual(Object.keys(sent.targets), platforms);
  assert.deepEqual(sent.expected_accounts, {xhs:'xhs-A',douyin:'dy-A',channels:'wx-A'});
  assert.equal(sent.profile_dir, 'Profile A');
  assert.deepEqual(sent.targets.xhs.payload.images, draft.images);
  for (const target of [sent.targets.douyin, sent.targets.channels]) {
    assert.deepEqual(target.files, draft.images);
    assert.equal(target.content, draft.content);
  }
  assert.equal(sent.targets.douyin.visibility, 'public');
  assert.equal(sent.targets.channels.visibility, 'public');
});

test('a chosen video survives the very first sync of the session', async () => {
  const p = page();
  p.ui.setXhsVideo('/fixtures/彤彤/成片/成片.mp4');
  await p.ui.fromXhs(['douyin','channels'], {...structuredClone(draft), video_path: ''}, true, false, false);
  const [sent] = created(p);
  assert.deepEqual(sent.targets.douyin.files, ['/fixtures/彤彤/成片/成片.mp4']);
  assert.deepEqual(sent.targets.channels.files, ['/fixtures/彤彤/成片/成片.mp4']);
  assert.equal(sent.source_payload.video_path, '/fixtures/彤彤/成片/成片.mp4');
});

test('手选成片不创建任务，先前的封面结果不能覆盖当前视频', async () => {
  let release;
  const p=page({onRequest(url,body){
    if(url==='/api/material/cover'){
      if(body.video_path.endsWith('first.mp4'))return new Promise(resolve=>{release=resolve;});
      return response({cover:body.video_path.endsWith('second.mp4')?'/fixtures/封面.jpg':''});
    }
  }});
  p.element('rootPath').value='/fixtures';
  const older=p.ui.setXhsVideo('/fixtures/first.mp4');
  await p.ui.setXhsVideo('/fixtures/second.mp4');
  release(response({cover:'/fixtures/other.jpg'}));
  await older;
  assert.match(p.element('xhsVideoCoverStatus').textContent,/独立封面 · 封面.jpg/);
  assert.equal(p.element('xhsVideoCover').hidden,false);
  await p.ui.setXhsVideo('/fixtures/third.mp4');
  assert.equal(p.element('xhsVideoCover').hidden,true);
  assert.match(p.element('xhsVideoCoverStatus').textContent,/平台默认封面/);
  assert.equal(created(p).length,0);
});

test('视频封面匹配冲突不可当作无封面提交', async () => {
  const p = page({onRequest(url){
    if(url==='/api/material/cover')return response({error:'封面匹配不唯一'},false);
  }});
  await assert.rejects(p.ui.fromXhs(['douyin'],{...draft,material_root:'/fixtures',video_path:'/fixtures/成片.mp4'},true), /封面匹配不唯一/);
  assert.deepEqual(created(p),[]);
  assert.equal(p.captions.length,0);
});

test('the XHS album never becomes a Douyin or Channels collection', async () => {
  const p = page();
  await p.ui.fromXhs(['douyin','channels'], {...structuredClone(draft), album: '艺考照'}, false, false, true);
  const [sent] = created(p);
  assert.equal(sent.targets.douyin.collection, '不选择合集');
  assert.equal(sent.targets.channels.collection, '不选择合集');
});

test('nonpublic material cannot be automatically converted to a public Channels post', async () => {
  for (const visibility of ['仅自己可见','仅互关好友可见']) {
    const p=page();
    await assert.rejects(p.ui.fromXhs(['channels'], {...structuredClone(draft),visibility}), /只支持公开/);
    assert.deepEqual(created(p), []);
    assert.equal(p.captions.length,0);
  }
});

test('the XHS editor can distribute a private post to Douyin alone, retaining source files', async () => {
  const p=page();
  p.state.accounts=[];
  await p.ui.fromXhs(['douyin'], {...structuredClone(draft),visibility:'仅自己可见'}, false, false, false);
  const [sent]=created(p);
  assert.deepEqual(Object.keys(sent.targets),['douyin']);
  assert.equal(sent.targets.douyin.visibility,'private');
  assert.deepEqual(sent.expected_accounts,{douyin:'dy-A'});
  assert.deepEqual(sent.source_payload.images,draft.images);
});

test('a video-only Channels post does not consume any images from the XHS editor',async()=>{
  const p=page();
  await p.ui.fromXhs(['channels'],{...structuredClone(draft),video_path:'/demo/film.mp4'},true,true,false);
  const [sent]=created(p);
  assert.deepEqual(sent.targets.channels.files,['/demo/film.mp4']);
  assert.equal(sent.source_payload.video_path,'/demo/film.mp4');
  assert.deepEqual(sent.source_payload.images,[]);
  assert.equal(sent.prepare_only,true);
});

test('HTTP failure, refresh, prepare and submit reuse the reviewed three-platform batch', async () => {
  const session = storage();
  const first = page({session, onRequest(url) {
    if (url === '/api/distribution/create') return response({error:'HTTP 503'}, false);
  }});
  await assert.rejects(fromXhs(first, true), /HTTP 503/);
  const [attempt] = created(first);
  const backend = url => {
    if (url === '/api/distribution/create') return response({batches:[{id:'existing-batch', prepare_only:true, state:'paused'}]});
    if (url === '/api/distribution/resume') return response({ok:true});
  };
  const retry = page({session,onRequest:backend});
  await fromXhs(retry, true);
  assert.deepEqual(created(retry), [attempt]);
  assert.ok(!retry.requested.some(r => r.url.endsWith('/resume')));
  const refreshed = page({session,onRequest:backend});
  await fromXhs(refreshed);
  assert.deepEqual(created(refreshed), [{...attempt, prepare_only:false}]);
  assert.ok(attempt.request_id);
  assert.deepEqual(refreshed.requested.filter(r => r.url.endsWith('/resume')).map(r=>r.body),
    [{id:'existing-batch',remaining_only:true}]);
});

test('declined confirmation creates no request for the selected accounts', async () => {
  const p = page({confirm:()=>false});
  await fromXhs(p);
  assert.equal(p.captions.length, 1);
  assert.deepEqual(created(p), []);
});

test('workbench stops if the active profile changes during the three-target account lookup', async () => {
  let release, queries = 0;
  const p = page({onRequest(url) {
    if (url === '/api/platforms/tabs' && ++queries === 2) {
      return new Promise(resolve => {release = () => resolve(response({bindings:{},tabs:[]}));});
    }
  }});
  p.ui.select('douyin');
  await new Promise(resolve => setImmediate(resolve));
  for (const toggle of p.toggles) {toggle.checked = true; toggle.onchange();}
  p.publish.onclick();
  p.state.activeProfile = 'Profile B';
  release();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(p.ui.busy, false);
  assert.deepEqual(p.captions, []);
  assert.deepEqual(created(p), []);
  assert.match(p.element('pagePlatforms').innerHTML, /账号已切换/);
});

test('三端核对时小红书缺少有效期、已过期或身份变更都不能创建任务',async()=>{
  for (const xhs of [undefined,{state:'verified',account_id:'xhs-A'},
      {state:'verified',account_id:'xhs-A',expires_at:Date.now()/1000-1},
      {state:'verified',account_id:'xhs-B',expires_at:Date.now()/1000+60}]) {
    const p=page({onRequest(url){
      if(url==='/api/platforms/tabs')return response({bindings:{},tabs:[],accounts:{...accountStatuses(),xhs}});
    }});
    await assert.rejects(fromXhs(p),/小红书/);
    assert.deepEqual(p.captions,[]);
    assert.deepEqual(created(p),[]);
  }
});

test('platform caption type follows its own draft and returning to another account resets it', () => {
  const p=page();
  p.ui.changeProfile(p.state.activeProfile);
  assert.equal(p.ui.getMaterial().style,'professional');
  p.ui.setCopyStyle('story');
  const previous=p.ui.getMaterial();
  assert.equal(previous.style,'story');
  p.ui.applyCopy({title:'新标题',content:'新正文'});
  assert.ok(p.ui.getMaterial().revision>previous.revision);
  p.ui.changeProfile(p.state.activeProfile='Profile B');
  assert.equal(p.ui.getMaterial().style,'professional');
  p.ui.changeProfile(p.state.activeProfile='Profile A');
  assert.equal(p.ui.getMaterial().style,'story');
  assert.deepEqual(p.requested,[]);
});


test('missing login verification still blocks an attempted cross-platform sync', async () => {
  const p=page({onRequest:url=>url==='/api/platforms/tabs'?response({bindings:{},tabs:[]}):null});
  await assert.rejects(fromXhs(p),/核实|正在读取/);
  assert.deepEqual(created(p),[]);
});
