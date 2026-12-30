const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const read = file => fs.readFileSync(path.join(__dirname, file), 'utf8');
const template = read('templates/index.html');
const distribution = read('static/distribution.js');
const hosting = read('static/hosting.js');

function plan(id, config = {}) {
  return {plan_id: id, name: '任务' + id, version: 1, archived: false, config: {
    root_path: '/测试素材', targets: ['xhs'], kind: 'image', purpose: 'retouched', keyword: '精修',
    daily_count: 1, times: ['12:00'], mode: 'review', copy_mode: 'fixed', enabled: false,
    max_images: 9, tags: [], ...config,
  }};
}
const snapshot = (profile_dir, plans) => ({profile_dir, plans, vision: {}, personas: {},
  schedule_windows: ['09:00-11:00'], hosted_template: {title: '测试标题', content: '正文', tags: ['测试']}});
const single = profile_dir => ({profile_dir, jobs: [], common_windows: [],
  plan: {enabled: false, config: {root_path: '/' + profile_dir, mode: 'automatic', selection: 'ordered'}}});

// 只运行开发版的两个前端脚本。所有请求都由测试提供响应，无计时器或网络。
async function workspace(plans = [], editorSettings = {}) {
  const nodes = new Map(), targets = ['xhs','douyin','channels'].map(distTarget => ({dataset: {distTarget}}));
  function node(id) {
    let html = '', content = '';
    return {id, style: {}, value: '', checked: false, disabled: false, hidden: false, dataset: {},
      classList: {toggle() {}}, attributes: {}, listeners: {},
      set innerHTML(value) {
        html = value;
        for (const [,name] of value.matchAll(/id="([^"]+)"/g)) if (!nodes.has(name)) nodes.set(name, node(name));
      },
      get innerHTML() { return html; },
      set textContent(value) { html = ''; content = value; },
      get textContent() { return content; },
      setAttribute(key,value) { this.attributes[key] = value; },
      addEventListener(key,fn) { this.listeners[key] = fn; },
      append(child) { if (child.id) nodes.set(child.id, child); },
      prepend(child) { this.append(child); }, after() {}, focus() {}, scrollIntoView() {},
      close() { this.open = false; }, showModal() { this.open = true; },
      replaceChildren() { this.textContent = ''; }, querySelectorAll: () => [],
    };
  }
  node().innerHTML = template;
  const get = id => nodes.get(id);
  const document = {body: node(), createElement: () => node(), getElementById: get,
    addEventListener(name,fn) { if (name === 'DOMContentLoaded') fn(); },
    querySelector: () => null,
    querySelectorAll(selector) {
      if (selector === '[data-dist-target]') return targets;
      if (selector === '[data-dist-target]:checked') return targets.filter(item => item.checked);
      return [];
    },
  };
  const state = {activeProfile: 'A', accountEpoch: 1}, calls = [], views = [];
  const window = {confirm: () => true, alert: assert.fail};
  const app = {state, get, calls, views, window,
    respond(url) {
      if (url.startsWith('/api/distribution?')) return snapshot(state.activeProfile, plans);
      if (url.startsWith('/api/automation?')) return single(state.activeProfile);
      throw Error('未模拟的请求 ' + url);
    },
    click(id,dataset) {
      const el = get(id);
      assert.ok(el, id);
      assert.equal(el.disabled, false, id + ' 不应禁用');
      const target = dataset ? {closest: () => ({dataset})} : el;
      return (el.onclick || el.listeners.click)({target});
    },
    switchAccount(profile) {
      state.activeProfile = profile;
      state.accountEpoch++;
      window.distributionUI.resetAccount();
    },
  };
  async function api(url,body) {
    calls.push({url,body});
    return structuredClone(await app.respond(url,body));
  }
  const context = vm.createContext({document, window, state, api, log() {}, setInterval() {},
    COPY_STYLE_LABELS: {professional:'专业展示', praise:'夸赞型', process:'过程分享'},
    confirm: value => window.confirm(value), escapeHtml: String,
    showView(name) {views.push(name); if (name === 'automation') window.loadAutomation();},
    currentPayload: () => ({}), platformWorkspace: {getSettings: () => editorSettings},
    async fetch(url,options) {
      const reply = await api(url,options.body && JSON.parse(options.body));
      return {ok: true, json: async () => reply};
    },
  });
  vm.runInContext(hosting, context);
  vm.runInContext(distribution, context);
  const buttons = [...get('dailyDistribution').innerHTML.matchAll(/data-new-purpose="([^"]+)"/g)].map(m => node(m[1]));
  get('distNewPlans').querySelectorAll = () => buttons;
  const ui = window.distributionUI;
  assert.ok(await ui.load(), get('distMessage').textContent);
  return Object.assign(app, {ui,buttons});
}

