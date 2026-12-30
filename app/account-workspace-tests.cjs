const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");

function workspace() {
  const elements = new Map();
  const get = (id) => {
    if (!elements.has(id)) elements.set(id, {
      value: "", textContent: "", innerHTML: "", className: "", style: {}, hidden: false,
      open: false, showModal() { this.open = true; }, close() { this.open = false; },
      listeners: {}, replaceChildren(...nodes) { this.children = nodes; },
      classList: { toggle() {}, add() {}, remove() {} }, querySelectorAll: () => [], querySelector: () => null,
      setAttribute() {}, removeAttribute() {},
      addEventListener(name, listener) { (this.listeners[name] ||= []).push(listener); },
    });
    return elements.get(id);
  };
  const context = vm.createContext({
    document: { getElementById: get, querySelectorAll: () => [], querySelector: () => get("main"), addEventListener() {} },
    setTimeout, clearTimeout, console, confirm: () => true, window: { addEventListener() {} },
    URLSearchParams, location: { search: "", href: "http://localhost/" },
    ResizeObserver: class { observe() {} disconnect() {} },
  });
  const source = fs.readFileSync(path.join(__dirname, "static/app.js"), "utf8")
    .replace('init().catch((err) => log(err.message));', "");
  vm.runInContext(source + "\nglobalThis.workspace = {state, loadProfile, displayProfile, generateProfile, saveProfile, saveSamples, showView, handleNav, loadAccountWorkspace, renderCurrentAccount, currentPayload, generateCopy, invalidateCopies, polishCurrentCopy, selectStyle, firstUsableImage, applyExplicitSize, renderRecommendation, generateCover, saveCover, savePublishPreferences, saveConfig, loadConfig, loadQueueItem, changeGroup, updateQueuePreviewControls, leaveQueuePreview, checkForUpdates, maybeCheckForUpdates, startUpdateChecks, appendImportedPaths, validatePublishImageCount, updateImageCount, renderTopicTemplateTabs, applyLocalTopicTemplate, restorePublishMemory, renderPublishingResources, parseLocalTemplateTopics, saveTemplateFromDialog, deleteTemplateFromDialog, readPlatformTemplates, importPlatformTemplates, persistLocalTemplates, renderManualAlbumChips, addManualAlbum, removeManualAlbum, persistManualAlbums, testTextModel, formatCopyEngine, renderProfile, setManualPending, fillPublish, publishNow, publishScheduled, handleDirectSubmit, confirmPublished, previewSchedule, finishCurrentDraft, useProfileHotKeyword, loadDraft, saveActiveDraft, restoreDraft, ensureCurrentTemplateValid, loadQueue, runQueue, pauseQueue, bindEvents};", context);
  return { context, get, ...context.workspace };
}

test("首次加载已还原固定文案，预览日期不会进入姓名，切换平台更新发布提示", async () => {
  const app=workspace();
  app.state.current={name:'11月1日 合成01'};
  app.context.fetch=async()=>({ok:true,json:async()=>({config:{active_profile:"Default",fixed_template:{
    enabled:false,title_prefix:"27届艺考生",content:"一路顺风",tags:["艺考照"]}}})});
  await app.loadConfig();
  assert.equal(app.get("fixedTitlePrefix").value,"27届艺考生");
  assert.equal(app.get("fixedContent").value,"一路顺风");
  assert.equal(app.get("fixedTitlePreview").textContent,"27届艺考生 × 合成01");
  app.get("syncXhs").checked=false;
  app.get("syncDouyin").checked=true;
  app.get("syncChannels").checked=true;
  vm.runInContext("updatePublishButtonLabel()",app.context);
  assert.match(app.get("publishBtn").title,/抖音、视频号/);
  assert.doesNotMatch(app.get("publishBtn").title,/小红书/);
});

test("local topic template chips render and fill the topic input", () => {
  const app=workspace();
  app.state.localTopicTemplates=[{name:"艺考照",tags:["艺考照","演员资料照"],source:"local"}];
  app.renderTopicTemplateTabs();
  assert.match(app.get("topicTemplateTabs").innerHTML,/艺考照/);
  app.applyLocalTopicTemplate("艺考照");
  assert.equal(app.get("tagsInput").value,"#艺考照 #演员资料照");
  assert.equal(app.state.selectedLocalTemplate,"艺考照");
});

test("local topic templates freeze their exact topics in the publish payload", () => {
  const app=workspace();
  app.state.localTopicTemplates=[{name:"艺考常用",tags:["艺考照","演员资料照"],source:"local"}];
  app.applyLocalTopicTemplate("艺考常用");
  const payload=app.currentPayload();
  assert.equal(payload.local_topic_template,"艺考常用");
  assert.equal(payload.topic_template,"");
  assert.deepEqual(Array.from(payload.tags),["艺考照","演员资料照"]);
});

test("both immediate and scheduled payloads carry local template topics", () => {
  const app=workspace();
  app.state.localTopicTemplates=[{name:"艺考照",tags:["艺考照","演员资料照"],source:"local"}];
  app.applyLocalTopicTemplate("艺考照");
  for (const mode of ["immediate","scheduled"]) {
    app.get("publishMode").value=mode;
    const payload=app.currentPayload();
    assert.deepEqual(Array.from(payload.tags),["艺考照","演员资料照"]);
    assert.equal(payload.local_topic_template,"艺考照");
    assert.equal(payload.topic_template,"");
  }
});

test("local template paste accepts separators, deduplicates, and enforces ten topics", () => {
  const app=workspace();
  assert.deepEqual(Array.from(app.parseLocalTemplateTopics("#艺考照，演员资料照\n#艺考照")),["艺考照","演员资料照"]);
  assert.throws(()=>app.parseLocalTemplateTopics(Array.from({length:11},(_,i)=>`话题${i}`).join(" ")),/1–10/);
});

test("saving a local template sends account-scoped structured template data", async () => {
  const app=workspace();app.state.activeProfile="Profile 2";app.state.localTopicTemplates=[];
  app.get("templateNameInput").value="演员资料";
  app.get("templateTopicsInput").value="#演员资料照 #见组照";
  let sent;
  app.context.fetch=async (url,options)=>{sent={url,body:JSON.parse(options.body)};return {ok:true,json:async()=>({ok:true})};};
  await app.saveTemplateFromDialog();
  assert.equal(sent.url,"/api/config");
  assert.equal(sent.body.profile_dir,"Profile 2");
  assert.deepEqual(sent.body.local_topic_templates,[{name:"演员资料",tags:["演员资料照","见组照"],source:"local"}]);
  assert.match(app.get("templateDialogStatus").textContent,/已保存/);
});

test("account config restores resources, PPToken, publish preferences, and manual pending", async () => {
  const app=workspace();
  app.context.fetch=async()=>({ok:true,json:async()=>({ok:true,config:{
    active_profile:"Profile 2",root_path:"/素材",default_album:"演员合集",default_location:"北京",
    schedule_windows:["19:00-21:00"],default_schedule_window:"19:00-21:00",topic_templates:["手填平台模板"],
    local_topic_templates:[{name:"本地常用",tags:["艺考照"],source:"local"}],last_tags:["艺考照"],last_local_topic_template:"本地常用",
    publishing_resources:{checked_at:"2026-11-06T10:00:00",synced_at:"2026-11-06T10:00:00",templates:[{name:"平台同步模板"}],albums:["合集A"],errors:[]},
    daily_limit:3,visibility:"仅自己可见",publish_mode:"immediate",original_enabled:false,copy_engine:"auto",
    text_provider:"pptoken",text_base_url:"https://example.com/v1",pptoken_model:"gpt-test",has_pptoken_key:true,
    deepseek_model:"deepseek-flash",manual_pending:{history_id:77,title:"待确认标题",created_at:"2026-11-06T10:01:00"},
  }})});
  await app.loadConfig();
  assert.equal(app.state.activeProfile,"Profile 2");
  assert.equal(app.get("visibility").value,"仅自己可见");
  assert.equal(app.get("publishMode").value,"immediate");
  assert.equal(app.get("scheduleWindow").value,"19:00-21:00");
  assert.equal(app.get("originalChk").checked,false);
  assert.equal(app.get("textProvider").value,"pptoken");
  assert.equal(app.get("pptokenSettings").hidden,false);
  assert.equal(app.get("deepseekSettings").hidden,true);
  assert.match(app.get("topicTemplateTabs").innerHTML,/本地常用/);
  assert.equal(app.state.selectedLocalTemplate,"本地常用");
  assert.equal(app.get("tagsInput").value,"#艺考照");
  assert.match(app.get("accountAlbumOptions").innerHTML,/合集A/);
  assert.equal(app.get("confirmManualPublishBtn").hidden,false);
  assert.equal(app.get("prefillPublishBtn").disabled,true);
  assert.equal(app.state.manualPublishes.get("Profile 2").id,77);
});

test("PPToken results display the real configured platform and model", () => {
  const app=workspace();app.get("textProvider").value="pptoken";app.get("pptokenModel").value="gpt-custom";
  assert.equal(app.formatCopyEngine({ai_used:true,provider:"pptoken",provider_label:"PPToken",model:"gpt-custom",engine:"PPToken · gpt-custom"}),"PPToken · gpt-custom");
  assert.equal(app.formatCopyEngine({ai_used:false,engine:"local-template"}),"本地模板");
});

test("importing selected platform templates writes structured local templates", async () => {
  const app=workspace();
  app.state.localTopicTemplates=[];
  app.state.platformImportRows=[{name:"平台模板",topics:["艺考照","见组照"],confirmed:true}];
  app.get("templateImportList").querySelectorAll=()=>[{dataset:{importIndex:"0"}}];
  let sent;
  app.context.fetch=async (url,options)=>{sent={url,body:JSON.parse(options.body)};return {ok:true,json:async()=>({ok:true})};};
  await app.importPlatformTemplates();
  assert.deepEqual(sent.body.local_topic_templates,[{name:"平台模板",tags:["艺考照","见组照"],source:"platform"}]);
  assert.match(app.get("topicTemplateTabs").innerHTML,/平台模板/);
  assert.match(app.get("templateDialogStatus").textContent,/已导入 1 个模板/);
});

test("platform template read failure surfaces the backend message", async () => {
  const app=workspace();app.state.activeProfile="Profile 1";
  app.context.fetch=async ()=>({ok:true,json:async()=>({ok:true,profile_dir:"Profile 1",resources:{templates:[],albums:[],errors:["请先填入一组素材到当前账号的小红书发布页，再同步模板和合集。"]}})});
  await app.readPlatformTemplates();
  assert.match(app.get("templateImportHint").textContent,/读取失败：请先填入一组素材/);
});

