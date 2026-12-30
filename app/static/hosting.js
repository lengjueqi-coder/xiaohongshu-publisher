/* 发布页「自动托管」面板：复用现有 /api/automation* 接口，做一个精简的前台入口。
   完整设置（提醒音、后台运行、拼图方式、每小时限额等）仍在独立的「自动发布」页。 */
(() => {
  const $ = (id) => document.getElementById(id);
  let snap = null;
  let account = null;
  let loading = false;
  let loadSeq = 0;
  const sameAccount = (owner = account) => !!owner && owner === account &&
    owner.profile === state.activeProfile && owner.epoch === state.accountEpoch;

  function showSinglePlan(visible) {
    $("hostPanel")?.querySelectorAll(".host-status-card, .host-grid, .host-actions, #hostFolderPreview")
      .forEach(el => { el.hidden = !visible; });
  }

  window.resetHost = function () {
    account = { profile: state.activeProfile, epoch: state.accountEpoch };
    ++loadSeq;
    loading = false;
    snap = null;
    showSinglePlan(false);
    $("host_root_path").value = "";
    $("host_fixed_window").replaceChildren();
    $("hostMigration").hidden = true;
    feedback("");
  };

  function feedback(msg) {
    const el = $("hostFeedback");
    if (el) { el.textContent = msg || ""; el.hidden = !msg; }
    if (msg) log(msg);
  }

  function todayStr() {
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  }

  function toggleFixed() {
    const label = $("hostFixedLabel");
    if (label) label.hidden = $("host_window_mode")?.value !== "fixed";
  }

  function renderStatus() {
    if (!snap) return;
    const plan = snap.plan;
    $("hostMigration").textContent = plan.migration_note || "";
    $("hostMigration").hidden = !plan.migration_note;
    const jobs = Array.isArray(snap.jobs) ? snap.jobs : [];
    const today = todayStr();
    const todayCount = jobs.filter(
      (j) => (j.schedule_time || "").slice(0, 10) === today && !["cancelled", "failed"].includes(j.status)
    ).length;
    const pending = jobs.filter((j) => ["draft", "queued", "paused"].includes(j.status));
    const next = pending
      .map((j) => j.schedule_time)
      .filter(Boolean)
      .sort()[0] || "";
    const nextLabel = next ? `${next.slice(5, 10)} ${next.slice(11, 16)}` : "—";

    const badge = $("hostStateBadge");
    if (badge) {
      let text = "已暂停", cls = "host-paused";
      if (plan.enabled) {
        text = plan.state === "attention" ? "需处理" : "运行中";
        cls = plan.state === "attention" ? "host-attention" : "host-running";
      }
      badge.textContent = text;
      badge.className = `host-badge ${cls}`;
    }
    const line = $("hostStateLine");
    if (line) {
      const acct = snap.plan.config.account_name || "尚未绑定小红书账号";
      if (plan.last_error) line.textContent = `${acct} · ${plan.last_error}`;
      else if (plan.enabled) line.textContent = `${acct} · 计划运行中，${plan.config.selection === "latest" ? "最新素材优先" : "按文件夹和文件顺序选材"}。`;
      else line.textContent = `${acct} · 设置好规则后点「启用计划」开始后台静默发布。`;
    }
    if ($("hostTodayCount")) $("hostTodayCount").textContent = todayCount;
    if ($("hostPendingCount")) $("hostPendingCount").textContent = pending.length;
    if ($("hostNextTime")) $("hostNextTime").textContent = nextLabel;
    const nextLine = $("hostNextLine");
    if (nextLine) {
      nextLine.textContent = next
        ? `下一条将于 ${nextLabel} 自动发布`
        : pending.length
        ? "有草稿待确认 / 提交"
        : "暂无待发布任务";
    }
    if ($("hostEnable")) $("hostEnable").disabled = !!plan.enabled;
    if ($("hostPause")) $("hostPause").disabled = !plan.enabled;
  }

  function fill() {
    if (!snap) return;
    const c = snap.plan.config;
    const set = (id, val) => { const el = $(id); if (el) el.value = val ?? ""; };
    set("host_root_path", c.root_path);
    set("host_mode", c.mode);
    set("host_daily_count", c.daily_count);
    set("host_window_mode", c.window_mode || "random");
    set("host_selection", c.selection === "latest" ? "latest" : "ordered");
    set("host_copy_mode", c.copy_mode);
    set("host_min_images", c.min_images);
    set("host_max_images", c.max_images);
    set("host_visibility", c.visibility);
    set("host_album", c.album);
    set("host_location", c.location);
    window.syncHostFolderPreview?.();

    const wins = Array.isArray(snap.common_windows) ? snap.common_windows : [];
    const sel = $("host_fixed_window");
    if (sel) {
      const cur = c.fixed_window || "";
      sel.innerHTML = wins.length
        ? wins.map((w) => `<option value="${escapeHtml(w)}">${escapeHtml(w)}</option>`).join("")
        : '<option value="">未设置常用时间段</option>';
      sel.value = wins.includes(cur) ? cur : wins[0] || "";
    }
    toggleFixed();
    renderStatus();
  }

  window.loadHost = async function (force = false) {
    const panel = $("hostPanel");
    if (!panel || panel.hidden) return;
    // 仅在打开面板时主动刷新队列，后台刷新沿用自动发布页的轮询。
    const queue = force ? window.distributionUI?.load() : null;
    if (!sameAccount()) window.resetHost();
    if (loading) return queue;
    loading = true;
    const seq = ++loadSeq;
    const owner = account, profile = owner.profile;
    try {
      const data = await api(`/api/automation?profile_dir=${encodeURIComponent(profile)}`);
      if (seq !== loadSeq || !sameAccount(owner)) return;
      if (data.profile_dir !== profile) throw Error("单计划与当前账号不符，请重新读取。");
      const refreshForm = force || snap?.profile_dir !== profile;
      snap = data;
      if (refreshForm) { fill(); showSinglePlan(true); feedback(""); }
      else renderStatus();
    } catch (e) {
      if (seq === loadSeq && sameAccount(owner)) feedback(`小红书单计划读取失败：${e.message}`);
    } finally {
      if (seq === loadSeq) loading = false;
      await queue;
    }
  };

  function readConfig() {
    if (!snap || !sameAccount() || state.restoringAccount) throw new Error("计划尚未加载，请稍候重试");
    const c = { ...snap.plan.config };
    const val = (id) => ($(id)?.value ?? "").trim();
    const num = (id) => Number($(id)?.value);
    c.root_path = val("host_root_path");
    c.mode = val("host_mode");
    c.daily_count = num("host_daily_count");
    c.window_mode = val("host_window_mode");
    const wins = Array.isArray(snap.common_windows) ? snap.common_windows : [];
    if (c.window_mode === "fixed") {
      const fw = val("host_fixed_window");
      if (!wins.includes(fw)) throw new Error("请选择一个固定时间段");
      c.fixed_window = fw;
      c.windows = [fw];
    } else {
      c.fixed_window = "";
      c.windows = wins;
    }
    c.selection = val("host_selection") === "latest" ? "latest" : "ordered";
    c.copy_mode = val("host_copy_mode");
    c.min_images = num("host_min_images");
    c.max_images = num("host_max_images");
    c.visibility = val("host_visibility");
    c.album = val("host_album");
    c.location = val("host_location");
    return c;
  }

  async function run(path, body = {}) {
    if (!snap || !sameAccount() || state.restoringAccount) return false;
    const owner = account, profile = owner.profile;
    try {
      const data = await api(path, { ...body, profile_dir: profile });
      if (!sameAccount(owner)) return false;
      if (data.profile_dir !== profile) throw Error("单计划与当前账号不符，请重新读取。");
      ++loadSeq;
      loading = false;
      snap = data;
      fill();
      return true;
    } catch (e) {
      if (!sameAccount(owner)) return false;
      feedback(e.message);
      window.alert(e.message);
      return false;
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    $("host_window_mode")?.addEventListener("change", toggleFixed);
    $("host_selection")?.addEventListener("change", () => window.syncHostFolderPreview?.());
    $("host_root_path")?.addEventListener("input", () => window.syncHostFolderPreview?.());

    $("hostChooseRoot")?.addEventListener("click", async () => {
      const owner = account;
      try {
        const d = await api("/api/choose-folder", {});
        if (!sameAccount(owner)) return;
        if (d.path) $("host_root_path").value = d.path;
        window.syncHostFolderPreview?.();
      } catch (e) { if (sameAccount(owner)) { feedback(e.message); window.alert(e.message); } }
    });

    $("hostSave")?.addEventListener("click", async () => {
      try {
        if (await run("/api/automation/save", { config: readConfig() })) feedback("规则已保存");
      } catch (e) { feedback(e.message); window.alert(e.message); }
    });

    $("hostEnable")?.addEventListener("click", async () => {
      const owner = account;
      try {
        if (!(await run("/api/automation/save", { config: readConfig() })) || !sameAccount(owner)) return;
        if ($("host_mode")?.value === "automatic") {
          const ok = window.confirm(
            `启用「${snap.plan.config.account_name || "当前账号"}」的全自动托管？\n后续符合规则的任务会自动提交，当前可见范围：${$("host_visibility")?.value || ""}`
          );
          if (!ok) return;
        }
        if (await run("/api/automation/enable", { enabled: true, auto_submit_confirmed: true })) feedback("计划已启用，后台开始静默运行");
      } catch (e) { feedback(e.message); window.alert(e.message); }
    });

    $("hostPause")?.addEventListener("click", async () => {
      if (await run("/api/automation/enable", { enabled: false })) feedback("计划已暂停");
    });

    $("hostBuild")?.addEventListener("click", async () => {
      if (await run("/api/automation/build", { limit: 10 })) feedback("已制作预览任务，点「更多设置」可逐条查看");
    });

    $("hostBind")?.addEventListener("click", async () => {
      if (await run("/api/automation/bind", {})) feedback("已绑定当前小红书账号");
    });

    $("hostMore")?.addEventListener("click", () => showView("automation"));
  });

  // 面板可见时每 15 秒刷新一次状态卡
  setInterval(() => { if (window.loadHost) window.loadHost(); }, 15000);
})();