test('概要与管理页共用计数，单组只占一组，点击卡片定位到当前账号的任务', async () => {
  const archived = {...plan('归档', {enabled: true}), archived: true};
  const list = [plan('一', {enabled: true, daily_count: 2, times: ['12:00','15:00']}),
    plan('二', {enabled: true, mode: 'automatic', daily_count: 3, only_preview: {slot: '2027-01-04 20:00'},
      purpose: 'final', kind: 'video', keyword_exact: true, keyword: '成片', root_path: '/样片/<视频>&'}),
    plan('三', {time_mode: 'windows', windows: ['09:00-11:00'], keyword: '花絮精修', purpose: 'behind'}), archived];
  const {get,click,views,calls,window} = await workspace(list);
  await window.loadHost(true);
  const html = get('hostQueueSummary').innerHTML;
  assert.ok(get('distPlanTotal').textContent.includes('已用 3 / 5 · 已启用 2 · 全自动运行 1 · 每天 3 / 5 组'));
  assert.ok(html.includes(get('distPlanTotal').textContent));
  for (const text of ['已暂停','运行中','12:00 / 15:00','仅本组 · 2027-01-04 20:00','09:00-11:00',
    '精确匹配「成片」','包含「花絮精修」','/样片/&lt;视频&gt;&amp;']) assert.ok(html.includes(text), text);
  assert.doesNotMatch(html, /归档|<视频>/);
  const before = calls.length;
  assert.ok(await click('hostQueueSummary', {planId: '二'}));
  assert.equal(calls.length, before + 1);
  assert.equal(views.at(-1), 'automation');
  assert.equal(get('distName').value, '任务二');
  assert.equal(get('distPause').disabled, false);
  assert.equal(get('distPlanFields').disabled, true);
  assert.equal(get('distKeywordExact').checked, true);
  assert.equal(calls.some(c => c.body), false);
});

test('侧栏和发布页从手动批量返回时恢复托管草稿，取消丢弃时保留选择', async () => {
  const {get,click,ui,window} = await workspace([plan('一'),plan('二')]);
  assert.equal(ui.readPlan().keyword_exact, false);
  get('distKeyword').value = '我的修改';
  get('distKeywordExact').checked = true;
  get('distPlanFields').oninput();
  for (const entry of ['openHostingQueue','openFolderPlans']) {
    await click('openFolderBatch');
    assert.equal(get('distPlanManager').hidden, true);
    get('distKeyword').value = '批量专用';
    assert.ok(await click(entry));
    assert.equal(get('distPlanManager').hidden, false);
    assert.equal(ui.readPlan().keyword, '我的修改');
    assert.equal(ui.readPlan().keyword_exact, true);
    assert.equal(get('distEnable').disabled, true);
  }
  window.confirm = () => false;
  assert.equal(await ui.openQueue('二'), false);
  assert.equal(get('distName').value, '任务一');
  assert.equal(ui.readPlan().keyword, '我的修改');
});

