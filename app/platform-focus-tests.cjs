// Offline workbench interactions with a local DOM stub and fake API.
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const source = require('node:fs').readFileSync(require('node:path').join(__dirname, 'static/platforms.js'), 'utf8');
const tick = () => new Promise(resolve => setImmediate(resolve));

async function workbench(platform) {
  const buttons = ['view','cover','native'].map(action => ({dataset:{action}}));
  const elements = new Map();
  const get = id => {
    if (!elements.has(id)) elements.set(id, {
      classList:{add(){},remove(){}}, style:{}, querySelector:()=>({}),
      querySelectorAll:selector=>selector==='[data-action]'?buttons:[]
    });
    return elements.get(id);
  };
  const document = {getElementById:get,querySelectorAll:()=>[],body:{dataset:{}}};
  const window = {}, requests = [], state={activeProfile:'A'};
  const fetch = async (url,options) => {
    requests.push({url, body:JSON.parse(options.body)});
    const saved = {client_id:'client-A',tab_id:11,account_id:'uid-A'};
    const tabs = [{client_id:'client-A',id:12,platform}];
    return {ok:true,json:async()=>({tabs,saved_bindings:{[platform]:saved}})};
  };
  vm.runInNewContext(source,{document,window,fetch,state});
  window.platformWorkspace.select(platform);
  await tick();
  assert.match(get('pagePlatforms').innerHTML,/data-action="view">查看官方页/);
  requests.length=0;
  const select=get('mpTabs');
  select.value='client-A:12';
  return {select,state,requests,async click(action){
    buttons.find(b=>b.dataset.action===action).onclick();
    await tick();
  }};
}

for (const platform of ['douyin','channels']) {
  test(platform+' explicit selection focuses only the new tab', async () => {
    const p=await workbench(platform);
    p.select.onchange();
    await p.click('view');
    assert.deepEqual(p.requests,[{url:'/api/platforms/focus',
      body:{platform,workspace_profile:'A',client_id:'client-A',tab_id:12}}]);
  });
}

test('autoselection, cover editing and native controls retain the account check', async () => {
  for (const action of ['view','cover','native']) {
    const p=await workbench('douyin');
    if(action!=='view')p.select.onchange();
    await p.click(action);
    assert.deepEqual(p.requests,[{url:'/api/platforms/focus',body:{platform:'douyin',workspace_profile:'A'}}]);
  }
});

test('a stale workspace or a selection outside the current list cannot be focused',async()=>{
  for(const stale of ['profile','tab']){
    const p=await workbench('channels');
    if(stale==='profile')p.state.activeProfile='B';
    else p.select.value='client-A:999';
    p.select.onchange();
    await p.click('view');
    assert.deepEqual(p.requests,[]);
  }
});
