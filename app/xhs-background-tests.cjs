const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const worker = fs.readFileSync(path.join(__dirname, 'vendor/xiaohongshu-skills/extension/background.js'), 'utf8');

function harness() {
  const personalDraft = {id: 1, url: 'https://creator.xiaohongshu.com/publish/publish', active: true};
  const tabs = new Map([[1, personalDraft]]);
  const saved = {};
  const captures = [];
  const scriptTargets = [];
  const withContent = new Set();
  const event = {addListener() {}, removeListener() {}};
  const chrome = {
    tabs: {
      onCreated: event, onUpdated: event,
      async query() {
        return Array.from(tabs.values());
      },
      async get(id) {
        if (!tabs.has(id)) throw Error('closed tab');
        return tabs.get(id);
      },
      async create(options) {
        assert.equal(options.active, false);
        const tab = {...options, id: tabs.size + 1, status: 'complete'};
        tabs.set(tab.id, tab);
        return tab;
      },
      async remove(id) { tabs.delete(id); },
      async update(id, changes) { Object.assign(tabs.get(id), changes); }
    },
    scripting: {
      async executeScript({target}) {
        scriptTargets.push(target.tabId);
        return [{result: withContent.has(target.tabId)}];
      }
    },
    alarms: {create() {}, onAlarm: event},
    storage: {local: {
      async get(keys) {
        if (Array.isArray(keys)) return Object.fromEntries(keys.map(k => [k, saved[k]]));
        return {[keys]: saved[keys]};
      },
      async set(values) { Object.assign(saved, values); },
      async remove(key) { delete saved[key]; }
    }, session: {
      async get(key) { return {[key]: saved[key]}; },
      async set(values) { Object.assign(saved, values); }
    }},
    debugger: {
      onDetach: event,
      async attach() {}, async detach() {},
      async sendCommand(target, method) {
        captures.push([target.tabId, method]);
        return {data: 'image'};
      }
    }
  };
  class FakeWebSocket { constructor() {} addEventListener() {} send() {} close() {} }
  const ctx = vm.createContext({chrome, URL, setTimeout, clearTimeout, crypto: require('node:crypto').webcrypto, WebSocket: FakeWebSocket});
  vm.runInContext(worker, ctx);
  return {ctx, tabs, personalDraft, captures, scriptTargets, withContent, saved};
}

test('a lost tab record never adopts an unrelated inactive draft', async () => {
  const {ctx, tabs, saved, withContent, scriptTargets} = harness();
  const draft = {id:9, url:'https://creator.xiaohongshu.com/publish/publish?source=official', active:false};
  tabs.set(draft.id, {...draft});
  withContent.add(draft.id);
  const request = {method:'xhs_owned_tab', params:{scope:'publish', create:true}};
  const tab = await ctx.handleCommand(request);
  assert.notEqual(tab.id, draft.id);
  assert.notEqual(tab.id, 1);
  assert.equal(tabs.get(tab.id).active, false);
  assert.equal(saved['xhsTab:publish'], tab.id);
  assert.equal((await ctx.handleCommand(request)).id, tab.id);
  assert.equal(tabs.size, 3, '重复请求只新建一条专用工作页');
  assert.deepEqual(tabs.get(draft.id), draft);
  assert.ok(!scriptTargets.includes(draft.id));
});

test('explicitly choosing an inactive official page reuses it without opening another', async () => {
  const {ctx, tabs, saved} = harness();
  tabs.set(9, {id:9, url:'https://creator.xiaohongshu.com/publish/publish?source=official', active:false});
  const tab = await ctx.handleCommand({method:'xhs_owned_tab', params:{scope:'publish', create:true, tabId:9}});
  assert.equal(tab.id, 9);
  assert.equal(saved['xhsTab:publish'], 9);
  assert.equal(tabs.size, 2, '不能再新开一条发布页');
});

test('publish and management use dedicated inactive tabs while a personal draft is active', async () => {
  const {ctx, tabs, personalDraft, captures} = harness();
  const publish = await ctx.handleCommand({method:'xhs_owned_tab', params:{scope:'publish', create:true}});
  const manager = await ctx.handleCommand({method:'xhs_owned_tab', params:{scope:'management', create:true}});
  assert.notEqual(publish.id, manager.id);
  assert.notEqual(publish.id, personalDraft.id);
  assert.equal(tabs.get(1), personalDraft);
  await ctx.cmdScreenshot({scope:'management', tabId:manager.id});
  assert.deepEqual(captures, [[manager.id, 'Page.captureScreenshot']]);
  await assert.rejects(ctx.xhsTarget({scope:'publish', tabId:personalDraft.id}), /已变化/);
  tabs.delete(publish.id);
  await assert.rejects(ctx.xhsTarget({scope:'publish', tabId:publish.id}), /已关闭/);
  assert.equal(tabs.size, 2);
});

