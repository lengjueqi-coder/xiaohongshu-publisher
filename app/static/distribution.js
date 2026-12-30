/* Optional vision, durable batch records, and daily multi-platform intake. */
(() => {
  'use strict';
  const $=id=>document.getElementById(id),names={xhs:'小红书',douyin:'抖音',channels:'视频号'};
  const purposes={retouched:'精修图',behind:'花絮照',finishedPhoto:'成片照片',final:'剪辑成片',custom:'自定义照片'};
  const QUEUE_LIMIT=5, DAILY_LIMIT=5, SLOT_GAP=15;
  const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const copyLabels=typeof COPY_STYLE_LABELS==='undefined'?{professional:'专业展示'}:COPY_STYLE_LABELS;
  const copyOptions=Object.entries(copyLabels).map(([key,label])=>'<option value="'+esc(key)+'">'+esc(label)+'</option>').join('');
  let data=null,account=null,personaPlatform='douyin';
  const sameAccount=(owner=account)=>!!owner&&owner===account&&owner.profile===state.activeProfile&&owner.epoch===state.accountEpoch;
  const status={paused:'待确认',queued:'等待执行',running:'后台执行中',preparing:'正在上传填写',verified:'已核对，未提交',submitting:'提交阶段',submitted:'已提交，最终结果待核实',published:'已核实发布',scheduled:'定时待发布',accepted:'已接收，待核实',reviewing:'审核中',failed:'提交前失败',deferred:'等待单独继续',unknown:'提交结果待核实',attention:'需要处理',cancelled:'已取消'};
  async function request(path,body){const r=await fetch(path,{method:body?'POST':'GET',headers:body?{'Content-Type':'application/json'}:{},body:body?JSON.stringify({profile_dir:state.activeProfile,...body}):undefined});const value=await r.json();if(!r.ok||value.error)throw Error(value.error||'操作失败');return value;}
  function feedback(message){$('distMessage').textContent=message;log(message);}
  function section(id,parent,html,first=false){let node=$(id);if(!node){node=document.createElement('section');node.id=id;node.className='card dist-card';node.innerHTML=html;first?parent.prepend(node):parent.append(node);}return node;}
  section('visionSettings',$('pageSettings'),`<div class="card-head"><h2>可选 · AI 识图与视频抽帧</h2></div><p>开启“识图辅助写文案”时才调用；未配置也可以正常手动填写。所选图片或抽样视频画面会发送给你配置的模型服务。</p><div class="dist-grid"><label>服务商<select id="visionProvider"><option value="openai">OpenAI</option><option value="doubao">豆包 / 火山方舟</option><option value="qwen">千问 / 百炼</option><option value="gemini">Gemini</option><option value="custom">自定义兼容服务</option></select></label><label>接口协议<select id="visionProtocol"><option value="openai">OpenAI Chat Completions</option><option value="responses">OpenAI Responses</option><option value="gemini">Gemini 原生 generateContent</option></select></label><label>API 基础地址<input id="visionBase" type="url" placeholder="https://服务地址/v1"></label><label>视觉模型 ID<input id="visionModel" placeholder="填写具有识图能力的模型或推理接入点 ID"></label><label>API Key<input id="visionKey" type="password" autocomplete="off" placeholder="已保存可留空"></label><label>最多采样几张<input id="visionCount" type="number" min="1" max="12" value="6"></label></div><div class="dist-actions"><button id="visionSave" class="primary">保存识图配置</button><button id="visionTest">测试视觉模型（少量计费）</button><button id="visionClear">清除识图密钥</button></div><p id="visionStatus" role="status"></p>`);
  section('dailyDistribution',$('pageAutomation'),`
    <div class="card-head"><h2>文件夹分发</h2><button id="distRefresh">重新读取规则</button></div>
    <div class="dist-actions" role="group" aria-label="文件夹分发方式">
      <button id="distDailyTab" class="primary" aria-pressed="true">托管队列</button>
      <button id="distBatchTab" aria-pressed="false">手动批量</button>
      <button id="distRecords">查看分发记录</button>
      <button id="distRuntime" type="button">后台运行与退出</button>
    </div>
    <p id="distScheduler" class="muted"></p>
    <div id="distPlanManager" hidden>
      <div class="dist-plan-heading"><h3>托管队列</h3><span id="distPlanTotal" role="status"></span></div>
      <div id="distPlanList" role="group" aria-label="切换托管任务"></div>
      <div class="dist-actions" id="distNewPlans">
        <span>新建任务</span>
        <button type="button" data-new-purpose="retouched">＋ 精修图</button>
        <button type="button" data-new-purpose="behind">＋ 花絮照</button>
        <button type="button" data-new-purpose="finishedPhoto">＋ 成片照片</button>
        <button type="button" data-new-purpose="final">＋ 剪辑成片</button>
        <button type="button" data-new-purpose="custom">＋ 自定义照片</button>
      </div>
      <p id="distQueueFull" hidden>托管队列已满。请先暂停并归档不再使用的任务，再新建任务。已保存的计划和记录会保留。</p>
      <p>多个任务可共用根目录，各自选择关键词和时刻。每个任务每天 1～3 组，每个账号合计每天最多 5 组，单组托管占 1 组。发布时间至少错开 15 分钟，均为北京时间。</p>
      <details id="distArchived" hidden><summary id="distArchivedTitle"></summary><ul id="distArchivedList"></ul></details>
      <p id="distState" role="status"></p>
    </div>
    <fieldset id="distPlanFields" disabled aria-label="分发规则">
    <div class="dist-grid">
      <label class="dist-wide" id="distNameLabel">计划名称<input id="distName" maxlength="40" placeholder="例如  精修图午间发布"></label>
      <div class="dist-wide" style="display:flex;align-items:end;gap:10px">
        <label style="flex:1;min-width:0">素材根目录<input id="distRoot" placeholder="选择年份、月份、日期或客户文件夹"></label>
        <button id="distChooseRoot" class="ghost">选择文件夹</button>
      </div>
      <label>选择顺序<select id="distOrder"><option value="sequential">按文件夹顺序</option><option value="latest">最新素材优先</option></select></label>
      <label>素材类型<select id="distKind"><option value="all">图文和视频分开发</option><option value="image">只发图文</option><option value="video">只发视频</option></select></label>
      <label id="distPurposeLabel">托管用途<select id="distPurpose"><option value="">自定义（按素材类型）</option><option value="retouched">精修图</option><option value="behind">花絮照</option><option value="final">剪辑成片</option></select></label>
      <div class="dist-keyword">
        <label>文件夹关键词（可选）<input id="distKeyword" placeholder="例如 成片照片、花絮精修" aria-describedby="distKeywordHint"></label>
        <label class="dist-exact"><input type="checkbox" id="distKeywordExact" aria-describedby="distKeywordHint">精确匹配目录名</label>
        <small id="distKeywordHint">新建花絮照、精修图、成片照片时，默认分别精确匹配「花絮照」「精修」「成片」目录。花絮精修照片可选「花絮照」并填「花絮精修」。剪辑成片在客户目录下直接存为“成片.mp4”时，请留空关键词。只取特定子目录时可精确填写目录名，如「花絮成片」。取消勾选可部分匹配，留空不限关键词。</small>
      </div>
      <label id="distMaxLabel">每组最多图片<input id="distMaxImages" type="number" min="1" max="18" value="9"></label>
      <label>每天几组<select id="distCount"><option value="1">1 组</option><option value="2">2 组</option><option id="distThreeGroups" value="3">3 组</option></select></label>
      <label id="distTimeModeLabel">排期方式（北京时间）<select id="distTimeMode"><option value="fixed">每天固定时刻</option><option value="windows">在所选常用时段内随机安排</option></select></label>
      <label id="distTimesLabel">固定时刻（北京时间，逗号分隔）<input id="distTimes" placeholder="12:00, 21:00"></label>
      <div id="distWindowBox" class="dist-wide" hidden>
        <strong>从账号画像选择常用时段（可多选）</strong>
        <div class="dist-actions" id="distWindows" role="group" aria-label="托管可用的北京时间段"></div>
        <p id="distWindowHint" role="status"></p>
        <button id="distManageWindows" type="button">到账号画像管理时段</button>
      </div>
      <div class="dist-wide" id="distFxPanel">
        <label>水印与 Logo<select id="distFxMode">
          <option value="inherit">沿用图片编辑器设置，视频保持原样</option>
          <option value="custom">为本任务单独设置</option>
          <option value="off">关闭水印和 Logo</option>
        </select></label>
        <div id="distFxCustom" hidden>
          <p>照片和视频均使用以下设置，独立视频封面保持原样。保存后只影响新制作的内容，已入队的成品保持不变。</p>
          <div class="dist-grid">
            <label>水印文字<input id="distWatermarkText" maxlength="48" placeholder="留空不加文字水印"></label>
            <label>水印不透明度（%）<input id="distWatermarkOpacity" type="number" min="1" max="100" value="40"></label>
            <label>选择 Logo<select id="distLogoPath"><option value="">不加 Logo</option></select></label>
            <label>上传或替换 Logo<input id="distLogoFile" type="file" accept="image/png,image/jpeg"></label>
            <label>Logo 宽度（画面宽度的 %）<input id="distLogoScale" type="number" min="2" max="100" value="18"></label>
            <label>Logo 位置<select id="distLogoPosition"><option value="br">右下</option><option value="bl">左下</option><option value="tr">右上</option><option value="tl">左上</option><option value="center">居中</option></select></label>
          </div>
          <div class="dist-actions">
            <img id="distLogoThumb" hidden alt="当前任务的 Logo" style="max-height:54px;max-width:130px;background:#e2e5eb;border-radius:6px">
            <small id="distFxHint" role="status"></small>
          </div>
        </div>
      </div>
      <label id="distVisibilityLabel">托管可见范围<select id="distVisibility">
        <option value="" disabled>请重新核对范围</option>
        <option value="public">公开</option><option value="private">仅自己可见</option><option value="friends">好友可见</option>
      </select><small>视频号只支持公开。抖音非公开作品请保存后用「仅执行一组」，时间留空立即执行。定时不会自动改成公开。</small></label>
      <label id="distModeLabel">运行方式<select id="distMode"><option value="review">只生成草稿，由我确认</option><option value="automatic">全自动提交官方定时发布</option></select></label>
      <label id="distBatchLabel">本次制作条数<input id="distBatchCount" type="number" min="1" max="15" value="15"></label>
      <label>文案来源<select id="distCopyMode"><option value="ai">按所选类型生成 AI 文案</option><option value="fixed">固定文案</option><option id="distSidecar" value="sidecar">读取素材目录的发布文案.json</option></select></label>
      <label id="distCopyStyleLabel">AI 文案类型<select id="distCopyStyle">${copyOptions}</select></label>
      <p class="dist-wide" id="distAiHint" hidden></p>
      <label class="dist-wide" id="distFixedTitleLabel">固定标题<input id="distFixedTitle" placeholder="可使用 {客户名} 或 {文件名}，替换后最多 20 字"></label>
      <label class="dist-wide" id="distFixedContentLabel">固定正文<textarea id="distFixedContent" rows="3" maxlength="1000" placeholder="三个平台共用同一份文案。标题和正文均留空时沿用工作台固定模板"></textarea></label>
      <div class="dist-wide" id="distTemplateBox" hidden>
        <p>固定模板：三个平台共用同一份标题、正文和话题，不按平台截断或改写。</p>
        <div class="dist-actions">
          <label>话题模板<select id="distTemplate"><option value="">手动填写话题</option></select></label>
          <button id="distTemplateRead" type="button" class="ghost">重新读取模板话题</button>
          <button id="distTemplateDefault" type="button" class="ghost">填入已确认的 5 个话题</button>
        </div>
        <div id="distTemplateOriginal" class="dist-template-original" hidden></div>
      </div>
      <div class="dist-wide" id="distTagBox" hidden>
        <label id="distFixedTagsLabel">固定话题（按顺序，逗号分隔，三个平台同一份）<input id="distTags" placeholder="例如 艺考照, 27届艺考照"></label>
        <label id="distAiTagsLabel">AI 文案话题（可留空，逗号分隔）<input id="distAiTags" placeholder="例如 艺考照, 27届艺考照"></label>
        <p id="distTagsLimit" class="muted" role="status"></p>
      </div>
      <details class="dist-wide" id="distAlbumBox" hidden><summary>平台合集（和话题分开设置）</summary>
        <div class="dist-grid">
          <label>合集方式<select id="distAlbumMode"><option value="none">不选择合集</option><option value="general">全部使用通用合集</option><option value="category">按男生 / 女生分类</option></select></label>
          <label>没有可靠标记时<select id="distAlbumFallback"><option value="general">使用通用合集</option><option value="ask">等我在预览里指定（下次记住）</option></select></label>
          <label>通用合集名称<input id="distAlbumGeneral" placeholder="例如：艺考照"></label>
          <label>男生合集名称<input id="distAlbumMale" placeholder="例如：艺考照男生"></label>
          <label>女生合集名称<input id="distAlbumFemale" placeholder="例如：艺考照女生"></label>
        </div>
        <p class="muted">只按文件夹名里的「男生 / 女生」、素材元数据或你在预览里指定过的分类来选合集，不按名字或长相猜性别。合集名要在各平台真实存在，软件不会新建。</p>
        <label class="dist-wide">这些平台不选合集（其余平台按上面的方式）<span class="dist-album-skip">${Object.entries(names).map(([p,n])=>`<label><input type="checkbox" data-dist-album-skip="${p}">${n}</label>`).join('')}</span></label>
        <p id="distAlbumHint" class="muted"></p>
      </details>
      <details class="dist-wide" id="distCustomTimes"><summary>逐条指定北京时间（可选）</summary>
        <label>一行一个，留空按上方时间自动排期<textarea id="distBatchTimes" rows="3" placeholder="2027-01-03 12:00"></textarea></label>
      </details>
    </div>
    <div class="dist-actions">${Object.entries(names).map(([p,n])=>`<label><input type="checkbox" data-dist-target="${p}">${n}</label>`).join('')}
      <label id="distVisionLabel"><input id="distVision" type="checkbox">将图片或视频抽帧发给识图模型辅助写文案</label>
    </div>
    </fieldset>
    <p>按所选用途取材，每个视频单独一条。保存不足 1 分钟的文件稍后再选，已发布的平台会跳过。各平台沿用发布页的专属设置。</p>
    <div id="distDailyControls" class="dist-actions">
      <button id="distSave" class="primary">保存计划及当前平台设置</button>
      <button id="distPreview">预览下一组（不上传、不占用）</button>
      <button id="distBuild">确认下一组（占用素材和时段，不上传）</button>
      <button id="distEnable" class="primary">启用托管（每日循环）</button>
      <button id="distPause">暂停计划</button>
      <button id="distArchive">归档计划</button>
    </div>
    <p id="distEditHint" role="status"></p>
    <section id="distPreviewPanel" class="dist-preview" hidden aria-live="polite"></section>
    <div id="distSingleControls">
    <p class="muted">「确认」只占用素材和时段。「仅填写」在上传并核对后停下。「提交」会提交本组定时预约。「启用托管」会定期扫描，按运行方式生成草稿或提前提交预约。所选北京时间是平台计划发布时间。关闭工作台网页后，本机服务仍继续运行。</p>
    <div class="dist-actions">
      <label>单次时段（北京时间，留空立即执行）<input id="distOneTime" placeholder="2027-01-01 12:00"></label>
      <button id="distRunOnce" class="primary">按已保存计划仅执行一组</button>
    </div>
    <p class="muted">“仅执行一组”不会启用每日计划。草稿模式只生成待确认任务。全自动模式有提交授权时执行一组后即停。</p>
    </div>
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
  $('distRuntime').onclick=()=>{
    $('autoRuntime').scrollIntoView({block:'start'});
    $('autoRuntime').focus({preventScroll:true});
  };
  const quick=document.createElement('button');quick.textContent='分发记录';quick.className='ghost';quick.type='button';quick.onclick=showRecords;$('automationAlertBtn').after(quick);
  function visionControls(parent,id,inline=false){
    if($(id))return null;
    const node=document.createElement(inline?'span':'div');
    node.id=id;node.className=inline?'vision-inline':'vision-controls';
    node.innerHTML=inline
      ? '<label><input type="checkbox" data-vision-use>AI 识图写文案</label><span class="vision-tools" hidden><button type="button" data-vision-generate>依据素材生成</button><button type="button" data-vision-settings>配置识图 API</button><small role="status" data-vision-result></small></span>'
      : '<label>AI 文案类型<select data-copy-style>'+copyOptions+'</select></label><label><input type="checkbox" data-vision-use>AI 识图辅助写文案</label><button type="button" data-vision-generate>生成所选类型文案</button><button type="button" data-vision-settings>配置识图 API</button><small role="status" data-vision-result></small>';
    parent.append(node);
    const toggle=node.querySelector('[data-vision-use]'),tools=node.querySelector('.vision-tools');
    const storageKey=inline?'xhs.visionAssist':'xhs.platformVisionAssist';
    // 浏览器可能禁用本地存储。识图开关仍可在本页使用，队列也要能正常初始化。
    try{toggle.checked=localStorage.getItem(storageKey)==='1';}catch{toggle.checked=false;}
    if(tools)tools.hidden=!toggle.checked;
    toggle.onchange=()=>{
      if(tools)tools.hidden=!toggle.checked;
      try{localStorage.setItem(storageKey,toggle.checked?'1':'0');}catch{/* 仅保留本页选择 */}
    };
    if(!inline){
      const select=node.querySelector('[data-copy-style]');
      select.value=platformWorkspace.getMaterial().style||'professional';
      select.onchange=()=>platformWorkspace.setCopyStyle(select.value);
      if(platformWorkspace.busy)node.querySelectorAll('button,input,select').forEach(e=>e.disabled=true);
    }
    node.querySelector('[data-vision-settings]').onclick=()=>{showView('settings');$('visionSettings').scrollIntoView({block:'start'});};
    node.querySelector('[data-vision-generate]').onclick=()=>generate(node,inline);
    return node;
  }
  function attach(){const group=document.querySelector('.mp-upload');if(group)visionControls(group,'platformVision');const host=document.querySelector('#imagePanel .foot-left');const node=host?visionControls(host,'xhsVision',true):null;if(node)node.hidden=$('aiCopyChk')?.checked===false;}
  document.addEventListener('ai-copy-change',e=>{const node=$('xhsVision');if(node)node.hidden=!e.detail;});
  attach();
  async function generate(host,xhs){
    const btn=host.querySelector('[data-vision-generate]');
    if(btn.disabled)return;
    const message=host.querySelector('[data-vision-result]');
    const origin=state.activeProfile, accountEpoch=state.accountEpoch, copyEpoch=state.copyEpoch;
    const toggle=host.querySelector('[data-vision-use]'), useVision=toggle.checked;
    const sameAccount=()=>origin===state.activeProfile&&accountEpoch===state.accountEpoch;
    btn.disabled=true;
    try{
      message.textContent='正在生成，返回前保留当前文案…';
      let copy;
      if(xhs){
        if(!aiCopyEnabled()||fixedTemplateEnabled()||!useVision)throw Error('请开启 AI 文案和识图，关闭固定模板后再试。');
        copy=await generateCopy(state.style,{apply:true,randomize:false,regenerate:true,useVision:true});
        if(!sameAccount()){message.textContent='';return;}
        if(!copy)throw Error('素材、类型或草稿已变化，已保留当前文案。');
      }else{
        const platform=platformWorkspace.active, material=platformWorkspace.getMaterial();
        const style=host.querySelector('[data-copy-style]').value;
        if(!platform||platformWorkspace.busy||state.restoringAccount)throw Error('请等账号和素材载入完成。');
        if(!style)throw Error('请选择 AI 文案类型。');
        const result=await request('/api/vision/generate',{platform,style,use_vision:useVision,
          files:useVision?material.files:[],notes:material.notes||''});
        if(!sameAccount()||$(host.id)!==host)return;
        if(platformWorkspace.busy||platformWorkspace.active!==platform||state.copyEpoch!==copyEpoch||
            material.revision!==platformWorkspace.getMaterial().revision||toggle.checked!==useVision||
            style!==host.querySelector('[data-copy-style]').value)throw Error('素材、类型或草稿已变化，已保留当前文案。');
        copy=result.copy;
        platformWorkspace.applyCopy(copy);
      }
      const info=($(host.id)||host).querySelector('[data-vision-result]');
      info.textContent=(copy.coverage||'文案已生成')+'，请核对事实。';
      if(useVision)log(JSON.stringify({素材观察:copy.observations||[],待确认:copy.uncertainties||[]}));
    }catch(e){message.textContent=sameAccount()?e.message:'';log(message.textContent);}
    finally{btn.disabled=false;}
  }
  let batchMode=false, review=null, approving=false, lastRender='';
  // 单独保存正在编辑的版本。轮询不能把旧表单配上另一个窗口刚写入的版本号。
  let current=null, editorSeq=0, baseline='', stale=false, preview=null, previewSeq=0, previewForm='';
  let pendingChange=false, dailyDraft=null;
  let selectedWindows=new Set();
  const visibilityLabel=v=>({public:'公开',private:'仅自己可见',friends:'好友可见'}[v]||v||'公开');
  function officialEvidence(s){
    const result=s.result||{};
    const workId=result.work_id||result.note_id;
    let url='';
    try{
      const u=new URL(result.url);
      if(u.protocol==='https:'&&/(^|\.)(xiaohongshu\.com|douyin\.com|weixin\.qq\.com|weixin\.com|xhslink\.com)$/.test(u.hostname))url=u.href;
    } catch {}
    const linked=s.platform==='channels'&&workId&&result.published_work_id&&result.published_work_id!==workId;
    const ids=linked?'预约编号 '+esc(workId)+' · 发表作品 ID '+esc(result.published_work_id):workId?'作品 ID '+esc(workId):'';
    return [ids,url?`<a target="_blank" rel="noopener noreferrer" href="${esc(url)}">打开官方作品</a>`:''].filter(Boolean).join(' · ');
  }
  function payloadFor(s){return s?.payload?.payload||s?.payload||{};}
  function videoPlayer(kind,id,cover){
    const poster=cover?' poster="'+thumb(cover)+'"':'';
    const label=cover?'独立封面 · '+esc(cover.split('/').pop()):'无独立封面，使用平台默认封面';
    return `<div class="dist-video"><video controls playsinline muted preload="${kind==='preview'?'metadata':'none'}" aria-label="播放成片" src="/api/distribution/video/${kind}/${encodeURIComponent(id)}"${poster}></video>
      ${cover?`<a href="${large(cover)}" target="_blank" rel="noopener" title="成片封面（点击看大图）"><img src="${thumb(cover)}" alt="${esc(cover.split('/').pop())}" loading="lazy"><span>${label}</span></a>`:`<span>${label}</span>`}</div>`;
  }
  function summary(b){
    const p=payloadFor(b.steps[0]), files=p.images?.length?p.images:p.files||[];
    const video=p.video_path||(p.media_type==='video'?files[0]:'');
    const source=b.source||{};
    const material=video?'视频 · '+esc((source.files?.[0]||video).split('/').pop()):files.length+' 张图片';
    const coverPath=p.cover||source.cover||'';
    const cover=video?videoPlayer('batch',b.id,coverPath):'';
    const thumbs=video?'':files.map(path=>`<a href="/api/image?path=${encodeURIComponent(path)}" target="_blank" rel="noopener"><img src="/api/image/thumb?path=${encodeURIComponent(path)}" alt="${esc(path.split('/').pop())}" loading="lazy" style="width:60px;height:60px;object-fit:cover;border-radius:6px"></a>`).join('');
    return `<p>${esc(source.name||p.folder_name||'')}${source.name||p.folder_name?' · ':''}${material} · ${p.schedule_time?'北京时间 '+esc(p.schedule_time.replace('T',' ')):'立即发布'}</p>${cover}
      ${thumbs?`<div style="display:flex;flex-wrap:wrap;gap:5px">${thumbs}</div>`:''}
      <p style="white-space:pre-wrap;overflow-wrap:anywhere">${esc(p.content)}</p>
      <p>${(p.tags||[]).map(t=>'#'+esc(t)).join(' ')}</p>`;
  }
  function videoReview(b,s){
    const c=s.result?.video_candidate;
    if(!c||s.state!=='submitted'||!c.review_key||!c.published_work_id)return '';
    return `<div class="dist-video-review">
      <strong>正式作品待本人核实</strong>
      <p>短标题 · ${esc(c.short_title)}<br>北京时间 · ${esc(c.shown_time)}<br>
        正式作品候选 ID · ${esc(c.published_work_id)}<br>
        官方画幅 · ${esc(c.width)} × ${esc(c.height)} · ${esc(c.length)} 秒</p>
      <p>请打开“查看素材和文案”播放本批成片，再到视频号作品管理逐段对照画面、声音、封面及短标题。确认后会重新读取官方列表，核实通过才会标记已发布并尝试给目录改名。</p>
      <label><input type="checkbox" data-video-compared>我已比对官方作品和本批成片，确认是同一条视频</label>
      <button type="button" data-link-video="${esc(b.id)}" data-key="${esc(c.review_key)}">核实并关联正式作品</button>
    </div>`;
  }
  async function linkVideo(button){
    const batch=data.batches.find(row=>row.id===button.dataset.linkVideo);
    const step=batch?.steps.find(s=>s.platform==='channels');
    const c=step?.result?.video_candidate;
    if(!sameAccount()||!dialog.open||!c||button.dataset.key!==c.review_key)
      throw Error('候选作品已变化，请刷新后重新比对');
    if(!button.closest('.dist-video-review')?.querySelector('[data-video-compared]')?.checked)
      throw Error('请先在视频号作品管理对照本批成片，并勾选核实结果');
    if(!confirm(`确认已核实《${c.short_title}》是本批视频？\n北京时间 ${c.shown_time}\n原预约编号 ${c.work_id}\n正式作品 ID ${c.published_work_id}\n重新核实通过后将记录两个编号，标为已发布并尝试为素材目录改名。`))return;
    await request('/api/distribution/confirm-channels-video',{id:batch.id,platform:'channels',confirmed:true,
      review_key:c.review_key,step_updated_at:step.updated_at,published_work_id:c.published_work_id});
    await load();
  }
  function stepRow(b,s){
    const p=payloadFor(s);
    const pinnedVideo=s.platform==='channels'&&p.media_type==='video'&&p.publish_mode==='scheduled'&&
      p.visibility==='public'&&s.result?.work_id&&s.result?.verified_slot;
    const buttons=['submitted','unknown','scheduled'].includes(s.state)
      ?`<button data-check="${esc(b.id)}" data-platform="${s.platform}">读取官方作品结果</button>
        ${pinnedVideo||s.publication_pending?'':`<button data-resolve="${esc(b.id)}" data-platform="${s.platform}" data-state="published">已在官方确认发布</button>`}
        ${pinnedVideo||s.state==='scheduled'||!p.schedule_time?'':`<button data-resolve="${esc(b.id)}" data-platform="${s.platform}" data-state="scheduled">已在官方确认定时</button>`}
        ${s.state==='unknown'&&!s.publication_pending&&!s.result?.work_id&&!s.result?.note_id?`<button data-resolve="${esc(b.id)}" data-platform="${s.platform}" data-state="not_received" data-step-time="${esc(s.updated_at)}">已核实官方未接收</button>`:''}`:'';
    const retryOne=['attention','paused'].includes(b.state)&&['failed','deferred'].includes(s.state)?`<button data-retry="${esc(b.id)}" data-platform="${s.platform}">只重试这个平台</button>`:'';
    const account=s.binding?.account||s.binding?.account_id||'未识别';
    const album=(s.platform==='xhs'?p.album:p.collection)||'不选择合集';
    const evidence=officialEvidence(s);
    return `<div class="dist-step"><strong>${names[s.platform]} · ${esc(account)} · ${esc(visibilityLabel(p.visibility))} · ${esc(s.receipt_warning?'历史记录待复核':b.state==='paused'&&s.state==='queued'?'未提交':status[s.state]||s.state)}</strong>
      <p>合集 · ${esc(album)}${p.schedule_time?' · 北京时间 '+esc(p.schedule_time):''}</p>
      ${p.short_title&&s.platform==='channels'&&p.media_type==='video'?'<p>短标题 · '+esc(p.short_title)+'</p>':''}
      ${s.receipt_warning||s.message?'<p>'+esc(s.receipt_warning||s.message)+'</p>':''}${evidence?'<p>'+evidence+'</p>':''}${pinnedVideo?videoReview(b,s):''}${buttons}${retryOne}</div>`;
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
  function markLine(b){
    const marks=(b.marks||[]).map(m=>{
      const tail=m.rename_state==='renamed'?`·目录已改名 ${esc((m.folder_current||'').split('/').pop())}`:m.rename_state==='waiting_disk'?'·等原盘恢复':m.rename_state==='skipped'?'·目录未改名':m.rename_state==='failed'?'·改名失败':'';
      const label=b.steps.some(s=>s.platform===m.platform&&s.receipt_warning)?'历史标记待复核':'已发布';
      return `${names[m.platform]||m.platform} ${label} ${esc(m.first_day)}${tail}`;
    });
    const fp=b.fingerprint?`素材指纹 ${esc(b.fingerprint)}`:'';
    const notes=(b.marks||[]).filter(m=>m.rename_message&&m.rename_state&&m.rename_state!=='renamed').map(m=>esc(m.rename_message));
    if(!fp&&!marks.length)return '';
    return `<p class="dist-marks">${[fp,...marks].filter(Boolean).join(' ｜ ')}</p>${notes.length?`<small>${notes.join('；')}</small>`:''}`;
  }
  function renderRecords(){
    if(!data)return;
    const batches=review?review.ids.map(id=>data.batches.find(b=>b.id===id)).filter(Boolean):data.batches;
    $('distReview').style.display=review?'':'none';
    const planNames=new Map(data.plans.filter(p=>p.plan_id).map(p=>[p.plan_id,p.name]));
    const key=JSON.stringify([review?.ids,batches.map(b=>[b.id,planNames.get(b.plan_id),b.state,Math.round(b.not_before||0),b.updated_at,b.message,b.receipt_warning,b.fingerprint,b.marks,b.steps.map(s=>[s.state,s.updated_at,s.message,s.result,s.receipt_warning,s.publication_pending])])]);
    if(key===lastRender)return;
    lastRender=key;
    const expanded=new Set([...$('distRecordList').querySelectorAll('details[data-batch][open]')].map(el=>el.dataset.batch));
    $('distRecordList').innerHTML=batches.length?batches.map((b,i)=>{
      const title=payloadFor(b.steps[0]).title||'分发任务';
      const box=review&&b.state==='paused'?`<input type="checkbox" data-approve="${esc(b.id)}" aria-label="确认第 ${i+1} 条" ${review.selected.has(b.id)?'checked':''}>`:'';
      const details=b.state==='paused'?summary(b):`<details data-batch="${esc(b.id)}"${expanded.has(b.id)?' open':''}><summary>查看素材和文案</summary>${summary(b)}</details>`;
      const canResume=b.steps.some(s=>['queued','preparing','verified','deferred','failed'].includes(s.state));
      const retry=!review&&canResume&&['attention','paused'].includes(b.state)?`<button data-resume="${esc(b.id)}">${b.state==='paused'?'确认本条并发布':'继续尚未提交的平台'}</button>`:'';
      const waiting=b.state==='queued'&&b.not_before?'<p>正在等待组间间隔，最早于 '+esc(new Date(b.not_before*1000).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'}))+'（北京时间）开始处理。</p>':'';
      const rebook=b.can_rebook===true?
        `<button data-rebook="${esc(b.id)}">只改未接收平台的预约时间</button>`:'';
      const cancel=['attention','paused'].includes(b.state)&&b.steps.every(s=>!['submitted','unknown','submitting','published','scheduled'].includes(s.state))?`<button data-cancel="${esc(b.id)}">取消未提交任务</button>`:'';
      return `<article class="dist-record"><header><strong>${box} ${review?(i+1)+'. ':''}${esc(title)}</strong><span>${esc(b.receipt_warning?'历史记录待复核':status[b.state]||b.state)}</span></header>
        <small>${planNames.has(b.plan_id)?'计划「'+esc(planNames.get(b.plan_id))+'」 · ':''}${esc(b.id.slice(0,8))} · ${new Date(b.created_at*1000).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'})} 北京时间</small>
        <p>${esc(b.receipt_warning||b.message)}</p>${waiting}${markLine(b)}${details}${b.steps.map(s=>stepRow(b,s)).join('')}${rebook}${retry}${cancel}</article>`;
    }).join(''):'暂无分发任务。';
    syncApproval();
  }
  function aiMode(){return $('distCopyMode').value==='ai';}
  function activeTags(){return split($(aiMode()?'distAiTags':'distTags').value);}
  function layout(){
    const fixed=$('distCopyMode').value==='fixed', ai=aiMode(), purpose=$('distPurpose').value;
    if(purpose)$('distKind').value=purpose==='final'?'video':'image';
    const windows=!batchMode&&$('distTimeMode').value==='windows';
    for(const [id,visible] of Object.entries({
      distPlanManager:!batchMode&&!!current, distSingleControls:!batchMode, distNameLabel:!batchMode,
      distTimeModeLabel:!batchMode, distTimesLabel:!windows, distWindowBox:windows,
      distDailyControls:!batchMode, distBatchControls:batchMode, distModeLabel:!batchMode,
      distBatchLabel:batchMode, distCustomTimes:batchMode, distFixedTitleLabel:fixed,
      distFixedContentLabel:fixed, distVisionLabel:ai, distCopyStyleLabel:ai, distAiHint:ai,
      distTagBox:fixed||ai, distFixedTagsLabel:fixed, distAiTagsLabel:ai,
      distVisibilityLabel:!batchMode, distFxPanel:!batchMode, distFxCustom:!batchMode&&$('distFxMode').value==='custom',
      distMaxLabel:$('distKind').value!=='video',
      distTemplateBox:fixed, distAlbumBox:!!purpose
    })){
      // 模板和合集初始有 hidden 属性，切换时须一并移除。
      $(id).hidden=!visible;
      $(id).style.display=visible?'':'none';
    }
    // 内置用途限定素材类型，允许在固定文案与当前账号的 AI 文案之间切换。
    $('distKind').disabled=!!purpose;
    $('distThreeGroups').disabled=batchMode;
    $('distThreeGroups').hidden=batchMode;
    $('distSidecar').disabled=!!purpose;
    $('distAiHint').textContent=batchMode
      ?'每组将使用当前账号所选类型的 AI 文案设置，生成批量预览可能产生模型费用。'
      :'按当前账号所选类型的提示词和范本生成，可能产生模型费用。本地预览不调用 AI。保存后可制作一组待确认草稿，会占用素材，不提交发布。';
    $('distBuild').textContent=ai?'制作一组 AI 草稿（占用素材，待确认）':'确认下一组（占用素材和时段，不上传）';
    tagsFeedback();
    for(const [id,current] of [['distDailyTab',!batchMode],['distBatchTab',batchMode]]){
      $(id).classList.toggle('primary',current);
      $(id).setAttribute('aria-pressed',String(current));
    }
    syncControls();
  }
  // ---- 04 固定模板：话题从账号模板原样读取，超限就列出原列表等本人选择，不截断 ----
  const tagLimits={xhs:10,douyin:5,channels:10,...(data?.hosted_template?.tag_limits||{})};
  const chosenTargets=()=>[...document.querySelectorAll('[data-dist-target]:checked')].map(e=>e.dataset.distTarget);
  function tagLimit(){return chosenTargets().length?Math.min(...chosenTargets().map(p=>tagLimits[p]||10)):10;}
  function tagsFeedback(){
    const limit=tagLimit(), tags=activeTags(), over=tags.length>limit;
    $('distTagsLimit').textContent=`已填 ${tags.length} / ${limit} 个话题（以所选平台里最严的上限为准：抖音 5 个，小红书和视频号 10 个）`
      +(over?'。已超过上限，请删减后再保存；不会自动截断。':'。三个平台共用这一份。');
    $('distTagsLimit').classList.toggle('dist-warning',over);
    return !over;
  }
  function templateOptions(current){
    const templates=data?.templates||[], select=$('distTemplate');
    const keep=current??select.value;
    select.innerHTML='<option value="">手动填写话题</option>'+templates.map(t=>`<option value="${esc(t.name)}">${esc(t.name)}（${t.tags.length} 个话题）</option>`).join('')
      +(keep&&!templates.some(t=>t.name===keep)?`<option value="${esc(keep)}">${esc(keep)}（已删除或属于其它账号）</option>`:'');
    select.value=keep||'';
  }
  function toggleTag(tag){
    const tags=split($('distTags').value);
    $('distTags').value=(tags.includes(tag)?tags.filter(t=>t!==tag):[...tags,tag]).join(', ');
    tagsFeedback();
  }
  function applyTemplate(name){
    const template=(data?.templates||[]).find(t=>t.name===name), box=$('distTemplateOriginal'), limit=tagLimit();
    if(!template){box.hidden=true;box.replaceChildren();return;}
    const tags=template.tags;
    // 先把模板里的话题原样放进去；超限时由下方提示和保存校验拦住，等人删减。
    $('distTags').value=tags.join(', ');
    box.hidden=false;
    box.innerHTML=`<p>${tags.length>limit
      ?`模板「${esc(name)}」共 ${tags.length} 个话题，超过所选平台每条最多 ${limit} 个的上限。原列表如下，请点击话题或直接删减输入框，保留 ${limit} 个以内的共同子集后保存；不会自动截断。`
      :`已从账号模板「${esc(name)}」按原顺序读取 ${tags.length} 个话题：`}</p>
      <div class="dist-chips">${tags.map(t=>`<button type="button" data-chip="${esc(t)}">#${esc(t)}</button>`).join('')}</div>`;
    tagsFeedback();
  }
  async function reloadTemplates(){
    const owner=account,seq=editorSeq;
    const value=await request('/api/distribution?profile_dir='+encodeURIComponent(owner.profile));
    if(!sameAccount(owner)||seq!==editorSeq||value.profile_dir!==owner.profile)return;
    data.templates=value.templates||[];data.albums=value.albums||{};
    templateOptions($('distTemplate').value);
    if($('distTemplate').value)applyTemplate($('distTemplate').value);
    formChanged();
    albumHint();
  }
  function albumHint(){
    // 可用合集如实说明：同步过就列出官方合集，没同步过就说没同步，不写成已核对。
    const albums=data?.albums||{official:null,manual:[]};
    $('distAlbumHint').textContent=albums.official===null
      ?'账号可用合集尚未同步：填写官方页面时会核对合集是否存在，选不中会停下说明，不会新建。'
      :'账号可用的小红书合集（已同步 '+albums.official.length+' 个）：'+(albums.all.join('、')||'没有')+'。抖音和视频号的合集在各自官方页面选择并回读。';
  }
  function windowWarning(){
    if(!selectedWindows.size)return '请至少勾选一个常用时段。若列表为空，请先在账号画像中添加并保存。';
    const missing=[...selectedWindows].filter(w=>!data.schedule_windows.includes(w));
    if(missing.length)return '画像中已没有 '+missing.join('、')+'。请取消勾选失效时段，或到账号画像恢复。';
    return '';
  }
  function windowHint(){
    const warning=windowWarning();
    $('distWindowHint').classList.toggle('dist-warning',!!warning);
    $('distWindowHint').textContent=warning||`已选 ${selectedWindows.size} 个时段。每天在所选范围内随机安排 ${$('distCount').value} 组，具体时刻至少相隔 15 分钟。`;
  }
  function renderWindows(){
    const box=$('distWindows');
    box.replaceChildren();
    for(const w of new Set([...data.schedule_windows,...selectedWindows])){
      const label=document.createElement('label'), input=document.createElement('input');
      input.type='checkbox';input.value=w;input.checked=selectedWindows.has(w);
      input.onchange=()=>{
        if(input.checked)selectedWindows.add(w);else selectedWindows.delete(w);
        windowHint();formChanged();
      };
      label.append(input,w+(data.schedule_windows.includes(w)?'':'（已移除）'));
      box.append(label);
    }
    windowHint();
  }
  function logoThumb(){
    const path=$('distLogoPath').value, img=$('distLogoThumb');
    img.hidden=!path;
    if(path)img.src='/api/image/thumb?path='+encodeURIComponent(path);
    $('distFxHint').textContent=path?'已选 Logo。可从素材库切换或上传新图。':'可单独设置文字水印或 Logo。上传 PNG 或 JPG 后自动选中。';
  }
  function logoOptions(path){
    const items=data?.logo_library||[], missing=path&&!items.some(item=>item.path===path);
    $('distLogoPath').innerHTML='<option value="">不加 Logo</option>'
      +items.map(item=>`<option value="${esc(item.path)}">${esc(item.name)}</option>`).join('')
      +(missing?`<option value="${esc(path)}">请核对 · ${esc(path.split('/').pop())}</option>`:'');
    $('distLogoPath').value=path;
    logoThumb();
  }
  const xhsVisibility={public:'公开可见',private:'仅自己可见',friends:'仅互关好友可见'};
  function planVisibility(c){
    if(c.plan_visibility!==undefined)return c.plan_visibility;
    const scopes=new Set(c.targets.map(p=>p==='xhs'
      ?Object.keys(xhsVisibility).find(k=>xhsVisibility[k]===(c.xhs_settings?.visibility??'公开可见'))
      :c.platform_settings?.[p]?.visibility??'public'));
    return scopes.size===1?[...scopes][0]||'':'';
  }
  function fillFx(c){
    const mode=c.fx_mode||'inherit', fx=mode==='custom'?c.xhs_settings?.fx_params||{}:{};
    $('distFxMode').value=mode;
    $('distWatermarkText').value=fx.watermark_text||'';
    $('distWatermarkOpacity').value=fx.watermark_opacity??40;
    $('distLogoScale').value=fx.logo_scale??18;
    $('distLogoPosition').value=fx.logo_position||'br';
    $('distLogoFile').value='';
    logoOptions(fx.logo_path||'');
  }
  function readFx(){
    const mode=$('distFxMode').value;
    if(batchMode||mode==='inherit')return {};
    const text=mode==='custom'?$('distWatermarkText').value.trim():'';
    const path=mode==='custom'?$('distLogoPath').value:'';
    return {fx_params:{
      fx_enabled:mode==='custom',watermark_text:text,watermark_enabled:!!text,watermark_path:'',
      watermark_opacity:Number($('distWatermarkOpacity').value),watermark_scale:120,
      logo_enabled:!!path,logo_path:path,logo_scale:Number($('distLogoScale').value),logo_opacity:100,
      logo_position:$('distLogoPosition').value,logo_margin:3,output_mode:'merge',
      collage_threshold:current?.config.xhs_settings?.fx_params?.collage_threshold??data?.collage_threshold??4
    }};
  }
  $('distFxMode').onchange=layout;
  $('distLogoPath').onchange=logoThumb;
  $('distLogoFile').onchange=async e=>{
    const input=e.target,file=input.files?.[0],owner=account,seq=editorSeq;
    if(!file||pendingChange||!sameAccount(owner))return;
    input.value='';
    pendingChange=true;
    syncControls();
    $('distFxHint').textContent='正在保存 Logo…';
    try{
      const data_base64=await new Promise((resolve,reject)=>{
        const reader=new FileReader();
        reader.onload=()=>resolve(reader.result);
        reader.onerror=()=>reject(Error('读取 Logo 失败，请重新选择。'));
        reader.readAsDataURL(file);
      });
      if(!sameAccount(owner)||seq!==editorSeq)return;
      const result=await request('/api/logo/upload',{kind:'logo',name:file.name,data_base64,library_only:true});
      if(!sameAccount(owner)||seq!==editorSeq)return;
      data.logo_library=result.items;
      logoOptions(result.path);
      formChanged();
    }catch(error){
      if(sameAccount(owner)&&seq===editorSeq)$('distFxHint').textContent='上传失败，之前的设置保持不变。'+error.message;
    }finally{
      if(sameAccount(owner)){pendingChange=false;syncControls();}
    }
  };
  function fill(c){
    fillFx(c);
    $('distVisibility').value=planVisibility(c);
    $('distRoot').value=c.root_path;
    $('distCount').value=c.daily_count;
    $('distTimeMode').value=c.time_mode==='windows'?'windows':'fixed';
    $('distTimes').value=(c.times||[]).join(', ');
    selectedWindows=new Set(c.windows||[]);
    renderWindows();
    $('distMode').value=c.mode;
    $('distCopyMode').value=c.copy_mode;
    $('distCopyStyle').value=c.copy_style||'professional';
    $('distMaxImages').value=c.max_images;
    $('distTags').value=aiMode()?'':c.tags.join(', ');
    $('distAiTags').value=aiMode()?c.tags.join(', '):'';
    $('distVision').checked=c.use_vision;
    $('distOrder').value=c.order==='latest'?'latest':'sequential';
    $('distKind').value=c.kind||'all';
    $('distPurpose').value=c.purpose||'';
    templateOptions(c.template_name||'');
    $('distAlbumMode').value=c.album_mode||'none';
    $('distAlbumFallback').value=c.album_fallback||'general';
    $('distAlbumGeneral').value=c.album_general||'';
    $('distAlbumMale').value=c.album_male||'';
    $('distAlbumFemale').value=c.album_female||'';
    document.querySelectorAll('[data-dist-album-skip]').forEach(e=>e.checked=c.album_platform?.[e.dataset.distAlbumSkip]==='none');
    $('distTemplateOriginal').hidden=true;$('distTemplateOriginal').replaceChildren();
    $('distKeyword').value=c.keyword||'';
    $('distKeywordExact').checked=c.keyword_exact===true;
    $('distFixedTitle').value=c.fixed_title||'';
    $('distFixedContent').value=c.fixed_content||'';
    $('distBatchTimes').value='';
    document.querySelectorAll('[data-dist-target]').forEach(e=>e.checked=c.targets.includes(e.dataset.distTarget));
    layout();
  }
  function newPlan(preset='retouched',root=''){
    const tpl=data.hosted_template||{}, label=purposes[preset];
    let name=label;
    for(let i=2;data.plans.some(p=>p.name===name);i++)name=label+' '+i;
    const plans=data.plans.filter(p=>!p.archived);
    const used=plans.flatMap(p=>fixedTimes(p.config));
    const preferred={retouched:'12:00',behind:'09:00',finishedPhoto:'21:00',final:'21:00',custom:'18:00'}[preset];
    const time=[preferred,'10:00','12:00','14:00','16:00','18:00','20:00','21:00','22:00']
      .find(t=>used.every(u=>spaced(u,t)))||preferred;
    return {plan_id:'',version:0,name,config:{
      root_path:root,purpose:['custom','finishedPhoto'].includes(preset)?'':preset,kind:preset==='final'?'video':'image',
      keyword:{behind:'花絮照',retouched:'精修',finishedPhoto:'成片'}[preset]||'',
      keyword_exact:true,targets:Object.keys(names),daily_count:1,times:[time],
      mode:'review',copy_mode:'fixed',enabled:false,max_images:9,use_vision:false,
      fixed_title:tpl.title||'',fixed_content:tpl.content||'',tags:tpl.tags||[]
    }};
  }
  function clockMinute(t){
    const [hour,minute]=t.split(':').map(Number);
    return hour*60+minute;
  }
  function spaced(a,b){
    const d=Math.abs(clockMinute(a)-clockMinute(b));
    return Math.min(d,1440-d)>=SLOT_GAP;
  }
  function fixedTimes(c){
    if(c.only_preview)return [c.only_preview.slot.slice(11,16)];
    return c.time_mode==='windows'?[]:c.times||[];
  }
  const dailyGroups=c=>c.only_preview?1:Number(c.daily_count);
  function checkSchedule(c,enable=false){
    if(![1,2,3].includes(dailyGroups(c)))throw Error('每个托管任务每天可安排 1～3 组。');
    const others=enable?data.plans.filter(p=>!p.archived&&p.config.enabled&&p.plan_id!==current.plan_id):[];
    if(others.reduce((n,p)=>n+dailyGroups(p.config),dailyGroups(c))>DAILY_LIMIT)
      throw Error('启用后每天合计超过 5 组，请先暂停其他任务或减少组数。');
    // 随机时段由后端按账号画像统一分配。固定时刻需同时检查跨午夜的间隔。
    if(!c.only_preview&&c.time_mode==='windows')return;
    const times=fixedTimes(c);
    if(times.length!==dailyGroups(c)||times.some(t=>!/^(?:[01][0-9]|2[0-3]):[0-5][0-9]$/.test(t)))
      throw Error('请为每组填写一个北京时间，格式为 HH:MM，多个时刻用逗号分隔。');
    const used=others.flatMap(p=>fixedTimes(p.config).map(time=>({time,name:p.name})));
    for(const t of times){
      const conflict=used.find(u=>!spaced(u.time,t));
      if(conflict)throw Error(`北京时间 ${t} 与「${conflict.name}」的 ${conflict.time} 太近，请至少错开 ${SLOT_GAP} 分钟。`);
      used.push({time:t,name:'本任务'});
    }
  }
  function purposeLabel(c){
    if(!c.purpose&&c.kind==='image'&&c.keyword_exact&&c.keyword==='成片')return purposes.finishedPhoto;
    return purposes[c.purpose]||({image:'自定义照片',video:'自定义视频'}[c.kind]||'图文和视频');
  }
  function keywordLabel(c){
    return c.keyword?(c.keyword_exact?'精确匹配「':'包含「')+c.keyword+'」':'不限关键词';
  }
  function copyLabel(c){
    if(c.copy_mode==='ai')return 'AI · '+(copyLabels[c.copy_style||'professional']||'未选择类型')+(c.use_vision?' · 识图':'');
    return c.copy_mode==='sidecar'?'目录文案':'固定文案';
  }
  function planStatus(p){
    if(!p.config.enabled)return '已暂停';
    if(data.scheduler?.running===false)return '调度未就绪';
    if(p.error||p.missing?.length)return '需要处理';
    return p.waiting?'等待中':'运行中';
  }
  function planSummary(plan){
    const c=plan.config;
    if(c.only_preview)return `仅本组 · ${c.only_preview.client} · ${c.only_preview.slot} · 完成后停止`;
    return [purposeLabel(c),`每日 ${c.daily_count} 组`,scheduleSummary(c),c.mode==='automatic'?'自动提交':'待确认草稿'].join(' · ');
  }
  function scheduleSummary(c){
    return c.time_mode==='windows'?'时段内随机 '+c.windows.join(' / '):c.times.join(' / ');
  }
  function queueFull(){
    return (data?.plans||[]).filter(p=>!p.archived).length>=QUEUE_LIMIT;
  }
  function planCard(p,summary=false){
    const c=p.config;
    const labels=(c.only_preview?.targets||c.targets).map(t=>names[t]);
    const label=planStatus(p);
    const schedule=c.only_preview?'仅本组 · '+c.only_preview.slot:scheduleSummary(c)+' · 每日 '+c.daily_count+' 组';
    const mode=c.mode==='automatic'?'全自动':'待确认';
    const action=summary?'':' aria-pressed="'+(p.plan_id===current.plan_id)+'"';
    return `<button type="button" data-plan-id="${esc(p.plan_id)}"${action}>
      <span class="dist-plan-title"><strong>${esc(p.name)}</strong><b class="${label==='运行中'?'running':c.enabled?'waiting':''}">${label}</b></span>
      <span class="dist-plan-schedule">${esc(schedule)}</span>
      <span>${esc(purposeLabel(c))} · ${esc(keywordLabel(c))}</span>
      <span class="dist-plan-root" title="${esc(c.root_path)}">${esc(c.root_path||'未选目录')}</span>
      <span>${mode} · ${esc(copyLabel(c))} · ${esc(labels.join('、'))}</span>
      ${!c.enabled&&(p.error||p.missing?.length)?'<span class="dist-warning">需要处理</span>':''}</button>`;
  }
  function renderPlans(){
    const plans=data.plans.filter(p=>!p.archived), archived=data.plans.filter(p=>p.archived);
    const running=plans.filter(p=>p.config.enabled);
    const automatic=running.filter(p=>p.config.mode==='automatic'&&planStatus(p)==='运行中').length;
    const limited=running.filter(p=>p.config.only_preview).length;
    const daily=running.reduce((sum,p)=>sum+dailyGroups(p.config),0);
    const totals=`已用 ${plans.length} / ${QUEUE_LIMIT} · 已启用 ${running.length} · 全自动运行 ${automatic} · 每天 ${daily} / ${DAILY_LIMIT} 组${limited?'（含单组托管 '+limited+' 组）':''}`;
    $('distPlanTotal').textContent=totals;
    const summary=$('hostQueueSummary');
    if(summary){
      const rows=plans.map(p=>planCard(p,true)).join('')||'<span class="dist-empty-queue">暂无任务。打开托管队列后，选择用途、目录和时刻即可新建。</span>';
      const html=`<div class="dist-plan-heading"><h3>托管队列</h3><span role="status">${totals}</span></div>
        <div class="host-queue-list">${rows}</div>
        <p>以上均为北京时间。点击任务查看或管理规则。</p>`;
      if(summary.innerHTML!==html)summary.innerHTML=html;
    }
    $('distQueueFull').hidden=!queueFull();
    const cards=plans.map(p=>planCard(p)).join('')||'<span class="dist-empty-queue">暂无任务。选择下方用途，设置目录和时刻后保存。</span>';
    if($('distPlanList').innerHTML!==cards)$('distPlanList').innerHTML=cards;
    $('distArchived').hidden=!archived.length;
    $('distArchivedTitle').textContent=`已归档（${archived.length}）`;
    $('distArchivedList').innerHTML=archived.map(p=>`<li><strong>${esc(p.name)}</strong> · ${esc(planSummary(p))}</li>`).join('');
    const c=current.config;
    const identities=(c.only_preview?.targets||c.targets).map(t=>[names[t],c.account_names?.[t]].filter(Boolean).join(' · ')).join('，');
    const stateLabel=stale?'规则有变动，请重新读取':current.plan_id===''?'新计划，尚未保存':c.only_preview?planSummary(current):planStatus(current);
    $('distState').textContent=[`「${current.name}」${stateLabel}`,c.preview_result,identities,current.migration_note,
      current.waiting&&'等待中 · '+current.waiting,current.error,
      current.missing?.length?'待处理 '+current.missing.length+' 项：'+current.missing.map(m=>m.message).join('；'):''
    ].filter(Boolean).join(' · ');
    syncControls();
  }
  function formKey(){return JSON.stringify([$('distName').value.trim(),readFields()]);}
  function changed(){return !!baseline&&baseline!==formKey();}
  function mayDiscard(){return !(changed()||dailyDraft?.dirty)||confirm('当前修改尚未保存。放弃这些修改并继续吗？');}
  function syncControls(){
    const busy=!current||!sameAccount()||pendingChange;
    const locked=busy||stale;
    const running=!!current?.config.enabled, unsaved=current?.plan_id==='', dirty=changed();
    $('distPlanFields').disabled=busy||(!batchMode&&(stale||running));
    $('distDailyTab').disabled=$('distBatchTab').disabled=busy;
    $('distRefresh').disabled=pendingChange;
    $('distPreviewPanel').inert=locked;
    $('distSave').disabled=locked||running||(unsaved&&queueFull());
    $('distNewPlans').querySelectorAll('button').forEach(button=>button.disabled=locked||queueFull());
    $('distPlanList').querySelectorAll('button').forEach(button=>button.disabled=busy);
    $('distPreview').disabled=locked||!!current?.config.only_preview||aiMode();
    $('distPause').disabled=locked||!running;
    for(const id of ['distEnable','distRunOnce','distBuild','distArchive']){
      $(id).disabled=locked||running||unsaved||dirty;
    }
    $('distEditHint').textContent=batchMode||!current?'':stale?'此计划已在其他窗口更新或归档，请重新读取规则。'
      :current.config.only_preview?'后台只处理已确认的一组。暂停可阻止后续步骤，已提交的定时预约需在平台取消。'
      :running?'修改、手动执行或归档前请先暂停本计划。'
      :dirty||unsaved?'保存后即可启用或单发。保存不会自动启动计划。'
      :!aiMode()&&current.config.mode==='automatic'?'只试一组时，点「预览下一组」，按已保存的计划核对后选择「仅托管预览这一组」。':'';
  }
  function clearPreview(){
    ++previewSeq;
    preview=null;previewForm='';
    $('distPreviewPanel').hidden=true;$('distPreviewPanel').replaceChildren();
  }
  function formChanged(){
    if(previewForm&&previewForm!==formKey())clearPreview();
    syncControls();
  }
  function selectPlan(plan){
    ++editorSeq;
    clearPreview();
    current=plan;stale=false;batchMode=false;
    dailyDraft=null;
    $('distMessage').textContent='';
    $('distOneTime').value='';
    $('distName').value=current.name;
    fill(current.config);
    baseline=formKey();
    renderPlans();
  }
  $('distPlanFields').oninput=formChanged;
  $('distPlanFields').onchange=formChanged;
  $('distPlanList').onclick=e=>{
    if(!current||!sameAccount()||pendingChange)return;
    const id=e.target.closest('[data-plan-id]')?.dataset.planId;
    const plan=data.plans.find(p=>!p.archived&&p.plan_id===id);
    if(plan&&(id!==current.plan_id||stale)&&mayDiscard())selectPlan(plan);
  };
  $('distNewPlans').onclick=e=>{
    const purpose=e.target.closest('[data-new-purpose]')?.dataset.newPurpose;
    if(!current||!sameAccount()||stale||!purposes[purpose]||queueFull()||pendingChange||!mayDiscard())return;
    selectPlan(newPlan(purpose,$('distRoot').value.trim()));
    $('distName').focus();
  };
  let loadId=0,loading=null;
  function resetAccount(){
    account={profile:state.activeProfile,epoch:state.accountEpoch};
    ++loadId;++editorSeq;clearPreview();
    loading=null;pendingChange=false;stale=false;dailyDraft=null;selectedWindows.clear();
    review=null;data=null;current=null;baseline='';lastRender='';batchMode=false;
    dialog.close();
    for(const id of ['distPlanList','distPlanTotal','distState','distArchivedList','distArchivedTitle',
        'distRecordList','distReviewMessage','distScheduler','distMessage','distResearchResult'])$(id).replaceChildren();
    for(const id of ['distOneTime','distRoot','distName','distKeyword','distPersonaBrief'])$(id).value='';
    $('distPlanFields').hidden=true;
    if($('hostQueueSummary'))$('hostQueueSummary').textContent='正在读取当前账号的托管队列…';
    window.resetHost?.();
    layout();
  }
  function load(force=false){
    if(!sameAccount())resetAccount();
    if(pendingChange)return Promise.resolve(false);
    // 打开自动发布页、点选概要和后台刷新可能同时请求同一份队列。
    if(loading&&!force)return loading;
    const task=loadQueueData(account,++loadId,force).finally(()=>{if(loading===task)loading=null;});
    loading=task;
    return task;
  }
  async function loadQueueData(owner,seq,force){
    const origin=owner.profile;
    const editor=editorSeq, before=force&&current?formKey():null;
    try {
      const value=await request('/api/distribution?profile_dir='+encodeURIComponent(origin));
      if(!sameAccount(owner)||seq!==loadId)return false;
      // 重新读取期间已经切换任务或继续输入，只更新队列状态，不覆盖新的编辑。
      if(force&&current&&(editor!==editorSeq||before!==formKey()))force=false;
      if(value.profile_dir!==origin&&(value.profile_dir!==undefined||Array.isArray(value.plans)))
        throw Error('托管队列与当前账号不符，请重新读取规则。');
      const windowsChanged=JSON.stringify(value.schedule_windows||[])!==JSON.stringify(data?.schedule_windows);
      data=value;
      const scheduler=data.scheduler;
      $('distScheduler').textContent=scheduler?.running
        ? '后台调度运行中'+(scheduler.last_scan_at?' · 上次检查 '+new Date(scheduler.last_scan_at*1000).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai'})+'（北京时间）':' · 正在首次检查')
        : '后台调度未就绪，请检查本机服务。';
      data.batches??=[];
      data.schedule_windows??=[];
      if(!Array.isArray(data.plans))data.plans=[{name:'每日计划',...data.plan}];
      Object.assign(tagLimits,data.hosted_template?.tag_limits||{});
      const active=data.plans.filter(p=>!p.archived);
      const selected=current&&active.find(p=>p.plan_id===current.plan_id);
      if(force||!current){
        $('distPlanFields').hidden=false;
        selectPlan(selected||active[0]||newPlan());
        albumHint();
        const v=data.vision;
        $('visionProvider').value=v.provider;
        $('visionProtocol').value=v.protocol;
        $('visionBase').value=v.base_url;
        $('visionModel').value=v.model;
        $('visionCount').value=v.max_images;
        $('distPersonaBrief').value=data.personas[personaPlatform]?.brief||'';
      }else{
        if(windowsChanged){
          renderWindows();
          if($('distTimeMode').value==='windows'&&windowWarning())clearPreview();
        }
        if(current.plan_id!==''){
          if(!batchMode&&selected&&selected.version!==current.version&&!changed()&&!$('distOneTime').value.trim()){
            selectPlan(selected);
          }else if(!selected||selected.version!==current.version){
            stale=true;clearPreview();
          }else current=selected;
        }
        renderPlans();
      }
      $('visionKey').placeholder=data.vision.has_key?'密钥已保存，留空保持':'尚未配置密钥';
      $('visionStatus').textContent=data.vision.video_frames_available?'支持图片识别与视频抽帧识别':'支持图片识别，视频抽帧组件尚未安装';
      renderRecords();
      return true;
    } catch(e){
      if(sameAccount(owner)&&seq===loadId){
        if($('hostQueueSummary'))$('hostQueueSummary').textContent='托管队列读取失败，请打开队列重新读取规则。';
        feedback(e.message);
      }
      return false;
    }
  }
  async function showRecords(){
    review=null;lastRender='';
    $('distReviewMessage').textContent='状态不明时，请先到对应平台作品管理核实。';
    if(await load()&&!dialog.open)dialog.showModal();
  }
  function pickRebookSlot(day,target){
    // 内嵌浏览器可能直接取消 window.prompt。单独的对话框也能在列表刷新时保留输入。
    return new Promise(resolve=>{
      const box=document.createElement('dialog');
      box.id='distRebook';
      box.setAttribute('aria-labelledby','distRebookTitle');
      box.innerHTML=`<h2 id="distRebookTitle">延后预约</h2>
        <p>只调整 ${esc(target)}。其他平台保持原样，保存后不会提交。</p>
        <label>北京时间 · ${esc(day)}<input autofocus maxlength="5" placeholder="HH:MM" autocomplete="off"></label>
        <p role="status">请用 24 小时制，至少预留 2 小时 15 分钟。</p>
        <div class="dist-actions"><button type="button">取消</button>
        <button type="button" class="primary">核对时间</button></div>`;
      const field=box.querySelector('input'),note=box.querySelector('[role=status]');
      const [cancel,save]=box.querySelectorAll('button');
      let slot=null;
      box.onclose=()=>{box.remove();resolve(box.returnValue==='save'?slot:null);};
      cancel.onclick=()=>box.close();
      field.oninput=()=>{slot=null;save.textContent='核对时间';note.textContent='至少预留 2 小时 15 分钟。';};
      save.onclick=()=>{
        const time=field.value.trim();
        if(!/^([01]\d|2[0-3]):[0-5]\d$/.test(time)){
          note.textContent='请按 HH:MM 填写，例如 15:30。';field.focus();return;
        }
        const next=day+' '+time;
        if(slot===next){box.close('save');return;}
        slot=next;
        note.textContent=target+'将改为北京时间 '+slot+'。';
        save.textContent='确认保存时间';
      };
      document.body.append(box);
      box.showModal();
    });
  }
  const split=v=>v.split(/[,，\n#]+/).map(x=>x.trim()).filter(Boolean);
  function readFields(){
    const windows=!batchMode&&$('distTimeMode').value==='windows';
    return {
      ...(!batchMode?{fx_mode:$('distFxMode').value,xhs_settings:readFx(),plan_visibility:$('distVisibility').value}:{}),
      root_path:$('distRoot').value.trim(),daily_count:Number($('distCount').value),
      time_mode:windows?'windows':'fixed',windows:windows?[...selectedWindows]:[],
      times:windows?[]:split($('distTimes').value),mode:batchMode?'review':$('distMode').value,
      copy_mode:$('distCopyMode').value,copy_style:$('distCopyStyle').value,max_images:Number($('distMaxImages').value),
      tags:activeTags(),use_vision:aiMode()&&$('distVision').checked,
      targets:[...document.querySelectorAll('[data-dist-target]:checked')].map(e=>e.dataset.distTarget),
      order:$('distOrder').value==='latest'?'latest':'sequential',kind:$('distKind').value,keyword:$('distKeyword').value.trim(),
      keyword_exact:$('distKeywordExact').checked,
      fixed_title:$('distFixedTitle').value.trim(),fixed_content:$('distFixedContent').value.trim(),
      batch_times:batchMode?split($('distBatchTimes').value):[],
      // 04：用途、话题模板来源和平台合集。分类记忆留在已保存的规则里，不在表单里改。
      purpose:$('distPurpose').value,template_name:aiMode()?'':$('distTemplate').value,
      album_mode:$('distAlbumMode').value,album_fallback:$('distAlbumFallback').value,
      album_general:$('distAlbumGeneral').value.trim(),album_male:$('distAlbumMale').value.trim(),
      album_female:$('distAlbumFemale').value.trim(),
      album_platform:Object.fromEntries([...document.querySelectorAll('[data-dist-album-skip]:checked')].map(e=>[e.dataset.distAlbumSkip,'none']))
    };
  }
  function readPlan(){
    if(!batchMode&&$('distTimeMode').value==='windows'&&windowWarning())throw Error(windowWarning());
    const platformSettings={...platformWorkspace.getSettings()};
    if(!batchMode){
      // 自定义照片没有合集控件。托管只保留本计划已保存的合集，不沿用单篇编辑器的选择。
      for(const platform of ['douyin','channels']){
        const collection=current?.config.platform_settings?.[platform]?.collection||'不选择合集';
        platformSettings[platform]={...platformSettings[platform],collection};
      }
    }
    const fields=readFields();
    if(fields.fx_mode==='custom'){
      if(!Array.isArray(data?.logo_library))throw Error('请先重启本机服务并刷新页面，再保存独立水印与 Logo。');
      const fx=fields.xhs_settings.fx_params;
      if(!fx.watermark_enabled&&!fx.logo_enabled)throw Error('请填写水印文字、选择 Logo，或选择关闭两项。');
      if(!$('distWatermarkOpacity').checkValidity()||!fx.watermark_opacity||!$('distLogoScale').checkValidity()||!fx.logo_scale)
        throw Error('水印不透明度须为 1～100，Logo 宽度须为 2～100。');
    }
    const xhsSettings={...currentPayload(),...fields.xhs_settings};
    if(!batchMode){
      const scope=fields.plan_visibility;
      if(!xhsVisibility[scope])throw Error('请重新确认本计划的可见范围。');
      if(scope!=='public'&&fields.targets.includes('channels'))throw Error('视频号只支持公开，请取消勾选视频号，或明确选择公开。');
      xhsSettings.visibility=xhsVisibility[scope];
      platformSettings.douyin.visibility=scope;
      platformSettings.channels.visibility='public';
      delete fields.plan_visibility;
    }
    return {...fields,platform_settings:platformSettings,xhs_settings:xhsSettings};
  }
  async function action(button,fn){
    const owner=account;
    button.disabled=true;
    try{await fn();}catch(e){if(sameAccount(owner)){feedback(e.message);if(dialog.open)$('distReviewMessage').textContent=e.message;}}
    finally{button.disabled=false;syncControls();}
  }
  function startBatch(){
    if(!batchMode)dailyDraft={
      config:readFields(),dirty:changed(),fixedTags:$('distTags').value,aiTags:$('distAiTags').value,
      template:$('distTemplate').value,vision:$('distVision').checked,
      times:$('distTimes').value,windows:[...selectedWindows],
    };
    ++editorSeq;clearPreview();
    batchMode=true;
  }
  async function openBatch(root,targets,order){
    if(!sameAccount())resetAccount();
    const owner=account;
    showView('automation');
    if(!current)await load();
    if(!current||!sameAccount(owner)||pendingChange)return;
    const c=current.config;
    startBatch();
    const selected=Array.isArray(targets)&&targets.length?targets:c.targets;
    const times=c.times?.length>=2?c.times.slice(0,2):(!c.times?.length||c.times[0]==='12:00'?['12:00','21:00']:['12:00',c.times[0]].sort());
    fill({...c,root_path:root||c.root_path,targets:selected,order:order||c.order,daily_count:2,times});
    $('distBatchCount').value='15';
    $('distMessage').textContent='本次批量操作不会更改每日计划。';
    $('dailyDistribution').scrollIntoView({block:'start'});
  }
  $('distCopyMode').onchange=layout;
  $('distKind').onchange=layout;
  $('distPurpose').onchange=()=>{
    if($('distPurpose').value&&$('distCopyMode').value==='sidecar')$('distCopyMode').value='fixed';
    layout();
  };
  $('distTemplate').onchange=e=>applyTemplate(e.target.value);
  $('distTemplateRead').onclick=e=>action(e.target,reloadTemplates);
  $('distTemplateDefault').onclick=()=>{
    $('distTags').value=(data?.hosted_template?.tags||['艺考照','27届艺考照','北京艺考照','艺考妆造','艺考证件照']).join(', ');
    tagsFeedback();formChanged();
  };
  $('distTemplateOriginal').onclick=e=>{const chip=e.target.closest('[data-chip]');if(chip){toggleTag(chip.dataset.chip);formChanged();}};
  $('distTags').oninput=$('distAiTags').oninput=tagsFeedback;
  document.addEventListener('change',e=>{if(e.target.matches('[data-dist-target],[data-dist-album-skip]'))tagsFeedback();});
  $('distManageWindows').onclick=()=>{
    showView('profile');
    $('commonWindowsGroup').scrollIntoView({block:'center'});
  };
  $('distTimeMode').onchange=()=>{layout();$('distCount').onchange();};
  $('distCount').onchange=()=>{
    const count=Number($('distCount').value), times=split($('distTimes').value).slice(0,count);
    for(const t of ['12:00','21:00','16:00']){
      if(times.length<count&&!times.includes(t))times.push(t);
    }
    $('distTimes').value=times.sort().join(', ');
    windowHint();formChanged();
  };
  $('distDailyTab').onclick=()=>{
    if(batchMode&&current&&sameAccount()&&!pendingChange){
      const draft=dailyDraft;
      ++editorSeq;batchMode=false;dailyDraft=null;
      fill({...draft.config,windows:draft.windows,template_name:draft.template,use_vision:draft.vision});
      $('distTimes').value=draft.times;
      $('distTags').value=draft.fixedTags;
      $('distAiTags').value=draft.aiTags;
      tagsFeedback();syncControls();
      $('distMessage').textContent='';
    }
  };
  // From the original XHS-only panels, keep the current distribution draft and its targets.
  async function openFolderTab(tab,planId){
    if(!sameAccount())resetAccount();
    const owner=account;
    showView('automation', tab === 'distDailyTab');
    if((!current||planId)&&!await load())return false;
    if(!sameAccount(owner)||!current||pendingChange)return false;
    $(tab).onclick();
    if(planId){
      const plan=data.plans.find(p=>!p.archived&&p.plan_id===planId);
      if(!plan){feedback('未找到当前账号的这项任务，可能已归档，请重新读取规则。');return false;}
      if(planId!==current.plan_id||stale){
        if(!mayDiscard())return false;
        selectPlan(plan);
      }
    }
    $('dailyDistribution').scrollIntoView({block:'start'});
    return true;
  }
  function openQueue(planId){return openFolderTab('distDailyTab',planId);}
  for(const id of ['openHostingQueue','openFolderPlans']){
    if($(id))$(id).onclick=()=>window.distributionUI.openQueue();
  }
  if($('hostQueueSummary'))$('hostQueueSummary').onclick=e=>{
    const id=e.target.closest('[data-plan-id]')?.dataset.planId;
    if(id&&sameAccount()&&!pendingChange)return window.distributionUI.openQueue(id);
  };
  if($('openFolderBatch'))$('openFolderBatch').onclick=()=>openFolderTab('distBatchTab');
  $('distBatchTab').onclick=()=>{
    if(!batchMode&&current&&sameAccount()&&!pendingChange){
      startBatch();
      $('distCount').value='2';$('distCount').onchange();
      $('distBatchCount').value='15';
      layout();$('distMessage').textContent='仅制作待确认预览，不会更改每日计划。';
    }
  };
  $('distChooseRoot').onclick=e=>action(e.target,async()=>{
    const owner=account,seq=editorSeq;
    const chosen=await request('/api/choose-folder',{});
    if(chosen.path&&sameAccount(owner)&&seq===editorSeq){
      $('distRoot').value=chosen.path;formChanged();
    }
  });
  async function planRequest(operation,body={}){
    const owner=account, seq=editorSeq;
    if(batchMode||!current||stale||!sameAccount(owner)||state.restoringAccount)throw Error('计划或账号已变化，请重新读取规则。');
    const {plan_id,version}=current;
    const mutates=!['preview','preview-cancel'].includes(operation);
    if(mutates){
      if(pendingChange)throw Error('请等待当前操作完成。');
      ++loadId;loading=null;pendingChange=true;
      syncControls();
    }
    try{
      const response=await request('/api/distribution/plan-'+operation,{plan_id,version,...body});
      if(!sameAccount(owner)||seq!==editorSeq)return null;
      if(response.profile_dir!==undefined&&response.profile_dir!==owner.profile)throw Error('账号不匹配，请重新读取规则。');
      return response;
    }finally{
      if(mutates&&sameAccount(owner)){pendingChange=false;syncControls();}
    }
  }
  async function updatePlan(operation,body){
    const owner=account;
    const result=await planRequest(operation,body);
    if(!result||!sameAccount(owner))return false;
    const plan=result.plan;
    if(current.plan_id===undefined&&!plan?.plan_id)return load(true);
    if(!plan?.plan_id||!Number.isInteger(plan.version))throw Error('未收到计划版本，请重新读取规则。');
    if(current.plan_id&&current.plan_id!==plan.plan_id)throw Error('返回的计划不匹配，请重新读取规则。');
    ++loadId;
    const index=data.plans.findIndex(p=>p.plan_id===plan.plan_id);
    if(index<0)data.plans.push(plan);else data.plans[index]=plan;
    if(plan.archived)selectPlan(data.plans.find(p=>!p.archived)||newPlan());
    else if(operation==='category'){
      ++editorSeq;clearPreview();current=plan;renderPlans();
    }else selectPlan(plan);
    return true;
  }
  function savedPlan(){
    if(!current?.config.root_path||current.plan_id===''||changed())throw Error('请先保存当前计划。');
    if(current.config.enabled)throw Error('请先暂停当前计划。');
    return current.config;
  }
  async function savePlan(){
    if(!current?.plan_id&&queueFull())throw Error('托管队列已满，请先归档不再使用的任务。');
    if(current?.config.enabled)throw Error('请先暂停当前计划。');
    const name=$('distName').value.trim();
    if(!name||name.length>40)throw Error('请填写 1～40 字的计划名称。');
    if(!tagsFeedback())throw Error('话题超过所选平台的上限，请在原列表里删减后再保存。系统不会自动截断。');
    const config=readPlan();
    checkSchedule(config);
    if(!await updatePlan('save',{name,config}))return false;
    feedback(`「${name}」已保存，尚未启用。`);
    return true;
  }
  $('distSave').onclick=e=>action(e.target,savePlan);
  $('distBuild').onclick=e=>action(e.target,async()=>{
    savedPlan();
    if(!await planRequest('build'))return;
    clearPreview();await showRecords();feedback('已制作一组待确认草稿，素材已占用，未提交发布。');
  });
  // ---- 04 预览下一组：不上传、不占用、不改名、不排期、不发布 ----
  const thumb=p=>'/api/image/thumb?path='+encodeURIComponent(p), large=p=>'/api/image?path='+encodeURIComponent(p);
  async function runPreview(){
    if(!current||!sameAccount()||state.restoringAccount)throw Error('当前账号的托管队列尚未加载，请重新读取规则。');
    if(aiMode())throw Error('本地预览不调用 AI。请先保存，再制作一组待确认草稿。');
    clearPreview();
    const seq=previewSeq,key=formKey();
    const savedAutomatic=current.plan_id&&current.config.mode==='automatic'&&!changed();
    const r=await planRequest('preview',{config:savedAutomatic?{}:readPlan()});
    if(!r||seq!==previewSeq||key!==formKey())return;
    previewForm=key;
    renderPreview(r.preview);
    $('distPreviewPanel').scrollIntoView({block:'start'});
  }
  function renderPreview(p){
    preview=p;
    const panel=$('distPreviewPanel');
    panel.hidden=false;
    if(p.local_only){panel.innerHTML='<header><h3>预览下一组</h3><span class="muted">不上传、不占用、不改名、不排期、不发布</span></header><p>'+esc(p.message)+'</p>';preview=null;return;}
    if(p.empty){panel.innerHTML='<header><h3>预览下一组</h3></header><p>暂无可预览的素材组：'+esc(p.message)+'</p>';preview=null;return;}
    const enabled=current.config.enabled;
    const missing=p.missing||[], ready=p.ready&&!enabled, platforms=Object.entries(p.platforms);
    const pictures=p.images.map((i,n)=>`<a href="${large(i.path)}" target="_blank" rel="noopener" title="第 ${n+1} 张 · ${esc(i.role==='collage'?'拼图（前四张）':'来源 '+i.source)}"><img src="${thumb(i.path)}" alt="${esc(i.name)}" loading="lazy"><span>${n+1}. ${esc(i.role==='collage'?'拼图':'单图')}</span></a>`).join('');
    // 成片预览给出真实封面（点击看大图），而不是只列文件名。
    const fx=p.render?.params||{};
    const effectLabels=[fx.watermark_text&&'文字水印「'+fx.watermark_text+'」',fx.logo_path&&'Logo'].filter(Boolean);
    const media=p.video
      ?(missing.some(item=>item.key==='render')?'<p class="dist-warning">成片加工失败，已阻止制作。</p>'
        :`${videoPlayer('preview',p.id,p.cover)}<p>视频成片：${esc(p.video.split('/').pop())} · ${p.render_digest?'已添加 '+esc(effectLabels.join(' 和 ')):'沿用原片'}</p>`)
      :`<div class="dist-preview-images">${pictures}</div><p class="muted">原图顺序：${p.order.map(esc).join(' → ')}${p.render.collage?' · 已加拼图':''}</p>`;
    // 合集按实际选中的平台逐个列出：不选合集的平台也写明，不沿用编辑页里的旧合集。
    const albumList=Object.keys(p.album.names||{});
    // 未选用途时合集来自旧计划的平台设置，按实际预览值展示。
    const album=p.purpose===''
      ?`<ul>${platforms.map(([pl,v])=>`<li>${esc(names[pl])}：${esc(v.album||'不选择合集')}</li>`).join('')}</ul>`
      :p.album.mode==='none'
      ?`<p>按设置不选择合集：${albumList.map(pl=>esc(names[pl])).join('、')||'所选平台'}均为「不选择合集」。</p>`
      :albumList.length
        ?`<p>${esc({general:'通用合集',male:'男生合集',female:'女生合集'}[p.album.category]||'未确定')} <small>依据：${esc({configured:'规则设置',folder:'文件夹名明确标注',metadata:'素材元数据',memory:'上次指定并记住',fallback:'没有可靠标记，使用通用合集'}[p.album.source]||'没有可靠标记')}</small></p><ul>${albumList.map(pl=>`<li>${esc(names[pl])}：${esc(p.album.names[pl]||'不选择合集')}</li>`).join('')}</ul>`
        :'<p class="dist-warning">合集尚未确定：请先处理下方缺失项。</p>';
    // 标题按平台实际会填写的字段展示：视频号视频只有短标题，填不了的平台写明原因。
    const titleCell=v=>v.error?`<span class="dist-warning">${esc(v.note||'这一项无法填写')}</span>`
      :v.title_filled?esc(v.title):`短标题：${esc(v.short_title||'（空）')}<small>（完整标题不填写）</small>`;
    const rows=platforms.map(([pl,v])=>`<tr><td>${esc(names[pl])}</td><td>${esc(v.account)}</td><td>${titleCell(v)}</td><td>${v.tags.map(t=>'#'+esc(t)).join(' ')}</td><td>${esc(v.album||'不选择合集')}<small>（字段 ${esc(p.album.field[pl]||'')}）</small></td><td>${v.files.map(esc).join('<br>')}</td></tr>`).join('');
    const gaps=missing.map(m=>`<li>${esc(names[m.platform]?names[m.platform]+'：':'')}${esc(m.message)} ${m.fix==='template'?'<button type="button" data-gap="template">重新读取模板</button>':m.fix==='category'?`<select data-preview-category aria-label="为这位客户指定分类"><option value="">指定分类</option><option value="male">男生</option><option value="female">女生</option></select><button type="button" data-gap="category">记住</button>`:m.fix==='album'?'<button type="button" data-gap="album">设置合集</button>':m.fix==='account'?'<button type="button" data-gap="account">去连接账号</button>':''}</li>`).join('');
    const shown=p.platform_names.map(n=>names[n]||n);
    const checked=p.same_source
      ?(shown.length>1?'已核对：'+shown.map(esc).join('、')+'的正文、话题和'+(p.video?'成片':'图片')+'完全一致，标题在填写标题的平台逐字相同'
        :'已核对：本次只有'+shown.map(esc).join('、')+'一个平台，发出的就是以上内容')
      :'所选平台的文案、话题或图片尚不一致，已阻止制作';
    panel.innerHTML=`<header><h3>预览下一组 · ${esc($('distName').value)}</h3><span class="muted">不上传、不占用、不改名、不排期、不发布</span><button type="button" id="distPreviewClose">关闭预览</button></header>
      <p><strong>${esc(p.purpose_name||'原方式')}</strong> · ${esc(visibilityLabel($('distVisibility').value))} · ${esc(p.group.client_name||p.group.name)} <small>${esc(p.group.relative_path)}</small> · 计划北京时间 ${esc(p.slot||'暂无空余时段（不会改为立即发布）')}</p>
      <div class="dist-preview-grid">
        <div><h4>${p.video?'实际成品（1 个视频）':`实际成品（${p.images.length} 张，顺序即发布顺序，点击看大图）`}</h4>${media||'<p class="dist-warning">没有生成成品：见下方缺失项。</p>'}</div>
        <div><h4>文案（所选平台同一份）</h4><p><strong>${esc(p.copy.title)}</strong></p><p>${esc(p.copy.content)}</p><p>${p.tags.map(t=>'#'+esc(t)).join(' ')}</p>
        <p class="muted">话题来源：${p.template.source==='account'?'账号模板「'+esc(p.template.name)+'」':'手动保存'} · ${checked}</p>
        <h4>合集</h4>${album}</div>
      </div>
      <table class="dist-preview-table"><thead><tr><th>平台</th><th>账号</th><th>实际填写的标题</th><th>话题</th><th>合集</th><th>发出的文件</th></tr></thead><tbody>${rows}</tbody></table>
      ${platforms.some(([,v])=>v.note&&!v.error)?`<p class="muted">${platforms.filter(([,v])=>v.note&&!v.error).map(([pl,v])=>esc(names[pl]+'：'+v.note)).join('；')}</p>`:''}
      ${missing.length?`<div class="dist-missing"><strong>还缺 ${missing.length} 项，补齐后才能确认、仅填写或提交：</strong><ul>${gaps}</ul></div>`:enabled?'<p>当前计划运行中，手动执行前请先暂停。</p>':'<p class="dist-ready">缺失项：无。可以确认、仅填写或提交。</p>'}
      <div class="dist-actions">
        <button type="button" data-preview-action="confirm" ${ready?'':'disabled'} title="占用这一组和时段，冻结为待确认任务，不上传">确认这一组（占用，不上传）</button>
        <button type="button" data-preview-action="fill" ${ready?'':'disabled'} title="上传、填写并核对官方页面后停下，不点发布">仅填写（上传后停下）</button>
        <button type="button" data-preview-action="submit" ${ready?'':'disabled'} title="上传、填写并提交官方定时发布">提交（上传并定时发布）</button>
        <button type="button" data-preview-action="enable" ${enabled?'disabled':''} title="按保存的规则提前制作并排期">启用托管（每日循环）</button>
      </div>
      ${!enabled&&$('distMode').value==='automatic'?`<div class="dist-actions">
        <button type="button" data-preview-action="host-preview" class="primary" ${ready&&current.plan_id&&!changed()?'':'disabled'}>仅托管预览这一组</button>
        <span>${!current.plan_id||changed()?'先保存全自动计划，再重新预览。':'后台会实际上传并提交官方定时预约，仅此一组，不会次日续发。'}</span>
      </div>`:''}`;
  }
  async function enablePlan(){
    const c=savedPlan();
    checkSchedule(c,true);
    const ids=c.targets.map(p=>[names[p],c.account_names?.[p]||'需重新绑定'].join(' · '));
    if(c.time_mode==='windows'&&windowWarning())throw Error(windowWarning());
    if(!confirm([`启用每日计划「${current.name}」？`,c.root_path,purposeLabel(c)+' · '+keywordLabel(c),copyLabel(c),ids.join('，'),visibilityLabel(planVisibility(c)),`每天 ${c.daily_count} 组，北京时间 ${scheduleSummary(c)}`,
        c.mode==='automatic'?`全自动会实际提交定时预约，可能在启用后立即开始。平台按所选北京时间安排${planVisibility(c)==='public'?'公开':'发布'}。暂停托管不会撤销已提交的预约。`:'仅制作草稿，仍需逐条确认。'].join('\n')))return;
    if(await updatePlan('enable',{enabled:true,auto_submit_confirmed:true}))feedback(`「${current.name}」已启用。`);
  }
  async function enableHosting(){
    // 从预览启用托管：先把表单里的规则保存下来，再走和「启用托管」按钮完全相同的确认流程。
    if(await savePlan())await enablePlan();
  }
  async function previewAction(actionName){
    const id=preview?.id;
    if(!id||previewForm!==formKey())throw Error('请先预览下一组。');
    if(current.config.enabled)throw Error('请先暂停当前计划。');
    if(actionName==='enable'){await enableHosting();return;}
    if(!preview.ready)throw Error('请先补齐缺失项。');
    if(actionName==='host-preview'){
      const c=savedPlan();
      if(c.mode!=='automatic'||!preview.slot)throw Error('请保存全自动计划，并重新预览定时时刻。');
      checkSchedule({...c,only_preview:{slot:preview.slot}},true);
      const accounts=Object.entries(preview.platforms).map(([p,v])=>names[p]+' · '+v.account+' ('+v.account_id+')');
      if(!confirm([`仅托管「${preview.group.client_name||preview.group.name}」这一组？`,...accounts,
          `后台将实际上传并提交官方定时预约，计划北京时间 ${preview.slot} 发布，可见范围为${visibilityLabel(planVisibility(c))}。`,
          '本计划完成这一组就停止，不换客户、不顺延。平台营销限制或人机验证仍需本人处理。已提交的预约需在平台取消。'].join('\n')))return;
      if(await updatePlan('host-preview',{preview_id:id,auto_submit_confirmed:true}))
        feedback('仅本组已交给后台扫描。请在分发记录核对定时与发布结果。');
      return;
    }
    const notes={fill:'将把这一组上传到官方页面并填写，核对后停下，不点发布。继续吗？',
      submit:'将上传这一组并提交官方定时发布，之后需要在官方取消才能撤回。确认提交吗？'};
    if(notes[actionName]&&!confirm(`「${$('distName').value}」\n${notes[actionName]}`))return;
    const r=await planRequest('preview-confirm',{preview_id:id,action:actionName,confirmed:actionName==='submit'});
    if(!r)return;
    clearPreview();
    feedback(r.message);
    await showRecords();
  }
  $('distPreviewPanel').onclick=e=>{
    const button=e.target.closest('[data-preview-action]');
    if(button){if(!button.disabled)action(button,()=>previewAction(button.dataset.previewAction));return;}
    if(e.target.id==='distPreviewClose'){
      action(e.target,async()=>{
        const id=preview?.id;
        clearPreview();
        if(id)await planRequest('preview-cancel',{preview_id:id});
      });
      return;
    }
    const gap=e.target.closest('[data-gap]')?.dataset.gap;
    if(gap==='template'){action(e.target,reloadTemplates);return;}
    if(gap==='album'){$('distAlbumBox').open=true;$('distAlbumBox').scrollIntoView({block:'center'});return;}
    if(gap==='account'){showView('profile');return;}
    if(gap==='category'){
      if(current.plan_id===''){feedback('请先保存本计划，再预览并指定分类。');return;}
      const category=$('distPreviewPanel').querySelector('[data-preview-category]')?.value;
      if(!category){feedback('请先选择男生或女生。');return;}
      action(e.target,async()=>{
        if(await updatePlan('category',{client:preview.group.client_name||preview.group.name,category}))await runPreview();
      });
    }
  };
  $('distPreview').onclick=e=>action(e.target,runPreview);
  $('distEnable').onclick=e=>action(e.target,enablePlan);
  $('distPause').onclick=e=>action(e.target,async()=>{
    if(await updatePlan('enable',{enabled:false}))feedback(`已暂停「${current.name}」。已交给官方的定时内容需在官方取消。`);
  });
  $('distArchive').onclick=e=>action(e.target,async()=>{
    savedPlan();
    const name=current.name;
    if(!confirm(`归档「${name}」？归档后不能再启用此计划。重建同名计划会重新计算每日组数，今天可能多发。只改时间或素材路径，请取消并编辑原计划。历史记录保留，已提交的定时内容需在官方取消。`))return;
    if(await updatePlan('archive',{}))feedback(`「${name}」已归档。`);
  });
  $('distRefresh').onclick=()=>{if(mayDiscard())return load(true);};
  $('distRunOnce').onclick=e=>action(e.target,async()=>{
    const c=savedPlan();
    const slot=$('distOneTime').value.trim();
    const accounts=(c.targets||[]).map(t=>[names[t],c.account_names?.[t]||'需重新绑定'].join(' · ')).join('，');
    const automatic=c.mode==='automatic';
    if(!confirm([`按已保存计划「${current.name}」只执行一组？`,c.root_path,accounts,visibilityLabel(planVisibility(c)),slot?'北京时间 '+slot:'发布方式为立即发布',
        automatic?'已授权时将实际上传并提交 1 组素材，未授权时停在待确认。':'仅生成 1 组待确认任务，不上传、不提交。',
        '所选平台共用同一份文案，执行完不会启用每日计划。'].join('\n')))return;
    feedback('正在按规则选材并生成这一组…');
    const result=await planRequest('run-once',{slot});
    if(!result)return;
    feedback(result.batches?.[0]?.state==='paused'?'已生成一组待确认任务，尚未提交。':'已生成一组任务，请在分发记录中核对进度。');
    clearPreview();
    await showRecords();
  });
  $('distRecords').onclick=showRecords;
  $('distBuildMany').onclick=e=>action(e.target,async()=>{
    if(!batchMode||!sameAccount()||state.restoringAccount)throw Error('请重新打开手动批量。');
    const owner=account, config=readPlan(), count=Number($('distBatchCount').value);
    if(!Number.isInteger(count)||count<1||count>15)throw Error('每次可制作 1～15 条预览');
    feedback('正在处理素材和文案，草稿会逐条保存到分发记录…');
    const result=await request('/api/distribution/build-many',{config,count});
    if(!sameAccount(owner))return;
    const ids=result.batches.map(b=>b.id);
    review={origin:owner.profile,ids,selected:new Set(ids)};
    lastRender='';
    ++loadId;loading=null;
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
    const batch=review;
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
      if(review!==batch||batch.origin!==state.activeProfile)return;
      const remaining=batch.ids.filter(id=>!ids.includes(id)&&data.batches.some(b=>b.id===id&&b.state==='paused'));
      if(!remaining.length){
        feedback('已确认 '+ids.length+' 条，后台将按排期执行。');
        await showRecords();
      }else{
        // 仅继续审核本批未确认的预览。先清空勾选，刷新失败也不能重复提交上一批。
        review={origin:batch.origin,ids:remaining,selected:new Set()};
        const message='已确认 '+ids.length+' 条。剩余 '+remaining.length+' 条尚未勾选。可继续勾选，或查看全部记录跟进执行结果。';
        feedback(message);
        $('distReviewMessage').textContent=message;
        renderRecords();
        await load();
      }
    }catch(error){$('distReviewMessage').textContent=error.message;}
    finally{approving=false;syncApproval();}
  };
  layout();
  function visionForm(){return {provider:$('visionProvider').value,protocol:$('visionProtocol').value,base_url:$('visionBase').value.trim(),model:$('visionModel').value.trim(),api_key:$('visionKey').value.trim(),max_images:Number($('visionCount').value)};}
  $('visionProvider').onchange=()=>{const p=data?.vision.presets[$('visionProvider').value];if(p){$('visionProtocol').value=p.protocol;$('visionBase').value=p.base_url;$('visionModel').value=p.model;}};
  $('visionSave').onclick=e=>action(e.target,async()=>{await request('/api/vision/save',visionForm());$('visionKey').value='';await load();$('visionStatus').textContent='识图配置已保存。';});
  $('visionTest').onclick=e=>action(e.target,async()=>{const r=await request('/api/vision/test',visionForm());$('visionStatus').textContent=r.message;});
  $('visionClear').onclick=e=>action(e.target,async()=>{if(confirm('清除图片识别密钥？')){await request('/api/vision/save',{clear_key:true});$('visionKey').value='';await load();}});
  $('distPersonaPlatform').value=personaPlatform;$('distPersonaPlatform').onchange=()=>{personaPlatform=$('distPersonaPlatform').value;$('distPersonaBrief').value=data?.personas[personaPlatform]?.brief||'';};
  $('distPersonaSave').onclick=e=>action(e.target,async()=>{if(confirm('确认这段信息可作为账号真实背景用于后续文案？')){await request('/api/distribution/persona-save',{platform:personaPlatform,brief:$('distPersonaBrief').value,confirmed:true});await load();feedback('账号补充定位已确认保存。');}});
  $('distResearch').onclick=e=>action(e.target,async()=>{const r=await request('/api/distribution/persona-research',{platform:personaPlatform,brief:$('distPersonaBrief').value,query:$('distResearchQuery').value});$('distResearchResult').innerHTML='<h3>待确认建议（尚未保存）</h3><pre>'+esc(r.suggestion)+'</pre>'+r.sources.map(x=>'<p><a target="_blank" rel="noopener noreferrer" href="'+esc(x.url)+'">'+esc(x.title)+'</a></p>').join('');});
  $('distRecordList').onclick=e=>{const b=e.target.closest('button');if(!b)return;action(b,async()=>{
    if(b.dataset.linkVideo)return linkVideo(b);
    if(b.dataset.rebook){
    const batch=data.batches.find(row=>row.id===b.dataset.rebook);
    if(!batch)throw Error('任务已变化，请刷新后再试');
    const platforms=batch.steps.filter(s=>s.state==='failed').map(s=>s.platform);
    const target=platforms.map(p=>names[p]).join('、');
    const owner=account,slot=await pickRebookSlot(batch.plan_day,target);
    if(!slot||!sameAccount(owner)||!dialog.open)return;
    await request('/api/distribution/rebook',{id:batch.id,slot,platforms,updated_at:batch.updated_at,confirmed:true});
  }if(b.dataset.resume){if(!confirm('仅继续尚未尝试提交的平台？已提交和结果未知的平台都会跳过，不会重发。本次操作不会重新启用已暂停的每日计划。'))return;await request('/api/distribution/resume',{id:b.dataset.resume,remaining_only:true});}if(b.dataset.retry){if(!confirm('只重试'+names[b.dataset.platform]+'？已成功和结果未知的平台都不会重发。本次操作不会重新启用已暂停的每日计划。'))return;await request('/api/distribution/resume',{id:b.dataset.retry,remaining_only:true,platforms:[b.dataset.platform]});}if(b.dataset.check){await request('/api/distribution/reconcile',{id:b.dataset.check,platform:b.dataset.platform});}if(b.dataset.cancel){if(!confirm('取消这条尚未提交的任务？'))return;await request('/api/distribution/cancel',{id:b.dataset.cancel});}if(b.dataset.resolve){if(!confirm('你已在官方作品管理逐条核对这条内容的结果了吗？'))return;await request('/api/distribution/resolve',{id:b.dataset.resolve,platform:b.dataset.platform,state:b.dataset.state,step_updated_at:Number(b.dataset.stepTime)||undefined,confirmed:true});}await load();});};
  const original=window.loadAutomation;
  window.loadAutomation=async function(...args){await Promise.all([load(),original?.(...args)]);};
  window.distributionUI={showRecords,attach,load,resetAccount,openQueue,openBatch,readPlan,fill,layout,applyTemplate,tagsFeedback,runPreview,previewAction,enableHosting,get preview(){return preview;}};attach();load();
  setInterval(()=>{if((dialog.open||current?.config.only_preview)&&!approving&&!pendingChange)load();},4000);
})();
