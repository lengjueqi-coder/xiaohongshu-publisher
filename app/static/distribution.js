/* Optional vision, durable batch records, and daily multi-platform intake. */
(() => {
  'use strict';
  const $=id=>document.getElementById(id),names={xhs:'小红书',douyin:'抖音',channels:'视频号'};
  const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  let data=null,loadedProfile='',personaPlatform='douyin';
  const status={paused:'待确认',queued:'等待执行',running:'后台执行中',preparing:'正在上传填写',verified:'已核对，未提交',submitting:'提交阶段',submitted:'已提交，最终结果待核实',published:'已核实发布',scheduled:'已核实定时',failed:'提交前失败',unknown:'提交结果待核实',attention:'需要处理',cancelled:'已取消'};
  async function request(path,body){const r=await fetch(path,{method:body?'POST':'GET',headers:body?{'Content-Type':'application/json'}:{},body:body?JSON.stringify({profile_dir:state.activeProfile,...body}):undefined});const value=await r.json();if(!r.ok||value.error)throw Error(value.error||'操作失败');return value;}
  function feedback(message){$('distMessage').textContent=message;log(message);}
  function section(id,parent,html,first=false){let node=$(id);if(!node){node=document.createElement('section');node.id=id;node.className='card dist-card';node.innerHTML=html;first?parent.prepend(node):parent.append(node);}return node;}
  section('visionSettings',$('pageSettings'),`<div class="card-head"><h2>可选 · AI 识图与视频抽帧</h2></div><p>开启“识图辅助写文案”时才调用；未配置也可以正常手动填写。所选图片或抽样视频画面会发送给你配置的模型服务。</p><div class="dist-grid"><label>服务商<select id="visionProvider"><option value="openai">OpenAI</option><option value="doubao">豆包 / 火山方舟</option><option value="qwen">千问 / 百炼</option><option value="gemini">Gemini</option><option value="custom">自定义兼容服务</option></select></label><label>接口协议<select id="visionProtocol"><option value="openai">OpenAI Chat Completions</option><option value="responses">OpenAI Responses</option><option value="gemini">Gemini 原生 generateContent</option></select></label><label>API 基础地址<input id="visionBase" type="url" placeholder="https://服务地址/v1"></label><label>视觉模型 ID<input id="visionModel" placeholder="填写具有识图能力的模型或推理接入点 ID"></label><label>API Key<input id="visionKey" type="password" autocomplete="off" placeholder="已保存可留空"></label><label>最多采样几张<input id="visionCount" type="number" min="1" max="12" value="6"></label></div><div class="dist-actions"><button id="visionSave" class="primary">保存识图配置</button><button id="visionTest">测试视觉模型（少量计费）</button><button id="visionClear">清除识图密钥</button></div><p id="visionStatus" role="status"></p>`);
  section('dailyDistribution',$('pageAutomation'),`
    <div class="card-head"><h2>文件夹分发</h2><button id="distRefresh">重新读取规则</button></div>
    <div class="dist-actions" role="group" aria-label="文件夹分发方式">
      <button id="distDailyTab" class="primary" aria-pressed="true">每日托管</button>
      <button id="distBatchTab" aria-pressed="false">手动批量</button>
      <button id="distRecords">查看分发记录</button>
    </div>
    <p id="distState" role="status"></p>
    <div class="dist-grid">
      <div class="dist-wide" style="display:flex;align-items:end;gap:10px">
        <label style="flex:1;min-width:0">素材根目录<input id="distRoot" placeholder="选择年份、月份、日期或客户文件夹"></label>
        <button id="distChooseRoot" class="ghost">选择文件夹</button>
      </div>
      <label>选择顺序<select id="distOrder"><option value="sequential">按文件夹顺序</option><option value="latest">最新素材优先</option></select></label>
      <label>素材类型<select id="distKind"><option value="all">图文和视频分开发</option><option value="image">只发图文</option><option value="video">只发视频</option></select></label>
      <label>文件夹关键词（可选）<input id="distKeyword" placeholder="留空扫描全部客户"></label>
      <label id="distMaxLabel">每组最多图片<input id="distMaxImages" type="number" min="1" max="18" value="9"></label>
      <label>每天几组<select id="distCount"><option value="1">1 组</option><option value="2">2 组</option></select></label>
      <label>北京时间（逗号分隔）<input id="distTimes" placeholder="12:00, 21:00"></label>
      <label id="distModeLabel">运行方式<select id="distMode"><option value="review">只生成草稿，由我确认</option><option value="automatic">全自动提交官方定时发布</option></select></label>
      <label id="distBatchLabel">本次制作条数<input id="distBatchCount" type="number" min="1" max="15" value="15"></label>
      <label>文案来源<select id="distCopyMode"><option value="ai">根据账号画像生成 AI 文案</option><option value="fixed">固定文案</option><option value="sidecar">读取素材目录的发布文案.json</option></select></label>
      <label class="dist-wide" id="distFixedTitleLabel">固定标题<input id="distFixedTitle" placeholder="可使用 {客户名} 或 {文件名}，替换后最多 20 字"></label>
      <label class="dist-wide" id="distFixedContentLabel">固定正文<textarea id="distFixedContent" rows="3" maxlength="1000" placeholder="三个平台共用同一份文案。标题和正文均留空时沿用工作台固定模板"></textarea></label>
      <label class="dist-wide">固定话题（逗号分隔）<input id="distTags" placeholder="同步抖音最多 5 个"></label>
      <details class="dist-wide" id="distCustomTimes"><summary>逐条指定北京时间（可选）</summary>
        <label>一行一个，留空按上方时间自动排期<textarea id="distBatchTimes" rows="3" placeholder="2027-01-03 12:00"></textarea></label>
      </details>
    </div>
    <div class="dist-actions">${Object.entries(names).map(([p,n])=>`<label><input type="checkbox" data-dist-target="${p}">${n}</label>`).join('')}
      <label id="distVisionLabel"><input id="distVision" type="checkbox">将图片或视频抽帧发给识图模型辅助写文案</label>
    </div>
    <p>优先使用精修目录，每个视频单独一条。保存不足 1 分钟的文件稍后再选，已发布的平台会跳过。各平台沿用发布页的专属设置。</p>
    <div id="distDailyControls" class="dist-actions">
      <button id="distSave" class="primary">保存规则及当前平台设置</button>
      <button id="distBuild">预览已保存规则（1 组）</button>
      <button id="distEnable" class="primary">启用已保存的计划</button>
      <button id="distPause">暂停计划</button>
    </div>
    <div class="dist-actions">
      <label>单次时段（留空=本次立即）<input id="distOneTime" placeholder="2027-01-01 12:00"></label>
      <button id="distRunOnce" class="primary">按规则仅执行一组</button>
    </div>
    <p class="muted">“仅执行一组”不会启用每日计划，只把一组素材交给同一套上传、核对、提交和回查流程，执行完即停。</p>
    <div id="distBatchControls">
      <p>接下来 14 天按空余时间排期，每天 2 组可在约 8 天内安排 15 条。预览仅保存在本机，确认后才会上传并提交。</p>
      <div class="dist-actions"><button id="distBuildMany" class="primary">生成批量预览</button></div>
    </div>
    <p id="distMessage" role="status"></p>`,true);
  section('distributionPersona',$('pageProfile'),`<div class="card-head"><h2>跨平台账号补充定位</h2></div><p>默认沿用当前小红书已保存画像。这里可补充行业、优势、服务边界和禁写内容；只有点击确认保存才会用于以后生成。</p><label>平台<select id="distPersonaPlatform">${Object.entries(names).map(([p,n])=>`<option value="${p}">${n}</option>`).join('')}</select></label><textarea id="distPersonaBrief" rows="9" maxlength="40000" placeholder="可以填写较长的账号介绍、受众、优势、口吻、禁写内容"></textarea><label>行业资料搜索关键词<input id="distResearchQuery" placeholder="填写行业和想补充的知识点"></label><div class="dist-actions"><button id="distResearch">搜索资料并生成待确认建议</button><button id="distPersonaSave" class="primary">确认并保存账号定位</button></div><div id="distResearchResult"></div>`);
  const dialog=document.createElement('dialog');
  dialog.id='distributionRecords';
  dialog.innerHTML=`<header><h2>分发记录</h2><button id="distClose">关闭</button></header>
    <p id="distReviewMessage" role="status">提交结果不明时，先到对应平台作品管理核实。</p>
    <div class="dist-actions" id="distReview">
      <label><input type="checkbox" id="distSelectAll">全选本批预览</label>
      <button class="primary" id="distApprove">确认所选并提交</button>
      <button id="distReviewClose">查看全部记录</button>
    </div>
    <div id="distRecordList"></div>`;
  document.body.append(dialog);
  $('distClose').onclick=()=>dialog.close();
  const quick=document.createElement('button');quick.textContent='分发记录';quick.className='ghost';quick.type='button';quick.onclick=showRecords;$('automationAlertBtn').after(quick);
  function visionControls(parent,id,inline=false){if($(id))return null;const node=document.createElement(inline?'span':'div');node.id=id;node.className=inline?'vision-inline':'vision-controls';node.innerHTML=inline?'<label><input type="checkbox" data-vision-use>AI 识图写文案</label><span class="vision-tools" hidden><button type="button" data-vision-generate>依据素材生成</button><button type="button" data-vision-settings>配置识图 API</button><small data-vision-result></small></span>':'<label><input type="checkbox" data-vision-use>AI 识图辅助写文案</label><button type="button" data-vision-generate>依据素材和账号画像生成</button><button type="button" data-vision-settings>配置识图 API</button><small data-vision-result></small>';parent.append(node);const toggle=node.querySelector('[data-vision-use]'),tools=node.querySelector('.vision-tools'),storageKey=inline?'xhs.visionAssist':'xhs.platformVisionAssist';toggle.checked=localStorage.getItem(storageKey)==='1';const sync=()=>{if(tools)tools.hidden=!toggle.checked;localStorage.setItem(storageKey,toggle.checked?'1':'0');};toggle.onchange=sync;sync();node.querySelector('[data-vision-settings]').onclick=()=>{showView('settings');$('visionSettings').scrollIntoView({block:'start'});};node.querySelector('[data-vision-generate]').onclick=()=>generate(node,id==='xhsVision');return node;}
  function attach(){const group=document.querySelector('.mp-upload');if(group)visionControls(group,'platformVision');const host=document.querySelector('#imagePanel .foot-left');const node=host?visionControls(host,'xhsVision',true):null;if(node)node.hidden=$('aiCopyChk')?.checked===false;}
  document.addEventListener('ai-copy-change',e=>{const node=$('xhsVision');if(node)node.hidden=!e.detail;});
  attach();
  async function generate(host,xhs){if(xhs&&$('aiCopyChk')&&!$('aiCopyChk').checked){log('AI 文案已关闭，未调用识图模型。');return;}const btn=host.querySelector('[data-vision-generate]');btn.disabled=true;const message=host.querySelector('[data-vision-result]');const origin=state.activeProfile;try{const material=xhs?{files:currentPayload().images}:platformWorkspace.getMaterial();const source=xhs?currentPayload():null;message.textContent='正在读取素材并生成，当前文案保持到结果返回…';const r=await request('/api/vision/generate',{files:material.files,platform:xhs?'xhs':platformWorkspace.active,use_vision:host.querySelector('[data-vision-use]').checked,notes:$('notes')?.value||'',tags:source?.tags||[]});if(origin!==state.activeProfile)throw Error('账号已切换，未替换新账号的文案');if(xhs){$('titleInput').value=r.copy.title;$('contentInput').value=r.copy.content;$('contentCount').textContent=r.copy.content.length;$('titleInput').dispatchEvent(new Event('input',{bubbles:true}));$('contentInput').dispatchEvent(new Event('input',{bubbles:true}));}else platformWorkspace.applyCopy(r.copy);message.textContent=r.copy.coverage+'；请确认文案事实。';log(JSON.stringify({素材观察:r.copy.observations||[],待确认:r.copy.uncertainties||[]}));}catch(e){message.textContent=e.message;log(e.message);}finally{btn.disabled=false;}}
  let batchMode=false, review=null, approving=false, lastRender='';
  const visibilityLabel=v=>({public:'公开',private:'仅自己可见',friends:'好友可见'}[v]||v||'公开');
  function officialEvidence(s){
    const result=s.result||{};
    const workId=result.work_id||result.note_id;
    let url='';
    try{
      const u=new URL(result.url);
      if(u.protocol==='https:'&&/(^|\.)(xiaohongshu\.com|douyin\.com|weixin\.qq\.com|weixin\.com|xhslink\.com)$/.test(u.hostname))url=u.href;
    } catch {}
    return [workId?'作品 ID '+esc(workId):'',url?`<a target="_blank" rel="noopener noreferrer" href="${esc(url)}">打开官方作品</a>`:''].filter(Boolean).join(' · ');
  }
  function payloadFor(s){return s?.payload?.payload||s?.payload||{};}
  function summary(b){
    const p=payloadFor(b.steps[0]), files=p.images?.length?p.images:p.files||[];
    const video=p.video_path||(p.media_type==='video'?files[0]:'');
    const source=b.source||{};
    const material=video?'视频 · '+esc((source.files?.[0]||video).split('/').pop()):files.length+' 张图片';
    const coverPath=p.cover||source.cover||'';
    const cover=video&&coverPath?'<p>已识别独立封面 '+esc(coverPath.split('/').pop())+'。会随视频上传并在官方封面弹窗裁剪确认；回读不一致会停止，不会用默认帧顶替。</p>':'';
    const thumbs=video?'':files.map(path=>`<a href="/api/image?path=${encodeURIComponent(path)}" target="_blank" rel="noopener"><img src="/api/image/thumb?path=${encodeURIComponent(path)}" alt="${esc(path.split('/').pop())}" loading="lazy" style="width:60px;height:60px;object-fit:cover;border-radius:6px"></a>`).join('');
    return `<p>${esc(source.name||p.folder_name||'')}${source.name||p.folder_name?' · ':''}${material} · ${p.schedule_time?'北京时间 '+esc(p.schedule_time.replace('T',' ')):'立即发布'}</p>${cover}
      ${thumbs?`<div style="display:flex;flex-wrap:wrap;gap:5px">${thumbs}</div>`:''}
      <p style="white-space:pre-wrap;overflow-wrap:anywhere">${esc(p.content)}</p>
      <p>${(p.tags||[]).map(t=>'#'+esc(t)).join(' ')}</p>`;
  }
  function stepRow(b,s){
    const p=payloadFor(s);
    const buttons=['submitted','unknown','scheduled'].includes(s.state)
      ?`<button data-check="${esc(b.id)}" data-platform="${s.platform}">读取官方作品结果</button>
        <button data-resolve="${esc(b.id)}" data-platform="${s.platform}" data-state="published">已在官方确认发布</button>
        ${s.state==='scheduled'?'':`<button data-resolve="${esc(b.id)}" data-platform="${s.platform}" data-state="scheduled">已在官方确认定时</button>`}
        ${s.state==='unknown'?`<button data-resolve="${esc(b.id)}" data-platform="${s.platform}" data-state="not_received">已核实官方未接收</button>`:''}`:'';
    const account=s.binding?.account||s.binding?.account_id||'未识别';
    const evidence=officialEvidence(s);
    return `<div class="dist-step"><strong>${names[s.platform]} · ${esc(account)} · ${esc(visibilityLabel(p.visibility))} · ${esc(b.state==='paused'&&s.state==='queued'?'未提交':status[s.state]||s.state)}</strong>
      ${p.short_title&&s.platform==='channels'&&p.media_type==='video'?'<p>短标题 · '+esc(p.short_title)+'</p>':''}
      ${s.message?'<p>'+esc(s.message)+'</p>':''}${evidence?'<p>'+evidence+'</p>':''}${buttons}</div>`;
  }
  function syncApproval(){
    const choices=[...$('distRecordList').querySelectorAll('[data-approve]')], count=choices.filter(e=>e.checked).length;
    $('distSelectAll').checked=!!count&&count===choices.length;
    $('distSelectAll').indeterminate=count>0&&count<choices.length;
    $('distSelectAll').disabled=approving||!choices.length;
    $('distApprove').disabled=approving||!count;
    $('distApprove').textContent=approving?'正在提交…':`确认所选 ${count} 条并提交`;
    for(const e of choices)e.disabled=approving;
  }
  function renderRecords(){
    if(!data)return;
    const batches=review?review.ids.map(id=>data.batches.find(b=>b.id===id)).filter(Boolean):data.batches;
    $('distReview').style.display=review?'':'none';
    const key=JSON.stringify([review?.ids,batches.map(b=>[b.id,b.state,b.updated_at,b.message,b.steps.map(s=>[s.state,s.updated_at,s.message,s.result])])]);
    if(key===lastRender)return;
    lastRender=key;
    $('distRecordList').innerHTML=batches.length?batches.map((b,i)=>{
      const title=payloadFor(b.steps[0]).title||'分发任务';
      const box=review&&b.state==='paused'?`<input type="checkbox" data-approve="${esc(b.id)}" aria-label="确认第 ${i+1} 条" ${review.selected.has(b.id)?'checked':''}>`:'';
      const details=b.state==='paused'?summary(b):`<details><summary>查看素材和文案</summary>${summary(b)}</details>`;
      const retry=!review&&['attention','paused'].includes(b.state)?`<button data-resume="${esc(b.id)}">${b.state==='paused'?'确认本条并发布':'继续尚未提交的平台'}</button>`:'';
      const cancel=['attention','paused'].includes(b.state)&&b.steps.every(s=>!['submitted','unknown','submitting','published','scheduled'].includes(s.state))?`<button data-cancel="${esc(b.id)}">取消未提交任务</button>`:'';
      return `<article class="dist-record"><header><strong>${box} ${review?(i+1)+'. ':''}${esc(title)}</strong><span>${esc(status[b.state]||b.state)}</span></header>
        <small>${esc(b.id.slice(0,8))} · ${new Date(b.created_at*1000).toLocaleString()}</small>
        <p>${esc(b.message)}</p>${details}${b.steps.map(s=>stepRow(b,s)).join('')}${retry}${cancel}</article>`;
    }).join(''):'暂无分发任务。';
    syncApproval();
  }
  function layout(){
    const fixed=$('distCopyMode').value==='fixed';
    for(const [id,visible] of Object.entries({
      distDailyControls:!batchMode, distBatchControls:batchMode, distModeLabel:!batchMode,
      distBatchLabel:batchMode, distCustomTimes:batchMode, distFixedTitleLabel:fixed,
      distFixedContentLabel:fixed, distVisionLabel:$('distCopyMode').value==='ai',
      distMaxLabel:$('distKind').value!=='video'
    }))$(id).style.display=visible?'':'none';
    for(const [id,current] of [['distDailyTab',!batchMode],['distBatchTab',batchMode]]){
      $(id).classList.toggle('primary',current);
      $(id).setAttribute('aria-pressed',String(current));
    }
  }
  function fill(c){
    $('distRoot').value=c.root_path;
    $('distCount').value=c.daily_count;
    $('distTimes').value=c.times.join(', ');
    $('distMode').value=c.mode;
    $('distCopyMode').value=c.copy_mode;
    $('distMaxImages').value=c.max_images;
    $('distTags').value=c.tags.join(', ');
    $('distVision').checked=c.use_vision;
    $('distOrder').value=c.order||'sequential';
    $('distKind').value=c.kind||'all';
    $('distKeyword').value=c.keyword||'';
    $('distFixedTitle').value=c.fixed_title||'';
    $('distFixedContent').value=c.fixed_content||'';
    $('distBatchTimes').value='';
    document.querySelectorAll('[data-dist-target]').forEach(e=>e.checked=c.targets.includes(e.dataset.distTarget));
    layout();
  }
  let loadId=0;
  async function load(force=false){
    const origin=state.activeProfile,seq=++loadId;
    if(loadedProfile!==origin){review=null;data=null;lastRender='';$('distRecordList').replaceChildren();dialog.close();}
    try {
      const value=await request('/api/distribution?profile_dir='+encodeURIComponent(origin));
      if(origin!==state.activeProfile||seq!==loadId)return false;
      data=value;
      const c=data.plan.config;
      if(force||loadedProfile!==origin){
        if(loadedProfile!==origin)batchMode=false;
        fill(c);
        const v=data.vision;
        $('visionProvider').value=v.provider;
        $('visionProtocol').value=v.protocol;
        $('visionBase').value=v.base_url;
        $('visionModel').value=v.model;
        $('visionCount').value=v.max_images;
        $('distPersonaBrief').value=data.personas[personaPlatform]?.brief||'';
        loadedProfile=origin;
      }
      $('visionKey').placeholder=data.vision.has_key?'密钥已保存，留空保持':'尚未配置密钥';
      const identities=(c.targets||[]).map(t=>[names[t],c.account_names?.[t]].filter(Boolean).join(' · ')).join('，');
      $('distState').textContent=(c.enabled?'每日计划运行中':'每日计划已暂停')+(c.root_path?' · '+identities+' · '+c.times.join(' / '):'')+(data.plan.error?' · '+data.plan.error:'');
      $('visionStatus').textContent=data.vision.video_frames_available?'支持图片识别与视频抽帧识别':'支持图片识别，视频抽帧组件尚未安装';
      renderRecords();
      return true;
    } catch(e){if(origin===state.activeProfile)feedback(e.message);return false;}
  }
  async function showRecords(){
    review=null;lastRender='';
    $('distReviewMessage').textContent='状态不明时，请先到对应平台作品管理核实。';
    if(await load()&&!dialog.open)dialog.showModal();
  }
  const split=v=>v.split(/[,，\n#]+/).map(x=>x.trim()).filter(Boolean);
  function readPlan(){
    return {
      root_path:$('distRoot').value.trim(),daily_count:Number($('distCount').value),
      times:split($('distTimes').value),mode:batchMode?'review':$('distMode').value,
      copy_mode:$('distCopyMode').value,max_images:Number($('distMaxImages').value),
      tags:split($('distTags').value),use_vision:$('distCopyMode').value==='ai'&&$('distVision').checked,
      targets:[...document.querySelectorAll('[data-dist-target]:checked')].map(e=>e.dataset.distTarget),
      platform_settings:platformWorkspace.getSettings(),xhs_settings:currentPayload(),
      order:$('distOrder').value,kind:$('distKind').value,keyword:$('distKeyword').value.trim(),
      fixed_title:$('distFixedTitle').value.trim(),fixed_content:$('distFixedContent').value.trim(),
      batch_times:batchMode?split($('distBatchTimes').value):[]
    };
  }
  async function action(button,fn){
    button.disabled=true;
    try{await fn();}catch(e){feedback(e.message);if(dialog.open)$('distReviewMessage').textContent=e.message;}
    finally{button.disabled=false;}
  }
  async function openBatch(root,targets,order){
    const origin=state.activeProfile;
    showView('automation');
    if(!data||loadedProfile!==origin)await load();
    if(!data||origin!==state.activeProfile||loadedProfile!==origin)return;
    const c=data.plan.config;
    batchMode=true;
    const selected=Array.isArray(targets)&&targets.length?targets:c.targets;
    const times=c.times.length===2?c.times:(c.times[0]==='12:00'?['12:00','21:00']:['12:00',c.times[0]].sort());
    fill({...c,root_path:root||c.root_path,targets:selected,order:order||c.order,daily_count:2,times});
    $('distBatchCount').value='15';
    $('distMessage').textContent='本次批量操作不会更改每日计划。';
    $('dailyDistribution').scrollIntoView({block:'start'});
  }
  $('distCopyMode').onchange=layout;
  $('distKind').onchange=layout;
  $('distCount').onchange=()=>{
    const times=split($('distTimes').value);
    if($('distCount').value==='2'&&times.length===1)$('distTimes').value=[times[0],times[0]==='12:00'?'21:00':'12:00'].sort().join(', ');
    if($('distCount').value==='1'&&times.length===2)$('distTimes').value=times[0];
  };
  $('distDailyTab').onclick=()=>{if(batchMode&&data){batchMode=false;fill(data.plan.config);$('distMessage').textContent='';}};
  $('distBatchTab').onclick=()=>{
    if(!batchMode){
      batchMode=true;
      $('distCount').value='2';$('distCount').onchange();
      layout();$('distMessage').textContent='仅制作待确认预览，不会更改每日计划。';
    }
  };
  $('distChooseRoot').onclick=e=>action(e.target,async()=>{
    const origin=state.activeProfile;
    const chosen=await request('/api/choose-folder',{});
    if(chosen.path&&origin===state.activeProfile)$('distRoot').value=chosen.path;
  });
  $('distSave').onclick=e=>action(e.target,async()=>{
    await request('/api/distribution/plan-save',{config:readPlan()});
    await load(true);feedback('规则已保存，尚未启用。');
  });
  $('distBuild').onclick=e=>action(e.target,async()=>{
    await request('/api/distribution/plan-build',{});await showRecords();feedback('已制作一组固定素材的预览，未上传发布。');
  });
  $('distEnable').onclick=e=>action(e.target,async()=>{
    const c=data?.plan.config;
    if(!c?.root_path)throw Error('请先保存每日计划。');
    const ids=c.targets.map(p=>[names[p],c.account_names?.[p]||'需重新绑定'].join(' · '));
    if(!confirm(['启用已保存的每日规则？',c.root_path,ids.join('，'),'北京时间 '+c.times.join('、'),
        c.mode==='automatic'?'全自动会实际提交给平台。':'仅制作草稿，仍需逐条确认。'].join('\n')))return;
    await request('/api/distribution/plan-enable',{enabled:true});await load();feedback('每日计划已启用。');
  });
  $('distPause').onclick=e=>action(e.target,async()=>{
    await request('/api/distribution/plan-enable',{enabled:false});await load();feedback('已暂停新内容制作。已交给官方的定时内容需在官方取消。');
  });
  $('distRefresh').onclick=()=>load(true);
  $('distRunOnce').onclick=e=>action(e.target,async()=>{
    const c=data?.plan.config;
    if(!c?.root_path)throw Error('请先选择素材文件夹并保存规则。');
    const slot=$('distOneTime').value.trim();
    const accounts=(c.targets||[]).map(t=>[names[t],c.account_names?.[t]||'需重新绑定'].join(' · ')).join('，');
    if(!confirm(['按已保存规则只执行一组？',c.root_path,accounts,slot?'北京时间 '+slot:'本次立即执行',
        '只会选 1 组素材，三平台共用同一份文案；执行完不会启用每日计划。'].join('\n')))return;
    feedback('正在按规则选材、生成和提交这一组…');
    await request('/api/distribution/plan-run-once',{slot});
    await showRecords();
  });
  $('distRecords').onclick=showRecords;
  $('distBuildMany').onclick=e=>action(e.target,async()=>{
    const origin=state.activeProfile, config=readPlan(), count=Number($('distBatchCount').value);
    if(!Number.isInteger(count)||count<1||count>15)throw Error('每次可制作 1～15 条预览');
    feedback('正在处理素材和文案，草稿会逐条保存到分发记录…');
    const result=await request('/api/distribution/build-many',{config,count});
    if(origin!==state.activeProfile)return;
    const ids=result.batches.map(b=>b.id);
    review={origin,ids,selected:new Set(ids)};
    lastRender='';
    ++loadId;
    data={...data,batches:result.batches};
    $('distReviewMessage').textContent=result.message;
    feedback(result.message);
    renderRecords();
    if(!dialog.open)dialog.showModal();
  });
  $('distReviewClose').onclick=showRecords;
  $('distSelectAll').onchange=e=>{
    if(!review)return;
    for(const box of $('distRecordList').querySelectorAll('[data-approve]')){
      box.checked=e.target.checked;
      if(box.checked)review.selected.add(box.dataset.approve);else review.selected.delete(box.dataset.approve);
    }
    syncApproval();
  };
  $('distRecordList').onchange=e=>{
    if(!review||!e.target.dataset.approve)return;
    if(e.target.checked)review.selected.add(e.target.dataset.approve);else review.selected.delete(e.target.dataset.approve);
    syncApproval();
  };
  $('distApprove').onclick=async()=>{
    if(approving||!review||review.origin!==state.activeProfile)return;
    const ids=[...$('distRecordList').querySelectorAll('[data-approve]:checked')].map(e=>e.dataset.approve);
    if(!ids.length)return;
    const rows=ids.map(id=>data.batches.find(b=>b.id===id));
    const details=rows.map(b=>{
      const p=payloadFor(b.steps[0]);
      const platforms=b.steps.map(s=>names[s.platform]+' '+(s.binding.account||s.binding.account_id)).join('、');
      return [p.schedule_time||'立即发布',p.title,platforms].join(' · ');
    });
    if(!confirm(['确认提交所选 '+ids.length+' 条？将实际上传并提交官方定时发布（北京时间）。',...details].join('\n')))return;
    approving=true;syncApproval();
    try{
      await request('/api/distribution/approve-many',{ids});
      feedback('已确认 '+ids.length+' 条。剩余预览保留在分发记录中。');
      await showRecords();
    }catch(error){$('distReviewMessage').textContent=error.message;}
    finally{approving=false;syncApproval();}
  };
  layout();
  function visionForm(){return {provider:$('visionProvider').value,protocol:$('visionProtocol').value,base_url:$('visionBase').value.trim(),model:$('visionModel').value.trim(),api_key:$('visionKey').value.trim(),max_images:Number($('visionCount').value)};}
  $('visionProvider').onchange=()=>{const p=data?.vision.presets[$('visionProvider').value];if(p){$('visionProtocol').value=p.protocol;$('visionBase').value=p.base_url;$('visionModel').value=p.model;}};
  $('visionSave').onclick=e=>action(e.target,async()=>{await request('/api/vision/save',visionForm());$('visionKey').value='';await load();$('visionStatus').textContent='识图配置已保存。';});
  $('visionTest').onclick=e=>action(e.target,async()=>{const r=await request('/api/vision/test',visionForm());$('visionStatus').textContent=r.message;});
  $('visionClear').onclick=e=>action(e.target,async()=>{if(confirm('清除图片识别密钥？')){await request('/api/vision/save',{clear_key:true});$('visionKey').value='';await load(true);}});
  $('distPersonaPlatform').value=personaPlatform;$('distPersonaPlatform').onchange=()=>{personaPlatform=$('distPersonaPlatform').value;$('distPersonaBrief').value=data?.personas[personaPlatform]?.brief||'';};
  $('distPersonaSave').onclick=e=>action(e.target,async()=>{if(confirm('确认这段信息可作为账号真实背景用于后续文案？')){await request('/api/distribution/persona-save',{platform:personaPlatform,brief:$('distPersonaBrief').value,confirmed:true});await load();feedback('账号补充定位已确认保存。');}});
  $('distResearch').onclick=e=>action(e.target,async()=>{const r=await request('/api/distribution/persona-research',{platform:personaPlatform,brief:$('distPersonaBrief').value,query:$('distResearchQuery').value});$('distResearchResult').innerHTML='<h3>待确认建议（尚未保存）</h3><pre>'+esc(r.suggestion)+'</pre>'+r.sources.map(x=>'<p><a target="_blank" rel="noopener noreferrer" href="'+esc(x.url)+'">'+esc(x.title)+'</a></p>').join('');});
  $('distRecordList').onclick=e=>{const b=e.target.closest('button');if(!b)return;action(b,async()=>{if(b.dataset.resume){if(!confirm('仅继续尚未尝试提交的平台？已提交和结果未知的平台都会跳过，不会重发。'))return;await request('/api/distribution/resume',{id:b.dataset.resume,remaining_only:true});}if(b.dataset.check){await request('/api/distribution/reconcile',{id:b.dataset.check,platform:b.dataset.platform});}if(b.dataset.cancel){if(!confirm('取消这条尚未提交的任务？'))return;await request('/api/distribution/cancel',{id:b.dataset.cancel});}if(b.dataset.resolve){if(!confirm('你已在官方作品管理逐条核对这条内容的结果了吗？'))return;await request('/api/distribution/resolve',{id:b.dataset.resolve,platform:b.dataset.platform,state:b.dataset.state,confirmed:true});}await load();});};
  const original=window.loadAutomation;window.loadAutomation=async function(...args){await original?.(...args);await load();};
  window.distributionUI={showRecords,attach,load,openBatch};attach();load();
  setInterval(()=>{if(dialog.open&&!approving)load();},4000);
})();
