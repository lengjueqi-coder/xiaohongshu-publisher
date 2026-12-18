"""Reuse the established XHS image publisher in a reviewed distribution batch."""
import json
import time
import uuid
from pathlib import Path

import account_identity
import browser_profiles
import human_pace
import material_catalog
import publish_guard
from platform_publishing import digest, file_stats
from publishing_policy import schedule_minute


_PAGE_STATE_PROBE = r"""(() => {
    const visible = (el) => {
        if (!el) return false;
        const rect = el.getBoundingClientRect();
        const style = getComputedStyle(el);
        return rect.width > 0 && rect.height > 0 && style.display !== 'none'
            && style.visibility !== 'hidden' && style.opacity !== '0';
    };
    const title = document.querySelector('input[placeholder*="标题"], .d-input input');
    const body = document.querySelector('.ql-editor,.tiptap.ProseMirror,.publish-content-editor');
    const media = document.querySelector('.img-preview-area .pr,.img-preview-item,.video-preview video[src],video[src^="blob:"]');
    const dialogs = [...document.querySelectorAll('[role=dialog],.d-modal,.d-dialog,.d-modal-wrapper')]
        .filter(visible).map((el) => (el.innerText || '').replace(/\s+/g, ' ').trim()).filter(Boolean);
    // 标题框和正文编辑器都查不到时说明图文表单还没挂载；只有发布页自带的
    // “上传图文/上传视频”入口在，才能证明页面已经加载完成，不能把没加载的页面当空白。
    const mounted = Boolean(title && body);
    const labels = [...document.querySelectorAll('div,span,li,a')]
        .filter(visible).map((el) => (el.innerText || '').trim())
        .filter((text) => text === '上传图文' || text === '上传视频');
    const loaded = mounted || labels.length > 0;
    // 带 from=tab_switch 的入口会把官方草稿恢复回编辑器，属于脏页面。
    const restored = /from=tab_switch/.test(location.href)
        || dialogs.some((text) => /恢复草稿|继续编辑|离开编辑|暂存离开/.test(text));
    return {
        mounted: mounted,
        loaded: loaded,
        restored: restored,
        media: Boolean(media),
        // 空白页的前提是“页面真的加载出发布入口”（上传图文/上传视频）或表单已挂载；
        // 页面还在加载、连入口都查不到时必须算未就绪，不能当空白。
        empty: loaded && !restored && !(title && title.value.trim())
            && !(body && body.innerText.replace(/[\s\u200b\ufeff]/g, ''))
            && !media,
        url: location.href,
    };
})()"""


def work_page_state(client):
    """Only inspect an inactive app-owned tab, after verifying the workspace."""
    if not client or not browser_profiles.supports(client, 'quiet_tabs_v2'):
        raise ValueError('请先在当前 Chrome 用户资料中更新并重载 XHS Bridge 1.4.0')
    tab = account_identity._bridge_call('xhs_owned_tab', {'scope':'publish', 'create':True}, timeout=35, client=client)
    if not tab or not tab.get('id'):
        raise ValueError('无法确认小红书工作页，已暂停')
    result = account_identity._bridge_call(
        'evaluate', {'scope':'publish', 'tabId':tab['id'], 'expression':_PAGE_STATE_PROBE}, timeout=30, client=client)
    if not isinstance(result,dict) or not result.get('loaded'):
        raise ValueError('尚未读到小红书官方表单，请等待加载并核对登录后重试')
    return {**result, 'tab':tab['id']}


def submission_key(payload, binding):
    # A new batch freezes the same media in a different directory. Use the
    # reviewed bytes and official form values, independent of staging paths.
    fields = {key: payload.get(key) for key in (
        'media_type', 'title', 'content', 'tags', 'schedule_time', 'visibility',
        'original', 'allow_copy', 'activities', 'declaration', 'mentions', 'album', 'location',
        'shooting_date', 'shooting_location', 'repost_source',
    )}
    return digest({'payload': fields, 'account_id': binding['user_id'],
                   'files': [item[3] for item in binding['files']]})


def init(app):
    with app.db_connection() as db:
        db.execute('CREATE TABLE IF NOT EXISTS platform_xhs_receipts (id TEXT PRIMARY KEY, payload TEXT NOT NULL, prepared TEXT NOT NULL, binding TEXT NOT NULL, fingerprint TEXT NOT NULL, status TEXT NOT NULL, created_at REAL NOT NULL, message TEXT NOT NULL DEFAULT \'\')')
        if 'attempts' not in {r[1] for r in db.execute('PRAGMA table_info(platform_xhs_receipts)')}:
            db.execute("ALTER TABLE platform_xhs_receipts ADD COLUMN attempts TEXT NOT NULL DEFAULT '[]'")
        if 'attempted_at' not in {r[1] for r in db.execute('PRAGMA table_info(platform_xhs_receipts)')}:
            db.execute('ALTER TABLE platform_xhs_receipts ADD COLUMN attempted_at REAL')
            for token, payload, binding in db.execute('SELECT id,payload,binding FROM platform_xhs_receipts').fetchall():
                key = submission_key(json.loads(payload), json.loads(binding))
                db.execute('UPDATE platform_xhs_receipts SET fingerprint=? WHERE id=?', (key,token))


