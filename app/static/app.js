const MAX_NOTE_IMAGES = 18;
const COPY_STYLE_LABELS = {
  praise: "夸赞型", professional: "专业展示", process: "过程分享", opinion: "观点讨论",
  story: "案例故事", painpoint: "行业痛点视角", knowledge: "行业干货分享", advantage: "自我优势",
};
const COPY_STYLE_KEYS = Object.keys(COPY_STYLE_LABELS);

const state = {
  config: {},
  candidates: [],
  current: null,
  style: "professional",
  generated: null,
  styleCopies: {}, // 本组素材已生成的文案和手改稿，按类型保留
  copyTarget: null,
  polishTarget: null,
  styleLoading: {},
  copyEpoch: 0,
  styleEpoch: {},
  collageSelection: [],
  previewDebounce: null,
  excluded: new Set(), // 单张垃圾桶：本次发布排除
  editorAppPath: "",
  queue: [], // 任务队列条目
  queueIndex: 0,
  queueRunning: false,
  queueEnabled: false,
  publishScope: "single",
  batchRootPath: "",
  scheduleSuggestion: "",
  activeProfile: "Default",
  accounts: [],
  accountBusy: false,
  profileDrafts: new Map(),
  profiles: new Map(),
  profileRequests: new Set(),
  profileLoadId: 0,
  profilePrompts: new Map(),
  profileSamples: new Map(),
  viewedGroups: new Set(),
  logo: { enabled: false, path: "", scale: 18, opacity: 100, vpos: 92, hpos: 92 },
  logoLibrary: [],
  aiCopyDefault: (() => { try { return localStorage.getItem("xhs.aiCopy") !== "0"; } catch (_) { return true; } })(),
  aiCopy: true,
  fixedTemplate: null,
  watermark: { enabled: false, path: "", scale: 120, opacity: 40, tiled: true },
  saveOverlayLocal: false,
  latestUpdate: null,
  manualPublish: null,
  manualPublishes: new Map(),
  localTopicTemplates: [],
  manualAlbums: [],
  publishingResources: {},
  selectedLocalTemplate: "",
  platformImportRows: [],
  platformImportError: "",
  editingTemplateName: "",
  queuePreview: null,
  accountEpoch: 0,
  accountWorkspaceProfile: "",
  restoringAccount: false,
  draftSaveTimer: null,
  draftDirty: false,
  configLoadId: 0,
  fxLoadId: 0,
  historyLoadId: 0,
  queueLoadId: 0,
  draftLoadId: 0,
};

const $ = (id) => document.getElementById(id);

// 同一账号切走再切回后，先前工作区的异步结果也已过期。
function accountGuard() {
  const { activeProfile, accountEpoch } = state;
  return () => state.activeProfile === activeProfile && state.accountEpoch === accountEpoch;
}

async function api(path, body = null, { keepalive = false } = {}) {
  const options = body
    ? {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      }
    : {};
  if (keepalive && options.body && new Blob([options.body]).size <= 65536) options.keepalive = true;
  const res = await fetch(path, options);
  const data = await res.json();
  if (!res.ok || data.ok === false) {
    const msg = data.error || data.result?.stderr || data.result?.stdout || "请求失败";
    const error = new Error(msg);
    error.data = data;
    throw error;
  }
  return data;
}

function log(message) {
  $("runLog").textContent = `[${new Date().toLocaleTimeString()}] ${message}`;
}

function setBridge(status, ok = null) {
  const el = $("bridgeStatus");
  el.textContent = status;
  el.classList.toggle("ok", ok === true);
  el.classList.toggle("bad", ok === false);
}

const UPDATE_POLL_MS = 10 * 60 * 1000;
const UPDATE_FOCUS_MIN_MS = 2 * 60 * 1000;

function renderUpdateBanner(release) {
  const banner = $("updateBanner");
  state.latestUpdate = release;
  $("updateTitle").textContent = `发现新版本 ${release.version}，是否更新？`;
  $("updateNotes").textContent = release.notes || "包含软件功能和问题修复。";
  $("installUpdateBtn").disabled = !release.package_ready;
  $("installUpdateBtn").title = release.package_ready ? "下载更新并重启软件" : "此版本暂缺少完整更新包";
  $("installUpdateBtn").textContent = release.package_ready ? "一键更新并重启" : "更新包准备中";
  $("updateButtonLabel").textContent = "有新版本";
  $("checkUpdatesBtn").classList.toggle("has-update", true);
  $("updateStatus").textContent = `可更新至 ${release.version}`;
  $("updateStatus").classList.toggle("is-error", false);
  banner.hidden = false;
}

async function checkForUpdates(silent = false) {
  if (state.updateCheckPending) return state.updateCheckPending;
  const button = $("checkUpdatesBtn");
  button.disabled = true;
  $("updateButtonLabel").textContent = "正在检查…";
  $("updateStatus").classList.toggle("is-error", false);
  state.lastUpdateCheckAt = Date.now();
  state.updateCheckPending = (async () => {
    try {
      const data = await api("/api/update/check");
      if (data.update_available) {
        renderUpdateBanner(data.release);
        if (!silent) log(`发现新版本 ${data.latest_version}，可在顶部一键更新。`);
      } else {
        state.latestUpdate = null;
        $("updateBanner").hidden = true;
        $("updateButtonLabel").textContent = "检查更新";
        button.classList.toggle("has-update", false);
        $("updateStatus").textContent = data.latest_version && data.latest_version !== data.current_version
          ? `本地 v${data.current_version} · GitHub 最新 v${data.latest_version}`
          : `v${data.current_version} · 已是最新`;
        if (!silent) {
          const message = data.latest_version && data.latest_version !== data.current_version
            ? `本地版本 ${data.current_version}，GitHub 最新版 ${data.latest_version}。`
            : `当前已是最新版本 ${data.current_version}。`;
          log(message);
        }
      }
    } catch (error) {
      $("updateButtonLabel").textContent = state.latestUpdate ? "有新版本" : "重试检查更新";
      $("updateStatus").textContent = "检查失败 · 点击重试";
      $("updateStatus").classList.toggle("is-error", true);
      if (!silent) log(error.message);
    } finally {
      button.disabled = false;
    }
  })();
  try { return await state.updateCheckPending; }
  finally { state.updateCheckPending = null; }
}

function maybeCheckForUpdates(minInterval = UPDATE_FOCUS_MIN_MS) {
  if (document.visibilityState === "hidden" || state.updateCheckPending) return;
  if (Date.now() - (state.lastUpdateCheckAt || 0) >= minInterval) checkForUpdates(true);
}

function startUpdateChecks() {
  if (state.updatePollTimer) return;
  checkForUpdates(true);
  state.updatePollTimer = setInterval(() => maybeCheckForUpdates(UPDATE_POLL_MS), UPDATE_POLL_MS);
  document.addEventListener("visibilitychange", () => maybeCheckForUpdates());
  window.addEventListener("focus", () => maybeCheckForUpdates());
}

async function waitForUpdatedServer(expectedVersion) {
  const deadline = Date.now() + 90000;
  while (Date.now() < deadline) {
    try {
      const response = await fetch("/api/version", { cache: "no-store" });
      if (response.ok) {
        const data = await response.json();
        if (data.version === expectedVersion) {
          location.reload();
          return;
        }
      }
    } catch (_) {
      // The service is expected to be unavailable while its process restarts.
    }
    await new Promise((resolve) => setTimeout(resolve, 900));
  }
  log("更新程序仍在运行，但新版本服务尚未就绪。请查看 data/update.log。");
}

async function installUpdate() {
  const release = state.latestUpdate;
  if (!release?.package_ready) {
    log("当前 Release 缺少可验证的更新包。");
    return;
  }
  if (!confirm(`将下载版本 ${release.version} 并重启软件。当前未完成的发布任务不会丢失，但请确保队列已暂停。继续吗？`)) return;

  const button = $("installUpdateBtn");
  button.disabled = true;
  button.textContent = "正在启动更新…";
  try {
    const result = await api("/api/update/install", { version: release.version });
    $("updateTitle").textContent = `正在安装版本 ${result.version}`;
    $("updateNotes").textContent = "软件会在文件校验和重启完成后自动重新载入。";
    log(`已启动版本 ${result.version} 的更新，正在等待服务重启…`);
    await waitForUpdatedServer(result.version);
  } catch (error) {
    button.disabled = false;
    button.textContent = "一键更新并重启";
    log(error.message);
  }
}

