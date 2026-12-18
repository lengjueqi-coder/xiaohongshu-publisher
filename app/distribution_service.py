"""Durable publication batches. Browser actions have at most one uncertain attempt."""
from __future__ import annotations
import hashlib
import json
import random
import shutil
import sqlite3
import threading
import time
from datetime import datetime
import uuid
from pathlib import Path
from platform_publishing import validate, file_stats, digest, channels_short_title
from publishing_policy import schedule_minute
import media_ledger
import material_catalog
import platform_xhs
import publish_guard
import published_marks
import mark_recovery
import distribution_plans
import human_pace
import receipt_policy as receipts

NAMES={'xhs':'小红书','douyin':'抖音','channels':'视频号'}
RECEIVED={'submitted','accepted','reviewing','published','scheduled'}
TERMINAL=RECEIVED|{'cancelled'}
RETRYABLE={'queued','preparing','verified','failed','deferred'}
# 组与组之间至少隔 8～20 分钟，与单条队列同一档，避免做完一组马上接着发下一组。
GROUP_GAP=(480.0,1200.0)
# 组内节奏：打开官方页面前、点击提交前、提交后各留一个自然停顿。
PAUSE_BEFORE_PAGE=(1.5,3.5)
PAUSE_BEFORE_CLICK=(3.0,6.0)
PAUSE_AFTER_CLICK=(1.5,3.5)
# 视频号图文单张上限 20MB；同一组分发共用一份成品，所以超过上限的一律先压到这个大小以内。
IMAGE_LIMIT=20*1024**2
# 图文每条的张数上限。三个平台共用同一份成品，所以按所选平台里最严的那个核对。
IMAGE_COUNT_LIMITS={'xhs':18,'douyin':35,'channels':18}


def fit_image(path,limit=IMAGE_LIMIT):
    """把超过平台上限的图片压成 JPEG，返回实际使用的路径。"""
    import io
    from PIL import Image
    path=Path(path)
    if path.suffix.lower() not in {'.jpg','.jpeg','.png','.webp'} or path.stat().st_size<=limit:
        return path
    with Image.open(path) as opened:
        image=opened.convert('RGB')
    for scale,quality in ((1,88),(1,80),(0.85,82),(0.7,82),(0.55,80)):
        candidate=image if scale==1 else image.resize((max(1,int(image.width*scale)),max(1,int(image.height*scale))),Image.LANCZOS)
        buffer=io.BytesIO()
        candidate.save(buffer,'JPEG',quality=quality,optimize=True)
        if buffer.tell()<=limit:
            target=path.with_suffix('.jpg')
            target.write_bytes(buffer.getvalue())
            if target!=path:
                path.unlink(missing_ok=True)
            return target
    raise ValueError('图片压缩后仍超过平台上限：'+path.name)


def init_tables(db):
    db.execute('CREATE TABLE IF NOT EXISTS distribution_results (batch_id TEXT NOT NULL,platform TEXT NOT NULL,result TEXT NOT NULL,PRIMARY KEY(batch_id,platform))')
    db.execute('''CREATE TABLE IF NOT EXISTS distribution_batches (
        id TEXT PRIMARY KEY, request_id TEXT UNIQUE NOT NULL, profile TEXT NOT NULL,
        state TEXT NOT NULL, source_key TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL,
        updated_at REAL NOT NULL, message TEXT NOT NULL DEFAULT '')''')
    db.execute('''CREATE TABLE IF NOT EXISTS distribution_steps (
        batch_id TEXT NOT NULL, platform TEXT NOT NULL, payload TEXT NOT NULL,
        binding TEXT NOT NULL, state TEXT NOT NULL, receipt TEXT NOT NULL DEFAULT '',
        message TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL,
        PRIMARY KEY(batch_id,platform))''')
    if 'prepare_only' not in {r[1] for r in db.execute('PRAGMA table_info(distribution_batches)')}:
        db.execute('ALTER TABLE distribution_batches ADD COLUMN prepare_only INTEGER NOT NULL DEFAULT 0')
    # plan_run：由每日计划自动排队时记下的计划运行编号；本人逐条确认后清空，不再依赖计划状态。
    if 'plan_run' not in {r[1] for r in db.execute('PRAGMA table_info(distribution_batches)')}:
        db.execute("ALTER TABLE distribution_batches ADD COLUMN plan_run TEXT NOT NULL DEFAULT ''")
    # distribution_renders：图文托管的加工记录（原件摘要、输出摘要、所用参数），补发和上传前按它核对。
    db.execute('CREATE TABLE IF NOT EXISTS distribution_renders (batch_id TEXT PRIMARY KEY,render TEXT NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS distribution_pacing (id INTEGER PRIMARY KEY, next_at REAL NOT NULL)')
    published_marks.init(db)
    distribution_plans.init_tables(db)