test('新建任务共用根目录，按用途、素材类型和精确目录名独立筛选', async () => {
  const {click,get,ui,buttons} = await workspace([]);
  assert.match(get('hostQueueSummary').innerHTML, /暂无任务/);
  assert.equal(ui.readPlan().keyword, '精修');
  assert.equal(ui.readPlan().keyword_exact, true);
  assert.deepEqual(buttons.map(b => b.id), ['retouched','behind','finishedPhoto','final','custom']);
  get('distRoot').value = '/同一目录';
  for (const [newPurpose,initial,keyword] of [['retouched','精修','客户精修'],['behind','花絮照','花絮精修'],
      ['finishedPhoto','成片','成片照片'],['custom','','自选照片'],['final','','成片']]) {
    await click('distNewPlans', {newPurpose});
    assert.equal(ui.readPlan().keyword, initial);
    if(newPurpose==='finishedPhoto')assert.equal(get('distTimes').value,'21:00');
    if(newPurpose==='behind')assert.equal(get('distTimes').value,'09:00');
    get('distKeyword').value = keyword;
    const c = ui.readPlan();
    assert.equal(c.keyword, keyword);
    assert.equal(c.keyword_exact, true);
    assert.equal(c.kind, newPurpose === 'final' ? 'video' : 'image');
    assert.equal(c.purpose, ['custom','finishedPhoto'].includes(newPurpose) ? '' : newPurpose);
    assert.equal(c.root_path, '/同一目录');
    assert.equal(c.mode, 'review');
    assert.equal(c.copy_mode, 'fixed');
    get('distKeyword').value = '';
    assert.equal(ui.readPlan().keyword, '');
  }
});

test('托管预览和保存只用本任务的合集，新建成片和自定义照片不继承单篇合集', async () => {
  const editor = {douyin: {collection: '单篇抖音', location: '北京'}, channels: {collection: '单篇视频号'}};
  const saved = {douyin: {collection: '计划抖音'}, channels: {collection: '计划视频号'}};
  const app = await workspace([
    plan('旧花絮', {purpose: 'behind', keyword: ''}),
    plan('旧照片', {purpose: '', keyword: '自选', targets: ['douyin','channels'], platform_settings: saved}),
  ], editor);
  const {click, get, ui, calls} = app;
  app.respond = (url, body) => {
    if (url.endsWith('/plan-preview')) {
      const {purpose, targets, platform_settings} = body.config;
      const platforms = Object.fromEntries(targets.map(p => {
        const collection = platform_settings[p]?.collection;
        return [p, {tags: [], files: [], album: collection === '不选择合集' ? '' : collection}];
      }));
      return {preview: {purpose, platforms, platform_names: targets, album: {mode: 'none', names: {}, field: {}},
        images: [], order: [], render: {}, group: {}, copy: {}, tags: [], template: {}}};
    }
    if (url.endsWith('/plan-save')) return {plan: {...plan(body.plan_id || '新照片', body.config), name: body.name}};
    throw Error(url);
  };
  assert.equal(ui.readPlan().keyword, '');
  assert.equal(ui.readPlan().keyword_exact, false);
  await click('distPlanList', {planId: '旧照片'});
  await ui.runPreview();
  assert.match(get('distPreviewPanel').innerHTML, /抖音：计划抖音/);
  assert.match(get('distPreviewPanel').innerHTML, /视频号：计划视频号/);
  assert.doesNotMatch(get('distPreviewPanel').innerHTML, /均为「不选择合集」/);
  await click('distSave');
  const collections = config => ['douyin','channels'].map(p => config.platform_settings[p].collection);
  assert.deepEqual(collections(calls.at(-1).body.config), ['计划抖音','计划视频号']);
  for (const newPurpose of ['custom','finishedPhoto']) {
    await click('distNewPlans', {newPurpose});
    assert.equal(get('distAlbumBox').hidden, true);
    await ui.runPreview();
    assert.doesNotMatch(get('distPreviewPanel').innerHTML, /单篇抖音|单篇视频号|计划抖音|计划视频号/);
    assert.deepEqual(collections(calls.at(-1).body.config), ['不选择合集','不选择合集']);
  }
  await click('distSave');
  const created = calls.at(-1).body.config;
  assert.deepEqual(collections(created), ['不选择合集','不选择合集']);
  assert.equal(created.platform_settings.douyin.location, '北京');
  assert.equal(created.keyword, '成片');
  await click('distBatchTab');
  assert.deepEqual(collections(ui.readPlan()), ['单篇抖音','单篇视频号']);
  await click('distDailyTab');
  assert.deepEqual(collections(ui.readPlan()), ['不选择合集','不选择合集']);
});