test('cleanup only closes the explicitly recorded idle manager', async () => {
  const {ctx, tabs, saved} = harness();
  tabs.set(4, {id:4, url:'https://creator.xiaohongshu.com/new/note-manager', active:false});
  tabs.set(5, {id:5, url:'https://creator.xiaohongshu.com/publish/publish?source=official', active:false});
  tabs.set(6, {id:6, url:'https://creator.xiaohongshu.com/new/note-manager', active:false});
  tabs.set(7, {id:7, url:'https://creator.xiaohongshu.com/new/home', active:false});
  tabs.set(8, {id:8, url:'https://creator.douyin.com/creator-micro/content/upload', active:false});
  tabs.set(9, {id:9, url:'https://channels.weixin.qq.com/platform/post/create', active:false});
  saved['xhsTab:publish'] = 5;
  saved['xhsTab:management'] = 6;
  const result = await ctx.handleCommand({method:'xhs_cleanup'});
  assert.deepEqual([...result.closed], [6], '只关本软件记录的管理页');
  assert.deepEqual([...result.kept], [5]);
  assert.deepEqual([...tabs.keys()].sort(), [1, 4, 5, 7, 8, 9], '同网址的用户页、首页和其他平台都保留');
  assert.equal(saved['xhsTab:management'], undefined, '管理页记录要跟着失效');
  assert.equal(saved['xhsTab:publish'], 5);
});

test('a recorded manager on the home page must be inactive and stable before cleanup', async () => {
  const {ctx, tabs, saved} = harness();
  const home = {id:7, url:'https://creator.xiaohongshu.com/new/home', active:true};
  tabs.set(home.id, home);
  saved['xhsTab:management'] = home.id;
  for (const state of [{active:true}, {active:false, pendingUrl:'https://creator.xiaohongshu.com/publish/publish'}]) {
    Object.assign(home, state);
    const result = await ctx.handleCommand({method:'xhs_cleanup'});
    assert.equal(result.closed.length, 0);
    assert.equal(result.left[0].tab_id, home.id);
    assert.ok(tabs.has(home.id));
    assert.equal(saved['xhsTab:management'], home.id);
  }
  delete home.pendingUrl;
  const result = await ctx.handleCommand({method:'xhs_cleanup'});
  assert.deepEqual([...result.closed], [home.id]);
  assert.ok(!tabs.has(home.id));
  assert.equal(saved['xhsTab:management'], undefined);
});

test('cleanup never closes a publish page that still has content', async () => {
  const {ctx, tabs, withContent, saved, scriptTargets} = harness();
  tabs.set(5, {id:5, url:'https://creator.xiaohongshu.com/publish/publish?source=official', active:false});
  tabs.set(6, {id:6, url:'https://creator.xiaohongshu.com/publish/publish?source=official', active:false});
  saved['xhsTab:publish'] = 5;
  withContent.add(6);
  const unowned = await ctx.handleCommand({method:'xhs_cleanup'});
  assert.equal(unowned.closed.length, 0);
  assert.equal(unowned.left.length, 0, '未登记的私人草稿不参与清理');
  assert.ok(tabs.has(6));
  // 原管理页被用户切换为编辑器后，仍然不能关闭或改动草稿。
  saved['xhsTab:management'] = 6;
  const result = await ctx.handleCommand({method:'xhs_cleanup'});
  assert.equal(result.closed.length, 0);
  assert.equal(result.left.length, 1);
  assert.equal(result.left[0].tab_id, 6);
  assert.match(result.left[0].reason, /已切换/);
  assert.ok(tabs.has(6));
  assert.equal(saved['xhsTab:management'], 6);
  assert.ok(!scriptTargets.includes(6), '无需检查私人草稿内容即可保护编辑页');
});

test('list_tabs reports which tab belongs to which platform', async () => {
  const {ctx, tabs} = harness();
  tabs.set(6, {id:6, url:'https://creator.xiaohongshu.com/new/home', active:false});
  const rows = await ctx.handleCommand({method:'list_tabs'});
  const byId = Object.fromEntries(rows.map(row => [row.id, row]));
  assert.equal(byId[6].platform, 'xhs');
  assert.equal(byId[1].platform, 'xhs');
});

test('redirect to the manager cannot reuse a publish tab or imply a receipt',async()=>{
  const {ctx,tabs}=harness();
  const original=await ctx.ownedXhsTab('publish',true);
  tabs.get(original.id).url='https://creator.xiaohongshu.com/new/note-manager';
  await assert.rejects(ctx.xhsTarget({scope:'publish',tabId:original.id}),/变化/);
  const next=await ctx.ownedXhsTab('publish',true);
  assert.notEqual(next.id,original.id);
  tabs.get(next.id).url+='&published=true';
  assert.notEqual((await ctx.ownedXhsTab('publish',true)).id,next.id);
});

test('direct tab reference cannot edit an active or navigating page',async()=>{
  const {ctx,tabs}=harness();
  await assert.rejects(ctx.xhsTarget({tabId:1}),/暂停/);
  assert.equal((await ctx.xhsTarget({tabId:1,readOnly:true})).id,1);
  tabs.get(1).pendingUrl='https://www.xiaohongshu.com/';
  await assert.rejects(ctx.xhsTarget({tabId:1,readOnly:true}),/稳定/);
  await assert.rejects(ctx.handleCommand({method:'close_tab',params:{tabId:1}}),/未关闭/);
  assert.ok(tabs.has(1));
});