function tagsFromInput() {
  return $("tagsInput").value
    .split(/[，,\s#]+/)
    .map((s) => s.trim())
    .filter(Boolean);
}

function parseWindowLabel(label) {
  const times = [...String(label).matchAll(/([01]?\d|2[0-4]):([0-5]\d)/g)].map(
    (m) => `${m[1].padStart(2, "0")}:${m[2]}`,
  );
  if (!times.length) return null;
  const norm = (t) => (t === "24:00" ? "23:59" : t);
  if (times.length === 1) return [norm(times[0]), norm(times[0])];
  return [norm(times[0]), norm(times[1])];
}

function swRowHtml(range) {
  return `
    <div class="sw-row">
      <input type="time" class="sw-start" value="${range[0]}" />
      <span class="sw-sep">至</span>
      <input type="time" class="sw-end" value="${range[1]}" />
      <button type="button" class="sw-del ghost" title="删除该时间段">×</button>
    </div>
  `;
}

function renderScheduleEditor(windows = []) {
  const list = $("scheduleWindowList");
  list.innerHTML = windows.length
    ? windows.map((w) => swRowHtml(parseWindowLabel(w) || ["20:00", "22:00"])).join("")
    : swRowHtml(["20:00", "22:00"]);
  list.querySelectorAll(".sw-del").forEach((btn) => {
    btn.addEventListener("click", () => {
      const rows = list.querySelectorAll(".sw-row");
      if (rows.length <= 1) return;
      btn.closest(".sw-row").remove();
    });
  });
}

function scheduleWindowsFromEditor() {
  return [...document.querySelectorAll("#scheduleWindowList .sw-row")]
    .map((row) => {
      const s = row.querySelector(".sw-start").value;
      const e = row.querySelector(".sw-end").value;
      if (!s || !e) return null;
      return s === e ? s : `${s}-${e}`;
    })
    .filter(Boolean);
}

function resourceNames(items = []) {
  return items
    .map((item) => typeof item === "string" ? item : item?.name)
    .map((name) => String(name || "").trim())
    .filter(Boolean);
}

function parseLocalTemplateTopics(value) {
  const topics = [...new Set(String(value || "")
    .split(/[#\s,，;；、]+/)
    .map((item) => item.trim().replace(/^#+/, ""))
    .filter(Boolean))];
  if (topics.length < 1 || topics.length > 10) {
    throw new Error("每个话题模板需要 1–10 个话题；超过 10 个请拆成多个模板。");
  }
  if (topics.some((item) => item.length > 50)) throw new Error("单个话题不能超过 50 字。");
  return topics;
}

function renderTopicTemplateTabs() {
  const wrap = $("topicTemplateTabs");
  if (!wrap) return;
  const templates = (state.localTopicTemplates || []).slice(0, 10);
  wrap.innerHTML = templates.map((item) => {
    const topics = (item.tags || []).map((tag) => `#${tag}`).join(" ");
    return `<button type="button" class="template-tab${item.name === state.selectedLocalTemplate ? " selected" : ""}" data-template="${escapeHtml(item.name)}" title="${escapeHtml(topics)}">${escapeHtml(item.name)}</button>`;
  }).join("");
  wrap.querySelectorAll("[data-template]").forEach((button) => {
    button.addEventListener("click", () => applyLocalTopicTemplate(button.dataset.template));
  });
}

function applyLocalTopicTemplate(name) {
  const template = (state.localTopicTemplates || []).find((item) => item.name === name);
  if (!template) return;
  state.selectedLocalTemplate = template.name;
  $("tagsInput").value = template.tags.map((tag) => `#${tag}`).join(" ");
  $("tagPreview").innerHTML = template.tags.map((tag) => `<span class="tag-chip">#${escapeHtml(tag)}</span>`).join("");
  renderTopicTemplateTabs();
  updateChecklist();
  savePublishPreferences({ tags: template.tags, local_topic_template: template.name })
    .catch((error) => log(`保存话题模板失败：${error.message}`));
}

function clearSelectedLocalTemplate() {
  state.selectedLocalTemplate = "";
  renderTopicTemplateTabs();
}

const XHS_UI_KEY = "xhsPublishUi.v1";

function xhsUiStore() {
  try {
    return JSON.parse(localStorage.getItem(XHS_UI_KEY) || "{}") || {};
  } catch (_) {
    return {};
  }
}

function xhsUiValues() {
  const values = xhsUiStore()[state.activeProfile] || {};
  return {
    allowCopy: values.allowCopy !== false,
    visibility: typeof values.visibility === "string" ? values.visibility : "",
    declaration: typeof values.declaration === "string" ? values.declaration : "",
    repostOrigin: values.repostOrigin || "",
    repostSource: String(values.repostSource || ""),
    activityOptions: Array.isArray(values.activityOptions) ? values.activityOptions : [],
    activities: values.activities && typeof values.activities === "object" ? values.activities : {},
  };
}

function saveXhsUi(patch = {}) {
  const store = xhsUiStore();
  store[state.activeProfile] = { ...(store[state.activeProfile] || {}), ...patch };
  try {
    localStorage.setItem(XHS_UI_KEY, JSON.stringify(store));
  } catch (_) {
    // localStorage 不可用时只保留本次会话内的界面状态。
  }
}

function renderXhsUiSettings() {
  if (!$("xhsVisibilityLabel")) return;
  const values = xhsUiValues();
  const visibility = values.visibility || $("visibility").value || "公开可见";
  $("xhsVisibilityLabel").textContent = visibility;
  $("xhsDeclarationLabel").textContent = values.declaration || "添加内容类型声明";
  if ($("xhsRepostField")) {
    $("xhsRepostField").hidden = values.declaration !== "内容来源声明：来源转载";
    $("xhsRepostSource").value = values.repostSource;
    $("xhsRepostOrigin").value = values.repostOrigin;
  }
  $("xhsDeclarationLabel").classList.toggle("has-value", Boolean(values.declaration));
  $("xhsAllowCopyChk").checked = values.allowCopy;

  const album = $("defaultAlbum").value.trim();
  $("xhsCollectionName").textContent = album;
  $("xhsCollectionName").hidden = !album;
  $("xhsCollectionClear").hidden = !album;

  const location = $("defaultLocation").value.trim();
  $("xhsLocationLabel").textContent = location || "添加地点";
  $("xhsLocationLabel").classList.toggle("has-value", Boolean(location));

  const activityList = $("xhsActivityList");
  if (activityList) {
    const names = new Set([...values.activityOptions, ...Object.keys(values.activities).filter(name => values.activities[name])]);
    const cards = Array.from(names, name => {
      const card = document.createElement("div");
      card.className = "xhs-activity-card";
      const label = document.createElement("b");
      label.textContent = name;
      const button = document.createElement("button");
      button.type = "button";
      button.dataset.activity = name;
      button.className = "xhs-activity-action";
      button.classList.toggle("is-linked", Boolean(values.activities[name]));
      button.textContent = values.activities[name] ? "取消关联" : "关联";
      card.append(label, button);
      return card;
    });
    activityList.replaceChildren(...cards);
  }
  document.querySelectorAll("#xhsVisibilityMenu [data-visibility]").forEach((item) => {
    item.classList.toggle("is-selected", item.dataset.visibility === visibility);
  });
  document.querySelectorAll("#xhsDeclarationMenu [data-declaration]").forEach((item) => {
    item.classList.toggle("is-selected", item.dataset.declaration === values.declaration);
  });
}

function toggleXhsSection(button) {
  const body = $(button.dataset.collapse);
  if (!body) return;
  const expanded = button.getAttribute("aria-expanded") !== "false";
  button.setAttribute("aria-expanded", String(!expanded));
  const label = button.querySelector("span");
  if (label) label.textContent = expanded ? "展开" : "收起";
  body.hidden = expanded;
}

function setXhsVisibility(value) {
  const supported = ["公开可见", "仅自己可见", "仅互关好友可见"];
  saveXhsUi({ visibility: value });
  if (supported.includes(value)) {
    $("visibility").value = value;
    savePublishPreferences({ visibility: value }).catch((error) => log(`保存可见范围失败：${error.message}`));
  } else {
    if ($("visibility").value !== "公开可见") $("visibility").value = "公开可见";
    log(`「${value}」目前只保留在软件界面，自动填入小红书时按公开可见处理。`);
  }
  updateChecklist();
  renderXhsUiSettings();
}

function restorePublishMemory() {
  const template = (state.localTopicTemplates || []).find(
    (item) => item.name === state.config.last_local_topic_template,
  );
  state.selectedLocalTemplate = template ? template.name : "";
  const tags = template
    ? template.tags
    : (Array.isArray(state.config.last_tags) ? state.config.last_tags : []);
  $("tagsInput").value = tags.map((tag) => `#${tag}`).join(" ");
  $("tagPreview").innerHTML = tags.map((tag) => `<span class="tag-chip">#${escapeHtml(tag)}</span>`).join("");
  $("defaultAlbum").value = state.config.default_album || "";
  $("defaultLocation").value = state.config.default_location || "";
  $("visibility").value = state.config.visibility || "公开可见";
  $("publishMode").value = state.config.publish_mode || "scheduled";
  const windows = Array.isArray(state.config.schedule_windows) ? state.config.schedule_windows : [];
  const wantedWindow = state.config.default_schedule_window || "";
  if (wantedWindow && windows.includes(wantedWindow)) $("scheduleWindow").value = wantedWindow;
  $("originalChk").checked = state.config.original_enabled !== false;
  syncPublishRadios();
  renderTopicTemplateTabs();
  renderXhsUiSettings();
}

function refreshScheduleWindowOptions(windows = scheduleWindowsFromEditor()) {
  const current = $("scheduleWindow").value;
  $("scheduleWindow").innerHTML = windows.length
    ? windows.map((item) => `<option value="${escapeHtml(item)}">${escapeHtml(item)}</option>`).join("")
    : '<option value="">未设置时间段</option>';
  if (windows.includes(current)) {
    $("scheduleWindow").value = current;
  }
}

function ensureCurrentTemplateValid() {
  if (!state.selectedLocalTemplate) return;
  const names = new Set((state.localTopicTemplates || []).map((item) => item.name));
  if (names.has(state.selectedLocalTemplate)) return;
  state.selectedLocalTemplate = "";
  renderTopicTemplateTabs();
  log("当前话题模板不属于这个账号，已自动清空，请重新选择模板。");
}

function currentPayload() {
  ensureCurrentTemplateValid();
  const current = state.current || {};
  const publishMode = $("publishMode").value;
  const allImages = current.selected_images || [];
  const images = allImages.filter((p) => !state.excluded.has(p));
  return {
    folder_path: current.path || "",
    folder_name: current.name || "",
    material_root: current.materialRoot || "",
    material_mode: current.materialMode || "mixed",
    images,
    model_name: $("modelName").value.trim(),
    style: state.style,
    title: $("titleInput").value.trim(),
    content: $("contentInput").value.trim(),
    tags: tagsFromInput(),
    album: $("defaultAlbum").value.trim(),
    location: $("defaultLocation").value.trim(),
    topic_template: "",
    local_topic_template: state.selectedLocalTemplate,
    shooting_date: $("shootingDate").value,
    shooting_location: $("defaultLocation").value.trim(),
    publish_mode: publishMode,
    schedule_window: publishMode === "scheduled" ? $("scheduleWindow").value : "",
    schedule_time: publishMode === "scheduled" ? $("schedulePreview").value.replace(" ", "T") : "",
    profile_dir: state.activeProfile || "Default",
    expected_user_id: state.accounts.find(a => a.dir === state.activeProfile)?.identity?.user_id || "",
    original: $("originalChk").checked,
    declaration: xhsUiValues().declaration,
    repost_origin: xhsUiValues().declaration === "内容来源声明：来源转载" ? xhsUiValues().repostOrigin : "",
    repost_source: xhsUiValues().declaration === "内容来源声明：来源转载" ? xhsUiValues().repostSource.trim() : "",
    activities: Object.entries(xhsUiValues().activities).filter(([, selected]) => selected).map(([name]) => name),
    allow_copy: $("xhsAllowCopyChk").checked,
    fx_params: fxParamsFromUI(),
    mentions: ($("mentionsInput")?.value || "").split(/\n+/).map((s) => s.trim()).filter(Boolean),
    visibility: $("visibility").value,
  };
}

function updateChecklist() {
  // 发布确认清单 UI 已移除。发布设置不做提前缓存：仅填入发布页 / 立即发布 /
  // 定时发布三个入口都会在点击瞬间调用 currentPayload() 读取当时界面上的全部设置。
  scheduleDraftSave();
}

function draftSnapshot() {
  rememberEditedCopy();
  const payload = currentPayload();
  const current = state.current || {};
  const allImages = current.selected_images || [];
  // 草稿只保留可继续编辑的文字与模型标识，识图观察和请求内容不写入草稿。
  const styleDrafts = {};
  for (const style of COPY_STYLE_KEYS) {
    const copy = state.styleCopies[style];
    if (!copy || copy.engine === "fixed-template") continue;
    const { title, content, engine, model, provider, provider_label, warning } = copy;
    styleDrafts[style] = { title, content, engine, model, provider, provider_label, warning,
      edited: !!copy._edited, ai_used: !!copy.ai_used };
  }
  return {
    title: $("titleInput").value,
    content: $("contentInput").value,
    style_drafts: styleDrafts,
    tags: payload.tags,
    mentions: payload.mentions,
    selected_local_template: payload.local_topic_template,
    model_name: payload.model_name,
    shooting_date: payload.shooting_date,
    notes: $("notes")?.value || "",
    album: payload.album,
    location: payload.location,
    visibility: payload.visibility,
    publish_mode: payload.publish_mode,
    schedule_window: payload.schedule_window,
    schedule_preview: $("schedulePreview")?.value || "",
    original: payload.original,
    style: state.style,
    folder: current.path
      ? {
          path: current.path,
          name: current.name || "",
          material_root: current.materialRoot || "",
          material_mode: current.materialMode || "mixed",
          all_images: [...allImages],
          excluded: [...state.excluded],
        }
      : null,
  };
}

function scheduleDraftSave() {
  if (!state.activeProfile || state.restoringAccount || state.queuePreview) return;
  state.draftDirty = true;
  clearTimeout(state.draftSaveTimer);
  state.draftSaveTimer = setTimeout(() => {
    state.draftSaveTimer = null;
    if (!state.draftDirty || state.restoringAccount || state.queuePreview) return;
    saveActiveDraft().catch(() => {});
  }, 700);
}

let draftWrites = Promise.resolve();
async function saveActiveDraft({ profile = state.activeProfile, silent = true, keepalive = false } = {}) {
  if (!profile || profile !== state.activeProfile || state.restoringAccount || state.queuePreview) return null;
  // 工作区尚未加载完成时不要用空表单覆盖该账号已保存的草稿。
  if (!state.config || !Object.keys(state.config).length) return null;
  clearTimeout(state.draftSaveTimer);
  state.draftSaveTimer = null;
  state.draftDirty = false;
  try {
    // 在等待前固定本次账号、素材和各类型文案，避免慢请求晚于新稿落盘。
    const draft = draftSnapshot();
    draftWrites = draftWrites.catch(() => {}).then(() => api("/api/draft", { profile_dir: profile, draft }, { keepalive }));
    const data = await draftWrites;
    return data.draft || null;
  } catch (error) {
    if (!silent) log(`保存账号草稿失败：${error.message}`);
    throw error;
  }
}

async function loadDraft(profile) {
  const requestId = ++state.draftLoadId;
  const data = await api(`/api/draft?profile_dir=${encodeURIComponent(profile)}`);
  if (requestId !== state.draftLoadId || profile !== state.activeProfile) return null;
  if (data.profile_dir && data.profile_dir !== profile) throw new Error("草稿账号不一致，请刷新后重试。");
  return data.draft || null;
}

function restoreDraft(draft) {
  if (!draft) return false;
  const folder = draft.folder;
  const tags = Array.isArray(draft.tags) ? draft.tags : [];
  const hasContent = Boolean(draft.title || draft.content || tags.length || draft.notes ||
    COPY_STYLE_KEYS.some(style => draft.style_drafts?.[style]));
  if (folder?.path && Array.isArray(folder.all_images) && folder.all_images.length) {
    renderRecommendation(
      {
        name: folder.name || folder.path.split("/").pop() || "账号草稿",
        display_name: folder.name || folder.path.split("/").pop() || "账号草稿",
        path: folder.path,
        model_name: draft.model_name || "",
        shooting_date: draft.shooting_date || "",
        image_count: folder.all_images.length,
        images: folder.all_images,
        selected_images: folder.all_images,
        materialMode: folder.material_mode || "mixed",
        materialRoot: folder.material_root || "",
        latest_mtime_label: "账号草稿",
        score_reason: "从本账号草稿恢复",
        hierarchy: [],
        year: "",
        month: "",
      },
      { prefetch: false },
    );
    state.excluded = new Set(folder.excluded || []);
    renderThumbStrip(folder.all_images);
  } else if (hasContent) {
    resetMaterialSelection("当前账号有一份未配图片的草稿，请选择素材。");
  } else {
    return false;
  }
  const template = (state.localTopicTemplates || []).find((item) => item.name === draft.selected_local_template);
  state.selectedLocalTemplate = template ? template.name : "";
  $("titleInput").value = draft.title || "";
  $("contentInput").value = draft.content || "";
  $("contentCount").textContent = String((draft.content || "").length);
  $("copyEngine").textContent = "已恢复账号草稿";
  $("tagsInput").value = tags.map((tag) => `#${tag}`).join(" ");
  $("tagPreview").innerHTML = tags
    .map((tag) => `<span class="tag-chip">#${escapeHtml(tag)}</span>`)
    .join("");
  $("modelName").value = draft.model_name || "";
  $("shootingDate").value = draft.shooting_date || "";
  if ($("notes")) $("notes").value = draft.notes || "";
  $("defaultAlbum").value = draft.album || "";
  $("defaultLocation").value = draft.location || "";
  $("visibility").value = draft.visibility || $("visibility").value;
  $("publishMode").value = draft.publish_mode || $("publishMode").value;
  const windows = scheduleWindowsFromEditor();
  if (draft.schedule_window && windows.includes(draft.schedule_window)) {
    $("scheduleWindow").value = draft.schedule_window;
  }
  if ($("schedulePreview")) $("schedulePreview").value = draft.schedule_preview || "";
  $("originalChk").checked = draft.original !== false;
  renderManualAlbumChips();
  renderXhsUiSettings();
  setCopyStyle(draft.style);
  for (const style of COPY_STYLE_KEYS) {
    const copy = draft.style_drafts?.[style];
    if (typeof copy?.title !== "string" || typeof copy.content !== "string") continue;
    state.styleCopies[style] = { ...copy, _edited: copy.edited === true };
  }
  state.generated = state.styleCopies[state.style] || null;
  if (!state.generated && draft.style_drafts) {
    // 当前编辑框可能仍显示已失效的生成稿。保留文字，但切回时不复用旧设置的结果。
    state.generated = { title: $("titleInput").value, content: $("contentInput").value };
  } else {
    // 旧版只有当前编辑框，没有类型记录，按手改稿保护。
    rememberEditedCopy();
  }
  updateCopyButtons();
  if ($("mentionsInput")) {
    $("mentionsInput").value = (Array.isArray(draft.mentions) ? draft.mentions : []).join("\n");
  }
  renderTopicTemplateTabs();
  syncPublishRadios();
  updateCoverPreview();
  updateChecklist();
  return true;
}

function escapeHtml(value) {
  return String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function imageUrl(path, refresh = false) {
  const version = refresh ? `&v=${Date.now()}` : "";
  return `/api/image?path=${encodeURIComponent(path)}${version}`;
}

function thumbUrl(path, refresh = false) {
  const version = refresh ? `&v=${Date.now()}` : "";
  return `/api/image/thumb?path=${encodeURIComponent(path)}${version}`;
}

function updateImageCount(count) {
  const badge = $("imageCountTotal");
  const overLimit = count > MAX_NOTE_IMAGES;
  badge.textContent = overLimit ? `共 ${count} 张（最多发布 ${MAX_NOTE_IMAGES} 张）` : `共 ${count} 张`;
  badge.title = overLimit ? `请从列表移除多余图片，发布上限为 ${MAX_NOTE_IMAGES} 张` : "";
  badge.classList.toggle("over-limit", overLimit);
}

function validatePublishImageCount(images) {
  if (images.length > MAX_NOTE_IMAGES) {
    throw new Error(`小红书图文最多发布 ${MAX_NOTE_IMAGES} 张，请从列表移除多余图片后再继续。`);
  }
}

const FOLDER_PREVIEW_ICON = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3.5 7a2 2 0 012-2h5l2 2H19a2 2 0 012 2v9a2 2 0 01-2 2H5.5a2 2 0 01-2-2V7z" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"/></svg>';
const EXHAUSTED_MATERIAL_MESSAGE = "这些素材都发过了。请先做二次编辑（P图 / 拼图 / 调色）再发新内容，否则平台会把重复素材判成低质量内容。";

function folderBaseName(path) {
  return String(path || "").replace(/\/+$/, "").split("/").pop() || String(path || "");
}

// 把"到底选了哪个文件夹"摊开显示：名称 + 完整路径，避免路径被输入框截断
function renderFolderPreview(id, { path = "", name = "", meta = "", root = "", empty = "尚未选择素材文件夹", hint = "" } = {}) {
  const el = $(id);
  if (!el) return;
  const full = String(path || "").trim();
  if (!full) {
    el.className = "folder-preview is-empty";
    el.innerHTML = `${FOLDER_PREVIEW_ICON}<div class="fp-main"><span class="fp-name">${escapeHtml(empty)}</span>${hint ? `<span class="fp-path">${escapeHtml(hint)}</span>` : ""}</div>`;
    return;
  }
  const rootPath = String(root || "").trim();
  const rootLine = rootPath && rootPath !== full ? `<span class="fp-path fp-root">素材根目录：${escapeHtml(rootPath)}</span>` : "";
  el.className = "folder-preview";
  el.innerHTML = `${FOLDER_PREVIEW_ICON}<div class="fp-main"><span class="fp-name">${escapeHtml(name || folderBaseName(full))}</span>${meta ? `<span class="fp-meta"> · ${escapeHtml(meta)}</span>` : ""}<span class="fp-path">${escapeHtml(full)}</span>${rootLine}</div>`;
}

function syncMaterialFolderPreview() {
  const current = state.current;
  if (!current?.path) {
    renderFolderPreview("materialFolderPreview", {
      hint: "点「选择素材文件夹」后，这里会显示文件夹名称和完整路径",
    });
    return;
  }
  const images = current.selected_images || current.images || [];
  renderFolderPreview("materialFolderPreview", {
    path: current.path,
    name: current.display_name || current.name || folderBaseName(current.path),
    meta: `${images.length} 张图片`,
    root: current.materialRoot || "",
  });
}

function folderOrderLabel() {
  return state.folderOrder === "latest" ? "优先最新未发布" : "按文件夹顺序";
}

function syncBatchFolderPreview() {
  renderFolderPreview("batchFolderPreview", {
    path: String($("batchFolderPath")?.value || state.batchRootPath || "").trim(),
    meta: `批量素材根目录 · ${folderOrderLabel()}`,
    empty: "尚未选择批量素材文件夹",
    hint: "点右侧「选择文件夹」后，这里会显示完整路径",
  });
}

function syncHostFolderPreview() {
  renderFolderPreview("hostFolderPreview", {
    path: String($("host_root_path")?.value || "").trim(),
    meta: `自动托管素材根目录 · ${$("host_selection")?.value === "latest" ? "最新素材优先" : "按文件夹和文件顺序"}`,
    empty: "尚未选择自动托管素材文件夹",
    hint: "点右侧「选择文件夹」后，这里会显示完整路径",
  });
}

function applyFolderOrder(value) {
  const mode = value === "latest" ? "latest" : "sequential";
  ["folderOrderSelect", "batchFolderOrder"].forEach((id) => {
    const el = $(id);
    if (el && el.value !== mode) el.value = mode;
  });
  state.folderOrder = mode;
  syncBatchFolderPreview();
}

async function changeFolderOrder(value) {
  const mode = value === "latest" ? "latest" : "sequential";
  if (mode !== state.folderOrder) state.candidates = [];
  applyFolderOrder(mode);
  try {
    await api("/api/config", { profile_dir: state.activeProfile, folder_order: mode });
    log(
      mode === "latest"
        ? "选材规则已改为「优先最新加入且没发过的」：每次从大文件夹里挑最近加入、还没发过的素材；全部发完后会提醒你先做二次编辑。"
        : "选材规则已改为「按文件夹顺序」：从最早的子文件夹开始，一个接一个往后发。"
    );
  } catch (error) {
    log(`选材规则保存失败：${error.message}`);
  }
}

function renderRecommendation(item, opts = {}) {
  item.materialMode ||= "folder";
  item.materialRoot ||= $("rootPath").value.trim();
  leaveQueuePreview();
  if (state.current && state.current.path !== item.path) $("notes").value = "";
  state.current = item;
  updateFixedTitlePreview();
  state.excluded = new Set();
  if (opts.attachToDraft) {
    // 拖入首张图片是在给现有草稿配图，保留各类型文案和表单。
    invalidateCopies({ keepCopies: true });
    $("contentCount").textContent = String($("contentInput").value.length);
  } else {
    invalidateCopies({ reset: true });
    clearCopyEditor();
    restorePublishMemory();
    $("modelName").value = item.model_name || "";
    $("shootingDate").value = item.shooting_date || "";
  }
  $("recommendation").className = "recommend-card collapsed";
  $("recommendation").innerHTML = `
    <button id="recommendToggle" class="rc-toggle" type="button">
      <strong>${escapeHtml(item.display_name || item.relative_path || item.name)}</strong>
      <span class="rc-more">素材详情
        <svg viewBox="0 0 24 24"><path d="M6 9l6 6 6-6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>
      </span>
    </button>
    <div class="rc-detail">
      <div class="path">${escapeHtml(item.path)}</div>
      <div class="meta-row">
        <span class="chip">${item.image_count} 张图片</span>
        <span class="chip">层级 ${escapeHtml((item.hierarchy || []).join(" / ") || "根目录")}</span>
        <span class="chip">${item.year || item.month ? `归档 ${escapeHtml([item.year, item.month].filter(Boolean).join("-"))}` : "未识别年月"}</span>
        <span class="chip">最新 ${escapeHtml(item.latest_mtime_label)}</span>
        <span class="chip">拍摄日期 ${escapeHtml(item.shooting_date || "未识别")}</span>
        <span class="chip">${escapeHtml(item.score_reason)}</span>
      </div>
    </div>
  `;
  $("recommendToggle").addEventListener("click", () => {
    const card = $("recommendation");
    card.classList.toggle("collapsed");
  });
  const selected = item.selected_images || item.images || [];
  state.collageSelection = [];
  updateImageCount(selected.filter((path) => !state.excluded.has(path)).length);
  syncMaterialFolderPreview();
  renderThumbStrip(selected);
  updateCoverPreview();
  updateChecklist();
  if (opts.prefetch !== false && (aiCopyEnabled() || fixedTemplateEnabled())) {
    generateCopy().catch(e => log(e.message));
  }
}

function setCopyStyle(style) {
  state.style = COPY_STYLE_KEYS.includes(style) ? style : "professional";
  document.querySelectorAll("[data-style]").forEach(button => {
    const selected = button.dataset.style === state.style;
    button.classList.toggle("selected", selected);
    button.setAttribute("aria-pressed", String(selected));
  });
}

// 编辑框始终属于已显示的类型。等待新类型时继续修改的旧稿也要保留。
function rememberEditedCopy() {
  const title = $("titleInput").value, content = $("contentInput").value;
  const original = state.generated;
  if (title === (original?.title || "") && content === (original?.content || "")) return;
  const draft = { title, content, engine: "手动编辑", _edited: true };
  state.styleCopies[state.style] = draft;
  state.generated = draft;
}

function updateCopyButtons() {
  document.querySelectorAll("[data-style]").forEach(button => {
    const style = button.dataset.style;
    const pending = !!state.styleLoading[style];
    const copy = state.styleCopies[style];
    button.classList.toggle("is-loading", pending);
    button.classList.toggle("is-ready", !pending && !!copy);
    button.setAttribute("aria-busy", String(pending));
    button.title = pending ? "正在生成" : copy?._edited ? "已保留手改稿" : copy ? "查看已生成的文案" : "选择此类型";
  });
  const generate = $("generateBtn"), polish = $("polishBtn");
  if (generate) {
    generate.disabled = !!state.copyTarget || !!state.queuePreview;
    generate.textContent = state.copyTarget ? "生成中…" : fixedTemplateEnabled() ? "套用模板" : "重新生成";
  }
  if (polish) {
    polish.disabled = !!state.copyTarget || !!state.polishTarget || !!state.queuePreview;
    polish.textContent = state.polishTarget ? "润色中…" : "更自然";
  }
}

function invalidateCopies({ reset = false, styles = null, keepCopies = false } = {}) {
  if (!reset) rememberEditedCopy();
  const affected = reset || !styles ? COPY_STYLE_KEYS : styles;
  if (reset || !styles) state.copyEpoch++;
  for (const style of affected) {
    state.styleEpoch[style] = (state.styleEpoch[style] || 0) + 1;
    if (reset || (!keepCopies && !state.styleCopies[style]?._edited)) delete state.styleCopies[style];
    delete state.styleLoading[style];
    if (state.copyTarget?.style === style) state.copyTarget = null;
    if (state.polishTarget?.style === style) state.polishTarget = null;
  }
  if (reset) state.generated = null;
  else scheduleDraftSave();
  updateCopyButtons();
  if (affected.includes(state.style) && $("aiCopyStatus")) $("aiCopyStatus").textContent = "";
}

function aiCopyEnabled() {
  const box = $("aiCopyChk");
  return box && typeof box.checked === "boolean" ? box.checked : state.aiCopy !== false;
}

function applyAiCopyMode(enabled, options = {}) {
  const on = Boolean(enabled);
  state.aiCopy = on;
  if (options.persist !== false) {
    state.aiCopyDefault = on;
    try { localStorage.setItem("xhs.aiCopy", on ? "1" : "0"); } catch (_) {}
  }
  const box = $("aiCopyChk");
  if (box) box.checked = on;
  $("copyCard")?.classList.toggle("ai-copy-off", !on);
  const vision = document.getElementById("xhsVision");
  if (vision) vision.hidden = !on;
  if ($("titleInput")) {
    $("titleInput").placeholder = on
      ? "填写标题会有更多赞（0-20字）"
      : "自己填写标题（0-20字）";
  }
  if ($("contentInput")) {
    $("contentInput").placeholder = on
      ? "推荐素材后只生成当前类型。切换类型可生成新文案，切回来可继续编辑。"
      : "自己填写正文，或用其他方式写好后粘贴进来…";
  }
  if (!on && $("aiCopyStatus")) $("aiCopyStatus").textContent = "";
  if (typeof CustomEvent === "function") {
    document.dispatchEvent(new CustomEvent("ai-copy-change", { detail: on }));
  }
}

function fixedTemplateEnabled() {
  return Boolean(state.fixedTemplate && state.fixedTemplate.enabled);
}

function fixedTemplateFields() {
  return {
    title_prefix: $("fixedTitlePrefix").value.trim(),
    content: $("fixedContent").value.trim(),
    tags: $("fixedTags").value.split(/[,，、\s#]+/).filter(Boolean),
  };
}

function fixedFolderName() {
  const raw = String(state.current?.name || "").trim();
  return raw.replace(/^(?:(?:20)?\d{2}[年._/-])?(?:0?[1-9]|1[0-2])[月._/-](?:0?[1-9]|[12]\d|3[01])(?!\d)[日号]?[-_\s]*/, "").trim() || "文件夹名";
}

function updateFixedTitlePreview() {
  const preview = $("fixedTitlePreview");
  if (!preview) return;
  const prefix = $("fixedTitlePrefix").value.trim() || "27届艺考生";
  preview.textContent = `${prefix} × ${fixedFolderName()}`.slice(0, 20);
}

function applyFixedTemplate(template) {
  const tpl = template || { enabled: false, title_prefix: "27届艺考生", content: "一路顺风", tags: [] };
  state.fixedTemplate = tpl;
  const on = Boolean(tpl.enabled);
  if ($("aiCopyChk")) $("aiCopyChk").disabled = on;
  if (on) applyAiCopyMode(false, { persist: false });
  if ($("fixedTemplateChk")) $("fixedTemplateChk").checked = on;
  if ($("fixedTitlePrefix")) $("fixedTitlePrefix").value = tpl.title_prefix || "";
  if ($("fixedContent")) $("fixedContent").value = tpl.content || "";
  if ($("fixedTags")) $("fixedTags").value = (tpl.tags || []).map((tag) => `#${tag}`).join(" ");
  if ($("fixedTemplatePanel")) $("fixedTemplatePanel").hidden = !on;
  $("copyCard")?.classList.toggle("fixed-template-on", on);
  if ($("generateBtn")) $("generateBtn").textContent = on ? "套用模板" : "重新生成";
  updateFixedTitlePreview();
}

async function saveFixedTemplate(patch = {}) {
  const isCurrent = accountGuard();
  const data = await api("/api/copy/fixed", { ...fixedTemplateFields(), ...patch });
  if (!isCurrent()) return null;
  state.config.fixed_template = data.fixed_template;
  applyFixedTemplate(data.fixed_template);
  invalidateCopies({ reset: true });
  if ($("fixedTemplateStatus")) $("fixedTemplateStatus").textContent = data.fixed_template.enabled ? "已保存，正在使用固定模板" : "已保存，已关闭固定模板";
  return data.fixed_template;
}


function renderThumbStrip(selected, forceReload = false) {
  updateImageCount(selected.filter(p => !state.excluded.has(p)).length);
  const cells = selected
    .map(
      (path, i) => `
      <div class="thumb-cell${state.excluded.has(path) ? " is-excluded" : ""}" data-path="${escapeHtml(path)}" draggable="true" title="拖动可调整顺序">
        <span class="thumb-index">${i + 1}</span>
        <div class="thumb-actions">
          <button class="mini-icon-btn" data-edit-one="${escapeHtml(path)}" title="用编辑软件打开这一张">
            <svg viewBox="0 0 24 24"><path d="M4 17l-1 4 4-1L20 7l-3-3L4 17z" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"/><path d="M14 6l3 3" stroke="currentColor" stroke-width="1.6"/></svg>
          </button>
          <button class="mini-icon-btn" data-remove="${escapeHtml(path)}" title="从列表移除这张">
            <svg viewBox="0 0 24 24"><path d="M5 7h14M10 7V5h4v2M7 7l1 13h8l1-13" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>
          </button>
        </div>
        <img src="${thumbUrl(path, forceReload)}" alt="" loading="lazy" decoding="async" data-preview="${escapeHtml(path)}" />
      </div>
    `,
    )
    .join("");
  $("thumbGrid").className = "thumb-strip";
  $("thumbGrid").innerHTML = cells || '<div class="image-drop-hint">也可以把不同文件夹里的图片逐张拖到这里</div>';
  bindThumbStripEvents();
}

let dragSrcPath = null;

// 从列表直接移除一张图：增量更新 DOM（只删那一格 + 重新编号），不整条重渲染、不闪白
function removeImageFromList(path) {
  const list = state.current?.selected_images;
  if (!list) return;
  const idx = list.indexOf(path);
  if (idx < 0) return;
  const wasFirst = idx === 0;
  list.splice(idx, 1);
  invalidateCopies();
  const cell = $("thumbGrid").querySelector(`.thumb-cell[data-path="${CSS.escape(path)}"]`);
  if (cell) cell.remove(); // 只移除这一格，其他图片元素原封不动
  $("thumbGrid").querySelectorAll(".thumb-cell").forEach((el, i) => {
    el.querySelector(".thumb-index").textContent = i + 1;
  });
  updateImageCount(list.filter((image) => !state.excluded.has(image)).length);
  updateCoverPreview(); // 删的是第一张时自动切到新的第一张
  updateChecklist();
  log(`已从列表移除 ${path.split("/").pop()}（原图保留在素材文件夹），剩余 ${list.length} 张。`);
}

function reorderImages(srcPath, targetPath) {
  const list = state.current.selected_images;
  const from = list.indexOf(srcPath);
  const to = list.indexOf(targetPath);
  if (from < 0 || to < 0 || from === to) return;
  list.splice(from, 1);
  list.splice(to, 0, srcPath);
  invalidateCopies();
  renderThumbStrip(list);
  updateCoverPreview();
  updateChecklist();
  log("图片顺序已调整，封面已更新为当前第一张。");
}

function bindThumbStripEvents() {
  $("thumbGrid").querySelectorAll("[data-preview]").forEach((img) => {
    img.addEventListener("click", () => openPreview(img.dataset.preview));
  });
  $("thumbGrid").querySelectorAll("[data-remove]").forEach((btn) => {
    btn.addEventListener("click", () => removeImageFromList(btn.dataset.remove));
  });
  $("thumbGrid").querySelectorAll("[data-edit-one]").forEach((btn) => {
    btn.addEventListener("click", () => openInEditor([btn.dataset.editOne]));
  });
  // 拖拽排序（同小红书逻辑：拖到目标位置松手即重排）
  // 注意：不设 effectAllowed（默认 all），否则与拼图区 dropEffect 不兼容会导致 drop 被浏览器禁止
  $("thumbGrid").querySelectorAll(".thumb-cell").forEach((cell) => {
    cell.addEventListener("dragstart", (e) => {
      dragSrcPath = cell.dataset.path;
      cell.classList.add("dragging");
      try { e.dataTransfer.setData("text/plain", dragSrcPath); } catch (err) {}
    });
    cell.addEventListener("dragend", () => {
      cell.classList.remove("dragging");
      document.querySelectorAll(".drop-before, .drop-after").forEach((el) => el.classList.remove("drop-before", "drop-after"));
    });
    cell.addEventListener("dragover", (e) => {
      e.preventDefault();
      const isFileDrop = Array.from(e.dataTransfer?.types || []).includes("Files");
      e.dataTransfer.dropEffect = isFileDrop ? "copy" : "move";
    });
    cell.addEventListener("drop", (e) => {
      if (Array.from(e.dataTransfer?.types || []).includes("Files")) return;
      e.preventDefault();
      e.stopPropagation();
      const src = dragSrcPath || e.dataTransfer.getData("text/plain");
      if (src && src !== cell.dataset.path) reorderImages(src, cell.dataset.path);
    });
  });
}

function bindMaterialDropZone() {
  const grid = $("thumbGrid");
  const hasFiles = (event) => Array.from(event.dataTransfer?.types || []).includes("Files");
  grid.addEventListener("dragover", (event) => {
    if (!hasFiles(event)) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = "copy";
    grid.classList.add("drop-active");
  });
  grid.addEventListener("dragleave", (event) => {
    if (!grid.contains(event.relatedTarget)) grid.classList.remove("drop-active");
  });
  grid.addEventListener("drop", (event) => {
    if (!hasFiles(event)) return;
    event.preventDefault();
    event.stopPropagation();
    grid.classList.remove("drop-active");
    importDroppedImages(Array.from(event.dataTransfer.files || [])).catch((error) => log(error.message));
  });
}

async function importDroppedImages(files) {
  const isCurrent = accountGuard();
  const accepted = files.filter((file) => /\.(jpe?g|png|webp|gif|heic|heif)$/i.test(file.name));
  const skipped = files.length - accepted.length;
  if (!accepted.length) {
    log("没有检测到可导入图片。请拖入 JPG、PNG、WebP、GIF 或 HEIC 图片；文件夹请使用“选择素材文件夹”。");
    return;
  }
  const imported = [];
  for (const file of accepted) {
    if (file.size > 100 * 1024 * 1024) {
      log(`已跳过 ${file.name}：单张图片不能超过 100MB。`);
      continue;
    }
    const response = await fetch("/api/material/import", {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream", "X-File-Name": encodeURIComponent(file.name) },
      body: file,
    });
    const data = await response.json();
    if (!isCurrent()) return;
    if (!response.ok || data.ok === false) throw new Error(data.error || `导入失败：${file.name}`);
    imported.push(data);
  }
  if (!imported.length) return;
  appendImportedImages(imported);
  const suffix = skipped ? `，另有 ${skipped} 个非图片文件已跳过` : "";
  log(`已导入 ${imported.length} 张图片副本，可继续拖入其他文件夹中的图片${suffix}。`);
}

function appendImportedImages(items) {
  const paths = items.map((item) => item.path);
  if (state.queuePreview) {
    leaveQueuePreview();
    resetEditorForm();
    resetMaterialSelection("已从队列快照退出，当前为新的混合素材草稿。");
  }
  if (!state.current) {
    const hasCopy = $("titleInput").value || $("contentInput").value || Object.keys(state.styleCopies).length;
    const images = paths;
    renderRecommendation({
      name: "手动导入图片",
      display_name: "手动导入图片",
      path: items[0].folder_path,
      model_name: "",
      shooting_date: "",
      image_count: images.length,
      latest_mtime_label: "",
      score_reason: "从 Finder 拖入",
      hierarchy: ["手动导入"],
      year: "",
      month: "",
      images,
      selected_images: images,
      materialMode: "mixed",
    }, { attachToDraft: true, prefetch: !hasCopy });
    return;
  }
  appendImportedPaths(paths);
  state.current.image_count = state.current.selected_images.length;
  state.excluded = new Set([...state.excluded].filter((path) => state.current.selected_images.includes(path)));
  invalidateCopies();
  renderThumbStrip(state.current.selected_images);
  const count = $("recommendation").querySelector(".meta-row .chip");
  if (count) count.textContent = `${state.current.image_count} 张图片`;
  updateCoverPreview();
  updateChecklist();
}

function appendImportedPaths(paths) {
  if (!state.current) return;
  state.current.materialMode = "mixed";
  state.current.selected_images ||= [];
  state.current.selected_images.push(...paths);
}

// ---------- 图片区操作 ----------

async function ensureCandidates(isCurrent = accountGuard()) {
  if (!state.candidates.length) {
    const data = await api("/api/scan", { root_path: $("rootPath").value.trim(), folder_order: state.folderOrder });
    if (!isCurrent()) return;
    state.candidates = data.items;
    $("candidateCount").textContent = `${data.items.length} 个可用文件夹`;
    if (data.exhausted) log(EXHAUSTED_MATERIAL_MESSAGE);
  }
}

async function changeGroup(expectedDraft = null) {
  const isCurrent = accountGuard();
  await saveConfig();
  if (!isCurrent()) return false;
  await ensureCandidates(isCurrent);
  if (!isCurrent()) return false;
  if (expectedDraft !== null && JSON.stringify(currentPayload()) !== expectedDraft) {
    log("编辑区已有新内容，已保留当前编辑。");
    return false;
  }
  if (state.current?.path) state.viewedGroups.add(state.current.path);
  const next = state.candidates.find((c) => !state.viewedGroups.has(c.path));
  if (!next) {
    log("所有素材组都看过了。可选择素材文件夹，或拖入单张图片。");
    return false;
  }
  renderRecommendation({ ...next, selected_images: next.images.slice(0, MAX_NOTE_IMAGES).sort() });
  state.viewedGroups.add(next.path);
  log(`已换组：${next.name}`);
  return true;
}

async function finishCurrentDraft(snapshot) {
  if (JSON.stringify(currentPayload()) !== snapshot) {
    log("任务已保存；编辑区内容已变化，保留当前编辑。");
    return;
  }
  leaveQueuePreview();
  if (state.current?.path) state.viewedGroups.add(state.current.path);
  resetEditorForm();
  resetMaterialSelection("本组已处理。可选择素材文件夹或拖入图片。");
  const emptyDraft = JSON.stringify(currentPayload());
  try {
    if (!await changeGroup(emptyDraft) && JSON.stringify(currentPayload()) === emptyDraft) log("本组已处理，当前没有更多素材组。");
  } catch (err) {
    log(`本组已处理，加载下一组失败：${err.message}`);
  }
}

function resetMaterialSelection(message) {
  state.current = null;
  updateFixedTitlePreview();
  state.excluded = new Set();
  invalidateCopies({ reset: true });
  renderThumbStrip([]);
  updateImageCount(0);
  $("recommendation").className = "empty recommend-empty";
  $("recommendation").textContent = message;
  syncMaterialFolderPreview();
  updateCoverPreview(null);
  updateChecklist();
}

function clearImages() {
  if (!window.confirm("确定清空全部图片吗？\n原图文件保留，仅清空本次编辑区。")) return;
  resetMaterialSelection("已清空。点「换一组」自动推荐，或选择素材文件夹。 ");
}

function refreshThumbs(showLog = false) {
  if (!state.current) return;
  renderThumbStrip(state.current.selected_images || [], true);
  updateCoverPreview();
  if (showLog) log("缩略图已刷新，已加载磁盘最新内容。");
}

async function openInEditor(paths) {
  if (!paths.length) { log("没有可编辑的图片。"); return; }
  // 未设置编辑软件时，先强制引导选择，取消则中止
  if (!state.editorAppPath) {
    log("首次使用，请先选择编辑图片的软件（如 Photoshop）。");
    const chosen = await pickEditorPath(true);
    if (!chosen) { log("未选择编辑软件，已取消。"); return; }
  }
  try {
    await api("/api/open-editor", { paths, app_path: state.editorAppPath });
    log(`已打开 ${paths.length} 张图片，在软件里保存后（直接替换原图），点刷新按钮查看。`);
  } catch (e) {
    log(e.message);
  }
}

async function pickEditorPath(silent = false) {
  try {
    const data = await api("/api/choose-app", {});
    state.editorAppPath = data.path || "";
    updateEditorPathUI();
    if (!silent && state.editorAppPath) log(`编辑软件：${state.editorAppPath}`);
    return !!state.editorAppPath;
  } catch (e) {
    if (!silent) log(e.message);
    return false;
  }
}

function updateEditorPathUI() {
  const name = state.editorAppPath ? state.editorAppPath.replace(/\/+$/, "").split("/").pop() : "";
  const nameEl = $("editorPathName");
  if (nameEl) nameEl.textContent = state.editorAppPath ? name : "未设置，点击选择";
  $("editorAppPath").value = state.editorAppPath;
  $("editorPathBtn").title = state.editorAppPath || "点击选择编辑软件";
  $("editorPathBtn").classList.toggle("is-set", !!state.editorAppPath);
}

async function chooseMaterialFolder() {
  const isCurrent = accountGuard();
  const chosen = await api("/api/choose-folder", {});
  if (!isCurrent() || !chosen.path) return;
  $("rootPath").value = chosen.path;
  await saveConfig();
  if (!isCurrent()) return;
  const data = await api("/api/scan", { root_path: chosen.path, folder_order: state.folderOrder });
  if (!isCurrent()) return;
  state.candidates = data.items;
  state.viewedGroups.clear();
  $("candidateCount").textContent = `${data.items.length} 个可用文件夹`;
  if (!data.items.length) {
    if (data.exhausted) {
      resetMaterialSelection(EXHAUSTED_MATERIAL_MESSAGE);
      log(EXHAUSTED_MATERIAL_MESSAGE);
      return;
    }
    resetMaterialSelection("所选文件夹及其子文件夹中没有找到可用图片。");
    // 没找到图也要留住路径，才能确认选的是不是那个文件夹
    renderFolderPreview("materialFolderPreview", { path: chosen.path, meta: "0 张可用图片" });
    log("递归扫描完成：所选文件夹及其子文件夹中没有找到可用图片。");
    return;
  }
  const first = data.items[0];
  renderRecommendation({ ...first, selected_images: first.images.slice(0, MAX_NOTE_IMAGES).sort() });
  state.viewedGroups.add(first.path);
  log(`已选择素材目录并递归扫描：找到 ${data.items.length} 个图片文件夹。当前加载 ${first.name}。`);
}

// ---------- 右侧封面预览 ----------

function updateCoverPreview(path = null) {
  const img = $("coverPreviewImg");
  const ph = $("previewPlaceholder");
  // 拼图/水印/LOGO 模式下大预览区归各编辑器，封面图不抢占（否则刷新时布局错乱）
  if (activeRightTab !== "cover") {
    img.style.display = "none";
    ph.style.display = "none";
    updateFxPreview();
    return;
  }
  const cover = path || firstUsableImage();
  if (cover) {
    img.onload = () => applyExplicitSize(img, 600); // 显示比例=原图比例
    const draft = state.coverDraft;
    const src = !path && draft?.group === state.current?.path && draft.source === cover ? draft.src : fxQueryParams(cover);
    if (img.getAttribute("src") !== src) img.src = src;
    img.style.display = "";
    ph.style.display = "none";
  } else {
    img.removeAttribute("src");
    img.style.display = "none";
    ph.style.display = "";
  }
}

// ---------- 任务队列 ----------

function queueDisplayItems() {
  return state.publishScope === "batch"
    ? state.queue.filter((q) => q.status === "draft")
    : state.queue;
}

function queueDisplayPosition(id) {
  return queueDisplayItems().findIndex((q) => String(q.id) === String(id));
}

function renderBatchQueueStrip() {
  const strip = $("batchQueueStrip");
  if (!strip) return;
  const drafts = state.queue.filter((q) => q.status === "draft");
  if (!drafts.length) {
    strip.innerHTML = '<span class="muted">尚未生成队列</span>';
  } else {
    strip.innerHTML = drafts.map((q, index) => {
      const active = state.queuePreview && String(state.queuePreview.id) === String(q.id);
      return `<span class="queue-num ${q.payload?.reviewed ? "confirmed" : "pending"}${active ? " is-current" : ""}" data-batch-qid="${escapeHtml(q.id)}" title="跳到第 ${index + 1} 条">${index + 1}</span>`;
    }).join("");
    strip.querySelectorAll("[data-batch-qid]").forEach((el) => {
      el.addEventListener("click", () => {
        const index = state.queue.findIndex((q) => String(q.id) === String(el.dataset.batchQid));
        if (index >= 0) loadQueueItem(index);
      });
    });
  }
  const currentIndex = drafts.findIndex((q) => state.queuePreview && String(q.id) === String(state.queuePreview.id));
  const pending = drafts.filter((q) => !q.payload?.reviewed).length;
  if ($("batchQueuePosition")) {
    $("batchQueuePosition").textContent = drafts.length
      ? (currentIndex >= 0
        ? `当前第 ${currentIndex + 1} / 共 ${drafts.length} 条 · 待确认 ${pending} 条`
        : `共 ${drafts.length} 条 · 待确认 ${pending} 条`)
      : "";
  }
}

function renderQueue() {
  const list = $("queueList");
  const statusClass = (item) => {
    if (item.history_status === "published") return "done";
    if (item.history_status === "rejected") return "failed";
    if (["reviewing", "scheduled"].includes(item.history_status)) return "running";
    if (item.status === "draft") return item.payload?.reviewed ? "confirmed" : "pending";
    return ({ submitted: "done", submitting: "running", reviewed_page: "running", unknown: "unknown", failed: "failed" }[item.status] || "ready");
  };
  const statusText = (item) => {
    const archive = String(item.archive_result || "");
    if (item.history_status === "published") {
      if (archive.startsWith("未自动归档")) return `管理页已确认发布 · ${archive}`;
      if (archive.startsWith("已归档：") || archive.startsWith("已标记已发布：")) return "管理页已确认发布 · 素材文件夹已标注已发布";
      return "管理页已确认发布";
    }
    if (item.history_status === "rejected") return "管理页确认未通过";
    if (item.history_status === "reviewing") return "管理页确认审核中，素材未标注";
    if (item.history_status === "scheduled") return "定时待发布，最终结果待核实，素材未标注";
    return ({ submitted: "平台已接收，待管理页核验", submitting: "提交中", reviewed_page: "页面已填入", unknown: "状态不明", failed: "失败", draft: item.payload?.reviewed ? "已确认，待按队列发布" : "待审核，点编号查看", paused: "已暂停", cancelled: "已取消" }[item.status] || "待提交");
  };
  const displayQueue = state.queue.map((q, index) => ({ q, index }));
  list.innerHTML = displayQueue.length
    ? displayQueue
        .map(
          ({ q, index }, displayIndex) => {
            const result = statusText(q);
            const title = [result, q.archive_result && !result.includes(q.archive_result) ? q.archive_result : ""].filter(Boolean).join(" · ");
            const active = state.queuePreview && String(state.queuePreview.id) === String(q.id);
            return `<span class="queue-num ${statusClass(q)}${active ? " is-current" : ""}" data-qidx="${index}" title="点击跳到第 ${displayIndex + 1} 条（${escapeHtml(title)}）">${displayIndex + 1}</span>`;
          },
        )
        .join("")
    : `<span class="queue-num current">${state.publishScope === "batch" ? "暂无" : "1"}</span>`;
  list.querySelectorAll("[data-qidx]").forEach((el) => {
    el.addEventListener("click", () => loadQueueItem(Number(el.dataset.qidx)));
  });
  const currentDisplayIndex = displayQueue.findIndex(({ q }) => state.queuePreview && String(q.id) === String(state.queuePreview.id));
  if ($("queuePositionLabel")) {
    $("queuePositionLabel").textContent = currentDisplayIndex >= 0
      ? `第 ${currentDisplayIndex + 1} / 共 ${displayQueue.length} 条`
      : (displayQueue.length ? `共 ${displayQueue.length} 条` : "");
  }
  const activeEl = list.querySelector?.(".queue-num.is-current");
  if (activeEl?.scrollIntoView) activeEl.scrollIntoView({ block: "nearest", inline: "nearest" });
  const pending = state.queue.filter((q) => q.status === "queued").length;
  $("readyCount").textContent = pending;
  $("startQueueBtn").style.display = pending && !state.queueEnabled ? "" : "none";
  $("pauseQueueBtn").style.display = state.queueEnabled ? "" : "none";
  $("startQueueBtn").disabled = state.queueEnabled;
  $("clearCurrentQueueBtn").disabled = !state.queuePreview;
  const planItem = currentPlanItem();
  $("planConfirmCurrentBtn").disabled = !planItem;
  $("planConfirmCurrentBtn").textContent = planItem?.payload?.reviewed ? "已确认，下一条" : "确认本条，下一条";
  renderBatchQueueStrip();
  updatePlanBar();
  updatePublishButtonLabel();
}

function updateQueuePreviewControls() {
  const previewing = !!state.queuePreview;
  $("clearCurrentQueueBtn").disabled = !previewing;
  for (const id of ["prefillPublishBtn", "publishBtn"]) {
    const button = $(id);
    const blockedByPending = !!state.manualPublishes.get(state.activeProfile);
    button.disabled = previewing || blockedByPending;
    button.title = previewing
      ? (state.publishScope === "batch"
        ? "请用「确认本条，下一条」逐条确认；全部确认后点「开始按队列发布」"
        : "这是队列任务快照，不可从回看页面重复提交；选择新素材后可继续发布。")
      : blockedByPending ? "当前账号还有待确认的发布页面，请先确认或放弃该记录。" : "";
  }
  const publishPage = $("pagePublish");
  const escapeActions = new Set([
    "changeGroupBtn", "recommendBtn", "chooseMaterialFolderBtn", "nextQueueBtn",
    "clearCurrentQueueBtn", "clearAllQueueBtn",
    "pauseQueueBtn", "startQueueBtn", "collapseImagesBtn",
    "mediaTabImage", "mediaTabVideo", "publishScopeSingle", "publishScopeBatch",
  ]);
  const controls = [
    ...(publishPage?.querySelectorAll("input, textarea, select, button") || []),
    $("planTotal"),
    $("dailyLimit"),
  ].filter(Boolean);
  const draftEditing = previewing && !!currentPlanItem();
  const planActions = new Set(["planConfirmCurrentBtn", "planConfirmAllBtn", "planRunBtn"]);
  for (const control of controls) {
    if (escapeActions.has(control.id)) continue;
    const allowEdit = draftEditing && control.tagName !== "BUTTON";
    if (previewing && !allowEdit && !planActions.has(control.id)) {
      if (!queuePreviewDisabledControls.has(control)) queuePreviewDisabledControls.set(control, control.disabled);
      control.disabled = true;
    } else if (queuePreviewDisabledControls.has(control)) {
      control.disabled = queuePreviewDisabledControls.get(control);
      queuePreviewDisabledControls.delete(control);
    }
  }
  updateCopyButtons();
}

const queuePreviewDisabledControls = new WeakMap();

function captureQueuePreviewPreferences() {
  return {
    planTotal: $("planTotal").value,
    dailyLimit: $("dailyLimit").value,
    album: $("defaultAlbum").value,
    location: $("defaultLocation").value,
    visibility: $("visibility").value,
    publishMode: $("publishMode").value,
    scheduleWindow: $("scheduleWindow").value,
    schedulePreview: $("schedulePreview").value,
    tags: $("tagsInput").value,
    localTemplate: state.selectedLocalTemplate,
    original: $("originalChk").checked,
    mentions: $("mentionsInput").value,
  };
}

function restoreQueuePreviewPayloadPreferences() {
  const payload = state.queuePreview?.payload || {};
  $("visibility").value = payload.visibility || "公开可见";
  $("publishMode").value = payload.publish_mode || (payload.schedule_time ? "scheduled" : "immediate");
  $("scheduleWindow").value = payload.schedule_window || "";
  $("schedulePreview").value = (state.queuePreview?.scheduleTime || payload.schedule_time || "").replace("T", " ");
  $("originalChk").checked = payload.original !== false;
  syncPublishRadios();
}

function leaveQueuePreview() {
  if (!state.queuePreview) return;
  const previous = state.queuePreview.preferences || {};
  state.queuePreview = null;
  $("planTotal").value = previous.planTotal ?? $("planTotal").value;
  $("dailyLimit").value = previous.dailyLimit ?? state.config.daily_limit ?? $("dailyLimit").value;
  $("defaultAlbum").value = previous.album ?? state.config.default_album ?? "";
  $("defaultLocation").value = previous.location ?? state.config.default_location ?? "";
  $("visibility").value = previous.visibility ?? state.config.visibility ?? "公开可见";
  $("publishMode").value = previous.publishMode ?? state.config.publish_mode ?? "scheduled";
  const defaultWindow = state.config.default_schedule_window || (state.config.schedule_windows || [])[0] || "";
  $("scheduleWindow").value = previous.scheduleWindow || defaultWindow;
  $("schedulePreview").value = previous.schedulePreview ?? "";
  $("originalChk").checked = previous.original ?? (state.config.original_enabled !== false);
  $("mentionsInput").value = previous.mentions ?? "";
  syncPublishRadios();
  state.selectedLocalTemplate = previous.localTemplate || "";
  $("tagsInput").value = previous.tags || "";
  $("tagPreview").innerHTML = tagsFromInput()
    .map((tag) => `<span class="tag-chip">#${escapeHtml(tag)}</span>`).join("");
  renderTopicTemplateTabs();
  renderManualAlbumChips();
  renderXhsUiSettings();
  applyAiCopyMode(state.aiCopyDefault, { persist: false });
  applyFixedTemplate(state.config.fixed_template);
  if ($("aiCopyStatus")) $("aiCopyStatus").textContent = "";
  updateQueuePreviewControls();
  renderQueue();
}

async function loadQueue(expectedProfile = state.activeProfile) {
  const origin = expectedProfile || state.activeProfile;
  const requestId = ++state.queueLoadId;
  const data = await api(`/api/queue?profile_dir=${encodeURIComponent(origin)}`);
  if (requestId !== state.queueLoadId || origin !== state.activeProfile) return;
  state.queue = Array.isArray(data.items) ? data.items : [];
  state.queueEnabled = !!data.enabled;
  renderQueue();
  const pendingDrafts = state.queue.filter((q) => q.status === "draft" && !q.payload?.reviewed).length;
  if (pendingDrafts && state.publishScope !== "batch") {
    log(`还有 ${pendingDrafts} 条队列未确认，切换到「批量发布」可继续处理。`);
  }
}

// 队列串行执行：逐条填表 → 拟人停留 → 软件模拟人工点击「定时发布」→ 随机间隔 → 下一条
async function runQueue() {
  const profile = state.activeProfile;
  const pending = state.queue.filter((q) => q.status === "queued");
  if (!pending.length) {
    log("队列里没有待执行的任务。");
    return;
  }
  try {
    await api("/api/queue/start", { profile_dir: profile });
    if (profile !== state.activeProfile) return;
    state.queueEnabled = true;
    renderQueue();
    log(`已启动「${profile}」的后台提交：${pending.length} 条任务。即使刷新页面，队列仍保存在 SQLite 中。遇到登录、网络或页面异常会自动暂停。`);
    await loadQueue(profile);
  } catch (e) {
    log(`启动队列失败：${e.message}`);
    throw e;
  }
}

async function pauseQueue() {
  const profile = state.activeProfile;
  await api("/api/queue/pause", { profile_dir: profile });
  if (profile !== state.activeProfile) return;
  state.queueEnabled = false;
  renderQueue();
  log("后台队列已暂停，已提交任务不会撤回；待提交任务保留在数据库中。 ");
}

async function clearCurrentQueue() {
  const preview = state.queuePreview;
  if (!preview) {
    log("请先点队列编号回看要清除的那一条任务。");
    return;
  }
  const index = state.queue.findIndex((item) => String(item.id) === String(preview.id));
  if (state.queue[index]?.status === "unknown") return log("请先核对这条任务的官方结果，再清除记录。");
  const label = index >= 0 ? `第 ${index + 1} 条` : "当前回看的";
  if (!confirm(`确定清除${label}任务？只删除队列记录，不影响已发布到平台的笔记。`)) return;
  const profile = state.activeProfile;
  const data = await api("/api/queue/clear", { profile_dir: profile, scope: "current", job_id: preview.id });
  if (profile !== state.activeProfile) return;
  state.queue = Array.isArray(data.items) ? data.items : [];
  state.queueEnabled = !!data.enabled;
  leaveQueuePreview();
  renderQueue();
  log(`已清除 ${data.cleared || 0} 条队列任务${data.unknown_cleared ? `（其中 ${data.unknown_cleared} 条结果不明，请到小红书创作中心核对）` : ""}。`);
  await loadQueue(profile);
}

async function clearAllQueue() {
  const profile = state.activeProfile;
  const total = state.queue.length;
  if (!total) {
    log("当前账号的队列已经是空的。");
    return;
  }
  const count = (status) => state.queue.filter((item) => item.status === status).length;
  const summary = [
    ["待提交", count("queued")],
    ["待审核", count("draft")],
    ["已暂停", count("paused")],
    ["结果不明", count("unknown")],
  ].filter(([, value]) => value).map(([label, value]) => `${label} ${value}`).join("、");
  const unknown = count("unknown");
  if (unknown) return log(`有 ${unknown} 条结果不明，未清除任务。请先逐条核对官方结果。`);
  if (!confirm(`确定清除「${profile}」的全部 ${total} 条队列任务${summary ? `（${summary}）` : ""}？\n不会暂停自动发布计划，计划可能在下一次扫描时重新生成任务。`)) return;
  const data = await api("/api/queue/clear", { profile_dir: profile, scope: "all" });
  if (profile !== state.activeProfile) return;
  state.queue = Array.isArray(data.items) ? data.items : [];
  state.queueEnabled = !!data.enabled;
  if (state.queuePreview) leaveQueuePreview();
  renderQueue();
  log(`已清除 ${data.cleared || 0} 条队列任务${data.unknown_cleared ? `（其中 ${data.unknown_cleared} 条结果不明，请到小红书创作中心核对）` : ""}。`);
  await loadQueue(profile);
}

async function handleDirectSubmit(data, snapshot, options = {}) {
  const profile = state.activeProfile;
  const scheduleLabel = data.schedule_time ? data.schedule_time.replace("T", " ") : "";
  const warnings = data.warnings?.length ? `\n提醒：${data.warnings.join("；")}` : "";
  if (data.submitted) {
    setManualPending(profile, null);
    await refreshHistory().catch((error) => log(`已提交，但刷新记录失败：${error.message}`));
    log(`${options.successLabel || "已填入发布页并提交"}${scheduleLabel ? `，发布时间 ${scheduleLabel}` : ""}，历史记录 #${data.history_id}。${warnings}`);
    await finishCurrentDraft(snapshot);
    return;
  }
  setManualPending(profile, {
    history_id: data.history_id,
    title: options.title || "",
    created_at: new Date().toLocaleString(),
    snapshot,
  });
  await refreshHistory().catch((error) => log(`已填入，但刷新记录失败：${error.message}`));
  showPublishVerifyDialog(data.message, warnings);
}

// 把"到底哪里不一样"直接弹给用户，而不是只写一行日志
function showPublishVerifyDialog(message, warnings = "") {
  const text = `${message || "平台没有返回发布确认"}${warnings}`;
  const dialog = $("publishVerifyDialog");
  if (!dialog) {
    log(`已填入小红书发布页，但自动提交未确认：${text}`);
    return;
  }
  const box = $("publishVerifyIssues");
  if (box) box.textContent = text;
  if (!dialog.open) dialog.showModal();
  log(`已填入小红书发布页，但自动提交被拦下：${message || "平台未返回发布确认"}`);
}

async function publishScheduled(skipConfirm = false) {
  if (state.queuePreview) throw new Error("这是队列任务快照，不能从回看页面重复提交；请选择新素材后再发布。");
  if (state.manualPublishes.get(state.activeProfile)) {
    throw new Error("当前账号还有待确认的发布页面，请先确认已发布或放弃该记录，避免覆盖。");
  }
  $("publishMode").value = "scheduled";
  syncPublishRadios();
  await savePublishPreferences({publish_mode: "scheduled"});
  if (!$("scheduleWindow").value) throw new Error("请先选择发布时间段");
  if (!$("schedulePreview").value) await previewSchedule();
  const payload = currentPayload();
  validatePublishImageCount(payload.images);
  if (!payload.images.length) throw new Error("没有可发布图片");
  if (!payload.title || !payload.content) throw new Error("请先生成或填写标题、正文");
  if (!payload.schedule_time) throw new Error("没有可用的定时发布时间，请重新选择时间段");
  const timeLabel = payload.schedule_time.replace("T", " ");
  if (!skipConfirm && !confirm(`定时发布到当前账号？\n${payload.title}\n${payload.images.length} 张图片 · ${payload.visibility}\n发布时间 ${timeLabel}\n\n点击后软件会填入发布页并提交，由小红书到点发布。`)) return;
  if (JSON.stringify(currentPayload()) !== JSON.stringify(payload)) {
    throw new Error("确认期间发布内容或账号发生变化，请重新点击定时发布。");
  }
  const snapshot = JSON.stringify(payload);
  log(`正在填入发布页并提交定时发布（${timeLabel}），请不要操作浏览器窗口...`);
  const data = await api("/api/xhs/submit-publish", payload);
  await handleDirectSubmit(data, snapshot, {
    successLabel: "已填入发布页并提交定时发布",
    title: payload.title,
  });
}

function clearCopyEditor() {
  state.generated = null;
  $("titleInput").value = "";
  $("contentInput").value = "";
  $("contentCount").textContent = "0";
  $("copyEngine").textContent = "等待生成";
}

function resetEditorForm() {
  clearCopyEditor();
  ["modelName", "notes", "shootingDate"].forEach((id) => ($(id).value = ""));
  $("schedulePreview").value = "";
  state.scheduleSuggestion = "";
  state.collageSelection = [];
  state.selectedLocalTemplate = "";
  restorePublishMemory();
}

function loadQueueItem(idx) {
  const q = state.queue[idx];
  if (!q) return;
  if (state.queuePreview) leaveQueuePreview();
  state.queuePreview = {
    id: q.id || idx,
    preferences: captureQueuePreviewPreferences(),
    payload: q.payload || {},
    scheduleTime: q.schedule_time || q.payload?.schedule_time || "",
  };
  const p = state.queuePreview.payload;
  showView("publish");
  const images = p.source_images || p.images || [];
  state.current = {
    path: p.folder_path,
    name: p.folder_name,
    selected_images: images,
    materialRoot: p.material_root || "",
    materialMode: p.material_mode || "mixed",
  };
  state.excluded = new Set();
  syncMaterialFolderPreview();
  invalidateCopies({ reset: true });
  setCopyStyle(p.style || p.copy_style);
  renderThumbStrip(images);
  $("titleInput").value = p.title || "";
  $("contentInput").value = p.content || "";
  $("contentCount").textContent = (p.content || "").length;
  $("copyEngine").textContent = p.copy_engine || "队列文案";
  $("notes").value = p.notes || "";
  rememberEditedCopy();
  $("tagsInput").value = (p.tags || []).map((t) => `#${t}`).join(" ");
  $("modelName").value = p.model_name || "";
  $("shootingDate").value = p.shooting_date || "";
  $("defaultAlbum").value = p.album || "";
  $("defaultLocation").value = p.location || "";
  $("originalChk").checked = p.original !== false;
  $("visibility").value = p.visibility || "公开可见";
  $("publishMode").value = p.publish_mode || (q.schedule_time ? "scheduled" : "immediate");
  syncPublishRadios();
  renderManualAlbumChips();
  renderXhsUiSettings();
  state.selectedLocalTemplate = p.local_topic_template || "";
  renderTopicTemplateTabs();
  $("mentionsInput").value = (p.mentions || []).join("\n");
  $("schedulePreview").value = (q.schedule_time || "").replace("T", " ");
  state.scheduleSuggestion = "";
  updateCoverPreview();
  const aiOn = p.ai_copy !== undefined ? Boolean(p.ai_copy) : p.copy_engine !== "manual";
  applyAiCopyMode(aiOn, { persist: false });
  if ($("aiCopyStatus")) $("aiCopyStatus").textContent = "";
  updateChecklist();
  updateQueuePreviewControls();
  renderQueue();
  const position = queueDisplayPosition(q.id);
  log(`已载入队列第 ${position >= 0 ? position + 1 : idx + 1} 条（${q.history_status || q.status}）。确认标题、正文和封面后，点「确认本条，下一条」继续。`);
}

function currentTextProvider() {
  return $("textProvider")?.value || state.config.text_provider || "deepseek";
}

function currentTextModel() {
  return currentTextProvider() === "pptoken"
    ? $("pptokenModel")?.value.trim()
    : $("deepseekModel")?.value;
}

function currentTextModelLabel() {
  const platform = currentTextProvider() === "pptoken" ? "PPToken" : "DeepSeek";
  return `${platform} · ${currentTextModel() || "未设置模型"}`;
}

function profileModelLabel(profile = {}) {
  const provider = profile.ai_provider_label || ({deepseek:"DeepSeek", pptoken:"PPToken"}[profile.ai_provider] || "");
  const model = String(profile.ai_model || "").trim();
  if (!provider && !model) return "模型未记录";
  return `${provider || "AI"} · ${model || "模型未记录"}`;
}

function formatCopyEngine(copy = {}) {
  const engine = String(copy.engine || "");
  if (engine === "fixed-template") return "固定模板";
  if (engine === "local-template" || (!copy.ai_used && !copy.provider_label && !copy.model)) return engine === "local-template" ? "本地模板" : engine || "本地模板";
  if (copy.provider_label || copy.model) {
    return `${copy.provider_label || "AI"} · ${copy.model || "未设置模型"}`;
  }
  if (engine) {
    if (engine.includes(" · ")) return engine;
    if (engine.includes(":")) {
      const [provider, ...modelParts] = engine.split(":");
      const label = provider.toLowerCase() === "deepseek" ? "DeepSeek" : provider.toLowerCase() === "pptoken" ? "PPToken" : provider;
      return `${label} · ${modelParts.join(":") || "未设置模型"}`;
    }
    return engine;
  }
  return currentTextModelLabel();
}

function updateTextProviderUI() {
  const pptoken = currentTextProvider() === "pptoken";
  $("pptokenSettings").hidden = !pptoken;
  $("deepseekSettings").hidden = pptoken;
  $("modelStatus").textContent = `共享默认模型（账号可在「AI 文案」单独指定文案模型）：${currentTextModelLabel()}`;
}

function renderManualAlbumChips() {
  const wrap = $("manualAlbumChips");
  if (!wrap) return;
  const current = $("defaultAlbum").value.trim();
  const names = [...new Set((state.manualAlbums || []).map((name) => String(name || "").trim()).filter(Boolean))];
  wrap.innerHTML = names.map((name) => `
    <span class="album-chip${name === current ? " selected" : ""}">
      <button type="button" class="album-chip-name" data-album="${escapeHtml(name)}">${escapeHtml(name)}</button>
      <button type="button" class="album-chip-del" data-remove-album="${escapeHtml(name)}" title="从常用合集移除">×</button>
    </span>`).join("");
  wrap.querySelectorAll("[data-album]").forEach((button) => {
    button.addEventListener("click", () => {
      $("defaultAlbum").value = button.dataset.album;
      setCollectionEdit(false);
      $("xhsCollectionPanel").hidden = true;
      $("xhsCollectionBtn").setAttribute("aria-expanded", "false");
      renderManualAlbumChips();
      renderXhsUiSettings();
      savePublishPreferences({ album: button.dataset.album })
        .catch((error) => log(`保存合集失败：${error.message}`));
    });
  });
  wrap.querySelectorAll("[data-remove-album]").forEach((button) => {
    button.addEventListener("click", () => {
      removeManualAlbum(button.dataset.removeAlbum).catch((error) => log(error.message));
    });
  });
}

async function persistManualAlbums(names) {
  const profile = state.activeProfile;
  await api("/api/config", { profile_dir: profile, manual_albums: names });
  if (profile !== state.activeProfile) return;
  state.manualAlbums = names;
  state.config.manual_albums = names;
  renderManualAlbumChips();
}

async function addManualAlbum() {
  const name = $("defaultAlbum").value.trim();
  if (!name) throw new Error("请先在合集输入框填写小红书上的合集名称。");
  if (name.length > 100) throw new Error("合集名称不能超过 100 字。");
  const names = [...new Set([...(state.manualAlbums || []), name])].slice(0, 50);
  await persistManualAlbums(names);
  await savePublishPreferences({ album: name });
  log(`已保存常用合集「${name}」。发布时会按这个名称在小红书合集列表里匹配。`);
}

async function removeManualAlbum(name) {
  const names = (state.manualAlbums || []).filter((item) => item !== name);
  await persistManualAlbums(names);
  log(`已从常用合集移除「${name}」。`);
}

function setCollectionEdit(open) {
  const edit = $("xhsCollectionEdit");
  if (!edit) return;
  edit.hidden = !open;
  $("xhsCollectionBtn").setAttribute("aria-expanded", "false");
  if (open) {
    $("xhsCollectionPanel").hidden = true;
    requestAnimationFrame(() => {
      $("defaultAlbum").focus();
      $("defaultAlbum").select();
    });
  }
}

async function syncAccountAlbums() {
  const button = $("syncAlbumsBtn");
  const profile = state.activeProfile;
  button.disabled = true;
  button.textContent = "同步中…";
  try {
    const data = await api("/api/publishing/resources/sync", { profile_dir: profile });
    if (profile !== state.activeProfile) return;
    renderPublishingResources(data.resources || {});
    const count = resourceNames(data.resources?.albums || []).length;
    const errors = (Array.isArray(data.resources?.errors) ? data.resources.errors : []).filter(Boolean);
    log(errors.length
      ? `账号合集同步完成，共 ${count} 个；${errors.join("；")}`
      : `已同步账号合集：${count} 个。`);
  } catch (error) {
    log(`同步账号合集失败：${error.message}`);
    throw error;
  } finally {
    button.disabled = false;
    button.textContent = "同步账号合集";
  }
}

function renderPublishingResources(resources = state.publishingResources) {
  state.publishingResources = resources && typeof resources === "object" ? resources : {};
  renderTopicTemplateTabs();
  const albums = [...new Set(resourceNames(state.publishingResources.albums || []))];
  $("accountAlbumOptions").innerHTML = albums
    .map((name) => `<option value="${escapeHtml(name)}"></option>`)
    .join("");
  renderManualAlbumChips();
  const statusEl = $("resourcesStatus");
  if (!statusEl) return;
  const errors = (state.publishingResources.errors || []).filter(Boolean);
  const status = state.publishingResources.status && typeof state.publishingResources.status === "object"
    ? state.publishingResources.status : {};
  const templateStatus = status.templates && typeof status.templates === "object" ? status.templates : null;
  const albumStatus = status.albums && typeof status.albums === "object" ? status.albums : null;
  if (!state.publishingResources.checked_at && !state.publishingResources.synced_at) {
    statusEl.textContent = "尚未同步平台资源；本地模板可直接使用。";
    return;
  }
  const checked = state.publishingResources.checked_at || state.publishingResources.synced_at;
  const freshness = (label, key, entry) => {
    const syncedAt = state.publishingResources[`${key}_synced_at`];
    if (entry?.ok === true && syncedAt && syncedAt === checked) return `${label}本次读取成功`;
    if (syncedAt) return `${label}缓存，上次成功 ${syncedAt}`;
    return entry?.ok === true ? `${label}读取成功（未记录更新时间）` : `${label}无成功缓存`;
  };
  const summary = `最近检查 ${checked} · 模板 ${resourceNames(state.publishingResources.templates || []).length} 个（${freshness("模板", "templates", templateStatus)}） · 合集 ${albums.length} 个（${freshness("合集", "albums", albumStatus)}）`;
  const messages = [...new Set([
    templateStatus?.message,
    albumStatus?.message,
    ...errors,
  ].filter(Boolean))];
  if (templateStatus?.ok === true && templateStatus.topics_complete === false) {
    messages.unshift("仅同步模板名称，未确认完整话题");
  }
  const fullyConfirmed = templateStatus?.ok === true && templateStatus.topics_complete === true && albumStatus?.ok === true;
  if (!templateStatus && !albumStatus && !messages.length) messages.push("历史缓存未记录资源完整性，请重新同步确认");
  const successfulReads = [templateStatus, albumStatus].filter((entry) => entry?.ok === true).length;
  const failedRead = [templateStatus, albumStatus].some((entry) => entry?.ok === false) || errors.length > 0;
  const outcome = fullyConfirmed && !messages.length
    ? "读取成功"
    : failedRead
      ? `${successfulReads ? "部分读取失败" : "读取失败"}：${messages.join("；") || "平台未返回完整资源"}`
      : messages.join("；") || "读取结果不完整";
  statusEl.textContent = `${summary} · ${outcome}`;
}

function normalizeManualPending(pending, existing = null) {
  if (!pending) return null;
  const id = Number(pending.id || pending.history_id || 0);
  if (!id) return null;
  return {
    id,
    title: pending.title || "",
    createdAt: pending.created_at || "",
    snapshot: existing?.id === id ? existing.snapshot || null : pending.snapshot || null,
  };
}

function renderManualPending() {
  const pending = state.manualPublishes.get(state.activeProfile) || null;
  state.manualPublish = pending;
  $("confirmManualPublishBtn").hidden = !pending;
  $("discardManualPublishBtn").hidden = !pending;
  if ($("markPublishedBtn")) $("markPublishedBtn").hidden = !pending;
  for (const id of ["prefillPublishBtn", "publishBtn"]) {
    $(id).disabled = !!pending;
    $(id).title = pending ? "当前账号还有待确认的发布页面，请先确认已发布或放弃该记录。" : "";
  }
  if (pending) {
    const detail = [pending.title, pending.createdAt].filter(Boolean).join(" · ");
    $("confirmManualPublishBtn").title = detail || `待确认记录 #${pending.id}`;
  }
  updateQueuePreviewControls();
}

function setManualPending(profile, pending) {
  const existing = state.manualPublishes.get(profile);
  const normalized = normalizeManualPending(pending, existing);
  if (normalized) state.manualPublishes.set(profile, normalized);
  else state.manualPublishes.delete(profile);
  if (profile === state.activeProfile) renderManualPending();
  return normalized;
}

async function persistLocalTemplates(previous) {
  const profile = state.activeProfile;
  try {
    await api("/api/config", {
      profile_dir: profile,
      local_topic_templates: state.localTopicTemplates,
    });
    state.config.local_topic_templates = state.localTopicTemplates;
  } catch (error) {
    if (profile === state.activeProfile && previous) {
      state.localTopicTemplates = previous;
      state.config.local_topic_templates = previous;
    }
    renderTopicTemplateTabs();
    renderTemplateManagerList();
    throw error;
  }
}

function renderTemplateManagerList() {
  const list = $("templateList");
  if (!list) return;
  const templates = state.localTopicTemplates || [];
  list.innerHTML = templates.length
    ? templates.map((item) => `
      <div class="template-manager-row${item.name === state.editingTemplateName ? " active" : ""}">
        <button type="button" class="template-manager-name" data-edit-template="${escapeHtml(item.name)}">${escapeHtml(item.name)}</button>
        <span class="muted">${item.tags.length} 个话题</span>
      </div>`).join("")
    : '<p class="muted">还没有本地模板。点「从平台读取模板」一键导入，或新建空白模板。</p>';
  list.querySelectorAll("[data-edit-template]").forEach((button) => {
    button.addEventListener("click", () => editTemplate(button.dataset.editTemplate));
  });
}

function editTemplate(name) {
  const template = (state.localTopicTemplates || []).find((item) => item.name === name);
  if (!template) return;
  state.editingTemplateName = name;
  $("templateNameInput").value = template.name;
  $("templateTopicsInput").value = template.tags.map((tag) => `#${tag}`).join(" ");
  $("templateDialogStatus").textContent = `正在编辑「${name}」。`;
  renderTemplateManagerList();
}

function openTemplateDialog() {
  state.editingTemplateName = "";
  $("templateNameInput").value = "";
  $("templateTopicsInput").value = "";
  $("templateImportPanel").hidden = true;
  $("templateImportHint").textContent = "";
  $("templateImportList").innerHTML = "";
  $("templateDialogStatus").textContent = "";
  renderTemplateManagerList();
  if (typeof $("templateDialog").showModal === "function") $("templateDialog").showModal();
  else $("templateDialog").setAttribute("open", "");
}

function closeTemplateDialog() {
  if (typeof $("templateDialog").close === "function") $("templateDialog").close();
  else $("templateDialog").removeAttribute("open");
}

async function saveTemplateFromDialog() {
  const name = $("templateNameInput").value.trim();
  if (!name || name.length > 60) throw new Error("模板名称不能为空或超过 60 字。");
  const tags = parseLocalTemplateTopics($("templateTopicsInput").value);
  const duplicate = state.localTopicTemplates.find(
    (item) => item.name === name && item.name !== state.editingTemplateName,
  );
  if (duplicate) throw new Error(`已存在同名模板「${name}」，请换一个名称。`);
  const existing = state.localTopicTemplates.find((item) => item.name === state.editingTemplateName);
  if (!existing && state.localTopicTemplates.length >= 10) {
    throw new Error("最多保存 10 个模板，请先删除不用的模板。");
  }
  const previous = state.localTopicTemplates.map((item) => ({ ...item, tags: [...item.tags] }));
  if (existing) {
    if (state.selectedLocalTemplate === existing.name) state.selectedLocalTemplate = name;
    existing.name = name;
    existing.tags = tags;
    existing.source = "local";
  } else {
    state.localTopicTemplates.push({ name, tags, source: "local" });
  }
  state.editingTemplateName = name;
  renderTopicTemplateTabs();
  renderTemplateManagerList();
  try {
    await persistLocalTemplates(previous);
  } catch (error) {
    $("templateDialogStatus").textContent = `保存失败：${error.message}`;
    return;
  }
  $("templateDialogStatus").textContent = `已保存「${name}」（${tags.length} 个话题）。`;
}

async function deleteTemplateFromDialog() {
  const name = state.editingTemplateName || state.selectedLocalTemplate;
  if (!name) throw new Error("请先选择要删除的模板。");
  if (!confirm(`删除当前账号的话题模板「${name}」？`)) return;
  const previous = state.localTopicTemplates.map((item) => ({ ...item, tags: [...item.tags] }));
  state.localTopicTemplates = state.localTopicTemplates.filter((item) => item.name !== name);
  if (state.selectedLocalTemplate === name) state.selectedLocalTemplate = "";
  state.editingTemplateName = "";
  $("templateNameInput").value = "";
  $("templateTopicsInput").value = "";
  renderTopicTemplateTabs();
  renderTemplateManagerList();
  try {
    await persistLocalTemplates(previous);
  } catch (error) {
    $("templateDialogStatus").textContent = `删除失败：${error.message}`;
    return;
  }
  $("templateDialogStatus").textContent = `已删除「${name}」。`;
}

function renderPlatformImportRows() {
  const rows = state.platformImportRows || [];
  const list = $("templateImportList");
  if (!rows.length) {
    list.innerHTML = "";
    $("templateImportHint").textContent = state.platformImportError
      ? `读取失败：${state.platformImportError}`
      : "没有读到平台模板。请确认小红书发布页已填入一组素材并停留在编辑页。";
    return;
  }
  const withTopics = rows.filter((row) => row.topics.length).length;
  $("templateImportHint").textContent =
    `读到 ${rows.length} 个模板，其中 ${withTopics} 个识别到话题。没有话题的模板需要先补充再导入。`;
  list.innerHTML = rows.map((row, index) => `
    <div class="template-import-row">
      <input type="checkbox" data-import-index="${index}" ${row.topics.length ? "checked" : "disabled"} />
      <span class="meta">
        <b>${escapeHtml(row.name)}</b>
        <div class="topics">${row.topics.length ? row.topics.map((tag) => `#${escapeHtml(tag)}`).join(" ") : "未识别到话题"}</div>
      </span>
      ${row.topics.length
        ? `<span class="flag">${row.confirmed ? "可导入" : "话题未读全，需补充"}</span>`
        : `<button type="button" class="mini-text ghost" data-supplement-index="${index}">补充</button>`}
    </div>`).join("");
  list.querySelectorAll("[data-supplement-index]").forEach((button) => {
    button.addEventListener("click", () => {
      const row = state.platformImportRows[Number(button.dataset.supplementIndex)];
      if (!row) return;
      state.editingTemplateName = "";
      $("templateNameInput").value = row.name;
      $("templateTopicsInput").value = "";
      $("templateDialogStatus").textContent = `请为「${row.name}」补充 1–10 个话题后保存。`;
      $("templateTopicsInput").focus();
    });
  });
}

async function readPlatformTemplates() {
  const button = $("templateReadPlatformBtn");
  button.disabled = true;
  $("templateImportPanel").hidden = false;
  $("templateImportHint").textContent = "正在读取平台话题模板…请保持小红书发布编辑页打开。";
  $("templateImportList").innerHTML = "";
  state.platformImportError = "";
  try {
    const profile = state.activeProfile;
    const data = await api("/api/publishing/resources/sync", { profile_dir: profile });
    if (profile !== state.activeProfile || data.profile_dir !== profile) return;
    renderPublishingResources(data.resources || {});
    const templates = Array.isArray(data.resources?.templates) ? data.resources.templates : [];
    state.platformImportError = (Array.isArray(data.resources?.errors) ? data.resources.errors : [])
      .map((item) => String(item || "").trim())
      .filter(Boolean)
      .join("；");
    state.platformImportRows = templates
      .map((item) => ({
        name: String(item.name || "").trim(),
        topics: Array.isArray(item.topics) ? item.topics.slice(0, 10) : [],
        confirmed: item.topics_confirmed !== false,
      }))
      .filter((item) => item.name);
    renderPlatformImportRows();
  } catch (error) {
    $("templateImportHint").textContent = `读取失败：${error.message}`;
  } finally {
    button.disabled = false;
  }
}

async function importPlatformTemplates() {
  const chosen = [...$("templateImportList").querySelectorAll("[data-import-index]:checked")]
    .map((input) => state.platformImportRows[Number(input.dataset.importIndex)])
    .filter(Boolean);
  if (!chosen.length) throw new Error("请先勾选要导入的模板。");
  const previous = state.localTopicTemplates.map((item) => ({ ...item, tags: [...item.tags] }));
  let imported = 0;
  let skipped = 0;
  for (const row of chosen) {
    if (!row.topics.length) { skipped += 1; continue; }
    const existing = state.localTopicTemplates.find((item) => item.name === row.name);
    if (existing) {
      if (!confirm(`本地已有同名模板「${row.name}」，用平台话题覆盖？取消则跳过。`)) {
        skipped += 1;
        continue;
      }
      existing.tags = row.topics;
      existing.source = "platform";
    } else {
      if (state.localTopicTemplates.length >= 10) {
        throw new Error("最多保存 10 个模板，请先删除不用的模板再导入。");
      }
      state.localTopicTemplates.push({ name: row.name, tags: row.topics, source: "platform" });
    }
    imported += 1;
  }
  renderTopicTemplateTabs();
  renderTemplateManagerList();
  if (!imported) {
    $("templateDialogStatus").textContent = "没有导入任何模板。";
    return;
  }
  try {
    await persistLocalTemplates(previous);
  } catch (error) {
    $("templateDialogStatus").textContent = `导入失败：${error.message}`;
    return;
  }
  $("templateDialogStatus").textContent =
    `已导入 ${imported} 个模板${skipped ? `，跳过 ${skipped} 个` : ""}。`;
}

async function testTextModel() {
  const profile = state.activeProfile;
  const button = $("testModelBtn");
  button.disabled = true;
  $("modelStatus").textContent = `正在测试：${currentTextModelLabel()}…`;
  try {
    await saveConfig();
    await api("/api/model/test", {profile_dir:profile});
    if (profile === state.activeProfile) $("modelStatus").textContent = `连接成功：${currentTextModelLabel()}`;
  } catch (error) {
    if (profile === state.activeProfile) $("modelStatus").textContent = `连接失败：${error.message}`;
    throw error;
  } finally {
    button.disabled = false;
  }
}

async function discardManualPublish() {
  const profile = state.activeProfile;
  const pending = state.manualPublishes.get(profile);
  if (!pending) return;
  if (!confirm(`放弃待确认记录 #${pending.id}？这不会删除素材，也不会撤回已经在平台发布的笔记。`)) return;
  await api("/api/history/discard-pending", {profile_dir:profile, id:pending.id});
  setManualPending(profile, null);
  log("已放弃待确认记录，可继续填入或发布下一组。");
  await refreshHistory();
}

async function loadConfig(expectedProfile = null) {
  const requestId = ++state.configLoadId;
  const data = await api("/api/config");
  const active = data.config.active_profile || "Default";
  if (requestId !== state.configLoadId) return false;
  if (expectedProfile && active !== expectedProfile) return false;
  state.config = data.config;
  state.activeProfile = active;
  applyFixedTemplate(data.config.fixed_template);
  state.localTopicTemplates = Array.isArray(data.config.local_topic_templates) ? data.config.local_topic_templates : [];
  state.manualAlbums = Array.isArray(data.config.manual_albums) ? data.config.manual_albums : [];
  state.publishingResources = data.config.publishing_resources || {};
  $("rootPath").value = data.config.root_path || "";
  state.batchRootPath = data.config.root_path || "";
  applyFolderOrder(data.config.folder_order);
  if ($("batchFolderPath")) {
    $("batchFolderPath").value = data.config.root_path || "";
    $("batchFolderPath").title = data.config.root_path || "";
  }
  syncBatchFolderPreview();
  $("defaultAlbum").value = data.config.default_album || "";
  $("defaultLocation").value = data.config.default_location || "";
  const scheduleWindows = data.config.schedule_windows || [];
  renderScheduleEditor(scheduleWindows);
  refreshScheduleWindowOptions(scheduleWindows);
  const preferredWindow = data.config.default_schedule_window || "";
  $("scheduleWindow").value = scheduleWindows.includes(preferredWindow)
    ? preferredWindow
    : scheduleWindows[0] || "";
  if ($("commonWindowStatus")) {
    $("commonWindowStatus").textContent = scheduleWindows.length ? `已保存 ${scheduleWindows.length} 个常用时间段` : "";
  }
  renderPublishingResources(state.publishingResources);
  $("dailyLimit").value = data.config.daily_limit || 3;
  $("paceMin").value = data.config.pace_min ?? 40;
  $("paceMax").value = data.config.pace_max ?? 90;
  $("paceCap").value = data.config.pace_cap ?? 0;
  $("paceTest").checked = !!data.config.pace_test;
  $("visibility").value = data.config.visibility || "公开可见";
  $("publishMode").value = data.config.publish_mode || "scheduled";
  $("originalChk").checked = data.config.original_enabled !== false;
  $("schedulePreview").value = "";
  state.scheduleSuggestion = "";
  syncPublishRadios();
  restorePublishMemory();
  $("copyEngineSelect").value = data.config.copy_engine || "auto";
  $("textProvider").value = data.config.text_provider || "deepseek";
  $("textBaseUrl").value = data.config.text_base_url || "";
  $("pptokenModel").value = data.config.pptoken_model || "";
  $("pptokenKey").value = "";
  $("pptokenKey").placeholder = data.config.has_pptoken_key ? "已保存，可留空" : "填入 PPToken API Key";
  $("deepseekModel").value = data.config.deepseek_model || "deepseek-v4-pro";
  $("deepseekKey").value = "";
  $("deepseekKey").placeholder = data.config.has_deepseek_key ? "已保存，可留空" : "填入 DeepSeek API Key";
  $("momentsTag").value = data.config.moments_tag || "";
  state.editorAppPath = data.config.editor_app_path || "";
  updateEditorPathUI();
  updateTextProviderUI();
  setManualPending(state.activeProfile, data.config.manual_pending || null);
  setBridge(`今日 ${data.config.today_usage_count || 0}/${data.config.daily_limit || 3}`, null);
  updateChecklist();
  return true;
}

function syncPublishRadios() {
  document.querySelectorAll("input[name='visibilityRadio']").forEach(r => { r.checked = r.value === $("visibility").value; });
  document.querySelectorAll("input[name='publishRadio']").forEach(r => { r.checked = r.value === $("publishMode").value; });
  updatePublishButtonLabel();
}

function updatePublishButtonLabel() {
  const button = $("publishBtn");
  if (!button) return;
  if (state.publishScope === "batch") {
    if (state.queuePreview) {
      button.textContent = "请用「确认本条，下一条」";
      button.title = "队列回看时请用批量发布设置里的确认按钮";
      return;
    }
    const drafts = state.queue.filter(q => q.status === "draft");
    const reviewed = drafts.filter(q => q.payload?.reviewed).length;
    const pending = drafts.length - reviewed;
    if (!drafts.length) {
      button.textContent = "生成队列";
      button.title = "按上方批量设置生成待确认队列";
    } else if (reviewed) {
      button.textContent = `发布已确认的 ${reviewed} 条`;
      button.title = pending ? `只发布已确认的 ${reviewed} 条，未确认的会保留` : "逐条提交已确认的队列";
    } else {
      button.textContent = `继续确认（还剩 ${pending} 条）`;
      button.title = "跳到下一条未确认的队列";
    }
    return;
  }
  const scheduled = $("publishMode").value === "scheduled";
  button.textContent = scheduled ? "定时发布" : "立即发布";
  const selected = [$("syncXhs")?.checked !== false && "小红书", $("syncDouyin")?.checked && "抖音",
    $("syncChannels")?.checked && "视频号"].filter(Boolean).join("、");
  button.title = selected ? (scheduled ? `提交到${selected}，由平台到点发布` : `立即提交到${selected}`) : "请至少勾选一个发布平台";
}

let preferenceWrites = Promise.resolve();
function savePublishPreferences(values) {
  if (state.queuePreview) {
    restoreQueuePreviewPayloadPreferences();
    return Promise.resolve({ok: false, skipped: true});
  }
  const profile_dir = state.activeProfile;
  preferenceWrites = preferenceWrites.catch(() => {}).then(async () => {
    const result = await api("/api/publish/preferences", {profile_dir, ...values});
    if (profile_dir === state.activeProfile) {
      Object.assign(state.config, values);
      if ("tags" in values) state.config.last_tags = values.tags;
      if ("local_topic_template" in values) state.config.last_local_topic_template = values.local_topic_template;
      if ("album" in values) state.config.default_album = values.album;
      if ("location" in values) state.config.default_location = values.location;
    }
    return result;
  });
  return preferenceWrites;
}

async function saveConfig() {
  const isCurrent = accountGuard();
  if (state.queuePreview) leaveQueuePreview();
  const windows = scheduleWindowsFromEditor();
  const payload = {
    profile_dir: state.activeProfile,
    root_path: $("rootPath").value.trim(),
    default_album: $("defaultAlbum").value.trim(),
    default_location: $("defaultLocation").value.trim(),
    local_topic_templates: state.localTopicTemplates,
    daily_limit: Number($("dailyLimit").value || 3),
    pace_min: Number($("paceMin").value || 40),
    pace_max: Number($("paceMax").value || 90),
    pace_cap: Number($("paceCap").value || 0),
    pace_test: $("paceTest").checked,
    visibility: $("visibility").value,
    original_enabled: $("originalChk").checked,
    copy_engine: $("copyEngineSelect").value,
    text_provider: currentTextProvider(),
    text_base_url: $("textBaseUrl").value.trim(),
    pptoken_model: $("pptokenModel").value.trim(),
    deepseek_model: $("deepseekModel").value,
    moments_tag: $("momentsTag").value.trim(),
    apiyi_base: $("apiyiBase")?.value.trim() || "",
  };
  if (windows.length) {
    const preferred = $("scheduleWindow").value;
    payload.schedule_windows = windows;
    payload.default_schedule_window = windows.includes(preferred) ? preferred : windows[0];
  }
  if ($("deepseekKey").value.trim()) {
    payload.deepseek_api_key = $("deepseekKey").value.trim();
  }
  if ($("pptokenKey").value.trim()) payload.pptoken_api_key = $("pptokenKey").value.trim();
  if ($("apiyiKey")?.value.trim()) payload.apiyi_key = $("apiyiKey").value.trim();
  await api("/api/config", payload);
  if (!isCurrent()) return;
  if ($("apiyiKey")) {
    if (payload.apiyi_key) $("apiyiKey").placeholder = "已保存，留空保留当前 Key";
    $("apiyiKey").value = "";
  }
  if (payload.pptoken_api_key) $("pptokenKey").placeholder = "已保存，可留空";
  $("pptokenKey").value = "";
  if (payload.deepseek_api_key) $("deepseekKey").placeholder = "已保存，可留空";
  $("deepseekKey").value = "";
  const {pptoken_api_key: _pptokenKey, deepseek_api_key: _deepseekKey, apiyi_key: _apiyiKey, ...savedConfig} = payload;
  Object.assign(state.config, {
    ...savedConfig,
    has_pptoken_key: !!payload.pptoken_api_key || !!state.config.has_pptoken_key,
    has_deepseek_key: !!payload.deepseek_api_key || !!state.config.has_deepseek_key,
  });
  const savedWindows = payload.schedule_windows || state.config.schedule_windows || [];
  refreshScheduleWindowOptions(savedWindows);
  if (payload.default_schedule_window && savedWindows.includes(payload.default_schedule_window)) {
    $("scheduleWindow").value = payload.default_schedule_window;
  }
  if ($("commonWindowStatus")) {
    $("commonWindowStatus").textContent = savedWindows.length ? `已保存 ${savedWindows.length} 个常用时间段` : "";
  }
  renderTopicTemplateTabs();
  updateTextProviderUI();
  log("设置已保存。");
}

let schedulePreviewRequest = 0;
async function previewSchedule() {
  const request = ++schedulePreviewRequest;
  if ($("publishMode").value !== "scheduled") {
    $("schedulePreview").value = "立即发布";
    state.scheduleSuggestion = "";
    return;
  }
  const windowValue = $("scheduleWindow").value;
  const profile = state.activeProfile || "Default";
  if (!windowValue) {
    $("schedulePreview").value = "";
    state.scheduleSuggestion = "";
    return;
  }
  const data = await api("/api/schedule/preview", {
    schedule_window: windowValue,
    profile_dir: profile,
  });
  if (request !== schedulePreviewRequest || profile !== (state.activeProfile || "Default") ||
      $("publishMode").value !== "scheduled" || $("scheduleWindow").value !== windowValue) return;
  state.scheduleSuggestion = data.schedule_time;
  $("schedulePreview").value = data.schedule_time.replace("T", " ");
}

async function scan() {
  const isCurrent = accountGuard();
  await saveConfig();
  if (!isCurrent()) return;
  log("正在扫描素材文件夹...");
  const data = await api("/api/scan", { root_path: $("rootPath").value.trim(), folder_order: state.folderOrder });
  if (!isCurrent()) return;
  state.candidates = data.items;
  state.viewedGroups.clear();
  $("candidateCount").textContent = `${data.items.length} 个可用文件夹`;
  if (data.items[0]) {
    renderRecommendation({ ...data.items[0], selected_images: data.items[0].images.slice(0, MAX_NOTE_IMAGES).sort() });
    state.viewedGroups.add(data.items[0].path);
  } else {
    resetMaterialSelection("当前素材目录及其子文件夹中没有找到可用图片。");
  }
  log(`扫描完成，找到 ${data.items.length} 个包含图片的素材文件夹。`);
}

async function recommend() {
  const isCurrent = accountGuard();
  await saveConfig();
  if (!isCurrent()) return;
  log(`正在推荐素材（${folderOrderLabel()}）…`);
  const data = await api("/api/recommend", { root_path: $("rootPath").value.trim(), folder_order: state.folderOrder, max_images: MAX_NOTE_IMAGES });
  if (!isCurrent()) return;
  renderRecommendation(data.item);
  state.viewedGroups.add(data.item.path);
  log(`已推荐：${data.item.name}`);
}

function copyContext(style = state.style) {
  return JSON.stringify([state.activeProfile, state.current?.path || state.current?.name, state.copyEpoch, state.styleEpoch[style]]);
}

function currentText() {
  return JSON.stringify([$("titleInput").value, $("contentInput").value, $("tagsInput").value]);
}

async function generateCopy(style = state.style, opts = {}) {
  const fixed = fixedTemplateEnabled();
  if (!aiCopyEnabled() && !fixed) throw new Error("AI 文案已关闭，请先开启 AI 文案或固定模板");
  if (!state.current) throw new Error("请先推荐一组素材");
  if (!fixed && $("randomStyleChk").checked && opts.randomize !== false && !opts.regenerate) {
    style = COPY_STYLE_KEYS[Math.floor(Math.random() * COPY_STYLE_KEYS.length)];
  }
  if (!COPY_STYLE_KEYS.includes(style)) throw new Error("请选择有效的文案类型");
  const apply = opts.apply !== false;
  const regenerate = !!opts.regenerate && style === state.style;
  if (apply) {
    state.polishTarget = null;
    if (!fixed) rememberEditedCopy();
  }
  const cached = state.styleCopies[style];
  if (cached && !regenerate && !opts.force && !fixed) {
    if (apply) {
      state.copyTarget = null;
      updateCopyButtons();
      applyCopy(style);
    }
    return cached;
  }

  // 相同类型只发一次请求。用户切回时复用请求，只有最后一次选择可以填入编辑框。
  const origin = copyContext(style);
  const before = currentText();
  const target = { style };
  if (apply) {
    state.copyTarget = target;
    updateCopyButtons();
  }
  let pending = state.styleLoading[style];
  try {
    if (!pending) {
      const useVision = !fixed && (opts.useVision ?? document.querySelector("#xhsVision [data-vision-use]")?.checked === true);
      const material = useVision ? currentPayload() : null;
      log("正在生成「" + styleLabel(style) + "」文案…");
      pending = api(useVision ? "/api/vision/generate" : "/api/generate", {
        style, profile_dir: state.activeProfile,
        folder_name: state.current?.name || "",
        ...(useVision ? { platform: "xhs", use_vision: true, files: material.images, tags: material.tags } : {}),
        model_name: $("modelName").value.trim(), notes: $("notes").value.trim(),
        copy_engine: $("copyEngineSelect").value,
        deepseek_model: currentTextProvider() === "deepseek" ? $("deepseekModel").value : "",
        ...(regenerate && !fixed ? { previous_title: $("titleInput").value } : {}),
      });
      state.styleLoading[style] = pending;
      updateCopyButtons();
    }
    const { copy } = await pending;
    if (copyContext(style) !== origin) return null;
    const changed = currentText() !== before;
    if (changed) {
      rememberEditedCopy();
      // 仅修改话题也会阻止回填，当前类型的缓存必须和编辑框保持一致。
      if (style === state.style) return null;
    }
    // 首次生成的结果可以留待切回时使用。离开后返回的重写结果不能替换已保留的稿件。
    if (apply && state.copyTarget !== target && (cached || regenerate)) return null;
    if (state.styleCopies[style] === cached) {
      state.styleCopies[style] = copy;
      scheduleDraftSave();
    }
    if (!apply) return copy;
    if (state.copyTarget !== target || changed || state.styleCopies[style] !== copy) return null;
    applyCopy(style);
    log(copy.warning || ("文案已生成：" + formatCopyEngine(copy) + " · " + styleLabel(style)));
    return copy;
  } catch (error) {
    if (copyContext(style) !== origin || (apply && state.copyTarget !== target)) return null;
    throw error;
  } finally {
    if (state.styleLoading[style] === pending) delete state.styleLoading[style];
    if (state.copyTarget === target) state.copyTarget = null;
    updateCopyButtons();
  }
}

async function generateQueueItemCopy() {
  if (!state.queuePreview) return;
  if (!state.current) {
    log("这条队列没有可用的图片素材，无法生成 AI 文案。");
    return;
  }
  const status = $("aiCopyStatus");
  const origin = copyContext();
  if (status) status.textContent = "正在生成 AI 文案…";
  try {
    const result = await generateCopy(state.style, { randomize: false, force: true });
    if (!aiCopyEnabled() || copyContext() !== origin) return;
    if (!result) {
      if (status) status.textContent = "已保留当前编辑";
      return;
    }
    if (status) {
      status.textContent = "AI 文案已生成";
      setTimeout(() => {
        if (copyContext() === origin && status.textContent === "AI 文案已生成") status.textContent = "";
      }, 2500);
    }
  } catch (e) {
    if (status) status.textContent = "AI 文案生成失败";
    log(e.message);
  }
}

async function polishCurrentCopy() {
  if (!$("titleInput").value.trim() || !$("contentInput").value.trim()) throw new Error("请先填写当前标题和正文");
  const origin = copyContext();
  const before = currentText();
  const style = state.style;
  if (state.copyTarget) throw new Error("请等当前文案生成完成后再润色");
  const target = { style };
  state.polishTarget = target;
  updateCopyButtons();
  try {
    const data = await api("/api/polish", {
      title: $("titleInput").value, content: $("contentInput").value,
      tags: $("tagsInput").value.split(/[#\s]+/).filter(Boolean),
      profile_dir:state.activeProfile,
      deepseek_model:currentTextProvider() === "deepseek" ? $("deepseekModel").value : "",
      style,
    });
    if (state.polishTarget !== target || copyContext() !== origin) return;
    if (currentText() !== before || state.style !== style) {
      log("当前内容或账号已变化，已保留你的编辑；本次润色未覆盖。"); return;
    }
    state.styleCopies[style] = data.copy;
    applyCopy(style);
    log("已润色当前标题和正文；话题保持原样。");
  } catch (error) {
    if (state.polishTarget === target && copyContext() === origin) throw error;
  } finally {
    if (state.polishTarget === target) {
      state.polishTarget = null;
      updateCopyButtons();
    }
  }
}

function styleLabel(style) {
  return COPY_STYLE_LABELS[style] || style;
}

function applyCopy(style) {
  const copy = state.styleCopies[style];
  if (!copy) return;
  $("titleInput").value = copy.title;
  $("contentInput").value = copy.content;
  if (copy.engine === "fixed-template" && Array.isArray(copy.tags)) {
    $("tagsInput").value = copy.tags.map((tag) => `#${tag}`).join(" ");
    $("tagsInput").dispatchEvent(new Event("input", { bubbles: true }));
  }
  $("copyEngine").textContent = formatCopyEngine(copy);
  $("contentCount").textContent = copy.content.length;
  const tp = $("tagPreview");
  if (tp) {
    tp.innerHTML = tagsFromInput().slice(0, 12).map((t) => `<span class="tag-chip">#${escapeHtml(t)}</span>`).join("");
  }
  state.generated = copy;
  setCopyStyle(style);
  updateChecklist();
}

async function selectStyle(style) {
  if (!state.current) {
    if (style === state.style) return;
    rememberEditedCopy();
    if (state.styleCopies[style]) {
      applyCopy(style);
    } else {
      setCopyStyle(style);
      clearCopyEditor();
      updateChecklist();
    }
    updateCopyButtons();
    return;
  }
  return generateCopy(style, { randomize: false });
}

async function checkLogin() {
  setBridge("检测中...");
  log("正在检测小红书登录状态...");
  const data = await api("/api/xhs/check-login", {});
  const result = data.result?.json || {};
  if (result.logged_in) {
    setBridge("小红书已登录", true);
    log("小红书登录状态正常。");
  } else {
    setBridge("需要扫码登录", false);
    log("未登录：请在小红书页面扫码登录后再试。");
  }
  await refreshAccountLabel();
}

async function fillPublish() {
  if (state.queuePreview) throw new Error("这是队列任务快照，不能从回看页面重复填入；请选择新素材后再发布。");
  const profile = state.activeProfile;
  if (state.manualPublishes.get(profile)) {
    throw new Error("当前账号还有待确认的发布页面，请先确认已发布或放弃该记录，避免覆盖。");
  }
  const payload = currentPayload();
  const originalPayload = JSON.stringify(payload);
  if (!payload.images.length) throw new Error("没有可上传图片");
  if (!payload.title || !payload.content) throw new Error("请先生成或填写标题正文");
  const validation = await api("/api/validate", payload);
  if (validation.warnings?.length) {
    log(`检查提醒：\n${validation.warnings.map((w) => `- ${w}`).join("\n")}\n继续填入小红书发布页...`);
    await new Promise((resolve) => setTimeout(resolve, 900));
  }
  if (JSON.stringify(currentPayload()) !== originalPayload) {
    throw new Error("检查期间发布内容或账号发生变化，请重新点击填入发布页面。");
  }
  if (validation.schedule_time) {
    $("schedulePreview").value = validation.schedule_time.replace("T", " ");
    payload.schedule_time = validation.schedule_time;
  }
  log("正在填入小红书发布页，请不要操作浏览器窗口...");
  const submittedSnapshot = JSON.stringify(currentPayload());
  const data = await api("/api/xhs/fill-publish", payload);
  setManualPending(profile, {
    history_id:data.history_id,
    title:payload.title,
    created_at:new Date().toLocaleString(),
    snapshot:submittedSnapshot,
  });
  const manual = data.manual_fields?.note || "";
  if (data.manual_fields?.schedule_time) {
    $("schedulePreview").value = data.manual_fields.schedule_time.replace("T", " ");
  }
  const warnings = data.warnings?.length ? `\n提醒：${data.warnings.join("；")}` : "";
  const timing = data.result?.elapsed_seconds;
  await refreshHistory().catch((error) => log(`已填入，但刷新记录失败：${error.message}`));
  await finishCurrentDraft(submittedSnapshot);
  log(`已填入小红书发布页${timing ? `，耗时 ${timing} 秒` : ""}，历史记录 #${data.history_id}。${warnings}\n${manual}\n编辑区已进入下一组；当前账号再次发布前，请先确认上一条已发布或放弃待确认记录。`);
}

async function loadNextQueue() {
  await loadQueue();
  if (!state.queue.length) { log("队列中暂无任务。"); return; }
  state.queueIndex = (state.queueIndex + 1) % state.queue.length;
  loadQueueItem(state.queueIndex);
}

async function publishNow(skipConfirm = false) {
  if (state.queuePreview) throw new Error("这是队列任务快照，不能从回看页面重复提交；请选择新素材后再发布。");
  if (state.manualPublishes.get(state.activeProfile)) {
    throw new Error("当前账号还有待确认的发布页面，请先确认已发布或放弃该记录，避免覆盖。");
  }
  const payload = { ...currentPayload(), publish_mode: "immediate", schedule_time: "", schedule_window: "" };
  validatePublishImageCount(payload.images);
  if (!payload.title || !payload.content || !payload.images.length) throw new Error("请先确认图片、标题和正文");
  if (!skipConfirm && !confirm(`立即发布到当前账号？\n${payload.title}\n${payload.images.length} 张图片 · ${payload.visibility}\n\n点击后软件会填入发布页并直接提交。`)) return;
  $("publishMode").value = "immediate";
  syncPublishRadios();
  await savePublishPreferences({publish_mode:"immediate"});
  if (JSON.stringify({...currentPayload(), publish_mode:"immediate", schedule_time:"", schedule_window:""}) !== JSON.stringify(payload)) {
    throw new Error("确认期间发布内容或账号发生变化，请重新点击立即发布。");
  }
  const snapshot = JSON.stringify(payload);
  log("正在填入发布页并提交，请不要操作浏览器窗口...");
  const data = await api("/api/xhs/submit-publish", payload);
  await handleDirectSubmit(data, snapshot, {
    successLabel: "已填入发布页并提交立即发布",
    title: payload.title,
  });
}

// 软件在笔记管理匹配不到时，由你亲眼确认后标注已发布，并触发素材改名
async function markPublishedManually() {
  const pending = state.manualPublishes.get(state.activeProfile);
  if (!pending?.id) throw new Error("没有待确认的记录");
  if (!confirm("已在小红书笔记管理核对原作品、时间和可见范围，并确认发布成功？\n确认后会标注已发布，符合条件的素材目录会改名。审核中或定时待发布请取消。")) return;
  const data = await api("/api/history/mark-published", { id: pending.id, profile_dir: state.activeProfile });
  setManualPending(state.activeProfile, null);
  renderManualPending();
  await refreshHistory().catch(() => {});
  log(`已按你的确认标注为已发布。${data.archive_result || ""}`);
}

async function confirmPublished(id, snapshot = null) {
  if (!confirm("软件将到小红书笔记管理核验这条记录的真实状态。只有管理页确认已发布才会归档素材；审核中或定时待发布不会归档。继续核验吗？")) return;
  const data = await api("/api/history/confirm", {id, profile_dir: state.activeProfile});
  for (const [profile, pending] of state.manualPublishes.entries()) {
    if (pending.id === id) state.manualPublishes.delete(profile);
  }
  renderManualPending();
  if (snapshot) await finishCurrentDraft(snapshot);
  const statusMessage = {
    published: `管理页已核验为已发布。${data.archive_result || ""}`,
    reviewing: `管理页已核验为审核中。已解除待确认占用，但素材不会归档；请稍后再次核验。${data.reason ? ` ${data.reason}` : ""}`,
    scheduled: `管理页已核验为定时待发布。已解除待确认占用，但到点前不会归档。${data.reason ? ` ${data.reason}` : ""}`,
  }[data.status] || `管理页核验结果：${data.status || "未知"}。${data.reason || ""}`;
  log(statusMessage);
  await refreshHistory();
}

function renderProfile(profile) {
  const box = $("profileBox");
  if (!profile) {
    box.className = "empty profile-box";
    box.textContent = "尚未生成。生成后文案会按账号定位/赛道/受众自动定制（约需 1-2 分钟）。";
    return;
  }
  box.className = "recommend-card profile-box";
  const topics = (profile.topics || []).map((t) => `#${t}`).join(" ");
  const completeness = profile.source_completeness || {};
  const readCount = Number(completeness.read ?? profile.note_count ?? 0);
  const contentCount = Number(completeness.with_content ?? 0);
  const topicCount = Number(completeness.with_topics ?? 0);
  const completenessKnown = ["detail_success", "detail_failed", "content_empty", "topic_empty"].every((key) => Number.isFinite(Number(completeness[key])));
  const sourceSummary = profile.source_mode === "manual"
    ? "只使用人工填写资料"
    : completenessKnown
      ? `请求 ${completeness.requested ?? 20} 条，实际读取 ${readCount} 条；详情成功 ${completeness.detail_success} 条、详情失败 ${completeness.detail_failed} 条；正文成功 ${completeness.content_success ?? contentCount} 条、空内容 ${completeness.content_empty} 条；话题成功 ${completeness.topic_success ?? topicCount} 条、空话题 ${completeness.topic_empty} 条`
      : `请求 ${completeness.requested ?? 20} 条，实际读取 ${readCount} 条；详情完整度未记录；正文成功 ${contentCount} 条、话题成功 ${topicCount} 条`;
  const profileModel = profileModelLabel(profile);
  box.innerHTML = `
    <strong>${escapeHtml(profile.positioning || "")}</strong>
    <div class="meta-row" style="margin-top:6px">
      <span class="chip">${escapeHtml(profile.account_type || "")}</span>
      <span class="chip">赛道：${escapeHtml(profile.track || "")}</span>
      <span class="chip">${escapeHtml(profile.source_profile || "当前账号")}</span>
      <span class="chip">基于 ${profile.note_count || 0} 条笔记</span>
      <span class="chip">画像模型：${escapeHtml(profileModel)}</span>
      <span class="chip">${escapeHtml(profile.generated_at || "")}</span>
    </div>
    <p style="margin:6px 0 0"><b>资料读取：</b>${escapeHtml(sourceSummary)}</p>
    ${profile.source_error ? `<p style="margin:4px 0 0" class="bad"><b>平台读取失败：</b>${escapeHtml(profile.source_error)}</p>` : ""}
    <p style="margin:6px 0 0"><b>受众：</b>${escapeHtml(profile.audience || "")}</p>
    <p style="margin:4px 0 0"><b>风格：</b>${escapeHtml(profile.content_style || "")}</p>
    <p style="margin:4px 0 0"><b>规律：</b>${escapeHtml(profile.best_performing || "")}</p>
    <p style="margin:4px 0 0"><b>话题：</b>${escapeHtml(topics)}</p>
    <p style="margin:4px 0 0"><b>避免：</b>${escapeHtml(profile.avoid || "")}</p>
  `;
}

async function loadProfile() {
  const origin = state.activeProfile;
  const requestId = ++state.profileLoadId;
  const data = await api(`/api/profile?profile_dir=${encodeURIComponent(origin)}`);
  if (requestId !== state.profileLoadId || origin !== state.activeProfile || data.profile_dir !== origin) return;
  state.profiles.set(origin, data.profile || null);
  state.profilePrompts.set(origin, data.prompts || {});
  state.profileSamples.set(origin, Array.isArray(data.samples) ? data.samples : []);
  displayProfile();
}

function samplesFromEditor() {
  return $("promptSamples").value.split(/-{3,}/).map(item => item.trim()).filter(Boolean).slice(0, 5);
}

function samplesToEditor(samples) {
  $("promptSamples").value = (Array.isArray(samples) ? samples : []).join("\n\n---\n\n");
}

function updateSamplesStatus(count) {
  $("samplesStatus").textContent = count
    ? `已保存 ${count} 条通用范本，仅当所选类型没有专属范本时使用`
    : "尚未保存风格样本";
}

async function saveSamples() {
  const origin = state.activeProfile;
  if (!origin) return;
  $("saveSamplesBtn").disabled = true;
  try {
    const data = await api("/api/profile/samples", {profile_dir: origin, samples: samplesFromEditor()});
    if (state.activeProfile !== origin) return;
    invalidateCopies();
    state.profileSamples.set(origin, data.samples || []);
    samplesToEditor(data.samples);
    updateSamplesStatus((data.samples || []).length);
    log(`风格样本已保存 ${(data.samples || []).length} 条。`);
  } finally {
    $("saveSamplesBtn").disabled = false;
  }
}

function profileFields() {
  return { manual_keywords: $("profileKeywords").value, manual_topics: $("profileTopics").value, manual_notes: $("profileNotes").value,
    source_mode: $("profileSourceMode").value || "recent",
    prompts: {generate:$("promptGenerate").value, regenerate:$("promptRegenerate").value, natural:$("promptNatural").value},
    samples: samplesFromEditor() };
}

function displayProfile() {
  const origin = state.activeProfile;
  const profile = state.profiles.get(origin);
  const draft = state.profileDrafts.get(origin) || profile || {};
  $("profileKeywords").value = draft.manual_keywords || "";
  $("profileTopics").value = draft.manual_topics || "";
  $("profileNotes").value = draft.manual_notes || "";
  $("profileSourceMode").value = draft.source_mode || profile?.source_mode || "recent";
  const prompts = draft.prompts || state.profilePrompts.get(origin) || {};
  $("promptGenerate").value = prompts.generate || "";
  $("promptRegenerate").value = prompts.regenerate || "";
  $("promptNatural").value = prompts.natural || "";
  const samples = draft.samples || state.profileSamples.get(origin) || [];
  samplesToEditor(samples);
  updateSamplesStatus(samples.length);
  $("profileApplied").value = profile ? [
    ["账号定位", profile.positioning], ["赛道", profile.track], ["受众", profile.audience],
    ["风格", profile.content_style], ["表现好的规律", profile.best_performing], ["关键词", profile.manual_keywords],
    ["推荐话题", (profile.topics || []).join("、")], ["长期话题", profile.manual_topics],
    ["避免", profile.avoid], ["补充", profile.manual_notes],
  ].filter(([, value]) => value).map(([label, value]) => `${label}：${value}`).join("\n") : "当前账号尚未保存画像";
  const pending = state.profileRequests.has(origin);
  $("genProfileBtn").disabled = pending || state.accountBusy;
  $("genProfileBtn").textContent = pending
    ? "生成中（约1-2分钟）…"
    : $("profileSourceMode").value === "manual" ? "只用手动资料生成画像" : "读取近20条并生成画像";
  $("profileStatus").textContent = pending ? "正在生成，此结果将保存到当前账号" : state.profileDrafts.has(origin) ? "有未保存的修改，生成成功后保存" : profile ? "已保存，后续 AI 文案会自动使用" : "尚未生成画像";
  renderProfile(profile);
  if (pending) $("profileBox").textContent = "正在读取创作平台数据并生成画像…";
}

async function saveProfile() {
  const origin = state.activeProfile;
  const fields = profileFields();
  const windows = scheduleWindowsFromEditor();
  const data = await api("/api/profile/save", {profile_dir:origin, ...fields, schedule_windows: windows});
  state.profiles.set(origin, data.profile);
  state.profilePrompts.set(origin, data.prompts);
  state.profileSamples.set(origin, Array.isArray(data.samples) ? data.samples : []);
  if (JSON.stringify(profileFields()) === JSON.stringify(fields) && state.activeProfile === origin) state.profileDrafts.delete(origin);
  if (state.activeProfile === origin) {
    invalidateCopies();
    displayProfile();
    state.config.schedule_windows = Array.isArray(data.schedule_windows) ? data.schedule_windows : windows;
    state.config.default_schedule_window = data.default_schedule_window || state.config.default_schedule_window || "";
    renderScheduleEditor(state.config.schedule_windows);
    refreshScheduleWindowOptions(state.config.schedule_windows);
    const preferred = state.config.default_schedule_window;
    $("scheduleWindow").value = state.config.schedule_windows.includes(preferred)
      ? preferred
      : state.config.schedule_windows[0] || "";
    $("commonWindowStatus").textContent = `已保存 ${state.config.schedule_windows.length} 个常用时间段`;
    previewSchedule().catch(() => {});
  }
  log("账号画像、提示词和常用时间段已保存。");
}

async function generateProfile() {
  const origin = state.activeProfile;
  if (state.profileRequests.has(origin) || state.accountBusy) return;
  const fields = profileFields();
  state.profileDrafts.set(origin, fields);
  state.profileRequests.add(origin);
  displayProfile();
  log("正在生成账号画像，需要 1-2 分钟...");
  try {
    // Persist the selected provider/model/key before the backend reads it for profile analysis.
    await saveConfig();
    const saved = await api("/api/profile/save", {profile_dir:origin, ...fields});
    if (state.activeProfile === origin) invalidateCopies();
    state.profilePrompts.set(origin, saved.prompts || {});
    state.profileSamples.set(origin, Array.isArray(saved.samples) ? saved.samples : []);
    const data = await api("/api/profile", {
      max_count: 20,
      profile_dir: origin,
      ...fields,
    });
    if (data.profile_dir !== origin) throw new Error("账号画像归属不一致，请重新加载");
    state.profiles.set(origin, data.profile);
    if (state.activeProfile === origin) invalidateCopies();
    if (JSON.stringify(state.profileDrafts.get(origin)) === JSON.stringify(fields)) state.profileDrafts.delete(origin);
    const modelLabel = profileModelLabel(data.profile || {});
    const completeness = data.profile?.source_completeness || {};
    log(data.source_error
      ? `账号画像已由 ${modelLabel} 根据可用信息生成；读取平台笔记失败：${data.source_error}`
      : data.profile?.source_mode === "manual"
        ? `账号画像已由 ${modelLabel} 根据人工资料生成。`
        : `账号画像已由 ${modelLabel} 生成：读取 ${completeness.read ?? data.profile?.note_count ?? 0} 条，含正文 ${completeness.with_content ?? 0} 条，含话题 ${completeness.with_topics ?? 0} 条。`);
  } finally {
    state.profileRequests.delete(origin);
    if (state.activeProfile === origin) displayProfile();
  }
}

async function fillMoments() {
  const payload = currentPayload();
  if (!payload.images.length && !payload.content) {
    throw new Error("请先推荐素材并生成文案");
  }
  await saveConfig();
  const btn = $("momentsBtn");
  const images = payload.images.slice(0, 9);
  if (payload.images.length > images.length) log("朋友圈当前最多接收 9 张图，已按朋友圈接口上限选择前 9 张。");
  btn.disabled = true;
  btn.textContent = "正在填入朋友圈…";
  log("正在填入朋友圈（请勿操作电脑），完成后会停在发表按钮前...");
  try {
    const data = await api("/api/moments/publish", {
      images,
      text: payload.content,
      tag: $("momentsTag").value.trim(),
      dryRun: true,
    });
    const steps = (data.result?.steps || []).join(" → ");
    log(`朋友圈已填好，停在发表前。${steps}\n请在微信中检查后手动点发表。`);
  } finally {
    btn.disabled = false;
    btn.textContent = "填入朋友圈（不点发表）";
  }
}

async function refreshHistory(expectedProfile = state.activeProfile) {
  const origin = expectedProfile || state.activeProfile;
  const requestId = ++state.historyLoadId;
  const data = await api(`/api/history?profile_dir=${encodeURIComponent(origin)}`);
  if (requestId !== state.historyLoadId || origin !== state.activeProfile) return;
  const items = Array.isArray(data.items) ? data.items : [];
  const statusLabel = (status) => ({published:"已发布", reviewing:"审核中", scheduled:"定时待发布", rejected:"官方作品异常，需核对", accepted:"平台已接收", prefilled:"页面已填入", unknown:"待核验", abandoned:"已放弃"}[status] || status);
  $("historyList").innerHTML = items.length
    ? items
        .map(
          (item) => `
        <div class="history-item">
          <h3>${escapeHtml(item.title || item.folder_name)}</h3>
          <p>${escapeHtml(item.created_at)} · ${escapeHtml(statusLabel(item.status))} · ${escapeHtml(item.folder_name)}</p>
          ${item.receipt_note_id ? `<p>作品 ID ${escapeHtml(item.receipt_note_id)}</p>` : ""}
          <p>${escapeHtml(item.schedule_time ? `定时 ${item.schedule_time.replace("T", " ")} · ${item.schedule_window || ""}` : "立即/未定时")}</p>
          <p>${escapeHtml((item.tags || []).map((t) => `#${t}`).join(" "))}</p>
          <p>${escapeHtml((item.warnings || []).join("；"))}</p>
          <p>${escapeHtml(item.archive_result || "")}</p>
          ${["prefilled", "unknown", "scheduled", "accepted", "reviewing"].includes(item.status) ? `<button type="button" class="ghost" data-confirm-history="${Number(item.id)}">到笔记管理核验</button>` : ""}
        </div>
      `,
        )
        .join("")
    : '<div class="empty">暂无历史。</div>';
}

// ---------- Logo / 水印 / 拼图 ----------

function fxParamsFromUI() {
  // 新设计：水印/LOGO 控件在右栏；此结构同时兼容旧合成接口
  return {
    fx_enabled: true,
    logo_enabled: state.logo.enabled,
    // 自由坐标（中心点百分比），后端 imagefx 支持 "v%,h%" 格式
    logo_position: `${state.logo.vpos ?? 92}%,${state.logo.hpos ?? 92}%`,
    logo_margin: 3,
    logo_scale: state.logo.scale,
    logo_opacity: state.logo.opacity,
    watermark_enabled: !!String(state.watermark.text || "").trim(),
    watermark_text: String(state.watermark.text || "").trim(),
    watermark_position: "center",
    watermark_opacity: state.watermark.opacity,
    watermark_scale: state.watermark.scale,
    output_mode: "merge",
    // 托管拼图阈值：0 为关闭；其余至少按 4 张（2×2 拼图需要四张）
    collage_threshold: collageThresholdFromUI(),
  };
}

function collageThresholdFromUI() {
  const el = $("collageThreshold");
  const value = el && el.value !== "" ? Number(el.value) : 4;
  return Number.isFinite(value) ? Math.max(0, Math.min(18, Math.round(value))) : 4;
}

function fxQueryParams(path) {
  const p = fxParamsFromUI();
  const q = new URLSearchParams();
  q.set("path", path);
  q.set("profile_dir", state.activeProfile);
  Object.entries(p).forEach(([k, v]) => q.set(k, v));
  return `/api/image/preview?${q.toString()}`;
}

function openPreview(path) {
  $("previewModalName").textContent = path.split("/").pop();
  $("previewModalImg").src = fxQueryParams(path);
  $("previewModal").style.display = "flex";
}

function closePreview() {
  $("previewModal").style.display = "none";
  $("previewModalImg").src = "";
}

async function saveFxSettings() {
  try {
    await api("/api/logo/settings", {...fxParamsFromUI(),profile_dir:state.activeProfile});
  } catch (e) {
    log(`保存 Logo/水印设置失败：${e.message}`);
  }
}

let fxSaveTimer = null;
function saveFxSettingsDebounced() {
  clearTimeout(fxSaveTimer);
  fxSaveTimer = setTimeout(saveFxSettings, 900); // 输入停顿后自动持久化
}

function syncFxStateFromUI() {
  const num = (id) => { const el = $(id); return el ? Number(el.value) : null; };
  const ls = num("logoScale");
  const lo = num("logoOpacityNew");
  const lv = num("logoVPos");
  const lh = num("logoHPos");
  if (ls !== null) state.logo.scale = ls;
  if (lo !== null) state.logo.opacity = lo;
  if (lv !== null) state.logo.vpos = lv;
  if (lh !== null) state.logo.hpos = lh;
  const ws = num("watermarkScale");
  const wo = num("watermarkOpacity");
  if (ws !== null) state.watermark.scale = ws;
  if (wo !== null) state.watermark.opacity = wo;
  const wti = $("watermarkTextInput");
  if (wti) {
    state.watermark.text = wti.value;
    state.watermark.enabled = !!wti.value.trim();
  }
  const vals = [
    ["logoScaleVal", state.logo.scale + "%"],
    ["logoOpacityVal", state.logo.opacity + "%"],
    ["logoVPosVal", state.logo.vpos + "%"],
    ["logoHPosVal", state.logo.hpos + "%"],
    ["watermarkScaleVal", state.watermark.scale + "%"],
    ["watermarkOpacityVal", state.watermark.opacity + "%"],
  ];
  vals.forEach(([id, t]) => { const el = $(id); if (el) el.textContent = t; });
}

function scheduleFxUpdate() {
  syncFxStateFromUI();
  updateChecklist();
  clearTimeout(state.previewDebounce);
  state.previewDebounce = setTimeout(async () => {
    if (activeRightTab === "cover") updateCoverPreview();
    else updateFxPreview();
    await saveFxSettings();
    const current = $("previewModalImg").src;
    const match = current.match(/path=([^&]+)/);
    if (match && $("previewModal").style.display !== "none") {
      $("previewModalImg").src = fxQueryParams(decodeURIComponent(match[1]));
    }
  }, 400);
}

function renderLogoLibrary(items = []) {
  state.logoLibrary = items;
  const grid = $("logoLibraryGrid");
  if (!grid) return;
  if ($("logoLibraryCount")) $("logoLibraryCount").textContent = `${items.length}/10`;
  grid.innerHTML = items.length
    ? items.map((item) => `
      <div class="logo-library-item${item.path === state.logo.path ? " selected" : ""}" title="${escapeHtml(item.name || "")}">
        <button type="button" class="logo-library-pick" data-logo-pick="${escapeHtml(item.id)}">
          <img src="/api/image?path=${encodeURIComponent(item.path)}" alt="" loading="lazy" />
        </button>
        <button type="button" class="logo-library-del" data-logo-del="${escapeHtml(item.id)}" title="从素材库删除">×</button>
      </div>`).join("")
    : '<span class="muted">暂无保存的 LOGO，上传后会存到这里（最多 10 个）。</span>';
}

async function loadLogoLibrary() {
  try {
    const data = await api("/api/logo/library");
    renderLogoLibrary(data.items || []);
  } catch (error) {
    log(`读取 LOGO 素材库失败：${error.message}`);
  }
}

async function selectLogoFromLibrary(id) {
  const data = await api("/api/logo/library/select", { id, profile_dir: state.activeProfile });
  await loadFxSettings(state.activeProfile);
  updateChecklist();
  updateFxPreview();
  log(`已切换 LOGO：${String(data.path || "").split("/").pop()}`);
}

async function deleteLogoFromLibrary(id) {
  if (!confirm("从 LOGO 素材库删除这个 LOGO？正在使用它的账号会取消 LOGO 叠加。")) return;
  await api("/api/logo/library/delete", { id });
  await loadFxSettings(state.activeProfile);
  updateChecklist();
  updateFxPreview();
  log("已从素材库删除 LOGO。");
}

function uploadOverlay(kind, input) {
  const file = input.files?.[0];
  if (!file) return;
  const reader = new FileReader();
  reader.onload = async () => {
    try {
      const data = await api("/api/logo/upload", { kind, name: file.name, data_base64: reader.result, profile_dir:state.activeProfile });
      if (kind === "logo") {
        state.logo.enabled = true;
        state.logo.path = data.path;
        const d = $("logoDrop");
        if (d) { d.classList.add("has-file"); d.querySelector("b").textContent = "已加载 LOGO：" + file.name; }
      } else {
        state.watermark.path = data.path;
      }
      await saveFxSettings();
      if (kind === "logo") await loadLogoLibrary();
      updateChecklist();
      updateFxPreview(); // 上传成功立即刷新右栏实时预览（LOGO/水印 tab）
      log(`${kind === "logo" ? "Logo" : "水印"}已上传：${data.path}`);
    } catch (e) {
      log(`上传失败：${e.message}`);
    }
  };
  reader.readAsDataURL(file);
}

async function loadFxSettings(expectedProfile = state.activeProfile) {
  const origin = expectedProfile || state.activeProfile;
  const requestId = ++state.fxLoadId;
  try {
    const data = await api(`/api/logo/settings?profile_dir=${encodeURIComponent(origin)}`);
    if (requestId !== state.fxLoadId || origin !== state.activeProfile) return;
    const s = data.settings || {};
    state.logo.enabled = !!s.logo_enabled;
    state.logo.path = s.logo_path || "";
    state.watermark.text = s.watermark_text || "";
    state.watermark.path = s.watermark_path || "";
    state.watermark.enabled = !!s.watermark_enabled;
    const setVal = (id, v) => { const el = $(id); if (el && v != null) el.value = v; };
    setVal("watermarkTextInput", state.watermark.text);
    if (s.watermark_text) {
      state.watermark.text = s.watermark_text;
      state.watermark.enabled = true;
      setVal("watermarkTextInput", s.watermark_text);
    } else if (s.watermark_path) {
      state.watermark.path = s.watermark_path; // 旧 PNG 水印仅保留路径，不再启用
    }
    state.logo.scale = s.logo_scale ?? 18;
    state.logo.opacity = s.logo_opacity ?? 100;
    const pos = String(s.logo_position || "").match(/^([\d.]+)%,([\d.]+)%$/);
    const anchors = {tl:[8,8],tc:[8,50],tr:[8,92],ml:[50,8],center:[50,50],mr:[50,92],bl:[92,8],bc:[92,50],br:[92,92]};
    [state.logo.vpos, state.logo.hpos] = pos ? [Number(pos[1]),Number(pos[2])] : (anchors[s.logo_position] || [92,92]);
    state.watermark.scale = s.watermark_scale ?? 120;
    state.watermark.opacity = s.watermark_opacity ?? 40;
    setVal("logoScale", state.logo.scale);
    setVal("logoOpacityNew", state.logo.opacity);
    setVal("logoVPos", state.logo.vpos);
    setVal("logoHPos", state.logo.hpos);
    setVal("watermarkScale", state.watermark.scale);
    setVal("watermarkOpacity", state.watermark.opacity);
    setVal("collageThreshold", s.collage_threshold ?? 4);
    syncFxStateFromUI();
    const drop = $("logoDrop");
    if (drop) {
      drop.classList.toggle("has-file", Boolean(state.logo.path));
      const label = drop.querySelector("b");
      if (label) {
        label.textContent = state.logo.path
          ? "已加载 LOGO：" + state.logo.path.split("/").pop()
          : "拖入或点击上传 LOGO PNG";
      }
    }
    await loadLogoLibrary();
  } catch (e) {
    /* 首次无设置，用默认值 */
  }
}

async function makeCollage() {
  // 新版拼图请使用右侧「封面拼图」功能区（拖拽/缩放/对调）。
  log("请使用右侧「封面拼图」功能，旧版拼图入口已下线。");
}

// ============================================================
// 拼图编辑器（2x2 / 3x3）
// ============================================================

const collage = {
  type: "2x2",
  cells: [], // 每项：{ path, scale, dx, dy }，空格为 null
  selected: -1,
};

const collageMeta = {}; // path -> {w, h} 原图尺寸

function collageN() {
  return collage.type === "3x3" ? 3 : 2;
}

function initCollage(type = "2x2") {
  collage.type = type;
  const n = collageN();
  $("collageAutoFillBtn").textContent = `一键填入前 ${n*n} 张`;
  collage.cells = Array.from({ length: n * n }, () => null);
  collage.selected = -1;
  document.querySelectorAll("[data-ctype]").forEach((b) => {
    b.classList.toggle("selected", b.dataset.ctype === type);
  });
  renderCollage();
}

function cellHtml(cell, i) {
  if (!cell) {
    return `<div class="collage-cell empty" data-ccell="${i}"><span>拖图到这里</span></div>`;
  }
  return `
    <div class="collage-cell${collage.selected === i ? " selected" : ""}" data-ccell="${i}">
      <img src="${imageUrl(cell.path)}" alt="" draggable="false"
        style="transform: translate(${cell.dx}%, ${cell.dy}%) scale(${cell.scale})" />
    </div>`;
}

// 一键填入：按顺序填入图片列表前 n×n 张（跳过已排除），空格留白合成
function autoFillCollage() {
  if (!state.current) {
    log("请先推荐/选择一组素材。");
    return;
  }
  const n = collageN();
  const imgs = (state.current.selected_images || [])
    .filter((p) => !state.excluded.has(p))
    .slice(0, n * n);
  if (!imgs.length) {
    log("没有可用图片。");
    return;
  }
  for (let i = 0; i < n * n; i++) {
    collage.cells[i] = i < imgs.length ? { path: imgs[i], scale: 1, dx: 0, dy: 0 } : null;
    if (collage.cells[i]) loadImageMeta(imgs[i]).catch(() => {});
  }
  renderCollage();
  log(
    imgs.length < n * n
      ? `已一键填入前 ${imgs.length} 张，剩余 ${n * n - imgs.length} 格留空（合成时白底填充）。`
      : `已一键填入前 ${imgs.length} 张，拖动对调或滚轮缩放微调即可。`,
  );
}

function renderCollage() {
  const editor = $("collageEditor");
  const n = collageN();
  editor.className = "collage-editor";
  editor.style.gridTemplateColumns = `repeat(${n}, 1fr)`;
  editor.style.gridTemplateRows = `repeat(${n}, 1fr)`;
  editor.innerHTML = collage.cells.map((cell, i) => cellHtml(cell, i)).join("");
  bindCollageCells();
}

// 增量更新单个格子（放入/替换/删除/对调），避免整宫格重建导致图片重载闪烁
function renderCell(idx) {
  const editor = $("collageEditor");
  const old = editor.querySelector(`[data-ccell="${idx}"]`);
  if (!old) {
    renderCollage();
    return;
  }
  const wrap = document.createElement("div");
  wrap.innerHTML = cellHtml(collage.cells[idx], idx);
  const fresh = wrap.firstElementChild;
  old.replaceWith(fresh);
  bindCollageCells();
}

function loadImageMeta(path) {
  if (collageMeta[path]) return Promise.resolve(collageMeta[path]);
  return new Promise((resolve, reject) => {
    const im = new Image();
    im.onload = () => {
      collageMeta[path] = { w: im.naturalWidth, h: im.naturalHeight };
      resolve(collageMeta[path]);
    };
    im.onerror = () => reject(new Error("图片加载失败"));
    im.src = imageUrl(path);
  });
}

// cover 后图片在格内的基础宽高（相对格子宽高比）
async function coverBase(path) {
  const m = await loadImageMeta(path);
  const k = Math.max(1 / m.w, 1 / m.h); // 格子按 1x1 归一化
  return { bw: m.w * k, bh: m.h * k };
}

function clampPan(cellIdx) {
  const cell = collage.cells[cellIdx];
  const el = document.querySelector(`[data-ccell="${cellIdx}"]`);
  if (!cell || !el) return;
  const rect = el.getBoundingClientRect();
  if (!rect.width) return;
  // 异步拿 cover 尺寸：用缓存，没有则跳过 clamp
  const m = collageMeta[cell.path];
  if (!m) return;
  const k = Math.max(rect.width / m.w, rect.height / m.h);
  const bw = (m.w * k) / rect.width; // 相对格子宽
  const bh = (m.h * k) / rect.height;
  const xMax = ((bw * cell.scale - 1) / 2) * 100;
  const yMax = ((bh * cell.scale - 1) / 2) * 100;
  cell.dx = Math.max(-xMax, Math.min(xMax, cell.dx));
  cell.dy = Math.max(-yMax, Math.min(yMax, cell.dy));
}

// 只更新某格图片的 transform（缩放/平移零重建、零闪烁）
function applyCellTransform(idx) {
  const c = collage.cells[idx];
  const im = document.querySelector(`[data-ccell="${idx}"] img`);
  if (c && im) im.style.transform = `translate(${c.dx}%, ${c.dy}%) scale(${c.scale})`;
}

function bindCollageCells() {
  const editor = $("collageEditor");
  editor.querySelectorAll(".collage-cell").forEach((cellEl) => {
    if (cellEl.dataset.bound) return; // 增量更新时防止重复绑定事件
    cellEl.dataset.bound = "1";
    const idx = Number(cellEl.dataset.ccell);

    // 单击选中
    cellEl.addEventListener("click", () => {
      collage.selected = idx;
      document.querySelectorAll(".collage-cell").forEach((el) => el.classList.remove("selected"));
      cellEl.classList.add("selected");
    });

    // 从左栏拖入（HTML5 DnD）：dropEffect 必须与 dragstart 兼容，否则浏览器禁止 drop
    cellEl.addEventListener("dragover", (e) => {
      e.preventDefault();
      e.dataTransfer.dropEffect = "move";
      cellEl.classList.add("drag-over");
    });
    cellEl.addEventListener("dragleave", () => cellEl.classList.remove("drag-over"));
    cellEl.addEventListener("drop", (e) => {
      e.preventDefault();
      e.stopPropagation();
      cellEl.classList.remove("drag-over");
      const src = dragSrcPath || e.dataTransfer.getData("text/plain");
      if (!src) return;
      collage.cells[idx] = { path: src, scale: 1, dx: 0, dy: 0 };
      if (collage.selected < 0) collage.selected = idx;
      loadImageMeta(src).catch(() => {});
      renderCell(idx);
      log("图片已放入宫格。");
    });

    // 右键菜单：放大 / 缩小 / 删除此图 / 清空画布
    cellEl.addEventListener("contextmenu", (e) => {
      e.preventDefault();
      openCollageMenu(e.clientX, e.clientY, idx);
    });

    // 滚轮缩放：只改 transform，不重建 DOM（丝滑无闪烁）
    cellEl.addEventListener(
      "wheel",
      (e) => {
        const c = collage.cells[idx];
        if (!c) return;
        e.preventDefault();
        collage.selected = idx;
        const next = Math.min(3, Math.max(1, c.scale * (e.deltaY < 0 ? 1.08 : 0.93)));
        c.scale = Math.round(next * 100) / 100;
        clampPan(idx);
        applyCellTransform(idx);
      },
      { passive: false },
    );

    // mousedown：格内平移 / 格间对调
    cellEl.addEventListener("mousedown", (e) => {
      if (e.button !== 0) return;
      const c = collage.cells[idx];
      if (!c) return;
      e.preventDefault();
      collage.selected = idx;
      document.querySelectorAll(".collage-cell").forEach((el) => el.classList.remove("selected"));
      cellEl.classList.add("selected");

      const pan0 = { dx: c.dx, dy: c.dy };
      const rect0 = cellEl.getBoundingClientRect();
      let mode = "pending";
      let hoverIdx = -1;

      const cellAtPoint = (x, y) => {
        const el = document.elementFromPoint(x, y);
        const cc = el?.closest?.(".collage-cell");
        return cc ? Number(cc.dataset.ccell) : -1;
      };

      const onMove = (ev) => {
        if (mode === "pending") {
          const over = cellAtPoint(ev.clientX, ev.clientY);
          if (over !== idx) {
            mode = "swap";
          } else if (Math.abs(ev.clientX - e.clientX) + Math.abs(ev.clientY - e.clientY) > 3) {
            mode = "pan";
          }
        }
        if (mode === "pan") {
          // 1:1 手感：鼠标 1px = 图 1px（考虑 scale）
          c.dx = pan0.dx + ((ev.clientX - e.clientX) / rect0.width / c.scale) * 100;
          c.dy = pan0.dy + ((ev.clientY - e.clientY) / rect0.height / c.scale) * 100;
          clampPan(idx);
          const im = cellEl.querySelector("img");
          if (im) im.style.transform = `translate(${c.dx}%, ${c.dy}%) scale(${c.scale})`;
        } else if (mode === "swap") {
          const over = cellAtPoint(ev.clientX, ev.clientY);
          if (over !== hoverIdx) {
            document.querySelectorAll(".collage-cell").forEach((el) => el.classList.remove("swap-target"));
            hoverIdx = over;
            if (hoverIdx >= 0 && hoverIdx !== idx) {
              document.querySelector(`[data-ccell="${hoverIdx}"]`)?.classList.add("swap-target");
            }
          }
        }
      };

      const onUp = (ev) => {
        document.removeEventListener("mousemove", onMove);
        document.removeEventListener("mouseup", onUp);
        document.querySelectorAll(".collage-cell").forEach((el) => el.classList.remove("swap-target"));
        if (mode === "swap") {
          const target = cellAtPoint(ev.clientX, ev.clientY);
          if (target >= 0 && target !== idx && collage.cells[target]) {
            // 对调图片及其缩放/位置（显式临时变量，避免引用歧义）
            const beforeA = collage.cells[idx];
            const beforeB = collage.cells[target];
            collage.cells[target] = beforeA;
            collage.cells[idx] = beforeB;
            const afterA = collage.cells[idx];
            const afterB = collage.cells[target];
            log(
              `对调 ${idx}⇄${target}：前 ${beforeA.path.split("/").pop()} / ${beforeB.path.split("/").pop()}` +
                ` → 后 ${afterA.path.split("/").pop()} / ${afterB.path.split("/").pop()}`,
            );
            renderCell(idx);
            renderCell(target);
          }
          // 未发生对调时无 DOM 变更，无需重绘
        }
        // pan 模式下样式已实时更新，无需重绘
      };

      document.addEventListener("mousemove", onMove);
      document.addEventListener("mouseup", onUp);
    });
  });
}

// 拼图右键菜单
function closeCollageMenu() {
  $("collageCtxMenu")?.remove();
}

function openCollageMenu(x, y, idx) {
  closeCollageMenu();
  const c = collage.cells[idx];
  const menu = document.createElement("div");
  menu.id = "collageCtxMenu";
  menu.className = "collage-ctx-menu";
  menu.innerHTML = `
    <button data-act="zoomin" ${c ? "" : "disabled"}>放大</button>
    <button data-act="zoomout" ${c ? "" : "disabled"}>缩小</button>
    <button data-act="remove" ${c ? "" : "disabled"}>删除此图</button>
    <button data-act="clear">清空画布</button>
  `;
  document.body.appendChild(menu);
  // 防止溢出屏幕
  const rect = menu.getBoundingClientRect();
  menu.style.left = `${Math.min(x, window.innerWidth - rect.width - 8)}px`;
  menu.style.top = `${Math.min(y, window.innerHeight - rect.height - 8)}px`;

  menu.addEventListener("click", (e) => {
    const act = e.target.closest("button")?.dataset.act;
    if (!act) return;
    const cell = collage.cells[idx];
    if (act === "zoomin" && cell) {
      cell.scale = Math.min(3, Math.round(cell.scale * 1.15 * 100) / 100);
      clampPan(idx);
      applyCellTransform(idx);
    } else if (act === "zoomout" && cell) {
      cell.scale = Math.max(1, Math.round((cell.scale / 1.15) * 100) / 100);
      clampPan(idx);
      applyCellTransform(idx);
    } else if (act === "remove" && cell) {
      collage.cells[idx] = null;
      if (collage.selected === idx) collage.selected = -1;
      renderCell(idx);
      log(`已删除宫格 ${idx + 1} 的图片。`);
    } else if (act === "clear") {
      initCollage(collage.type);
      log("画布已清空。");
    }
    closeCollageMenu();
  });
}

// 任意点击 / Esc / 滚动关闭右键菜单
document.addEventListener("click", (e) => {
  if (!e.target.closest?.("#collageCtxMenu")) closeCollageMenu();
});
document.addEventListener("contextmenu", (e) => {
  if (!e.target.closest?.(".collage-cell")) closeCollageMenu();
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") closeCollageMenu();
});

// 确认拼图：canvas 按编辑效果合成，保存到素材文件夹并插入封面
async function confirmCollage() {
  const n = collageN();
  const empty = collage.cells.filter(Boolean).length;
  if (!empty) {
    throw new Error("画布是空的，请先放入图片");
  }
  log(`正在合成拼图（${empty} 格有图${empty < n * n ? `，${n * n - empty} 格白底` : ""}）…`);
  const CELL_W = 750; // 每格 3:4（小红书封面竖版比例）
  const CELL_H = 1000;
  const canvas = document.createElement("canvas");
  canvas.width = n * CELL_W;
  canvas.height = n * CELL_H;
  const ctx = canvas.getContext("2d");
  ctx.fillStyle = "#ffffff";
  ctx.fillRect(0, 0, canvas.width, canvas.height);

  for (let i = 0; i < collage.cells.length; i++) {
      const c = collage.cells[i];
      const col = i % n;
      const row = Math.floor(i / n);
      if (!c) continue; // 空格保留白底
      const im = new Image();
    await new Promise((res, rej) => {
      im.onload = res;
      im.onerror = () => rej(new Error("合成时图片加载失败"));
      im.src = imageUrl(c.path);
    });
    // cover 到 3:4 格
    const k = Math.max(CELL_W / im.naturalWidth, CELL_H / im.naturalHeight);
    const dw0 = im.naturalWidth * k;
    const dh0 = im.naturalHeight * k;
    const dw = dw0 * c.scale;
    const dh = dh0 * c.scale;
    const x = (CELL_W - dw) / 2 + (c.dx / 100) * CELL_W;
    const y = (CELL_H - dh) / 2 + (c.dy / 100) * CELL_H;
    ctx.save();
    ctx.beginPath();
    ctx.rect(col * CELL_W, row * CELL_H, CELL_W, CELL_H);
    ctx.clip();
    ctx.drawImage(im, col * CELL_W + x, row * CELL_H + y, dw, dh);
    ctx.restore();
  }

  const blob = await new Promise((res) => canvas.toBlob(res, "image/jpeg", 0.92));
  const dataUrl = await new Promise((res) => {
    const reader = new FileReader();
    reader.onload = () => res(reader.result);
    reader.readAsDataURL(blob);
  });

  const label = n === 2 ? "四宫格" : "九宫格";
  const d = new Date();
  const stamp =
    `${d.getFullYear()}${String(d.getMonth() + 1).padStart(2, "0")}${String(d.getDate()).padStart(2, "0")}` +
    `-${String(d.getHours()).padStart(2, "0")}${String(d.getMinutes()).padStart(2, "0")}`;
  const filename = `${label}_${stamp}.jpg`;
  const saved = await api("/api/save-generated", {
    data_base64: dataUrl,
    folder: state.current.path,
    filename,
  });

  // 插入为第一张（封面）
  invalidateCopies();
  state.current.selected_images = [saved.path, ...state.current.selected_images.filter((p) => p !== saved.path)];
  renderThumbStrip(state.current.selected_images);
  switchRightTab("cover");
  updateCoverPreview(saved.path);
  updateChecklist();
  log(`拼图已确认：${saved.path}，已设为封面。可点类型按钮重新制作新拼图。`);
}

// ---------- 视图切换 / 导航 ----------

const WORKSPACE_VIEWS = ["publish", "records", "settings", "profile", "automation", "copySettings", "hot"];

function showView(name, hostingQueue = false) {
  if (window.platformWorkspace?.active && name === "publish") { window.platformWorkspace.show(); return; }
  if (window.platformWorkspace?.active && name === "records") { window.platformWorkspace.history(); return; }
  if (window.platformWorkspace?.active) {
    if (window.platformWorkspace.busy) return;
    window.platformWorkspace.select("xhs");
  }
  $("appShell").classList.toggle("automation-view", name === "automation" || name === "copySettings");
  WORKSPACE_VIEWS.forEach((v) => {
    const el = $(`page${v[0].toUpperCase()}${v.slice(1)}`);
    if (el) el.style.display = v === name ? "" : "none";
  });
  $("bottomBar").hidden = name !== "publish" || state.publishScope === "host";
  document.querySelectorAll("[data-nav], #openHostingQueue").forEach((el) => {
    const selected = hostingQueue ? el.id === "openHostingQueue" : el.dataset.nav === name;
    el.classList.toggle("active", selected);
    if (selected) el.setAttribute("aria-current", "page");
    else el.removeAttribute("aria-current");
  });
  const main = document.querySelector(".main-area");
  if (main) main.scrollTop = 0;
  if (name === "automation") window.loadAutomation?.();
  if (name === "copySettings" && !state.restoringAccount) window.copySettings?.open();
  if (name === "settings") window.distributionUI?.load();
}

function handleNav(target) {
  if (WORKSPACE_VIEWS.includes(target)) {
    showView(target);
    if (target === "hot" && !$("hotKeyword").value) useProfileHotKeyword();
  } else if (target === "follow") {
    log("「关注账号热度笔记」正在接入官方数据，当前版本先占位。");
  }
}

function useProfileHotKeyword() {
  const profile = state.profiles.get(state.activeProfile) || {};
  const keywords = String(profile.manual_keywords || profile.track || profile.positioning || "").trim();
  $("hotKeyword").value = keywords.split(/[，,、\n]/).map(s => s.trim()).find(Boolean) || "";
  $("hotStatus").textContent = $("hotKeyword").value ? "已使用当前账号保存的关键词，可修改后搜索。" : "当前账号尚未保存关键词，请手动输入或先保存账号画像。";
}

// ---------- 三栏拖拽分栏 ----------

const PANE_KEY = "xhs_pane_widths_v1";
const paneLimits = {
  left: [150, 420],
  right: [260, 540],
};
let paneWidths = { left: 216, right: 320, collapsed: false };

function savePaneWidths() {
  try { localStorage.setItem(PANE_KEY, JSON.stringify(paneWidths)); } catch (e) {}
}

function applyPaneWidths() {
  const shell = $("appShell");
  const lw = paneWidths.collapsed ? 0 : paneWidths.left;
  shell.style.setProperty("--auto-sidebar-width", `${lw}px`);
  shell.style.gridTemplateColumns = `${lw}px ${paneWidths.collapsed ? 0 : 6}px minmax(0,1fr) 6px ${paneWidths.right}px`;
  $("resizerLeft").style.display = paneWidths.collapsed ? "none" : "";
  $("sidebarExpand").style.display = paneWidths.collapsed ? "" : "none";
}

function initResizers() {
  try {
    const saved = JSON.parse(localStorage.getItem(PANE_KEY) || "null");
    if (saved && Number(saved.left) && Number(saved.right)) paneWidths = saved;
  } catch (e) {}
  applyPaneWidths();

  document.querySelectorAll(".resizer").forEach((handle) => {
    handle.addEventListener("mousedown", (e) => {
      e.preventDefault();
      const which = handle.dataset.resize;
      const startX = e.clientX;
      const startW = paneWidths[which];
      const [min, max] = paneLimits[which];
      document.body.style.cursor = "col-resize";
      document.body.style.userSelect = "none";

      const onMove = (ev) => {
        const delta = ev.clientX - startX;
        const next = which === "left" ? startW + delta : startW - delta;
        paneWidths[which] = Math.min(max, Math.max(min, next));
        applyPaneWidths();
      };
      const onUp = () => {
        document.removeEventListener("mousemove", onMove);
        document.removeEventListener("mouseup", onUp);
        document.body.style.cursor = "";
        document.body.style.userSelect = "";
        savePaneWidths();
      };
      document.addEventListener("mousemove", onMove);
      document.addEventListener("mouseup", onUp);
    });
  });

  // 左栏收起 / 展开
  $("sidebarToggle").addEventListener("click", () => {
    paneWidths.collapsed = true;
    applyPaneWidths();
    savePaneWidths();
  });
  $("sidebarExpand").addEventListener("click", () => {
    paneWidths.collapsed = false;
    applyPaneWidths();
    savePaneWidths();
  });
}

// ---------- 批量计划条联动 ----------

function currentPlanItem() {
  if (!state.queuePreview) return null;
  return state.queue.find((q) => String(q.id) === String(state.queuePreview.id) && q.status === "draft") || null;
}

async function generatePlanQueue(copyMode = "", skipConfirm = false) {
  const total = Math.min(45, Math.max(1, Number($("planTotal").value || 1)));
  const daily = Math.min(5, Math.max(1, Number($("dailyLimit").value || 1)));
  const root = String(state.batchRootPath || $("batchFolderPath")?.value || state.current?.materialRoot || $("rootPath")?.value || "").trim();
  if (!root) throw new Error("请先在批量发布设置里选择素材文件夹");
  const keyword = String($("batchKeyword")?.value || "").trim();
  const mode = copyMode || ($("batchAiCopyChk")?.checked === false ? "manual" : "ai");
  if (!skipConfirm && !confirm(`从素材文件夹生成 ${total} 条待确认队列（每天 ${daily} 条）？${keyword ? `\n只加载文件夹名包含“${keyword}”的素材。` : ""}\n生成后需要逐条确认或批量确认，未确认的不会发布。`)) return;
  const button = $("planGenerateBtn");
  const idleLabel = button.textContent;
  button.disabled = true;
  button.textContent = `正在生成 ${total} 条…`;
  applyAiCopyMode(mode === "ai", { persist: false });
  log(`正在从素材文件夹生成 ${total} 条队列${keyword ? `（素材筛选：${keyword}）` : ""}，素材多时需要一点时间，请稍候…`);
  try {
    const selection = state.folderOrder === "latest" ? "latest" : "ordered";
    const data = await api("/api/plan/generate", { profile_dir: state.activeProfile, total, daily, root_path: root, copy_mode: mode, keyword, selection });
    const created = data.created.length;
    log(created < total
      ? `本次实际生成 ${created} 条队列（请求 ${total} 条）：可能是可用素材组不足，或发布时间已被现有任务占用。点编号可跳转，逐条确认后发布。`
      : `已生成 ${created} 条待确认队列：绿色=已确认，红色=待确认。点编号可跳转，点「确认本条，下一条」逐条确认。`);
    await loadQueue(state.activeProfile);
    const first = state.queue.findIndex((q) => String(q.id) === String(data.created[0]));
    if (first >= 0) loadQueueItem(first);
  } finally {
    button.disabled = false;
    button.textContent = idleLabel;
    updatePlanBar();
  }
}

function planFieldsFromUi() {
  return {
    title: $("titleInput").value.trim(),
    content: $("contentInput").value.trim(),
    tags: $("tagsInput").value.split(/[#\s]+/).filter(Boolean),
    visibility: $("visibility").value,
    album: $("defaultAlbum").value.trim(),
    location: $("defaultLocation").value.trim(),
    original: $("originalChk").checked,
    shooting_date: $("shootingDate").value.trim(),
    mentions: $("mentionsInput").value.split(/\n+/).map((s) => s.trim()).filter(Boolean),
    ai_copy: $("aiCopyChk")?.checked !== false,
  };
}

async function confirmCurrentPlanItem() {
  const item = currentPlanItem();
  if (!item) throw new Error("请先点队列编号回看一条待审核的队列");
  const fields = planFieldsFromUi();
  if (!fields.title || !fields.content) {
    throw new Error("标题和正文不能为空；不用 AI 文案时请自己填写后再确认");
  }
  const confirmedId = item.id;
  await api("/api/plan/update", { profile_dir: state.activeProfile, id: confirmedId, fields });
  await api("/api/plan/confirm", { profile_dir: state.activeProfile, id: confirmedId });
  await loadQueue(state.activeProfile);
  const confirmedPosition = queueDisplayPosition(confirmedId);
  const confirmedIndex = state.queue.findIndex((q) => String(q.id) === String(confirmedId));
  let nextIndex = -1;
  for (let offset = 0; offset < state.queue.length; offset += 1) {
    const index = (Math.max(confirmedIndex, 0) + offset + (confirmedIndex >= 0 ? 1 : 0)) % state.queue.length;
    const candidate = state.queue[index];
    if (candidate?.status === "draft" && !candidate.payload?.reviewed) {
      nextIndex = index;
      break;
    }
  }
  if (nextIndex >= 0) {
    const nextPosition = queueDisplayPosition(state.queue[nextIndex]?.id);
    loadQueueItem(nextIndex);
    log(`队列第 ${confirmedPosition >= 0 ? confirmedPosition + 1 : confirmedIndex + 1} 条已保存并确认，已跳到第 ${nextPosition >= 0 ? nextPosition + 1 : nextIndex + 1} 条。`);
    return;
  }
  if (confirmedIndex >= 0) loadQueueItem(confirmedIndex);
  log(`队列第 ${confirmedPosition >= 0 ? confirmedPosition + 1 : confirmedIndex + 1} 条已保存并确认；本批队列已全部确认，可以点「开始按队列发布」。`);
}

async function saveCurrentPlanFields() {
  const item = currentPlanItem();
  if (!item) return false;
  const fields = planFieldsFromUi();
  if (!fields.title || !fields.content) {
    throw new Error("标题和正文不能为空；不用 AI 文案时请自己填写后再确认");
  }
  await api("/api/plan/update", { profile_dir: state.activeProfile, id: item.id, fields });
  return true;
}

async function confirmAllPlanItems() {
  if (await saveCurrentPlanFields()) {
    await loadQueue(state.activeProfile);
  }
  const pending = state.queue.filter((q) => q.status === "draft" && !q.payload?.reviewed);
  const ids = pending
    .filter((q) => String(q.payload?.title || "").trim() && String(q.payload?.content || "").trim())
    .map((q) => q.id);
  if (!ids.length) throw new Error("队列里还没有填写标题和正文的草稿，请逐条编辑并保存后再批量确认");
  const blank = pending.length - ids.length;
  const note = blank ? `\n另有 ${blank} 条空白草稿会跳过，需要逐条填写后再确认。` : "";
  if (!confirm(`批量确认 ${ids.length} 条队列？确认后才会进入发布。${note}`)) return;
  await api("/api/plan/confirm", { profile_dir: state.activeProfile, ids });
  await loadQueue(state.activeProfile);
  log(`已批量确认 ${ids.length} 条队列${blank ? `，跳过 ${blank} 条空白草稿` : ""}。`);
}

async function runPlanQueue() {
  const drafts = state.queue.filter((q) => q.status === "draft");
  const ready = drafts.filter((q) => q.payload?.reviewed).length;
  if (!ready) throw new Error("还没有已确认的队列，请先逐条确认或批量确认");
  const pending = drafts.length - ready;
  const message = pending
    ? `开始按队列发布？本次只发布已确认的 ${ready} 条。\n还有 ${pending} 条未确认，会保留在队列里，下次打开软件会提醒你继续处理。`
    : `开始按队列发布？共 ${ready} 条。\n软件会逐条填入并使用小红书定时发布，每条之间随机间隔 8–20 分钟。`;
  if (!confirm(message)) return;
  const data = await api("/api/plan/run", { profile_dir: state.activeProfile });
  log(`已启动 ${data.started} 条队列${pending ? `，另有 ${pending} 条未确认已保留` : ""}。正在按 8–20 分钟随机间隔逐条提交，请不要关闭浏览器。`);
  await loadQueue(state.activeProfile);
}

function updatePlanBar() {
  const total = Math.min(45, Math.max(1, Number($("planTotal").value || 1)));
  const perDay = Math.min(5, Math.max(1, Number($("dailyLimit").value || 1)));
  $("planTotal").value = String(total);
  $("dailyLimit").value = String(perDay);
  $("planDays").textContent = Math.ceil(total / perDay);
  const drafts = state.queue.filter(q => q.status === "draft");
  const pending = drafts.filter(q => !q.payload?.reviewed).length;
  $("planProgress").textContent = drafts.filter(q => q.payload?.reviewed).length;
  $("planTotalView").textContent = drafts.length || total;
  $("planPendingView").textContent = `待确认 ${pending} 条`;
  $("planGenerateBtn").textContent = `生成 ${total} 条队列`;
}

function showMedia(kind) {
  const isImage = kind === "image";
  $("rightPanel")?.classList.toggle("show-video", !isImage);
  $("imagePanel").firstElementChild.style.display = isImage ? "" : "none";
  $("videoPanel").style.display = isImage ? "none" : "";
  $("xhsAllowCopyChk").closest("label").style.display = isImage ? "" : "none";
  $("mediaTabImage").classList.toggle("active", isImage);
  $("mediaTabVideo").classList.toggle("active", !isImage);
}

let activeRightTab = "cover"; // 当前右栏 tab，防止预览图抢占拼图区

// ---------- Logo / 水印实时预览 ----------
// 底图=第一张图（保持真实宽高比），滑杆调整即时叠加，所见即所得
function firstUsableImage() {
  if (!state.current) return null;
  return (state.current.selected_images || []).find((p) => !state.excluded.has(p)) || null;
}

// 显式计算图片显示尺寸：显示比例严格等于原图比例。
// 尺寸有固定上限（宽 420 / 高 560）：右栏拉得再宽，预览图到上限就不再变大，
// 多余空间留白；拉窄时等比缩小。比例永远恒等于原图，绝不变形。
function applyExplicitSize(img, maxH = 560, maxWCAP = 420) {
  const fit = () => {
    const nw = img.naturalWidth;
    const nh = img.naturalHeight;
    if (!nw || !nh) return;
    const parent = img.closest(".right-preview") || img.parentElement;
    const maxW = Math.min(Math.max(1, ((parent && parent.clientWidth) || 420) - 14), maxWCAP);
    const k = Math.min(maxW / nw, maxH / nh); // 等比缩放，比例恒等于原图
    img.style.width = `${Math.round(nw * k)}px`;
    img.style.height = `${Math.round(nh * k)}px`;
    img.style.maxWidth = "none";
    img.style.maxHeight = "none";
  };
  fit();
  if (img.__fitRO) img.__fitRO.disconnect();
  const host = img.closest(".right-preview") || img.parentElement || document.body;
  const ro = new ResizeObserver(fit);
  ro.observe(host);
  img.__fitRO = ro;
}

function updateFxPreview() {
  if (!["watermark", "logo"].includes(activeRightTab)) return;
  const first = firstUsableImage();
  const box = $("fxPreviewBox");
  const base = $("fxBaseImg");
  $("fxWatermarkLayer").style.display = "none";
  $("fxLogoLayer").style.display = "none";
  if (!first) { box.style.display = "none"; return; }
  box.style.display = "";
  box.style.aspectRatio = "";
  const url = fxQueryParams(first);
  if (base.getAttribute("src") !== url) {
    $("fxHint").textContent = "正在合成实际发布效果…";
    base.onload = () => { applyExplicitSize(base); $("fxHint").textContent = "与发布图片使用相同合成规则"; };
    base.onerror = () => { $("fxHint").textContent = "预览加载失败，请重试"; };
    base.src = url;
  } else applyExplicitSize(base);
}

function switchRightTab(tab) {
  activeRightTab = tab;
  $("rightPreview")?.classList.toggle("collage-mode", tab === "collage");
  document.querySelectorAll("[data-rtab]").forEach((b) => b.classList.toggle("active", b.dataset.rtab === tab));
  document.querySelectorAll(".right-controls").forEach((c) => {
    c.style.display = c.dataset.rc === tab ? "" : "none";
  });
  const imgEl = $("coverPreviewImg");
  const ph = $("previewPlaceholder");
  const collageEditor = $("collageEditor");
  const fxBox = $("fxPreviewBox");
  if (tab === "collage") {
    if (imgEl) imgEl.style.display = "none";
    if (ph) ph.style.display = "none";
    if (fxBox) fxBox.style.display = "none";
    if (collageEditor) collageEditor.style.display = "grid";
  } else if (tab === "watermark" || tab === "logo") {
    if (collageEditor) collageEditor.style.display = "none";
    if (imgEl) imgEl.style.display = "none";
    if (ph) ph.style.display = "none";
    updateFxPreview();
  } else {
    if (collageEditor) collageEditor.style.display = "none";
    if (fxBox) fxBox.style.display = "none";
    updateCoverPreview();
  }
}

function setPublishScope(scope) {
  state.publishScope = scope === "batch" ? "batch" : (scope === "host" ? "host" : "single");
  $("publishScopeSingle")?.classList.toggle("active", state.publishScope === "single");
  $("publishScopeBatch")?.classList.toggle("active", state.publishScope === "batch");
  $("publishScopeHost")?.classList.toggle("active", state.publishScope === "host");
  if ($("planBar")) $("planBar").hidden = state.publishScope !== "batch";
  if ($("hostPanel")) $("hostPanel").hidden = state.publishScope !== "host";
  const isHost = state.publishScope === "host";
  // 自动托管模式下隐藏图片编辑器和底部发布按钮，避免误操作；托管由面板自己的按钮控制。
  if ($("bottomBar")) $("bottomBar").hidden = isHost;
  const imagePanel = $("imagePanel");
  if (imagePanel) imagePanel.style.display = isHost ? "none" : "";
  const videoTab = $("mediaTabVideo");
  if (videoTab) {
    videoTab.disabled = state.publishScope === "batch" || isHost;
    videoTab.title = videoTab.disabled ? "视频批量或托管请进入多平台文件夹分发" : "";
  }
  if (state.publishScope === "batch") {
    showMedia("image");
    if ($("batchFolderPath") && !$("batchFolderPath").value) {
      const folder = state.batchRootPath || $("rootPath")?.value || "";
      $("batchFolderPath").value = folder;
      $("batchFolderPath").title = folder;
    }
    updatePlanBar();
    syncBatchFolderPreview();
    loadQueue(state.activeProfile).catch((e) => log(e.message));
  } else if (isHost) {
    showMedia("image");
    syncHostFolderPreview();
    window.loadHost?.(true);
  } else if (state.queuePreview) {
    leaveQueuePreview();
  }
  renderQueue();
  updatePublishButtonLabel();
}

async function chooseBatchFolder() {
  const isCurrent = accountGuard();
  const chosen = await api("/api/choose-folder", {});
  if (!isCurrent() || !chosen.path) return;
  state.batchRootPath = chosen.path;
  $("rootPath").value = chosen.path;
  if ($("batchFolderPath")) {
    $("batchFolderPath").value = chosen.path;
    $("batchFolderPath").title = chosen.path;
  }
  await saveConfig();
  if (!isCurrent()) return;
  syncBatchFolderPreview();
  log(`批量发布素材文件夹已选择：${chosen.path}`);
}

async function handleBatchPublishButton() {
  const drafts = state.queue.filter((q) => q.status === "draft");
  if (!drafts.length) {
    await generatePlanQueue($("batchAiCopyChk")?.checked === false ? "manual" : "ai");
    return;
  }
  const reviewed = drafts.filter((q) => q.payload?.reviewed).length;
  if (reviewed) {
    await runPlanQueue();
    return;
  }
  const pending = state.queue.findIndex((q) => q.status === "draft" && !q.payload?.reviewed);
  if (pending >= 0) {
    const position = queueDisplayPosition(state.queue[pending].id);
    loadQueueItem(pending);
    log(`已跳到第 ${position >= 0 ? position + 1 : pending + 1} 条待确认队列，请编辑后点「确认本条，下一条」。`);
  }
}

async function performPublishAction(skipConfirm = false) {
  const includeXhs = $("syncXhs")?.checked !== false;
  const targets = [
    ...(document.getElementById("syncDouyin")?.checked ? ["douyin"] : []),
    ...(document.getElementById("syncChannels")?.checked ? ["channels"] : []),
  ];
  const video = $("mediaTabVideo").classList.contains("active");
  if (!includeXhs && !targets.length) {
    window.alert("请至少勾选一个发布平台。");
    return;
  }
  if (targets.length || video || !includeXhs) {
    window.platformWorkspace.fromXhs(targets, currentPayload(), video, false, includeXhs)
      .catch((e) => { log(e.message); window.alert(e.message); });
    return;
  }
  const task = $("publishMode").value === "scheduled" ? publishScheduled(skipConfirm) : publishNow(skipConfirm);
  await task;
}

function bindEvents() {
  // 快速刷新时，尽量在离开页面前提交仍在等待自动保存的修改。
  window.addEventListener("pagehide", () => {
    if (state.draftDirty) saveActiveDraft({ keepalive: true }).catch(() => {});
  });
  // 左栏导航（图标栏 + 侧栏统一委托）
  document.querySelectorAll("[data-nav]").forEach((el) => {
    el.addEventListener("click", (e) => {
      e.stopPropagation();
      handleNav(el.dataset.nav);
    });
  });

  // 平台下拉
  $("platformBtn").addEventListener("click", (e) => {
    e.stopPropagation();
    const m = $("platformMenu");
    m.style.display = m.style.display === "none" ? "" : "none";
  });
  document.addEventListener("click", () => { $("platformMenu").style.display = "none"; });
  $("platformMenu").addEventListener("click", (e) => e.stopPropagation());

  // 内容类型 / 发布方式切换
  $("mediaTabImage").addEventListener("click", () => showMedia("image"));
  $("mediaTabVideo").addEventListener("click", () => showMedia("video"));
  for (const id of ["syncXhs", "syncDouyin", "syncChannels"]) {
    $(id)?.addEventListener("change", updatePublishButtonLabel);
  }
  $("publishScopeSingle").addEventListener("click", () => setPublishScope("single"));
  $("publishScopeBatch").addEventListener("click", () => setPublishScope("batch"));
  $("publishScopeHost").addEventListener("click", () => setPublishScope("host"));
  $("batchChooseFolderBtn").addEventListener("click", () => chooseBatchFolder().catch((e) => log(e.message)));
  $("batchAiCopyChk").addEventListener("change", () => {
    try { localStorage.setItem("xhs.batchAiCopy", $("batchAiCopyChk").checked ? "1" : "0"); } catch (_) {}
    updatePublishButtonLabel();
  });
  const savedBatchAiCopy = (() => {
    try { return localStorage.getItem("xhs.batchAiCopy"); } catch (_) { return null; }
  })();
  if (savedBatchAiCopy !== null) $("batchAiCopyChk").checked = savedBatchAiCopy !== "0";

  // 批量发布设置
  $("planGenerateBtn").addEventListener("click", () => generatePlanQueue($("batchAiCopyChk").checked ? "ai" : "manual").catch((e) => log(e.message)));
  $("planConfirmCurrentBtn").addEventListener("click", () => confirmCurrentPlanItem().catch((e) => log(e.message)));
  $("planConfirmAllBtn").addEventListener("click", () => confirmAllPlanItems().catch((e) => log(e.message)));
  $("planRunBtn").addEventListener("click", () => runPlanQueue().catch((e) => log(e.message)));
  ["planTotal", "dailyLimit"].forEach((id) => {
    $(id).addEventListener("input", () => { updatePlanBar(); updateChecklist(); });
    $(id).addEventListener("change", () => {
      updatePlanBar();
      if (state.queuePreview) return;
      saveConfig().catch(() => {});
    });
  });

  // 右栏功能 tab
  document.querySelectorAll("[data-rtab]").forEach((b) => {
    b.addEventListener("click", () => switchRightTab(b.dataset.rtab));
  });

  // 拼图类型切换
  document.querySelectorAll("[data-ctype]").forEach((b) => {

    b.addEventListener("click", () => initCollage(b.dataset.ctype));
  });
  $("collageAutoFillBtn").addEventListener("click", autoFillCollage);

  // 配置 / 素材
  $("saveConfigBtn").addEventListener("click", () => saveConfig().catch((e) => log(e.message)));
  $("manageTemplatesBtn").addEventListener("click", openTemplateDialog);
  $("templateCloseBtn").addEventListener("click", closeTemplateDialog);
  $("templateNewBtn").addEventListener("click", () => {
    state.editingTemplateName = "";
    $("templateNameInput").value = "";
    $("templateTopicsInput").value = "";
    $("templateDialogStatus").textContent = "";
    renderTemplateManagerList();
    $("templateNameInput").focus();
  });
  $("templateReadPlatformBtn").addEventListener("click", () => readPlatformTemplates());
  $("templateImportConfirmBtn").addEventListener("click", () => {
    importPlatformTemplates().catch((error) => {
      $("templateDialogStatus").textContent = error.message;
      log(error.message);
    });
  });
  $("templateSaveBtn").addEventListener("click", () => {
    saveTemplateFromDialog().catch((error) => {
      $("templateDialogStatus").textContent = error.message;
      log(error.message);
    });
  });
  $("templateDeleteBtn").addEventListener("click", () => {
    deleteTemplateFromDialog().catch((error) => {
      $("templateDialogStatus").textContent = error.message;
      log(error.message);
    });
  });
  $("testModelBtn").addEventListener("click", () => testTextModel().catch((e) => log(e.message)));
  $("addWindowBtn").addEventListener("click", () => {
    const list = $("scheduleWindowList");
    list.insertAdjacentHTML("beforeend", swRowHtml(["20:00", "22:00"]));
    const rows = list.querySelectorAll(".sw-row");
    const row = rows[rows.length - 1];
    row.querySelector(".sw-del").addEventListener("click", () => {
      if (list.querySelectorAll(".sw-row").length <= 1) return;
      row.remove();
      refreshScheduleWindowOptions();
    });
  });
  $("recommendBtn").addEventListener("click", () => recommend().catch((e) => log(e.message)));
  $("chooseMaterialFolderBtn").addEventListener("click", () => chooseMaterialFolder().catch((e) => log(e.message)));
  $("folderOrderSelect")?.addEventListener("change", (e) => changeFolderOrder(e.target.value));
  $("batchFolderOrder")?.addEventListener("change", (e) => changeFolderOrder(e.target.value));
  bindMaterialDropZone();
  $("checkUpdatesBtn").addEventListener("click", () => checkForUpdates(false));
  $("installUpdateBtn").addEventListener("click", () => installUpdate());
  $("dismissUpdateBtn").addEventListener("click", () => { $("updateBanner").hidden = true; });

  // 图片编辑区按钮
  $("changeGroupBtn").addEventListener("click", () => changeGroup().catch((e) => log(e.message)));
  $("clearImagesBtn").addEventListener("click", () => clearImages());
  $("refreshImagesBtn").addEventListener("click", () => refreshThumbs(true));
  $("batchEditBtn").addEventListener("click", () => {
    const p = currentPayload();
    openInEditor(p.images);
  });
  $("editorPathBtn").addEventListener("click", () => pickEditorPath().catch((e) => log(e.message)));
  $("collapseImagesBtn").addEventListener("click", () => {
    $("thumbGrid").classList.toggle("collapsed");
  });

  // 文案：AI 生成 + 风格切换
  $("aiCopyChk")?.addEventListener("change", () => {
    const enabled = $("aiCopyChk").checked;
    if (!enabled) invalidateCopies({ keepCopies: true });
    applyAiCopyMode(enabled, { persist: !state.queuePreview });
    if (enabled && state.queuePreview) {
      generateQueueItemCopy().catch((e) => log(e.message));
    }
  });
  $("generateBtn")?.addEventListener("click", () => {
    generateCopy(state.style, { regenerate: true, randomize: false }).catch(e => log(e.message));
  });
  // 识图控件由分发模块在工作台初始化之后插入。
  document.addEventListener("change", event => {
    if (event.target.matches?.("#xhsVision [data-vision-use]")) invalidateCopies();
  });
  $("fixedTemplateChk")?.addEventListener("change", () => {
    const enabled = $("fixedTemplateChk").checked;
    const material = state.current;
    return saveFixedTemplate({ enabled })
      .then(template => {
        if (template?.enabled && material && material === state.current) {
          generateCopy(state.style, { apply: true, randomize: false }).catch((e) => log(e.message));
        }
      })
      .catch((e) => {
        if ($("fixedTemplateChk")) $("fixedTemplateChk").checked = fixedTemplateEnabled();
        if ($("fixedTemplateStatus")) $("fixedTemplateStatus").textContent = "保存失败：" + e.message;
        log(e.message);
      });
  });
  $("saveFixedTemplateBtn")?.addEventListener("click", () => saveFixedTemplate({}).catch((e) => log(e.message)));
  ["fixedTitlePrefix", "fixedContent", "fixedTags"].forEach((id) => {
    $(id)?.addEventListener("input", updateFixedTitlePreview);
  });
  $("polishBtn")?.addEventListener("click", () => polishCurrentCopy().catch((e) => log(e.message)));
  ["notes", "modelName"].forEach(id => {
    $(id)?.addEventListener("input", () => invalidateCopies());
  });
  ["copyEngineSelect", "deepseekModel", "pptokenModel", "textProvider", "textBaseUrl"].forEach((id) => {
    $(id)?.addEventListener("change", () => invalidateCopies());
  });
  $("textProvider").addEventListener("change", updateTextProviderUI);
  document.querySelectorAll("[data-style]").forEach((btn) => {
    btn.addEventListener("click", () => selectStyle(btn.dataset.style).catch((e) => log(e.message)));
  });

  // 正文计数
  $("contentInput").addEventListener("input", () => {
    $("contentCount").textContent = $("contentInput").value.length;
  });

  // 底栏：单次发布直接按当前界面设置执行；批量发布走队列
  $("publishBtn").addEventListener("click", () => {
    if (state.publishScope === "batch") {
      handleBatchPublishButton().catch((e) => log(e.message));
      return;
    }
    performPublishAction(false).catch((e) => {
      log(e.message);
      window.alert(e.message);
    });
  });
  $("prefillPublishBtn").addEventListener("click", () => {
    const video = $("mediaTabVideo").classList.contains("active");
    const includeXhs = $("syncXhs")?.checked !== false;
    const targets = ["douyin","channels"].filter((name,i)=>$(["syncDouyin","syncChannels"][i]).checked);
    if (!includeXhs && !targets.length) {
      window.alert("请至少勾选一个发布平台。");
      return;
    }
    if (video || targets.length || !includeXhs) window.platformWorkspace.fromXhs(targets,currentPayload(),video,true,includeXhs).catch(e=>{log(e.message);window.alert(e.message);});
    else fillPublish().catch((e) => {
      log(e.message);
      window.alert(e.message);
    });
  });
  $("confirmManualPublishBtn").addEventListener("click", () => {
    const pending = state.manualPublish;
    if (pending) confirmPublished(pending.id, pending.snapshot).catch((e) => log(e.message));
  });
  $("publishVerifyManual")?.addEventListener("click", () => {
    $("publishVerifyDialog")?.close();
    log("已保留待确认记录。请先核对官方页和笔记管理，结果未明前不要重复提交。");
  });
  $("publishVerifyDiscard")?.addEventListener("click", () => {
    $("publishVerifyDialog")?.close();
    discardManualPublish().catch((e) => log(e.message));
  });
  $("discardManualPublishBtn").addEventListener("click", () => discardManualPublish().catch((e) => log(e.message)));
  $("markPublishedBtn")?.addEventListener("click", () => markPublishedManually().catch((e) => log(e.message)));
  $("mentionFocusBtn").addEventListener("click", () => $("mentionsInput").focus());
  $("nextQueueBtn").addEventListener("click", () => loadNextQueue().catch((e) => log(e.message)));
  $("clearCurrentQueueBtn").addEventListener("click", () => clearCurrentQueue().catch((e) => log(e.message)));
  $("clearAllQueueBtn").addEventListener("click", () => clearAllQueue().catch((e) => log(e.message)));
  $("startQueueBtn").addEventListener("click", () => runQueue().catch((e) => log(e.message)));
  $("pauseQueueBtn").addEventListener("click", () => pauseQueue().catch((e) => log(e.message)));

  // 历史 / 画像
  $("refreshHistoryBtn").addEventListener("click", () => refreshHistory().catch((e) => log(e.message)));
  $("historyList").addEventListener("click", (event) => {
    const id = Number(event.target.closest("[data-confirm-history]")?.dataset.confirmHistory);
    if (id) confirmPublished(id, state.manualPublish?.id === id ? state.manualPublish.snapshot : null).catch(e => log(e.message));
  });
  $("hotUseProfileBtn").addEventListener("click", useProfileHotKeyword);
  $("hotOpenBtn").addEventListener("click", async () => {
    try {
      await api("/api/hot/open", {profile_dir:state.activeProfile, keyword:$("hotKeyword").value.trim()});
      $("hotStatus").textContent = "已在 Chrome 中打开搜索。";
    } catch (e) { $("hotStatus").textContent = e.message; }
  });
  $("genProfileBtn").addEventListener("click", () => generateProfile().catch((e) => log(e.message)));
  $("saveProfileBtn").addEventListener("click", () => saveProfile().catch((e) => log(e.message)));
  $("saveSamplesBtn").addEventListener("click", () => saveSamples().catch((e) => { $("samplesStatus").textContent = "保存失败：" + e.message; log(e.message); }));
  $("momentsBtn").addEventListener("click", () => log("朋友圈同步即将支持。"));

  // 拼图（旧入口，阶段3替换为新编辑器）
  $("collageConfirmBtn").addEventListener("click", () => confirmCollage().catch((e) => log(e.message)));

  // 大图预览
  $("previewCloseBtn").addEventListener("click", closePreview);
  $("previewModal").addEventListener("click", (e) => {
    if (e.target === $("previewModal")) closePreview();
  });

  // 水印文字 / LOGO 上传
  $("logoFile").addEventListener("change", () => uploadOverlay("logo", $("logoFile")));
  $("logoLibraryGrid")?.addEventListener("click", (event) => {
    const pick = event.target.closest("[data-logo-pick]");
    if (pick) { selectLogoFromLibrary(pick.dataset.logoPick).catch((e) => log(e.message)); return; }
    const del = event.target.closest("[data-logo-del]");
    if (del) deleteLogoFromLibrary(del.dataset.logoDel).catch((e) => log(e.message));
  });
  const wti = $("watermarkTextInput");
  wti.addEventListener("input", () => { scheduleFxUpdate(); saveFxSettingsDebounced(); });
  ["logoScale", "logoOpacityNew", "logoVPos", "logoHPos", "watermarkOpacity", "watermarkScale", "collageThreshold"].forEach((id) => {
    $(id).addEventListener("input", scheduleFxUpdate);
    $(id).addEventListener("change", scheduleFxUpdate);
  });

  // LOGO 拖放区点击打开文件选择
  $("logoDrop").addEventListener("click", (e) => { if (e.target.tagName !== "INPUT") $("logoFile").click(); });
  {
    const d = $("logoDrop");
    d.addEventListener("dragover", (e) => { e.preventDefault(); d.classList.add("dragover"); });
    d.addEventListener("dragleave", () => d.classList.remove("dragover"));
    d.addEventListener("drop", (e) => {
      e.preventDefault();
      d.classList.remove("dragover");
      const f = $("logoFile");
      f.files = e.dataTransfer.files;
      f.dispatchEvent(new Event("change"));
    });
  }

  // radio 与 hidden select 同步
  document.querySelectorAll("input[name='visibilityRadio']").forEach((r) => {
    r.addEventListener("change", () => {
      if (r.checked) { $("visibility").value = r.value; updateChecklist(); savePublishPreferences({visibility:r.value}).catch(e => log(`保存可见范围失败：${e.message}`)); }
    });
  });
  document.querySelectorAll("input[name='publishRadio']").forEach((r) => {
    r.addEventListener("change", () => {
      if (r.checked) {
        $("publishMode").value = r.value;
        syncPublishRadios();
        savePublishPreferences({publish_mode:r.value}).catch(e => log(`保存发布方式失败：${e.message}`));
        previewSchedule().catch((e) => log(e.message));
      }
    });
  });

  // 时间段 / 话题模板联动
  $("scheduleWindowList").addEventListener("input", () => {
    refreshScheduleWindowOptions();
    updateChecklist();
  });
  let tagsSaveTimer = 0;
  $("tagsInput").addEventListener("input", () => {
    clearSelectedLocalTemplate();
    clearTimeout(tagsSaveTimer);
    tagsSaveTimer = setTimeout(() => {
      savePublishPreferences({ tags: tagsFromInput(), local_topic_template: "" })
        .catch((e) => log(`保存话题失败：${e.message}`));
    }, 500);
  });
  $("defaultAlbum").addEventListener("change", () => {
    renderManualAlbumChips();
    renderXhsUiSettings();
    savePublishPreferences({ album: $("defaultAlbum").value.trim() })
      .catch((e) => log(`保存合集失败：${e.message}`));
  });
  $("addAlbumBtn").addEventListener("click", async () => {
    try {
      await addManualAlbum();
      setCollectionEdit(false);
      $("xhsCollectionBtn").setAttribute("aria-expanded", "false");
    } catch (e) {
      log(e.message);
    }
  });
  $("manualAlbumBtn").addEventListener("click", () => setCollectionEdit(true));
  $("cancelAlbumEditBtn").addEventListener("click", () => {
    $("defaultAlbum").value = state.config.default_album || "";
    renderManualAlbumChips();
    setCollectionEdit(false);
  });
  $("syncAlbumsBtn").addEventListener("click", () => {
    syncAccountAlbums().catch((e) => window.alert(`同步账号合集失败：${e.message}`));
  });
  $("defaultLocation").addEventListener("change", () => {
    renderXhsUiSettings();
    savePublishPreferences({ location: $("defaultLocation").value.trim() })
      .catch((e) => log(`保存地点失败：${e.message}`));
  });
  $("scheduleWindow").addEventListener("change", () => {
    savePublishPreferences({default_schedule_window: $("scheduleWindow").value})
      .catch((e) => log(`保存默认时间段失败：${e.message}`));
    previewSchedule().catch((e) => log(e.message));
  });
  $("publishMode").addEventListener("change", () => previewSchedule().catch((e) => log(e.message)));
  $("originalChk").addEventListener("change", () => {
    savePublishPreferences({original_enabled: $("originalChk").checked})
      .catch((e) => log(`保存原创声明设置失败：${e.message}`));
    updateChecklist();
  });

  // 官方发布设置区交互
  document.querySelectorAll("[data-collapse]").forEach((button) => {
    button.addEventListener("click", () => toggleXhsSection(button));
  });
  $("xhsCollectionBtn").addEventListener("click", () => {
    if (!$("xhsCollectionEdit").hidden) return;
    const panel = $("xhsCollectionPanel");
    panel.hidden = !panel.hidden;
    $("xhsCollectionBtn").setAttribute("aria-expanded", String(!panel.hidden));
  });
  $("xhsCollectionClear").addEventListener("click", (event) => {
    event.stopPropagation();
    $("defaultAlbum").value = "";
    setCollectionEdit(false);
    $("xhsCollectionPanel").hidden = true;
    $("xhsCollectionBtn").setAttribute("aria-expanded", "false");
    savePublishPreferences({ album: "" }).catch((e) => log(`保存合集失败：${e.message}`));
    renderManualAlbumChips();
    renderXhsUiSettings();
  });
  $("xhsLocationBtn").addEventListener("click", () => {
    const panel = $("xhsLocationPanel");
    panel.hidden = !panel.hidden;
    $("xhsLocationBtn").setAttribute("aria-expanded", String(!panel.hidden));
    if (!panel.hidden) $("defaultLocation").focus();
  });
  $("xhsDeclarationRow").addEventListener("click", (event) => {
    if (event.target.closest("#xhsDeclarationSubMenu")) return;
    if (event.target.closest("#xhsDeclarationSubBtn")) {
      const submenu = $("xhsDeclarationSubMenu");
      submenu.hidden = !submenu.hidden;
      return;
    }
    const menu = $("xhsDeclarationMenu");
    menu.hidden = !menu.hidden;
    $("xhsDeclarationRow").setAttribute("aria-expanded", String(!menu.hidden));
    if (menu.hidden) $("xhsDeclarationSubMenu").hidden = true;
  });
  $("xhsDeclarationMenu").addEventListener("click", (event) => {
    const item = event.target.closest("[data-declaration]");
    if (!item) return;
    event.stopPropagation();
    saveXhsUi({ declaration: item.dataset.declaration });
    $("xhsDeclarationMenu").hidden = true;
    $("xhsDeclarationSubMenu").hidden = true;
    $("xhsDeclarationRow").setAttribute("aria-expanded", "false");
    renderXhsUiSettings();
  });
  $("xhsVisibilityRow").addEventListener("click", (event) => {
    if (event.target.closest("#xhsVisibilityMenu")) return;
    const menu = $("xhsVisibilityMenu");
    menu.hidden = !menu.hidden;
    $("xhsVisibilityRow").setAttribute("aria-expanded", String(!menu.hidden));
  });
  $("xhsVisibilityMenu").addEventListener("click", (event) => {
    const item = event.target.closest("[data-visibility]");
    if (!item) return;
    event.stopPropagation();
    $("xhsVisibilityMenu").hidden = true;
    $("xhsVisibilityRow").setAttribute("aria-expanded", "false");
    setXhsVisibility(item.dataset.visibility);
  });
  $("xhsAllowCopyChk").addEventListener("change", () => {
    saveXhsUi({ allowCopy: $("xhsAllowCopyChk").checked });
  });
  $("xhsCoCreatorBtn").addEventListener("click", () => {
    log("「添加共创人」已按官方界面保留，自动填页暂未接入。");
  });
  document.querySelectorAll("[data-xhs-component]").forEach((button) => {
    button.addEventListener("click", () => {
      log(`「${button.dataset.xhsComponent}」已按官方界面保留，自动填页暂未接入。`);
    });
  });
  $("xhsRepostOrigin").addEventListener("change", () => saveXhsUi({ repostOrigin: $("xhsRepostOrigin").value }));
  $("xhsRepostSource").addEventListener("input", () => saveXhsUi({ repostSource: $("xhsRepostSource").value }));
  $("xhsActivityMoreBtn").addEventListener("click", async () => {
    const profile = state.activeProfile;
    try {
      const result = await api("/api/publishing/activities", { profile_dir: profile });
      if (profile !== state.activeProfile) return;
      saveXhsUi({ activityOptions: result.activities });
      renderXhsUiSettings();
      if (!result.activities.length) log("当前发布页没有可关联活动。");
    } catch (error) { log(error.message); }
  });
  $("xhsActivityList").addEventListener("click", event => {
    const button = event.target.closest("[data-activity]");
    if (!button) return;
    const values = xhsUiValues();
    saveXhsUi({ activities: { ...values.activities, [button.dataset.activity]: !values.activities[button.dataset.activity] } });
    renderXhsUiSettings();
  });
  document.addEventListener("click", (event) => {
    if (!event.target.closest("#xhsCollectionWrap")) {
      $("xhsCollectionPanel").hidden = true;
      $("xhsCollectionBtn").setAttribute("aria-expanded", "false");
    }
    if (!event.target.closest("#xhsLocationWrap")) {
      $("xhsLocationPanel").hidden = true;
      $("xhsLocationBtn").setAttribute("aria-expanded", "false");
    }
    if (!event.target.closest("#xhsDeclarationRow")) {
      $("xhsDeclarationMenu").hidden = true;
      $("xhsDeclarationSubMenu").hidden = true;
      $("xhsDeclarationRow").setAttribute("aria-expanded", "false");
    }
    if (!event.target.closest("#xhsVisibilityRow")) {
      $("xhsVisibilityMenu").hidden = true;
      $("xhsVisibilityRow").setAttribute("aria-expanded", "false");
    }
  });

  // 表单变更刷新清单
  [
    "titleInput", "contentInput", "tagsInput", "defaultAlbum", "defaultLocation",
    "shootingDate", "scheduleWindow", "publishMode", "notes",
    "copyEngineSelect", "deepseekModel", "modelName",
  ].forEach((id) => {
    $(id).addEventListener("input", updateChecklist);
    $(id).addEventListener("change", updateChecklist);
  });
}

async function init() {
  $("pagePublish").inert = true;
  $("bottomBar").inert = true;
  bindEvents();
  applyAiCopyMode(state.aiCopyDefault);
  const modelSettings = $("deepseekModel").closest(".setting-group");
  const coverSettings = $("apiyiKey").closest(".setting-group");
  $("profileModelSettings").append(modelSettings, coverSettings);
  const profileSave = document.createElement("button");
  profileSave.type = "button"; profileSave.className = "primary"; profileSave.textContent = "保存模型 API 设置";
  profileSave.addEventListener("click", () => saveConfig().catch(e => log(e.message)));
  $("profileModelSettings").append(profileSave);
  startUpdateChecks();
  ["profileKeywords", "profileTopics", "profileNotes", "profileSourceMode", "promptGenerate", "promptRegenerate", "promptNatural"].forEach((id) => {
    const eventName = id === "profileSourceMode" ? "change" : "input";
    $(id).addEventListener(eventName, () => {
      state.profileDrafts.set(state.activeProfile, profileFields());
      $("profileStatus").textContent = "有未保存的修改，生成成功后保存";
      if (id === "profileSourceMode") displayProfile();
    });
  });
  initResizers();
  initCollage("2x2");
  updatePlanBar();
  renderQueue();
  await initAccountBar();
  await loadAccountWorkspace(state.activeProfile);
  if (PINNED_PROFILE && PINNED_PROFILE !== state.activeProfile) {
    const label = state.accounts.find((p) => p.dir === PINNED_PROFILE)?.label || PINNED_PROFILE;
    showAccountInactiveNotice(
      `此窗口对应「${label}」`,
      "软件当前账号已经切换到别的 Chrome 用户资料。为避免发错账号，这个窗口已停用；请在对应账号的窗口操作，或在右上角账号菜单切回。"
    );
  }
  initCoverPanel();
  log(`工作台已就绪，三平台实发待验，当前版本 ${state.config.app_version || "未知"}。`);
}

init().catch((err) => log(err.message));

// ---------- 右上角多账号（Chrome Profile 隔离，每个账号独立记住登录态） ----------

// 切换账号时服务端会在目标 Chrome 用户资料里打开 /?profile=<dir>，固定这个窗口对应的账号。
const PINNED_PROFILE = new URLSearchParams(location.search).get("profile") || "";

function closeAccountMenu() {
  $("accountMenu").style.display = "none";
  $("accountBtn").setAttribute("aria-expanded", "false");
}

function identityLabel(identity = {}) {
  if (identity.status === "logged_out") return "小红书未登录";
  return identity.nickname || "小红书账号待识别";
}

function shortTime(value) {
  return value ? String(value).replace("T", " ").slice(0, 16) : "";
}

function identityStatus(identity = {}) {
  if (identity.status === "logged_out") return "这个 Chrome 用户资料里的小红书已退出，登录后才能发布";
  if (identity.status === "unavailable") {
    if (identity.error) return identity.error;
    return identity.nickname ? "已缓存：扩展当前未连接，昵称是上次识别的结果" : "扩展未连接，请打开对应 Chrome 用户资料后点刷新";
  }
  return identity.checked_at ? `已连接：${shortTime(identity.checked_at)} 核对记录` : "连接后点刷新读取昵称和头像";
}

function identityBadge(identity = {}) {
  if (identity.status === "logged_out") return "未登录";
  if (identity.status === "verified") return "上次已核对";
  return identity.nickname ? "已缓存·未连接" : "未连接";
}

function avatarHtml(identity = {}, label = "") {
  const fallback = escapeHtml((identity.nickname || label || "账").slice(0, 1));
  return identity.avatar ? `<img src="${escapeHtml(identity.avatar)}" alt="" referrerpolicy="no-referrer" loading="lazy" />` : fallback;
}

function bindAvatarFallback(root) {
  root.querySelectorAll(".account-avatar img").forEach((img) => {
    img.addEventListener("error", () => { img.parentElement.textContent = "账"; }, { once: true });
  });
}

function renderCurrentAccount() {
  const p = state.accounts.find((x) => x.dir === state.activeProfile);
  const identity = p?.identity || {};
  const label = p?.label || state.activeProfile;
  const nickname = identityLabel(identity);
  $("accountName").textContent = `Chrome · ${label}`;
  $("accountNickname").textContent = nickname;
  $("accountAvatar").innerHTML = avatarHtml(identity, label);
  $("accountDot").classList.toggle("ok", identity.status === "verified" && Date.now() - Date.parse(identity.checked_at) < 60000);
  $("accountDot").title = identityStatus(identity);
  $("accountBtn").title = `${label} → ${nickname}\n${identityStatus(identity)}`;
  $("profileAvatar").innerHTML = avatarHtml(identity, label);
  $("profileAccountName").textContent = `${label} → ${nickname}`;
  $("profileAccountStatus").textContent = identityStatus(identity);
  bindAvatarFallback(document.querySelector(".workspace-header"));
  bindAvatarFallback($("pageProfile"));
}

function resetAccountWorkspaceUi() {
  window.distributionUI?.resetAccount?.();
  window.copySettings?.reset();
  state.config = {};
  state.localTopicTemplates = [];
  state.manualAlbums = [];
  state.publishingResources = {};
  state.selectedLocalTemplate = "";
  state.candidates = [];
  state.viewedGroups.clear();
  state.queuePreview = null;
  state.queue = [];
  state.queueEnabled = false;
  state.manualPublish = null;
  setCopyStyle("professional");
  applyAiCopyMode(state.aiCopyDefault, { persist: false });
  state.coverResult = null;
  state.scheduleSuggestion = "";
  state.collageSelection = [];
  state.logo = { enabled: false, path: "", scale: 18, opacity: 100, vpos: 92, hpos: 92 };
  state.watermark = { enabled: false, path: "", scale: 120, opacity: 40, tiled: true };
  if ($("watermarkTextInput")) $("watermarkTextInput").value = "";
  ["logoScale", "logoOpacityNew", "logoVPos", "logoHPos", "watermarkScale", "watermarkOpacity"].forEach((id) => {
    if ($(id)) $(id).value = "";
  });
  const logoDrop = $("logoDrop");
  if (logoDrop) {
    logoDrop.classList.toggle("has-file", false);
    const label = logoDrop.querySelector("b");
    if (label) label.textContent = "拖入或点击上传 LOGO PNG";
  }
  renderQueue();
  resetEditorForm();
  resetMaterialSelection("正在载入当前账号工作区…");
  $("tagsInput").value = "";
  if ($("mentionsInput")) $("mentionsInput").value = "";
  $("rootPath").value = "";
  state.batchRootPath = "";
  if ($("batchFolderPath")) {
    $("batchFolderPath").value = "";
    $("batchFolderPath").title = "";
  }
  syncBatchFolderPreview();
  syncHostFolderPreview();
  state.publishScope = "single";
  $("publishScopeSingle")?.classList.add("active");
  $("publishScopeBatch")?.classList.remove("active");
  $("publishScopeHost")?.classList.remove("active");
  if ($("planBar")) $("planBar").hidden = true;
  if ($("hostPanel")) $("hostPanel").hidden = true;
  if ($("bottomBar")) $("bottomBar").hidden = $("pagePublish").style.display === "none";
  if ($("imagePanel")) $("imagePanel").style.display = "";
  if ($("mediaTabVideo")) $("mediaTabVideo").disabled = false;
  $("dailyLimit").value = "3";
  $("scheduleWindowList").value = "";
  refreshScheduleWindowOptions([]);
  $("historyList").innerHTML = '<div class="empty">正在载入当前账号记录…</div>';
  renderManualAlbumChips();
  renderManualPending();
  updateCoverPreview(null);
}

async function loadAccountWorkspace(profile, force = false) {
  profile = profile || state.activeProfile || "Default";
  if (!force && state.accountWorkspaceProfile === profile) return;
  const epoch = ++state.accountEpoch;
  clearTimeout(state.draftSaveTimer);
  state.draftSaveTimer = null;
  state.draftDirty = false;
  state.accountWorkspaceProfile = profile;
  state.activeProfile = profile;
  state.restoringAccount = true;
  $("pagePublish").inert = true;
  $("bottomBar").inert = true;
  resetAccountWorkspaceUi();
  try {
    const loaded = await loadConfig(profile);
    if (!loaded || epoch !== state.accountEpoch) {
      if (!loaded && epoch === state.accountEpoch) log("账号配置加载失败，请刷新后重试。");
      return;
    }
    const draft = await loadDraft(profile);
    if (epoch !== state.accountEpoch) return;
    await Promise.all([
      loadFxSettings(profile),
      loadProfile().catch(() => {}),
      refreshHistory(profile).catch((error) => log(`读取本账号记录失败：${error.message}`)),
      loadQueue(profile).catch((error) => log(`读取后台队列失败：${error.message}`)),
      Promise.resolve(window.loadAutomation?.()).catch((error) => log(`读取自动发布计划失败：${error.message}`)),
    ]);
    if (epoch !== state.accountEpoch) return;
    await previewSchedule().catch(() => {});
    if (epoch !== state.accountEpoch) return;
    const restored = restoreDraft(draft);
    $("pagePublish").inert = false;
    $("bottomBar").inert = false;
    renderManualPending();
    renderCurrentAccount();
    log(restored ? `已载入「${profile}」的账号工作区和上次草稿。` : `已载入「${profile}」的账号工作区。`);
  } catch (error) {
    if (epoch === state.accountEpoch) log(`加载账号工作区失败：${error.message}`);
  } finally {
    if (epoch === state.accountEpoch) {
      state.restoringAccount = false;
      if (!$("pagePublish").inert && $("pageCopySettings")?.style.display === "") window.copySettings?.open();
    }
  }
}

async function initAccountBar() {
  $("accountBtn").addEventListener("click", async () => {
    const menu = $("accountMenu");
    if (menu.style.display !== "none") {
      closeAccountMenu();
      return;
    }
    menu.style.display = "";
    $("accountBtn").setAttribute("aria-expanded", "true");
    menu.innerHTML = '<div class="account-item muted">读取中…</div>';
    try {
      const data = await api("/api/accounts/list", {});
      await acceptAccountList(data);
      renderAccountMenu(data);
    } catch (e) {
      menu.innerHTML = `<div class="account-item muted">${escapeHtml(e.message)}</div>`;
    }
  });
  document.addEventListener("click", (ev) => {
    if (!ev.target.closest(".account-bar")) closeAccountMenu();
  });
  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") closeAccountMenu();
  });
  await refreshAccountLabel();
  // Read only the connected account; never switch through profiles to populate labels.
  refreshAccountIdentity(true);
  const syncBtn = $("accountSyncBtn");
  if (syncBtn) syncBtn.addEventListener("click", () => refreshAccountIdentity());
  const loginCancel = $("accountLoginCancel");
  if (loginCancel) loginCancel.addEventListener("click", () => stopAccountLogin("已停止检测登录。"));
  const loginDialog = $("accountLoginDialog");
  if (loginDialog) loginDialog.addEventListener("close", () => {
    if (!accountLoginTimer) return;
    clearInterval(accountLoginTimer);
    accountLoginTimer = null;
    api("/api/accounts/login/cancel", {}).catch(() => {});
  });
}

function renderAccountMenu(data) {
  const menu = $("accountMenu");
  const rows = (data.profiles || [])
    .map((p) => {
      const active = p.dir === data.active;
      const identity = p.identity || {};
      return `
        <button class="account-item${active ? " is-active" : ""}" data-profile="${escapeHtml(p.dir)}" type="button" ${state.accountBusy ? "disabled" : ""} title="${escapeHtml(identityStatus(identity))}" ${active ? 'aria-current="true"' : ""}>
          <span class="account-check">${active ? "✓" : ""}</span>
          <span class="account-avatar" aria-hidden="true">${avatarHtml(identity, p.label)}</span>
          <span class="account-names"><span class="account-chrome">Chrome · ${escapeHtml(p.label)}</span><span class="account-nickname">${escapeHtml(identityLabel(identity))}</span></span>
          <span class="account-dir">${escapeHtml(identityBadge(identity))}</span>
        </button>`;
    })
    .join("");
  menu.innerHTML = `
    <div class="account-head">Chrome 用户资料 → 小红书运营账号</div>
    ${rows || '<div class="account-item muted">未检测到 Chrome 账号</div>'}
    <div class="account-sep"></div>
    <button class="account-item" id="checkLoginBtn" type="button">检测小红书登录状态</button>
    <button class="account-item" id="accountRefreshBtn" type="button" ${state.accountBusy ? "disabled" : ""}>刷新当前浏览器账号（读取实际登录）</button>
    <button class="account-item" id="accountLoginBtn" type="button" ${state.accountBusy ? "disabled" : ""}>打开小红书登录页并核对原账号</button>
    <button class="account-item" id="accountProfileBtn" type="button">管理当前账号画像</button>
    <button class="account-item" id="accountLogoutBtn" type="button" ${state.accountBusy ? "disabled" : ""}>退出当前小红书账号（清登录态）</button>
    <div class="account-tip">每个 Chrome 用户资料独立保存登录态。点选当前资料可重新配对。账号不同会停止核对并保留原绑定。添加账号请先在 Chrome 新建用户资料并登录小红书。</div>
  `;
  menu.querySelectorAll("[data-profile]").forEach((btn) => {
    btn.addEventListener("click", () => switchAccount(btn.dataset.profile, state.accounts.find((p) => p.dir === btn.dataset.profile)?.label || btn.dataset.profile));
  });
  $("checkLoginBtn").addEventListener("click", () => checkLogin().catch((error) => log(error.message)));
  $("accountRefreshBtn").addEventListener("click", () => refreshAccountIdentity());
  $("accountLoginBtn").addEventListener("click", () => startAccountLogin());
  $("accountProfileBtn").addEventListener("click", () => { closeAccountMenu(); showView("profile"); });
  const logout = $("accountLogoutBtn");
  if (logout) logout.addEventListener("click", logoutAccount);
  bindAvatarFallback(menu);
}

async function acceptAccountList(data) {
  const next = data.active || state.activeProfile;
  const changed = next !== state.activeProfile;
  state.accounts = data.profiles || [];
  state.activeProfile = next;
  renderCurrentAccount();
  if (changed) {
    await loadAccountWorkspace(next, true);
  } else {
    displayProfile();
  }
}

async function refreshAccountLabel() {
  const data = await api("/api/accounts/list", {});
  await acceptAccountList(data);
  return data;
}

function setAccountSyncBusy(busy) {
  const btn = $("accountSyncBtn");
  if (!btn) return;
  btn.disabled = !!busy;
  btn.classList.toggle("busy", !!busy);
}

async function refreshAccountIdentity(silent = false) {
  if (state.accountBusy) return;
  state.accountBusy = true;
  setAccountSyncBusy(true);
  displayProfile();
  if (!silent) log("正在读取当前 Chrome 窗口实际登录的小红书账号…");
  renderAccountMenu({ profiles: state.accounts, active: state.activeProfile });
  try {
    try {
      const data = await api("/api/accounts/refresh", { profile: state.activeProfile });
      await refreshAccountLabel();
      if (!silent) log(data.identity?.status === "verified" ? `已识别小红书账号：${data.identity.nickname}` : data.identity?.error || "当前小红书账号未登录");
      return;
    } catch (error) {
      const conflict = error.data?.conflict;
      if (!conflict) throw error;
      await refreshAccountLabel();
      const saved = conflict.cached || {}, live = conflict.observed || {};
      const message = "账号 ID 不符，已保留原绑定。记录为「" + (saved.nickname || "") + " · " + saved.user_id +
        "」，页面为「" + (live.nickname || "") + " · " + live.user_id + "」。请切回原账号再核对登录。";
      log(message);
      if (!silent) window.alert(message);
    }
  } catch (e) {
    if (!silent) log(`账号资料刷新失败：${e.message}`);
  } finally {
    state.accountBusy = false;
    setAccountSyncBusy(false);
    displayProfile();
    renderAccountMenu({ profiles: state.accounts, active: state.activeProfile });
  }
}

let accountLoginTimer = null;

function stopAccountLogin(message) {
  if (accountLoginTimer) {
    clearInterval(accountLoginTimer);
    accountLoginTimer = null;
  }
  api("/api/accounts/login/cancel", {}).catch(() => {});
  const dialog = $("accountLoginDialog");
  if (dialog && dialog.open) dialog.close();
  if (message) log(message);
}

async function startAccountLogin() {
  if (state.accountBusy) return;
  closeAccountMenu();
  const dialog = $("accountLoginDialog");
  const statusEl = $("accountLoginStatus");
  if (!dialog || !statusEl) return;
  statusEl.textContent = "正在打开小红书页面…";
  if (!dialog.open) dialog.showModal();
  try {
    await api("/api/accounts/login", {});
  } catch (error) {
    statusEl.textContent = `打开失败：${error.message}`;
    log(`打开小红书登录页失败：${error.message}`);
    return;
  }
  statusEl.textContent = "已打开小红书官方页面。请登录工作室原账号，账号 ID 不符会停止核对。";
  let polls = 0;
  if (accountLoginTimer) clearInterval(accountLoginTimer);
  accountLoginTimer = setInterval(async () => {
    polls += 1;
    if (polls > 300) {
      stopAccountLogin("等了 10 分钟没检测到新账号，已停止检测。可以再点一次，或直接点「刷新账号」。");
      return;
    }
    let data;
    try {
      data = await api("/api/accounts/login/status");
    } catch (error) {
      statusEl.textContent = `检测失败：${error.message}`;
      return;
    }
    if (data.state === "bound") {
      if (accountLoginTimer) {
        clearInterval(accountLoginTimer);
        accountLoginTimer = null;
      }
      dialog.close();
      await refreshAccountLabel().catch(() => {});
      log(`已核对小红书账号「${data.identity?.nickname || "新账号"}」。`);
      return;
    }
    if (data.state === "idle" || data.state === "expired" || data.state === "failed") {
      stopAccountLogin(data.detail || "检测已结束，请重新点一次。");
      return;
    }
    if (data.detail) statusEl.textContent = data.detail;
  }, 2000);
}

function showAccountInactiveNotice(title, message) {
  if ($("accountSwitchNotice")) return;
  const el = document.createElement("div");
  el.id = "accountSwitchNotice";
  el.className = "account-switch-notice";
  el.innerHTML = `<div><h2>${escapeHtml(title)}</h2><p>${escapeHtml(message)}</p></div>`;
  document.body.appendChild(el);
}

async function switchAccount(profileDir, label) {
  if (state.accountBusy || state.restoringAccount) return;
  closeAccountMenu();
  const reconnect = profileDir === state.activeProfile;
  state.accountBusy = true;
  setAccountSyncBusy(true);
  displayProfile();
  setBridge("切换中：正在连接账号…", null);
  log(`正在切换到「${label}」：会打开这个 Chrome 用户资料并沿用它自己记录的登录状态，其它账号窗口不会关闭…`);
  try {
    await saveActiveDraft({ silent: false }).catch((error) => log(`保存当前账号草稿失败：${error.message}`));
    const data = await api("/api/accounts/switch", { profile: profileDir });
    if (data.ready) {
      setBridge(`已连接：${label}`, true);
      if (reconnect) {
        log("已重新核对当前 Chrome 资料和小红书账号。");
        await refreshAccountLabel();
        await window.runtimeStatus?.refresh?.(true);
        return;
      }
      const opened = !!data.workspace?.ok;
      const minimized = !!data.previous_window?.ok;
      const reason = data.workspace?.error ? `（${data.workspace.error}）` : "";
      log(
        `已切换到「${label}」。` +
        (opened ? "工作台已在这个 Chrome 用户资料的新窗口打开，" : `没能自动打开新窗口${reason}，请手动打开该 Chrome 用户资料并访问 http://127.0.0.1:5818 ，`) +
        (minimized ? "上一个账号的窗口已最小化。" : "上一个账号的窗口已保留。")
      );
      if (PINNED_PROFILE && profileDir === PINNED_PROFILE) {
        $("accountSwitchNotice")?.remove();
      } else if (opened) {
        showAccountInactiveNotice(
          `已切换到「${label}」`,
          "这个窗口属于上一个账号，已停用。请到刚打开的新窗口继续操作；右上角账号菜单仍可切回其它账号。"
        );
      }
    } else {
      setBridge("扩展未连接", false);
      log(`已切到「${label}」，但该浏览器账号未连上扩展：请确认这个 Chrome 用户资料已安装并启用 XHS Bridge 扩展。`);
    }
    await refreshAccountLabel();
  } catch (e) {
    setBridge("切换失败", false);
    log(`切换账号失败：${e.message}`);
    await refreshAccountLabel().catch(() => {});
  } finally {
    state.accountBusy = false;
    setAccountSyncBusy(false);
    displayProfile();
  }
}

async function logoutAccount() {
  if (state.accountBusy) return;
  if (!confirm("确定退出当前账号？将清除这个浏览器账号的小红书登录状态（其他账号不受影响）。")) return;
  closeAccountMenu();
  state.accountBusy = true;
  try {
    await api("/api/accounts/logout", {});
    await refreshAccountLabel();
    log("已退出当前账号并清除其登录状态。");
  } catch (e) {
    log(`退出失败：${e.message}`);
  } finally {
    state.accountBusy = false;
  }
}

// ---------- AI 封面（API易原生图生图；接入信息保存于本机） ----------

function initCoverPanel() {
  loadCoverConfig();
  $("coverGenerateBtn").addEventListener("click", generateCover);
  $("coverSaveBtn").addEventListener("click", () => {
    if (state.coverResult) saveCover(state.coverResult.data, state.coverResult.target);
  });
}

async function loadCoverConfig() {
  try {
    const cfg = await api("/api/cover/config", {});
    $("coverPlatform").innerHTML = cfg.platforms
      .map((p) => `<option value="${escapeHtml(p.id)}">${escapeHtml(p.label)}</option>`).join("");
    const modelSel = $("coverModel");
    const previousModel = modelSel.value;
    const previousResolution = $("coverResolution").value;
    modelSel.innerHTML = cfg.models
      .map((m) => `<option value="${escapeHtml(m.id)}">${escapeHtml(m.label)}</option>`).join("");
    modelSel.value = cfg.models.some((m) => m.id === previousModel)
      ? previousModel : cfg.default_model || cfg.models[0]?.id || "";
    const updateResolutions = (preferred) => {
      const model = cfg.models.find((m) => m.id === modelSel.value);
      if (!model) return;
      $("coverResolution").innerHTML = model.resolutions
        .map((r) => `<option value="${r}">${r.toUpperCase()}</option>`).join("");
      $("coverResolution").value = model.resolutions.includes(preferred) ? preferred : model.default_resolution;
    };
    updateResolutions(previousResolution);
    modelSel.onchange = () => updateResolutions("");
    renderCoverTemplates(cfg.templates || []);
    if ($("apiyiBase")) $("apiyiBase").value = cfg.base_url || "";
    if ($("apiyiKey")) $("apiyiKey").placeholder = cfg.key_ready ? "已保存，留空保留当前 Key" : "请填入 API易 Key 并保存";
  } catch (e) {
    log(`AI 封面配置加载失败：${e.message}`);
  }
}

function renderCoverTemplates(templates) {
  const list = $("coverTplList");
  const collapsed = templates.slice(0, 3);
  const render = (arr) => {
    list.innerHTML = arr
      .map((t, i) => `<button class="tpl-chip" data-tpl="${i}" title="${escapeHtml(t)}" type="button">${escapeHtml(t.slice(0, 10))}…</button>`)
      .join("");
    list.querySelectorAll("[data-tpl]").forEach((btn) => {
      btn.addEventListener("click", () => {
        $("coverPrompt").value = arr[Number(btn.dataset.tpl)];
      });
    });
  };
  render(collapsed);
  const more = $("coverTplMore");
  more.addEventListener("click", () => {
    const expanded = more.dataset.expanded === "1";
    render(expanded ? collapsed : templates);
    more.dataset.expanded = expanded ? "" : "1";
    more.textContent = expanded ? "•••" : "收起";
  });
}

function coverTargetIsCurrent(target) {
  return state.current?.path === target.group && state.activeProfile === target.profile;
}

async function generateCover() {
  const prompt = $("coverPrompt").value.trim();
  if (!prompt) { log("请先输入或点选一个封面提示词。"); return; }
  const ref = firstUsableImage();
  if (!ref || !state.current?.path) { log("请先选择一组素材和参考图。"); return; }
  const target = {group: state.current.path, profile: state.activeProfile, source: ref};
  const autoSave = $("coverSaveChk").checked;
  const btn = $("coverGenerateBtn");
  if (btn.disabled) return;
  btn.disabled = true;
  btn.textContent = "正在生成，4K 可能需要数分钟…";
  log("AI 封面生成中（" + $("coverModel").value + " / " + $("coverResolution").value.toUpperCase() + "），请勿重复点击。");
  try {
    const data = await api("/api/cover/generate", {
      platform: $("coverPlatform").value,
      image_path: ref, prompt, model: $("coverModel").value,
      resolution: $("coverResolution").value, aspect_ratio: "3:4",
    });
    state.coverResult = {data, target};
    $("coverSaveBtn").hidden = false;
    $("coverSaveBtn").disabled = false;
    $("coverSaveBtn").textContent = "保存本次 AI 封面";
    if (coverTargetIsCurrent(target) && firstUsableImage() === ref) {
      const dataUri = `data:${data.mime};base64,${data.b64}`;
      const img = $("coverPreviewImg");
      state.coverDraft = {group: target.group, source: ref, src: dataUri};
      img.onload = () => applyExplicitSize(img, 600);
      img.src = dataUri;
      img.style.display = "";
      $("previewPlaceholder").style.display = "none";
      log(`AI 封面已生成（${data.elapsed_sec}s，${data.width}×${data.height}）。可直接保存本次结果。`);
    } else {
      log("AI 封面已生成；你已切换素材或账号，可点击保存本次结果到原素材文件夹。");
    }
    if (autoSave) await saveCover(data, target);
  } catch (e) {
    log(`AI 封面生成失败：${e.message}`);
  } finally {
    btn.disabled = false;
    btn.textContent = "生成 AI 封面";
  }
}

async function saveCover(data, target) {
  if (!target?.group) return;
  const btn = $("coverSaveBtn");
  if (btn.disabled) return;
  btn.disabled = true;
  const stamp = new Date().toISOString().replace(/[:.]/g, "-");
  try {
    const result = await api("/api/save-generated", {
      data_base64: `data:${data.mime};base64,${data.b64}`,
      folder: `${target.group}/AI封面`, filename: `AI封面_${stamp}.${data.mime === "image/png" ? "png" : data.mime === "image/webp" ? "webp" : "jpg"}`,
    });
    if (coverTargetIsCurrent(target)) {
      state.current.selected_images.unshift(result.path);
      invalidateCopies();
      updateImageCount(state.current.selected_images.filter((path) => !state.excluded.has(path)).length);
      renderThumbStrip(state.current.selected_images);
      updateCoverPreview(result.path);
    }
    btn.textContent = "本次 AI 封面已保存";
    log(`AI 封面已保存：${result.path}`);
  } catch (e) {
    btn.disabled = false;
    log(`保存 AI 封面失败：${e.message}。本次生成结果仍保留，可再次点击保存。`);
  }
}
