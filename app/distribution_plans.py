"""Shared intake and scheduling for reviewed batches and daily distribution."""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import re
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import copy_quality
import material_catalog
import vision_service
from platform_publishing import DECLARATIONS, TZ, channels_short_title, file_stats, profile_scope, validate

DEFAULT = {
    'root_path': '', 'targets': ['douyin'], 'daily_count': 1, 'times': ['21:00'],
    'enabled': False, 'use_vision': False, 'copy_mode': 'ai', 'mode': 'review',
    'tags': [], 'platform_settings': {}, 'xhs_settings': {}, 'max_images': 9,
    'order': 'sequential', 'kind': 'all', 'keyword': '', 'fixed_title': '', 'fixed_content': '',
}
NAMES = {'xhs': '小红书', 'douyin': '抖音', 'channels': '视频号'}
LEAD = timedelta(hours=2, minutes=15)
HORIZON = timedelta(days=14)


def init_tables(db):
    db.execute('CREATE TABLE IF NOT EXISTS distribution_plans (profile TEXT PRIMARY KEY,config TEXT NOT NULL,error TEXT NOT NULL DEFAULT \'\',updated_at REAL NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS distribution_materials (profile TEXT NOT NULL,fingerprint TEXT NOT NULL,source TEXT NOT NULL,batch_id TEXT NOT NULL,PRIMARY KEY(profile,fingerprint))')
    db.execute('CREATE TABLE IF NOT EXISTS distribution_slots (profile TEXT NOT NULL,slot TEXT NOT NULL,batch_id TEXT NOT NULL,PRIMARY KEY(profile,slot))')
    db.execute('CREATE TABLE IF NOT EXISTS distribution_assets (profile TEXT NOT NULL,sha256 TEXT NOT NULL,batch_id TEXT NOT NULL,PRIMARY KEY(profile,sha256))')


class NoMaterials(ValueError):
    """No mature, unused files. Leave the schedule enabled for the next scan."""