test("platform template import reads names, topics, and album options", async () => {
  const app=workspace();app.state.activeProfile="Profile 1";
  app.context.fetch=async (url,options)=>{
    assert.equal(url,"/api/publishing/resources/sync");
    assert.equal(JSON.parse(options.body).profile_dir,"Profile 1");
    return {ok:true,json:async()=>({ok:true,profile_dir:"Profile 1",resources:{checked_at:"2026-11-06T11:00:00",templates:[{name:"平台模板",topics:["艺考照","见组照"],topics_confirmed:true}],albums:["合集一"],status:{templates:{ok:true,topics_complete:true},albums:{ok:true}},errors:["未读到第二页合集"]}})};
  };
  await app.readPlatformTemplates();
  assert.match(app.get("templateImportList").innerHTML,/平台模板/);
  assert.match(app.get("templateImportList").innerHTML,/#艺考照/);
  assert.match(app.get("accountAlbumOptions").innerHTML,/合集一/);
  assert.match(app.get("templateImportHint").textContent,/读到 1 个模板/);
  assert.match(app.get("resourcesStatus").textContent,/部分读取失败.*未读到第二页合集/);
  assert.equal(app.get("templateReadPlatformBtn").disabled,false);
});

test("resource status distinguishes stale cached lists from this check", () => {
  const app=workspace();
  app.state.publishingResources={
    checked_at:"2026-11-06T12:00:00",templates_synced_at:"2026-11-05T09:00:00",albums_synced_at:"2026-11-06T11:00:00",
    templates:[{name:"旧平台模板"}],albums:["合集一"],errors:["模板弹窗读取失败"],
    status:{templates:{ok:false,message:"模板弹窗读取失败"},albums:{ok:true}},
  };
  app.renderPublishingResources();
  assert.match(app.get("resourcesStatus").textContent,/最近检查 2026-11-06T12:00:00/);
  assert.match(app.get("resourcesStatus").textContent,/模板缓存，上次成功 2026-11-05T09:00:00/);
  assert.match(app.get("resourcesStatus").textContent,/合集缓存，上次成功 2026-11-06T11:00:00/);
  assert.match(app.get("resourcesStatus").textContent,/部分读取失败/);
});

test("a schedule window removed from settings falls back to the first available window", async () => {
  const app=workspace();
  app.context.fetch=async()=>({ok:true,json:async()=>({ok:true,config:{
    active_profile:"Profile 1",schedule_windows:["18:00-19:00","20:00-21:00"],default_schedule_window:"19:00-20:00",
    topic_templates:[],local_topic_templates:[],publishing_resources:{},daily_limit:3,visibility:"公开可见",publish_mode:"scheduled",
  }})});
  await app.loadConfig();
  assert.equal(app.get("scheduleWindow").value,"18:00-19:00");
});

test("publish preferences persist the chosen schedule window and original default per account", async () => {
  const app=workspace();app.state.activeProfile="Profile 1";
  let sent;
  app.context.fetch=async(url,options)=>{sent={url,body:JSON.parse(options.body)};return {ok:true,json:async()=>({ok:true})};};
  await app.savePublishPreferences({default_schedule_window:"19:00-21:00",original_enabled:false});
  assert.equal(sent.url,"/api/publish/preferences");
  assert.equal(sent.body.profile_dir,"Profile 1");
  assert.equal(sent.body.default_schedule_window,"19:00-21:00");
  assert.equal(sent.body.original_enabled,false);
  assert.equal(app.state.config.original_enabled,false);
});

test("model connection test saves PPToken fields before calling the test endpoint", async () => {
  const app=workspace();app.state.activeProfile="Profile 1";
  app.get("textProvider").value="pptoken";app.get("textBaseUrl").value="https://example.com/v1";
  app.get("pptokenModel").value="gpt-custom";app.get("pptokenKey").value="secret";
  const calls=[];
  app.context.fetch=async (url,options)=>{
    calls.push({url,body:JSON.parse(options.body)});
    return {ok:true,json:async()=>({ok:true})};
  };
  await app.testTextModel();
  assert.equal(calls[0].url,"/api/config");
  assert.equal(calls[0].body.text_provider,"pptoken");
  assert.equal(calls[0].body.pptoken_model,"gpt-custom");
  assert.equal(calls[0].body.pptoken_api_key,"secret");
  assert.equal(calls[1].url,"/api/model/test");
  assert.match(app.get("modelStatus").textContent,/连接成功：PPToken · gpt-custom/);
  assert.equal(app.get("pptokenKey").value,"");
});

test("profile view shows read, empty-content, empty-topic, and source-error counts", () => {
  const app=workspace();
  app.renderProfile({positioning:"摄影工作室",source_mode:"recent",note_count:3,
    source_completeness:{requested:20,read:3,detail_success:3,detail_failed:0,content_success:2,content_empty:1,topic_success:1,topic_empty:2,with_content:2,with_topics:1},source_error:"详情读取部分失败",topics:[]});
  assert.match(app.get("profileBox").innerHTML,/实际读取 3 条/);
  assert.match(app.get("profileBox").innerHTML,/正文成功 2 条、空内容 1 条/);
  assert.match(app.get("profileBox").innerHTML,/话题成功 1 条、空话题 2 条/);
  assert.match(app.get("profileBox").innerHTML,/平台读取失败.*详情读取部分失败/);
});

test("profile generation saves model settings and displays the API model identity", async () => {
  const app=workspace();
  app.get("profileSourceMode").value="manual";
  app.get("profileKeywords").value="摄影";
  app.get("textProvider").value="pptoken";
  app.get("textBaseUrl").value="https://api.example.test/v1";
  app.get("pptokenModel").value="dropdown-model";
  app.get("pptokenKey").value="secret";
  const calls=[];
  app.context.fetch=async (url,options)=>{
    const body=options?.body ? JSON.parse(options.body) : {};
    calls.push({url,body});
    if(url==="/api/config") return {ok:true,json:async()=>({ok:true})};
    if(url==="/api/profile/save") return {ok:true,json:async()=>({ok:true,profile:{manual_keywords:"摄影"},prompts:{}})};
    return {ok:true,json:async()=>({ok:true,profile_dir:"Default",profile:{positioning:"摄影工作室",source_mode:"manual",note_count:0,ai_provider:"pptoken",ai_provider_label:"PPToken",ai_model:"api-model",source_completeness:{requested:0,read:0,with_content:0,with_topics:0},topics:[]}})};
  };
  await app.generateProfile();
  assert.equal(calls[0].url,"/api/config");
  assert.equal(calls[0].body.text_provider,"pptoken");
  assert.equal(calls[0].body.text_base_url,"https://api.example.test/v1");
  assert.equal(calls[0].body.pptoken_model,"dropdown-model");
  assert.equal(calls[0].body.pptoken_api_key,"secret");
  assert.equal(calls[1].url,"/api/profile/save");
  assert.equal(calls[2].url,"/api/profile");
  assert.equal(calls[2].body.source_mode,"manual");
  assert.match(app.get("profileBox").innerHTML,/画像模型：PPToken · api-model/);
  assert.match(app.get("runLog").textContent,/账号画像已由 PPToken · api-model/);
  assert.doesNotMatch(app.get("runLog").textContent,/dropdown-model/);
});

test("manual pending blocks every publish entry until verified or discarded", async () => {
  const app=workspace();let calls=0;app.context.fetch=async()=>{calls++;throw Error("should not fetch");};
  app.setManualPending("Default",{history_id:9,title:"上一条"});
  await assert.rejects(app.fillPublish(),/待确认的发布页面/);
  await assert.rejects(app.publishNow(),/待确认的发布页面/);
  await assert.rejects(app.publishScheduled(),/待确认的发布页面/);
  assert.equal(calls,0);
  assert.equal(app.get("publishBtn").disabled,true);
});

test("queue snapshot is read-only and switching groups restores saved account preferences", async () => {
  const app=workspace();
  app.state.activeProfile="Profile 1";
  app.state.config={default_album:"默认合集",default_location:"默认地点",visibility:"公开可见",publish_mode:"scheduled",schedule_windows:["19:00-21:00"],topic_templates:[],daily_limit:3};
  Object.assign(app.get("rootPath"),{value:"/素材"});
  app.get("defaultAlbum").value="默认合集";app.get("defaultLocation").value="默认地点";
  app.get("visibility").value="公开可见";app.get("publishMode").value="scheduled";
  app.get("scheduleWindow").value="19:00-21:00";app.get("schedulePreview").value="2026-11-07 20:00";
  app.get("originalChk").checked=true;app.get("mentionsInput").value="";
  const title=app.get("titleInput");
  title.disabled=false;
  app.get("pagePublish").querySelectorAll=()=>[title];
  app.state.queue=[{id:11,status:"submitted",schedule_time:"",payload:{
    folder_path:"/素材/一组",folder_name:"一组",images:[],title:"队列标题",content:"队列正文",
    album:"一次性合集",location:"一次性地点",visibility:"仅自己可见",publish_mode:"immediate",tags:[],
  }}];
  const saved=[];
  app.context.fetch=async(url,options)=>{
    if(url==="/api/config"){saved.push(JSON.parse(options.body));return {ok:true,json:async()=>({ok:true})};}
    if(url==="/api/scan")return {ok:true,json:async()=>({items:[]})};
    throw Error(`unexpected ${url}`);
  };
  app.loadQueueItem(0);
  assert.equal(title.disabled,true);
  assert.equal(app.get("defaultAlbum").value,"一次性合集");
  await app.changeGroup();
  assert.equal(saved.length,1);
  assert.equal(saved[0].default_album,"默认合集");
  assert.equal(saved[0].default_location,"默认地点");
  assert.equal(saved[0].visibility,"公开可见");
  assert.equal(app.get("defaultAlbum").value,"默认合集");
  assert.equal(app.get("visibility").value,"公开可见");
  assert.equal(title.disabled,false);
  assert.equal(app.state.queuePreview,null);
});

test("visibility changes during queue preview do not persist account preferences", async () => {
  const app=workspace();let requests=0;
  app.state.queuePreview={payload:{visibility:"仅自己可见",publish_mode:"immediate"}};
  app.get("visibility").value="公开可见";
  app.get("publishMode").value="scheduled";
  app.context.fetch=async()=>{requests++;return {ok:true,json:async()=>({ok:true})};};
  const result=await app.savePublishPreferences({visibility:"公开可见"});
  assert.equal(result.skipped,true);
  assert.equal(requests,0);
  assert.equal(app.get("visibility").value,"仅自己可见");
  assert.equal(app.get("publishMode").value,"immediate");
});

test("batch plan controls are read-only during queue preview", async () => {
  const app=workspace();
  app.state.queuePreview={payload:{visibility:"仅自己可见",publish_mode:"immediate"},preferences:{planTotal:"15",dailyLimit:"3"}};
  app.updateQueuePreviewControls();
  app.get("planTotal").value="99";
  app.get("dailyLimit").value="1";
  let requests=0;
  app.context.fetch=async()=>{requests++;return {ok:true,json:async()=>({ok:true})};};
  app.bindEvents();
  const planChange=app.get("planTotal").listeners.change?.[0];
  const limitChange=app.get("dailyLimit").listeners.change?.[0];
  assert.equal(app.get("planTotal").disabled,true);
  assert.equal(app.get("dailyLimit").disabled,true);
  await planChange();
  await limitChange();
  assert.equal(requests,0);
  app.leaveQueuePreview();
  assert.equal(app.get("planTotal").value,"15");
  assert.equal(app.get("dailyLimit").value,"3");
});

test("all publish-page data controls are read-only during queue preview", () => {
  const app=workspace();
  const title={id:"titleInput",disabled:false};
  const cover={id:"coverPrompt",disabled:false};
  const coverGenerate={id:"coverGenerateBtn",disabled:false};
  const change={id:"changeGroupBtn",disabled:false};
  app.get("pagePublish").querySelectorAll=()=>[title,cover,coverGenerate,change];
  app.state.queuePreview={payload:{},preferences:{}};
  app.updateQueuePreviewControls();
  assert.equal(title.disabled,true);
  assert.equal(cover.disabled,true);
  assert.equal(coverGenerate.disabled,true);
  assert.equal(change.disabled,false);
  app.leaveQueuePreview();
  assert.equal(title.disabled,false);
  assert.equal(cover.disabled,false);
  assert.equal(coverGenerate.disabled,false);
});

test("switching queue snapshots keeps the original account preferences", () => {
  const app=workspace();
  app.state.config={default_album:"账号合集",default_location:"账号地点",visibility:"公开可见",publish_mode:"scheduled",default_schedule_window:"19:00-21:00",schedule_windows:["19:00-21:00"],original_enabled:false};
  app.get("defaultAlbum").value="账号合集";
  app.get("defaultLocation").value="账号地点";
  app.get("visibility").value="公开可见";
  app.get("publishMode").value="scheduled";
  app.get("scheduleWindow").value="19:00-21:00";
  app.get("originalChk").checked=false;
  app.state.queue=[
    {id:1,status:"submitted",payload:{folder_path:"/a",folder_name:"A",images:[],title:"A",content:"A",album:"一次性A",location:"地点A",visibility:"仅自己可见",publish_mode:"immediate",original:true,tags:[]}},
    {id:2,status:"submitted",payload:{folder_path:"/b",folder_name:"B",images:[],title:"B",content:"B",album:"一次性B",location:"地点B",visibility:"仅互关好友可见",publish_mode:"immediate",original:true,tags:[]}},
  ];
  app.loadQueueItem(0);
  assert.equal(app.get("defaultAlbum").value,"一次性A");
  app.loadQueueItem(1);
  assert.equal(app.state.queuePreview.preferences.album,"账号合集");
  app.leaveQueuePreview();
  assert.equal(app.get("defaultAlbum").value,"账号合集");
  assert.equal(app.get("defaultLocation").value,"账号地点");
  assert.equal(app.get("visibility").value,"公开可见");
  assert.equal(app.get("originalChk").checked,false);
});

test("leaving queue preview preserves manually entered topics", () => {
  const app=workspace();
  app.get("tagsInput").value="#艺考照 #北京写真";
  app.state.queuePreview={payload:{},preferences:{tags:"#艺考照 #北京写真",localTemplate:""}};
  app.leaveQueuePreview();
  assert.equal(app.get("tagsInput").value,"#艺考照 #北京写真");
  assert.equal(app.state.selectedLocalTemplate,"");
});

test("leaving queue preview preserves the selected local template", () => {
  const app=workspace();
  app.state.localTopicTemplates=[{name:"艺考常用",tags:["艺考照"],source:"local"}];
  app.state.queuePreview={payload:{},preferences:{tags:"#艺考照",localTemplate:"艺考常用"}};
  app.leaveQueuePreview();
  assert.equal(app.state.selectedLocalTemplate,"艺考常用");
  assert.equal(app.get("tagsInput").value,"#艺考照");
});

test("legacy queue snapshot without original uses the saved account default", () => {
  const app=workspace();
  app.state.config={original_enabled:false,default_schedule_window:"20:00-21:00",schedule_windows:["20:00-21:00"]};
  app.get("originalChk").checked=true;
  app.get("scheduleWindow").value="";
  app.state.queuePreview={payload:{},preferences:{original:undefined,scheduleWindow:""}};
  app.leaveQueuePreview();
  assert.equal(app.get("originalChk").checked,false);
  assert.equal(app.get("scheduleWindow").value,"20:00-21:00");
});

test("management verification distinguishes reviewing from published and does not claim archival", async () => {
  const app=workspace();app.setManualPending("Default",{history_id:12,title:"待核验"});
  app.context.fetch=async (url)=>{
    if(url==="/api/history/confirm") return {ok:true,json:async()=>({ok:true,status:"reviewing",reason:"平台仍在审核"})};
    if(url.startsWith("/api/history?")) return {ok:true,json:async()=>({ok:true,items:[]})};
    throw Error(`unexpected ${url}`);
  };
  await app.confirmPublished(12);
  assert.equal(app.state.manualPublishes.has("Default"),false);
  assert.match(app.get("runLog").textContent,/管理页已核验为审核中/);
  assert.match(app.get("runLog").textContent,/素材不会归档/);
});

test("scheduled publish fills and submits directly without the queue", async () => {
  const app=workspace();
  app.state.current={path:"/group",selected_images:["/group/a.jpg"]};
  app.get("titleInput").value="标题";app.get("contentInput").value="正文";
  app.get("publishMode").value="scheduled";app.get("scheduleWindow").value="19:00-21:00";app.get("schedulePreview").value="2026-11-07 20:00";
  let submitted;const calls=[];
  app.context.fetch=async (url,options)=>{
    calls.push(url);
    if(url==="/api/publish/preferences") return {ok:true,json:async()=>({ok:true})};
    if(url==="/api/xhs/submit-publish") {
      submitted=JSON.parse(options.body);
      return {ok:true,json:async()=>({ok:true,submitted:false,uncertain:true,history_id:31,schedule_time:"2026-11-07T20:00",message:"平台未确认",warnings:[]})};
    }
    if(url.startsWith("/api/history?")) return {ok:true,json:async()=>({ok:true,items:[]})};
    throw Error(`unexpected ${url}`);
  };
  await app.publishScheduled();
  assert.equal(submitted.publish_mode,"scheduled");
  assert.equal(submitted.schedule_time,"2026-11-07T20:00");
  assert.ok(calls.includes("/api/xhs/submit-publish"));
  assert.equal(calls.includes("/api/queue/enqueue"),false);
  assert.equal(app.state.manualPublishes.get("Default").id,31);
  assert.equal(app.get("publishVerifyDialog").open,true);
  assert.match(app.get("publishVerifyIssues").textContent,/平台未确认/);
  assert.equal(app.get("titleInput").value,"标题");
});

test("immediate publish fills and submits directly without the queue", async () => {
  const app=workspace();
  app.state.current={path:"/group",selected_images:["/group/a.jpg"]};
  app.get("titleInput").value="标题";app.get("contentInput").value="正文";
  app.get("publishMode").value="scheduled";app.get("schedulePreview").value="2026-11-07 20:00";
  let submitted;const calls=[];
  app.context.fetch=async (url,options)=>{
    calls.push(url);
    if(url==="/api/publish/preferences") return {ok:true,json:async()=>({ok:true})};
    if(url==="/api/xhs/submit-publish") {
      submitted=JSON.parse(options.body);
      return {ok:true,json:async()=>({ok:true,submitted:false,uncertain:true,history_id:32,schedule_time:"",message:"平台未确认",warnings:[]})};
    }
    if(url.startsWith("/api/history?")) return {ok:true,json:async()=>({ok:true,items:[]})};
    throw Error(`unexpected ${url}`);
  };
  await app.publishNow();
  assert.equal(submitted.publish_mode,"immediate");
  assert.equal(submitted.schedule_time,"");
  assert.ok(calls.includes("/api/xhs/submit-publish"));
  assert.equal(calls.includes("/api/xhs/publish-now"),false);
  assert.equal(app.get("publishVerifyDialog").open,true);
  assert.match(app.get("publishVerifyIssues").textContent,/平台未确认/);
  assert.equal(app.get("titleInput").value,"标题");
});

test("new controls are wired to real event handlers", () => {
  const app=workspace();app.bindEvents();
  for (const id of ["manageTemplatesBtn","templateReadPlatformBtn","templateImportConfirmBtn","templateSaveBtn","templateDeleteBtn","testModelBtn","discardManualPublishBtn"]) {
    assert.ok(app.get(id).listeners.click?.length,`${id} should have a click handler`);
  }
  assert.ok(app.get("scheduleWindow").listeners.change?.length,"schedule window should persist its account default");
  assert.ok(app.get("originalChk").listeners.change?.length,"original declaration should persist its account default");
  assert.ok(app.get("tagsInput").listeners.input?.length,"topics should persist per account");
  assert.ok(app.get("defaultAlbum").listeners.change?.length,"album should persist per account");
  assert.ok(app.get("defaultLocation").listeners.change?.length,"location should persist per account");
});

test("a delayed schedule preview cannot overwrite the next account", async () => {
  const app=workspace();app.state.activeProfile="old";app.get("publishMode").value="scheduled";app.get("scheduleWindow").value="10:00";
  let finish;app.context.fetch=()=>new Promise(resolve=>finish=resolve);
  const pending=app.previewSchedule();
  app.state.activeProfile="new";app.get("schedulePreview").value="新账号时间";
  finish({ok:true,json:async()=>({schedule_time:"2026-11-07T10:00"})});await pending;
  assert.equal(app.get("schedulePreview").value,"新账号时间");
});

test("immediate form clears schedule and respects original checkbox", () => {
  const app=workspace();
  app.get("publishMode").value="immediate";app.get("schedulePreview").value="立即发布";
  app.get("originalChk").checked=false;
  const payload=app.currentPayload();
  assert.equal(payload.schedule_time,"");assert.equal(payload.original,false);
});

test("random copy control actually selects an allowed style", async () => {
  const app=workspace();app.state.current={name:"素材"};app.get("randomStyleChk").checked=true;
  let requested;
  app.context.fetch=async (_url,options)=>{requested=JSON.parse(options.body);return {ok:true,json:async()=>({copy:{title:"标题",content:"正文",tags:["摄影"],style:requested.style}})};};
  await app.generateCopy("invalid-style");
  assert.ok(["praise","professional","process","opinion","story","painpoint","knowledge","advantage"].includes(requested.style));
});

test("a collage in first position is the actual preview cover", () => {
  const app=workspace();
  app.state.current={selected_images:["/x/四宫格_1.jpg","/x/original.jpg"]};
  assert.equal(app.firstUsableImage(),"/x/四宫格_1.jpg");
  app.state.excluded.add("/x/四宫格_1.jpg");
  assert.equal(app.firstUsableImage(),"/x/original.jpg");
});

test("images dragged from separate folders append as independent publish paths", () => {
  const app=workspace();
  app.state.current={path:"/folder-a",selected_images:["/folder-a/one.jpg"]};
  app.appendImportedPaths(["/managed/two.jpg","/managed/three.png"]);
  assert.deepEqual(app.state.current.selected_images,["/folder-a/one.jpg","/managed/two.jpg","/managed/three.png"]);
  assert.equal(app.state.current.materialMode,"mixed");
});

test("manual album names persist and render as selectable chips", async () => {
  const app=workspace();
  app.state.activeProfile="Profile 1";
  app.state.manualAlbums=["光影写真","艺考照女生"];
  app.get("defaultAlbum").value="艺考照女生";
  app.renderManualAlbumChips();
  assert.match(app.get("manualAlbumChips").innerHTML,/光影写真/);
  assert.match(app.get("manualAlbumChips").innerHTML,/album-chip selected/);
  app.get("defaultAlbum").value="女生casting";
  const sent=[];
  app.context.fetch=async(url,options)=>{sent.push({url,body:JSON.parse(options.body)});return {ok:true,json:async()=>({ok:true})};};
  await app.addManualAlbum();
  assert.deepEqual(Array.from(app.state.manualAlbums),["光影写真","艺考照女生","女生casting"]);
  assert.ok(sent.some((call)=>/\/api\/config/.test(call.url)&&JSON.stringify(call.body.manual_albums)===JSON.stringify(["光影写真","艺考照女生","女生casting"])));
  assert.match(app.get("manualAlbumChips").innerHTML,/女生casting/);
});

test("publish buttons submit directly and the schedule dialog is gone", () => {
  const source=fs.readFileSync(path.join(__dirname,"static/app.js"),"utf8");
  assert.match(source,/api\("\/api\/xhs\/submit-publish", payload\)/);
  assert.doesNotMatch(source,/\/api\/xhs\/publish-now/);
  assert.doesNotMatch(source,/\/api\/queue\/enqueue/);
  assert.doesNotMatch(source,/enqueueCurrent|confirmEnqueue|schedulePayload/);
  assert.match(source,/async function publishScheduled\([^)]*\)[\s\S]*?schedulePreview[\s\S]*?\/api\/xhs\/submit-publish/);
  assert.match(source,/async function fillPublish\(\)[\s\S]*?\/api\/xhs\/fill-publish/);
  const html=fs.readFileSync(path.join(__dirname,"templates/index.html"),"utf8");
  assert.doesNotMatch(html,/scheduleDialog/);
  assert.match(html,/id="publishBtn"[^>]*>立即发布</);
});

