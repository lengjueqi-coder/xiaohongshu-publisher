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
      async executeScript({target}) { return [{result: withContent.has(target.tabId)}]; }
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
  return {ctx, tabs, personalDraft, captures, withContent, saved};
}

test('a lost tab record never adopts an unrelated inactive draft', async () => {
  const {ctx, tabs} = harness();
  tabs.set(9, {id:9, url:'https://creator.xiaohongshu.com/publish/publish?source=official', active:false});
  const tab = await ctx.handleCommand({method:'xhs_owned_tab', params:{scope:'publish', create:true}});
  assert.notEqual(tab.id, 9);
  assert.equal(tabs.has(9), true);
  assert.equal(tabs.get(tab.id).active, false);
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
  const {ctx, tabs, withContent, saved} = harness();
  tabs.set(5, {id:5, url:'https://creator.xiaohongshu.com/publish/publish?source=official', active:false});
  tabs.set(6, {id:6, url:'https://creator.xiaohongshu.com/new/note-manager', active:false});
  tabs.set(7, {id:7, url:'https://creator.xiaohongshu.com/new/home', active:false});
  tabs.set(8, {id:8, url:'https://creator.douyin.com/creator-micro/content/upload', active:false});
  tabs.set(9, {id:9, url:'https://channels.weixin.qq.com/platform/post/create', active:false});
  saved['xhsTab:publish'] = 5;
  saved['xhsTab:management'] = 6;
  const result = await ctx.handleCommand({method:'xhs_cleanup'});
  assert.deepEqual([...result.closed].sort(), [6], '只关本软件的管理页');
  assert.deepEqual([...tabs.keys()].sort(), [1, 5, 7, 8, 9], '发布页、其他平台和用户页都保留');
  assert.equal(saved['xhsTab:management'], undefined, '管理页记录要跟着失效');
});

test('cleanup never closes a publish page that still has content', async () => {
  const {ctx, tabs, withContent, saved} = harness();
  tabs.set(5, {id:5, url:'https://creator.xiaohongshu.com/publish/publish?source=official', active:false});
  tabs.set(6, {id:6, url:'https://creator.xiaohongshu.com/publish/publish?source=official', active:false});
  saved['xhsTab:publish'] = 5;
  saved['xhsTab:management'] = 6;
  withContent.add(6);
  const result = await ctx.handleCommand({method:'xhs_cleanup'});
  assert.equal(result.closed.length, 0);
  assert.equal(result.left.length, 1);
  assert.match(result.left[0].reason, /已切换/);
  assert.ok(tabs.has(6));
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
