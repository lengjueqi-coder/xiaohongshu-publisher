"""Read back the creator form; fail closed for unattended submission."""
from __future__ import annotations

import json
import re
import sys
from datetime import date, datetime
from pathlib import Path
import time
import receipt_policy as receipts
from publishing_policy import schedule_minute


def page_for(skill_dir, scope="publish", expected_tab=None, client=None):
    scripts = str(skill_dir / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    from xhs.bridge import BridgePage
    page = BridgePage(scope=scope, create=scope != "publish", expected_tab=expected_tab)
    if client:
        page.client_id = client
    return page


def add_mentions(page, mentions):
    for value in mentions:
        name, sep, uid = value.partition("|")
        if not sep or not name or not re.fullmatch(r"[a-zA-Z0-9_-]{6,128}", uid):
            raise ValueError("@ 用户请按每行“昵称|小红书用户ID”填写，避免选错同名账号")
        page.evaluate("""(() => {const e=document.querySelector('.ql-editor,.tiptap.ProseMirror');if(!e)throw Error('未找到正文');
            e.focus();const r=document.createRange();r.selectNodeContents(e);r.collapse(false);
            const s=getSelection();s.removeAllRanges();s.addRange(r);document.execCommand('insertText',false,' ');})()""")
        page.type_text("@" + name, delay_ms=80)
        found = False
        for _ in range(12):
            found = page.evaluate("""(() => {const uid=UID;const visible=e=>e.getBoundingClientRect().width>0;
              const rows=Array.from(document.querySelectorAll('[data-user-id],a[href*="/user/profile/"]')).filter(visible)
                .filter(e=>!e.closest('.ql-editor,.tiptap.ProseMirror')).filter(e=>e.getAttribute('data-user-id')===uid || (e.getAttribute('href')||'').split('?')[0].endsWith('/'+uid));
              if(rows.length!==1)return false;rows[0].click();return true;})()""".replace("UID", json.dumps(uid)))
            if found:
                break
            time.sleep(0.5)
        if not found:
            raise ValueError(f"没有找到可确认用户 ID 的 @{name}，已暂停，避免选错账号")


FORM_STATE = r"""(() => {
  const visible=e=>!!e && e.getBoundingClientRect().width>0 && getComputedStyle(e).visibility!=='hidden';
  const text=e=>(e?.innerText||e?.textContent||'').trim();
  const card=Array.from(document.querySelectorAll('.custom-switch-card')).find(e=>/原创声明/.test(text(e)));
  const isOn=e=>e ? (e.querySelector('input[type="checkbox"]')?.checked ??
    (e.getAttribute('aria-checked')==='true' || /(?:^|\s)(?:checked|active|is-checked|d-switch-checked)(?:\s|$)/.test(e.className))) : null;
  const uniqueVisible=s=>{
    const nodes=Array.from(document.querySelectorAll(s)).filter(visible);
    return nodes.length===1 ? nodes[0] : null;
  };
  const scheduleSwitch=uniqueVisible('.post-time-wrapper .d-switch');
  const scheduleOn=()=>{
    if(!scheduleSwitch)return null;
    const input=scheduleSwitch.querySelector('input[type="checkbox"]');
    const aria=scheduleSwitch.getAttribute('aria-checked');
    if(aria==='true'||aria==='false'){
      if(input && input.checked!==(aria==='true'))return null;
      return aria==='true';
    }
    return isOn(scheduleSwitch);
  };
  // Try both Quill (.ql-editor) and Tiptap/ProseMirror editors — creator site migrated.
  const editor = document.querySelector('.ql-editor, [contenteditable="true"].ProseMirror, .tiptap.ProseMirror, div.tiptap')
    || document.querySelector('.ql-editor, [contenteditable="true"]');
  const choice=(selector, emptyLabels)=>{
    const controls=[...document.querySelectorAll(selector)].filter(visible);
    if(controls.length!==1)return null;
    const control=controls[0];
    const selected=control.querySelector('.d-select-content,[class*="selected-name"]');
    const lines=text(selected||control).split(/\n/).map(v=>v.trim()).filter(Boolean);
    const values=lines.filter(v=>!emptyLabels.includes(v));
    return values.length===1?values[0]:values.length===0?'':null;
  };
  const album=()=>{
    const labels=['加入合集','添加到合集','添加合集','选择合集','合集','不选择合集'];
    const primary=choice('.collection-plugin',labels);
    if(primary!==null)return primary;
    const candidates=[...document.querySelectorAll('input[placeholder="选择合集"],[role="combobox"],.d-select-content,[class*="placeholder"],[class*="select"]')]
      .filter(e=>visible(e)&&!e.closest('[contenteditable="true"],[role="dialog"],[role="listbox"]'))
      .filter(e=>e.placeholder==='选择合集'||text(e)==='选择合集')
      .filter(e=>e.tagName!=='INPUT'||!e.value);
    const leaves=candidates.filter(e=>!candidates.some(child=>child!==e&&e.contains(child)));
    return leaves.length===1?'':null;
  };
  const alerts=Array.from(document.querySelectorAll('[role="alert"],.d-toast,.d-message,.semi-toast')).filter(visible).map(text);
  const riskElements=Array.from(document.querySelectorAll('iframe[src*="captcha"],[class*="captcha"],[class*="verify-dialog"],.login-container,.login-box')).filter(visible);
  const topicSelector='.tiptap-topic,.ql-topic,[data-topic-id]';
  const topicName=e=>text(e).replace(/[\u200b\ufeff]/g,'').replace(/^#\s*/,'').replace(/\s*\[话题\]#?$/,'').trim();
  const inline=node=>{
    if(node.nodeType===Node.TEXT_NODE)return node.nodeValue;
    if(node.nodeType!==Node.ELEMENT_NODE)return '';
    if(node.matches(topicSelector))return '#'+topicName(node);
    if(node.matches('.ProseMirror-trailingBreak,[aria-hidden="true"]'))return '';
    if(node.tagName==='BR')return '\n';
    return Array.from(node.childNodes,inline).join('');
  };
  // innerText inserts CSS paragraph margins as extra blank lines. Quill and
  // Tiptap store each logical paragraph, including an empty one, as one block.
  const blocks=editor?[...editor.children]:[];
  const editorText=editor&&blocks.length&&blocks.every(e=>e.matches('p,div'))&&
    [...editor.childNodes].every(n=>n.nodeType!==Node.TEXT_NODE||!n.nodeValue.trim())
    ? blocks.map(e=>e.childNodes.length===1&&e.firstChild.nodeName==='BR'?'':inline(e)).join('\n')
    : (editor?inline(editor):'');
  return {url:location.href,timezone:Intl.DateTimeFormat().resolvedOptions().timeZone,title:document.querySelector('div.d-input input')?.value||'',content:editorText,
    image_count:Array.from(document.querySelectorAll('.img-preview-area .pr')).filter(visible).length,
    native_image_refs:IMAGE_PREVIEWS,
    album:album(),
    location:choice('.address-card-select',['添加地点','选择地点','不显示位置']),
    video:VIDEO_PREVIEW,
    submit_ready:(()=>{const b=document.querySelector('xhs-publish-btn');if(!b)return null;
      return b.getAttribute('submit-disabled')!=='true' && b.getAttribute('submit-loading')!=='true';})(),
    visibility:text(document.querySelector('div.permission-card-wrapper div.d-select-content')),
    schedule:uniqueVisible('.date-picker-container input')?.value||'',
    schedule_on:scheduleOn(),
    cover:(()=>{const area=document.querySelector('.publish-page-content-cover');if(!area)return null;
      const def=area.querySelector('.default');const bg=def?(getComputedStyle(def).backgroundImage||''):'';
      const img=area.querySelector('img');const src=img?(img.getAttribute('src')||''):'';
      return {src:(bg&&bg!=='none'?bg:src).slice(0,300),
        evidence:Array.from(area.querySelectorAll('.cover-plugin-detect')).map(e=>(e.innerText||'').trim()).filter(Boolean).join(' ').slice(0,200)};})(),
    original:isOn(card?.querySelector('.d-switch')),alerts,
    allow_copy:isOn(Array.from(document.querySelectorAll('.custom-switch-card')).find(e=>text(e)==='允许正文复制')?.querySelector('.d-switch')),
    source_note:text(document.querySelector('.publish-page-content-setting-content .wrapper .notation')),
    source_dialog:[...document.querySelectorAll('.self-shooting-contain')].some(visible),
    declaration:text(document.querySelector('.publish-page-content-setting-content .wrapper .d-select-content')),
    activities:Array.from(document.querySelectorAll('.activity-card')).filter(e=>visible(e)&&text(e.querySelector('.activity-action'))==='取消关联').map(e=>text(e.querySelector('.activity-name'))),
    topics:Array.from(editor?.querySelectorAll(topicSelector)||[]).filter(e=>!e.parentElement?.closest(topicSelector)).map(topicName),
    risky:riskElements.length>0 || alerts.some(t=>/验证码|安全验证|操作频繁|访问频繁|账号异常|限制发布|请先登录/.test(t)),
    mention_ids:Array.from(editor?.querySelectorAll('[data-user-id],[data-id],a[href*="/user/profile/"]')||[]).map(n=>n.getAttribute('data-user-id')||n.getAttribute('data-id')||(n.getAttribute('href')||'').match(/\/user\/profile\/([^?/#]+)/)?.[1]||'')};
})()""".replace("VIDEO_PREVIEW", (Path(__file__).parent / "vendor/xiaohongshu-skills/scripts/xhs/video_preview.js").read_text(encoding="utf-8").strip()).replace("IMAGE_PREVIEWS", (
    Path(__file__).parent / "vendor/xiaohongshu-skills/scripts/xhs/image_previews.js"
).read_text(encoding="utf-8").strip())


def validate_state(state, payload):
    """Check the official form against the reviewed task before submission."""
    if not isinstance(state, dict) or state.get("risky"):
        raise ValueError("出现登录、安全验证或频率限制，请在 Chrome 中处理后恢复")
    def cleaned(value):
        return str(value).replace("\r\n", "\n").replace("\r", "\n").replace("\u00a0", " ").replace("\u200b", "").strip()
    expected_title = str(payload.get("title") or "").strip()
    page_title = str(state.get("title") or "").strip()
    if expected_title != page_title:
        raise ValueError(f"发布页标题与任务不一致：期望「{expected_title[:40]}」，页面「{page_title[:40] or '空'}」")
    expected_content = cleaned(payload.get("content") or "")
    page_content = cleaned(state.get("content") or "")
    if not expected_content or not page_content.startswith(expected_content):
        actual = "空" if not page_content else f"「{page_content[:60]}…」" if len(page_content) > 60 else f"「{page_content}」"
        raise ValueError(f"发布页正文与任务不一致：期望「{expected_content[:60]}{'…' if len(expected_content) > 60 else ''}」，页面 {actual}")
    remainder = page_content[len(expected_content):].strip()
    for tag in payload.get("tags", []):
        name = cleaned(str(tag).lstrip("#"))
        for token in (f"#{name}[话题]#", f"#{name}"):
            if remainder.startswith(token):
                remainder = remainder[len(token):].lstrip()
                break
    for mention in payload.get("mentions", []):
        token = "@" + cleaned(mention.partition("|")[0])
        if remainder.startswith(token):
            remainder = remainder[len(token):].lstrip()
    if remainder:
        raise ValueError(f"发布页正文混入任务之外的内容：「{remainder[:60]}」")
    expected_images = len(payload.get("images") or [])
    if payload.get('media_type')=='video':
        video=state.get('video') or {}
        if not video.get('src'):raise ValueError('视频尚未上传完成，请确认官方页已显示视频文件')
        # Background tabs never decode the preview <video>, so duration can be
        # missing while the uploaded file is already accepted. Trust the
        # official publish button state in that case.
        if not video.get('duration') and state.get('submit_ready') is not True:
            raise ValueError('视频尚未上传或转码完成，请稍后重新核对')
        if payload.get('native_video_src') and payload['native_video_src']!=video['src']:raise ValueError('官方视频在核对后发生变化')
        if payload.get('cover'):
            cover=state.get('cover') or {}
            if not cover.get('src'):raise ValueError('小红书封面尚未设置或无法读取，已暂停')
            if not payload.get('native_cover') or payload['native_cover']!=cover['src']:
                raise ValueError('小红书独立封面在核对后发生变化，请重新填写')
    if expected_images and int(state.get("image_count") or 0) != expected_images:
        raise ValueError(f"发布页图片数量不一致：期望 {expected_images} 张，页面 {int(state.get('image_count') or 0)} 张（可能还在上传）")
    if expected_images and "native_image_refs" in payload:
        refs = payload["native_image_refs"]
        if not isinstance(refs, list) or len(refs) != expected_images or not all(refs) or refs != state.get("native_image_refs"):
            raise ValueError("小红书图片已被替换、调序或缺少上传凭证，请重新填写")
    visibility = payload.get("visibility") or "公开可见"
    if visibility not in state.get("visibility", ""):
        raise ValueError(f"无法确认可见范围为“{visibility}”，已暂停")
    if state.get("original") is None:
        raise ValueError("无法确认原创声明开关状态")
    if state["original"] is not bool(payload.get("original", True)):
        raise ValueError("发布页原创声明与任务不一致")
    for key,label in [('allow_copy','允许正文复制'),('activities','关联活动'),('declaration','内容类型声明')]:
        if key not in payload:continue
        expected=payload[key]
        actual=state.get(key)
        if key=='allow_copy' and payload.get('media_type')=='video' and actual is None and expected is True:continue
        if key=='declaration' and state.get('source_dialog'):
            raise ValueError('小红书来源声明尚未确认')
        if key=='declaration' and str(expected).startswith('内容来源声明：'):
            expected = expected.split('：', 1)[1]
            if state.get('source_note') != source_note(payload):
                raise ValueError('小红书来源声明详细信息与任务不一致')
        if key=='declaration' and not expected:expected='添加内容类型声明' if actual else ''
        if key=='activities':expected,actual=sorted(expected),sorted(actual or [])
        if expected!=actual:raise ValueError(f'小红书{label}不一致：期望 {expected}，页面 {actual}')
    if state.get('topics',[])!=[t.lstrip('#') for t in payload.get('tags',[])]:
        raise ValueError('小红书话题未绑定到对应的原生话题节点')
    scheduled = payload.get("schedule_time", "")
    mode = payload.get("publish_mode")
    if mode not in (None, "immediate", "scheduled") or (mode == "scheduled" and not scheduled) or (mode == "immediate" and scheduled):
        raise ValueError("发布方式与定时时间不一致，请重新核对")
    if scheduled:
        if payload.get("timezone") and state.get("timezone") != payload["timezone"]:
            raise ValueError("Chrome 时区与计划时区不同，请调整计划时区并重新排期，避免发布错时")
        actual = schedule_minute(state.get("schedule"))
        if actual != schedule_minute(scheduled) or state.get("schedule_on") is not True:
            raise ValueError("发布页没有保留任务要求的定时时间")
    elif state.get("schedule_on") is not False and (mode == "immediate" or "schedule_on" in state):
        raise ValueError("无法确认立即发布任务的定时开关已关闭")
    for key, label in (("album", "合集"), ("location", "地点")):
        value = payload.get(key)
        # 官方页把「未选择」读成 null，任务里是空字符串；两者是同一个状态。
        if key in payload and str(value or "").strip() != str(state.get(key) or "").strip():
            raise ValueError(f"小红书{label}与任务不一致或无法读取，请在平台核对")
    for tag in payload.get("tags", []):
        if cleaned(str(tag).lstrip("#")) not in page_content:
            raise ValueError(f"话题 #{tag} 未出现在发布正文，已暂停")
    for value in payload.get("mentions", []):
        uid = value.partition("|")[2]
        if not uid or uid not in state.get("mention_ids", []):
            raise ValueError("无法确认 @ 用户已绑定到正确的用户 ID")
    return state


def verify(skill_dir, payload, apply_mentions=False):
    page = page_for(skill_dir, expected_tab=payload.get("work_tab_id"), client=payload.get("expected_client"))
    if apply_mentions and payload.get("mentions"):
        current=page.evaluate(FORM_STATE)
        if not isinstance(current,dict) or current.get('risky'):
            raise ValueError('无法确认登录或遇到安全验证，未修改正文')
        present=set((current or {}).get('mention_ids',[]))
        missing=[value for value in payload["mentions"] if value.partition('|')[2] not in present]
        add_mentions(page, missing)
    state = page.evaluate(FORM_STATE)
    if not isinstance(state,dict) or not state.get("risky") and state.get("schedule_on") is None:
        raise ValueError("无法确认定时开关状态，请重新核对")
    return validate_state(state, payload)




def source_note(payload):
    if payload.get('declaration') == '内容来源声明：自主拍摄':
        day = str(payload.get('shooting_date') or '')
        location = str(payload.get('shooting_location') or '').strip()
        if not location or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', day):
            raise ValueError('自主拍摄需要拍摄日期和完整地点')
        date.fromisoformat(day)
        return f'拍摄于{day}，{location}'
    source = str(payload.get('repost_source') or '').strip()
    if not source:
        raise ValueError('来源转载需要填写媒体名称')
    return '信息转载于' + source


def apply_extra_settings(skill_dir, payload):
    if not any(key in payload for key in ('declaration','activities','allow_copy')):return
    page=page_for(skill_dir, expected_tab=payload.get("work_tab_id"), client=payload.get("expected_client"))
    state=page.evaluate(FORM_STATE)
    if 'allow_copy' in payload and state['allow_copy'] is not None and state['allow_copy']!=payload['allow_copy']:
        page.evaluate("""[...document.querySelectorAll('.custom-switch-card')].find(e=>e.innerText.trim()==='允许正文复制').querySelector('.d-switch').click()""")
    if 'activities' in payload:
        wanted=set(payload['activities'])
        for name in sorted(set(state['activities']) - wanted)+sorted(wanted - set(state['activities'])):
            page.evaluate("""(()=>{const cards=[...document.querySelectorAll('.activity-card')].filter(e=>e.offsetWidth&&e.querySelector('.activity-name')?.innerText.trim()===NAME);
                if(cards.length!==1)throw Error('官方页面没有唯一匹配的活动：'+NAME);
                cards[0].querySelector('.activity-action').click();})()""".replace('NAME',json.dumps(name)))
            time.sleep(.25)
    label=payload.get('declaration')
    if label == '' and state['declaration'] not in ('', '添加内容类型声明'):
        for attempt in range(3):
            page.evaluate("""(() => {
                const e=document.querySelector('.publish-page-content-setting-content .wrapper .d-select');
                e.scrollIntoView({block:'center',behavior:'instant'});
                e.dispatchEvent(new MouseEvent('mouseenter',{bubbles:true}));
                e.dispatchEvent(new MouseEvent('mouseover',{bubbles:true}));
            })()""")
            time.sleep(.35)
            point = page.evaluate("""(() => {
                const e=document.querySelector('.publish-page-content-setting-content .wrapper .d-select-suffix-clear');
                if(!e)return null;
                const r=e.getBoundingClientRect(), x=r.x+r.width/2, y=r.y+r.height/2;
                return e.contains(document.elementFromPoint(x,y)) ? {x,y} : null;
            })()""")
            if point:
                page.trusted_click_at(point['x'], point['y'])
            time.sleep(.25)
            if page.evaluate(FORM_STATE)['declaration'] in ('', '添加内容类型声明'):
                break
        else:
            raise ValueError('未能清除小红书内容声明，请在官方页面核对')
    nested = bool(label and label.startswith('内容来源声明：'))
    expected_note = source_note(payload) if nested else ''
    if label and (label.split('：')[-1] != state['declaration'] or (nested and state.get('source_note') != expected_note)):
        page.evaluate("""(()=>{const e=document.querySelector('.publish-page-content-setting-content .wrapper [tabindex]');
            e.blur();e.scrollIntoView({block:'center',behavior:'instant'});e.focus();})()""")
        for part in label.split('：'):
            for attempt in range(12):
                time.sleep(.25)
                clicked=page.evaluate("""(label=>{
                    const items=[...document.querySelectorAll('.d-option-name')].filter(e=>e.offsetWidth&&e.innerText.trim()===label);
                    if(items.length!==1)return false;
                    const option=items[0].closest('.d-option')||items[0];
                    if(label==='内容来源声明'){
                        option.dispatchEvent(new MouseEvent('mouseover',{bubbles:true}));
                        option.dispatchEvent(new MouseEvent('mouseenter',{bubbles:true}));
                    } else option.click();
                    return true;
                })("""+json.dumps(part)+")")
                if clicked:break
                if attempt==4 and part==label.split('：')[0]:
                    page.click_element('.publish-page-content-setting-content .wrapper .d-select')
            if not clicked:raise ValueError('请在小红书后台工作页手动确认声明选项：'+part)
        if nested:
            script = (Path(__file__).parent / 'static' / 'xhs-source.js').read_text()
            data = {'repost': label.endswith('来源转载'), 'source': payload.get('repost_source', '').strip(),
                    'location': payload.get('shooting_location', '').strip(), 'date': payload.get('shooting_date', '')}
            result = page.evaluate('(' + script + ')(' + json.dumps(data) + ').catch(e => ({error:e.message}))')
            if result is not True:
                raise ValueError((result or {}).get('error', '未能确认小红书来源声明'))


def read_latest_note(skill_dir, *, client):
    """读创作服务平台首页的「最新笔记」：发布后立刻出现，且天然唯一，比列表匹配可靠。"""
    if not client:raise ValueError("工作室未连接，请先核对账号")
    page = page_for(skill_dir, "management", client=client)
    page.navigate("https://creator.xiaohongshu.com/new/home")
    page.wait_for_load(timeout=30)
    for _ in range(6):
        data = page.evaluate(r"""(() => {
          const box=document.querySelector('.latest-note .note-container');
          if(!box) return null;
          const text=(box.innerText||'').trim();
          return {
            title:(text.split('\n')[0]||'').trim(),
            text:text.slice(0,300),
            cover:(box.querySelector('img')?.src||'').slice(0,300)
          };
        })()""")
        if data and data.get("title"):
            return data
        time.sleep(1)
    return None


_MANAGEMENT_VIEW = r"""(action => {
  if (location.origin !== 'https://creator.xiaohongshu.com' || location.pathname !== '/new/note-manager')
    return null;
  const visible = e => {
    const rect = e.getBoundingClientRect();
    if (!rect.width || !rect.height) return false;
    for (let n=e; n; n=n.parentElement) {
      const s=getComputedStyle(n);
      if (s.display==='none' || s.visibility!=='visible' || Number(s.opacity)===0 ||
          n.getAttribute('aria-hidden')==='true') return false;
    }
    return true;
  };
  const shown = (root, selector) => Array.from(root.querySelectorAll(selector)).filter(visible);
  const tabs = shown(document, '.tab-item');
  const active = tabs.filter(e=>e.classList.contains('tab-item--active'));
  const published = tabs.filter(e=>e.innerText.trim()==='已发布');
  if (active.length!==1 || published.length!==1) return null;
  if (action==='published' ? active[0]!==published[0] : !/^全部(?:\s*\d+)?$/.test(active[0].innerText.trim()))
    return null;

  const cards = shown(document, '.note-card');
  const pane = cards[0]?.closest('.d-tabs-pane');
  const area = pane?.closest('.notes-container');
  if (!area || cards.some(e=>e.closest('.d-tabs-pane')!==pane) ||
      shown(area, '.loading,.d-loading-mask,.d-loading-spinner,[aria-busy="true"]').length) return null;

  const rows=cards.map(e=>{
    const text=(e.innerText||'').trim();
    const title=(e.querySelector('.note-card__title')?.innerText||'').trim();
    const description=(e.querySelector('.note-card__desc,.note-card__description')?.innerText||'').trim();
    const labels=shown(e,'.note-card__status,.note-card__permission,.note-card__visibility,.permission_msg')
      .map(n=>n.innerText.trim()).filter(Boolean);
    let noteId='';
    try {
      const raw=JSON.parse(e.getAttribute('data-impression')||'{}');
      noteId=String(raw?.noteTarget?.value?.noteId||raw?.noteId||'');
    } catch (_) {}
    return {
      text, title, description, status_text:labels.join('\n'), status_source:'label',
      time:(e.querySelector('.note-card__time')?.innerText||'').trim(),
      note_id:noteId, published_context:action==='published',
      url:e.querySelector('a[href*="/explore/"],a[href*="/discovery/item/"]')?.href||''
    };
  });
  // 后台页面初始化期间可能混入两批卡片。重复作品号使整次采样失效。
  const ids=rows.map(row=>row.note_id).filter(Boolean);
  if (new Set(ids).size!==ids.length || rows.some(row=>!row.text)) return null;
  if (action==='switch') {
    published[0].click();
    return true;
  }
  return rows;
})"""


def _stable_management_cards(page, view):
    expression = _MANAGEMENT_VIEW + '(' + json.dumps(view) + ')'
    previous = None
    consecutive = 0
    for _ in range(18):
        cards = page.evaluate(expression)
        if cards and isinstance(cards, list):
            consecutive = consecutive + 1 if cards == previous else 1
            if consecutive >= 3:
                return cards
        else:
            consecutive = 0
        previous = cards
        time.sleep(.5)
    label = '已发布' if view == 'published' else '全部'
    raise ValueError(f'笔记管理“{label}”栏目或作品列表未稳定，暂时无法核实发布结果')


def read_management(skill_dir, published_only=False, *, client):
    if not client:
        raise ValueError("工作室未连接，请先核对账号")
    page = page_for(skill_dir, "management", client=client)
    page.navigate("https://creator.xiaohongshu.com/new/note-manager")
    page.wait_for_load(timeout=30)
    # 栏目先于内容出现。等默认列表稳定后才切换，避免初始化请求覆盖筛选。
    cards = _stable_management_cards(page, 'all')
    if not published_only:
        return cards
    if page.evaluate(_MANAGEMENT_VIEW + '("switch")') is not True:
        raise ValueError('未能从官方“全部”栏目切换到“已发布”，暂时无法核实发布结果')
    time.sleep(.5)
    return _stable_management_cards(page, 'published')


def match_receipt(cards, payload, *, now=None):
    """先锁定唯一笔记，再核对状态。首页同名、相邻预约和其他作品不能替代。"""
    try:
        target = receipts.slot_epoch(payload)
        reference = payload.get("receipt_reference_time")
        attempt = None
        if reference:
            dt = datetime.fromisoformat(reference)
            attempt = (dt if dt.tzinfo else dt.replace(tzinfo=receipts.BEIJING)).timestamp()
    except (ValueError, TypeError, OverflowError):
        return {"status": "unconfirmed", "reason": "缺少可靠的发布时间，请人工核对"}
    pinned = payload.get("expected_work_id")
    matches = []
    for card in cards:
        title = str(card.get("title") or "").strip()
        if not title:
            title = next((line.strip() for line in card.get("text", "").splitlines()
                          if line.strip() == payload["title"]), "")
        if not title or title != payload["title"]:
            continue
        if card.get("description") and payload.get("content"):
            content = re.sub(r"\s+", "", payload["content"])
            description = re.sub(r"\s+", "", card["description"])
            if description != content and not description.startswith(content + "#"):
                continue
        note_id = receipts.work_id(card)
        link_id = re.search(r"/(?:explore|discovery/item)/([a-zA-Z0-9_-]+)", card.get("url") or "")
        if link_id:
            if note_id and note_id != link_id[1]:
                continue
            note_id = link_id[1]
        if pinned and note_id != pinned:
            continue
        text = receipts.status_text(card, payload)
        if receipts.matches_time(card, text, target, attempt, payload.get("verified_slot") if pinned else None):
            matches.append(({**card, "note_id": note_id}, text))
    if len(matches) != 1:
        reason = "未找到作品 ID、标题和时间均匹配的唯一笔记" if pinned else "未找到唯一匹配标题和时间的笔记"
        return {"status": "unconfirmed", "reason": reason}
    card, text = matches[0]
    state, reason = receipts.classify('xhs', card, payload, text, target, time.time() if now is None else now)
    result = {"status": state, "reason": reason, "note_id": card["note_id"], "url": card.get("url", "")}
    if target is not None and card["note_id"]:
        result["verified_slot"] = target
    if state == 'unresolved':
        result.update(status='unconfirmed', check_published_filter=bool(card["note_id"]))
    return result