test("publish checklist card is removed from the page", () => {
  const html=fs.readFileSync(path.join(__dirname,"templates/index.html"),"utf8");
  assert.doesNotMatch(html,/发布确认清单/);
  assert.doesNotMatch(html,/id="checklist"/);
});


test("a submitted draft cannot clear edits made while the request was pending", async () => {
  const app=workspace();app.state.current={path:"/group",selected_images:["/group/a.jpg"]};
  app.get("titleInput").value="旧标题";
  const snapshot=JSON.stringify(app.currentPayload());
  app.get("titleInput").value="新标题";
  await app.finishCurrentDraft(snapshot);
  assert.equal(app.get("titleInput").value,"新标题");
  assert.equal(app.state.current.path,"/group");
});

test("hot search uses the saved keyword for the active account", () => {
  const app=workspace();app.state.activeProfile="Profile 2";
  app.state.profiles.set("Profile 2",{manual_keywords:"艺考照，演员写真"});
  app.useProfileHotKeyword();
  assert.equal(app.get("hotKeyword").value,"艺考照");
});

test("the publish image maximum is explicit and is never silently truncated", () => {
  const app=workspace();
  assert.doesNotThrow(()=>app.validatePublishImageCount(Array.from({length:18},(_,i)=>String(i))));
  assert.throws(()=>app.validatePublishImageCount(Array.from({length:19},(_,i)=>String(i))),/最多发布 18 张/);
  app.updateImageCount(19);
  assert.match(app.get("imageCountTotal").textContent,/最多发布 18 张/);
});