class DistributionService:
    def __init__(self,app,publisher):
        self.app=app;self.publisher=publisher;self.stop=threading.Event();self.wake=threading.Event()
        self.lock=threading.RLock();self.thread=None;self.active=''
        self.execution=threading.Lock()
        self.next_group_at=0.0
        with app.db_connection() as db:
            init_tables(db)
            media_ledger.init(db)
            gap=db.execute('SELECT next_at FROM distribution_pacing WHERE id=1').fetchone()
            if gap:
                self.next_group_at=time.monotonic()+max(0,gap[0]-time.time())
            db.execute("UPDATE distribution_steps SET state='unknown',message='软件在提交阶段退出，请先核对官方作品，禁止自动重发' WHERE state='submitting'")
            db.execute("UPDATE distribution_steps SET state='queued',message='已恢复尚未提交的任务' WHERE state='preparing'")
            db.execute("""UPDATE distribution_batches SET state='attention',message='手动单发中断，请核实后再继续'
                          WHERE state='running' AND request_id LIKE 'single-image:%'""")
            db.execute("UPDATE distribution_batches SET state='queued' WHERE state='running'")
            db.execute("UPDATE distribution_batches SET state='attention',message='存在待核实的提交' WHERE id IN (SELECT batch_id FROM distribution_steps WHERE state='unknown')")
            for (batch,) in db.execute("""SELECT json_extract(config,'$.only_preview.batch_id')
                    FROM distribution_plans WHERE json_extract(config,'$.only_preview.batch_id') IS NOT NULL""").fetchall():
                distribution_plans.finish_preview_batch(db,batch)
            # 重启不能让失去计划或授权的自动批次复活：先记下排队中的自动批次，出了事务再逐个核对。
            stale=[row[0] for row in db.execute("SELECT id FROM distribution_batches WHERE state='queued' AND plan_run<>''").fetchall()]
        # 重启后继续保护未决任务：还有「结果待核实」步骤的平台保持停发，直到本人核对并解除。
        publish_guard.protect_unresolved(self.app)
        for batch_id in stale:
            reason=self.auto_batch_reason(self.snapshot(batch_id=batch_id)['batches'][0])
            if reason:self.park_auto_batch(batch_id,reason)

    def snapshot(self,profile=None,batch_id=None):
        with self.app.db_connection() as db:
            db.row_factory=sqlite3.Row
            if batch_id:rows=db.execute('SELECT * FROM distribution_batches WHERE id=?',(batch_id,)).fetchall()
            else:rows=db.execute('SELECT * FROM distribution_batches WHERE profile=? ORDER BY created_at DESC LIMIT 50',(profile or self.app.active_profile_dir(),)).fetchall()
            result=[]
            for row in rows:
                item=dict(row);steps=db.execute('SELECT * FROM distribution_steps WHERE batch_id=? ORDER BY rowid',(row['id'],)).fetchall()
                item['steps']=[{**dict(step),'payload':json.loads(step['payload']),'binding':json.loads(step['binding'])} for step in steps]
                for step in item['steps']:
                    evidence=db.execute('SELECT result FROM distribution_results WHERE batch_id=? AND platform=?',(row['id'],step['platform'])).fetchone()
                    if evidence:step['result']=json.loads(evidence[0])
                    self._describe_receipt(step)
                if any(step.get('receipt_warning') for step in item['steps']):
                    item['receipt_warning'] = '历史发布标记待复核，原记录和素材占用已保留，不会自动重发'
                    if item['state']=='published':
                        item['message'] = item['receipt_warning']
                elif item['state']=='published' and '将在所选时间发表' in item['message']:
                    item['message'] = '所选平台均已核实发布'
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='media_sources'").fetchone():
                    source=db.execute('SELECT source FROM media_sources WHERE batch=?',(row['id'],)).fetchone()
                    if source and source[0]:
                        try:item['source']=json.loads(source[0])
                        except ValueError:item['source']={}
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='distribution_renders'").fetchone():
                    render=db.execute('SELECT render FROM distribution_renders WHERE batch_id=?',(row['id'],)).fetchone()
                    if render and render[0]:
                        try:item['render']=json.loads(render[0])
                        except ValueError:item['render']={}
                # 素材指纹、平台标记和已发布状态都由数据库回读，界面不再自己猜。
                shas=[r[0] for r in db.execute('SELECT sha FROM media_claims WHERE owner=?',('batch:'+row['id'],))]
                item['fingerprint']=hashlib.sha256('\n'.join(sorted(set(shas))).encode()).hexdigest()[:16] if shas else ''
                item['marks']=published_marks.for_batch(db,row['id'])
                result.append(item)
        return {'batches':result,'busy':bool(self.active)}

    @staticmethod
    def _describe_receipt(step):
        """旧标记只提示复核，不能自动撤销标记、释放占用或把原批次变成可重试。"""
        if step['state'] not in RECEIVED | {'unknown'}:
            return
        payload = step['payload'].get('payload',step['payload'])
        result = step.get('result') or {}
        try:
            target = receipts.slot_epoch(payload)
            if target and target > time.time():
                step['publication_pending'] = True
            if step['state'] != 'published':
                return
            manual = step['message'].startswith('用户已在官方作品管理确认')
            checked = float(step['updated_at'] if manual else result.get('checked_at') or step['updated_at'])
            if target and (target > checked or target > time.time()):
                step['receipt_warning'] = '历史标记早于预约时间，请在官方作品管理核对'
            elif not manual and (not receipts.work_id(result) or result.get('status') != 'published'):
                step['receipt_warning'] = '旧记录缺少完整的作品编号或发布回执，请人工核对'
            elif not manual and result.get('official_text'):
                card = {'text':result['official_text']}
                state, _ = receipts.classify(step['platform'], card, payload, receipts.status_text(card, payload), target, checked)
                if state in ('unconfirmed','rejected','scheduled','reviewing'):
                    step['receipt_warning'] = '历史回执含有与发布标记不一致的状态，请核对原作品'
        except (TypeError,ValueError):
            step['publication_pending'] = True
            step['receipt_warning'] = '旧记录的时间无法核实，请人工核对'

    def preflight(self,request):
        profile=str(request.get('profile_dir') or self.app.active_profile_dir())
        targets=request.get('targets')
        if not isinstance(targets,dict) or not targets or set(targets)-set(NAMES):raise ValueError('请选择至少一个有效分发平台')
        prepared={};bindings={}
        for platform,raw in targets.items():
            if platform=='xhs':
                if raw.get('media_type') not in ('image','video'):raise ValueError('小红书素材类型无效')
                d=dict(raw.get('payload') or {});d['profile_dir']=profile
                self.app.require_active_profile(d)
                identity=self.app.account_identity(profile)
                if not identity.get('user_id'):raise ValueError('请在小红书模块先识别当前账号')
                expected=(request.get('expected_accounts') or {}).get('xhs')
                if any(uid and uid != identity['user_id'] for uid in (expected, d.get('expected_user_id'))):
                    raise ValueError('小红书账号已切换，请重新确认')
                if raw['media_type']=='image':self.app.validate_note_image_count(d.get('images',[]),require_one=True)
                else:
                    video=Path(d.get('video_path',''))
                    if not video.is_file() or video.suffix.lower() not in ('.mp4','.mov','.m4v','.webm'):raise ValueError('请选择有效的小红书视频')
                if not str(d.get('title','')).strip() or not str(d.get('content','')).strip():raise ValueError('小红书标题、正文不能为空')
                if len(d['title'])>20 or len(d['content'])>1000 or len(d.get('tags',[]))>10:raise ValueError('小红书文案或话题超限')
                if d.get('publish_mode') == 'scheduled':
                    d['schedule_time'] = schedule_minute(d.get('schedule_time'))
                elif d.get('publish_mode') == 'immediate' and d.get('schedule_time'):
                    raise ValueError('立即发布与已有定时冲突，请重新核对')
                bindings[platform]={'profile_dir':profile,'account_id':identity['user_id'],'account':identity.get('nickname') or profile}
                client=self.app.bridge_client(profile) if hasattr(self.app,'bridge_client') else None
                if client:
                    bindings[platform]['client_id']=client
                    d['expected_client']=client
                prepared[platform]={'media_type':raw['media_type'],'payload':d}
            else:
                # 小红书同组会先把图片压缩成发布成品，原始大图在入队前不做大小判定。
                d=validate(raw,defer_size=request.get('sync_from')=='xhs' and raw.get('media_type')=='image')
                if d['platform']!=platform:raise ValueError('分发目标与发布参数不一致')
                binding=self.publisher.binding(platform)
                expected=(request.get('expected_accounts') or {}).get(platform)
                if expected and expected!=binding.get('account_id'):
                    raise ValueError(NAMES[platform]+'账号已切换，请重新确认')
                if not binding.get('account_id'):raise ValueError(NAMES[platform]+'账号尚未核实，请重新连接')
                bindings[platform]=binding;prepared[platform]=d
        self._check_shared_post(request, prepared)
        return profile,prepared,bindings

    @staticmethod
    def _check_shared_post(request, targets):
        """先和单发确认过的稿件比对，再统一暂存。不同平台允许各自选择合集和官方设置。"""
        source = request.get('source_payload') if request.get('sync_from') == 'xhs' else None
        expected = request.get('expected_accounts')
        if source is not None and not isinstance(source, dict):
            raise ValueError('同步原稿格式错误，请重新确认')
        if source is not None and expected is not None and (
                set(expected) != set(targets) or not all(expected.values())):
            raise ValueError('勾选平台与已确认账号不一致，请重新确认')
        kinds = {raw['media_type'] for raw in targets.values()}
        if len(kinds) != 1:
            raise ValueError('同一组不能混用图片和视频，请重新确认素材')
        video = 'video' in kinds

        def paths(data):
            files = data.get('files')
            if files is None:
                files = [data.get('video_path')] if video else data.get('images')
            if not files or not all(isinstance(p, str) and p for p in files):
                raise ValueError('同步原稿缺少素材，请重新选择')
            return [Path(p).expanduser().resolve() for p in files]

        def cover(data):
            return Path(data['cover']).expanduser().resolve() if data.get('cover') else None

        def timing(data):
            mode, slot = data.get('publish_mode', 'immediate'), data.get('schedule_time', '')
            if mode == 'scheduled':
                return mode, schedule_minute(slot)
            if mode != 'immediate' or slot:
                raise ValueError('发布方式与定时时间不一致，已停止制作')
            return mode, ''

        first = source
        for platform, raw in targets.items():
            d = raw['payload'] if platform == 'xhs' else raw
            if first is None:
                first = d
            if video and (paths(first) != paths(d) or cover(first) != cover(d)):
                raise ValueError('各平台的成片或独立封面不一致，已停止制作')
            if source is None:
                continue
            if not video and paths(source) != paths(d):
                raise ValueError('勾选的图片或顺序与同步原稿不一致')
            if any(d.get(k) != source.get(k) for k in ('title', 'content', 'tags')):
                raise ValueError('标题、正文或话题与同步原稿不一致')
            if timing(d) != timing(source):
                raise ValueError('各平台的定时时间或发布方式与同步原稿不一致')
            if video and platform == 'channels':
                short = channels_short_title(source['title'])
                if not 6 <= len(short) <= 16 or d.get('short_title') != short:
                    raise ValueError('视频号短标题须与本组标题一致且为 6～16 字，请重新确认')
            if platform == 'xhs' and d.get('album'):
                d['album_required'] = True

    def source_files(self,targets,request):
        """Original bytes of every target decide occupancy, never the staged copy."""
        result={}
        for platform,raw in targets.items():
            d=raw['payload'] if platform=='xhs' else raw
            if platform=='xhs' and raw.get('media_type')=='video':
                names=[d.get('video_path','')]
            else:
                names=list(d.get('images' if platform=='xhs' else 'files') or [])
            for name in names:
                if not isinstance(name,str) or not name:
                    raise ValueError('素材路径无效，请重新选择')
                path=Path(name).expanduser()
                if not path.is_file():
                    raise ValueError('素材不存在或尚未保存完成：'+path.name)
                result[str(path.resolve())]=str(path)
        return result

    def create(self,request,reservation=None,*,final_check=None):
        request_id=str(request.get('request_id') or '').strip()
        if not request_id or len(request_id)>160:raise ValueError('缺少有效的确认请求编号')
        with self.lock:
            with self.app.db_connection() as db:
                existing=db.execute('SELECT id FROM distribution_batches WHERE request_id=?',(request_id,)).fetchone()
            if existing:return self.snapshot(batch_id=existing[0])
            profile,targets,bindings=self.preflight(request)
            if request.get('scheduled_only') is True:
                # 来自计划、确认和预览的任务必须是带时刻的定时发布：缺时刻就拒绝，绝不改为立即发布。
                for platform,raw in targets.items():
                    d=raw['payload'] if platform=='xhs' else raw
                    if d.get('publish_mode')!='scheduled' or not d.get('schedule_time'):
                        raise ValueError('定时任务缺少有效的发布时刻，已拒绝制作；不会改为立即发布')
            originals=self.source_files(targets,request)
            original_hashes=dict(zip(originals,media_ledger.hashes(originals.values())))
            # 先报重复占用，再尝试复用另一平台的成品。下方写事务仍须依靠唯一键防并发。
            with self.app.db_connection() as db:
                for platform,raw in targets.items():
                    if any(db.execute("SELECT 1 FROM media_claims WHERE profile=? AND platform=? AND sha=?",
                                      (profile,platform,sha)).fetchone() for sha in set(original_hashes.values())):
                        raise ValueError(NAMES[platform]+' 已使用或已预留这份素材，请先核对发布记录')
                    names=originals if raw['media_type']=='video' else self._target_images(targets,platform)
                    for name in names:
                        path=Path(name).expanduser().resolve()
                        if not material_catalog.remaining_targets(path,[platform]):
                            if material_catalog.is_video_cover(path):
                                raise ValueError('成片的独立封面不能作为图文发布，请重新选择图片')
                            raise ValueError(NAMES[platform]+' 素材目录已有已发布标记，请先核对发布记录')
            # 临时目录只放本次复制出来的副本，目录名就是批次号；原件目录另用 source_folder 记录，两者不共用变量。
            batch=uuid.uuid4().hex;staging_root=self.app.APP_ROOT/'data'/'distribution';staging=staging_root/batch
            staging.mkdir(parents=True)
            frozen={};asset_hashes=list(original_hashes.values())
            videos={}
            cover_hashes={}
            try:
                render,image_targets=self._render_images(request,targets,profile,staging,frozen,original_hashes)
                for platform,raw in targets.items():
                    d=raw['payload'] if platform=='xhs' else raw
                    if platform=='xhs':
                        # Distribution tracks asset use itself. A legacy folder
                        # archive must never move the source of another platform.
                        d['material_mode']='mixed';d['archive_info']={'skip':'多平台分发保留原素材，由素材使用记录防重'}
                    video=platform=='xhs' and raw['media_type']=='video'
                    key='images' if platform=='xhs' else 'files'
                    if video:d['images']=[d['video_path']]
                    if raw['media_type']=='video':
                        video_sha=original_hashes[str(Path(d[key][0]).expanduser().resolve())]
                    files=[]
                    for name in d[key]:
                        path=Path(name).expanduser().resolve()
                        if str(path) not in frozen:
                            before=file_stats([str(path)])
                            target=staging/(f'{len(frozen)+1:02d}'+path.suffix.lower())
                            shutil.copy2(path,target)
                            if before!=file_stats([str(path)]):raise ValueError('复制过程中素材发生变化，请等待文件保存完成')
                            target=fit_image(target)
                            frozen[str(path)]=str(target)
                        files.append(frozen[str(path)])
                    d[key]=files
                    if video:d['video_path']=files[0];d['images']=[]
                    if d.get('cover'):
                        cover=Path(d['cover']).expanduser().resolve()
                        cover_hashes[str(cover)]=media_ledger.hashes([cover])[0]
                        if str(cover) not in frozen:
                            before=file_stats([str(cover)])
                            target=staging/(f'{len(frozen)+1:02d}'+cover.suffix.lower())
                            shutil.copy2(cover,target)
                            if before!=file_stats([str(cover)]):raise ValueError('复制过程中封面发生变化，请等待文件保存完成')
                            frozen[str(cover)]=str(fit_image(target))
                        d['cover']=frozen[str(cover)]
                    if raw['media_type']=='video':
                        if media_ledger.hashes(files)!=[video_sha]:
                            raise ValueError('复制过程中成片发生变化，请重新制作')
                        videos[platform]={'sha256':video_sha,'cover':media_ledger.hashes([d['cover']])[0] if d.get('cover') else ''}
                if reservation and set(asset_hashes)!=set(reservation['hashes']):raise ValueError('生成文案期间素材发生变化，请等待保存完成后重新制作')
                render=self._finish_render(render,targets,image_targets)
                # 最终核对在事务写入和唤醒队列之前：入队数据和暂存文件必须逐项符合预览，
                # 不符合就清理暂存并拒绝，不留任务、不留占用、不唤醒队列。
                if final_check:final_check(targets,frozen,render,bindings)
                if reservation and (reservation.get('purpose') or request.get('plan_run_id')):
                    if not material_catalog.group_complete(reservation):
                        raise distribution_plans.NoMaterials('本组文件或封面仍在传输或清单已变化，请等保存完成后重新核对')
                now=time.time()
                with self.app.db_connection() as db:
                    initial='paused' if request.get('paused') is True else 'queued'
                    # Re-check the plan inside the same transaction that persists the task.
                    run_id=str(request.get('plan_run_id') or '')
                    plan_id=str(request.get('plan_id') or '')
                    version=int(request.get('plan_version') or 0)
                    day=str(request.get('plan_day') or '')
                    db.execute("""INSERT INTO distribution_batches
                        (id,request_id,profile,state,source_key,created_at,updated_at,message,prepare_only,
                         plan_run,plan_id,plan_version,plan_day) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (batch,request_id,profile,initial,str(request.get('source_key','')),now,now,'',
                         int(request.get('prepare_only') is True),run_id,plan_id,version,day))
                    if plan_id or run_id:
                        distribution_plans.check_plan_reservation(db,profile,plan_id,version,run_id,day,
                            (reservation or {}).get('slot'),batch=batch,
                            preview_id=(reservation or {}).get('preview_id') if final_check else None)
                    # 暂存期间目录可能已经改名，或混合目录变成已发成片的独立叶目录。
                    if videos:
                        for name in originals:
                            if not Path(name).is_file():
                                raise ValueError('成片原件路径已变化，请重新选择')
                            remaining=material_catalog.remaining_targets(name,list(targets))
                            for platform in targets:
                                if platform not in remaining:
                                    raise ValueError(NAMES[platform]+' 成片目录已有已发布标记，请先核对发布记录')
                    for platform,d in targets.items():db.execute('INSERT INTO distribution_steps VALUES (?,?,?,?,?,?,?,?)',(batch,platform,json.dumps(d,ensure_ascii=False),json.dumps(bindings[platform],ensure_ascii=False),'queued','','',now))
                    if render:db.execute('INSERT INTO distribution_renders VALUES (?,?)',(batch,json.dumps(render,ensure_ascii=False)))
                    # One shared ledger for every entry point: a source file is
                    # occupied once per account and platform, independent of the
                    # folder name, the staged copy or the upload order.
                    for sha in set(original_hashes.values()):
                        # 旧版未关联到有效批次和平台的记录仍需人工核实，不能当作可用素材。
                        orphan=db.execute("""SELECT 1 FROM distribution_assets a
                            WHERE a.profile=? AND a.sha256=? AND NOT EXISTS (
                                SELECT 1 FROM distribution_batches b JOIN distribution_steps s ON s.batch_id=b.id
                                WHERE b.id=a.batch_id AND b.profile=a.profile)""",(profile,sha)).fetchone()
                        if orphan:
                            raise sqlite3.IntegrityError('素材有未能关联平台的历史占用，请先核实发布记录')
                    # 成片按视频原件去重，补发时也核对独立封面，防止跨批次换版或漏封面。
                    for check in videos.values():
                        self._check_video_version(db,profile,check)
                    for platform in targets:
                        for sha in set(original_hashes.values()):
                            if db.execute('INSERT OR IGNORE INTO media_claims VALUES(?,?,?,?)',(profile,platform,sha,'batch:'+batch)).rowcount!=1:
                                raise ValueError(NAMES[platform]+' 已使用或已预留这份素材，请先核对发布记录')
                    if reservation:
                        db.execute('INSERT INTO distribution_materials VALUES (?,?,?,?)',(profile,reservation['fingerprint'],reservation['folder'],batch))
                        # 05：distribution_assets 是旧表，主键只有“账号 + 摘要”，不分平台。补发未发平台时同一份原件
                        # 早就在这张表里，不能再让它挡住补发；按平台占用以 media_claims 为准。旧行原样保留，可回退。
                        db.executemany('INSERT OR IGNORE INTO distribution_assets VALUES (?,?,?)',[(profile,h,batch) for h in set(reservation['hashes'])])
                        if reservation.get('slot'):db.execute('INSERT INTO distribution_slots VALUES (?,?,?)',(profile,reservation['slot'],batch))
                    # 记下这一组的素材目录，发布确认后才能给叶目录加平台标记。
                    # 计划入口本来就会传 source_info；手动/单平台入口没传时，按原件路径回推目录。
                    source_info=dict(request.get('source_info') or {})
                    if not source_info and originals:
                        parents={str(Path(name).parent) for name in originals}
                        source_folder=next(iter(parents))
                        if len(parents)==1 and Path(source_folder).is_dir():
                            source_info={'folder':source_folder,'files':list(originals)}
                            if len(cover_hashes)==1:source_info['cover']=next(iter(cover_hashes))
                    if (source_info and not request.get('source_info')) or videos or 'hashes' in source_info:
                        source_info['hashes']=asset_hashes
                    if videos:source_info['video_checks']=videos
                    if cover_hashes and source_info.get('cover'):
                        source_info['cover_hash']=cover_hashes.get(str(Path(source_info['cover']).resolve()),'')
                    db.execute('INSERT OR REPLACE INTO media_sources VALUES (?,?,?,?)',(batch,json.dumps(source_info,ensure_ascii=False),json.dumps({},ensure_ascii=False),''))
                    if run_id and plan_id and reservation and reservation.get('hosted_root'):
                        mark_recovery.capture(db,batch,reservation['hosted_root'],source_info)
            except Exception:
                # 01 单遗留的风险：事务已经提交、只是退出连接时报错时，任务和占用其实都已经入库，
                # 这时绝不能回收临时副本（回收了任务就没有文件可发）。只有确认库里没有这一批，才清理并报错。
                if self._stored(batch):
                    self.wake.set()
                    try:return self.snapshot(batch_id=batch)
                    except Exception:raise
                self._discard_staging(staging_root,batch);raise
            self.wake.set()
            return self.snapshot(batch_id=batch)

    def _stored(self,batch):
        """这一批是否已经写进数据库。查得到就是有；连数据库都读不了时无法确定，按“可能已经入库”处理，宁可保留临时副本。"""
        try:
            with self.app.db_connection() as db:
                return db.execute('SELECT 1 FROM distribution_batches WHERE id=?',(batch,)).fetchone() is not None
        except Exception:
            return True

    @staticmethod
    def _check_video_version(db,profile,check):
        rows=db.execute("""SELECT c.platform,m.source FROM media_claims c
            JOIN media_sources m ON c.owner='batch:'||m.batch
            WHERE c.profile=? AND c.sha=?""",(profile,check['sha256']))
        for platform,encoded in rows:
            source=json.loads(encoded)
            earlier=source.get('video_checks',{}).get(platform)
            if earlier and earlier!=check:
                raise ValueError('同一成片的补发封面与原批次不一致，请恢复原版本')
            if not earlier and (source.get('cover') or check['cover']):
                raise ValueError('旧批次没有可核对的封面摘要，请先核实原版本')

    @staticmethod
    def _target_images(targets,platform):
        d=targets[platform]['payload'] if platform=='xhs' else targets[platform]
        return list(d.get('images' if platform=='xhs' else 'files') or [])

    def _render_images(self,request,targets,profile,staging,frozen,original_hashes):
        """图文托管：先核对各端选图一致，再统一加工一次，三个平台共用同一份成品和顺序。成片视频和封面不经过这里。"""
        image_targets=[p for p in targets if targets[p].get('media_type')=='image']
        if not image_targets:return None,[]
        def ordered(items):return [str(Path(p).expanduser().resolve()) for p in items]
        for platform in image_targets[1:]:
            # 各端选图或顺序不同就不能制作：否则实际发出的图和登记占用会对不上。
            if ordered(self._target_images(targets,platform))!=ordered(self._target_images(targets,image_targets[0])):
                raise ValueError(NAMES[platform]+'与'+NAMES[image_targets[0]]+'选择的图片或顺序不一致，请重新选择后再制作；没有生成任务，也没有占用素材')
        limit=min(IMAGE_COUNT_LIMITS[p] for p in image_targets)
        xhs=targets.get('xhs')
        shared=xhs is not None and xhs.get('media_type')=='image'
        # 图片参数的优先级在含、不含小红书时一致：请求顶层的 fx_params > 草稿里的 fx_params > 账号保存的参数。
        top=request.get('fx_params');top=top if isinstance(top,dict) else {}
        own=(xhs['payload'].get('fx_params') if shared else (request.get('source_payload') or {}).get('fx_params'))
        own=own if isinstance(own,dict) else {}
        names=[str(Path(p).expanduser()) for p in self._target_images(targets,image_targets[0])]
        if shared:
            draft={**xhs['payload'],'material_mode':'mixed','hosted_images':True,'image_limit':limit,'fx_params':{**own,**top}}
        else:
            draft={'images':names,'profile_dir':profile,'material_mode':'mixed','hosted_images':True,'image_limit':limit,'fx_params':{**own,**top}}
        # 05：这一组已经为别的平台制作过（例如小红书已发、现在只补抖音和视频号）时，沿用那一份成品，不重新加工。
        earlier=self._earlier_render(profile,names,original_hashes,image_targets)
        if earlier:rendered=self._reuse_render(earlier,xhs,shared,own,top,limit,staging,names)
        else:rendered=self.app.freeze_payload(draft,staging/'reviewed')
        render=rendered.get('render')
        if not render:return None,image_targets
        # 制作期间原件不能变：复制进批次的每一张，必须就是登记占用时算过摘要的那一份。
        for index,recorded in enumerate(render['originals']):
            if original_hashes.get(str(Path(names[index]).expanduser().resolve()))!=recorded['sha256']:
                raise ValueError('制作过程中素材发生变化（'+recorded['name']+'），请等待文件保存完成后重新制作；没有生成任务，也没有占用素材')
        # 成品只压一次、各平台共用；小红书在场时按它最严的单张 15MB 控制。
        cap=15*1024**2 if shared else IMAGE_LIMIT
        outputs=[str(fit_image(Path(p),cap)) for p in rendered['images']]
        frozen.update((str(Path(p).resolve()),p) for p in outputs)
        if shared:
            xhs['payload']={**rendered,'images':outputs,
                           'frozen_images':[{'path':p,'sha256':hashlib.sha256(Path(p).read_bytes()).hexdigest()} for p in outputs]}
            tags=rendered.get('tags')
            source = request.get('source_payload')
            if source and tags != source.get('tags'):
                raise ValueError('已保存模板与确认时话题不一致，请刷新后重新确认')
        else:tags=None
        for platform in image_targets:
            if platform=='xhs':continue
            changes={'files':outputs}
            if tags is not None:changes['tags']=tags
            targets[platform]=validate({**targets[platform],**changes})
        return render,image_targets

    def _earlier_render(self,profile,names,original_hashes,image_targets):
        """05 补发未发平台时沿用已发平台那一份成品。

        同一账号下，已经有别的未取消批次用同一批原件（逐张摘要、顺序都相同）为“本次不发的平台”制作过，
        就返回 (批次号, 加工记录, 成品文件)。记录存在但成品不完整时阻止补发，不按新参数重做。
        """
        digests=[original_hashes.get(str(Path(name).expanduser().resolve())) for name in names]
        if not digests or any(not item for item in digests):return None
        found=None
        try:
            with self.app.db_connection() as db:
                owners=[row[0] for row in db.execute("SELECT DISTINCT owner FROM media_claims WHERE profile=? AND sha=? AND owner LIKE 'batch:%'",(profile,digests[0]))]
                for owner in owners:
                    batch=owner[6:]
                    platforms={row[0] for row in db.execute("SELECT platform FROM media_claims WHERE owner=?",(owner,))}
                    # 这个批次占着本次要发的平台，它就不是“已经发过的那一侧”，不能拿它当依据。
                    if not platforms or platforms&set(image_targets):continue
                    unique=list(dict.fromkeys(digests))
                    held=db.execute("SELECT COUNT(DISTINCT sha) FROM media_claims WHERE owner=? AND sha IN ("+','.join('?'*len(unique))+")",(owner,*unique)).fetchone()[0]
                    if held!=len(unique):continue
                    created=db.execute("SELECT created_at FROM distribution_batches WHERE id=? AND state!='cancelled'",(batch,)).fetchone()
                    if not created:continue
                    row=db.execute("SELECT render FROM distribution_renders WHERE batch_id=?",(batch,)).fetchone()
                    if not row or not row[0]:continue
                    render=json.loads(row[0])
                    prior=[item['sha256'] for item in render['originals']]
                    if set(prior)!=set(digests):continue
                    if prior!=digests:raise ValueError('原件顺序变化')
                    files=None
                    for platform,encoded in db.execute("SELECT platform,payload FROM distribution_steps WHERE batch_id=?",(batch,)):
                        d=json.loads(encoded)
                        d=d.get('payload') if platform=='xhs' and isinstance(d.get('payload'),dict) else d
                        candidate=d.get('images' if platform=='xhs' else 'files') or []
                        if d.get('media_type','image')!='video' and candidate:
                            files=candidate;break
                    # 同一组有多份时取最近制作的那一份。
                    if not files:raise ValueError('缺少成品清单')
                    if found is None or created[0]>found[0]:found=(created[0],batch,render,files)
        except (sqlite3.Error,ValueError,TypeError,KeyError,AttributeError) as exc:
            raise ValueError('无法核对原批次的成品和顺序，请检查原加工记录后再补发') from exc
        if not found:return None
        _,batch,render,files=found
        outputs=render.get('outputs') or []
        try:matches=media_ledger.hashes(files)==[item['sha256'] for item in outputs]
        except (OSError,KeyError,TypeError):matches=False
        if not matches:raise ValueError('原批次成品缺失或已被改动，请恢复原版本后再补发')
        return batch,render,files

    def _reuse_render(self,earlier,xhs,shared,own,top,limit,staging,names):
        """把已发平台那一份成品原样复制进本次批次的临时目录：同一批文件、同一个顺序，不重新加工。"""
        batch,render,files=earlier
        if len(files)>limit:raise ValueError('原批次成品张数超过补发平台上限，已停止补发')
        out_dir=staging/'reviewed'/'post'
        out_dir.mkdir(parents=True)
        outputs=[]
        for name in files:
            target=out_dir/Path(name).name
            shutil.copy2(name,target)
            outputs.append(str(target))
        params={**own,**top,**(render.get('params') or {})}
        render={**render,'limit':limit,'inherited_from':batch}
        if not shared:return {'images':outputs,'render':render,'tags':None}
        # 原件副本沿用那一份加工留下的；对不上数量时直接按原件复制，路径只用于记录，不参与上传。
        earlier_dir=Path(files[0]).parent
        copies=sorted(earlier_dir.glob('source-*'))
        sources=[]
        if len(copies)==len(render['originals']):
            for copy in copies:
                target=out_dir/copy.name
                shutil.copy2(copy,target)
                sources.append(str(target))
        else:
            for index,name in enumerate(names):
                target=out_dir/f"source-{index:02d}{Path(name).suffix.lower()}"
                shutil.copy2(name,target)
                sources.append(str(target))
        return {**xhs['payload'],'material_mode':'mixed','hosted_images':True,'image_limit':limit,'fx_params':params,
                'images':outputs,'source_images':sources,
                'frozen_images':[{'path':path,'sha256':item['sha256']} for path,item in zip(outputs,render['outputs'])],
                'render':render}

    def _finish_render(self,render,targets,image_targets):
        """按输出摘要核对三端一致：每个图片平台待上传的文件逐张同摘要、同顺序，核对结果写回加工记录。"""
        if not render:return None
        reference=None
        for platform in image_targets:
            files=self._target_images(targets,platform)
            digests=media_ledger.hashes(files)
            if len(digests)!=len(render['outputs']):
                raise ValueError(NAMES[platform]+'的成品图片数量与加工记录不一致，已阻止制作')
            if reference is None:
                if render.get('inherited_from') and digests!=[item['sha256'] for item in render['outputs']]:
                    raise ValueError('补发成品在复制或压缩时发生变化，已停止补发')
                reference=digests
                for item,digest,path in zip(render['outputs'],digests,files):item['sha256']=digest;item['name']=Path(path).name
            elif digests!=reference:
                raise ValueError(NAMES[platform]+'与其他平台的成品图片不一致，已阻止制作')
        render['digest']=hashlib.sha256('|'.join(reference).encode()).hexdigest()[:16]
        return render

    @staticmethod
    def _step_images(step):
        """这个步骤要上传的图片；视频步骤（含小红书视频及其封面）返回空。"""
        d=step['payload']
        if step['platform']=='xhs':
            if d.get('media_type')=='video':return []
            return list((d.get('payload') or {}).get('images') or [])
        return list(d.get('files') or []) if d.get('media_type')=='image' else []

    def check_render(self,item,platform):
        """确认、补发和上传前按冻结清单核对，拒绝以替换后的文件重建清单。"""
        step=next(s for s in item['steps'] if s['platform']==platform)
        raw=step['payload']
        if raw.get('media_type')=='video':
            data=raw['payload'] if platform=='xhs' else raw
            videos=[data.get('video_path')] if platform=='xhs' else data.get('files',[])
            source=item.get('source') or {}
            check=source.get('video_checks',{}).get(platform)
            expected=[check['sha256']] if check else source.get('hashes')
            try:
                if not expected or len(videos)!=1 or not videos[0] or media_ledger.hashes(videos)!=expected:
                    raise ValueError(NAMES[platform]+'待上传成片与原件摘要不一致，请核实')
                cover=media_ledger.hashes([data['cover']])[0] if data.get('cover') else ''
                if cover!=(check or {}).get('cover',''):
                    raise ValueError(NAMES[platform]+'待上传封面与制作记录不一致，请核实')
            except OSError as exc:
                raise ValueError(NAMES[platform]+'待上传成片或封面不可读，请核实') from exc
            return
        files=self._step_images(step)
        if not files:raise ValueError(NAMES[platform]+'待上传素材为空，已停止提交')
        render=item.get('render') or {}
        outputs=render.get('outputs')
        if not render:
            # 旧版经小红书冻结过的任务自带清单，仍须逐张核对摘要，不能只检查清单存在。
            for s in item['steps']:
                d=s['payload'];d=d.get('payload') if isinstance(d.get('payload'),dict) else d
                if d.get('frozen_images'):
                    outputs=d['frozen_images']
                    break
            if not outputs:raise ValueError(NAMES[platform]+'这条任务制作时没有图片加工记录，不能带着未加工的图片提交；请取消后重新制作')
        if len(files)!=len(outputs or []):
            raise ValueError(NAMES[platform]+'待上传图片数量与加工记录不一致，已停止提交')
        try:matches=media_ledger.hashes(files)==[expected['sha256'] for expected in outputs]
        except (OSError,KeyError,TypeError):matches=False
        if not matches:raise ValueError(NAMES[platform]+'待上传图片与加工记录不一致（已被改动、替换或删除），已停止提交；不会改用原图')

    @staticmethod
    def _discard_staging(root,batch):
        """只回收本次新建的临时目录：确认它就是临时根目录下、名字等于本次批次号的普通目录，否则什么都不动。"""
        target=root/batch
        if target.is_symlink() or not target.is_dir():return
        real=target.resolve()
        if real.parent!=root.resolve() or real.name!=batch:return
        shutil.rmtree(target,ignore_errors=True)

    @staticmethod
    def _original_digests(item):
        """这一批任务登记占用时用的原件摘要：先取制作时记下的清单，再取加工记录里的原件摘要；
        成片视频是原样复制的，按复制件重新计算（与原件字节相同）。没有可依据的摘要时返回空。"""
        digests=list((item.get('source') or {}).get('hashes') or [])
        if not digests:digests=[entry['sha256'] for entry in (item.get('render') or {}).get('originals') or [] if entry.get('sha256')]
        if not digests:
            for step in item['steps']:
                d=step['payload']
                if d.get('media_type')=='video':
                    video=d.get('payload',{}).get('video_path') if step['platform']=='xhs' else (d.get('files') or [''])[0]
                    if not video:continue
                    try:digests.append(media_ledger.hashes([video])[0])
                    except OSError:continue
        return list(dict.fromkeys(digests))

    def _check_claims(self,db,item,platform):
        held={row[0] for row in db.execute('SELECT sha FROM media_claims WHERE profile=? AND owner=? AND platform=?',
                                           (item['profile'],'batch:'+item['id'],platform))}
        expected=set(self._original_digests(item))
        if not held or (expected and held!=expected):
            raise ValueError(NAMES[platform]+' 的素材占用记录已失效，请先核对原件与发布记录')

    def _begin_submission(self,item,step):
        """只允许当前执行者把刚核对的这一张回执从 verified 推进到 submitting 一次。"""
        batch,platform=item['id'],step['platform']
        publish_guard.ensure_allowed(self.app,item['profile'],platform)
        self.check_render(item,platform)
        with self.app.db_connection() as db:
            db.execute('BEGIN IMMEDIATE')
            self._check_claims(db,item,platform)
            if item.get('plan_run'):
                _,reason=self._auto_permission(db,item)
                if reason:
                    self._park(db,batch,reason)
                    return False
            now=time.time()
            claimed=db.execute("""UPDATE distribution_steps SET state='submitting',message=?,updated_at=?
                WHERE batch_id=? AND platform=? AND state='verified' AND receipt=?
                AND EXISTS (SELECT 1 FROM distribution_batches WHERE id=? AND state='running')""",
                ('提交阶段，请等待；退出后会保留待核对状态',now,batch,platform,step['receipt'],batch)).rowcount
            if claimed:
                db.execute("UPDATE distribution_batches SET updated_at=? WHERE id=?",(now,batch))
            return bool(claimed)

    def set_step(self,batch,platform,state,message='',receipt=None,*,expected=None,result=None,history=None):
        with self.app.db_connection() as db:
            now=time.time()
            sql="""UPDATE distribution_steps SET state=?,message=?,receipt=COALESCE(?,receipt),updated_at=?
                   WHERE batch_id=? AND platform=?"""
            args=(state,str(message)[:1800],receipt,now,batch,platform)
            if expected is not None:
                # 回查可能耗时，迟到的结果不得覆盖另一窗口已核实的状态或新的回执。
                sql+=" AND state=? AND receipt=? AND updated_at=?"
                args+=(expected['state'],expected['receipt'],expected['updated_at'])
            if not db.execute(sql,args).rowcount:return False
            if history is not None:
                history_id, native = history
                self.app.write_history_status(db, history_id, native['status'], native)
            if result is not None:
                db.execute('INSERT OR REPLACE INTO distribution_results VALUES (?,?,?)',
                           (batch,platform,json.dumps(result,ensure_ascii=False)))
            db.execute('UPDATE distribution_batches SET updated_at=? WHERE id=?',(now,batch))
        if state=='published':
            # 官方确认已发布才写标记、才给这一组的叶目录加平台代号；重复确认不会重复追加。
            try:published_marks.record(self.app,batch,platform,{'message':str(message)[:300],'receipt':receipt or '',
                                                              'work_id':receipts.work_id(result or {})})
            except (OSError,sqlite3.Error,ValueError) as exc:print('已发布标记未完成：'+type(exc).__name__,flush=True)
        return True

    def set_batch(self,batch,state,message=''):
        with self.app.db_connection() as db:
            db.execute('UPDATE distribution_batches SET state=?,message=?,updated_at=? WHERE id=?',(state,str(message)[:1800],time.time(),batch))
            distribution_plans.finish_preview_batch(db,batch)

    def aggregate(self,batch):
        item=self.snapshot(batch_id=batch)['batches'][0]
        # 队列里正在推进的任务不能被一次结果回查拉回「需要处理」，否则剩余平台会永远停在排队。
        if item['state'] in ('queued','running','cancelled'):return
        steps=item['steps']
        states={s['state'] for s in steps}
        if states <= {'published','scheduled'}:
            state='scheduled' if 'scheduled' in states else 'published'
            self.set_batch(batch,state,'所选平台均已核实发布' if state=='published' else '仍有官方定时作品待发布，到点后继续核对')
        elif states <= RECEIVED:
            self.set_batch(batch,'submitted','已提交，仍有作品的最终状态待核实')
        else:self.set_batch(batch,'attention','仍有平台结果待核实，不会自动重发' if 'unknown' in states else '已记录核对结果，可继续尚未提交的平台')

    def attention(self,batch,message):
        self.set_batch(batch,'attention',message)
        item=self.snapshot(batch_id=batch)['batches'][0]
        with self.app.db_connection() as db:
            if item.get('plan_id'):
                db.execute("""UPDATE distribution_plans SET config=json_set(config,'$.enabled',json('false')),
                              error=?,updated_at=?,version=version+1
                              WHERE profile=? AND plan_id=? AND version=? AND archived=0
                              AND json_extract(config,'$.enabled')=1
                              AND (?='' OR json_extract(config,'$.run_id')=?)""",
                           (str(message)[:1000],time.time(),item['profile'],item['plan_id'],item['plan_version'],
                            item['plan_run'],item['plan_run']))
        if hasattr(self.app,'now_iso'):
            import mac_notifications
            try:
                with self.app.db_connection() as db:mac_notifications.init_tables(db)
                mac_notifications.add_alert(self.app,item['profile'],batch,'distribution_attention','多平台分发需要处理：'+str(message))
            except (OSError,sqlite3.Error):pass

    def check_binding(self,platform,binding):
        if platform=='xhs':
            if self.app.active_profile_dir()!=binding['profile_dir']:raise ValueError('小红书当前账号已切换，请切回原账号后继续')
            if binding.get('client_id') and self.app.bridge_client(binding['profile_dir'])!=binding['client_id']:
                raise ValueError('小红书浏览器配对已变化，请重新核对工作室')
            identity=self.app.account_identity(binding['profile_dir'])
            if identity.get('user_id')!=binding['account_id']:raise ValueError('小红书绑定账号变化，任务已停止')
        else:
            current=self.publisher.binding(platform)
            if any(binding.get(key) and current.get(key)!=binding[key] for key in ('client_id','profile_dir')):
                raise ValueError(NAMES[platform]+'浏览器配对已变化，请重新核对工作室')
            if current.get('account_id')!=binding['account_id']:raise ValueError(NAMES[platform]+'账号已变化，任务已停止')

    def _human_pause(self, low, high):
        """组内自然停顿；开启测试节奏或没有设置接口的调用方不拖延。"""
        getter=getattr(self.app,'db_get_setting',None)
        if getter is None or getter('pace_test',False):return
        self.stop.wait(random.uniform(low,high))

    def next_group_in(self):
        """距离下一组可以开始操作官方页面还有多少秒。"""
        return max(0.0,self.next_group_at-time.monotonic())

    def _wait_for_xhs(self,batch,profile):
        """组间停顿之外还要满足账号滚动上限。等待期间不占用三个发布表单。"""
        delay=human_pace.next_attempt_in(self.app,profile)
        if not delay:return False
        item=self.snapshot(batch_id=batch)['batches'][0]
        reason=self.auto_batch_reason(item)
        if reason or distribution_plans.expired_schedule(item,delay):
            self.park_auto_batch(batch,reason or '等待小红书频率限制解除后已不足提前两小时，不自动补发')
        else:
            with self.app.db_connection() as db:
                db.execute("""UPDATE distribution_batches SET message='等待小红书冷却或频率额度恢复，本次尚未提交'
                              WHERE id=? AND state='queued' AND (message='' OR message LIKE '待确认，尚未上传或发布%')""",(batch,))
        return True

    @staticmethod
    def _confirmed_schedule_expired(item):
        # 手动批量与每日计划共用排期，人工确认、重启和单端补发都不能把过期预约变成立即发布。
        manual=str(item.get('request_id') or '').startswith('manual-batch:')
        timed=manual and any(s['payload'].get('payload',s['payload']).get('publish_mode')=='scheduled'
                             for s in item['steps'])
        return bool(item.get('plan_day') or timed) and distribution_plans.expired_schedule(item)

    @staticmethod
    def _auto_permission(db,item):
        row=db.execute("""SELECT config FROM distribution_plans
                          WHERE profile=? AND plan_id=? AND version=? AND archived=0""",
                       (item['profile'],item['plan_id'],item['plan_version'])).fetchone()
        plan=json.loads(row[0]) if row else {}
        if not plan.get('enabled') or plan.get('run_id')!=item['plan_run']:
            return plan,'计划已暂停、已重新启用或已更换，这次自动提交作废'
        if not distribution_plans.automatic_allowed(db,item['profile'],plan):
            return plan,'自动提交授权已撤销'
        if 'only_preview' in plan:
            scope=plan['only_preview']
            if scope.get('batch_id')!=item['id'] or any(
                    s['payload'].get('payload',s['payload']).get('schedule_time')!=scope['slot'] for s in item['steps']):
                return plan,'批次或定时与单组托管的预览不一致'
        return plan,None

    def auto_batch_reason(self,item):
        """计划自动批次入队后再次核对：计划仍在启用、运行编号没有变、自动提交授权仍有效。

        人工创建或本人逐条确认过的批次没有计划运行编号，不依赖自动提交授权。不满足时返回停下原因。
        """
        run=str(item.get('plan_run') or '')
        if not run:
            # 本人确认重试后仍使用原预约。等候期间也可能跨过两小时界限。
            if self._confirmed_schedule_expired(item):
                return '原定北京时间已错过或不足提前两小时，请重新核对排期'
            return None
        with self.app.db_connection() as db:
            plan,reason=self._auto_permission(db,item)
            if reason:return reason
            saved=db.execute('SELECT slot FROM distribution_slots WHERE profile=? AND batch_id=?',
                             (item['profile'],item['id'])).fetchone()
        if plan.get('time_mode')=='windows' and not set(plan['windows']).issubset(
                distribution_plans.schedule_windows(self.app,item['profile'])):
            return '账号画像的常用发布时间段已变更，请重新选择时段'
        if not saved or any(step['payload'].get('payload',step['payload']).get('schedule_time')!=saved[0]
                            for step in item['steps']):
            return '计划排期与任务不一致，请重新核对'
        if distribution_plans.expired_schedule(item):
            return '原定北京时间已错过或不足提前两小时，不自动补发'
        return None

    @staticmethod
    def _park(db,batch,reason):
        db.execute("UPDATE distribution_batches SET state='paused',prepare_only=1,updated_at=?,message=? WHERE id=? AND state IN ('queued','running')",
                   (time.time(),'自动提交已停下，等待本人确认：'+reason+'。确认后才会提交，软件不会自动提交',batch))
        distribution_plans.finish_preview_batch(db,batch)

    def park_auto_batch(self,batch,reason):
        """停下等待本人确认：不再做任何页面操作，也不提交；已填好并核对的页面保留。"""
        with self.app.db_connection() as db:
            self._park(db,batch,reason)

    def submit_image(self, profile, payload):
        """小红书单端图文仍同步返回提交结果，使用与多端相同的成品、占用和回查。"""
        if payload.get('publish_mode') == 'scheduled':
            self.app.require_schedule_lead(payload)
        if not self.execution.acquire(blocking=False):
            raise ValueError('正在处理其他分发任务，请稍后重新确认单发')
        try:
            request = dict(profile_dir=profile, request_id='single-image:' + uuid.uuid4().hex,
                           paused=True, sync_from='xhs', source_payload=payload,
                           targets={'xhs': {'media_type': 'image', 'payload': payload}})
            if payload.get('expected_user_id'):
                request['expected_accounts'] = {'xhs': payload['expected_user_id']}
            # 不进入后台待执行队列。只有本次调用能直接认领刚写入的暂停批次。
            batch = self.create(request)['batches'][0]['id']
            self._execute(batch, direct=True)
            item = self.snapshot(batch_id=batch)['batches'][0]
            step = item['steps'][0]
            with self.app.db_connection() as db:
                row = db.execute('SELECT prepared FROM platform_xhs_receipts WHERE id=?',
                                 (step['receipt'],)).fetchone() if step['receipt'] else None
            if not row:
                raise ValueError((step['message'] or item['message'] or '单发未完成') + '，请在分发记录核对或取消')
            prepared = json.loads(row[0])
            return dict(ok=True, submitted=step['state'] in RECEIVED, uncertain=step['state']=='unknown',
                        history_id=prepared['history_id'], batch_id=batch, message=step['message'],
                        warnings=prepared.get('warnings', []), schedule_time=payload.get('schedule_time', ''))
        finally:
            self.execution.release()

    def execute(self,batch):
        with self.execution:
            return self._execute(batch)

    def _execute(self,batch,*,direct=False):
        item=self.snapshot(batch_id=batch)['batches'][0]
        # 执行前先核对：计划自动批次入队后，计划或授权可能已经变化。
        reason=self.auto_batch_reason(item) if item['state']=='queued' else None
        if reason:
            self.park_auto_batch(batch,reason);return
        with self.app.db_connection() as db:
            claimed=db.execute("UPDATE distribution_batches SET state='running',message='' WHERE id=? AND state=?",
                               (batch,'paused' if direct else 'queued')).rowcount
        if not claimed:return
        self.active=batch
        try:
            item=self.snapshot(batch_id=batch)['batches'][0]
            steps=item['steps']
            failed=[]
            halts={}
            verified_now=[]
            # Prepare every unsubmitted platform before any new publish click.
            # 每个平台独立推进：一个平台核对失败不会拖住其他平台，也不能回滚已成功的平台。
            for step in steps:
                if step['state'] in TERMINAL or step['state']=='unknown':continue
                if step['state'] in ('failed','deferred'):
                    failed.append(NAMES[step['platform']])
                    if step['state']=='failed':
                        try:self.check_render(item,step['platform'])
                        except ValueError as exc:self.set_step(batch,step['platform'],'failed',str(exc))
                    continue
                if step['state']=='submitting':raise ValueError('已有提交进行中，不能重复操作')
                if step['state'] not in RETRYABLE:raise ValueError('平台步骤状态无法识别，请先核实发布记录')
                platform=step['platform']
                try:
                    # 停发中的平台不碰发布页：直接记为未提交，并写明原因。
                    publish_guard.ensure_allowed(self.app,item['profile'],platform)
                except publish_guard.Halted as exc:
                    self.set_step(batch,platform,'failed',str(exc));failed.append(NAMES[platform])
                    halts[platform]=publish_guard.status(self.app,item['profile'],platform);continue
                try:
                    self.check_render(item,platform)
                    with self.app.db_connection() as db:self._check_claims(db,item,platform)
                except ValueError as exc:
                    self.set_step(batch,platform,'failed',str(exc));failed.append(NAMES[platform]);continue
                self.set_step(batch,platform,'preparing','上传素材并填写、核对官方页面')
                try:
                    self._human_pause(*PAUSE_BEFORE_PAGE)
                    with self.app.BROWSER_LOCK:
                        if self.stop.is_set():return  # 重启时从未提交的 preparing 恢复
                        reason=self.auto_batch_reason(item)
                        if reason:
                            self.park_auto_batch(batch,reason);return
                        self.check_binding(platform,step['binding'])
                        if platform=='xhs':result=platform_xhs.prepare(self.app,step['payload'])
                        else:result=self.publisher.prepare(step['payload'])
                    if not result.get('verified'):
                        mismatches=[c['field'] for c in result.get('checks',[]) if not c['ok']]
                        raise ValueError('核对未通过：'+','.join(mismatches))
                    step['receipt']=result['receipt'];self.set_step(batch,platform,'verified','官方页面已核对，尚未点击提交'+('；'+str(result['warning']) if result.get('warning') else ''),step['receipt']);step['state']='verified'
                    verified_now.append(step)
                except Exception as exc:
                    # 平台要求验证、限制或登录失效时记为停发；普通失败只是这一条失败。
                    category=publish_guard.note_error(self.app,item['profile'],platform,exc)
                    self.set_step(batch,platform,'failed',str(exc));failed.append(NAMES[platform])
                    if category:halts[platform]=publish_guard.status(self.app,item['profile'],platform)
            if item['prepare_only']:
                self.set_batch(batch,'attention' if failed else 'paused',
                    ('部分平台未通过核对：'+'、'.join(failed)) if failed else '全部所选平台已填写并核对，等待确认发布')
                return
            # 重启时快照里可能已有旧 verified 回执。只允许本轮实际核对通过的步骤提交。
            for step in verified_now:
                platform=step['platform']
                with self.app.BROWSER_LOCK:
                    try:
                        publish_guard.ensure_allowed(self.app,item['profile'],platform)
                        self.check_binding(platform,step['binding'])
                    except Exception as exc:
                        publish_guard.note_error(self.app,item['profile'],platform,exc)
                        self.set_step(batch,platform,'failed',str(exc));failed.append(NAMES[platform]);continue
                    # 准备之后、每个平台提交之前再核对一次：准备期间计划或授权也可能变化。
                    reason=self.auto_batch_reason(item)
                    if reason:
                        # 已经填好并核对的步骤保持“已核对、尚未提交”，等待本人确认，不做任何提交。
                        self.park_auto_batch(batch,reason);return
                    self._human_pause(*PAUSE_BEFORE_CLICK)
                    if self.stop.is_set():return
                    reason=self.auto_batch_reason(item)
                    if reason:
                        self.park_auto_batch(batch,reason);return
                    try:
                        if not self._begin_submission(item,step):return
                    except ValueError as exc:
                        self.set_step(batch,platform,'failed',str(exc));failed.append(NAMES[platform]);continue
                    try:
                        result=platform_xhs.submit(self.app,{'receipt':step['receipt']}) if platform=='xhs' else self.publisher.submit({'receipt':step['receipt']})
                    except (ValueError,self.app.PublishError) as exc:
                        # Publishers raise these only before a click; post-click failures
                        # are explicitly returned as unknown and must never be retried.
                        category=publish_guard.note_error(self.app,item['profile'],platform,exc)
                        self.set_step(batch,platform,'failed',str(exc));failed.append(NAMES[platform])
                        if category:halts[platform]=publish_guard.status(self.app,item['profile'],platform)
                        continue
                    except Exception as exc:
                        # 走到这里无法确定是否点过发布：按结果不明处理，平台停发等本人核对。
                        publish_guard.note_result(self.app,item['profile'],platform,{'status':'unknown','message':str(exc)})
                        self.set_step(batch,platform,'unknown','提交异常，需查看官方实际结果：'+str(exc));failed.append(NAMES[platform]);continue
                    # 提交回执只能证明已接收，发布标记由后续管理页回查或本人明确核实触发。
                    if result['status'] in ('published','scheduled'):
                        result = {**result, 'status':'submitted', 'message':'平台已接收，等待核对官方作品'}
                    self.set_step(batch,platform,result['status'],result['message']);step['state']=result['status']
                    # failed 是平台明确没有收到提交（例如要求扫码验证），整组不能写成已提交。
                    if result['status'] in ('unknown','failed'):
                        failed.append(NAMES[platform])
                        if publish_guard.note_result(self.app,item['profile'],platform,result):
                            halts[platform]=publish_guard.status(self.app,item['profile'],platform)
                self._human_pause(*PAUSE_AFTER_CLICK)
            stopped='；'.join(NAMES[p]+'已停发：'+h['reason'] for p,h in halts.items())
            if any(s['state']=='unknown' for s in steps):self.attention(batch,'仍有平台结果待核实，不会重发；其余平台已按各自结果处理'+('；'+stopped if stopped else ''))
            elif failed:self.attention(batch,'未提交平台：'+'、'.join(dict.fromkeys(failed))+'；已按平台分别保留结果'+('；'+stopped if stopped else ''))
            else:self.set_batch(batch,'submitted','所选平台已接收提交，最终审核和发布时间以官方作品为准')
        except Exception as exc:self.attention(batch,str(exc))
        finally:self.active=''
        # 一组结束后才开始计时，下一组至少隔 8～20 分钟。
        gap=random.uniform(*GROUP_GAP)
        self.next_group_at=time.monotonic()+gap
        with self.app.db_connection() as db:
            db.execute('INSERT OR REPLACE INTO distribution_pacing VALUES (1,?)',(time.time()+gap,))
        # 后台复用固定工作页。不要按网址清理用户另外打开的页面。
        return True

    def approve_many(self,profile,ids):
        """Approve only the paused manual-batch drafts the user checked."""
        if not isinstance(ids,list) or not ids:raise ValueError('请先勾选要确认的预览')
        ids=list(dict.fromkeys(str(value or '').strip() for value in ids))
        if not all(ids):raise ValueError('预览编号无效，请刷新后重试')
        if len(ids)>15:raise ValueError('一次最多确认 15 条预览')
        with self.lock:
            known={item['id']:item for item in self.snapshot(profile)['batches']}
            chosen=[]
            for batch in ids:
                item=known.get(batch)
                if not item:raise ValueError('所选预览不存在，请刷新后重新勾选')
                if item['profile']!=profile:raise ValueError('所选预览属于其他账号，已整批取消')
                if not str(item['request_id']).startswith('manual-batch:'):
                    raise ValueError('只能确认手动批量生成的预览；其他任务请单独确认')
                if item['state']=='cancelled':raise ValueError('所选预览已取消，已整批停止')
                if item['state'] not in ('paused','queued'):
                    raise ValueError('所选预览已有提交或结果待核实，请刷新后重新勾选')
                if self._confirmed_schedule_expired(item):
                    raise ValueError('所选预览已错过原定北京时间或不足提前两小时，请取消过期预览并重新排期')
                chosen.append(item)
            # Validate every binding, claim and frozen file before changing anything.
            for item in chosen:
                for step in item['steps']:
                    if step['state'] not in RETRYABLE:
                        raise ValueError(NAMES[step['platform']]+' 已有提交尝试，请先核对官方结果')
                    self.check_binding(step['platform'],step['binding'])
                    self.check_render(item,step['platform'])
            now=time.time()
            with self.app.db_connection() as db:
                db.execute('BEGIN IMMEDIATE')
                for item in chosen:
                    # 本人逐条确认：清掉计划运行编号，之后按确认过的批次执行，不再依赖计划是否启用。
                    changed=db.execute("UPDATE distribution_batches SET state='queued',prepare_only=0,plan_run='',message='',updated_at=? WHERE id=? AND profile=? AND state='paused' AND updated_at=?",(now,item['id'],profile,item['updated_at'])).rowcount
                    if changed==0:
                        current=db.execute('SELECT state FROM distribution_batches WHERE id=? AND profile=?',(item['id'],profile)).fetchone()
                        if not current or current[0]!='queued':
                            raise ValueError('预览状态已变化，已整批停止，请刷新后重新勾选')
                        # 旧窗口重放整组确认时，不能把后来的单平台重试扩大到整组。
                        continue
                    for step in item['steps']:
                        if step['state']!='queued':
                            raise ValueError('这组已处理过，请逐平台核对后继续')
                        self._check_claims(db,item,step['platform'])
            self.wake.set()
            return {'approved':len(chosen),'message':f'已确认 {len(chosen)} 条，后台将按排期上传并提交'}

    def resume(self,batch,remaining_only=False,platforms=None):
        with self.lock:
            item=self.snapshot(batch_id=batch)['batches']
            if not item:raise ValueError('任务不存在')
            if item[0]['state'] not in ('attention','paused'):raise ValueError('此任务当前不能继续')
            if any(s['state']=='submitting' for s in item[0]['steps']):raise ValueError('仍有提交正在处理，请等待')
            if not remaining_only and any(s['state']=='unknown' for s in item[0]['steps']):raise ValueError('请先核对官方实际结果；或明确只继续尚未提交的平台')
            names=None
            if platforms is not None:
                if not isinstance(platforms,(list,tuple)) or any(not isinstance(p,str) or p not in NAMES for p in platforms):
                    raise ValueError('请选择有效的重试平台')
                names=[p for p in NAMES if p in platforms]
                if not names:raise ValueError('请选择要重试的平台')
                present=[s['platform'] for s in item[0]['steps']]
                missing=[p for p in names if p not in present]
                if missing:raise ValueError('这个任务里没有这些平台：'+'、'.join(missing))
                done=[s['platform'] for s in item[0]['steps'] if s['platform'] in names and s['state'] in RECEIVED]
                if done:raise ValueError('这些平台已经提交成功，不会重发：'+'、'.join(done))
                if any(s['state'] not in RETRYABLE and s['platform'] in names for s in item[0]['steps']):
                    raise ValueError('所选平台结果待核实或已取消，不能重试')
            selected=[step for step in item[0]['steps'] if step['state'] in RETRYABLE
                      and (names is None or step['platform'] in names)]
            if not selected:return self.snapshot(batch_id=batch)
            if self._confirmed_schedule_expired(item[0]):
                raise ValueError('原定北京时间已错过或不足提前两小时，请重新核对排期')
            # 停发中的平台不能靠“继续”绕过：先由本人在运行状态里核对并解除停发。
            for step in selected:
                record=publish_guard.status(self.app,item[0]['profile'],step['platform'])
                if record:raise ValueError(publish_guard.message(record))
                self.check_render(item[0],step['platform'])
            with self.app.db_connection() as db:
                # 先校验快照，批次状态和步骤、占用一起提交。避免取消或另一窗口重试后覆盖其结果。
                # 失败会暂停原计划并递增版本。本人确认仅继续所选步骤，
                # 不沿用已经失效的自动授权，也不重新启用原计划。仅填写失败仍只填写。
                changed=db.execute("""UPDATE distribution_batches SET state='queued',updated_at=?,message='',
                    prepare_only=CASE WHEN state='paused' THEN 0 ELSE prepare_only END,
                    plan_run=''
                    WHERE id=? AND state=? AND updated_at=?""",(time.time(),batch,item[0]['state'],item[0]['updated_at'])).rowcount
                if not changed:raise ValueError('任务状态已变化，请刷新后重新核对')
                # 05：本人核实“官方未接收”后这一平台的占用已经释放；现在要再发这一个平台，就在同一个事务里
                # 把占用登记回来。登记时发现已经被别的任务占用，就整次拒绝，不会出现两个任务发同一份素材。
                digests=self._original_digests(item[0])
                for step in selected:
                    for sha in digests:
                        owner=db.execute('SELECT owner FROM media_claims WHERE profile=? AND platform=? AND sha=?',(item[0]['profile'],step['platform'],sha)).fetchone()
                        if owner and owner[0]=='batch:'+batch:continue
                        if db.execute('INSERT OR IGNORE INTO media_claims VALUES(?,?,?,?)',(item[0]['profile'],step['platform'],sha,'batch:'+batch)).rowcount!=1:
                            raise ValueError(NAMES[step['platform']]+' 已使用或已预留这份素材，请先核对发布记录')
                    self._check_claims(db,item[0],step['platform'])
                    # 只有独立、未提交、未继承的单端图片允许因上限下调再压缩。共用成品必须保持字节一致。
                    render=item[0].get('render')
                    if (len(item[0]['steps'])==1 and step['platform']!='xhs' and self._step_images(step)
                            and render and not render.get('inherited_from')):
                        payload=step['payload']
                        payload['files']=[str(fit_image(name)) for name in payload['files']]
                        self._finish_render(render,{step['platform']:payload},[step['platform']])
                        db.execute("UPDATE distribution_steps SET payload=? WHERE batch_id=? AND platform=?",(json.dumps(payload,ensure_ascii=False),batch,step['platform']))
                        db.execute("UPDATE distribution_renders SET render=? WHERE batch_id=?",(json.dumps(render,ensure_ascii=False),batch))
                if names:
                    # 未选中的未提交步骤保留供手动恢复，不能跟着本次重试一起发布。
                    db.execute("UPDATE distribution_steps SET state='deferred' WHERE batch_id=? AND state IN ('queued','preparing','verified') AND platform NOT IN ("+','.join('?'*len(names))+")",(batch,*names))
                for step in selected:
                    changed=db.execute("""UPDATE distribution_steps SET state='queued',receipt='',message='',updated_at=?
                        WHERE batch_id=? AND platform=? AND state=? AND updated_at=?""",
                        (time.time(),batch,step['platform'],step['state'],step['updated_at'])).rowcount
                    if not changed:raise ValueError('任务状态已变化，请刷新后重新核对')
            self.wake.set()
        return self.snapshot(batch_id=batch)

    def cancel(self,batch):
        with self.lock:
            if self.active==batch:raise ValueError('任务正在操作官方页面，请等待当前操作结束后处理')
            item=self.snapshot(batch_id=batch)['batches']
            if not item:raise ValueError('任务不存在')
            if item[0]['state']=='running':raise ValueError('任务正在执行，请等待当前操作结束后处理')
            if any(s['state'] not in RETRYABLE and s['state']!='cancelled' for s in item[0]['steps']):
                raise ValueError('内容已有提交尝试，不能当作未发布任务取消；请在官方作品管理处理')
            with self.app.db_connection() as db:
                changed=db.execute("""UPDATE distribution_batches SET state='cancelled',updated_at=?,message=?
                    WHERE id=? AND state=? AND updated_at=?""",(time.time(),'已取消未提交的任务，官方草稿可手动保留或删除',
                    batch,item[0]['state'],item[0]['updated_at'])).rowcount
                if not changed:raise ValueError('任务状态已变化，请刷新后重新核对')
                distribution_plans.finish_preview_batch(db,batch)
                db.execute("UPDATE distribution_steps SET state='cancelled' WHERE batch_id=?",(batch,))
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='distribution_materials'").fetchone():
                    db.execute('DELETE FROM distribution_materials WHERE batch_id=?',(batch,))
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='distribution_assets'").fetchone():
                    db.execute('DELETE FROM distribution_assets WHERE batch_id=?',(batch,))
                # Only a batch with no attempt at all may return its sources to the pool.
                db.execute("DELETE FROM media_claims WHERE owner=?",('batch:'+batch,))
                # 取消后必须把排期占用一起释放，否则这一天的时段会一直算作已用。
                if db.execute("SELECT 1 FROM sqlite_master WHERE name='distribution_slots'").fetchone():
                    db.execute('DELETE FROM distribution_slots WHERE batch_id=?',(batch,))
            for step in item[0]['steps']:
                if step['platform']=='xhs' and step['receipt']:
                    with self.app.db_connection() as db:
                        row=db.execute("SELECT prepared FROM platform_xhs_receipts WHERE id=? AND status='verified'",(step['receipt'],)).fetchone()
                        db.execute("UPDATE platform_xhs_receipts SET status='cancelled' WHERE id=? AND status='verified'",(step['receipt'],))
                    if row:self.app.clear_manual_pending(json.loads(row[0])['history_id'],item[0]['profile'])
        return self.snapshot(batch_id=batch)

    def resolve(self,request):
        batch=request['id'];platform=request['platform'];state=request.get('state')
        if state not in ('published','scheduled','not_received'):raise ValueError('请选择实际核对结果')
        if request.get('confirmed') is not True:raise ValueError('必须先到官方作品管理核实实际结果')
        item=self.snapshot(batch_id=batch)['batches']
        if not item:raise ValueError('任务不存在')
        step=next((s for s in item[0]['steps'] if s['platform']==platform),None)
        if not step or (step['state'] not in ('unknown','submitted') and
                        not (step['state']=='scheduled' and state=='published')):
            raise ValueError('任务当前不需要结果确认')
        if state=='published':
            receipts.require_due(step['payload'].get('payload',step['payload']), time.time())
        if state=='not_received':
            if receipts.work_id(step.get('result',{})):
                raise ValueError('已有官方作品 ID，不能按未接收释放素材，请核对原作品')
            # 核对的是这一次回执。状态、回执和占用一次性更新，避免晚到的操作释放已核销素材。
            with self.app.db_connection() as db:
                now=time.time()
                changed=db.execute("""UPDATE distribution_steps SET state='failed',message=?,updated_at=?
                    WHERE batch_id=? AND platform=? AND state=? AND receipt=? AND updated_at=?""",
                    ('用户已核实官方未接收；可重新核对继续',now,batch,platform,step['state'],step['receipt'],step['updated_at'])).rowcount
                if not changed:raise ValueError('回执状态已变化，请重新核实')
                db.execute("UPDATE distribution_batches SET updated_at=? WHERE id=?",(now,batch))
                db.execute("DELETE FROM media_claims WHERE owner=? AND platform=?",('batch:'+batch,platform))
                # 全组均已核实未接收时，旧版组指纹不应阻止同组再次确认。保留历史批次和原件索引。
                db.execute("""DELETE FROM distribution_materials WHERE batch_id=?
                              AND NOT EXISTS (SELECT 1 FROM media_claims WHERE owner=?)""",(batch,'batch:'+batch))
                db.execute("DELETE FROM receipt_checks WHERE batch=? AND platform=?",(batch,platform))
                if platform=='xhs':
                    row=db.execute('SELECT prepared FROM platform_xhs_receipts WHERE id=?',(step['receipt'],)).fetchone()
                    db.execute("UPDATE platform_xhs_receipts SET status='not_received' WHERE id=?",(step['receipt'],))
                else:
                    db.execute('DELETE FROM platform_attempts WHERE receipt=?',(step['receipt'],))
                    db.execute("UPDATE platform_receipts SET status='not_received' WHERE id=?",(step['receipt'],))
            if platform=='xhs' and row:
                self.app.clear_manual_pending(json.loads(row[0])['history_id'],step['binding']['profile_dir'])
        elif not self.set_step(batch,platform,state,'用户已在官方作品管理确认：'+('已发布' if state=='published' else '定时待发布'),
                               step['receipt'],expected=step):
            raise ValueError('回执状态已变化，请重新核实')
        self.aggregate(batch)
        return self.snapshot(batch_id=batch)

    def reconcile(self,batch,platform):
        item=self.snapshot(batch_id=batch)['batches']
        if not item:raise ValueError('任务不存在')
        step=next((s for s in item[0]['steps'] if s['platform']==platform),None)
        if not step or step['state'] not in ('unknown','submitted','accepted','reviewing','scheduled'):raise ValueError('此平台当前无需核实结果')
        previous = step.get('result') or {}
        prior = receipts.prior_evidence(previous)
        payload = step['payload'].get('payload', step['payload'])
        history = None
        with self.app.BROWSER_LOCK:
            self.check_binding(platform, step['binding'])
            if platform == 'xhs':
                platform_xhs.init(self.app)
                with self.app.db_connection() as db:
                    row = db.execute('SELECT prepared,attempted_at FROM platform_xhs_receipts WHERE id=?',
                                     (step['receipt'],)).fetchone()
                if not row or not row[1]:
                    raise ValueError('缺少小红书实际提交时间，请人工到笔记管理核对')
                history_id = json.loads(row[0])['history_id']
                attempt = datetime.fromtimestamp(row[1], receipts.BEIJING).isoformat()
                native = self.app.verify_history_published(history_id, attempt, step=step)
                if native['status'] in ('published','scheduled','reviewing','rejected'):
                    history = (history_id, native)
                result = {'status':{'published':'published','scheduled':'scheduled','reviewing':'submitted'}.get(native['status'],'unknown'),
                          'message':native.get('reason','请到笔记管理确认最终状态'),
                          'work_id':receipts.work_id(native), 'verified_slot':native.get('verified_slot'),
                          'url':native.get('url',''), 'checked_at':time.time()}
            else:
                with self.app.db_connection() as db:
                    attempt = db.execute('SELECT created_at FROM platform_attempts WHERE receipt=?',(step['receipt'],)).fetchone()
                if not attempt or not attempt[0]:
                    raise ValueError('缺少实际提交时间，请人工到官方作品管理核对')
                result = self.publisher.read_result(platform, {**payload, **prior}, attempt[0])

        # 即使读取器返回成功，写入前仍须核对到点和原作品号。空结果不得清掉旧凭据。
        expected_id, found_id = prior['expected_work_id'], receipts.work_id(result)
        try:
            if expected_id and expected_id != found_id:
                raise ValueError('未找到原作品 ID 对应的回执，保留原编号，继续核对')
            if result['status'] in ('published','scheduled') and not found_id:
                raise ValueError('缺少官方作品 ID，请核对管理页')
            if result['status'] == 'published':
                receipts.require_due(payload, time.time())
            if expected_id and prior['verified_slot'] and prior['verified_slot'] != receipts.slot_epoch(payload):
                raise ValueError('原作品预约与任务时间冲突，请人工核对')
        except ValueError as exc:
            history = None
            result = {'status':'unknown', 'message':str(exc), 'checked_at':time.time()}
        if expected_id:
            result['work_id'] = expected_id
            result['url'] = result.get('url') or previous.get('url','')
            result['verified_slot'] = prior['verified_slot'] or result.get('verified_slot')
        state = result['status']
        if state not in RECEIVED:
            state = 'unknown' if step['state']=='unknown' else 'submitted'
        if self.set_step(batch,platform,state,result.get('message',step['message']),step['receipt'],
                         expected=step,result=result,history=history):
            self.aggregate(batch)
        return self.snapshot(batch_id=batch)

    def schedule_check(self,batch,platform,tries=0,message=''):
        delay=[120,300,900,1800,3600,7200][min(max(int(tries),0),5)]
        with self.app.db_connection() as db:
            db.execute('INSERT OR REPLACE INTO receipt_checks VALUES (?,?,?,?)',(batch,platform,time.time()+delay,int(tries)))

    def auto_reconcile(self):
        """Re-read the official result of submitted content; never re-submit."""
        profile=self.app.active_profile_dir()
        with self.app.db_connection() as db:
            rows=db.execute("""SELECT s.batch_id,s.platform,b.profile,s.state,s.payload,c.due,c.tries FROM distribution_steps s
                JOIN distribution_batches b ON b.id=s.batch_id
                LEFT JOIN receipt_checks c ON c.batch=s.batch_id AND c.platform=s.platform
                WHERE b.profile=? AND b.state NOT IN ('cancelled','queued','running') AND s.state IN ('submitted','accepted','reviewing','unknown','scheduled')
                ORDER BY COALESCE(c.due,0),s.updated_at LIMIT 6""",(profile,)).fetchall()
        now=time.time()
        if not rows:
            # 没有待核对的提交时收起固定的作品管理标签，平时每个平台只留发布页标签。
            try:self.publisher.close_manage_tabs()
            except Exception:pass
            return
        for batch,platform,batch_profile,state,payload,due,tries in rows:
            if batch_profile!=profile:continue
            if due and due>now:continue
            tries=tries or 0
            if state=='scheduled':
                try:
                    when=json.loads(payload)
                    when=when.get('payload',when).get('schedule_time') or ''
                    if when:
                        from datetime import datetime
                        from platform_publishing import TZ
                        target=datetime.strptime(when.replace('T',' ')[:16],'%Y-%m-%d %H:%M').replace(tzinfo=TZ)
                        if target.timestamp()+600>now:
                            with self.app.db_connection() as db:
                                db.execute('INSERT OR REPLACE INTO receipt_checks VALUES (?,?,?,?)',(batch,platform,max(target.timestamp()+600,now+300),int(tries)))
                            continue
                except (ValueError,TypeError,KeyError):
                    pass
            if not self.app.BROWSER_LOCK.acquire(blocking=False):return
            try:
                self.reconcile(batch,platform)
                self.schedule_check(batch,platform,tries+1)
            except Exception as exc:
                self.schedule_check(batch,platform,tries+1,str(exc))
            finally:
                self.app.BROWSER_LOCK.release()
            return

    def start(self):
        if self.thread and self.thread.is_alive():return
        def worker():
            last_check=0.0
            while not self.stop.is_set():
                try:
                    if self.next_group_in()<=0:
                        with self.app.db_connection() as db:
                            # 在填写前等额度。手动批量确认后没有 plan_run，不能等到提交时才遇限频并留下待确认页。
                            row=db.execute("""SELECT id,profile,(plan_run<>'' OR request_id LIKE 'manual-batch:%')
                                AND prepare_only=0 AND EXISTS (
                                SELECT 1 FROM distribution_steps s WHERE s.batch_id=b.id AND platform='xhs'
                                AND s.state IN ('queued','preparing','verified'))
                                FROM distribution_batches b WHERE state='queued' ORDER BY created_at,rowid LIMIT 1""").fetchone()
                        if row and not (row[2] and self._wait_for_xhs(row[0],row[1])):
                            self.execute(row[0]);continue
                    # 即使还有待发批次，组间等待和账号限频期间也要按时回查已经提交的作品。
                    if time.time()-last_check>=60:
                        last_check=time.time();self.auto_reconcile();continue
                except Exception as exc:
                    print('分发后台暂不可用：'+type(exc).__name__,flush=True)
                self.wake.wait(5);self.wake.clear()
        self.thread=threading.Thread(target=worker,name='distribution-worker',daemon=True);self.thread.start()