test('scheduled command refuses an immediate button, disabled button or duplicated controls', async()=>{
  const {ctx,captures}=harness();
  const tab=await ctx.ownedXhsTab('publish',true);
  const params={scope:'publish',tabId:tab.id,expectedLabel:'定时发布'};
  function button(label,attributes=[]){return {nodeName:'BUTTON',nodeType:1,attributes,children:[{nodeType:3,nodeValue:label}]};}
  for(const children of [[button('发布')],[button('定时发布',['disabled',''])],[button('定时发布'),button('定时发布')]]){
    ctx.chrome.debugger.sendCommand=async (_,method)=>{captures.push(method);return {root:{children}};};
    assert.equal((await ctx.cmdPublishButton(params)).clicked,false);
  }
  assert.deepEqual(captures,Array(3).fill('DOM.getDocument'));
});

function sleepingManager() {
  const h = harness();
  const row = {id: 9, windowId: 7, active: false, discarded: true, status:'unloaded',
               url: 'https://creator.xiaohongshu.com/new/note-manager'};
  h.tabs.set(9, row);
  const calls = [];
  const activations = new Set();
  h.ctx.chrome.tabs.onActivated = {
    addListener: fn => activations.add(fn), removeListener: fn => activations.delete(fn)
  };
  h.ctx.chrome.tabs.reload = async (...args) => {
    calls.push(args);
    Object.assign(row, {discarded:false, status:'complete'});
  };
  const request = (params={}) => h.ctx.handleCommand({
    method:'xhs_reload_discarded_manager', params: {tabId:9, windowId:7, ...params}
  });
  return {...h, calls, row, request, activations};
}

test('only a verified discarded inactive manager can reload without changing address or focus', async () => {
  const {ctx, tabs, row, personalDraft, calls, request} = sleepingManager();
  const original = {...personalDraft};
  const tab = async () => (await ctx.handleCommand({method:'list_tabs'})).find(t => t.id === row.id);
  assert.equal((await tab()).discarded_manager, true);
  const pending = request();
  await assert.rejects(request());
  const result = await pending;
  assert.deepEqual({...result}, {id:9, window_id:7, restored:true});
  assert.ok(!(await tab()).discarded_manager);
  await assert.rejects(request());
  assert.deepEqual(calls, [[9]]);
  assert.equal(row.active, false);
  assert.equal(tabs.size, 2);
  assert.deepEqual(personalDraft, original);
});

test('recovery cannot navigate, un-discard an editor, switch tabs, or touch ambiguous pages', async () => {
  for (const patch of [
    {active:true}, {active:undefined}, {discarded:false}, {discarded:undefined}, {windowId:1},
    {url:'https://creator.xiaohongshu.com/publish/publish'}, {url:'https://creator.xiaohongshu.com/new/home'},
    {url:'https://creator.xiaohongshu.com/new/note-manager?target=draft'},
    {url:'https://creator.xiaohongshu.com/new/note-manager#changed'},
    {pendingUrl:'https://creator.xiaohongshu.com/publish/publish'}
  ]) {
    const {ctx, row, calls, request} = sleepingManager();
    Object.assign(row, patch);
    const entry = (await ctx.handleCommand({method:'list_tabs'})).find(t => t.id === row.id);
    if (patch.windowId == null) assert.ok(!entry?.discarded_manager);
    await assert.rejects(request());
    assert.deepEqual(calls, []);
  }
  for (const extra of [{tabId:1}, {tabId:'9'}, {windowId:'7'}, {windowId:-1}, {url:'https://example.invalid/'}, {readOnly:true}, {scope:'publish'}]) {
    const {calls, request} = sleepingManager();
    await assert.rejects(request(extra));
    assert.deepEqual(calls, []);
  }
});

test('a changed target after reload never confirms recovery or tries twice', async () => {
  for (const change of [{active:true}, {windowId:8}, {discarded:true}, {pendingUrl:'https://creator.xiaohongshu.com/'},
                        {url:'https://creator.xiaohongshu.com/publish/publish'}]) {
    const {ctx, row, calls, request} = sleepingManager();
    ctx.chrome.tabs.reload = async id => {
      calls.push(id);
      Object.assign(row, {discarded:false, status:'complete'}, change);
    };
    await assert.rejects(request());
    assert.deepEqual(calls, [9]);
  }
});


test('even a temporary foreground switch interrupts recovery and releases its observer', async () => {
  const {ctx, calls, request, activations} = sleepingManager();
  const reload = ctx.chrome.tabs.reload;
  ctx.chrome.tabs.reload = async id => {
    for (const listener of activations) listener({tabId:id});
    await reload(id);
  };
  await assert.rejects(request());
  assert.deepEqual(calls, [[9]]);
  assert.equal(activations.size, 0);
});
