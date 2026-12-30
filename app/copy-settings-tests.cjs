const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const read = name => fs.readFileSync(path.join(__dirname, name), 'utf8');
const template = read('templates/index.html');
const source = read('static/copy-settings.js');
const keys = ['praise', 'professional', 'process', 'opinion', 'story', 'painpoint', 'knowledge', 'advantage'];
const blank = '标题：\n正文：';
const visible = field => field('Samples').children.filter(label => !label.hidden).length;
const response = (profile = 'Profile 1') => ({
  ok: true, profile_dir: profile, suggested_brief: profile + ' 建议稿', profile_text: profile + ' 完整画像',
  defaults: {provider: 'deepseek', model: 'deepseek-flash', engine: 'auto', deepseek_model: 'deepseek-flash', pptoken_model: 'my-model'},
  settings: {provider: 'inherit', engine: 'inherit', model: '', brief: '', styles: {}},
});

function editor() {
  const calls = [];
  const saved = new Map();
  const state = {activeProfile: 'Profile 1', accounts: [], excluded: new Set(), current: null};
  const nodes = new Map();
  function element() {
    return {
      style: {}, children: [], events: {}, dataset: {}, attributes: {}, value: '', textContent: '',
      checked: false, open: false, classList: { toggle() {} },
      append(item) { this.children.push(item); item.parentElement = this; if (item.id) nodes.set(item.id, item); },
      addEventListener(event, handler) { this.events[event] = handler; },
      setAttribute(key, val) { this.attributes[key] = val; },
      click() { return this.events.click(); },
      focus() { this.events.focus?.(); }, scrollIntoView() {},
      setSelectionRange(start, end) { this.selectionStart = start; this.selectionEnd = end; },
      setRangeText(value, start, end) { this.value = this.value.slice(0, start) + value + this.value.slice(end); },
      showModal() { this.open = true; }, close() { this.open = false; },
    };
  }
  for (const match of template.matchAll(/\bid="([^"]+)"/g)) nodes.set(match[1], element());
  const get = id => { assert.ok(nodes.has(id), 'Missing element ' + id); return nodes.get(id); };
  const field = name => get('cs' + name);
  const app = {state, calls, field, get, saved, invalidations: 0, affected: [],
    tab: key => field('Types').children.find(button => button.dataset.copyType === key),
    change(name, value) {
      const item = field(name);
      if (typeof value === 'boolean') item.checked = value;
      else item.value = value;
      for (const event of ['input', 'change']) {
        item.events[event]?.();
        field('Editor').events[event]();
      }
    },
    respond(url, body) {
      const profile = body?.profile_dir || state.activeProfile;
      const current = saved.get(profile) || response(profile);
      if (!body) return current;
      if (url === '/api/copy/settings') {
        const settings = {...current.settings, ...body.settings, styles: {...current.settings.styles, ...body.settings.styles}};
        saved.set(profile, {...current, settings});
        return saved.get(profile);
      }
      return {profile_dir: body.profile_dir, preview: {style: body.style, model: 'test', provider: 'DeepSeek',
        prompt: '测试预览', system: '系统说明', mode: 'full', sample_source: 'style', sample_count: 1},
        copy: url === '/api/copy/trial' ? {title: '试写标题', content: '试写正文'} : undefined};
    },
  };
  const window = element();
  const context = {window, document: {createElement: element}, $: get, state, styleLabel: key => key,
    tagsFromInput: () => ['摄影'], invalidateCopies: options => {
      app.invalidations++;
      app.affected.push(options?.styles ? [...options.styles] : 'all');
    },
    api(url, body) {
      calls.push({url, body: body && JSON.parse(JSON.stringify(body))});
      return app.respond(url, body);
    },
  };
  vm.runInNewContext(source, context);
  return {...window.copySettings, app, window};
}

