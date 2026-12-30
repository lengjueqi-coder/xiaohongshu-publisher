(() => {
  'use strict';
  const fields = id => $('cs' + id);
  const tabs = new Map();
  const samples = [];
  const initialSlots = 3;
  const sampleTemplate = '标题：\n正文：';
  const titleStart = '标题：'.length;
  const drafts = new Map();
  const modes = { full: '完整引用', brief: '精简引用', none: '不引用' };
  const strategies = { auto: 'AI 优先', deepseek: '只用 AI', local: '本地模板', anthropic: '兼容接口' };
  const sources = { style: '专属范本', account: '通用范本', none: '未使用范本' };
  const hints = {
    praise: '从本次照片或拍摄备注里，挑一两个真实特点夸一夸。可以聊眼神、五官比例或镜头表现，别把没有依据的经历写进去。',
    professional: '用一个真实的拍摄选择，讲清楚为什么这么做，以及它如何服务这组照片。',
    process: '按拍摄先后分享一个具体片段。不要编造现场对话。',
    opinion: '从一个常见分歧切入，说明自己的判断和理由。',
    story: '围绕真实需求、过程和结果展开。没有记录的细节就略过。',
    painpoint: '说清客户的困扰，给出解决建议，避免贩卖焦虑。',
    knowledge: '挑一个准备或拍摄问题，分享读者可以照着做的步骤。',
    advantage: '讲自己的做法和取舍，不贬低同行，不承诺结果。',
  };
  let session = null;
  let revision = 0;

  function status(id, message, error = false) {
    const item = fields(id);
    item.textContent = message;
    item.classList.toggle('cs-error', error);
  }

  function active(view) {
    return session === view && view?.profile === state.activeProfile;
  }

  function checked(view, response) {
    if (!active(view)) return false;
    if (response.profile_dir !== view.profile) throw Error('账号已切换，请重新读取设置。');
    return true;
  }

  function normalizeStyle(entry = {}) {
    const mode = entry.mode || 'full';
    return { mode, use_common: mode !== 'none' && entry.use_common !== false, prompt: entry.prompt || '',
      samples: samples.map((_, index) => entry.samples?.[index] || '') };
  }

  function accountValues(saved) {
    return { provider: saved.provider || 'inherit', model: saved.model || '',
      engine: saved.engine || 'inherit', brief: saved.brief || '' };
  }

  function readAccount() {
    const provider = fields('Provider').value;
    const model = provider === 'deepseek' ? fields('Deepseek').value
      : provider === 'pptoken' ? fields('Pptoken').value.trim() : '';
    return { provider, model, engine: fields('Engine').value, brief: fields('Brief').value };
  }

  function refreshCopies(previous, next) {
    const before = accountValues(previous), after = accountValues(next);
    if (['provider', 'model', 'engine'].some(key => before[key] !== after[key])) {
      invalidateCopies();
      return;
    }
    const styles = [...tabs.keys()].filter(key => {
      const entry = normalizeStyle(next.styles[key]);
      return (entry.mode === 'brief' && before.brief !== after.brief) ||
        JSON.stringify(entry) !== JSON.stringify(normalizeStyle(previous.styles[key]));
    });
    if (styles.length) invalidateCopies({ styles });
  }

  // The labels are an editing aid. Keep the ten stored positions and never send blank templates.
  function sampleText(box) {
    return /^(?:标题\s*[:：]\s*)?(?:正文\s*[:：]\s*)?$/.test(box.value.trim()) ? '' : box.value;
  }

  function showSlots(count) {
    session.draft.slots.set(session.draft.style, count);
    samples.forEach((box, i) => { box.parentElement.hidden = i >= count; });
    fields('AddSample').hidden = count >= samples.length;
    fields('SampleLimit').hidden = count < samples.length;
  }

  function addSample() {
    if (!session?.data || !active(session) || session.saving) return;
    const index = session.draft.slots.get(session.draft.style);
    const box = samples[index];
    if (!box) return;
    showSlots(index + 1);
    box.focus({ preventScroll: true });
    box.setSelectionRange(titleStart, titleStart);
    box.parentElement.scrollIntoView({ block: 'nearest' });
  }

  function readStyle() {
    const mode = fields('Mode').value;
    return { mode, use_common: mode !== 'none' && fields('Common').checked,
      prompt: fields('Prompt').value, samples: samples.map(sampleText) };
  }

  function renderModels() {
    const provider = fields('Provider').value;
    fields('SharedField').hidden = provider !== 'inherit';
    fields('DeepseekField').hidden = provider !== 'deepseek';
    fields('PptokenField').hidden = provider !== 'pptoken';
  }

  function renderAccount() {
    const { data, draft } = session;
    const { defaults, settings } = data;
    const account = draft.account || accountValues(settings);
    fields('Provider').value = account.provider;
    fields('Engine').value = account.engine;
    fields('Inherit').textContent = '跟随共享策略 · ' + (strategies[defaults.engine] || 'AI 优先');
    fields('SharedModel').value = (defaults.provider === 'pptoken' ? 'PPToken' : 'DeepSeek') + ' · ' + (defaults.model || '未填写模型');
    const deepseek = account.provider === 'deepseek' ? account.model : defaults.deepseek_model;
    fields('Deepseek').value = deepseek || 'deepseek-v4-pro';
    if (!fields('Deepseek').value) fields('Deepseek').value = 'deepseek-v4-pro';
    fields('Pptoken').value = account.provider === 'pptoken' ? account.model : (defaults.pptoken_model || '');
    fields('ProfileText').textContent = data.profile_text || '当前账号还没有保存画像。';
    fields('Brief').value = account.brief;
    fields('Confirm').checked = Boolean(account.brief.trim()) && (draft.account ? draft.confirmed : true);
    fields('Suggest').disabled = !data.suggested_brief;
    fields('Notes').value = draft.notes;
    renderModels();
  }

  function renderMode() {
    const mode = fields('Mode').value;
    fields('BriefEditor').hidden = mode !== 'brief';
    fields('Common').disabled = mode === 'none';
    if (mode === 'none') fields('Common').checked = false;
    fields('ProfileDetails').hidden = mode === 'none';
    fields('ModeHint').textContent = {
      full: '使用已保存的账号画像、关键词和补充说明。',
      brief: '只引用下方确认过的画像。编辑精简画像不会修改原文。',
      none: '不使用账号画像、通用提示词和通用范本。',
    }[mode];
  }

  function updateCounts() {
    const { draft } = session;
    const engine = fields('Engine').value === 'inherit' ? session.data.defaults.engine : fields('Engine').value;
    const vision = fields('Source').value === 'current' && fields('Vision').checked;
    fields('Trial').textContent = vision ? '识图试生成一条' : engine === 'local' ? '本地试生成一条' : '试生成一条';
    const count = samples.filter(sampleText).length;
    fields('SampleCount').textContent = count + ' / 10';
    fields('PromptCount').textContent = fields('Prompt').value.length.toLocaleString() + ' / 10,000';
    for (const [key, button] of tabs) {
      button.setAttribute('aria-pressed', String(key === draft.style));
      const dirty = draft.styles.has(key);
      button.classList.toggle('cs-dirty', dirty);
      button.title = styleLabel(key) + (dirty ? '（未保存）' : '');
      button.setAttribute('aria-label', button.title);
    }
    fields('SaveLabel').textContent = '保存「' + styleLabel(draft.style) + '」和账号共用设置';
    const others = draft.styles.size - Number(draft.styles.has(draft.style));
    const dirty = draft.styles.has(draft.style) || draft.account;
    status('Status', (dirty ? '当前有未保存的修改。' : '') + (others ? '另有 ' + others + ' 个类型待单独保存。' : (dirty ? '' : '模型、策略和已确认的精简画像由本账号共用。')));
  }

  function renderStyle() {
    const { data, draft } = session;
    const key = draft.style;
    const entry = draft.styles.get(key) || normalizeStyle(data.settings.styles[key]);
    fields('Style').textContent = styleLabel(key);
    fields('Mode').value = entry.mode;
    fields('Common').checked = entry.use_common;
    fields('Prompt').value = entry.prompt;
    fields('Prompt').placeholder = '例如，' + hints[key];
    fields('PromptLabel').textContent = styleLabel(key) + ' · 前置提示词';
    // Reveal previously filled slots even when an older editor left gaps between entries.
    let count = draft.slots.get(key) || initialSlots;
    samples.forEach((box, index) => {
      box.value = entry.samples[index] || sampleTemplate;
      if (entry.samples[index]) count = Math.max(count, index + 1);
    });
    showSlots(count);
    renderMode();
    updateCounts();
    status('TrialStatus', '');
  }

  function edit() {
    if (!session?.data || !active(session)) return;
    revision++;
    const { data, draft } = session;
    const entry = readStyle();
    const account = readAccount();
    if (JSON.stringify(entry) === JSON.stringify(normalizeStyle(data.settings.styles[draft.style]))) draft.styles.delete(draft.style);
    else draft.styles.set(draft.style, entry);
    draft.account = JSON.stringify(account) === JSON.stringify(accountValues(data.settings)) ? null : account;
    draft.confirmed = fields('Confirm').checked;
    draft.notes = fields('Notes').value;
    updateCounts();
    status('TrialStatus', '');
  }

  function currentMaterial() {
    return { files: (state.current?.selected_images || []).filter(file => !state.excluded.has(file)),
      notes: $('notes').value.trim(), model_name: $('modelName').value.trim(), tags: tagsFromInput() };
  }

  function renderSource() {
    const material = currentMaterial();
    session.material = JSON.stringify(material);
    const available = Boolean(material.files.length || material.notes || material.model_name);
    fields('CurrentOption').disabled = !available;
    fields('CurrentOption').textContent = available ? '发布页当前素材' : '发布页暂无素材';
    if (!available) fields('Source').value = 'test';
    const current = fields('Source').value === 'current';
    fields('NotesField').hidden = current;
    fields('Material').hidden = !current;
    fields('Vision').checked = false;
    fields('Vision').disabled = !material.files.length;
    fields('MaterialInfo').textContent = current ? [state.current?.name, material.files.length + ' 张图',
      material.model_name, material.notes || '未填写拍摄备注'].filter(Boolean).join(' · ') : '';
    fields('VisionInfo').textContent = '默认只使用文字。视觉模型 · ' + (session.data.defaults.vision_model || '未设置');
  }

  function payload() {
    if (!active(session) || state.accountBusy || state.restoringAccount) throw Error('账号正在切换，请稍后再试。');
    const style = session.draft.style;
    const entry = readStyle();
    const account = readAccount();
    if (account.provider !== 'inherit' && !account.model) {
      fields('Pptoken').focus();
      throw Error('请填写文案模型 ID。');
    }
    const confirmed = fields('Confirm').checked && account.brief.trim();
    if (entry.mode === 'brief' && !confirmed) {
      (account.brief.trim() ? fields('Confirm') : fields('Brief')).focus();
      throw Error('请先填写并勾选确认精简画像。');
    }
    // A draft brief must never silently replace the saved one while editing a full/none type.
    if (!confirmed) account.brief = session.data.settings.brief || '';
    return { profile_dir: session.profile, style, settings: { ...account, styles: { [style]: entry } } };
  }

  async function save() {
    const view = session;
    if (!view?.data || view.saving) return;
    try {
      const body = payload();
      const { draft } = view;
      const unsavedBrief = fields('Brief').value !== body.settings.brief;
      // 只提交本次改动的共用设置，避免另一个窗口刚保存的模型或精简画像被旧值覆盖。
      const saved = accountValues(view.data.settings);
      if (body.settings.provider === saved.provider && body.settings.model === saved.model) {
        delete body.settings.provider;
        delete body.settings.model;
      }
      if (body.settings.engine === saved.engine) delete body.settings.engine;
      if (body.settings.brief === saved.brief) delete body.settings.brief;
      view.saving = true;
      fields('Editor').inert = true;
      fields('Save').disabled = true;
      status('Status', '正在保存…');
      const data = await api('/api/copy/settings', body);
      if (!checked(view, data)) return;
      refreshCopies(view.data.settings, data.settings);
      view.data = data;
      draft.styles.delete(body.style);
      draft.account = unsavedBrief ? { ...accountValues(data.settings), brief: fields('Brief').value } : null;
      draft.confirmed = !unsavedBrief;
      renderAccount();
      renderStyle();
      const remaining = draft.styles.size ? '另有 ' + draft.styles.size + ' 个类型待单独保存。' : '';
      status('Status', '已保存「' + styleLabel(body.style) + '」和账号共用设置。' + remaining +
        (unsavedBrief ? '未确认的精简画像仍是草稿。' : ''));
    } catch (error) {
      if (active(view)) status('Status', error.message, true);
    } finally {
      if (active(view)) {
        view.saving = false;
        fields('Editor').inert = false;
        fields('Save').disabled = false;
      }
    }
  }

  function result(data, useVision) {
    const { preview, copy } = data;
    const local = !useVision && preview.engine === 'local';
    fields('ResultTitle').textContent = styleLabel(preview.style) + (copy ? ' · 试写结果' : ' · 提示词预览');
    fields('ResultMeta').textContent = local ? '本地模板 · 未调用模型' : [preview.provider, preview.model, modes[preview.mode],
      sources[preview.sample_source] + (preview.sample_count ? ' ' + preview.sample_count + ' 条' : '')].filter(Boolean).join(' · ');
    fields('Result').hidden = !copy;
    fields('TitleText').textContent = copy?.title || '';
    fields('Content').textContent = copy?.content || '';
    fields('PromptDetails').open = local || !copy;
    fields('PromptText').textContent = local ? preview.prompt : [preview.system && ('系统提示词\n' + preview.system),
      '写作提示词\n' + preview.prompt].filter(Boolean).join('\n\n');
    fields('Dialog').showModal();
    fields('Dialog').scrollTop = 0;
  }

  async function trial(generate) {
    const view = session;
    if (!view?.data || view.pending || view.saving) return;
    const start = revision;
    try {
      const body = payload();
      const current = fields('Source').value === 'current';
      const material = current ? currentMaterial() : { files: [], model_name: '', notes: fields('Notes').value.trim(), tags: [] };
      if (current && JSON.stringify(material) !== view.material) {
        renderSource();
        updateCounts();
        throw Error('发布页素材已变化，请核对后重新选择是否识图。');
      }
      const useVision = current && fields('Vision').checked;
      if (useVision && !material.files.length) throw Error('请先在发布页选择图片。');
      view.pending = true;
      fields('Trial').disabled = fields('Preview').disabled = true;
      status('TrialStatus', generate ? '正在试写…' : '正在整理提示词…');
      const data = await api(generate ? '/api/copy/trial' : '/api/copy/preview', {
        ...body, ...material, use_vision: useVision, files: useVision ? material.files : [],
      });
      if (!checked(view, data) || $('pageCopySettings').style.display === 'none') return;
      if (start !== revision || (current && JSON.stringify(currentMaterial()) !== view.material)) {
        status('TrialStatus', '内容、素材或类型已变化，旧结果已忽略。');
        return;
      }
      status('TrialStatus', '');
      result(data, useVision);
    } catch (error) {
      if (active(view) && start === revision) status('TrialStatus', error.message, true);
    } finally {
      if (active(view)) {
        view.pending = false;
        fields('Trial').disabled = fields('Preview').disabled = false;
      }
    }
  }

  function reset() {
    revision++;
    session = null;
    if (fields('Dialog').open) fields('Dialog').close();
    fields('ProfileDetails').open = false;
    fields('Editor').hidden = true;
    fields('Editor').inert = false;
    fields('Loading').hidden = false;
    fields('Retry').hidden = true;
    fields('Save').disabled = fields('Trial').disabled = fields('Preview').disabled = false;
    fields('Source').value = 'test';
    for (const id of ['Vision', 'Common', 'Confirm']) fields(id).checked = false;
    for (const id of ['Brief', 'Prompt', 'Notes', 'Pptoken', 'SharedModel']) fields(id).value = '';
    for (const id of ['Account', 'ProfileText', 'MaterialInfo', 'VisionInfo', 'ResultMeta', 'TitleText', 'Content', 'PromptText', 'Status', 'TrialStatus']) fields(id).textContent = '';
    samples.forEach(box => { box.value = ''; });
    status('LoadStatus', '正在读取文案设置…');
  }

  async function open() {
    if (session?.saving && active(session)) return;
    reset();
    const profile = state.activeProfile;
    const account = state.accounts.find(item => item.dir === profile);
    fields('Account').textContent = [account?.label || profile, account?.identity?.nickname].filter(Boolean).join(' · ');
    const view = session = { profile };
    try {
      const data = await api('/api/copy/settings?profile_dir=' + encodeURIComponent(profile));
      if (!checked(view, data)) return;
      view.data = data;
      if (!drafts.has(profile)) drafts.set(profile, { style: 'praise', styles: new Map(), slots: new Map(), notes: '' });
      view.draft = drafts.get(profile);
      renderAccount();
      renderStyle();
      renderSource();
      fields('Loading').hidden = true;
      fields('Editor').hidden = false;
    } catch (error) {
      if (active(view)) {
        status('LoadStatus', error.message, true);
        fields('Retry').hidden = false;
      }
    }
  }

  for (const key of Object.keys(hints)) {
    const button = document.createElement('button');
    button.type = 'button';
    button.dataset.copyType = key;
    button.textContent = styleLabel(key);
    button.addEventListener('click', () => {
      if (!session?.data || !active(session) || session.saving || session.draft.style === key) return;
      revision++;
      session.draft.style = key;
      renderStyle();
    });
    fields('Types').append(button);
    tabs.set(key, button);
  }

  for (let i = 1; i <= 10; i++) {
    const label = document.createElement('label');
    label.textContent = '范本 ' + String(i).padStart(2, '0');
    const box = document.createElement('textarea');
    box.id = 'csSample' + i;
    box.maxLength = 2000;
    box.rows = 4;
    box.placeholder = sampleTemplate;
    box.addEventListener('focus', () => {
      if (box.value === sampleTemplate) box.setSelectionRange(titleStart, titleStart);
    });
    box.addEventListener('keydown', event => {
      if (event.key !== 'Enter' || event.isComposing || event.keyCode === 229 ||
          event.shiftKey || event.ctrlKey || event.metaKey || event.altKey) return;
      const end = box.value.indexOf('\n');
      if (end < titleStart || !box.value.startsWith('标题：') || !box.value.startsWith('\n正文：', end) ||
          box.selectionStart !== end || box.selectionEnd !== end) return;
      event.preventDefault();
      const start = end + '\n正文：'.length;
      box.setSelectionRange(start, start);
    });
    box.addEventListener('paste', event => {
      if (box.value !== sampleTemplate) return;
      const text = event.clipboardData?.getData('text/plain')?.trim();
      if (!text || !/^标题\s*[:：]/.test(text)) return;
      event.preventDefault();
      if (text.length > box.maxLength) {
        status('Status', '范本超过 2,000 字，请缩短后再粘贴。', true);
        return;
      }
      box.setRangeText(text, 0, box.value.length, 'end');
      edit();
    });
    label.append(box);
    fields('Samples').append(label);
    samples.push(box);
  }

  fields('AddSample').addEventListener('click', addSample);
  fields('Provider').addEventListener('change', renderModels);
  fields('Mode').addEventListener('change', renderMode);
  fields('Source').addEventListener('change', renderSource);
  fields('Brief').addEventListener('input', () => { fields('Confirm').checked = false; });
  fields('Suggest').addEventListener('click', () => {
    if (fields('Brief').value.trim() && !window.confirm('用建议稿替换正在编辑的精简画像？原账号画像会保留。')) return;
    fields('Brief').value = session.data.suggested_brief;
    fields('Confirm').checked = false;
    fields('Brief').focus();
    edit();
  });
  fields('Editor').addEventListener('input', edit);
  fields('Editor').addEventListener('change', edit);
  fields('Save').addEventListener('click', save);
  fields('Retry').addEventListener('click', open);
  fields('Preview').addEventListener('click', () => trial(false));
  fields('Trial').addEventListener('click', () => trial(true));
  fields('Close').addEventListener('click', () => fields('Dialog').close());
  window.addEventListener('beforeunload', event => {
    if (![...drafts.values()].some(draft => draft.account || draft.styles.size)) return;
    event.preventDefault();
    event.returnValue = true;
  });
  window.copySettings = { open, reset };
})();