test("all native image ratios fit wide and narrow panes without distortion", () => {
  const app=workspace();
  for (const [w,h] of [[1600,900],[1600,1200],[1200,1600],[6960,4640]]) {
    for (const paneWidth of [150,240,352,513]) {
      const img={naturalWidth:w,naturalHeight:h,style:{},closest:()=>({clientWidth:paneWidth})};
      app.applyExplicitSize(img);
      assert.ok(parseFloat(img.style.width)<=paneWidth);
      assert.ok(Math.abs(parseFloat(img.style.width)/parseFloat(img.style.height)-w/h)<.015);
    }
  }
});

test("late copy cannot overwrite another material group", async () => {
  const app=workspace();app.state.current={path:"/old"};
  let finish;app.context.fetch=()=>new Promise(r=>finish=r);
  const pending=app.generateCopy();
  app.state.current={path:"/new"};app.invalidateCopies();app.get("titleInput").value="新素材";
  finish({ok:true,json:async()=>({copy:{title:"旧标题",content:"旧正文",tags:[]}})});
  await pending;
  assert.equal(app.get("titleInput").value,"新素材");
  assert.equal(Object.keys(app.state.styleCopies).length,0);
  assert.equal(app.get("generateBtn").disabled,false);
});

test("switching material clears the prior draft even if AI fails", async () => {
  const app=workspace();app.get("titleInput").value="旧人物标题";app.get("contentInput").value="旧人物正文";
  app.context.fetch=async()=>({ok:false,json:async()=>({error:"超时"})});
  app.renderRecommendation({path:"/new",name:"新素材",selected_images:[]});
  await new Promise(r=>setTimeout(r,0));
  assert.equal(app.get("titleInput").value,"");assert.equal(app.get("contentInput").value,"");
});

test("regeneration makes a fresh request and sends the selected account", async () => {
  const app=workspace();app.state.current={path:"/A"};app.state.activeProfile="Profile 1";
  let calls=0;
  app.context.fetch=async (_url,o)=>{calls++;assert.equal(JSON.parse(o.body).profile_dir,"Profile 1");return {ok:true,json:async()=>({copy:{title:`标题${calls}`,content:"正文",tags:[]}})};};
  await app.generateCopy();app.invalidateCopies();await app.generateCopy();
  assert.equal(calls,2);assert.equal(app.get("titleInput").value,"标题2");
});

test("explicit style selection ignores the random checkbox", async () => {
  const app=workspace();app.state.current={path:"/A"};app.get("randomStyleChk").checked=true;
  app.context.fetch=async (_url,o)=>{assert.equal(JSON.parse(o.body).style,"process");return {ok:true,json:async()=>({copy:{title:"标题",content:"正文",tags:[]}})};};
  await app.selectStyle("process");assert.equal(app.state.style,"process");
});

function copyResponse(title, content = "正文") {
  return {ok: true, json: async () => ({copy: {title, content, tags: [], engine: "测试模型"}})};
}

for (const [action, waitingFor, accounts] of [
  ["recommend", "/api/recommend", ["B"]],
  ["recommend", "/api/recommend", ["B", "A"]],
  ["recommend", "/api/config", ["B", "A"]],
  ["scan", "/api/scan", ["B"]],
  ["changeGroup", "/api/scan", ["B", "A"]],
  ["chooseMaterialFolder", "/api/choose-folder", ["B"]],
  ["chooseMaterialFolder", "/api/scan", ["B", "A"]],
  ["chooseBatchFolder", "/api/choose-folder", ["B"]],
  ["fixedTemplateChk", "/api/copy/fixed", ["B", "A"]],
  ["importDroppedImages", "/api/material/import", ["B"]],
]) {
  test(action + " 在 " + waitingFor + " 等待时切换 A→" + accounts.join("→") + " 不得改动新工作区", async t => {
    const app = workspace(), calls = [];
    t.after(() => clearTimeout(app.state.draftSaveTimer));
    app.state.activeProfile = "A";
    app.get("rootPath").value = "/旧目录";
    app.get("coverPreviewImg").getAttribute = () => null;
    const item = {path: "/旧目录/旧组", name: "旧组", images: ["/旧目录/旧组/1.jpg"]};
    const response = data => ({ok: true, json: async () => data});
    let release;
    app.context.fetch = async (url, options) => {
      if (options?.method === "POST") {
        calls.push(url);
        if (url === waitingFor && !release) await new Promise(resolve => { release = resolve; });
        if (url === "/api/generate") return copyResponse("过期文案");
        if (url === "/api/copy/fixed") return response({fixed_template: {enabled: true}});
        return response({item, items: [item], path: item.path, folder_path: "/旧目录"});
      }
      const profile = app.state.activeProfile;
      return response({
        profile_dir: profile, config: {active_profile: profile, root_path: "/新目录", publish_mode: "immediate"},
        draft: {title: profile + "手改", content: "新稿", style: "story",
          folder: {path: "/新目录/新组", all_images: ["/新目录/新组/1.jpg"]}},
      });
    };
    let pending;
    if (action === "fixedTemplateChk") {
      app.bindEvents();
      app.get(action).checked = true;
      pending = app.get(action).listeners.change[0]();
    } else if (action === "importDroppedImages") {
      pending = app.context.importDroppedImages([{name: "1.jpg", size: 1}, {name: "2.jpg", size: 1}]);
    } else {
      pending = app.context[action]();
    }
    await new Promise(setImmediate);
    assert.equal(typeof release, "function");
    for (const profile of accounts) await app.loadAccountWorkspace(profile);
    const profile = accounts.at(-1);
    assert.equal(app.get("titleInput").value, profile + "手改");
    const before = app.context.draftSnapshot();
    calls.length = 0;
    release();
    await pending;
    assert.deepEqual(calls, [], "过期操作不应继续提交请求");
    assert.equal(app.state.fixedTemplate.enabled, false);
    assert.deepEqual(app.context.draftSnapshot(), before);
    assert.equal(app.get("rootPath").value, "/新目录");
    assert.equal(app.state.config.root_path, "/新目录");
    assert.equal(app.state.candidates.length, 0);
    assert.equal(app.state.viewedGroups.size, 0);
    assert.equal(app.state.draftDirty, false);
  });
}

for (const mode of ["手动", "AI", "固定模板"]) {
  test(mode + "模式拖入首张图片保留无图手写稿和其他类型草稿", async t => {
    const app = workspace(), requests = [];
    t.after(() => clearTimeout(app.state.draftSaveTimer));
    app.get("coverPreviewImg").getAttribute = () => null;
    app.get("aiCopyChk").checked = mode === "AI";
    app.get("randomStyleChk").checked = true;
    app.state.fixedTemplate = {enabled: mode === "固定模板"};
    app.restoreDraft({style: "story", style_drafts: {
      praise: {title: "另一类型", content: "另一份手改稿", edited: true},
    }});
    app.get("titleInput").value = "  手写标题";
    app.get("contentInput").value = "手写正文  ";
    app.get("tagsInput").value = "#手写  #话题";
    app.get("modelName").value = "手写姓名";
    app.get("shootingDate").value = "2026-12-01";
    app.context.fetch = async url => {
      requests.push(url);
      if (url === "/api/material/import") return {ok: true, json: async () => ({path: "/图/1.jpg", folder_path: "/图"})};
      return copyResponse("不应生成");
    };
    await app.context.importDroppedImages([{name: "1.jpg", size: 1}]);
    await new Promise(setImmediate);
    assert.deepEqual(requests, ["/api/material/import"]);
    assert.equal(app.state.style, "story");
    assert.equal(app.get("titleInput").value, "  手写标题");
    assert.equal(app.get("contentInput").value, "手写正文  ");
    assert.equal(app.get("tagsInput").value, "#手写  #话题");
    assert.equal(app.state.styleCopies.story._edited, true);
    assert.equal(app.state.styleCopies.praise.content, "另一份手改稿");
    const draft = app.context.draftSnapshot();
    assert.equal(draft.folder.all_images[0], "/图/1.jpg");
    assert.equal(draft.model_name, "手写姓名");
    assert.equal(draft.shooting_date, "2026-12-01");
    assert.equal(draft.style_drafts.story.title, draft.title);
    assert.equal(draft.style_drafts.story.content, draft.content);
    if (mode === "AI") {
      await app.selectStyle("praise");
      assert.equal(app.get("titleInput").value, "另一类型");
      await app.selectStyle("story");
      assert.equal(app.get("contentInput").value, "手写正文  ");
      assert.equal(requests.length, 1);
    }
  });
}

