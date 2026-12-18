// 02A 隔离用例：XHS Bridge 后台脚本在模拟的 chrome 对象下运行，不启动浏览器、不联网。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const worker = fs.readFileSync(path.join(__dirname, 'vendor/xiaohongshu-skills/extension/background.js'), 'utf8');

function harness() {
  const tabs = new Map([[1, {id: 1, url: 'https://creator.xiaohongshu.com/publish/publish?source=official', active: false}]]);
  const saved = {'bridgeClientId': 'bridge-A'};
  const calls = {query: 0, get: 0, create: 0, update: 0, inject: 0, attach: [], detach: [], commands: []};
  let failNext = null;
  const event = {addListener() {}, removeListener() {}};
  const chrome = {
    tabs: {
      onCreated: event, onUpdated: event, onRemoved: event,
      async query() { calls.query++; return Array.from(tabs.values()); },
      async get(id) { calls.get++; if (!tabs.has(id)) throw Error('closed tab'); return tabs.get(id); },
      async create(options) { calls.create++; const tab = {...options, id: tabs.size + 1, status: 'complete'}; tabs.set(tab.id, tab); return tab; },
      async remove(id) { tabs.delete(id); },
      async update(id, changes) { calls.update++; Object.assign(tabs.get(id), changes); },
      async sendMessage() { throw Error('不应向页面常驻脚本发消息'); }
    },
    scripting: {
      async executeScript() { calls.inject++; return [{result: undefined}]; }
    },
    alarms: {create() {}, onAlarm: event},
    storage: {local: {
      async get(keys) { if (Array.isArray(keys)) return Object.fromEntries(keys.map(k => [k, saved[k]])); return {[keys]: saved[keys]}; },
      async set(values) { Object.assign(saved, values); },
      async remove(key) { delete saved[key]; }
    }},
    windows: {async update() { return {id: 1}; }},
    debugger: {
      onDetach: event,
      async attach(target) { calls.attach.push(target.tabId); },
      async detach(target) { calls.detach.push(target.tabId); },
      async sendCommand(target, method) {
        calls.commands.push([target.tabId, method]);
        if (failNext === method) { failNext = null; throw Error('debugger command failed'); }
        if (method === 'DOM.getDocument') return {root: {nodeId: 1}};
        if (method === 'DOM.querySelector') return {nodeId: 7};
        if (method === 'Runtime.evaluate') return {result: {value: true}};
        return {};
      }
    }
  };
  // 模拟对象故意不提供 chrome.cookies：后台脚本必须在没有该接口的情况下完整可用。
  assert.equal(chrome.cookies, undefined);
  const sent = [];
  const sockets = [];
  class FakeWebSocket {
    constructor(url) { this.url = url; this.readyState = 0; sockets.push(this); }
    send(raw) { sent.push(JSON.parse(raw)); }
    close() { this.readyState = 3; }
  }
  const ctx = vm.createContext({chrome, URL, setTimeout, clearTimeout, WebSocket: FakeWebSocket, crypto: require('node:crypto').webcrypto});
  vm.runInContext(worker, ctx, {filename: 'background.js'});
  return {ctx, tabs, saved, calls, sent,
    async announce() {
      await new Promise(resolve => setImmediate(resolve));
      sockets[0].readyState = 1;
      sockets[0].onopen();
      await new Promise(resolve => setImmediate(resolve));
      return sent[0];
    },
    fail(method) { failNext = method; }
  };
}

test('cookie access is refused without touching any tab, page or debugger', async () => {
  const {ctx, calls, tabs} = harness();
  await assert.rejects(ctx.handleCommand({method: 'get_cookies', params: {domain: 'xiaohongshu.com'}}), /Cookie/);
  await assert.rejects(ctx.handleCommand({method: 'get_cookies'}), /已移除 Cookie 读取/);
  assert.equal(calls.query + calls.get + calls.create + calls.update + calls.inject, 0, '拒绝时不能有任何页面或标签操作');
  assert.equal(calls.attach.length, 0);
  assert.equal(tabs.size, 1);
});

