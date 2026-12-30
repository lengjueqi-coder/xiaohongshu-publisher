'use strict';
// 06：Node VM 加载实际设置面板，模拟用户选择、确认、撤销及异常回读。没有浏览器或网络。
const test=require('node:test'),assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const source=fs.readFileSync(path.join(__dirname,'static','automation.js'),'utf8');

async function settings(initial={},failure=false) {
  const calls=[],nodes=new Map();
  let dialog;
  function element(){
    const sub=new Map();
    return {textContent:'',value:'',checked:false,disabled:false,
      querySelector(selector){if(!sub.has(selector))sub.set(selector,element());return sub.get(selector);},
      querySelectorAll:()=>[],addEventListener(){},replaceChildren(){},setAttribute(){},append(){},
      showModal(){dialog=this;},close(){},remove(){}};
  }
  function $(id){if(!nodes.has(id))nodes.set(id,element());return nodes.get(id);}
  const runtime={pid:12345,login_start:false,loaded:false,prevent_sleep:false,supported:true,...initial};
  const data={profile_dir:'Default',plan:{config:{styles:[]}},alerts:[],jobs:[],notifications:{}};
  const ctx={document:{getElementById:$,createElement:element},window:{},setInterval:()=>0,log(){},
    escapeHtml:String,state:{activeProfile:'Default',accounts:[]},async api(url,body){
      if(url.startsWith('/api/automation?'))return data;
      if(url==='/api/notifications/options')return {sounds:[],voices:[],runtime};
      assert.equal(url,'/api/automation/runtime');
      calls.push({...body});
      if(failure)throw Error('5818 端口归属不明');
      Object.assign(runtime,body,{loaded:body.login_start,running:body.login_start,
                                  supervisor_pid:body.login_start?765:null,warning:""});
      return {...data,runtime};
    }};
  vm.runInNewContext(source,ctx);
  await ctx.window.loadAutomation();
  return {$,calls,save:()=>$('autoSaveRuntime').onclick(),
    confirm:decision=>dialog.querySelector('[data-confirm-'+decision+']').onclick()};
}

test('06 后台登录启动需明确确认，关闭仅保存本软件选择',async()=>{
  const {$,calls,save,confirm}=await settings();
  assert.match($('autoRuntimeStatus').textContent,/12345.*未开启/);
  assert.match($('pageAutomation').innerHTML,/关闭工作台网页后.*服务仍会扫描/);
  assert.match($('pageAutomation').innerHTML,/关机、睡眠、合盖或未登录/);
  assert.match($('pageAutomation').innerHTML,/Control\+C/);
  assert.equal(calls.length,0);
  $('auto_login_start').checked=true;
  let operation=save();confirm('no');await operation;
  assert.equal(calls.length,0);
  operation=save();confirm('yes');await operation;
  assert.match($('autoRuntimeStatus').textContent,/监督进程 765 正在运行/);
  $('auto_login_start').checked=false;
  await save();
  assert.deepEqual(calls.map(c=>[c.profile_dir,c.login_start,c.prevent_sleep]),[['Default',true,false],['Default',false,false]]);
  assert.match($('autoRuntimeStatus').textContent,/未开启/);
});

test('06 端口不匹配时恢复原登录项勾选并显示原因',async()=>{
  const {$,save,confirm}=await settings({},true);
  $('auto_login_start').checked=true;
  const operation=save();confirm('yes');await operation;
  assert.equal($('auto_login_start').checked,false);
  assert.match($('autoFeedback').textContent,/5818/);
});

test('06 同名其他安装禁止更改，未加载的本机登录项不显示生效',async()=>{
  const locked=await settings({warning:'其他安装'});
  await locked.save();
  assert.equal(locked.calls.length,0);
  assert.ok(locked.$('autoSaveRuntime').disabled);
  assert.match(locked.$('autoRuntimeStatus').textContent,/其他安装/);
  const own=await settings({login_start:true,loaded:false});
  assert.match(own.$('autoRuntimeStatus').textContent,/尚未加载/);
});

test('后台监督进程未运行时显示原因且允许停用已确认归属的登录项',async()=>{
  const {$,save,calls}=await settings({login_start:true,loaded:true,running:false,supervisor_pid:null,warning:'登录项已注册，上次退出码 78'});
  assert.match($('autoRuntimeStatus').textContent,/78/);
  assert.doesNotMatch($('autoRuntimeStatus').textContent,/正在运行|已生效/);
  assert.equal($('autoSaveRuntime').disabled,false);
  assert.equal($('auto_login_start').disabled,false);
  $('auto_login_start').checked=false;
  await save();
  assert.equal(calls.length,1);
  assert.equal(calls[0].login_start,false);
});
test('区分服务进程和正在运行的监督进程',async()=>{
  const {$}=await settings({login_start:true,loaded:true,running:true,supervisor_pid:765});
  assert.match($('autoRuntimeStatus').textContent,/12345.*监督进程 765 正在运行/);
});
test('旧接口未报告运行状态或缺少监督进程号时给出未核实提示',async()=>{
  for(const extra of [{}, {running:true,supervisor_pid:null}]){
    const {$}=await settings({login_start:true,loaded:true,...extra});
    assert.match($('autoRuntimeStatus').textContent,/待核实/);
    assert.doesNotMatch($('autoRuntimeStatus').textContent,/正在运行|登录启动已生效/);
  }
});