test("空白草稿首图正常生成，推荐和换组仍替换旧稿", async t => {
  const app = workspace(), generated = [];
  t.after(() => clearTimeout(app.state.draftSaveTimer));
  app.get("coverPreviewImg").getAttribute = () => null;
  app.get("aiCopyChk").checked = true;
  app.context.fetch = async (url, options) => {
    if (url === "/api/generate") {
      generated.push(JSON.parse(options.body).folder_name);
      return copyResponse(generated.at(-1));
    }
    return {ok: true, json: async () => ({item: {path: "/推荐", name: "推荐", selected_images: []}})};
  };
  app.context.appendImportedImages([{folder_path: "/图", path: "/图/1.jpg"}]);
  await new Promise(setImmediate);
  assert.equal(app.get("titleInput").value, "手动导入图片");
  app.get("titleInput").value = "导入手改";
  await app.context.recommend();
  await new Promise(setImmediate);
  assert.equal(app.get("titleInput").value, "推荐");
  app.get("aiCopyChk").checked = false;
  app.get("contentInput").value = "推荐手改";
  app.state.candidates = [{path: "/换组", name: "换组", images: []}];
  assert.equal(await app.changeGroup(), true);
  assert.equal(app.get("titleInput").value, "");
  assert.equal(app.get("contentInput").value, "");
  assert.deepEqual(Object.keys(app.state.styleCopies), []);
  assert.deepEqual(generated, ["手动导入图片", "推荐"]);
});

test("无图时分别手写两个类型，拖入首图后切回各自的稿件", async t => {
  const app = workspace();
  t.after(() => clearTimeout(app.state.draftSaveTimer));
  app.get("coverPreviewImg").getAttribute = () => null;
  app.get("aiCopyChk").checked = true;
  app.context.fetch = async () => { throw Error("不应生成"); };
  app.get("titleInput").value = "专业手写";
  await app.selectStyle("story");
  app.get("contentInput").value = "故事正文";
  await app.selectStyle("professional");
  assert.equal(app.get("titleInput").value, "专业手写");
  assert.equal(app.get("contentInput").value, "");
  app.context.appendImportedImages([{path: "/图/1.jpg", folder_path: "/图"}]);
  assert.equal(app.get("titleInput").value, "专业手写");
  await app.selectStyle("story");
  assert.equal(app.get("titleInput").value, "");
  assert.equal(app.get("contentInput").value, "故事正文");
  await app.selectStyle("professional");
  assert.equal(app.get("titleInput").value, "专业手写");
});

test("a recommendation requests only the selected style, with no call while AI is off", async () => {
  const app = workspace(), requests = [];
  app.state.activeProfile = "Profile 2";
  app.context.fetch = async (url, options) => {
    const body = JSON.parse(options.body);
    requests.push([url, body.style, body.profile_dir]);
    return copyResponse(body.style);
  };
  await app.selectStyle("praise");
  app.renderRecommendation({path: "/a", name: "素材一", selected_images: []});
  await new Promise(resolve => setTimeout(resolve, 0));
  assert.deepEqual(requests, [["/api/generate", "praise", "Profile 2"]]);
  assert.equal(app.get("titleInput").value, "praise");
  app.get("aiCopyChk").checked = false;
  app.renderRecommendation({path: "/b", name: "素材二", selected_images: []});
  assert.equal(requests.length, 1);
  assert.equal(app.get("titleInput").value, "");
});

test("random recommendations make one choice and explicit regeneration stays on that style", async () => {
  const app = workspace(), requests = [];
  let choices = 0;
  app.context.Math = Object.create(Math);
  app.context.Math.random = () => { choices++; return 0.99; };
  app.get("randomStyleChk").checked = true;
  app.context.fetch = async (url, options) => {
    const body = JSON.parse(options.body);
    requests.push(body);
    return copyResponse("第" + requests.length + "稿");
  };
  app.renderRecommendation({path: "/素材", name: "素材", selected_images: []});
  await new Promise(resolve => setTimeout(resolve, 0));
  app.bindEvents();
  app.get("generateBtn").listeners.click[0]();
  await new Promise(resolve => setTimeout(resolve, 0));
  assert.equal(choices, 1);
  assert.deepEqual(requests.map(r => r.style), ["advantage", "advantage"]);
  assert.equal(requests[0].previous_title, undefined);
  assert.equal(requests[1].previous_title, "第1稿");
});

test("style changes and settings invalidation keep hand edits but retire untouched AI results", async () => {
  const app = workspace(), requests = [];
  app.state.current = {path: "/a"};
  app.context.fetch = async (url, options) => {
    const body = JSON.parse(options.body);
    requests.push(body);
    return copyResponse(body.style);
  };
  await app.selectStyle("praise");
  app.get("contentInput").value = "夸赞型手改稿";
  await app.selectStyle("story");
  await app.selectStyle("praise");
  assert.equal(app.get("contentInput").value, "夸赞型手改稿");
  app.invalidateCopies();
  assert.equal(app.get("contentInput").value, "夸赞型手改稿");
  await app.selectStyle("story");
  await app.selectStyle("praise");
  assert.deepEqual(requests.map(r => r.style), ["praise", "story", "story"]);
  assert.ok(requests.every(r => !r.previous_title));
  assert.equal(app.get("contentInput").value, "夸赞型手改稿");
  app.get("notes").value = "仅属于上一组";
  app.renderRecommendation({path: "/b", name: "素材二", selected_images: []}, {prefetch: false});
  await app.selectStyle("praise");
  assert.equal(requests.length, 4);
  assert.equal(requests.at(-1).notes, "");
  assert.equal(app.get("contentInput").value, "正文");
});

test("fast A-B-A shares the A request and B finishing first cannot release A's button", async () => {
  const app = workspace(), responses = [];
  app.state.current = {path: "/a"};
  app.context.fetch = () => new Promise(resolve => responses.push(resolve));
  const a = app.selectStyle("praise"), b = app.selectStyle("story"), aAgain = app.selectStyle("praise");
  assert.equal(responses.length, 2);
  responses[1](copyResponse("故事"));
  assert.equal(await b, null);
  assert.equal(app.get("generateBtn").disabled, true);
  assert.equal(app.get("titleInput").value, "");
  responses[0](copyResponse("夸赞"));
  await Promise.all([a, aAgain]);
  assert.equal(app.get("titleInput").value, "夸赞");
  assert.equal(app.get("generateBtn").disabled, false);
  await app.selectStyle("story");
  assert.equal(app.get("titleInput").value, "故事");
  assert.equal(responses.length, 2);
});

test("editing during a switch keeps the visible style and never transfers edits to the new one", async () => {
  const app = workspace();
  app.state.current = {path: "/a"};
  app.context.fetch = async () => copyResponse("夸赞");
  await app.selectStyle("praise");
  let finish;
  app.context.fetch = () => new Promise(resolve => { finish = resolve; });
  const switching = app.selectStyle("story");
  app.get("contentInput").value = "还在手改夸赞";
  finish(copyResponse("故事", "故事正文"));
  assert.equal(await switching, null);
  assert.equal(app.currentPayload().style, "praise");
  assert.equal(app.get("contentInput").value, "还在手改夸赞");
  await app.selectStyle("story");
  assert.equal(app.get("contentInput").value, "故事正文");
  await app.selectStyle("praise");
  assert.equal(app.get("contentInput").value, "还在手改夸赞");
});

test("failed style switch and a late same-style regeneration preserve manual text", async () => {
  const app = workspace();
  app.state.current = {path: "/a"};
  app.get("titleInput").value = "手写";
  app.context.fetch = async () => ({ok: false, json: async () => ({error: "请求失败"})});
  await assert.rejects(app.selectStyle("story"), /请求失败/);
  assert.equal(app.state.style, "professional");
  assert.equal(app.get("titleInput").value, "手写");
  let finish;
  app.context.fetch = () => new Promise(resolve => { finish = resolve; });
  const request = app.generateCopy("professional", {regenerate: true});
  app.get("titleInput").value = "新的手改";
  finish(copyResponse("旧结果"));
  assert.equal(await request, null);
  assert.equal(app.state.styleCopies.professional.title, "新的手改");
});

test("手改后重新生成时只改话题，编辑框、类型缓存和重载草稿一致", async t => {
  const app = workspace();
  t.after(() => clearTimeout(app.state.draftSaveTimer));
  app.state.current = {path: "/组图", selected_images: ["/组图/1.jpg"]};
  app.context.fetch = async () => copyResponse("初稿");
  await app.selectStyle("praise");
  await app.selectStyle("story");
  app.get("titleInput").value = "我的标题";
  app.get("contentInput").value = "手改正文";
  let release;
  app.context.fetch = () => new Promise(resolve => { release = resolve; });
  const pending = app.generateCopy("story", {regenerate: true});
  app.get("tagsInput").value = "#新话题  #保留原样";
  release(copyResponse("过期标题", "过期正文"));
  assert.equal(await pending, null);
  assert.equal(app.get("titleInput").value, "我的标题");
  assert.equal(app.get("contentInput").value, "手改正文");
  assert.equal(app.state.styleCopies.story, app.state.generated);
  assert.equal(app.state.styleCopies.story._edited, true);
  const draft = app.context.draftSnapshot();
  assert.equal(draft.style_drafts.story.title, draft.title);
  assert.equal(draft.style_drafts.story.content, draft.content);
  app.context.fetch = async () => { throw Error("切回时不应再次生成"); };
  await app.selectStyle("praise");
  await app.selectStyle("story");
  assert.equal(app.get("contentInput").value, "手改正文");
  assert.equal(app.get("tagsInput").value, "#新话题  #保留原样");
  app.get("coverPreviewImg").getAttribute = () => null;
  assert.equal(app.restoreDraft(draft), true);
  await app.selectStyle("praise");
  await app.selectStyle("story");
  assert.equal(app.get("titleInput").value, "我的标题");
  assert.equal(app.get("contentInput").value, "手改正文");
});

test("late regeneration cannot replace the hand-edited draft after switching away and back", async () => {
  const app = workspace();
  app.state.current = {path: "/a"};
  app.context.fetch = async () => copyResponse("专业");
  await app.generateCopy();
  app.get("contentInput").value = "保留手改";
  await app.selectStyle("story");
  await app.selectStyle("professional");
  let finish;
  app.context.fetch = () => new Promise(resolve => { finish = resolve; });
  const refresh = app.generateCopy("professional", {regenerate: true});
  await app.selectStyle("story");
  await app.selectStyle("professional");
  finish(copyResponse("过期"));
  assert.equal(await refresh, null);
  assert.equal(app.state.styleCopies.professional.content, "保留手改");
  assert.equal(app.get("contentInput").value, "保留手改");
  const polish = app.polishCurrentCopy();
  await app.selectStyle("story");
  await app.selectStyle("professional");
  finish(copyResponse("过期润色"));
  await polish;
  assert.equal(app.get("contentInput").value, "保留手改");
  assert.equal(app.get("polishBtn").disabled, false);
});