test('the local workbench page is no longer a scriptable target', async () => {
  const {ctx, calls, tabs} = harness();
  for (const action of ['open', 'tabs', 'evaluate', 'upload', 'click', 'type']) {
    await assert.rejects(ctx.handleCommand({method: 'platform', params: {platform: 'workbench', action, url: 'http://127.0.0.1:5818/'}}), /不支持的平台/);
  }
  assert.equal(calls.inject, 0, '不能向本地工作台注入脚本');
  assert.equal(calls.create, 0, '也不能替它新开标签');
  assert.equal(tabs.size, 1);
});

test('the two official publishing platforms stay scriptable and scoped to their own origin', async () => {
  const {ctx, tabs} = harness();
  const tab = await ctx.handleCommand({method: 'platform', params: {platform: 'douyin', action: 'open', url: 'https://creator.douyin.com/creator-micro/content/upload'}});
  assert.equal(tabs.get(tab.id).url, 'https://creator.douyin.com/creator-micro/content/upload');
  assert.equal(tabs.get(1).active, false, '打开其他平台不能抢走小红书工作页的激活状态');
  await assert.rejects(ctx.handleCommand({method: 'platform', params: {platform: 'douyin', action: 'open', url: 'https://example.com/'}}), /不属于所选平台/);
});

test('the extension tells the workbench that its permissions are hardened', async () => {
  const {announce} = harness();
  const hello = await announce();
  assert.equal(hello.role, 'extension');
  assert.ok(hello.caps.includes('no_cookies_v1'), '软件据此区分新旧扩展');
  assert.equal(hello.client_id, 'bridge-A');
});

test('debugger is attached only for one command and always released, even when the command fails', async () => {
  const ok = harness();
  const publish = await ok.ctx.handleCommand({method: 'xhs_owned_tab', params: {scope: 'publish', create: true}});
  await ok.ctx.cmdScreenshot({scope: 'publish', tabId: publish.id});
  assert.deepEqual(ok.calls.attach, [publish.id]);
  assert.deepEqual(ok.calls.detach, [publish.id], '截图完成后必须立即释放调试');
  const upload = harness();
  await upload.ctx.cmdSetFileInputViaDebugger({tabId: 1, selector: 'input[type=file]', files: ['/tmp/a.jpg']});
  assert.deepEqual(upload.calls.attach, [1]);
  assert.deepEqual(upload.calls.detach, [1]);
  assert.ok(upload.calls.commands.some(([, method]) => method === 'DOM.setFileInputFiles'));

  const failing = harness();
  failing.fail('DOM.getDocument');
  await assert.rejects(failing.ctx.cmdSetFileInputViaDebugger({tabId: 1, selector: 'input[type=file]', files: ['/tmp/a.jpg']}));
  assert.deepEqual(failing.calls.detach, [1], '命令失败也要在 finally 里释放调试');
});

test('a background platform session is released on background_end', async () => {
  const {ctx, calls} = harness();
  const tab = await ctx.handleCommand({method: 'platform', params: {platform: 'channels', action: 'open_background', url: 'https://channels.weixin.qq.com/platform/post/create'}});
  await ctx.handleCommand({method: 'platform', params: {platform: 'channels', action: 'background_begin', tab_id: tab.id, session: 'session-1'}});
  assert.ok(calls.attach.includes(tab.id));
  await ctx.handleCommand({method: 'platform', params: {platform: 'channels', action: 'background_end', tab_id: tab.id, session: 'session-1'}});
  assert.ok(calls.detach.includes(tab.id), '后台会话结束时要释放调试');
});

