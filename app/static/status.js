/* A passive refresh checks the bridge only. An explicit check reads the official accounts. */
(() => {
  'use strict';
  const header = document.querySelector('.workspace-header');
  if (!header) return;
  const names = {xhs:'小红书', douyin:'抖音', channels:'视频号'};
  const labels = {
    ready:'后台可用', reload:'需重载', unpaired:'待配对', offline:'未连接',
    verified:'已核实', saved:'待核对', unbound:'待绑定', unverified:'待核实', changed:'账号不符',
    missing:'未开页', closed:'标签失效', login:'待登录', verification:'需验证',
    unreadable:'未读到账号', ambiguous:'多个页面', busy:'服务忙', expired:'核实过期', wrong_profile:'资料不符',
    service:'运行中', disconnected:'连接中断', waiting:'检测中', stale:'需刷新', halted:'已停发'
  };
  const main = document.createElement('div');
  main.className = 'runtime';
  main.innerHTML = `
    <button class="runtime-summary" type="button" aria-expanded="false" aria-controls="runtimeDetails">
      <span class="runtime-narrow">运行状态</span>
      ${Object.entries({service:'服务',bridge:'扩展',...names}).map(([key,title])=>
        `<span class="runtime-item" data-item="${key}"><i></i>${title}<span></span></span>`).join('')}
      <span class="runtime-count"></span>
      <span class="runtime-chevron" aria-hidden="true">⌄</span>
    </button>
    <section id="runtimeDetails" class="runtime-more" hidden>
      <div class="runtime-head"><strong>运行状态</strong><button type="button" data-refresh>核对登录</button></div>
      <div class="runtime-info" role="status"></div>
      ${Object.entries(names).map(([key,title])=>
        `<div class="runtime-account" data-account="${key}">
           <span>${title}</span><b></b><small></small>
           <button type="button" data-manage="${key}">${key==='xhs'?'重新核对':'连接管理'}</button>
           <span class="runtime-meta"></span>
           <span class="runtime-action"></span>
        </div>`).join('')}
      <div class="runtime-halts" hidden></div>
      <p class="runtime-note"></p>
    </section>`;
  header.querySelector('.workspace-title').after(main);
  const find = sel => main.querySelector(sel);
  const summary = find('.runtime-summary');
  const details = find('.runtime-more');
  const verifyBtn = find('[data-refresh]');
  let requestNo=0, lastProfile='', verifying=false, latestHalts={}, expiryTimer;
  function show(open) {
    summary.setAttribute('aria-expanded',String(open));
    details.hidden=!open;
  }
  function paint(data,verified=false) {
    const now=Date.now();
    const service=data?.stale?'stale':data?'service':'disconnected';
    const statuses={service,bridge:data?.bridge||'offline'};
    let expiry=Infinity, pending=0, issues=0, hosted=0;
    const descriptions=[];
    for (const [platform,title] of Object.entries(names)) {
      const current=data?.accounts?.[platform]||{state:'offline'};
      const until=current.expires_at*1000;
      if(until>now)expiry=Math.min(expiry,until);
      const expired=current.expired||!Number.isFinite(until)||until<=now;
      const status=current.state==='verified'&&expired?'expired':current.state;
      statuses[platform]=status;
      // 停发中的平台在汇总和明细里都直接标出来，并给出本人核对后的解除入口。
      const halt=data?.halts?.[platform];
      if (halt) statuses[platform]='halted';
      const row=find('[data-account="'+platform+'"]');
      const identity=[current.name,current.account_id].filter(Boolean).join(' · ');
      row.querySelector('b').textContent=identity||'—';
      row.querySelector('b').title=identity;
      row.querySelector('small').textContent=labels[statuses[platform]]||labels.unverified;
      const counts=data?.activity?.[platform];
      pending+=counts?.pending||0;
      issues+=counts?.issues||0;
      hosted+=counts?.hosted?1:0;
      const activity=counts?`${counts.hosted?'托管中':'未托管'} · 待处理 ${counts.pending} · 异常 ${counts.issues}`:'';
      const stamp=current.checked_at?new Date(current.checked_at*1000).toLocaleString('zh-CN',{hour12:false}):'';
      const last=stamp?`上次核对 ${stamp} · ${labels[current.last_result]||labels.unverified} · ${expired?'已过期':'未过期'}`:'尚未核对';
      const action=status==='expired'?'上次核实结果已过期，请重新核对登录。':current.detail||'';
      row.dataset.status=status;
      row.querySelector('.runtime-meta').textContent=[activity,last].filter(Boolean).join('\n');
      row.querySelector('.runtime-action').textContent=action;
      row.title=[halt?.reason,action].filter(Boolean).join('\n');
      descriptions.push([title,identity,labels[statuses[platform]],activity,last,action].filter(Boolean).join(' '));
    }
    if(expiryTimer)clearTimeout(expiryTimer);
    if(Number.isFinite(expiry)&&typeof setTimeout==='function'){
      expiryTimer=setTimeout(()=>{if(data.profile_dir===state.activeProfile)paint(data);},expiry-now+1);
    }
    const totals=data?.activity?`托管 ${hosted} · 待处理 ${pending} · 异常 ${issues}`:data?.activity===null?'托管状态未知':'';
    find('.runtime-count').textContent=totals;
    find('.runtime-count').dataset.warning=String(issues>0||data?.activity===null);
    const listed=Object.entries(data?.halts||{});
    latestHalts=data?.halts||{};
    const haltBox=find('.runtime-halts');
    haltBox.hidden=!listed.length;
    haltBox.replaceChildren();
    for (const [platform,halt] of listed) {
      // 原因文字按纯文本写入，不当作 HTML 解析。
      const line=document.createElement('p'), title=document.createElement('strong'), button=document.createElement('button');
      title.textContent=names[platform]+'已停发';
      button.type='button'; button.dataset.release=platform; button.textContent='已核对，解除停发';
      button.onclick=()=>release(platform);
      line.append(title, document.createTextNode('：'+(halt.reason||'')), button);
      haltBox.append(line);
    }
    for(const [key,status] of Object.entries(statuses)) {
      const item=find('[data-item="'+key+'"]');
      item.dataset.status=status;
      item.querySelector('span').textContent=labels[status];
    }
    summary.title=['服务 '+labels[service],'扩展 '+labels[statuses.bridge],totals,...descriptions].filter(Boolean).join('\n');
    summary.setAttribute('aria-label',summary.title+'，查看运行状态');
    summary.dataset.warning=String(issues>0||data?.activity===null||Object.values(statuses).some(s=>!['service','ready','verified','unbound'].includes(s)));
    find('.runtime-info').textContent=data?.stale?'工作台账号已切换，请刷新页面。':
      !data?'本机服务未连接，请检查发布助手是否在运行。':
      data.busy?'浏览器正在执行任务，请稍后核对登录。':
      data.bridge==='reload'?'请在当前 Chrome 资料的 chrome://extensions 更新并重载 XHS Bridge 1.4.0，再核对登录。':
      data.bridge==='unpaired'?'请先在右上角连接当前 Chrome 用户资料。':
      data.bridge==='offline'?'请打开对应 Chrome 用户资料，检查 XHS Bridge 连接。':
      data.extension_permissions==='legacy'?'当前 Chrome 里的 XHS Bridge 仍是旧版权限（可读取 Cookie）。请在 chrome://extensions 移除旧扩展后，重新加载新版 XHS Bridge。':
      (data.profile_dir+' · 已连接后台扩展');
    find('.runtime-note').textContent='只读取当前工作室已打开的官方页面。原标签失效时，仅在唯一页面与原账号 ID 一致时恢复关联。核实结果 1 分钟内有效，发布前会再次核对。';
    if(data?.profile_dir===state.activeProfile)window.platformWorkspace?.syncLoginStatus?.(data,verified);
  }
  async function refresh(verify=false) {
    const profile=state.activeProfile;
    if (verifying && lastProfile===profile) return;
    const seq=++requestNo;
    if (profile!==lastProfile) { lastProfile=profile;paint({stale:true}); }
    verifying=verify;
    verifyBtn.disabled=verify;
    verifyBtn.textContent=verify?'核对中…':'核对登录';
    try {
      const response=await fetch('/api/platforms/runtime',{
        method:'POST',headers:{'Content-Type':'application/json'},
        body:JSON.stringify({verify,workspace_profile:profile}),signal:AbortSignal.timeout(verify?45000:10000)
      });
      if (!response.ok) throw Error();
      const data=await response.json();
      if (seq!==requestNo||profile!==state.activeProfile) return;
      if(data.profile_dir!==profile){paint({stale:true});return;}
      paint(data,verify);
      return data;
    } catch (error) {
      if (seq===requestNo && profile===state.activeProfile) {
        paint(null);
        if(error.name==='TimeoutError')find('.runtime-info').textContent='服务响应超时，核对未完成，请稍后重试。';
      }
    } finally {
      if (seq===requestNo) { verifying=false;verifyBtn.disabled=false;verifyBtn.textContent='核对登录'; }
    }
  }
  async function release(platform) {
    // 解除停发只由本人点击触发：先确认已在官方页面核对处理，再明确提交。
    const halt=latestHalts[platform];
    if (!halt || lastProfile!==state.activeProfile) return;
    const records=halt.review_count ? '请逐条核对本平台 '+halt.review_count+' 条待核实记录（同一作品可能有多条记录）。\n' : '';
    if (!window.confirm(records+'请确认已在官方页面核对处理：\n'+(halt?.reason||'')+'\n\n解除后，该平台的新任务可以继续提交；原任务和素材占用将保留，不会自动重发。')) return;
    try {
      const response=await fetch('/api/platforms/halt-release',{
        method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({platform,confirmed:true,workspace_profile:lastProfile,review_key:halt.review_key})
      });
      if (!response.ok) throw Error((await response.json().catch(()=>({}))).error||'解除停发失败，请稍后重试');
      await refresh();
    } catch (error) {
      find('.runtime-note').textContent=error.message||'解除停发失败，请稍后重试';
    }
  }
  summary.onclick=()=>{show(details.hidden);if (!details.hidden)refresh();};
  verifyBtn.onclick=()=>refresh(true);
  main.querySelectorAll('[data-manage]').forEach(button=>button.onclick=()=>{
    if (button.dataset.manage==='xhs') return refresh(true);
    show(false);
    window.platformWorkspace.select(button.dataset.manage);
  });
  document.addEventListener('click',e=>{if (!main.contains(e.target))show(false);});
  document.addEventListener('keydown',e=>{if(e.key==='Escape'&&!details.hidden){show(false);summary.focus();}});
  document.addEventListener('visibilitychange',()=>{if(!document.hidden)refresh();});
  window.runtimeStatus={refresh};
  setInterval(()=>{if(!document.hidden)refresh();},30000);
  refresh();
})();