def prepare(app, request):
    if request.get('media_type') not in ('image','video'):raise ValueError('小红书素材类型无效')
    payload=dict(request.get('payload') or {})
    mode=payload.get('publish_mode')
    if mode not in (None,'scheduled','immediate') or (mode=='immediate' and payload.get('schedule_time')):
        raise ValueError('发布方式与定时时间不一致，已停止填写')
    if mode=='scheduled' or payload.get('schedule_time'):
        payload['schedule_time']=schedule_minute(payload.get('schedule_time'))
    profile=app.require_active_profile(payload)
    # 停发中的平台不碰发布页：先查停发保护，再做其他检查。
    publish_guard.ensure_allowed(app,profile,'xhs')
    remaining=human_pace.cooldown_remaining(app,profile)
    if remaining>0:
        raise ValueError(f'上次点发布被平台要求验证，冷却中（还需约 {max(1,remaining//60)} 分钟）后再碰发布页')
    identity=app.account_identity(profile)
    if not identity.get('user_id'):raise ValueError('请先在小红书模块识别当前账号')
    if len(payload.get('tags',[]))>10:raise ValueError('小红书最多 10 个话题')
    files=[payload.get('video_path')] if request['media_type']=='video' else payload.get('images',[])
    if request['media_type']=='video' and payload.get('cover'):files=files+[payload['cover']]
    if not files or any(not isinstance(f,str) or not f for f in files):raise ValueError('请选择小红书视频或图片素材')
    if request['media_type']=='video' and not material_catalog.remaining_targets(Path(files[0]).expanduser().resolve(),['xhs']):
        raise ValueError('小红书成片目录已有已发布标记，请先核对发布记录')
    if request['media_type']=='image' and any(material_catalog.is_video_cover(Path(f).expanduser().resolve()) for f in files):
        raise ValueError('成片的独立封面不能作为图文发布，请重新选择图片')
    if payload.get('expected_user_id') and payload['expected_user_id']!=identity['user_id']:
        raise ValueError('小红书任务的原账号已变化，未操作草稿')
    client=app.select_profile_connection(profile)
    if payload.get('expected_client') and payload['expected_client']!=client:
        raise ValueError('工作室的 Chrome 配对已变化，请重新核对')
    payload.update(media_type=request['media_type'],profile_dir=profile,
                   expected_user_id=identity['user_id'],expected_client=client)
    app.check_task_identity(payload)
    binding={'profile_dir':profile,'user_id':identity['user_id'],'files':file_stats(files)}
    key=submission_key(payload,binding)
    init(app)
    with app.db_connection() as db:
        if db.execute("SELECT 1 FROM platform_xhs_receipts WHERE fingerprint=? AND status IN ('submitting','submitted','unknown')",(key,)).fetchone():
            raise ValueError('小红书这份内容已经尝试发布，请先在笔记管理核对，避免重复')
        existing=db.execute("SELECT id,prepared,created_at FROM platform_xhs_receipts WHERE fingerprint=? AND status='verified' ORDER BY created_at DESC LIMIT 1",(key,)).fetchone()
    if existing:
        prepared=json.loads(existing[1]);pending=app.manual_pending(profile) or {}
        if pending.get('history_id')==prepared['history_id']:
            if request['media_type']=='image' and not (prepared.get('verification_payload') or {}).get('native_image_refs'):
                raise ValueError('旧草稿缺少图片顺序凭证，已保留原记录，请先人工核对')
            else:
                if (prepared.get('verification_payload') or {}).get('expected_client')!=client:
                    raise ValueError('旧草稿无法证明属于原 Chrome 资料，请先人工核对')

                app.verify_prepared_publish(prepared,payload)
                with app.db_connection() as db:db.execute('UPDATE platform_xhs_receipts SET created_at=? WHERE id=?',(time.time(),existing[0]))
                return {'verified':True,'receipt':existing[0],'history_id':prepared['history_id'],'message':'已恢复并重新核对小红书待提交草稿'}
    state = work_page_state(client)
    if not state.get('empty') or state.get('restored'):
        raise ValueError('小红书工作页不是干净空白页，已保留原草稿。请先核对官方页面再继续')
    payload['work_tab_id']=state['tab']
    if request['media_type']=='video':
        import platform_xhs_video
        prepared=platform_xhs_video.prepare(app,payload)
    else:
        prepared=app.prepare_publish(payload)
    app.db_set_setting('manual_pending:'+profile,{'history_id':prepared['history_id'],'title':payload.get('title'),'created_at':app.now_iso()})
    # The existing checker applies native mentions once, then verifies all settings.
    warning=''
    try:
        app.verify_prepared_publish(prepared,payload)
    except Exception as exc:
        # 合集被删除、素材不在该合集里或官方没能填上时回退为「不选合集」再核对一次，
        # 不能因为一个可选项让整组三个平台都发不出去。
        if '合集' not in str(exc) or not payload.get('album') or request['media_type']!='image':
            app.clear_manual_pending(prepared['history_id'],profile)
            raise
        wanted=str(payload.get('album') or '')
        if payload.get('album_required'):
            # 托管固定模板明确要求的合集：选不中就停下并说明原因，不能悄悄改成「不选合集」。
            app.clear_manual_pending(prepared['history_id'],profile)
            raise ValueError(f'小红书合集「{wanted}」未能选中：{str(exc)[:200]}。已停止这一步，没有改成「不选合集」，也没有提交') from exc
        payload={**payload,'album':''}
        prepared={**prepared,'verification_payload':{**prepared['verification_payload'],'album':''}}
        # 旧流程里合集只是可选项：回退为不选合集，但把这件事写明白，不再是悄悄清空。
        warning=f'合集「{wanted}」未能选中，已按「不选合集」填写并核对'
        try:
            # 页面本来就没有合集，按「不选合集」重新核对即可，避免整页重填。
            app.verify_prepared_publish(prepared,payload)
        except Exception:
            app.clear_manual_pending(prepared['history_id'],profile)
            # Never clear a nonempty page to work around an optional setting.
            raise
    effective=prepared.get('verification_payload') or {}
    if effective.get('work_tab_id')!=state['tab'] or effective.get('expected_client')!=client:
        raise ValueError('小红书工作页或浏览器关联已变化，请重新核对')
    token=uuid.uuid4().hex
    with app.db_connection() as db:
        db.execute('INSERT INTO platform_xhs_receipts (id,payload,prepared,binding,fingerprint,status,created_at) VALUES (?,?,?,?,?,?,?)',
                   (token,json.dumps(payload,ensure_ascii=False),json.dumps(prepared,ensure_ascii=False),json.dumps(binding),key,'verified',time.time()))
    result={'verified':True,'receipt':token,'history_id':prepared['history_id'],'message':'小红书素材已填写并核对，尚未提交'}
    if warning:result['warning']=warning
    return result