test('settings have eight independent types, ten slots, and separate navigation', async () => {
  const {open, app} = editor();
  await open();
  const {field, tab, change, calls} = app;
  assert.equal(calls[0].url, '/api/copy/settings?profile_dir=Profile%201');
  assert.match(template, /data-nav="automation"[\s\S]*data-nav="copySettings"[\s\S]*id="openHostingQueue"/);
  assert.match(template, /id="hostQueueSummary"[\s\S]*id="openFolderPlans"/);
  assert.deepEqual(field('Types').children.map(b => b.dataset.copyType), keys);
  assert.equal(field('Samples').children.length, 10);
  for (const key of keys) {
    tab(key).click();
    assert.equal(visible(field), 3);
    assert.equal(field('Prompt').value, '');
    assert.equal(field('Common').checked, true);
    change('Prompt', key);
    for (let i = 1; i <= 10; ++i) {
      if (i > 3) field('AddSample').click();
      assert.equal(visible(field), Math.max(3, i));
      assert.equal(field('Sample' + i).maxLength, 2000);
      assert.equal(field('Sample' + i).value, blank);
      change('Sample' + i, key + i);
    }
    assert.equal(field('AddSample').hidden, true);
    field('AddSample').click();
    assert.equal(visible(field), 10);
    assert.equal(field('SampleCount').textContent, '10 / 10');
  }
  assert.equal(calls.length, 1);
  for (const key of keys) {
    tab(key).click();
    assert.equal(visible(field), 10);
    assert.equal(field('Prompt').value, key);
    for (let i = 1; i <= 10; ++i) assert.equal(field('Sample' + i).value, key + i);
  }
  change('Sample2', '');
  assert.equal(field('SampleCount').textContent, '9 / 10');
  change('Provider', 'pptoken');
  change('Pptoken', 'demo');
  change('Engine', 'deepseek');
  await field('Save').click();
  assert.equal(app.invalidations, 1);
  const {settings, style} = calls.at(-1).body;
  assert.equal(style, 'advantage');
  assert.equal(settings.model, 'demo');
  assert.equal(settings.engine, 'deepseek');
  assert.deepEqual(Object.keys(settings.styles), [style]);
  assert.equal(settings.styles[style].samples[1], '');
  assert.equal(settings.styles[style].samples[9], 'advantage10');
  assert.match(field('Status').textContent, /7 个类型/);
  tab('praise').click();
  assert.equal(field('Sample10').value, 'praise10');
});

test('empty labels never count as a draft or sample, and expansion belongs to each account and type', async () => {
  const {open, app, window} = editor();
  const {field, tab, state, change, calls} = app;
  await open();
  field('AddSample').click();
  assert.equal(visible(field), 4);
  assert.equal(field('Sample4').selectionStart, '标题：'.length);
  change('Sample4', ' 标题: \n 正文： ');
  assert.equal(field('SampleCount').textContent, '0 / 10');
  window.events.beforeunload({preventDefault: () => assert.fail('Blank draft')});
  await field('Preview').click();
  const entry = calls.at(-1).body.settings.styles.praise;
  assert.deepEqual(entry.samples, Array(10).fill(''));
  field('Close').click();
  tab('story').click();
  assert.equal(visible(field), 3);
  tab('praise').click();
  assert.equal(visible(field), 4);
  change('Sample4', '标题：\n正文：只填正文');
  state.activeProfile = 'Profile 2';
  await open();
  assert.equal(visible(field), 3);
  assert.equal(field('Sample4').value, blank);
  state.activeProfile = 'Profile 1';
  await open();
  assert.equal(visible(field), 4);
  assert.equal(field('Sample4').value, '标题：\n正文：只填正文');
});

test('old entries remain intact, adding one slot places the caret and supports pasting both labels', async () => {
  const {open, app} = editor();
  const {field, tab, state, saved, calls} = app;
  const initial = response();
  const old = ['标题：旧标题！\n正文：旧正文。', '原先没有标注的文案'];
  initial.settings.styles.praise = {samples: old};
  initial.settings.styles.story = {samples: [...Array(9).fill(''), '保留末条']};
  saved.set(state.activeProfile, initial);
  await open();
  assert.equal(visible(field), 3);
  assert.equal(field('SampleCount').textContent, '2 / 10');
  assert.equal(field('Sample3').value, blank);
  field('AddSample').click();
  const box = field('Sample4');
  box.events.keydown({key: 'Enter', isComposing: true, preventDefault: () => assert.fail('IME')});
  assert.equal(box.selectionStart, 3);
  box.events.keydown({key: 'Enter', preventDefault() {}});
  assert.equal(box.selectionStart, blank.length);
  const pasted = '标题: 新标题\n正文: 这是粘贴的范本。';
  box.events.paste({clipboardData: {getData: () => pasted}, preventDefault() {}});
  assert.equal(box.value, pasted);
  await field('Save').click();
  assert.deepEqual(calls.at(-1).body.settings.styles.praise.samples, [...old, '', pasted, ...Array(6).fill('')]);
  tab('story').click();
  assert.equal(visible(field), 10);
  assert.equal(field('Sample10').value, '保留末条');
  assert.equal(field('AddSample').hidden, true);
  assert.equal(field('SampleCount').textContent, '1 / 10');
});