test('1.4 quiet mode refuses background work on an active page, even mid-session', async () => {
  const {ctx, tabs, calls, announce} = harness();
  assert.ok((await announce()).caps.includes('quiet_tabs_v2'));
  const foreground={id:8,url:'https://creator.douyin.com/creator-micro/content/upload',active:true};
  tabs.set(8,foreground);
  const original=structuredClone(foreground);
  const work=await ctx.platformCommand({platform:'douyin',action:'open_background',url:foreground.url+'?default-tab=3'});
  assert.notEqual(work.id,8);
  assert.deepEqual(tabs.get(8),original);
  assert.equal(tabs.get(work.id).active,false);
  const p={platform:'douyin',tab_id:work.id,session:'temp'};
  await ctx.platformCommand({...p,action:'background_begin'});
  tabs.get(work.id).active=true;
  const before=calls.commands.length;
  for (const action of ['insert_text','key','click','files','evaluate','close','focus']) {
    await assert.rejects(ctx.platformCommand({...p,action}),/暂停|后台操作|仅允许/);
  }
  await ctx.platformCommand({...p,action:'background_end'});
  assert.equal(calls.commands.length,before);
  assert.deepEqual(calls.detach,[work.id]);
  assert.equal(calls.update,0);
  assert.equal(calls.inject,0);
  assert.ok(!calls.commands.some(([,method])=>method.includes('Focus')));
});

test('only an explicit user request can focus a bound official tab',async()=>{
  const {ctx,tabs,calls}=harness();
  const p={platform:'channels',tab_id:9,action:'focus'};
  tabs.set(9,{id:9,url:'https://channels.weixin.qq.com/platform/post/create',active:false,windowId:3});
  await assert.rejects(ctx.platformCommand(p),/本人主动/);
  assert.equal(calls.update,0);
  await ctx.platformCommand({...p,userInitiated:true});
  assert.equal(calls.update,1);
  assert.equal(tabs.get(9).active,true);
});

test('unknown XHS tab and active XHS work tab cannot receive a background edit',async()=>{
  const {ctx,tabs,saved,calls}=harness();
  const p={scope:'publish',tabId:1};
  saved['xhsTab:publish']=1;
  tabs.get(1).active=true;
  await assert.rejects(ctx.handleCommand({method:'activate_tab',params:p}));
  await assert.rejects(ctx.handleCommand({method:'set_file_input',params:p}),/暂停/);
  tabs.get(1).active=false;
  tabs.get(1).url='https://www.xiaohongshu.com/explore';
  await assert.rejects(ctx.handleCommand({method:'navigate',params:{...p,url:'https://creator.xiaohongshu.com/publish/publish'}}),/变化/);
  assert.equal(calls.update+calls.inject+calls.attach.length,0);
});

test('no clipboard or OS input APIs are referenced by the background publishing path',()=>{
  const files=['platform_bridge.py','platform_xhs.py','platform_xhs_video.py','static/platform-dom.js',
    'vendor/xiaohongshu-skills/scripts/xhs/publish.py','vendor/xiaohongshu-skills/scripts/xhs/publish_video.py',
    'vendor/xiaohongshu-skills/scripts/xhs/bridge.py'];
  for(const code of [worker,...files.map(f=>fs.readFileSync(path.join(__dirname,f),'utf8'))]){
    assert.doesNotMatch(code,/navigator\.clipboard|execCommand\(['"](?:copy|cut|paste)|pbcopy|pbpaste|pyautogui|System Events|bringToFront|activate_tab|setFocusEmulationEnabled/);
  }
});

test('cleanup retains unknown background pages, user drafts and repurposed manager tabs',async()=>{
  const {ctx,tabs}=harness();
  const url='https://creator.douyin.com/creator-micro/content/manage';
  const p={platform:'douyin',action:'close'};
  tabs.set(9,{id:9,url,active:false});
  await assert.rejects(ctx.platformCommand({...p,tab_id:9}),/保留/);
  const tab=await ctx.platformCommand({...p,action:'open_background',url});
  tabs.get(tab.id).url='https://creator.douyin.com/creator-micro/content/upload';
  await assert.rejects(ctx.platformCommand({...p,tab_id:tab.id}),/保留/);
  assert.ok(tabs.has(9)&&tabs.has(tab.id));
});