test('五项任务共用或分开选目录，每项独立设置时刻和 AI 类型，暂停一项不会改其他项', async () => {
  const plans=[], app=await workspace(plans);
  const {get,click,ui,buttons,window}=app;
  const confirmations=[];
  window.confirm=message=>{confirmations.push(message);return true;};
  app.respond=(url,body)=>{
    if(!body)return snapshot('A',plans);
    assert.equal(body.profile_dir,'A');
    if(url.endsWith('/plan-save')){
      const entry={...plan(String(plans.length+1),body.config),name:body.name};
      plans.push(entry);
      return {plan:entry};
    }
    assert.ok(url.endsWith('/plan-enable'),url);
    const entry=plans.find(p=>p.plan_id===body.plan_id);
    assert.equal(entry.version,body.version);
    entry.version++;
    entry.config.enabled=body.enabled;
    return {plan:entry};
  };
  const cases=[
    ['behind','花絮照','09:00','/客户','process'],
    ['finishedPhoto','成片','21:00','/客户','praise'],
    ['retouched','精修','12:00','/客户','professional'],
    ['behind','花絮精修','16:30','/客户','praise'],
    ['final','成片','19:20','/视频','process'],
  ];
  for(const [newPurpose,keyword,time,root,style] of cases){
    await click('distNewPlans',{newPurpose});
    get('distRoot').value=root;
    if(keyword==='花絮精修'||newPurpose==='final')get('distKeyword').value=keyword;
    get('distTimes').value=time;
    get('distMode').value='automatic';
    assert.equal(get('distCopyMode').value,'fixed');
    assert.equal(get('distCopyMode').disabled,false);
    assert.equal(get('distSidecar').disabled,newPurpose!=='finishedPhoto');
    get('distCopyMode').value='ai';
    get('distCopyMode').onchange();
    get('distCopyStyle').value=style;
    get('distVision').checked=newPurpose==='final';
    assert.equal(get('distAiTags').value,'');
    assert.equal(get('distCopyStyleLabel').hidden,false);
    assert.equal(get('distPreview').disabled,true);
    await click('distSave');
    assert.equal(plans.at(-1).config.enabled,false);
    await click('distEnable');
    assert.ok(plans.at(-1).config.enabled,get('distMessage').textContent);
    assert.ok(confirmations.at(-1).includes('AI · '));
  }
  assert.ok(buttons.every(b=>b.disabled));
  assert.ok(get('hostQueueSummary').innerHTML.includes('已用 5 / 5 · 已启用 5 · 全自动运行 5 · 每天 5 / 5 组'));
  assert.match(get('distPlanList').innerHTML,/AI · 过程分享 · 识图/);
  await ui.load();
  for(const [index,[preset,keyword,time,root,style]] of cases.entries()){
    await click('distPlanList',{planId:String(index+1)});
    const c=ui.readPlan();
    assert.deepEqual([c.keyword,c.times[0],c.root_path,c.copy_style],[keyword,time,root,style]);
    assert.equal(c.use_vision,preset==='final');
    assert.equal(c.keyword_exact,true);
    assert.equal(c.tags.length,0);
    assert.equal(c.kind,preset==='final'?'video':'image');
  }
  await click('distPlanList',{planId:'2'});
  await click('distPause');
  assert.deepEqual(plans.map(p=>p.config.enabled),[true,false,true,true,true]);
  assert.ok(get('distPlanTotal').textContent.includes('已用 5 / 5 · 已启用 4 · 全自动运行 4'));
});