test('none disables common content and brief mode requires confirmation after every change', async () => {
  const {open, app} = editor();
  const {field, tab, change, calls} = app;
  await open();
  change('Mode', 'none');
  assert.equal(field('Common').disabled, true);
  assert.equal(field('Common').checked, false);
  await field('Preview').click();
  assert.equal(calls.at(-1).body.settings.styles.praise.use_common, false);
  field('Close').click();
  tab('story').click();
  assert.equal(field('Common').checked, true);
  change('Mode', 'brief');
  field('Suggest').click();
  assert.match(field('Brief').value, /建议稿/);
  await field('Save').click();
  assert.equal(calls.length, 2);
  assert.match(field('Status').textContent, /确认精简画像/);
  change('Confirm', true);
  change('Brief', '未确认的精简画像');
  await field('Trial').click();
  assert.equal(calls.length, 2);
  tab('professional').click();
  await field('Save').click();
  assert.equal(Object.hasOwn(calls.at(-1).body.settings, 'brief'), false);
  assert.equal(app.saved.get(app.state.activeProfile).settings.brief, '');
  tab('story').click();
  assert.equal(field('Brief').value, '未确认的精简画像');
  change('Brief', '摄影师');
  change('Confirm', true);
  await field('Save').click();
  assert.equal(calls.at(-1).body.settings.brief, '摄影师');
  assert.equal(calls.at(-1).body.settings.styles.story.mode, 'brief');
  tab('praise').click();
  assert.equal(field('Mode').value, 'none');
});

test('preview and trial use unsaved settings, send images only by choice and leave publishing untouched', async () => {
  const {open, app} = editor();
  const {field, get, state, change, calls} = app;
  state.current = {selected_images: ['a.jpg', 'b.jpg']};
  state.excluded.add('b.jpg');
  get('titleInput').value = '手改标题';
  get('contentInput').value = '手改正文';
  get('modelName').value = '当前出镜人';
  get('notes').value = '拍摄备注';
  await open();
  change('Prompt', '按本次要求写');
  change('Notes', '测试备注');
  await field('Preview').click();
  assert.equal(calls.at(-1).url, '/api/copy/preview');
  assert.equal(calls.at(-1).body.settings.styles.praise.prompt, '按本次要求写');
  assert.equal(calls.at(-1).body.model_name, '');
  assert.equal(calls.at(-1).body.notes, '测试备注');
  assert.deepEqual(calls.at(-1).body.files, []);
  assert.match(field('PromptText').textContent, /测试预览/);
  assert.equal(field('PromptDetails').open, true);
  field('Close').click();
  change('Source', 'current');
  await field('Trial').click();
  assert.equal(calls.at(-1).url, '/api/copy/trial');
  assert.equal(calls.at(-1).body.notes, '拍摄备注');
  assert.equal(calls.at(-1).body.model_name, '当前出镜人');
  assert.deepEqual(calls.at(-1).body.files, []);
  assert.equal(field('TitleText').textContent, '试写标题');
  field('Close').click();
  change('Vision', true);
  await field('Trial').click();
  assert.equal(calls.at(-1).body.use_vision, true);
  assert.deepEqual(calls.at(-1).body.files, ['a.jpg']);
  assert.equal(get('titleInput').value, '手改标题');
  assert.equal(get('contentInput').value, '手改正文');
  assert.equal(app.invalidations, 0);
  assert.equal(calls.length, 4);
});

test('account reset clears controls immediately and ignores late account loads and trials', async () => {
  const {open, reset, app} = editor();
  const {field, change, state} = app;
  const original = app.respond;
  let finish;
  app.respond = () => new Promise(resolve => { finish = resolve; });
  const pending = open();
  state.activeProfile = 'Profile 2';
  app.respond = original;
  await open();
  finish(response('Profile 1'));
  await pending;
  assert.equal(field('ProfileText').textContent, 'Profile 2 完整画像');
  change('Prompt', '第二个账号草稿');
  change('Sample10', '第二个账号范本');
  change('Notes', '第二个账号备注');
  app.respond = (url, body) => new Promise(resolve => { finish = () => resolve(original(url, body)); });
  const trial = field('Trial').click();
  reset();
  for (const id of ['Prompt', 'Sample10', 'Notes']) assert.equal(field(id).value, '');
  assert.equal(field('ProfileText').textContent, '');
  app.respond = original;
  state.activeProfile = 'Profile 1';
  await open();
  finish();
  await trial;
  assert.equal(field('Dialog').open, false);
  assert.equal(field('Prompt').value, '');
  state.activeProfile = 'Profile 2';
  await open();
  assert.equal(field('Prompt').value, '第二个账号草稿');
  assert.equal(field('Sample10').value, '第二个账号范本');
  assert.equal(field('Notes').value, '第二个账号备注');
});