class DailyPlans:
    def __init__(self, app, distribution):
        self.app = app
        self.distribution = distribution
        self.lock = threading.RLock()
        self.thread = None
        self.stop = threading.Event()
        self.hash_cache = {}
        with app.db_connection() as db:
            init_tables(db)

    def get(self, profile):
        with self.app.db_connection() as db:
            row = db.execute('SELECT config,error FROM distribution_plans WHERE profile=?', (profile,)).fetchone()
        config = copy.deepcopy(DEFAULT)
        if row:
            config.update(json.loads(row[0]))
        return {'config': config, 'error': row[1] if row else ''}

    def _checked_config(self, raw):
        if not isinstance(raw, dict):
            raise ValueError('分发规则格式无效')
        c = copy.deepcopy(DEFAULT)
        c.update({k: copy.deepcopy(v) for k, v in raw.items() if k in DEFAULT})
        c['enabled'] = False
        if not isinstance(c['root_path'], str) or not c['root_path'].strip():
            raise ValueError('请选择素材文件夹')
        root = Path(c['root_path']).expanduser().resolve()
        if not root.is_dir():
            raise ValueError('请选择可读取的图片或视频素材目录')
        c['root_path'] = str(root)
        c['daily_count'], c['max_images'] = int(c['daily_count']), int(c['max_images'])
        if c['daily_count'] not in (1, 2):
            raise ValueError('每日分发限定 1～2 组')
        if not 1 <= c['max_images'] <= 18:
            raise ValueError('每组图片数量须为 1～18')
        if not isinstance(c['targets'], list) or not c['targets'] or any(p not in NAMES for p in c['targets']):
            raise ValueError('请选择有效平台')
        c['targets'] = list(dict.fromkeys(c['targets']))
        if c['order'] not in ('sequential', 'latest') or c['kind'] not in ('all', 'image', 'video'):
            raise ValueError('素材顺序或类型无效')
        if c['mode'] not in ('review', 'automatic') or c['copy_mode'] not in ('ai', 'sidecar', 'fixed'):
            raise ValueError('运行或文案方式无效')
        for field in ('fixed_title', 'fixed_content', 'keyword'):
            if not isinstance(c[field], str):
                raise ValueError('固定标题、正文和关键词应为文字')
            c[field] = c[field].strip()
        if c['copy_mode'] == 'fixed':
            if not c['fixed_title'] and not c['fixed_content']:
                saved = self.app.get_fixed_template()
                c['fixed_title'] = saved['title_prefix'] + ' × {客户名}'
                c['fixed_content'] = saved['content']
                if not c['tags']:
                    c['tags'] = saved['tags']
            if not c['fixed_title'] or not c['fixed_content']:
                raise ValueError('请填写固定标题和正文，或两项均留空沿用已保存的固定模板')
        c['use_vision'] = c['use_vision'] is True
        if c['use_vision']:
            vision_service.validate_config(vision_service.config(self.app), True)
        if not isinstance(c['times'], list) or len(c['times']) != c['daily_count']:
            raise ValueError('请为每日每一组设置一个北京时间')
        if any(not isinstance(t, str) or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', t) for t in c['times']) or len(set(c['times'])) != len(c['times']):
            raise ValueError('发布时间格式须为 HH:MM，且不能重复')
        c['times'].sort()
        if not isinstance(c['tags'], list) or len(c['tags']) > (5 if 'douyin' in c['targets'] else 10):
            raise ValueError('话题过多，同步抖音时最多 5 个')
        if any(not isinstance(t, str) or not t or re.search(r'[\s#@]', t) for t in c['tags']):
            raise ValueError('话题须逐项填写，不带空格、# 或 @')
        if len(set(c['tags'])) != len(c['tags']):
            raise ValueError('请删除重复话题')
        if not isinstance(c['platform_settings'], dict) or not isinstance(c['xhs_settings'], dict):
            raise ValueError('平台设置格式无效')
        # Never retain the current editor's file list, copy or previous task's receipts.
        # 合集属于单篇编辑状态：素材组不在该合集里，沿用会被官方合集核对判为不一致。
        keep = {'fx_params', 'location', 'shooting_location', 'shooting_date', 'original',
                'declaration', 'repost_origin', 'repost_source', 'activities', 'allow_copy', 'mentions', 'visibility'}
        c['xhs_settings'] = {k: v for k, v in c['xhs_settings'].items() if k in keep}
        c['xhs_settings'].pop('album', None)
        if 'xhs' in c['targets'] and c['xhs_settings'].get('visibility', '公开可见') != '公开可见' and len(c['targets']) > 1:
            raise ValueError('小红书非公开内容不能同步为其他平台的公开定时作品，请调整平台或可见范围')
        return c

    def _accounts(self, profile, config, *, check=False):
        ids, names = {}, {}
        for platform in config['targets']:
            if platform == 'xhs':
                identity = self.app.account_identity(profile)
                account_id, name = identity.get('user_id'), identity.get('nickname')
            else:
                binding = self.distribution.publisher.binding(platform, profile)
                account_id, name = binding.get('account_id'), binding.get('account')
            if not account_id:
                raise ValueError('请先连接并确认' + NAMES[platform] + '账号')
            if check and (config.get('expected_accounts') or {}).get(platform) != account_id:
                raise ValueError(NAMES[platform] + '账号已变化或旧计划未绑定账号，请核对后重新保存规则')
            ids[platform] = account_id
            names[platform] = name or account_id
        return ids, names

    @staticmethod
    def _check_overlap(db, profile, config):
        if 'xhs' in config['targets']:
            row = db.execute('SELECT enabled FROM automation_plans WHERE profile_dir=?', (profile,)).fetchone()
            if row and row[0]:
                raise ValueError('请先暂停小红书自动计划，避免与多平台每日计划重叠')

    def save(self, profile, raw):
        with self.lock:
            previous = self.get(profile)['config']
            if previous['enabled']:
                raise ValueError('请先暂停每日分发计划再修改')
            c = self._checked_config({**previous, **raw})
            c['expected_accounts'], c['account_names'] = self._accounts(profile, c)
            with self.app.db_connection() as db:
                db.execute('BEGIN IMMEDIATE')
                self._check_overlap(db, profile, c)
                db.execute('''INSERT INTO distribution_plans VALUES (?,?,?,?)
                              ON CONFLICT(profile) DO UPDATE SET config=excluded.config,
                              error=excluded.error,updated_at=excluded.updated_at''',
                           (profile, json.dumps(c, ensure_ascii=False), '', time.time()))
            return self.get(profile)

    def enabled(self, profile, enabled):
        with self.lock, profile_scope(self.distribution.publisher, profile):
            stored = self.get(profile)['config']
            c = stored
            if enabled:
                if stored['enabled']:
                    return self.get(profile)
                c = self._checked_config(stored)
                c['expected_accounts'], c['account_names'] = self._accounts(profile, stored, check=True)
                if c['copy_mode'] == 'ai' and not self.app.profile_prompt_block(profile) and not any(
                    self.app.db_get_setting(f'distribution_persona:{profile}:{p}', {}).get('brief', '').strip()
                    for p in c['targets']
                ):
                    raise ValueError('请先保存并确认账号画像')
                for target in c['targets']:
                    if target != 'xhs':
                        self.distribution.publisher.page(target)
                if c['copy_mode'] == 'ai' and not c['use_vision']:
                    if not self.app.text_model_config(profile).get('api_key'):
                        raise ValueError('AI 文案模型尚未配置，也可使用固定文案或发布文案.json')
                c['run_id'] = uuid.uuid4().hex
            c['enabled'] = bool(enabled)
            with self.app.db_connection() as db:
                db.execute('BEGIN IMMEDIATE')
                if enabled:
                    self._check_overlap(db, profile, c)
                db.execute('UPDATE distribution_plans SET config=?,error=?,updated_at=? WHERE profile=?',
                           (json.dumps(c, ensure_ascii=False), '', time.time(), profile))
            return self.get(profile)

    def _hash(self, path):
        s = path.stat()
        key = (str(path), s.st_size, s.st_mtime_ns, s.st_ctime_ns, s.st_ino)
        with self.lock:
            if key in self.hash_cache:
                return self.hash_cache[key]
        digest = file_stats([str(path)])[0][3]
        with self.lock:
            if len(self.hash_cache) > 20000:
                self.hash_cache.clear()
            self.hash_cache[key] = digest
        return digest

    def _used(self, profile, targets):
        if hasattr(self.app, 'used_media'):
            return self.app.used_media(profile)
        # Older installations have a single table of reservations.
        with self.app.db_connection() as db:
            hashes = {r[0] for r in db.execute('SELECT sha256 FROM distribution_assets WHERE profile=?', (profile,))}
        return {p: hashes for p in targets}

    def scan(self, profile, config=None, limit=None):
        c = config or self.get(profile)['config']
        if not c['root_path'] or not Path(c['root_path']).is_dir():
            raise ValueError('素材目录不可用，请连接磁盘')
        groups, now = [], time.time()
        used = self._used(profile, c['targets'])
        seen = {p: set(used.get(p, ())) for p in c['targets']}
        units = material_catalog.scan(c['root_path'], c['targets'], order=c['order'], keyword=c['keyword'], kind=c['kind'])
        for unit in units:
            # One selected group must have the same set of remaining platforms for *every* file.
            # Otherwise a single previously used image could suppress the rest of the shoot.
            chunks = {}
            for raw in unit['files']:
                path = Path(raw)
                if now - path.stat().st_mtime < 60:
                    continue
                digest = self._hash(path)
                remaining = tuple(p for p in unit['targets'] if digest not in seen[p])
                if not remaining:
                    continue
                for target in remaining:
                    seen[target].add(digest)
                chunks.setdefault(remaining, []).append((raw, digest))
            for remaining, rows in chunks.items():
                maximum = c['max_images'] if unit['kind'] == 'image' else 1
                for i in range(0, len(rows), maximum):
                    chunk = rows[i:i + maximum]
                    files, hashes = map(list, zip(*chunk))
                    fingerprint = hashlib.sha256(json.dumps([unit['kind'], hashes, sorted(remaining)]).encode()).hexdigest()
                    groups.append({**unit, 'all_files': unit['files'], 'files': files, 'hashes': hashes,
                                   'targets': list(remaining), 'fingerprint': fingerprint})
                    if limit and len(groups) >= limit:
                        return groups
        return groups

    def _copy(self, profile, c, group):
        folder = Path(group['folder'])
        source = Path(group.get('source_folder') or folder)
        if c['copy_mode'] == 'fixed':
            def render(value):
                return value.replace('{客户名}', group['client_name']).replace('{文件名}', group['name'])
            return {'title': render(c['fixed_title']), 'content': render(c['fixed_content'])}
        if c['copy_mode'] == 'sidecar':
            candidates = [source / '发布文案.json', folder / '发布文案.json']
            if group['kind'] == 'video':
                candidates.insert(0, Path(group['files'][0]).with_suffix('.json'))
            sidecar = next((p for p in candidates if p.is_file() and not p.is_symlink()), None)
            if not sidecar or sidecar.stat().st_size > 50000:
                raise ValueError('本组缺少小于 50KB 的发布文案.json，需包含 title、content')
            return json.loads(sidecar.read_text('utf-8-sig'))
        with self.app.db_connection() as db:
            rows = db.execute("""SELECT payload FROM distribution_steps s JOIN distribution_batches b
                ON b.id=s.batch_id WHERE b.profile=? AND b.state!='cancelled'
                ORDER BY b.created_at DESC LIMIT 60""", (profile,)).fetchall()
        recent = {}
        for (encoded,) in rows:
            step = json.loads(encoded)
            d = step.get('payload', step)
            key = d.get('title', ''), d.get('content', '')
            recent[key] = {'title': key[0], 'content': key[1]}
        copies = list(recent.values())
        generated = vision_service.generate(self.app, {
            'profile_dir': profile, 'platform': group['targets'][0], 'platforms': group['targets'],
            'files': group['files'], 'use_vision': c['use_vision'],
            'notes': copy_quality.material_notes(source) or copy_quality.material_notes(folder),
            'tags': c['tags'], 'recent_copies': copies[:8],
        })
        copy_quality.ensure_distinct(generated, copies)
        return generated

    def _targets(self, profile, c, group, content, slot):
        if not isinstance(content, dict) or not all(isinstance(content.get(k), str) for k in ('title', 'content')):
            raise ValueError('文案应包含文字标题 title 和正文 content')
        title, body = content['title'].strip(), content['content'].strip()
        if not title or not body or len(title) > 20 or len(body) + sum(len(t) + 2 for t in c['tags']) > 1000:
            raise ValueError('文案缺失或超限。标题最多 20 字，正文与话题合计最多 1000 字')
        common = {'title': title, 'content': body, 'tags': c['tags'],
                  'publish_mode': 'scheduled' if slot else 'immediate', 'schedule_time': slot or ''}
        targets = {}
        video = group['kind'] == 'video'
        for platform in group['targets']:
            if platform == 'xhs':
                d = {'visibility': '公开可见', **c['xhs_settings'], **common, 'profile_dir': profile,
                     'images': [] if video else group['files'], 'timezone': 'Asia/Shanghai',
                     'schedule_window': '', 'folder_path': group['folder'], 'folder_name': group['name'],
                     'material_root': c['root_path'], 'material_mode': 'mixed',
                     # 固定文案就是这一份：不套用编辑页的话题模板，避免三平台文案不一致。
                     'local_topic_template': '', 'topic_template': '',
                     'expected_user_id': c['expected_accounts'][platform]}
                if video:
                    d['video_path'] = group['files'][0]
                    if group.get('cover'):
                        d['cover'] = group['cover']
                    d.pop('allow_copy', None)
                targets[platform] = {'media_type': group['kind'], 'payload': d}
                continue
            settings = copy.deepcopy(c['platform_settings'].get(platform, {}))
            if isinstance(settings.get('shoot_region'), str):
                settings['shoot_region'] = [x.strip() for x in settings['shoot_region'].split('/') if x.strip()]
            if video:
                settings.pop('music', None)
            if platform == 'channels':
                settings.pop('allow_download', None)
                settings.pop('hotspot', None)
                if video:
                    # 短标题含 × 等符号会让视频号“发表”按钮置灰，这里先换成空格再判断长度。
                    short = channels_short_title(content.get('short_title') or title)
                    settings['short_title'] = short if 6 <= len(short) <= 16 else ''
            d = {'declaration': DECLARATIONS[platform][0], 'visibility': 'public', **settings, **common,
                 'platform': platform, 'media_type': group['kind'], 'files': group['files']}
            if group['kind'] == 'video' and group.get('cover'):
                d['cover'] = group['cover']
            # 同一份素材先经小红书压缩，抖音/视频号拿到的是压缩成品，大小在入队时复核。
            targets[platform] = validate(d, defer_size='xhs' in group['targets'] and group['kind'] == 'image')
        return targets

    def _require_running(self, profile, c):
        current = self.get(profile)['config']
        if not c.get('run_id') or not current['enabled'] or current.get('run_id') != c.get('run_id'):
            raise ValueError('计划已暂停或发生变化，请重新保存并启用')

    def _create(self, profile, c, group, slot, *, automatic=False, daily=False, manual_batch=False):
        self._accounts(profile, c, check=True)
        content = self._copy(profile, c, group)
        targets = self._targets(profile, c, group, content, slot)
        self._accounts(profile, c, check=True)
        # Slots are reserved by the same transaction that creates the task.
        # A cancelled slot can subsequently receive a new, distinct confirmation.
        source = 'daily' if daily else 'manual-batch' if manual_batch else 'preview'
        request = {
            'profile_dir': profile, 'targets': targets, 'request_id': f'{source}:{uuid.uuid4().hex}',
            'expected_accounts': c['expected_accounts'], 'source_key': group['fingerprint'],
            'paused': not automatic,
            'source_info': {'name': group['name'], 'folder': group['folder'], 'kind': group['kind'],
                            'files': group['files'], 'hashes': group['hashes'], 'cover': group.get('cover', ''),
                            'relative_path': group['relative_path'], 'client_name': group['client_name']},
        }
        if 'xhs' in targets:
            request['sync_from'] = 'xhs'
        if daily:
            self._require_running(profile, c)
            request['plan_run_id'] = c['run_id']
        result = self.distribution.create(request, reservation={**group, 'slot': slot})
        if not automatic:
            batch = result['batches'][0]['id']
            message = '待确认，尚未上传或发布'
            if slot:
                message += ' · 北京时间 ' + slot
            message += ' · ' + group['relative_path']
            if group['kind'] == 'video':
                message += ' / ' + Path(group['files'][0]).name
            # Do not let a second window's approval/cancellation get overwritten.
            with self.app.db_connection() as db:
                db.execute("UPDATE distribution_batches SET message=? WHERE id=? AND state='paused'", (message, batch))
            return self.distribution.snapshot(batch_id=batch)
        return result

    def build(self, profile, slot=None, automatic=False, *, run_id=None):
        with profile_scope(self.distribution.publisher, profile):
            c = self.get(profile)['config']
            if run_id is not None:
                if c.get('run_id') != run_id or not c['enabled']:
                    raise ValueError('计划已暂停或发生变化')
                automatic = c['mode'] == 'automatic'
            groups = self.scan(profile, c, limit=1)
            if not groups:
                raise NoMaterials('暂无未使用且已保存完成的素材组')
            return self._create(profile, c, groups[0], slot, automatic=automatic, daily=run_id is not None)

    def _reserved(self, profile, c):
        with self.app.db_connection() as db:
            used = {r[0] for r in db.execute('SELECT slot FROM distribution_slots WHERE profile=?', (profile,))}
            for platform, encoded in db.execute("""SELECT s.platform,s.payload FROM distribution_steps s
                    JOIN distribution_batches b ON b.id=s.batch_id WHERE b.profile=? AND b.state!='cancelled'
                    AND s.state!='cancelled'""", (profile,)):
                if platform in c['targets']:
                    d = json.loads(encoded)
                    slot = d.get('payload', d).get('schedule_time')
                    if slot:
                        used.add(slot.replace('T', ' ')[:16])
        if 'xhs' in c['targets'] and hasattr(self.app, 'reserved_schedule_times'):
            used.update(t.replace('T', ' ')[:16] for t in self.app.reserved_schedule_times(profile))
        return used

    def _slots(self, profile, c, now, horizon, explicit=None):
        reserved = self._reserved(profile, c)
        if explicit:
            if not isinstance(explicit, list):
                raise ValueError('请逐条指定完整的北京时间')
            try:
                dates = [datetime.strptime(t.replace('T', ' '), '%Y-%m-%d %H:%M').replace(tzinfo=TZ)
                         for t in explicit]
            except (TypeError, AttributeError, ValueError):
                raise ValueError('逐条排期格式应为 YYYY-MM-DD HH:MM') from None
            if len(set(dates)) != len(dates) or any(t < now + LEAD or t > now + horizon for t in dates):
                raise ValueError('逐条排期不能重复，须提前 2 小时 15 分钟且在 14 天内')
        else:
            dates = []
            for offset in range(horizon.days + 2):
                day = now.date() + timedelta(days=offset)
                for hhmm in c['times']:
                    when = datetime.fromisoformat(f'{day}T{hhmm}').replace(tzinfo=TZ)
                    if now + LEAD <= when <= now + horizon:
                        dates.append(when)
        counts = {}
        for slot in reserved:
            counts[slot[:10]] = counts.get(slot[:10], 0) + 1
        available = []
        for when in dates:
            slot = when.strftime('%Y-%m-%d %H:%M')
            day = slot[:10]
            if slot in reserved or counts.get(day, 0) >= c['daily_count']:
                if explicit:
                    raise ValueError(slot + ' 已占用或当日已达到计划上限，请调整排期')
                continue
            counts[day] = counts.get(day, 0) + 1
            available.append(slot)
        return available

    def build_once(self, profile, slot=None):
        """Run exactly one group with the saved rules, without enabling the daily plan.

        The plan keeps its paused/enabled flag. One content group becomes one
        batch with one valid slot; a second click, a second window or a service
        restart cannot produce another group for the same request.
        """
        with profile_scope(self.distribution.publisher, profile):
            stored = self.get(profile)['config']
            if stored['enabled']:
                raise ValueError('请先暂停每日计划，再执行单次一组')
            token = self.app.db_get_setting(f'one_run:{profile}', {}) or {}
            previous = token.get('batch_id') if isinstance(token, dict) else None
            if previous:
                item = self.distribution.snapshot(batch_id=previous)['batches']
                if item and item[0]['profile'] == profile and item[0]['state'] in ('queued', 'running', 'preparing'):
                    raise ValueError('上一组单次运行仍在处理，请先在分发记录里核对或取消')
            c = self._checked_config(stored)
            c['expected_accounts'], c['account_names'] = self._accounts(profile, c)
            chosen = None
            if slot:
                chosen = self._slots(profile, c, datetime.now(TZ), HORIZON, [slot])
                if not chosen:
                    raise ValueError('指定的北京时间不可用，请更换或留空立即执行')
                slot = chosen[0]
            groups = self.scan(profile, c, limit=1)
            if not groups:
                raise NoMaterials('暂无未使用且已保存完成的素材组')
            self.app.db_set_setting(f'one_run:{profile}', {'batch_id': '', 'started_at': time.time()})
            # 运行方式仍然是用户保存的规则：草稿模式只生成待确认，不自动提交。
            result = self._create(profile, c, groups[0], slot, automatic=c['mode'] == 'automatic')
            batch = result['batches'][0]['id']
            self.app.db_set_setting(f'one_run:{profile}', {'batch_id': batch, 'slot': slot or '', 'started_at': time.time()})
            return result

    def build_many(self, profile, config, count=15, *, now=None):
        """Freeze only paused drafts. Never enable, update or resume the saved plan."""
        count = int(count)
        if count < 1 or count > 15:
            raise ValueError('每次可制作 1～15 条预览')
        c = self._checked_config(config)
        c['expected_accounts'], c['account_names'] = self._accounts(profile, c)
        explicit = config.get('batch_times')
        if explicit and (not isinstance(explicit, list) or len(explicit) != count):
            raise ValueError('请为每条预览指定一个北京时间，或留空自动排期')
        slots = self._slots(profile, c, now or datetime.now(TZ), HORIZON, explicit)
        if not slots:
            raise ValueError('未来 14 天没有空余时段，请调整排期或每天组数')
        groups = self.scan(profile, c, limit=min(count, len(slots)))
        if not groups:
            raise NoMaterials('没有符合条件的未使用素材。新文件请在保存完成 1 分钟后再试')
        batches = []
        reason = ''
        with profile_scope(self.distribution.publisher, profile):
            for group, slot in zip(groups, slots):
                try:
                    result = self._create(profile, c, group, slot, manual_batch=True)
                except Exception as exc:
                    if not batches:
                        raise
                    reason = f'已在 {group["name"]} 停止制作，{str(exc)[:500]}'
                    break
                batches.extend(result['batches'])
        if not reason and len(batches) < count:
            if len(slots) <= len(groups):
                reason = '14 天内空余排期不足，已跳过占用时段。可调整为每天两组或稍后继续'
            else:
                reason = '未使用的素材不足，已跳过使用过的文件和刚保存不足 1 分钟的文件'
        message = f'已制作 {len(batches)}/{count} 条待确认预览，尚未上传或发布'
        if reason:
            message += '。' + reason
        return {'batches': batches, 'requested': count, 'message': message}

    def tick(self, now=None):
        now = now or datetime.now(TZ)
        with self.app.db_connection() as db:
            profiles = [(r[0], json.loads(r[1])) for r in db.execute('SELECT profile,config FROM distribution_plans')]
        for profile, c in profiles:
            if not c.get('enabled'):
                continue
            try:
                self._require_running(profile, c)
                self._accounts(profile, c, check=True)
                for slot in self._slots(profile, c, now, timedelta(hours=26)):
                    self._require_running(profile, c)
                    self.build(profile, slot, run_id=c['run_id'])
            except Exception as exc:
                # Exit the entire profile iteration, including tomorrow's slots.
                # A stale tick must never overwrite a later pause/enable command.
                with self.app.db_connection() as db:
                    db.execute('BEGIN IMMEDIATE')
                    row = db.execute('SELECT config FROM distribution_plans WHERE profile=?', (profile,)).fetchone()
                    if not row:
                        continue
                    current = json.loads(row[0])
                    if not current.get('enabled') or current.get('run_id') != c.get('run_id'):
                        continue
                    if not isinstance(exc, NoMaterials):
                        current['enabled'] = False
                    db.execute('UPDATE distribution_plans SET config=?,error=?,updated_at=? WHERE profile=?',
                               (json.dumps(current, ensure_ascii=False), str(exc)[:1000], time.time(), profile))

    def start(self):
        if self.thread and self.thread.is_alive():
            return

        def run():
            while not self.stop.is_set():
                try:
                    self.tick()
                except Exception:
                    logging.exception('每日分发检查失败')
                self.stop.wait(30)

        self.thread = threading.Thread(target=run, name='daily-distribution', daemon=True)
        self.thread.start()