test("vision changes invalidate pending text and vision results without replacing the current draft", async () => {
  const app = workspace(), changes = [], requests = [];
  app.state.current = {path: "/a", selected_images: ["/a/1.jpg"]};
  app.context.document.addEventListener = (event, handler) => { if (event === "change") changes.push(handler); };
  app.bindEvents();
  const toggle = {checked: false, matches: selector => selector === "#xhsVision [data-vision-use]"};
  app.context.document.querySelector = selector => toggle.matches(selector) ? toggle : app.get("main");
  app.context.fetch = (url, options) => new Promise(resolve => requests.push({url, body: JSON.parse(options.body), resolve}));
  const textRequest = app.selectStyle("knowledge");
  toggle.checked = true;
  changes.forEach(handler => handler({target: toggle}));
  const visionRequest = app.selectStyle("knowledge");
  requests[0].resolve(copyResponse("未识图"));
  assert.equal(await textRequest, null);
  assert.equal(app.get("generateBtn").disabled, true);
  assert.equal(requests[1].url, "/api/vision/generate");
  assert.equal(requests[1].body.style, "knowledge");
  assert.deepEqual(requests[1].body.files, ["/a/1.jpg"]);
  requests[1].resolve(copyResponse("已识图"));
  await visionRequest;
  await app.selectStyle("knowledge");
  assert.equal(requests.length, 2);
  const refresh = app.generateCopy("knowledge", {regenerate: true, useVision: true});
  app.invalidateCopies();
  requests[2].resolve(copyResponse("已过期"));
  assert.equal(await refresh, null);
  assert.equal(app.get("titleInput").value, "已识图");
  assert.equal(app.state.styleCopies.knowledge, undefined);
});

test("saving one style only retires its own unedited draft and unfinished request", async () => {
  const app = workspace(), requests = [];
  app.state.current = {path: "/素材"};
  app.context.fetch = async (_url, options) => {
    const {style} = JSON.parse(options.body);
    requests.push(style);
    return copyResponse(style);
  };
  await app.selectStyle("story");
  await app.selectStyle("praise");
  app.get("contentInput").value = "夸赞手改稿";
  await app.selectStyle("process");
  app.invalidateCopies({styles: ["process"]});
  assert.equal(app.get("titleInput").value, "process");
  await app.selectStyle("story");
  await app.selectStyle("praise");
  assert.equal(app.get("contentInput").value, "夸赞手改稿");
  await app.selectStyle("process");
  assert.deepEqual(requests, ["story", "praise", "process", "process"]);

  const pending = [];
  app.context.fetch = () => new Promise(resolve => pending.push(resolve));
  const stale = app.selectStyle("knowledge");
  const keep = app.selectStyle("advantage");
  app.invalidateCopies({styles: ["knowledge"]});
  pending[0](copyResponse("已失效"));
  assert.equal(await stale, null);
  assert.equal(app.state.styleCopies.knowledge, undefined);
  assert.equal(app.get("generateBtn").disabled, true);
  pending[1](copyResponse("不受影响的文案"));
  await keep;
  assert.equal(app.get("titleInput").value, "不受影响的文案");
  assert.equal(app.get("generateBtn").disabled, false);
});

test("style drafts survive a reload without regenerating, while old and retired copies stay distinct", async () => {
  const app = workspace();
  app.state.config = {active_profile: "Default"};
  app.state.current = {path: "/组图", selected_images: ["/组图/01.jpg"]};
  app.context.fetch = async (url, options) => {
    const body = JSON.parse(options.body);
    if (url === "/api/draft") return {ok: true, json: async () => ({draft: body.draft})};
    return copyResponse(body.style);
  };
  await app.selectStyle("praise");
  app.get("contentInput").value = "手改稿  ";
  await app.selectStyle("story");
  Object.assign(app.state.styleCopies.story, {provider_label: "测试", model: "m1", ai_used: true, observations: ["只在本次显示"]});
  await app.selectStyle("process");
  app.get("titleInput").value = "拍摄过程";
  const draft = await app.saveActiveDraft();
  assert.deepEqual(Object.keys(draft.style_drafts).sort(), ["praise", "process", "story"]);
  assert.equal(draft.style_drafts.praise.edited, true);
  assert.equal(draft.style_drafts.story.edited, false);
  assert.equal(draft.style_drafts.story.observations, undefined);
  assert.equal(draft.style_drafts.process.title, "拍摄过程");
  assert.equal(draft.style_drafts.process.edited, true);
  assert.equal(app.currentPayload().style_drafts, undefined);

  const restored = workspace();
  restored.get("coverPreviewImg").getAttribute = () => null;
  let calls = 0;
  restored.context.fetch = async () => copyResponse("重新生成" + ++calls);
  assert.ok(restored.restoreDraft(draft));
  assert.equal(restored.state.style, "process");
  assert.equal(restored.get("titleInput").value, "拍摄过程");
  await restored.selectStyle("story");
  assert.equal(restored.get("copyEngine").textContent, "测试 · m1");
  await restored.selectStyle("praise");
  assert.equal(restored.get("contentInput").value, "手改稿  ");
  restored.invalidateCopies();
  await restored.selectStyle("process");
  assert.equal(restored.get("titleInput").value, "拍摄过程");
  assert.equal(calls, 0);
  await restored.generateCopy("process", {regenerate: true});
  assert.equal(restored.get("titleInput").value, "重新生成1");
  await restored.selectStyle("story");
  assert.equal(restored.get("titleInput").value, "重新生成2");

  app.invalidateCopies({styles: ["story"]});
  await app.selectStyle("story");
  app.invalidateCopies({styles: ["story"]});
  const retired = await app.saveActiveDraft();
  assert.equal(retired.style_drafts.story, undefined);
  assert.ok(restored.restoreDraft(retired));
  assert.equal(restored.get("titleInput").value, "story");
  await restored.selectStyle("praise");
  await restored.selectStyle("story");
  assert.equal(restored.get("titleInput").value, "重新生成3");
  const {style_drafts, ...legacy} = retired;
  assert.ok(restored.restoreDraft(legacy));
  restored.invalidateCopies();
  await restored.selectStyle("story");
  assert.equal(restored.get("titleInput").value, "story");
  assert.equal(calls, 3);
});

test("turning AI off keeps manual edits and other styles while retiring late generations", async () => {
  const app = workspace();
  app.bindEvents();
  app.state.current = {path: "/组图"};
  app.context.fetch = async () => copyResponse("开始");
  await app.selectStyle("story");
  await app.selectStyle("process");
  app.get("contentInput").value = "手改过程";
  let resolve;
  app.context.fetch = () => new Promise(done => {resolve = done;});
  const pending = app.selectStyle("praise");
  const checkbox = app.get("aiCopyChk");
  checkbox.checked = false;
  checkbox.listeners.change[0]();
  resolve(copyResponse("无效"));
  assert.equal(await pending, null);
  assert.equal(app.get("contentInput").value, "手改过程");
  app.get("contentInput").value = "手动修改后";
  checkbox.checked = true;
  checkbox.listeners.change[0]();
  app.context.fetch = async () => {throw Error("不应重复生成");};
  await app.selectStyle("story");
  assert.equal(app.get("titleInput").value, "开始");
  await app.selectStyle("process");
  assert.equal(app.get("contentInput").value, "手动修改后");
  assert.equal(app.state.styleCopies.praise, undefined);
});

test("draft writes reach the server in edit order with their own snapshots", async () => {
  const app = workspace(), writes = [];
  app.state.config = {active_profile: "Default"};
  app.state.current = {path: "/组图", selected_images: ["01.jpg"]};
  let release;
  app.context.fetch = async (url, options) => {
    const {draft} = JSON.parse(options.body);
    writes.push(draft);
    if (writes.length === 1) await new Promise(resolve => {release = resolve;});
    return {ok: true, json: async () => ({draft})};
  };
  app.get("titleInput").value = "旧稿";
  const first = app.saveActiveDraft();
  app.get("titleInput").value = "新稿";
  app.state.current.selected_images.push("02.jpg");
  const second = app.saveActiveDraft();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(writes.length, 1);
  assert.equal(writes[0].style_drafts.professional.title, "旧稿");
  assert.deepEqual(writes[0].folder.all_images, ["01.jpg"]);
  release();
  await Promise.all([first, second]);
  assert.equal(writes[1].style_drafts.professional.title, "新稿");
  assert.deepEqual(writes[1].folder.all_images, ["01.jpg", "02.jpg"]);
  assert.equal(await app.saveActiveDraft({profile: "Profile 2"}), null);
  assert.equal(writes.length, 2);
});

test("leaving the page flushes a recent hand edit and rejects a different profile's draft", async () => {
  const app = workspace();
  app.context.Blob = Blob;
  const events = {}, writes = [];
  app.context.window.addEventListener = (name, callback) => { events[name] = callback; };
  app.state.config = {active_profile: "Default"};
  app.context.fetch = async (url, options) => {
    if (!options.body) return {ok: true, json: async () => ({profile_dir: "Profile 2", draft: {title: "其他账号"}})};
    writes.push(options);
    return {ok: true, json: async () => ({ok: true})};
  };
  app.bindEvents();
  app.get("contentInput").value = "最后的手改稿";
  app.get("contentInput").listeners.input.forEach(handler => handler());
  events.pagehide();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(writes.length, 1);
  assert.equal(writes[0].keepalive, true);
  assert.equal(JSON.parse(writes[0].body).draft.style_drafts.professional.content, "最后的手改稿");
  assert.equal(app.state.draftSaveTimer, null);
  await assert.rejects(app.loadDraft("Default"), /草稿账号不一致/);
});

test("polish sends current edits and will not replace edits made while waiting", async () => {
  const app=workspace();app.get("titleInput").value="用户标题";app.get("contentInput").value="用户正文";
  let finish;app.context.fetch=(_url,o)=>{assert.equal(JSON.parse(o.body).content,"用户正文");return new Promise(r=>finish=r);};
  const pending=app.polishCurrentCopy();app.get("contentInput").value="继续手改";
  finish({ok:true,json:async()=>({copy:{title:"AI标题",content:"AI正文",tags:[]}})});await pending;
  assert.equal(app.get("contentInput").value,"继续手改");assert.equal(app.get("polishBtn").disabled,false);
});

test("failed polish preserves current title and body", async () => {
  const app=workspace();app.get("titleInput").value="保留标题";app.get("contentInput").value="保留正文";
  app.context.fetch=async()=>({ok:false,json:async()=>({error:"DeepSeek 调用失败"})});
  await assert.rejects(app.polishCurrentCopy(),/DeepSeek/);
  assert.equal(app.get("titleInput").value,"保留标题");assert.equal(app.get("contentInput").value,"保留正文");
});

test("polish changes only title/body and preserves literal topic input", async () => {
  const app=workspace();app.get("titleInput").value="原题";app.get("contentInput").value="原文";
  const tags="#原话题  #第二个\n#第三个";app.get("tagsInput").value=tags;
  app.context.fetch=async()=>({ok:true,json:async()=>({copy:{title:"润色题",content:"润色文",tags:["不同标签"],engine:"deepseek"}})});
  await app.polishCurrentCopy();
  assert.equal(app.get("titleInput").value,"润色题");assert.equal(app.get("tagsInput").value,tags);
});

test("empty account clears fields and switching restores its own draft", async () => {
  const app = workspace();
  app.get("profileKeywords").value = "旧账号关键词";
  app.context.fetch = async () => ({ ok: true, json: async () => ({ profile_dir: "Default", profile: null }) });
  await app.loadProfile();
  assert.equal(app.get("profileKeywords").value, "");
  app.state.profileDrafts.set("Default", { manual_keywords: "摄影", manual_topics: "写真" });
  app.state.activeProfile = "Profile 1";
  app.displayProfile();
  assert.equal(app.get("profileKeywords").value, "");
  app.state.activeProfile = "Default";
  app.displayProfile();
  assert.equal(app.get("profileKeywords").value, "摄影");
});