test('AI 手填话题和固定模板互不混用，往返批量页保留草稿，AI 不调用本地预览',async()=>{
  const app=await workspace([plan('甲',{tags:['固定话题'],template_name:'固定模板'})]);
  const {get,click,ui,calls}=app;
  const mode=get('distCopyMode');
  mode.value='ai';mode.onchange();
  assert.equal(get('distTemplateBox').hidden,true);
  assert.equal(get('distVisionLabel').hidden,false);
  assert.equal(ui.readPlan().template_name,'');
  assert.equal(ui.readPlan().tags.length,0);
  await assert.rejects(ui.runPreview(),/不调用 AI/);
  get('distAiTags').value='客户，照片';
  get('distVision').checked=true;
  get('distPurpose').value='final';get('distPurpose').onchange();
  assert.equal(ui.readPlan().copy_mode,'ai');
  assert.equal(get('distMaxLabel').hidden,true);
  get('distPurpose').value='behind';get('distPurpose').onchange();
  assert.equal(get('distMaxLabel').hidden,false);
  await click('distBatchTab');
  get('distAiTags').value='批量专用';
  get('distTags').value='批量固定';
  await click('distDailyTab');
  assert.deepEqual([...ui.readPlan().tags],['客户','照片']);
  mode.value='fixed';mode.onchange();
  assert.equal(ui.readPlan().use_vision,false);
  assert.equal(ui.readPlan().template_name,'固定模板');
  assert.deepEqual([...ui.readPlan().tags],['固定话题']);
  mode.value='ai';mode.onchange();
  assert.equal(ui.readPlan().use_vision,true);
  get('distAiTags').value=Array.from({length:11},(_,i)=>'话题'+i).join(',');
  await click('distSave');
  assert.match(get('distMessage').textContent,/话题超过/);
  assert.equal(calls.some(c=>c.body),false);
});

test('第五个任务保存后仍可修改、切换、归档，归档释放名额', async () => {
  const tasks = ['10:00','12:00','16:00','18:00'].map((time,i) => plan(String(i+1), {times: [time]}));
  const app = await workspace(tasks);
  const {get,click,buttons,calls} = app;
  app.respond = (url,body) => {
    if (url.endsWith('/plan-save')) return {plan: {...plan('5',body.config), version: body.version+1, name: body.name}};
    if (url.endsWith('/plan-archive')) return {plan: {...plan('5'), archived: true, version: body.version+1}};
    throw Error(url);
  };
  await click('distNewPlans',{newPurpose: 'custom'});
  get('distKeyword').value = '成片照片';
  await click('distSave');
  const created = calls.at(-1).body;
  assert.equal(created.plan_id, '');
  assert.equal(created.config.keyword_exact, true);
  assert.equal(created.config.keyword, '成片照片');
  assert.equal(created.profile_dir, 'A');
  assert.ok(get('hostQueueSummary').innerHTML.includes('已用 5 / 5'));
  assert.equal(get('distQueueFull').hidden, false);
  assert.ok(buttons.every(b => b.disabled));
  assert.equal(get('distEnable').disabled, false);
  await click('distNewPlans',{newPurpose: 'final'});
  assert.equal(get('distKeyword').value, '成片照片');
  get('distKeyword').value = '新照片';
  await click('distSave');
  assert.equal(calls.at(-1).body.plan_id, '5');
  assert.equal(calls.at(-1).body.version, 1);
  assert.match(get('hostQueueSummary').innerHTML, /新照片/);
  await click('distPlanList',{planId: '1'});
  assert.equal(get('distName').value, '任务1');
  await click('distPlanList',{planId: '5'});
  await click('distArchive');
  assert.equal(calls.at(-1).body.version, 2);
  assert.ok(get('hostQueueSummary').innerHTML.includes('已用 4 / 5'));
  assert.equal(get('distQueueFull').hidden, true);
  assert.ok(buttons.every(b => !b.disabled));
});

