// 02A 隔离用例：运行状态条在模拟 DOM 下显示停发原因和解除入口。只验证逻辑接线，不代表真实点击和排版效果。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function element(tag = 'div') {
  const kids = new Map();
  return {
    tag, className: '', hidden: false, dataset: {}, title: '', textContent: '', disabled: false, type: '', children: [],
    setAttribute() {}, focus() {}, after() {}, replaceChildren() { this.children = []; },
    append(...nodes) { this.children.push(...nodes); },
    querySelector(selector) {
      if (!kids.has(selector)) { const child = element(); child.selector = selector; kids.set(selector, child); }
      return kids.get(selector);
    },
    querySelectorAll(selector) { return this.children.filter(child => child.selector === selector); }
  };
}

function boot(payload, {confirmResult = true, fail = false} = {}) {
  const header = element('header');
  header.querySelector('.workspace-title');
  const created = [];
  const requests = [];
  let confirmText = '';
  const document = {
    createElement(tag) { const node = element(tag); created.push(node); return node; },
    createTextNode(text) { return {text}; },
    querySelector(selector) { return selector === '.workspace-header' ? header : null; },
    addEventListener() {}
  };
  const ctx = vm.createContext({
    document, state: {activeProfile: 'Profile1'}, setInterval: () => 0, AbortSignal, Date, console,
    window: {confirm(text) { confirmText = text; return confirmResult; }},
    fetch: async (url, options) => {
      requests.push({url, body: JSON.parse(options.body)});
      if (fail && url.includes('halt-release')) {
        return {ok: false, status: 400, json: async () => ({error: '解除停发前，请先到官方页面核对处理，并明确确认已处理'})};
      }
      return {ok: true, json: async () => payload};
    }
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, 'static/status.js'), 'utf8'), ctx);
  return {main: created.find(node => node.className === 'runtime'), requests, refresh:ctx.window.runtimeStatus.refresh,
          confirmText: () => confirmText};
}

async function settle() { for (let i = 0; i < 6; i++) await new Promise(resolve => setTimeout(resolve, 0)); }
const ready = payload => ({bridge: 'ready', profile_dir: 'Profile1', accounts: {douyin: {name: '本人', state: 'verified', expires_at:Date.now()/1000+60}}, halts: {}, ...payload});
const releaseButton = main => main.querySelector('.runtime-halts').children[0].children[2];
const label = (main, platform) => main.querySelector('[data-account="' + platform + '"]').querySelector('small').textContent;

test('a halted platform is labelled, explained and a cancelled confirmation sends nothing', async () => {
  const reason = '平台提示操作频繁或限制发布：操作频繁 <img src=x onerror=alert(1)>';
  const ui = boot(ready({halts: {douyin: {platform: 'douyin', category: 'restricted', reason}}, extension_permissions: 'current'}), {confirmResult: false});
  await settle();
  const main = ui.main;
  assert.equal(label(main, 'douyin'), '已停发');
  assert.equal(main.querySelector('[data-item="douyin"]').dataset.status, 'halted');
  assert.equal(main.querySelector('.runtime-summary').dataset.warning, 'true');
  const box = main.querySelector('.runtime-halts');
  assert.equal(box.hidden, false);
  assert.equal(box.children.length, 1);
  const [title, text, button] = box.children[0].children;
  assert.equal(title.textContent, '抖音已停发');
  assert.ok(text.text.includes('操作频繁'), '原因要原样显示');
  assert.equal(text.tag, undefined, '原因是纯文本节点，不经过 innerHTML');
  assert.equal(button.dataset.release, 'douyin');
  // 本人在确认框里取消时不发任何请求，停发保持不变。
  button.onclick();
  await settle();
  assert.equal(ui.requests.filter(r => r.url.includes('halt-release')).length, 0);
  assert.ok(ui.confirmText().includes(reason), '确认框里要复述停发原因');
});