test("late profile load cannot overwrite a newly selected account", async () => {
  const app = workspace();
  let finish;
  app.context.fetch = () => new Promise((resolve) => { finish = resolve; });
  const pending = app.loadProfile();
  app.state.activeProfile = "Profile 1";
  app.get("profileKeywords").value = "新账号";
  finish({ ok: true, json: async () => ({ profile_dir: "Default", profile: { manual_keywords: "旧账号" } }) });
  await pending;
  assert.equal(app.get("profileKeywords").value, "新账号");
});

test("generation result stays with its origin after an account switch", async () => {
  const app = workspace();
  app.get("profileKeywords").value = "摄影";
  let finish;
  app.context.fetch = (url) => url === "/api/config" || url === "/api/profile/save"
    ? Promise.resolve({ok:true, json:async()=>({prompts:{}})})
    : new Promise((resolve) => { finish = resolve; });
  const pending = app.generateProfile();
  await new Promise(resolve => setTimeout(resolve, 0));
  app.state.activeProfile = "Profile 1";
  app.displayProfile();
  const before = app.get("profileBox").textContent;
  finish({ ok: true, json: async () => ({ profile_dir: "Default", profile: { positioning: "摄影工作室" } }) });
  await pending;
  assert.equal(app.state.profiles.get("Default").positioning, "摄影工作室");
  assert.equal(app.state.profiles.has("Profile 1"), false);
  assert.equal(app.get("profileBox").textContent, before);
});

test("failed generation preserves saved profile and unsaved inputs", async () => {
  const app = workspace();
  app.state.profiles.set("Default", { positioning: "已保存定位", topics: [] });
  app.get("profileKeywords").value = "新关键词";
  app.context.fetch = async () => ({ ok: false, json: async () => ({ error: "AI 请求失败" }) });
  await assert.rejects(app.generateProfile(), /AI 请求失败/);
  assert.equal(app.get("profileKeywords").value, "新关键词");
  assert.match(app.get("profileBox").innerHTML, /已保存定位/);
  assert.equal(app.get("genProfileBtn").disabled, false);
});

test("copy settings clear on account switch and reopen only for the newly loaded workspace", async () => {
  const app = workspace(), visible = [];
  app.context.window.copySettings = {
    open: () => visible.push("open " + app.state.activeProfile),
    reset: () => visible.push("reset"),
  };
  app.state.current = {path: "/old"};
  app.get("titleInput").value = "旧账号手改稿";
  let finish;
  app.context.fetch = () => new Promise(resolve => { finish = resolve; });
  const late = app.selectStyle("praise");
  app.handleNav("copySettings");
  assert.equal(app.get("pageCopySettings").style.display, "");
  assert.equal(app.get("pagePublish").style.display, "none");
  app.context.fetch = async url => ({ok: true, json: async () => ({
    profile_dir: "Profile 2", config: {active_profile: "Profile 2", publish_mode: "immediate"},
    draft: url.startsWith("/api/draft?") ? {title: "新账号", content: "新稿", style: "process"} : null,
  })});
  const loading = app.loadAccountWorkspace("Profile 2");
  assert.deepEqual(visible, ["open Default", "reset"]);
  await loading;
  assert.deepEqual(visible, ["open Default", "reset", "open Profile 2"]);
  assert.equal(app.get("bottomBar").hidden, true);
  finish(copyResponse("旧账号结果"));
  assert.equal(await late, null);
  assert.deepEqual(Object.keys(app.state.styleCopies), ["process"]);
  app.handleNav("publish");
  assert.equal(app.get("pageCopySettings").style.display, "none");
  assert.equal(app.get("bottomBar").hidden, false);
  assert.equal(app.get("titleInput").value, "新账号");
  assert.equal(app.state.style, "process");
});

test("queue and draft restore the active tab and polish sends its account and style", async () => {
  const app = workspace();
  const tabs = ["praise", "story", "professional"].map(style => ({
    dataset: {style}, classList: {toggle() {}}, setAttribute(name, value) { this[name] = value; },
  }));
  app.context.document.querySelectorAll = selector => selector === "[data-style]" ? tabs : [];
  const selected = () => tabs.filter(t => t["aria-pressed"] === "true").map(t => t.dataset.style);
  app.state.activeProfile = "Profile 3";
  app.restoreDraft({title: "草稿", content: "草稿正文", style: "praise", notes: "旧备注"});
  assert.deepEqual(selected(), ["praise"]);
  app.state.queue = [{id: 1, status: "draft", payload: {style: "story", title: "故事", content: "正文"}},
    {id: 2, status: "draft", payload: {style: "unknown", title: "旧版", content: "正文"}}];
  app.loadQueueItem(0);
  assert.deepEqual(selected(), ["story"]);
  assert.equal(app.get("notes").value, "");
  assert.equal(app.currentPayload().style, "story");
  app.context.fetch = async (url, options) => {
    const body = JSON.parse(options.body);
    assert.equal(url, "/api/polish");
    assert.equal(body.profile_dir, "Profile 3");
    assert.equal(body.style, "story");
    return copyResponse("润色");
  };
  await app.polishCurrentCopy();
  app.loadQueueItem(1);
  assert.deepEqual(selected(), ["professional"]);
  assert.equal(app.get("generateBtn").disabled, true);
  app.leaveQueuePreview();
  assert.equal(app.get("generateBtn").disabled, false);
});

test("saving profile or general samples retires the old cache without clearing the editor", async () => {
  const app = workspace();
  app.state.current = {path: "/a"};
  app.get("publishMode").value = "immediate";
  let calls = 0;
  app.context.fetch = async url => {
    if (url === "/api/generate") return copyResponse("稿" + (++calls));
    return {ok: true, json: async () => ({profile_dir: "Default", profile: {}, prompts: {}, samples: ["通用范本"]})};
  };
  await app.generateCopy();
  await app.saveSamples();
  assert.equal(app.get("titleInput").value, "稿1");
  assert.equal(app.state.styleCopies.professional, undefined);
  await app.generateCopy();
  await app.saveProfile();
  assert.equal(app.get("titleInput").value, "稿2");
  assert.equal(app.state.styleCopies.professional, undefined);
});

test("profile navigation hides publish actions and returns without losing fields", () => {
  const app = workspace();
  app.get("profileKeywords").value = "摄影";
  app.showView("profile");
  assert.equal(app.get("pageProfile").style.display, "");
  assert.equal(app.get("pagePublish").style.display, "none");
  assert.equal(app.get("bottomBar").hidden, true);
  app.showView("publish");
  assert.equal(app.get("bottomBar").hidden, false);
  assert.equal(app.get("profileKeywords").value, "摄影");
});

const identitySource = fs.readFileSync(path.join(__dirname, "static/account-identity.js"), "utf8");
async function extract(state, selectors = {}) {
  return vm.runInNewContext(identitySource, {
    location: { hostname: "www.xiaohongshu.com", pathname: "/user/profile/visited-author" },
    window: { __INITIAL_STATE__: state }, document: { querySelector: (s) => selectors[s] || null },
  });
}

test("identity extraction uses signed-in state rather than visited author", async () => {
  const data = await extract({ user: { userInfo: { userId: "operator", nickname: "摄影师示例", imageb: "https://xhscdn.com/avatar" } }, userPageData: { nickname: "访问的作者" } });
  assert.equal(data.user_id, "operator");
  assert.equal(data.nickname, "摄影师示例");
});

test("ambiguous profile content is never reported as authenticated identity", async () => {
  const data = await extract({ userPageData: { userId: "visited-author", nickname: "访问的作者" } });
  assert.equal(data.logged_in, null);
});

test("explicit logout is reported without cached author details", async () => {
  const data = await extract({}, { '.login-container, form[action*="login"], .login-box': {} });
  assert.equal(data.logged_in, false);
});


test("cover result stays with original group when user switches while waiting", async () => {
  const app=workspace();
  app.state.current={path:"/original",selected_images:["/original/photo.jpg"]};
  app.state.activeProfile="Profile 1";
  app.get("coverPrompt").value="保留人物，逆光";
  app.get("coverModel").value="gemini-3.1-flash-image-preview";
  app.get("coverResolution").value="4k";
  app.get("coverPlatform").value="apiyi";
  app.get("coverSaveChk").checked=false;
  let resolve;
  app.context.fetch=()=>new Promise(r=>{resolve=r;});
  const request=app.generateCover();
  app.state.current={path:"/different",selected_images:["/different/photo.jpg"]};
  resolve({ok:true,json:async()=>({ok:true,b64:"picture",mime:"image/png",width:3000,height:4000,elapsed_sec:20})});
  await request;
  assert.equal(app.state.coverDraft,undefined);
  assert.equal(app.state.coverResult.target.group,"/original");
  assert.equal(app.get("coverSaveBtn").hidden,false);
  assert.match(app.get("runLog").textContent,/原素材文件夹/);
});

test("saving a previous cover never inserts it into a different account's current group", async () => {
  const app=workspace();
  app.state.current={path:"/different",selected_images:["/different/photo.jpg"]};
  app.state.activeProfile="Profile 2";
  let sent;
  app.context.fetch=async (url, options)=>{sent=JSON.parse(options.body);return {ok:true,json:async()=>({ok:true,path:"/original/AI封面/cover.png"})};};
  await app.saveCover({b64:"picture",mime:"image/png"},{group:"/original",profile:"Profile 1"});
  assert.equal(sent.folder,"/original/AI封面");
  assert.match(sent.filename,/.png$/);
  assert.equal(app.state.current.selected_images.length,1);
});


test("new GitHub release appears in the global notice with a clear update action", async () => {
  const app=workspace();
  app.context.fetch=async()=>({ok:true,json:async()=>({ok:true,update_available:true,latest_version:"2026.11.7",release:{version:"2026.11.7",package_ready:true,notes:"修复AI封面"}})});
  await app.checkForUpdates(true);
  assert.equal(app.get("updateBanner").hidden,false);
  assert.equal(app.get("updateButtonLabel").textContent,"有新版本");
  assert.equal(app.get("installUpdateBtn").disabled,false);
  assert.match(app.get("installUpdateBtn").textContent,/一键更新/);
  assert.match(app.get("updateTitle").textContent,/2026.11.7/);
});

test("latest-version and network-failure states are visible even for automatic checks", async () => {
  const app=workspace();
  app.context.fetch=async()=>({ok:true,json:async()=>({ok:true,update_available:false,current_version:"2026.11.7"})});
  await app.checkForUpdates(true);
  assert.match(app.get("updateStatus").textContent,/2026.11.7.*已是最新/);
  app.context.fetch=async()=>({ok:true,json:async()=>({ok:true,update_available:false,current_version:"2026.11.10",latest_version:"2026.11.9"})});
  await app.checkForUpdates(true);
  assert.match(app.get("updateStatus").textContent,/本地 v2026\.11\.10.*GitHub 最新 v2026\.11\.9/);
  app.context.fetch=async()=>{throw Error("offline");};
  await app.checkForUpdates(true);
  assert.match(app.get("updateStatus").textContent,/检查失败/);
  assert.match(app.get("updateButtonLabel").textContent,/重试/);
  assert.equal(app.get("checkUpdatesBtn").disabled,false);
});