test('保存检查每天 1～3 组和时刻，启用检查总数及跨日的 15 分钟间隔', async () => {
  const list = [plan('一', {times: ['00:09']}),plan('二', {enabled: true, times: ['23:55']})];
  const app = await workspace(list);
  const {get,click,ui,calls} = app;
  await click('distEnable');
  assert.match(get('distMessage').textContent, /23:55.*15 分钟/);
  get('distCount').value = '4';
  await click('distSave');
  assert.match(get('distMessage').textContent, /1～3/);
  get('distCount').value = '2';
  get('distTimes').value = '12:00, 12:14';
  await click('distSave');
  assert.match(get('distMessage').textContent, /15 分钟/);
  list.push(plan('三',{enabled:true, daily_count:3, times:['10:00','11:00','12:00']}),
    plan('四',{enabled:true, daily_count:3, only_preview:{slot:'2027-01-03 16:00'}}));
  list[0].config.times = ['00:10'];
  await ui.load(true);
  await click('distEnable');
  assert.match(get('distMessage').textContent, /超过 5 组/);
  assert.equal(calls.some(c => c.body), false);
  list[2].config.enabled = false;
  await ui.load(true);
  app.respond = () => ({plan: {...plan('一',{enabled:true,times:['00:10']}),version:2}});
  await click('distEnable');
  assert.equal(calls.at(-1).url, '/api/distribution/plan-enable');
  assert.equal(get('distPause').disabled, false);
  assert.ok(get('distPlanTotal').textContent.includes('每天 3 / 5 组'));
});

test('切换账号立即清空旧数据，加载失败或 A → B → A 的过期响应不能覆盖新队列', async () => {
  const app = await workspace([plan('旧')]);
  const {get,ui,window,switchAccount} = app;
  await window.loadHost(true);
  assert.equal(get('host_root_path').value, '/A');
  let finish;
  app.respond = () => new Promise(resolve => { finish = resolve; });
  const first = ui.openQueue('旧');
  switchAccount('B');
  assert.equal(get('host_root_path').value, '');
  assert.equal(get('distPlanList').innerHTML, '');
  assert.equal(get('distRoot').value, '');
  assert.equal(get('distPlanFields').hidden, true);
  assert.equal(get('distSave').disabled, true);
  assert.match(get('hostQueueSummary').textContent, /正在读取/);
  app.respond = () => snapshot('A',[plan('旧')]);
  assert.equal(await ui.load(), false);
  assert.match(get('hostQueueSummary').textContent, /读取失败/);
  assert.equal(get('distPlanManager').hidden, true);
  app.respond = () => snapshot('B',[plan('乙')]);
  assert.equal(await ui.load(), true);
  assert.match(get('hostQueueSummary').innerHTML, /任务乙/);
  switchAccount('A');
  app.respond = () => snapshot('A',[plan('新')]);
  await ui.load();
  finish(snapshot('A',[plan('旧')]));
  assert.equal(await first, false);
  assert.equal(get('distName').value, '任务新');
  assert.doesNotMatch(get('hostQueueSummary').innerHTML, /任务旧|任务乙/);
});

test('刷新只更新状态，保留读请求途中输入的草稿，不会将草稿提交给其他版本', async()=>{
  const plans=[plan('甲'),plan('乙')];
  const app=await workspace(plans);
  const {click,get,ui,window}=app;
  let finish;
  app.respond=()=>new Promise(resolve=>{finish=resolve;});
  const pending=click('distRefresh');
  get('distKeyword').value='正在修改的内容';
  get('distPlanFields').oninput();
  finish(snapshot('A',plans));
  await pending;
  assert.equal(get('distKeyword').value,'正在修改的内容');
  plans[0].version++;
  plans[0].config.keyword='外部修改';
  app.respond=()=>snapshot('A',plans);
  await ui.load();
  assert.equal(get('distKeyword').value,'正在修改的内容');
  assert.equal(get('distSave').disabled,true);
  assert.match(get('distEditHint').textContent,/重新读取/);
  window.confirm=()=>false;
  await click('distRefresh');
  assert.equal(get('distKeyword').value,'正在修改的内容');
  window.confirm=()=>true;
  await click('distRefresh');
  assert.equal(get('distKeyword').value,'外部修改');
  assert.equal(get('distSave').disabled,false);
});

