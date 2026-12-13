/* A passive refresh checks the bridge only. An explicit check reads the official accounts. */
(() => {
  'use strict';
  const header = document.querySelector('.workspace-header');
  if (!header) return;
  const names = {xhs:'小红书', douyin:'抖音', channels:'视频号'};
  const labels = {
    ready:'后台可用', reload:'需重载', unpaired:'待配对', offline:'未连接',
    verified:'已核实', saved:'已绑定', unbound:'待绑定', unverified:'待核实', changed:'账号已变',
    service:'运行中', disconnected:'连接中断', waiting:'检测中', stale:'需刷新'
  };
  const main = document.createElement('div');
  main.className = 'runtime';
  main.innerHTML = `
    <button class="runtime-summary" type="button" aria-expanded="false" aria-controls="runtimeDetails">
      <span class="runtime-narrow">运行状态</span>
      ${Object.entries({service:'服务',bridge:'扩展',...names}).map(([key,title])=>
        `<span class="runtime-item" data-item="${key}"><i></i>${title}<span></span></span>`).join('')}
      <span class="runtime-chevron" aria-hidden="true">⌄</span>
    </button>
    <section id="runtimeDetails" class="runtime-more" hidden>
      <div class="runtime-head"><strong>运行状态</strong><button type="button" data-refresh>核对登录</button></div>
      <div class="runtime-info" role="status"></div>
      ${Object.entries(names).map(([key,title])=>
        `<div class="runtime-account" data-account="${key}">
           <span>${title}</span><b></b><small></small>
           <button type="button" data-manage="${key}">${key==='xhs'?'刷新账号':'连接管理'}</button>
        </div>`).join('')}
      <p class="runtime-note"></p>
    </section>`;
  header.querySelector('.workspace-title').after(main);
  const find = sel => main.querySelector(sel);
  const summary = find('.runtime-summary');
  const details = find('.runtime-more');
  const verifyBtn = find('[data-refresh]');
  let requestNo=0, lastCheck=null, lastProfile='', verifying=false;
  function show(open) {
    summary.setAttribute('aria-expanded',String(open));
    details.hidden=!open;
  }
  function paint(data,verified=false) {
    const now=Date.now();
    if (verified && !data.busy) lastCheck={data,time:now};
    if (!data || data.bridge!=='ready' || data.profile_dir!==lastCheck?.data.profile_dir) lastCheck=null;
    const service=data?.stale?'stale':data?'service':'disconnected';
    const statuses={service,bridge:data?.bridge||'offline'};
    const instant=lastCheck&&now-lastCheck.time<60000;
    const descriptions=[];
    for (const [platform,title] of Object.entries(names)) {
      const current=data?.accounts?.[platform]||{state:'offline'};
      const previous=instant&&lastCheck.data.accounts[platform];
      const status=current.state==='saved' && previous && previous.key===current.key
        ? previous.state : current.state;
      statuses[platform]=status;
      const row=find('[data-account="'+platform+'"]');
      row.querySelector('b').textContent=current.name||'—';
      row.querySelector('b').title=current.name||'';
      row.querySelector('small').textContent=labels[status];
      row.title=current.detail||'';
      descriptions.push(title+' '+(current.name||'')+' '+labels[status]);
    }
    for(const [key,status] of Object.entries(statuses)) {
      const item=find('[data-item="'+key+'"]');
      item.dataset.status=status;
      item.querySelector('span').textContent=labels[status];
    }
    summary.title=['服务 '+labels[service],'扩展 '+labels[statuses.bridge],...descriptions].join('\n');
    summary.setAttribute('aria-label',summary.title+'，查看运行状态');
    summary.dataset.warning=String(Object.values(statuses).some(s=>['offline','unverified','changed','stale','reload','disconnected'].includes(s)));
    find('.runtime-info').textContent=data?.stale?'工作台账号已切换，请刷新页面。':
      !data?'本机服务未连接，请检查发布助手是否在运行。':
      data.busy?'浏览器正在执行任务，请稍后核对登录。':
      data.bridge==='reload'?'扩展缺少后台能力，请在 Chrome 中重新加载 XHS Bridge。':
      data.bridge==='unpaired'?'请先在右上角连接当前 Chrome 用户资料。':
      data.bridge==='offline'?'请打开对应 Chrome 用户资料，检查 XHS Bridge 连接。':
      (data.profile_dir+' · 已连接后台扩展');
    find('.runtime-note').textContent=(instant?'最近核对 '+new Date(lastCheck.time).toLocaleTimeString('zh-CN',{hour12:false})+'。':'')+
      '“已绑定”为保存的账号。点击“核对登录”读取官方页面，发布前会再次核对。';
  }
  async function refresh(verify=false) {
    const profile=state.activeProfile;
    if (verifying && lastProfile===profile) return;
    const seq=++requestNo;
    if (profile!==lastProfile) { lastProfile=profile;lastCheck=null; }
    verifying=verify;
    verifyBtn.disabled=verify;
    verifyBtn.textContent=verify?'核对中…':'核对登录';
    try {
      const response=await fetch('/api/platforms/runtime',{
        method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({verify}),signal:AbortSignal.timeout(verify?45000:10000)
      });
      if (!response.ok) throw Error();
      const data=await response.json();
      if (seq!==requestNo||profile!==state.activeProfile) return;
      paint(data.profile_dir===profile?data:{stale:true},verify);
    } catch {
      if (seq===requestNo && profile===state.activeProfile) paint(null);
    } finally {
      if (seq===requestNo) { verifying=false;verifyBtn.disabled=false;verifyBtn.textContent='核对登录'; }
    }
  }
  summary.onclick=()=>{show(details.hidden);if (!details.hidden)refresh();};
  verifyBtn.onclick=()=>refresh(true);
  main.querySelectorAll('[data-manage]').forEach(button=>button.onclick=()=>{
    show(false);
    if (button.dataset.manage==='xhs') document.getElementById('accountSyncBtn').click();
    else window.platformWorkspace.select(button.dataset.manage);
  });
  document.addEventListener('click',e=>{if (!main.contains(e.target))show(false);});
  document.addEventListener('keydown',e=>{if(e.key==='Escape'&&!details.hidden){show(false);summary.focus();}});
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh();});
  window.runtimeStatus={refresh};
  setInterval(()=>{if(!document.hidden)refresh();},30000);
  refresh();
})();