test("concurrent version checks share one request", async () => {
  const app=workspace();let resolve;let calls=0;
  app.context.fetch=()=>{calls++;return new Promise(r=>{resolve=r;});};
  const first=app.checkForUpdates(true);const second=app.checkForUpdates(false);
  assert.equal(calls,1);
  resolve({ok:true,json:async()=>({ok:true,update_available:false,current_version:"2026.11.7"})});
  await Promise.all([first,second]);
  assert.equal(app.state.updateCheckPending,null);
});

test("focus checks are throttled and hidden tabs skip polling", async () => {
  const app=workspace();let calls=0;
  vm.runInContext('Date.now = () => 500000;',app.context);
  app.context.fetch=async()=>{calls++;return {ok:true,json:async()=>({ok:true,update_available:false,current_version:"2026.11.7"})};};
  app.state.lastUpdateCheckAt=400000;
  app.maybeCheckForUpdates();assert.equal(calls,0);
  app.state.lastUpdateCheckAt=300000;app.context.document.visibilityState="hidden";
  app.maybeCheckForUpdates();assert.equal(calls,0);
  app.context.document.visibilityState="visible";
  app.maybeCheckForUpdates();await app.state.updateCheckPending;
  assert.equal(calls,1);
});

test("update checks start before other workspace requests and register one ten-minute timer", async () => {
  const app=workspace();let interval;const events=[];
  app.context.setInterval=(callback,ms)=>{interval={callback,ms};return 1;};
  app.context.window={addEventListener:(name)=>events.push(name)};
  app.context.document.addEventListener=(name)=>events.push(name);
  app.context.fetch=async()=>({ok:true,json:async()=>({ok:true,update_available:false,current_version:"2026.11.7"})});
  app.startUpdateChecks();await app.state.updateCheckPending;app.startUpdateChecks();
  assert.equal(interval.ms,600000);
  assert.deepEqual(events,["visibilitychange","focus"]);
});

test("draft read and write stay inside the active account", async () => {
  const app=workspace();
  app.state.activeProfile="Profile 2";
  app.state.config={active_profile:"Profile 2"};
  app.get("titleInput").value="二号草稿标题";
  app.get("contentInput").value="二号草稿正文";
  app.get("tagsInput").value="#艺考照";
  app.state.localTopicTemplates=[{name:"二号模板",tags:["艺考照"],source:"local"}];
  app.state.selectedLocalTemplate="二号模板";
  let saved;let loadedUrl;
  app.context.fetch=async (url,options)=>{
    if(options?.method==="POST"){saved={url,body:JSON.parse(options.body)};return {ok:true,json:async()=>({ok:true,draft:saved.body.draft})};}
    loadedUrl=url;
    return {ok:true,json:async()=>({ok:true,draft:{title:"二号草稿标题",content:"二号草稿正文",tags:["艺考照"],selected_local_template:"二号模板"}})};
  };
  await app.saveActiveDraft();
  assert.equal(saved.url,"/api/draft");
  assert.equal(saved.body.profile_dir,"Profile 2");
  assert.equal(saved.body.draft.title,"二号草稿标题");
  assert.equal(saved.body.draft.selected_local_template,"二号模板");
  assert.equal(saved.body.draft.tags.length,1);
  const draft=await app.loadDraft("Profile 2");
  assert.equal(loadedUrl,"/api/draft?profile_dir=Profile%202");
  assert.equal(draft.title,"二号草稿标题");
});

test("恢复有图草稿后模板预览显示客户名且保留手改标题", () => {
  const app=workspace();
  app.get("coverPreviewImg").getAttribute=key=>app.get("coverPreviewImg")[key];
  app.get("fixedTitlePrefix").value="27届艺考生";
  app.restoreDraft({title:"手改标题",content:"手改正文",
    folder:{name:"11月1日 合成01",path:"/fixtures/合成01",all_images:["/fixtures/合成01/01.jpg"]}});
  assert.equal(app.get("fixedTitlePreview").textContent,"27届艺考生 × 合成01");
  assert.equal(app.get("titleInput").value,"手改标题");
});

test("restoring a draft drops a topic template that belongs to another account", () => {
  const app=workspace();
  app.state.activeProfile="Profile 2";
  app.state.localTopicTemplates=[{name:"二号模板",tags:["艺考照"],source:"local"}];
  const restored=app.restoreDraft({
    title:"二号标题",content:"二号正文",tags:["艺考照"],notes:"",model_name:"",shooting_date:"",
    album:"二号合集",location:"北京",visibility:"公开可见",publish_mode:"immediate",original:true,
    selected_local_template:"一号模板",
  });
  assert.equal(restored,true);
  assert.equal(app.get("titleInput").value,"二号标题");
  assert.equal(app.get("defaultAlbum").value,"二号合集");
  assert.equal(app.state.selectedLocalTemplate,"");
  assert.equal(app.currentPayload().local_topic_template,"");
});

test("queue start and pause carry the account profile", async () => {
  const app=workspace();
  app.state.activeProfile="Profile 2";
  app.state.queue=[{id:1,status:"queued",payload:{}}];
  const sent=[];
  app.context.fetch=async (url,options)=>{
    if(options?.body) sent.push({url,body:JSON.parse(options.body)});
    else sent.push({url,body:null});
    return {ok:true,json:async()=>({ok:true,items:[],enabled:true})};
  };
  await app.runQueue();
  assert.equal(sent[0].url,"/api/queue/start");
  assert.equal(sent[0].body.profile_dir,"Profile 2");
  await app.pauseQueue();
  assert.equal(sent.at(-1).url,"/api/queue/pause");
  assert.equal(sent.at(-1).body.profile_dir,"Profile 2");
});


test("creator Auth store provides stable operator ID without leaving a draft", async () => {
  const data=await vm.runInNewContext(identitySource,{
    location:{hostname:"creator.xiaohongshu.com",pathname:"/publish/publish"},window:{},
    document:{querySelector:s=>s==="#app"?{__vue_app__:{config:{globalProperties:{$store:{state:{Auth:{userInfo:{userId:"operator-123",userName:"当前运营者"}}}}}}}}:null}
  });
  assert.equal(data.user_id,"operator-123");assert.equal(data.nickname,"当前运营者");
});

test("hosted collage threshold is saved with the image settings and clamped to 0-18", () => {
  const app=workspace();
  assert.equal(app.currentPayload().fx_params.collage_threshold,4);  // 未填写时按 4 张
  for (const [typed, saved] of [["0",0],["6",6],["99",18],["-3",0],["abc",4],["2.6",3]]) {
    app.get("collageThreshold").value=typed;
    assert.equal(app.currentPayload().fx_params.collage_threshold,saved,typed);
  }
});

test("index page offers the collage threshold control inside the watermark panel", () => {
  const html=fs.readFileSync(path.join(__dirname,"templates/index.html"),"utf8");
  const panel=html.slice(html.indexOf('data-rc="watermark"'),html.indexOf('data-rc="logo"'));
  assert.match(panel,/<input type="number" id="collageThreshold" min="0" max="18" step="1" value="4"/);
  const app=fs.readFileSync(path.join(__dirname,"static/app.js"),"utf8");
  assert.match(app,/"collageThreshold"\]\.forEach/);
  assert.match(app,/"collageThreshold", s\.collage_threshold \?\? 4/);
});

test("06 single and batch orders stay in sync, the host uses its own saved order",async()=>{
  const app=workspace(),requests=[];
  app.state.batchRootPath="/demo";
  app.get("host_root_path").value="/demo";
  app.get("host_selection").value="ordered";
  app.get("planTotal").value="15";
  app.get("dailyLimit").value="3";
  app.context.fetch=async (url,options)=>{
    requests.push([url,options.body?JSON.parse(options.body):{}]);
    return {ok:true,json:async()=>({ok:true,created:[],items:[]})};
  };
  app.bindEvents();
  await app.get("batchFolderOrder").listeners.change[0]({target:{value:"latest"}});
  assert.equal(app.get("folderOrderSelect").value,"latest");
  assert.match(app.get("batchFolderPreview").innerHTML,/最新/);
  app.context.syncHostFolderPreview();
  assert.match(app.get("hostFolderPreview").innerHTML,/按文件夹和文件顺序/);
  await app.context.generatePlanQueue("manual");
  await app.get("folderOrderSelect").listeners.change[0]({target:{value:"sequential"}});
  assert.equal(app.get("batchFolderOrder").value,"sequential");
  app.get("host_selection").value="latest";
  app.context.syncHostFolderPreview();
  assert.match(app.get("hostFolderPreview").innerHTML,/最新素材优先/);
  await app.context.generatePlanQueue("manual");
  const batches=requests.filter(([url])=>url==="/api/plan/generate").map(([,body])=>[body.total,body.selection]);
  assert.deepEqual(batches,[[15,"latest"],[15,"ordered"]]);
});

test("06 legacy host shows migration and status without resetting the chosen order on a background refresh",async()=>{
  const app=workspace();
  const source=fs.readFileSync(path.join(__dirname,"static/hosting.js"),"utf8");
  app.context.setInterval=()=>0;
  app.context.window.syncHostFolderPreview=app.context.syncHostFolderPreview;
  app.context.document.addEventListener=(type,callback)=>{if(type==="DOMContentLoaded")callback();};
  app.context.fetch=async()=>({ok:true,json:async()=>({
    profile_dir:"Default",jobs:[],common_windows:[],
    plan:{config:{root_path:"/demo",selection:"ordered"},enabled:false,migration_note:"随机已改为按顺序选材"}
  })});
  vm.runInContext(source,app.context);
  await app.context.window.loadHost(true);
  assert.match(app.get("hostMigration").textContent,/按顺序选材/);
  const select=app.get("host_selection");
  assert.equal(select.value,"ordered");
  select.value="latest";
  select.listeners.change[0]();
  await app.context.window.loadHost();
  assert.equal(select.value,"latest");
  assert.match(app.get("hostFolderPreview").innerHTML,/最新素材优先/);
});

test('stale signed-in state never wins over a verification or login prompt',async()=>{
  const cached={user:{userInfo:{userId:'A',nickname:'同名'}}};
  assert.equal((await extract(cached,{'.login-container, form[action*="login"], .login-box':{}})).logged_in,false);
  assert.equal((await extract(cached,{'iframe[src*=captcha],.verify-dialog,[class*=captcha]':{}})).risky,true);
});

test('a different ID in the signed-in navigation blocks stale profile data without a fetch',async()=>{
  const data=await extract({user:{userInfo:{userId:'A',nickname:'同名'}}},{
    '.main-container .user a[href*="/user/profile/"], .side-bar .user a[href*="/user/profile/"]':{getAttribute:()=>'/user/profile/B'}
  });
  assert.equal(data.conflict,true);
  assert.equal(data.user_id,undefined);
});

test('old snooze and bypass actions are absent from the candidate web page',()=>{
  for(const file of ['templates/index.html','static/app.js']){
    const content=fs.readFileSync(path.join(__dirname,file),'utf8');
    assert.doesNotMatch(content,/accountMismatchSnooze|24 小时内不再提示|adopt: true|忽略差异，直接发布|click-publish-ignore/);
  }
});

test('同一份登录资料内的 ID 冲突时不给出可采用的账号',async()=>{
  const result=await extract({user:{userInfo:{userId:'one',basicInfo:{userId:'other',nickname:'同名'}}}});
  assert.equal(result.conflict,true);
  assert.equal(result.user_id,undefined);
});