test('release sends an explicit confirmation and refreshes the panel', async () => {
  const ui = boot(ready({halts: {douyin: {platform: 'douyin', category: 'unknown', reason: '提交后结果不明或超时：超时', review_count: 2, review_key: 'snapshot'}}}));
  await settle();
  const before = ui.requests.length;
  releaseButton(ui.main).onclick();
  await settle();
  const sent = ui.requests.slice(before).filter(r => r.url === '/api/platforms/halt-release');
  assert.equal(sent.length, 1);
  assert.deepEqual(sent[0].body, {platform: 'douyin', confirmed: true, workspace_profile: 'Profile1', review_key: 'snapshot'});
  assert.ok(ui.confirmText().includes('2 条待核实记录'));
  assert.ok(ui.confirmText().includes('提交后结果不明或超时：超时'));
  assert.ok(ui.requests.slice(before).some(r => r.url === '/api/platforms/runtime'), '解除后要重新读取运行状态');
});

test('a refused release shows the server reason instead of pretending success', async () => {
  const ui = boot(ready({halts: {douyin: {platform: 'douyin', category: 'login', reason: '登录失效'}}}), {fail: true});
  await settle();
  releaseButton(ui.main).onclick();
  await settle();
  assert.match(ui.main.querySelector('.runtime-note').textContent, /明确确认已处理/);
  assert.equal(label(ui.main, 'douyin'), '已停发', '解除失败后仍显示停发');
});

test('normal runtime state has no halt section and an old extension is reported clearly', async () => {
  const normal = boot(ready({extension_permissions: 'current'}));
  await settle();
  assert.equal(normal.main.querySelector('.runtime-halts').hidden, true);
  assert.equal(label(normal.main, 'douyin'), '已核实');
  assert.match(normal.main.querySelector('.runtime-info').textContent, /已连接后台扩展/);
  const legacy = boot(ready({extension_permissions: 'legacy'}));
  await settle();
  assert.match(legacy.main.querySelector('.runtime-info').textContent, /旧版权限.*重新加载新版 XHS Bridge/);
  assert.equal(legacy.main.querySelector('.runtime-halts').hidden, true);
});

test('核对过期后保留时间、登录异常和下一步，显示工作室托管与待处理数', async () => {
  const account = {state:'login', name:'同名', account_id:'wx-A', last_result:'login',
    expired:true, checked_at:123456789, expires_at:123456849, detail:'请在官方页面登录原账号'};
  const payload = ready({accounts:{channels:account},activity:{
    channels:{hosted:2,pending:3,issues:1},douyin:{hosted:0,pending:4,issues:0}
  }});
  const ui = boot(payload);
  await settle();
  await ui.refresh(true);
  assert.deepEqual(ui.requests.at(-1).body,{workspace_profile:'Profile1',verify:true});
  await ui.refresh();
  const row=ui.main.querySelector('[data-account="channels"]');
  assert.equal(label(ui.main,'channels'),'待登录');
  assert.match(row.querySelector('b').textContent,/同名 · wx-A/);
  assert.match(row.querySelector('.runtime-meta').textContent,/上次核对 .*待登录 · 已过期/);
  assert.match(row.querySelector('.runtime-action').textContent,/登录原账号/);
  assert.match(ui.main.querySelector('.runtime-count').textContent,/托管 1 · 待处理 7 · 异常 1/);
  assert.equal(ui.main.querySelector('.runtime-summary').dataset.warning,'true');
});

test('过期的核实与只保存的账号分开显示，忙碌时保留上次核对记录', async () => {
  const account={state:'verified',name:'同名',checked_at:10,expires_at:70,last_result:'verified'};
  const payload=ready({accounts:{douyin:account,xhs:{state:'saved'}}});
  const ui=boot(payload);
  await settle();
  assert.equal(label(ui.main,'douyin'),'核实过期');
  assert.equal(label(ui.main,'xhs'),'待核对');
  payload.busy=true;
  account.state='busy';
  await ui.refresh(true);
  assert.equal(label(ui.main,'douyin'),'服务忙');
  assert.match(ui.main.querySelector('[data-account="douyin"]').querySelector('.runtime-meta').textContent,/已核实 · 已过期/);
});

test('有效期缺失不会在状态栏显示已核实',async()=>{
  const ui=boot(ready({accounts:{xhs:{state:'verified',name:'模拟'}}}));
  await settle();
  assert.equal(label(ui.main,'xhs'),'核实过期');
});