test('轮询区分调度停止、缺素材和正常运行，异常自动暂停后能直接修改',async()=>{
  const a=plan('甲',{enabled:true,mode:'automatic'});
  const b=plan('乙',{enabled:true,mode:'automatic',times:['09:00']});
  const app=await workspace([a,b]);
  const {ui,get}=app;
  a.waiting='暂无素材';
  await ui.load();
  assert.match(get('distPlanTotal').textContent,/已启用 2 · 全自动运行 1/);
  assert.match(get('distState').textContent,/等待中.*暂无素材/);
  assert.match(get('hostQueueSummary').innerHTML,/等待中/);
  a.version++;a.config.enabled=false;a.waiting='';a.error='无法读取目录';
  await ui.load();
  assert.match(get('distState').textContent,/已暂停.*无法读取目录/);
  assert.equal(get('distPause').disabled,true);
  assert.equal(get('distPlanFields').disabled,false);
  app.respond=()=>({...snapshot('A',[a,b]),scheduler:{running:false}});
  await ui.load();
  assert.match(get('distPlanTotal').textContent,/已启用 1 · 全自动运行 0/);
  assert.match(get('hostQueueSummary').innerHTML,/调度未就绪/);
});

test('未加载和缺少账号标识的队列不能预览，恢复后仅预览当前账号的任务', async () => {
  const app = await workspace([plan('甲')]);
  const {get,ui,calls,switchAccount} = app;
  switchAccount('B');
  await assert.rejects(ui.runPreview(), /当前账号.*尚未加载/);
  app.respond = () => snapshot(undefined,[plan('甲')]);
  assert.equal(await ui.load(), false);
  await assert.rejects(ui.runPreview(), /当前账号.*尚未加载/);
  assert.equal(calls.some(c => c.body), false);
  assert.equal(get('distPreview').disabled, true);
  app.respond = (url,body) => body ? {preview: {empty: true, message: '模拟空目录'}} : snapshot('B',[plan('乙')]);
  assert.equal(await ui.load(), true);
  await ui.runPreview();
  const {url,body} = calls.at(-1);
  assert.equal(url, '/api/distribution/plan-preview');
  assert.deepEqual([body.profile_dir,body.plan_id,body.version], ['B','乙',1]);
  assert.match(get('distPreviewPanel').innerHTML, /模拟空目录/);
});

test('旧账号保存结束不会解锁新账号正在保存的任务或覆盖其结果', async () => {
  const app = await workspace([plan('甲')]);
  const {get,click,ui,switchAccount} = app;
  const finishes = {};
  app.respond = (url,body) => body ? new Promise(resolve => { finishes[body.profile_dir] = resolve; })
    : snapshot('B',[plan('乙')]);
  const a = click('distSave');
  assert.equal(get('distBatchTab').disabled, true);
  switchAccount('B');
  await ui.load();
  const b = click('distSave');
  finishes.A({plan: {...plan('甲'),version: 2}});
  await a;
  assert.equal(get('distSave').disabled, true);
  assert.equal(get('distName').value, '任务乙');
  assert.doesNotMatch(get('distMessage').textContent, /甲/);
  finishes.B({plan: {...plan('乙'),version: 2}});
  await b;
  assert.equal(get('distSave').disabled, false);
  assert.match(get('distMessage').textContent, /任务乙.*已保存/);
});

test('单计划的旧读取和启用前保存迟到时，不能覆盖或启用另一账号', async () => {
  const app = await workspace([plan('甲')]);
  const {get,click,calls,window,switchAccount} = app;
  let finishRead, finishSave;
  app.respond = () => new Promise(resolve => { finishRead = resolve; });
  const first = window.loadHost();
  switchAccount('B');
  app.respond = () => single('B');
  await window.loadHost();
  finishRead(single('A'));
  await first;
  assert.equal(get('host_root_path').value, '/B');
  app.respond = () => new Promise(resolve => { finishSave = resolve; });
  const pending = click('hostEnable');
  assert.equal(calls.at(-1).url, '/api/automation/save');
  assert.equal(calls.at(-1).body.profile_dir, 'B');
  switchAccount('A');
  app.respond = () => single('A');
  await window.loadHost();
  finishSave(single('B'));
  await pending;
  assert.equal(get('host_root_path').value, '/A');
  assert.equal(calls.some(c => c.url.endsWith('/enable')), false);
});