test('saving a type refreshes only changed styles, and leaves untouched account fields alone', async () => {
  const {open, app} = editor();
  const {tab, field, change, calls, affected, saved, state} = app;
  const initial = response();
  initial.settings.brief = '旧画像';
  initial.settings.styles = {process: {mode: 'brief'}, story: {mode: 'brief'}};
  saved.set(state.activeProfile, initial);
  await open();
  change('Prompt', '夸赞型开头');
  await field('Save').click();
  assert.deepEqual(Object.keys(calls.at(-1).body.settings), ['styles']);
  assert.deepEqual(affected, [['praise']]);
  await field('Save').click();
  assert.equal(app.invalidations, 1);
  tab('story').click();
  change('Brief', '确认过的新画像');
  change('Confirm', true);
  await field('Save').click();
  assert.deepEqual(affected.at(-1), ['process', 'story']);
  const current = saved.get(state.activeProfile);
  saved.set(state.activeProfile, {...current, settings: {...current.settings, provider: 'pptoken', model: 'new-model'}});
  tab('knowledge').click();
  change('Sample1', '准备一张资料照');
  await field('Save').click();
  assert.equal(affected.at(-1), 'all');
  assert.equal(field('Provider').value, 'pptoken');
  assert.equal(field('Pptoken').value, 'new-model');
  assert.equal(saved.get(state.activeProfile).settings.styles.praise.prompt, '夸赞型开头');
  assert.equal(saved.get(state.activeProfile).settings.brief, '确认过的新画像');
});

test('inherited local trial and explicit vision show the actual request mode', async () => {
  const {open, app} = editor();
  const {field, change, saved, state} = app;
  const initial = response();
  initial.defaults.engine = 'local';
  saved.set(state.activeProfile, initial);
  state.current = {selected_images: ['1.jpg']};
  const original = app.respond;
  app.respond = (url, body) => {
    const data = original(url, body);
    if (!body) return data;
    data.preview.engine = 'local';
    if (!body.use_vision) Object.assign(data.preview, {provider: '本地模板', model: '', system: '', prompt: '不调用模型。'});
    return data;
  };
  await open();
  assert.match(field('Trial').textContent, /本地/);
  await field('Trial').click();
  assert.equal(field('ResultMeta').textContent, '本地模板 · 未调用模型');
  assert.equal(field('PromptText').textContent, '不调用模型。');
  assert.equal(field('PromptDetails').open, true);
  field('Close').click();
  change('Source', 'current');
  change('Vision', true);
  assert.match(field('Trial').textContent, /识图/);
  await field('Preview').click();
  assert.match(field('ResultMeta').textContent, /DeepSeek/);
  assert.match(field('PromptText').textContent, /测试预览/);
  field('Close').click();
  change('Source', 'test');
  assert.match(field('Trial').textContent, /本地/);
  change('Engine', 'auto');
  assert.equal(field('Trial').textContent, '试生成一条');
});

test('new material needs a fresh vision choice and a late result never describes another group', async () => {
  const {open, app} = editor();
  const {field, change, state, calls} = app;
  state.current = {selected_images: ['1.jpg']};
  await open();
  change('Source', 'current');
  change('Vision', true);
  state.current = {selected_images: ['2.jpg']};
  await field('Trial').click();
  assert.equal(calls.length, 1);
  assert.equal(field('Vision').checked, false);
  assert.match(field('TrialStatus').textContent, /素材已变化/);
  change('Vision', true);
  const original = app.respond;
  let finish;
  app.respond = (url, body) => new Promise(resolve => { finish = () => resolve(original(url, body)); });
  const trial = field('Trial').click();
  assert.deepEqual(calls.at(-1).body.files, ['2.jpg']);
  state.current = {selected_images: ['3.jpg']};
  finish();
  await trial;
  assert.equal(field('Dialog').open, false);
  assert.match(field('TrialStatus').textContent, /已忽略/);
});

test('save failure preserves the draft and stale results cannot replace a different type', async () => {
  const {open, app} = editor();
  const {field, tab, change} = app;
  await open();
  change('Prompt', '请保留');
  const original = app.respond;
  app.respond = () => { throw Error('保存失败'); };
  await field('Save').click();
  assert.match(field('Status').textContent, /保存失败/);
  assert.equal(field('Editor').inert, false);
  assert.equal(app.invalidations, 0);
  let finish;
  app.respond = (url, body) => new Promise(resolve => { finish = () => resolve(original(url, body)); });
  const trial = field('Trial').click();
  tab('process').click();
  finish();
  await trial;
  assert.equal(field('Dialog').open, false);
  assert.equal(field('Trial').disabled, false);
  tab('praise').click();
  assert.equal(field('Prompt').value, '请保留');
});