def _stop_for_captcha(app, profile, detail, note):
    # 安全验证完全交给本人。保留待确认页，不点击浮层、不截图、不重试。
    publish_guard.halt(app, profile, 'xhs', 'verification', '官方要求本人安全验证')
    human_pace.start_cooldown(app, profile)
    note({'action':'stop','result':'verification'})
    return 'failed', '小红书要求安全验证，已停发。请本人到官方页面处理并核对作品，再到运行状态确认。软件不会自动再次提交。'


def submit(app, request):
    init(app);token=request.get('receipt','')
    with app.db_connection() as db:
        row=db.execute('SELECT payload,prepared,binding,status,created_at FROM platform_xhs_receipts WHERE id=?',(token,)).fetchone()
    if not row or row[3]!='verified':raise ValueError('小红书校验已失效或已提交，不会自动重试')
    if not 0<=time.time()-row[4]<=1800:raise ValueError('小红书校验超过 30 分钟，请重新核对')
    payload,prepared,binding=[json.loads(v) for v in row[:3]]
    app.require_active_profile(payload)
    profile=binding['profile_dir']
    # 碰发布页之前先查停发保护：停发中的小红书不做任何页面操作。
    publish_guard.ensure_allowed(app,profile,'xhs')
    human_pace.ensure_allowed(app,profile)
    files=[payload.get('video_path')] if payload.get('media_type')=='video' else payload.get('images',[])
    if payload.get('media_type')=='video' and payload.get('cover'):files=files+[payload['cover']]
    if file_stats(files)!=binding['files']:raise ValueError('小红书素材已变化，已阻止提交')
    if payload.get('media_type')=='video' and not material_catalog.remaining_targets(Path(files[0]).expanduser().resolve(),['xhs']):
        raise ValueError('小红书成片目录已有已发布标记，请先核对发布记录')
    pending=app.manual_pending(profile) or {}
    if pending.get('history_id')!=prepared['history_id']:raise ValueError('小红书待确认页面已变化，请重新核对')
    client=app.select_profile_connection(profile)
    if (client!=payload.get('expected_client') or payload.get('expected_user_id')!=binding.get('user_id')
            or payload.get('profile_dir')!=profile or app.account_identity(profile).get('user_id')!=binding.get('user_id')):
        raise ValueError('小红书账号或浏览器关联已变化，已停止提交')
    dwell=human_pace.config(app).get('submit_dwell_seconds')
    if isinstance(dwell,(int,float)):
        time.sleep(max(0.0,float(dwell)))
    app.check_task_identity(payload)
    from publish_checks import verify
    effective=prepared.get('verification_payload') or payload
    if (not payload.get('work_tab_id') or payload.get('work_tab_id')!=effective.get('work_tab_id')
            or effective.get('expected_client')!=client):
        raise ValueError('无法确认小红书原工作页，已停止提交')
    if payload.get('media_type')=='image' and not effective.get('native_image_refs'):
        raise ValueError('这份小红书图文缺少图片核对凭证，请重新填写')
    verify(app.XHS_SKILL_DIR,effective,apply_mentions=False)
    app.require_schedule_lead(effective)
    publish_guard.ensure_allowed(app,profile,'xhs')
    if not 0<=time.time()-row[4]<=1800:
        raise ValueError('小红书校验已过期，请重新核对')
    with app.db_connection() as db:
        changed=db.execute("""UPDATE platform_xhs_receipts SET status='submitting',attempted_at=?
            WHERE id=? AND status='verified' AND NOT EXISTS (
              SELECT 1 FROM platform_xhs_receipts WHERE fingerprint=?
              AND status IN ('submitting','submitted','unknown'))""",(time.time(),token,submission_key(payload,binding))).rowcount
    if changed!=1:raise ValueError('小红书内容已提交过，请查看笔记管理')
    attempts=[]
    def note(entry):
        # 每次尝试都留档：时间、动作、结果，方便事后核对。
        attempts.append({'at':app.now_iso(),**entry})
        with app.db_connection() as db:
            db.execute('UPDATE platform_xhs_receipts SET attempts=? WHERE id=?',(json.dumps(attempts,ensure_ascii=False),token))
    note({'action':'submit','method':'click'})
    try:
        result=app.click_publish(prepared['history_id'])
    except Exception as exc:
        detail=str(exc)
        # 点过发布后连接中断、超时或结果读不到：一律按结果不明停发，等本人到笔记管理核对。
        publish_guard.halt(app,profile,'xhs',publish_guard.classify(detail) or 'unknown',detail[:200])
        note({'action':'stop','result':'error','detail':detail[:200]})
        status='unknown';message='小红书提交结果待核对：'+detail
    else:
        method=str(((result.get('confirmation') or {}) if isinstance(result,dict) else {}).get('method') or '')
        if result.get('ok'):
            app.clear_manual_pending(prepared['history_id'],profile)
            human_pace.clear_cooldown(app,profile)
            human_pace.note(app,profile,'submit-ok',method or 'click')
            note({'action':'stop','result':'confirmed','method':method or 'click'})
            status='submitted';message='小红书已收到平台提交确认，最终审核状态请到笔记管理查看'
        elif '安全验证' in str(result.get('message') or ''):
            status,message=_stop_for_captcha(app,profile,str(result['message']),note)
        else:
            # 命令返回但没有收到平台确认：不能当成已发布，也不能再点一次。
            detail=str(result.get('message') or '小红书已尝试提交，结果待核对，请勿重复发布')
            publish_guard.halt(app,profile,'xhs',publish_guard.classify(detail) or 'unknown',detail[:200])
            note({'action':'stop','result':'uncertain','method':method or 'click','detail':detail[:200]})
            status='unknown';message=detail
    with app.db_connection() as db:db.execute('UPDATE platform_xhs_receipts SET status=?,message=? WHERE id=?',(status,message,token))
    return {'status':status,'message':message,'receipt':token,'attempts':attempts}


def history(app):
    init(app)
    with app.db_connection() as db:
        rows=db.execute("SELECT id,payload,status,created_at,message FROM platform_xhs_receipts WHERE status IN ('submitting','submitted','unknown') AND json_extract(binding,'$.profile_dir')=? ORDER BY created_at DESC LIMIT 50",(app.active_profile_dir(),)).fetchall()
    return [dict(id=r[0],platform='xhs',title=json.loads(r[1]).get('title',''),status=r[2],created_at=r[3],message=r[4]) for r in rows]
