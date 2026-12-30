"""Shared intake and scheduling for reviewed batches and daily distribution."""
from __future__ import annotations

import copy
import hashlib
import json
import logging
import random
import re
import shutil
import threading
import time
import uuid
from bisect import bisect_left
from datetime import datetime, timedelta
from itertools import permutations
from pathlib import Path

import copy_quality
import imagefx
import material_catalog
import mark_recovery
import media_ledger
import publish_guard
import vision_service
from platform_publishing import DECLARATIONS, TZ, channels_short_title, file_stats, profile_scope, validate

DEFAULT = {
    'root_path': '', 'targets': ['douyin'], 'daily_count': 1, 'times': ['21:00'],
    'time_mode': 'fixed', 'windows': [],
    'enabled': False, 'use_vision': False, 'copy_mode': 'ai', 'mode': 'review',
    'copy_style': 'professional', 'fx_mode': 'inherit',
    'tags': [], 'platform_settings': {}, 'xhs_settings': {}, 'max_images': 9,
    'order': 'sequential', 'kind': 'all', 'keyword': '', 'keyword_exact': True,
    'fixed_title': '', 'fixed_content': '',
    # 04 固定模板与预览：用途、话题模板来源、平台合集与分类记忆。
    'purpose': '', 'template_name': '', 'album_mode': 'none', 'album_general': '', 'album_male': '',
    'album_female': '', 'album_fallback': 'general', 'album_platform': {}, 'category_map': {},
}
NAMES = {'xhs': '小红书', 'douyin': '抖音', 'channels': '视频号'}
LEAD = timedelta(hours=2, minutes=15)
HORIZON = timedelta(days=14)
# 托管用途决定选材。内置用途默认沿用固定模板，也可在任务中明确选择 AI 文案。
PURPOSES = {'retouched': '精修图', 'behind': '花絮图', 'final': '剪辑成片'}
PURPOSE_KIND = {'retouched': 'image', 'behind': 'image', 'final': 'video'}
# 已确认并冻结的三端共同模板：标题、正文和话题顺序都只有这一份，不按平台截断或改写。
HOSTED_TEMPLATE = {'title': '27届艺考生 × {客户名}', 'content': '一路顺风',
                   'tags': ['艺考照', '27届艺考照', '北京艺考照', '艺考妆造', '艺考证件照']}
TAG_LIMIT = {'xhs': 10, 'douyin': 5, 'channels': 10}
ALBUM_MODES = ('none', 'general', 'category')
ALBUM_LABELS = {'album_general': '通用合集', 'album_male': '男生合集', 'album_female': '女生合集'}
CATEGORY_LABELS = {'male': '男生', 'female': '女生'}
ALBUM_FIELD = {'xhs': 'album', 'douyin': 'collection', 'channels': 'collection'}
ALBUM_MARKERS = {'male': ('艺考照男生', '男生艺考照'), 'female': ('艺考照女生', '女生艺考照')}
# 各平台没有的字段要如实说明，不能写成已填。
FIELD_NOTES = {('channels', 'video'): '视频号没有标题输入框：只填短标题（× 换成空格），标题不单独填写'}
PREVIEW_TTL = 12 * 3600


PLAN_LIMIT = 5
ACCOUNT_LIMIT = 5
SLOT_GAP = 15
PLAN_COLUMNS = 'plan_id,name,version,archived,config,error,migration_note'


def init_tables(db):
    """先保存旧规则，再把计划身份和待执行的旧批次一起迁移。事务失败时可原样回滚。"""
    if not db.in_transaction:
        db.execute('BEGIN IMMEDIATE')
    columns = {r[1] for r in db.execute('PRAGMA table_info(distribution_plans)')}
    legacy = bool(columns and 'plan_id' not in columns)
    if legacy:
        db.execute('ALTER TABLE distribution_plans RENAME TO distribution_plans_v1')
    db.execute("""CREATE TABLE IF NOT EXISTS distribution_plans (
        plan_id TEXT PRIMARY KEY, profile TEXT NOT NULL, name TEXT NOT NULL,
        version INTEGER NOT NULL DEFAULT 1, archived INTEGER NOT NULL DEFAULT 0,
        config TEXT NOT NULL, error TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL,
        migration_note TEXT NOT NULL DEFAULT '')""")
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS distribution_plan_names
                  ON distribution_plans(profile,name) WHERE archived=0""")
    batch_columns = {r[1] for r in db.execute('PRAGMA table_info(distribution_batches)')}
    if batch_columns:
        for column, field in [('plan_id', "TEXT NOT NULL DEFAULT ''"), ('plan_version', 'INTEGER NOT NULL DEFAULT 0'),
                              ('plan_day', "TEXT NOT NULL DEFAULT ''")]:
            if column not in batch_columns:
                db.execute(f'ALTER TABLE distribution_batches ADD COLUMN {column} {field}')
    if legacy:
        for profile, raw, error, updated in db.execute('SELECT profile,config,error,updated_at FROM distribution_plans_v1'):
            config = json.loads(raw)
            note = ''
            if config.get('order') == 'random':
                config['order'] = 'sequential'
                note = '旧版随机顺序已迁移为顺序，可改为最新。'
            if config.get('enabled'):
                config['enabled'] = False
                config.pop('run_id', None)
                note += '升级后已暂停，请重新核对并授权。'
            plan_id = uuid.uuid4().hex
            name = PURPOSES.get(config.get('purpose'), '原每日计划')
            db.execute("""INSERT INTO distribution_plans(plan_id,profile,name,config,error,updated_at,migration_note)
                          VALUES (?,?,?,?,?,?,?)""", (plan_id, profile, name, json.dumps(config, ensure_ascii=False),
                                                       error, updated, note))
            if batch_columns:
                db.execute("""UPDATE distribution_batches SET plan_id=?,plan_version=1,
                              plan_day=date(created_at,'unixepoch','+8 hours')
                              WHERE profile=? AND (request_id LIKE 'daily:%' OR plan_run<>'')""", (plan_id, profile))
    db.execute('CREATE TABLE IF NOT EXISTS distribution_materials (profile TEXT NOT NULL,fingerprint TEXT NOT NULL,source TEXT NOT NULL,batch_id TEXT NOT NULL,PRIMARY KEY(profile,fingerprint))')
    db.execute('CREATE TABLE IF NOT EXISTS distribution_slots (profile TEXT NOT NULL,slot TEXT NOT NULL,batch_id TEXT NOT NULL,PRIMARY KEY(profile,slot))')
    db.execute('CREATE TABLE IF NOT EXISTS distribution_assets (profile TEXT NOT NULL,sha256 TEXT NOT NULL,batch_id TEXT NOT NULL,PRIMARY KEY(profile,sha256))')
    db.execute("""CREATE TABLE IF NOT EXISTS distribution_plan_draws (
        profile TEXT NOT NULL, plan_id TEXT NOT NULL, day TEXT NOT NULL, rule TEXT NOT NULL, times TEXT NOT NULL,
        PRIMARY KEY(profile,plan_id,day,rule))""")
    # distribution_previews：「预览下一组」看过的那一组。只是记录，不占用素材、不排期、不发布。
    db.execute('CREATE TABLE IF NOT EXISTS distribution_previews (id TEXT PRIMARY KEY,profile TEXT NOT NULL,created_at REAL NOT NULL,state TEXT NOT NULL,payload TEXT NOT NULL)')


class NoMaterials(ValueError):
    """No mature, unused files. Leave the schedule enabled for the next scan."""


class WaitForUser(ValueError):
    """这一组缺的是本人才能补的条件（等待指定分类、没有空余时段）：不制作、不占用，计划继续等待。"""


def schedule_windows(app, profile):
    windows = app.account_setting('schedule_windows', [], profile)
    return list(dict.fromkeys(t.strip() for t in windows if isinstance(t, str) and t.strip())) if isinstance(windows, list) else []


def _rule(c):
    return json.dumps([c['daily_count'], sorted(c['windows'])], ensure_ascii=False)


def _draw_key(c):
    if c.get('plan_id'):
        return c['plan_id']
    # 未保存的预览按同一份选材和时段规则暂存，首次保存时把抽中的时刻转交新计划。
    raw = [c[k] for k in ('root_path', 'purpose', 'kind', 'keyword', 'targets')]
    if c['keyword'] and c.get('keyword_exact'):
        raw.append('exact')
    return 'draft:' + hashlib.sha256(json.dumps(raw).encode()).hexdigest()


def _drawn(db, profile, c, day):
    row = db.execute("""SELECT times FROM distribution_plan_draws
                        WHERE profile=? AND plan_id=? AND day=? AND rule=?""",
                     (profile, _draw_key(c), day, _rule(c))).fetchone()
    return json.loads(row[0]) if row else None


def _minute(t):
    return int(t[:2]) * 60 + int(t[3:])


def _space(a, b):
    distance = abs(a - b)
    return min(distance, 1440 - distance) >= SLOT_GAP


def _can_fit_after(start, remaining):
    """以 start 为一天的起点。给定先后顺序时，每组尽早安排就给后面留下了最大空间。"""
    # 只枚举剩余最多四组的顺序，不枚举所有分钟组合。最后一组也要和起点错开。
    for order in permutations(remaining):
        last = start
        for minutes in order:
            index = bisect_left(minutes, last + SLOT_GAP)
            if index == len(minutes) or minutes[index] > start + 1440 - SLOT_GAP:
                break
            last = minutes[index]
        else:
            return True
    return False


def _select_minutes(choices, blocked, *, earliest=0, draw=False):
    """先安排候选分钟最少的计划，优先选未过期、同计划未用过的时段。"""
    ordered = sorted(choices, key=lambda item: len(item[1]))
    rng = random.SystemRandom()
    chosen = {}
    excluded = {(t + d) % 1440 for t in blocked for d in range(1 - SLOT_GAP, SLOT_GAP)}
    for index, (key, candidates) in enumerate(ordered):
        options = [m for m in candidates if m not in excluded]
        remaining = []
        for _, other in ordered[index + 1:]:
            minutes = sorted(m for m in other if m not in excluded)
            # 复制到第二天，方便从任一候选分钟开始跨零点查找。
            remaining.append(minutes + [m + 1440 for m in minutes])
        if draw:
            rng.shuffle(options)
        previous = chosen.setdefault(key, [])
        used = {candidates[t] for t in previous}
        options.sort(key=lambda minute: (minute < earliest, candidates[minute] in used))
        for minute in options:
            if _can_fit_after(minute, remaining):
                previous.append(minute)
                excluded.update((minute + d) % 1440 for d in range(1 - SLOT_GAP, SLOT_GAP))
                break
        else:
            return None
    return chosen


def automatic_allowed(db, profile, c):
    if 'only_preview' in c:
        # 单组确认仅在本次预览的生命周期内有效，不能继承或授予账号级的长期授权。
        scope = c['only_preview']
        state = 'queued' if scope.get('batch_id') else 'hosting'
        return c['mode'] == 'automatic' and bool(db.execute("""SELECT 1 FROM distribution_previews
            WHERE profile=? AND id=? AND state=?""", (profile, scope['id'], state)).fetchone())
    # 账号授权被撤销后，另一份计划的新授权不能唤醒这次运行留下的任务。
    row = db.execute('SELECT granted_at FROM auto_submit_consent WHERE profile=?', (profile,)).fetchone()
    return bool(row and c.get('consent_at', row[0]) == row[0])


def expired_schedule(item, wait_seconds=0):
    """休眠、重启或队列阻塞后，过期的计划任务不再打开页面，也不补发。"""
    now = datetime.now(TZ)
    for step in item['steps']:
        payload = step['payload'].get('payload', step['payload'])
        try:
            when = datetime.strptime(payload['schedule_time'], '%Y-%m-%d %H:%M').replace(tzinfo=TZ)
        except (KeyError, TypeError, ValueError):
            return True
        if payload.get('publish_mode') != 'scheduled' or (when - now).total_seconds() < 7200 + wait_seconds:
            return True
    return False


def _daily_available(db, profile, plan_id, limit, day, slot):
    """制作日和计划发表日分别限量。跨零点的两个窗口也只能使用同一份额度。"""
    rows = db.execute("""SELECT b.plan_id,b.plan_day,s.slot,b.id FROM distribution_slots s
                         JOIN distribution_batches b ON b.id=s.batch_id
                         WHERE s.profile=? AND b.plan_day<>'' AND b.state!='cancelled'
                         AND (b.plan_day=? OR substr(s.slot,1,10)=? OR
                              abs(strftime('%s',s.slot)-strftime('%s',?))<?)""",
                      (profile, day, slot[:10], slot, SLOT_GAP * 60)).fetchall()
    made = list({bid:pid for pid,made_day,_,bid in rows if made_day == day}.values())
    scheduled = list({bid:pid for pid,_,t,bid in rows if t[:10] == slot[:10]}.values())
    if any(len(ids) >= ACCOUNT_LIMIT or ids.count(plan_id) >= limit for ids in (made, scheduled)):
        return False
    when = datetime.fromisoformat(slot)
    return all(abs(when - datetime.fromisoformat(t)) >= timedelta(minutes=SLOT_GAP) for _, _, t, _ in rows)


def _end_preview(db, profile, c, state):
    scope = c.pop('only_preview')
    c['enabled'] = False
    c.pop('run_id', None)
    db.execute("""UPDATE distribution_previews SET state=? WHERE profile=? AND id=?
                  AND state IN ('hosting','queued')""", (state, profile, scope['id']))


def finish_preview_batch(db, batch):
    """与本地批次的结束、暂停或取消一起提交。官方到点回查仍由原批次继续。"""
    row = db.execute("""SELECT p.profile,p.plan_id,p.config,b.state,b.message FROM distribution_batches b
        JOIN distribution_plans p ON p.plan_id=b.plan_id AND p.profile=b.profile AND p.version=b.plan_version
        WHERE b.id=? AND b.state NOT IN ('queued','running') AND p.archived=0
        AND json_extract(p.config,'$.only_preview.batch_id')=b.id
        AND json_extract(p.config,'$.run_id')=b.plan_run""", (batch,)).fetchone()
    if not row:
        return
    profile, plan_id, raw, state, message = row
    c = json.loads(raw)
    _end_preview(db, profile, c, 'cancelled' if state == 'cancelled' else 'consumed')
    c['preview_result'] = '本次单组托管已停止，请在分发记录核对结果。'
    db.execute("""UPDATE distribution_plans SET config=?,version=version+1,error=?,updated_at=?
                  WHERE profile=? AND plan_id=?""", (json.dumps(c, ensure_ascii=False),
                  message if state in ('attention','paused') else '', time.time(), profile, plan_id))


def check_plan_reservation(db, profile, plan_id, version, run_id, day, slot, *, batch, preview_id):
    """分发服务在写批次的同一事务里调用，防止扫描期间另一窗口停用、修改或抢先排期。"""
    row = db.execute("""SELECT config FROM distribution_plans
                        WHERE profile=? AND plan_id=? AND version=? AND archived=0""",
                     (profile, plan_id, version)).fetchone()
    if not row:
        raise ValueError('每日计划已暂停或发生变化，本次制作已取消')
    c = json.loads(row[0])
    if 'only_preview' in c:
        scope = c['only_preview']
        now = datetime.now(TZ)
        if not run_id or scope.get('batch_id') or preview_id != scope['id'] or scope['slot'] != slot:
            raise ValueError('仅限预览这一组，不能重复制作或更换时段')
        if now.date().isoformat() != day or datetime.fromisoformat(slot).replace(tzinfo=TZ) < now + LEAD:
            raise ValueError('预览时段已错过或提前量不足，不会改期')
        if not automatic_allowed(db, profile, c):
            raise ValueError('本次单组托管授权已撤销')
        # 预览、计划运行编号和唯一批次在同一次写事务中绑定。即使以后取消并释放时段也不能再建。
        if db.execute("""UPDATE distribution_previews SET state='queued' WHERE profile=? AND id=?
                         AND state='hosting' AND created_at>=?""",
                      (profile, preview_id, time.time() - PREVIEW_TTL)).rowcount != 1:
            raise ValueError('这次预览已失效，请重新预览')
        db.execute("""UPDATE distribution_plans SET config=json_set(config,'$.only_preview.batch_id',?)
                      WHERE plan_id=?""", (batch, plan_id))
    if run_id:
        if not c.get('enabled') or c.get('run_id') != run_id:
            raise ValueError('每日计划已暂停或发生变化，本次制作已取消')
        c['plan_id'] = plan_id
        times = _drawn(db, profile, c, slot[:10]) if c.get('time_mode') == 'windows' and slot else c['times']
        if not day or not slot or slot[11:] not in (times or []):
            raise ValueError('每日计划时段已变化，请重新核对')
        if not _daily_available(db, profile, plan_id, c['daily_count'], day, slot):
            raise WaitForUser('该时段已占用或当天已达到计划上限')


def _plan_defaults(raw):
    defaults = copy.deepcopy(DEFAULT)
    if raw.get('purpose'):
        defaults['copy_mode'] = 'fixed'
    return defaults


def _stored_config(raw):
    # 旧版只支持包含匹配，只有新建任务才默认精确匹配。
    saved = json.loads(raw)
    return {**_plan_defaults(saved), 'keyword_exact': False, **saved}


class DailyPlans:
    def __init__(self, app, distribution):
        self.app = app
        self.distribution = distribution
        self.lock = threading.RLock()
        self.thread = None
        self.stop = threading.Event()
        self.hash_cache = {}
        self.scan_count = 0
        self.last_scan_at = None
        with app.db_connection() as db:
            init_tables(db)

    @staticmethod
    def _decode(row):
        config = _stored_config(row[4]) if row else copy.deepcopy(DEFAULT)
        return {'plan_id': row[0] if row else '', 'name': row[1] if row else '',
                'version': row[2] if row else 0, 'archived': bool(row and row[3]),
                'config': config, 'error': row[5] if row else '', 'migration_note': row[6] if row else ''}

    def get(self, profile, plan_id=None, version=None):
        # 空字符串代表尚未保存的草稿。旧调用省略 ID 仅在该账号至多有一条有效计划时接受。
        with self.app.db_connection() as db:
            if plan_id is None:
                rows = db.execute(f'SELECT {PLAN_COLUMNS} FROM distribution_plans WHERE profile=? AND archived=0 LIMIT 2',
                                  (profile,)).fetchall()
                if len(rows) > 1:
                    raise ValueError('请选择要操作的每日计划')
                row = rows[0] if rows else None
            elif plan_id:
                row = db.execute(f'SELECT {PLAN_COLUMNS} FROM distribution_plans WHERE profile=? AND plan_id=?',
                                 (profile, plan_id)).fetchone()
                if not row or row[3]:
                    raise ValueError('计划不存在、已归档或不属于当前账号，请刷新')
            else:
                row = None
        plan = self._decode(row)
        if version is not None and (type(version) is not int or plan['version'] != version):
            raise ValueError('计划已在其他窗口修改，请刷新后重试')
        return plan

    def _status(self, profile, plan):
        return {**plan, 'waiting': plan['config'].get('waiting', ''),
                'missing': [] if plan['archived'] else self.missing(profile, plan['config'])}

    def status(self, profile, plan_id=None):
        return self._status(profile, self.get(profile, plan_id))

    def list_plans(self, profile):
        with self.app.db_connection() as db:
            rows = db.execute(f'SELECT {PLAN_COLUMNS} FROM distribution_plans WHERE profile=? ORDER BY archived,rowid',
                              (profile,)).fetchall()
        return [self._status(profile, self._decode(row)) for row in rows]

    @staticmethod
    def _write_plan(db, profile, plan, c, *, name=None, archive=False, error=''):
        name = name if name is not None else plan['name'] or PURPOSES.get(c['purpose'], '每日计划')
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 40:
            raise ValueError('计划名称须为 1～40 字')
        name = name.strip()
        if not plan['plan_id']:
            # 在同一个写事务里计数和新增，多个窗口不能同时拿到最后一个名额。
            count = db.execute('SELECT COUNT(*) FROM distribution_plans WHERE profile=? AND archived=0',
                               (profile,)).fetchone()[0]
            if count >= PLAN_LIMIT:
                raise ValueError(f'每个账号最多保留 {PLAN_LIMIT} 个未归档的托管任务，请先归档不再使用的任务')
        plan_id = plan['plan_id'] or uuid.uuid4().hex
        if db.execute('SELECT 1 FROM distribution_plans WHERE profile=? AND name=? AND archived=0 AND plan_id<>?',
                      (profile, name, plan_id)).fetchone():
            raise ValueError('已有同名计划，请更换名称')
        data = json.dumps(c, ensure_ascii=False)
        if plan['plan_id']:
            changed = db.execute("""UPDATE distribution_plans SET name=?,config=?,error=?,updated_at=?,archived=?,
                                  version=version+1 WHERE profile=? AND plan_id=? AND version=? AND archived=0""",
                                 (name, data, error, time.time(), int(archive), profile, plan_id, plan['version']))
            if changed.rowcount != 1:
                raise ValueError('计划已在其他窗口修改，请刷新后重试')
        else:
            db.execute("""INSERT INTO distribution_plans(plan_id,profile,name,config,error,updated_at)
                          VALUES (?,?,?,?,?,?)""", (plan_id, profile, name, data, error, time.time()))
        return plan_id

    def templates(self, profile):
        """账号保存的话题模板：名字和它实际包含的话题。模板名不能当成话题。"""
        items = self.app.account_setting('local_topic_templates', [], profile_dir=profile)
        return [{'name': str(item.get('name') or ''), 'tags': [str(t) for t in item.get('tags', [])]}
                for item in items if isinstance(item, dict) and item.get('name')]

    def template(self, profile, name):
        return next((item for item in self.templates(profile) if item['name'] == name), None)

    def albums_available(self, profile):
        """账号可用的小红书合集：已同步的官方合集，加上本人手动填写的名称。没有同步过时返回 None。"""
        synced = self.app.db_get_setting(f'publishing_resources:{profile}', {})
        synced = synced if isinstance(synced, dict) else {}
        manual = self.app.account_setting('manual_albums', [], profile_dir=profile)
        manual = [str(x) for x in manual if isinstance(x, str) and x.strip()] if isinstance(manual, list) else []
        official = None
        if (synced.get('status') or {}).get('albums', {}).get('ok') is True:
            official = [str(x) for x in synced.get('albums') or []]
        return {'official': official, 'manual': manual,
                'all': list(dict.fromkeys((official or []) + manual))}

    def _checked_config(self, raw, profile=None):
        if not isinstance(raw, dict):
            raise ValueError('分发规则格式无效')
        c = _plan_defaults(raw)
        c.update({k: copy.deepcopy(v) for k, v in raw.items() if k in DEFAULT})
        c['enabled'] = False
        if not isinstance(c['root_path'], str) or not c['root_path'].strip():
            raise ValueError('请选择素材文件夹')
        root = Path(c['root_path']).expanduser().resolve()
        if not root.is_dir():
            raise ValueError('请选择可读取的图片或视频素材目录')
        c['root_path'] = str(root)
        c['daily_count'], c['max_images'] = int(c['daily_count']), int(c['max_images'])
        if c['daily_count'] not in (1, 2, 3):
            raise ValueError('每日分发限定 1～3 组')
        if not 1 <= c['max_images'] <= 18:
            raise ValueError('每组图片数量须为 1～18')
        if not isinstance(c['targets'], list) or not c['targets'] or any(p not in NAMES for p in c['targets']):
            raise ValueError('请选择有效平台')
        c['targets'] = list(dict.fromkeys(c['targets']))
        if c['order'] not in ('sequential', 'latest') or c['kind'] not in ('all', 'image', 'video'):
            raise ValueError('素材顺序或类型无效')
        if c['mode'] not in ('review', 'automatic') or c['copy_mode'] not in ('ai', 'sidecar', 'fixed'):
            raise ValueError('运行或文案方式无效')
        if c['copy_mode'] == 'ai' and (not isinstance(c['copy_style'], str) or c['copy_style'] not in self.app.COPY_STYLES):
            raise ValueError('请选择有效的 AI 文案类型')
        if not isinstance(c['keyword_exact'], bool):
            raise ValueError('关键词精确匹配选项须为布尔值')
        for field in ('fixed_title', 'fixed_content', 'keyword'):
            if not isinstance(c[field], str):
                raise ValueError('固定标题、正文和关键词应为文字')
            c[field] = c[field].strip()
        # 04 用途与合集：只接受明确给出的值；格式不对直接说明，不猜。
        if c['purpose'] not in ('', *PURPOSES):
            raise ValueError('托管用途无效，请重新选择精修图、花絮图或剪辑成片')
        c['template_name'] = str(c['template_name'] or '').strip()[:60]
        if c['album_mode'] not in ALBUM_MODES:
            raise ValueError('合集方式无效')
        for field in ALBUM_LABELS:
            if not isinstance(c[field], str):
                raise ValueError('合集名称应为文字')
            c[field] = c[field].strip()[:100]
        if c['album_fallback'] not in ('general', 'ask'):
            raise ValueError('没有可靠标记时的合集处理方式无效')
        if not isinstance(c['album_platform'], dict) or not isinstance(c['category_map'], dict):
            raise ValueError('平台合集或分类记忆格式无效')
        c['album_platform'] = {p: str(v).strip()[:100] for p, v in c['album_platform'].items()
                               if p in NAMES and str(v).strip()}
        c['category_map'] = {str(k).strip()[:100]: v for k, v in c['category_map'].items()
                             if str(k).strip() and v in CATEGORY_LABELS}
        if c['purpose']:
            c['kind'] = PURPOSE_KIND[c['purpose']]
        if c['copy_mode'] == 'fixed':
            if c['purpose'] and not any(c[k] for k in ('tags', 'template_name', 'fixed_title', 'fixed_content')):
                c['tags'] = list(HOSTED_TEMPLATE['tags'])
            if c['purpose'] and (not c['fixed_title'] or not c['fixed_content']):
                # 托管固定模板：哪一项空着就用已确认的那一项。
                c['fixed_title'] = c['fixed_title'] or HOSTED_TEMPLATE['title']
                c['fixed_content'] = c['fixed_content'] or HOSTED_TEMPLATE['content']
            elif not c['fixed_title'] and not c['fixed_content']:
                saved = self.app.get_fixed_template()
                c['fixed_title'] = saved['title_prefix'] + ' × {客户名}'
                c['fixed_content'] = saved['content']
                if not c['tags']:
                    c['tags'] = saved['tags']
            if not c['fixed_title'] or not c['fixed_content']:
                raise ValueError('请填写固定标题和正文，或两项均留空沿用已保存的固定模板')
        if c['purpose'] and c['copy_mode'] == 'sidecar':
            raise ValueError('精修图、花絮照和剪辑成片请选择固定文案或 AI 文案')
        if c['purpose'] and c['copy_mode'] == 'fixed' and c['use_vision']:
            raise ValueError('托管固定模板不使用 AI 识图，请关闭识图')
        c['use_vision'] = c['use_vision'] is True
        if c['use_vision']:
            vision_service.validate_config(vision_service.config(self.app), True)
        if c['time_mode'] == 'windows':
            common = schedule_windows(self.app, profile)
            if not isinstance(c['windows'], list) or not c['windows'] or any(t not in common for t in c['windows']):
                raise ValueError('请从当前账号画像的常用发布时间段里选择至少一个时段')
            c['windows'] = list(dict.fromkeys(c['windows']))
            c['times'] = []
            options = self._window_minutes(c)
            if _select_minutes([('', options)] * c['daily_count'], []) is None:
                raise ValueError(f'所选时段无法安排每天 {c["daily_count"]} 组，请扩大时段或减少组数，每组至少错开 {SLOT_GAP} 分钟')
        elif c['time_mode'] == 'fixed':
            c['windows'] = []
            if not isinstance(c['times'], list) or len(c['times']) != c['daily_count']:
                raise ValueError('请为每日每一组设置一个北京时间，1～2 个时刻只能安排 1～2 组，3 组需要三个时刻')
            if any(not isinstance(t, str) or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d', t) for t in c['times']) or len(set(c['times'])) != len(c['times']):
                raise ValueError('发布时间格式须为 HH:MM，且不能重复')
            c['times'].sort()
        else:
            raise ValueError('请选择固定时刻或按账号画像时段随机选时')
        if not isinstance(c['tags'], list):
            raise ValueError('话题格式无效')
        template = self.template(profile, c['template_name']) if profile is not None and c['template_name'] else None
        if template and not c['tags']:
            # 选了账号模板却还没保存话题：按模板原样解析出全部话题；超限时由下面的检查列出原列表等人选择。
            c['tags'] = list(template['tags'])
        limit = min(TAG_LIMIT[p] for p in c['targets'])
        if len(c['tags']) > limit:
            # 超限就把原列表完整列出来，等人选择共同子集；不截断，也不按平台分别改写。
            strict = '、'.join(NAMES[p] for p in c['targets'] if TAG_LIMIT[p] == limit)
            raise ValueError(f'话题共 {len(c["tags"])} 个，超过{strict}每条最多 {limit} 个的上限。'
                             '原列表：' + ' '.join('#' + str(t) for t in c['tags'])
                             + f'。请在原列表里选择 {limit} 个以内的共同子集后保存；不会自动截断，也不会按平台分别改写')
        if any(not isinstance(t, str) or not t or re.search(r'[\s#@]', t) for t in c['tags']):
            raise ValueError('话题须逐项填写，不带空格、# 或 @')
        if len(set(c['tags'])) != len(c['tags']):
            raise ValueError('请删除重复话题')
        if template:
            stray = [t for t in c['tags'] if t not in template['tags']]
            if stray:
                raise ValueError('话题「' + '、'.join(stray) + '」不在模板「' + c['template_name']
                                 + '」里，请重新读取模板，或改为手动填写')
        if not isinstance(c['platform_settings'], dict) or not isinstance(c['xhs_settings'], dict):
            raise ValueError('平台设置格式无效')
        # Never retain the current editor's file list, copy or previous task's receipts.
        # 合集属于单篇编辑状态：素材组不在该合集里，沿用会被官方合集核对判为不一致。
        keep = {'fx_params', 'location', 'shooting_location', 'shooting_date', 'original',
                'declaration', 'repost_origin', 'repost_source', 'activities', 'allow_copy', 'mentions', 'visibility'}
        c['xhs_settings'] = {k: v for k, v in c['xhs_settings'].items() if k in keep}
        c['xhs_settings'].pop('album', None)
        if c['fx_mode'] not in ('inherit', 'custom', 'off'):
            raise ValueError('请重新选择托管水印与 Logo 设置')
        if c['fx_mode'] == 'off':
            c['xhs_settings']['fx_params'] = {**imagefx.DEFAULT_PARAMS, 'fx_enabled': False}
        if c['fx_mode'] == 'custom':
            fx = c['xhs_settings'].get('fx_params')
            if not isinstance(fx, dict):
                raise ValueError('请先设置独立水印或 Logo')
            logo, text = fx.get('logo_path', ''), fx.get('watermark_text', '')
            if not isinstance(text, str) or len(text) > 48 or not isinstance(logo, str) or not (text.strip() or logo):
                raise ValueError('请填写 1～48 字的水印文字，选择 Logo，或关闭两项')
            if logo and logo not in {entry['path'] for entry in self.app.logo_library_items()}:
                raise ValueError('任务选用的 Logo 已不在素材库中，请重新选择或上传')
            params = {**imagefx.DEFAULT_PARAMS, **{k: v for k, v in fx.items() if k in imagefx.DEFAULT_PARAMS}}
            for key, lo, hi in [('logo_scale', 2, 100), ('watermark_opacity', 1, 100),
                                ('watermark_scale', 30, 300), ('logo_opacity', 5, 100)]:
                if type(params[key]) is not int or not lo <= params[key] <= hi:
                    raise ValueError('请检查任务的水印、Logo 大小和不透明度')
            if params['logo_position'] not in imagefx.POSITIONS:
                raise ValueError('请重新选择 Logo 位置')
            params.update(fx_enabled=True, watermark_text=text.strip(), watermark_path='', watermark_enabled=bool(text.strip()),
                          logo_enabled=bool(logo), output_mode='merge')
            c['xhs_settings']['fx_params'] = params
        # 可见范围属于计划，不能在改动文案、Logo 或重新打开后悄悄变成公开。
        scopes = set()
        for platform in c['targets']:
            if platform == 'xhs':
                scope = {'公开可见': 'public', '仅自己可见': 'private', '仅互关好友可见': 'friends'}.get(
                    c['xhs_settings'].get('visibility', '公开可见'))
            else:
                settings = c['platform_settings'].get(platform, {})
                if not isinstance(settings, dict):
                    raise ValueError('平台设置格式无效')
                scope = settings.get('visibility', 'public')
            if scope not in ('public', 'private', 'friends'):
                raise ValueError('请核对' + NAMES[platform] + '的可见范围')
            scopes.add(scope)
        if len(scopes) > 1 or ('channels' in c['targets'] and scopes != {'public'}):
            raise ValueError('非公开内容不能同步为公开作品，视频号仅支持公开。请调整平台或可见范围')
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

    def missing(self, profile, c):
        """只读核对托管设置。每个缺口带 fix，告诉界面该提供哪个入口。"""
        items = []
        if c.get('time_mode') == 'windows' and not set(c['windows']).issubset(schedule_windows(self.app, profile)):
            items.append({'key': 'windows', 'fix': 'times', 'message': '账号画像的常用发布时间段已变更，请重新选择时段'})
        if c['purpose']:
            if c['copy_mode'] == 'fixed' and not c['tags']:
                items.append({'key': 'tags', 'fix': 'template',
                              'message': '还没有话题：请选择话题模板并重新读取，或手动填写后保存'})
            if c['template_name'] and not self.template(profile, c['template_name']):
                items.append({'key': 'template', 'fix': 'template',
                              'message': '话题模板「' + c['template_name'] + '」已删除或属于其它账号，请重新读取模板或手动填写话题'})
            if c['album_mode'] != 'none':
                # 只看当前合集方式真正会用到的那几个名称；用不到的残留名称不参与核对。
                need = ['album_general'] if c['album_mode'] == 'general' else ['album_male', 'album_female']
                if c['album_mode'] == 'category' and c['album_fallback'] == 'general':
                    need.append('album_general')
                for key in need:
                    if not c[key]:
                        items.append({'key': key, 'fix': 'album',
                                      'message': '请填写' + ALBUM_LABELS[key] + '的名称（当前合集方式需要它）'})
                # 只核对实际会选合集的小红书：它不在目标里，或已设置跳过，就不要求账号里有这些合集。
                if 'xhs' in c['targets'] and str(c['album_platform'].get('xhs') or '') != 'none':
                    available = self.albums_available(profile)
                    if available['official'] is not None:
                        for key in need:
                            if c[key] and c[key] not in available['all']:
                                items.append({'key': key, 'fix': 'album', 'platform': 'xhs',
                                              'message': '小红书合集「' + c[key] + '」不在账号可用合集里（已同步 '
                                              + str(len(available['official'])) + ' 个，另有手动填写 ' + str(len(available['manual']))
                                              + ' 个）；不会新建合集，也不会悄悄改成不选'})
        for platform in c['targets']:
            try:
                if platform == 'xhs':
                    if not (self.app.account_identity(profile).get('user_id')):
                        raise ValueError('请先连接并确认小红书账号')
                elif not self.distribution.publisher.binding(platform, profile).get('account_id'):
                    raise ValueError('请先连接并确认' + NAMES[platform] + '账号')
            except ValueError as exc:
                items.append({'key': 'account', 'fix': 'account', 'platform': platform, 'message': str(exc)})
        return items

    def _require_ready(self, profile, c):
        items = self.missing(profile, c)
        if items:
            raise ValueError('托管设置还不完整，没有制作：' + '；'.join(i['message'] for i in items))

    def remember_category(self, profile, client, category, *, plan_id=None, version=None):
        """本人在预览里指定了这一位客户的分类：记进计划，下次同一客户直接沿用。"""
        client = str(client or '').strip()[:100]
        if not client:
            raise ValueError('没有可记住的客户名')
        if category not in CATEGORY_LABELS:
            raise ValueError('请选择男生或女生')
        with self.lock:
            # 计划运行中也可以指定：等待指定分类的计划正是靠它继续运行，运行编号等其它设置保持不变。
            plan = self.get(profile, plan_id, version)
            c = plan['config']
            if 'only_preview' in c:
                raise ValueError('请先暂停单组托管，再修改分类并重新预览')
            c['category_map'] = {**c['category_map'], client: category}
            with self.app.db_connection() as db:
                db.execute('BEGIN IMMEDIATE')
                key = self._write_plan(db, profile, plan, c, error=plan['error'])
            return self.status(profile, key)

    @staticmethod
    def _labelled(text):
        male, female = '男生' in text, '女生' in text
        if male == female:
            return ''
        return 'male' if male else 'female'

    @staticmethod
    def _from_metadata_text(c, text):
        text = str(text or '')
        hits = {key for key, markers in ALBUM_MARKERS.items()
                if any(m in text for m in markers) or (c['album_' + key] and c['album_' + key] in text)}
        return next(iter(hits)) if len(hits) == 1 else ''

    @staticmethod
    def _exif_texts(exif, image):
        """EXIF ImageDescription、UserComment（含 UNICODE 写法）和 XMP 里的文字。"""
        texts = []
        for tag in (270, 40092):
            raw = exif.get(tag)
            if isinstance(raw, bytes):
                if tag == 40092 and raw.startswith(b'UNICODE\x00'):
                    raw = raw[8:].decode('utf-16-le', 'ignore')
                else:
                    raw = raw.decode('utf-8', 'ignore')
            texts.append(raw)
        for key in ('xmp', 'XML:com.adobe.xmp'):
            raw = image.info.get(key)
            texts.append(raw.decode('utf-8', 'ignore') if isinstance(raw, bytes) else raw)
        try:
            import defusedxml  # noqa: F401  没有它 Pillow 不解析 XMP，也就不去读
        except ImportError:
            pass
        else:
            try:
                texts.append(json.dumps(image.getxmp(), ensure_ascii=False))
            except (AttributeError, ValueError, TypeError):
                pass
        return [text for text in texts if text]

    def _metadata_category(self, c, group):
        """素材元数据里的明确标注：目录里的发布文案.json（category 或 album），或图片 EXIF/XMP 说明里的合集名。"""
        try:
            for base in (group.get('source_folder'), group.get('folder')):
                sidecar = Path(base) / '发布文案.json' if base else None
                if not sidecar or not sidecar.is_file() or sidecar.stat().st_size > 50000:
                    continue
                data = json.loads(sidecar.read_text('utf-8-sig'))
                if not isinstance(data, dict):
                    continue
                value = str(data.get('category') or '').strip().lower()
                if value in CATEGORY_LABELS:
                    return value
                if value in ('男生', '女生'):
                    return 'male' if value == '男生' else 'female'
                found = self._from_metadata_text(c, data.get('album'))
                if found:
                    return found
            files = group['files'][:12] if group['kind'] == 'image' else []
            for file in files:
                from PIL import Image
                try:
                    with Image.open(file) as image:
                        texts = self._exif_texts(image.getexif(), image)
                except (OSError, ValueError):
                    continue
                for text in texts:
                    found = self._from_metadata_text(c, text)
                    if found:
                        return found
        except (OSError, ValueError, KeyError, TypeError):
            return ''
        return ''

    def _category(self, c, group):
        """男生/女生只来自三处：本人指定过的记忆、文件夹名里的明确标注、素材元数据。都没有就不猜。"""
        client = group.get('client_name') or ''
        remembered = c['category_map'].get(client) or c['category_map'].get(group.get('name') or '')
        if remembered in CATEGORY_LABELS:
            return remembered, 'memory'
        parts = [Path(c['root_path']).name, *Path(group.get('relative_path') or '').parts]
        votes = {found for found in (self._labelled(part) for part in parts) if found}
        if len(votes) == 1:
            return votes.pop(), 'folder'
        found = self._metadata_category(c, group)
        if found:
            return found, 'metadata'
        return None, ''

    def _album(self, c, group):
        """这一组在每个平台要选的合集。话题和合集是两回事：话题在正文里，合集是各平台的归类。

        托管（已选用途）时这里的设置对每个目标平台都生效：不选合集的平台明确写「不选择合集」，
        不沿用编辑页里留下的旧合集；原方式（未选用途）不碰合集。
        """
        targets = group.get('targets') or c['targets']
        if not c['purpose']:
            return {'mode': '', 'category': None, 'source': '', 'names': {}, 'unresolved': False}
        result = {'mode': c['album_mode'], 'category': None, 'source': '', 'unresolved': False}
        if c['album_mode'] == 'none':
            result['names'] = {p: '' for p in targets}
            return result
        if c['album_mode'] == 'general':
            category, source = 'general', 'configured'
        else:
            category, source = self._category(c, group)
            if not category and c['album_fallback'] == 'general':
                category, source = 'general', 'fallback'
        if not category:
            # 没有可靠标记又设置成「等待选择」：什么都不选，等本人在预览里指定；指定之前不能制作。
            return {**result, 'category': None, 'source': source, 'names': {}, 'unresolved': True}
        wanted = {'general': c['album_general'], 'male': c['album_male'], 'female': c['album_female']}.get(category, '')
        result.update(category=category, source=source, names={
            p: '' if str(c['album_platform'].get(p) or '') == 'none' else (str(c['album_platform'].get(p) or '') or wanted)
            for p in targets})
        return result

    @staticmethod
    def _check_overlap(db, profile, config):
        if 'xhs' in config['targets']:
            row = db.execute('SELECT enabled FROM automation_plans WHERE profile_dir=?', (profile,)).fetchone()
            if row and row[0]:
                raise ValueError('请先暂停小红书自动计划，避免与多平台每日计划重叠')

    def _window_minutes(self, c):
        # 画像允许带标签的固定时刻、24:00 边界和跨午夜时段。跨午夜拆成同一北京自然日的两段。
        minutes = {}
        for label in c['windows']:
            parsed = self.app.parse_schedule_window(label)
            start, end = parsed['start'], parsed['end']
            if parsed['kind'] == 'fixed' or start == end:
                values = [start % 1440]
            elif start < end:
                values = range(start, min(1440, end + 1))
            else:
                values = [*range(start, 1440), *range(end + 1)]
            for minute in values:
                minutes.setdefault(minute, label)
        return minutes

    @staticmethod
    def _active_schedule(c):
        # 单组只为实际预览的一个分钟留位，不改变已保存的每日组数或画像时段。
        if 'only_preview' in c:
            return {**c, 'daily_count': 1, 'time_mode': 'fixed', 'times': [c['only_preview']['slot'][11:]]}
        return c

    def _active_others(self, db, profile, plan_id):
        return [(name, self._active_schedule({**json.loads(raw), 'plan_id': key})) for name, key, raw in db.execute(
            """SELECT name,plan_id,config FROM distribution_plans WHERE profile=? AND archived=0 AND plan_id<>?
               AND json_extract(config,'$.enabled')=1""", (profile, plan_id))]

    def _check_times(self, db, profile, plan_id, c):
        active = self._active_others(db, profile, plan_id)
        c = self._active_schedule(c)
        if c['daily_count'] + sum(other['daily_count'] for _, other in active) > ACCOUNT_LIMIT:
            raise ValueError(f'同一账号启用的每日计划合计最多 {ACCOUNT_LIMIT} 组，请先暂停其他计划或减少组数')
        fixed, choices = [], []
        for name, config in [*active, ('本计划', {**c, 'plan_id': plan_id})]:
            if config.get('time_mode') == 'windows':
                choices.extend([(config['plan_id'], self._window_minutes(config))] * config['daily_count'])
            else:
                for t in config['times']:
                    for other_name, other in fixed:
                        if not _space(_minute(t), _minute(other)):
                            raise ValueError(f'北京时间 {t} 与「{other_name}」的 {other} 太近，请错开至少 {SLOT_GAP} 分钟')
                    fixed.append((name, t))
        if _select_minutes(choices, [_minute(t) for _, t in fixed]) is None:
            raise ValueError(f'同一账号内的计划无法错开至少 {SLOT_GAP} 分钟，请扩大时段或调整固定时刻')

    def _day_times(self, profile, c, day, earliest, reserved):
        if c.get('time_mode') != 'windows':
            return c['times']
        with self.app.db_connection() as db:
            db.execute('BEGIN IMMEDIATE')
            key = _draw_key(c)
            date = day.isoformat()
            times = _drawn(db, profile, c, date)
            if times is not None:
                return times
            # 同账号已启用的计划也要有可选的分钟。这里只写当前计划，其他计划的预览和抽取各自独立。
            active = self._active_others(db, profile, key)
            choices = [(key, self._window_minutes(c))] * c['daily_count']
            blocked = {_minute(t[11:]) for t in reserved if t[:10] == date}
            for _, other in active:
                if other.get('time_mode') == 'windows':
                    other_times = _drawn(db, profile, other, date)
                    if other_times is None:
                        choices.extend([(other['plan_id'], self._window_minutes(other))] * other['daily_count'])
                        continue
                else:
                    other_times = other['times']
                blocked.update(_minute(t) for t in other_times)
            if len(choices) > ACCOUNT_LIMIT:
                return []
            cutoff = (earliest.hour * 60 + earliest.minute + int(bool(earliest.second or earliest.microsecond))
                      if day == earliest.date() else 0)
            selected = _select_minutes(choices, list(blocked), earliest=cutoff, draw=True)
            if selected is None:
                return []
            times = [f'{m//60:02d}:{m%60:02d}' for m in sorted(selected[key])]
            db.execute('INSERT INTO distribution_plan_draws VALUES(?,?,?,?,?)',
                       (profile, key, date, _rule(c), json.dumps(times)))
            return times

    def save(self, profile, raw, *, plan_id=None, version=None, name=None):
        with self.lock:
            plan = self.get(profile, plan_id, version)
            previous = plan['config']
            if previous['enabled']:
                raise ValueError('请先暂停每日分发计划再修改')
            c = self._checked_config({**previous, **raw} if plan['plan_id'] else raw, profile=profile)
            c['expected_accounts'], c['account_names'] = self._accounts(profile, c)
            with self.app.db_connection() as db:
                db.execute('BEGIN IMMEDIATE')
                self._check_overlap(db, profile, c)
                key = self._write_plan(db, profile, plan, c, name=name)
                if not plan['plan_id'] and c['time_mode'] == 'windows':
                    db.execute("""UPDATE distribution_plan_draws SET plan_id=?
                                  WHERE profile=? AND plan_id=? AND rule=?""", (key, profile, _draw_key(c), _rule(c)))
            return self.status(profile, key)

    def archive(self, profile, *, plan_id, version):
        plan = self.get(profile, plan_id, version)
        if not plan_id or plan['config']['enabled']:
            raise ValueError('请先选择已暂停的计划再归档')
        with self.app.db_connection() as db:
            db.execute('BEGIN IMMEDIATE')
            self._write_plan(db, profile, plan, plan['config'], archive=True, error=plan['error'])
        return self._status(profile, {**plan, 'archived': True, 'version': plan['version'] + 1})

    def _single_scope(self, profile, plan, c, preview_id):
        if c['mode'] != 'automatic' or not preview_id:
            raise ValueError('请先保存全自动每日计划，再预览这一组')
        with self.app.db_connection() as db:
            record = self._read_preview(db, profile, preview_id, 'open')
        expected = {**c, 'plan_id': plan['plan_id'], 'plan_version': plan['version']}
        if record['config'] != expected or not record.get('ready'):
            raise ValueError('预览与已保存的计划、版本或账号不一致，或仍有缺失项，请重新预览')
        if not record['slot'] or record['slot'] not in self._daily_slots(profile, expected, datetime.now(TZ)):
            raise ValueError('预览时段已错过、被占用或超出本次每日排期，请重新预览，不会改期')
        for platform in record['accounts']:
            publish_guard.ensure_allowed(self.app, profile, platform)
        return {'id': preview_id, 'slot': record['slot'], 'targets': list(record['accounts']),
                'client': record['group']['client_name'] or record['group']['name']}

    def enabled(self, profile, enabled, confirmed=False, *, plan_id=None, version=None, preview_id=None):
        with self.lock, profile_scope(self.distribution.publisher, profile):
            plan = self.get(profile, plan_id, version)
            if not plan['plan_id']:
                raise ValueError('请先保存每日计划')
            stored = plan['config']
            c = stored
            limited = preview_id is not None
            stopping_limited = not enabled and 'only_preview' in stored
            if limited and (not enabled or not plan_id or version is None or confirmed is not True or stored['enabled']):
                raise ValueError('请先暂停并核对已保存的全自动计划，明确确认仅托管预览这一组')
            if enabled:
                if stored['enabled']:
                    return self._status(profile, plan)
                c = self._checked_config(stored, profile=profile)
                if 'douyin' in c['targets'] and c['platform_settings'].get('douyin', {}).get('visibility', 'public') != 'public':
                    raise ValueError('抖音定时会恢复为公开，已阻止启用。请使用「仅执行一组」并留空时间立即执行')
                # 04：模板、合集或账号有缺口时不能启用托管，说明缺什么。
                self._require_ready(profile, c)
                # 全自动模式必须由本人明确确认授权；没有确认标记就不启用，只生成待确认的草稿。
                if c['mode'] == 'automatic' and not confirmed:
                    raise publish_guard.ConsentMissing(publish_guard.CONSENT_MESSAGE)
                c['expected_accounts'], c['account_names'] = self._accounts(profile, stored, check=True)
                if limited:
                    c['only_preview'] = self._single_scope(profile, plan, c, preview_id)
                if c['copy_mode'] == 'ai':
                    settings = self.app.get_copy_settings(profile)
                    mode = settings['styles'][c['copy_style']]['mode']
                    if mode == 'brief' and not settings['brief'].strip():
                        raise ValueError('请先为此文案类型确认精简画像')
                    if mode == 'full' and not self.app.profile_prompt_block(profile) and not any(
                        self.app.db_get_setting(f'distribution_persona:{profile}:{p}', {}).get('brief', '').strip()
                        for p in c['targets']
                    ):
                        raise ValueError('请先保存并确认账号画像，或调整此文案类型的画像引用方式')
                    if not c['use_vision'] and not self.app.copy_model_config(profile, settings).get('api_key'):
                        raise ValueError('AI 文案模型尚未配置，请检查模型设置或改用固定文案')
                for target in c.get('only_preview', c)['targets']:
                    if target != 'xhs':
                        self.distribution.publisher.page(target)
                c['run_id'] = uuid.uuid4().hex
            c['enabled'] = bool(enabled)
            with self.app.db_connection() as db:
                db.execute('BEGIN IMMEDIATE')
                if enabled:
                    self._check_overlap(db, profile, c)
                    self._check_times(db, profile, plan['plan_id'], c)
                # 账号级授权与启停在同一事务内变更。暂停其中一条不能撤销其他已确认的自动计划。
                publish_guard.init(db)
                if limited:
                    # 与启用同一事务。关闭预览、重复确认、另一窗口修改，只有第一位能成功。
                    if db.execute("""UPDATE distribution_previews SET state='hosting' WHERE profile=? AND id=?
                                     AND state='open' AND created_at>=?""",
                                  (profile, preview_id, time.time() - PREVIEW_TTL)).rowcount != 1:
                        raise ValueError('这次预览已失效，请重新预览')
                elif stopping_limited:
                    _end_preview(db, profile, c, 'cancelled')
                elif enabled and c['mode'] == 'automatic':
                    db.execute('INSERT OR IGNORE INTO auto_submit_consent VALUES (?,?)', (profile, time.time()))
                    c['consent_at'] = db.execute('SELECT granted_at FROM auto_submit_consent WHERE profile=?',
                                                (profile,)).fetchone()[0]
                self._write_plan(db, profile, plan, c)
                if not enabled and not stopping_limited and not db.execute("""SELECT 1 FROM distribution_plans WHERE profile=?
                        AND archived=0 AND json_extract(config,'$.enabled')=1
                        AND json_extract(config,'$.only_preview') IS NULL
                        AND json_extract(config,'$.mode')='automatic'""", (profile,)).fetchone():
                    db.execute('DELETE FROM auto_submit_consent WHERE profile=?', (profile,))
            if limited:
                self._drop_preview_files(preview_id)
            return self.status(profile, plan['plan_id'])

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
            raise WaitForUser('素材目录不可用，请连接磁盘，恢复后将按后续时段继续')
        groups, now = [], time.time()
        used = self._used(profile, c['targets'])
        seen = {p: set(used.get(p, ())) for p in c['targets']}
        units = material_catalog.scan(c['root_path'], c['targets'], order=c['order'], keyword=c['keyword'],
                                      keyword_exact=c.get('keyword_exact', False), kind=c['kind'],
                                      purpose=c['purpose'] or None, hosted=True)
        for unit in units:
            # One selected group must have the same set of remaining platforms for *every* file.
            # Otherwise a single previously used image could suppress the rest of the shoot.
            chunks = {}
            if any(now - Path(raw).stat().st_mtime < 60 for raw in unit['files']):
                continue
            for raw in unit['files']:
                path = Path(raw)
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
                                   'keyword': c['keyword'], 'keyword_exact': c.get('keyword_exact', False),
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
            'style': c.get('copy_style', 'professional'),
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
        # 04：合集按这一组的分类决定，各平台分别写进各自的合集字段；原方式（未选用途）保持不动。
        album = self._album(c, group)
        hosted = bool(c['purpose'])
        for platform in group['targets']:
            if platform == 'xhs':
                d = {'visibility': '公开可见', **c['xhs_settings'], **common, 'profile_dir': profile,
                     'images': [] if video else group['files'], 'timezone': 'Asia/Shanghai',
                     'schedule_window': '', 'folder_path': group['folder'], 'folder_name': group['name'],
                     'material_root': c['root_path'], 'material_mode': 'mixed',
                     # 固定文案就是这一份：不套用编辑页的话题模板，避免三平台文案不一致。
                     'local_topic_template': '', 'topic_template': '',
                     'expected_user_id': c['expected_accounts'][platform]}
                if c['copy_mode'] == 'ai':
                    d['style'] = c.get('copy_style', 'professional')
                if hosted:
                    d.pop('album', None)
                if album['names'].get('xhs'):
                    d['album'] = album['names']['xhs']
                    # 托管要求的合集不能悄悄改成「不选合集」：选不中就停下并说明。
                    d['album_required'] = True
                if video:
                    d['video_path'] = group['files'][0]
                    if group.get('cover'):
                        d['cover'] = group['cover']
                    d.pop('allow_copy', None)
                targets[platform] = {'media_type': group['kind'], 'payload': d}
                continue
            settings = copy.deepcopy(c['platform_settings'].get(platform, {}))
            # 只接受本次选片匹配的封面，不复用编辑页上一条视频或回读快照。
            settings.pop('cover', None)
            settings.pop('native_cover', None)
            if isinstance(settings.get('shoot_region'), str):
                settings['shoot_region'] = [x.strip() for x in settings['shoot_region'].split('/') if x.strip()]
            if hosted:
                # 托管的合集设置对每个目标平台生效：没选合集就明确写「不选择合集」，不沿用编辑页里留下的旧合集。
                settings['collection'] = album['names'].get(platform) or '不选择合集'
            if video:
                settings.pop('music', None)
            if platform == 'channels':
                settings.pop('allow_download', None)
                settings.pop('hotspot', None)
                if video:
                    # 短标题含 × 等符号会让视频号“发表”按钮置灰，这里先换成空格再判断长度。
                    short = channels_short_title(content.get('short_title') or title)
                    fits = 6 <= len(short) <= 16
                    if hosted and not fits:
                        # 视频号视频只填短标题：超限就如实说明并停下，不能留着空标题去发布。
                        raise ValueError('视频号短标题须为 6～16 字，「' + (short or title) + '」不符合，请缩短固定标题或客户名')
                    settings['short_title'] = short if fits else ''
            d = {'declaration': DECLARATIONS[platform][0], 'visibility': 'public', **settings, **common,
                 'platform': platform, 'media_type': group['kind'], 'files': group['files']}
            if group['kind'] == 'video' and group.get('cover'):
                d['cover'] = group['cover']
            # 同一份素材先经小红书压缩，抖音/视频号拿到的是压缩成品，大小在入队时复核。
            targets[platform] = validate(d, defer_size='xhs' in group['targets'] and group['kind'] == 'image')
        return targets

    def _require_running(self, profile, c):
        current = self.get(profile, c['plan_id'], c['plan_version'])['config']
        if not c.get('run_id') or not current['enabled'] or current.get('run_id') != c.get('run_id'):
            raise ValueError('计划已暂停或发生变化，请重新保存并启用')

    def _group_missing(self, profile, c, group, slot, *, album=None, content=None, immediate=False):
        """这一组素材此刻还缺什么：时段、分类、文案、视频号短标题。预览和每个制作入口用的都是这一份判断。"""
        items = []
        if group.get('cover_conflict'):
            items.append({'key': 'cover', 'fix': 'root', 'message': group['cover_conflict']})
        if not slot and not immediate:
            items.append({'key': 'slot', 'fix': 'times',
                          'message': '没有可用的发布时段：请先在分发记录里取消不用的任务或调整排期；不会改为立即发布'})
        album = album or self._album(c, group)
        if album['unresolved']:
            items.append({'key': 'category', 'fix': 'category',
                          'message': '没有找到可靠的男生/女生标记：请为「' + (group['client_name'] or group['name'])
                          + '」指定分类（下次记住），或把「没有可靠标记时」改为使用通用合集'})
        if content is None:
            return items
        try:
            self._targets(profile, c, group, content, slot or '')
        except ValueError as exc:
            items.append({'key': 'copy', 'fix': 'copy', 'message': str(exc)})
        return items

    def _final_check(self, record, group, targets, frozen, render, bindings):
        """最终核对：最终入队的数据（账号、标题、正文、话题、合集、发布时间、客户与素材组）和实际使用的文件
        （素材原件、成品、封面）逐项对照预览当时的事实。任何一项不同都拒绝，由分发服务清理暂存，不写入、不唤醒。"""
        diffs = []
        accounts = {p: str((bindings.get(p) or {}).get('account_id') or '') for p in targets}
        if accounts != record['accounts']:
            changed = sorted(set(accounts) | set(record['accounts']))
            diffs.append('账号与预览不同（' + '、'.join(NAMES.get(p, p) for p in changed if accounts.get(p) != record['accounts'].get(p)) + '）')
        for key, label in (('name', '素材组'), ('client_name', '客户名'), ('relative_path', '素材目录')):
            if group[key] != record['group'][key]:
                diffs.append(label + '由「' + record['group'][key] + '」变为「' + group[key] + '」')
        if group['fingerprint'] != record['fingerprint']:
            diffs.append('素材已变化（文件内容或数量）')
        original = record['group']
        if ('source_folder' in original and
                (group['source_folder'] != original['source_folder'] or
                 [Path(f).name for f in group['files']] != original['files'])):
            diffs.append('素材原件路径或顺序与预览不同')
        expected = record.get('platforms') or {}
        for platform, raw in targets.items():
            d = raw['payload'] if platform == 'xhs' else raw
            was = expected.get(platform)
            if not was:
                continue
            actual = {
                'title': d.get('title', '') if was['title_filled'] else '',
                'short_title': d.get('short_title', '') if not was['title_filled'] else '',
                'content': d.get('content', ''), 'tags': list(d.get('tags') or []),
                'album': ((d.get('album') or '') if platform == 'xhs'
                          else ('' if d.get('collection') in ('', None, '不选择合集') else d.get('collection'))),
                'schedule_time': d.get('schedule_time', ''),
                'visibility': d.get('visibility', ''),
            }
            for field, label in (('title', '标题'), ('short_title', '短标题'), ('content', '正文'), ('tags', '话题'),
                                 ('album', '合集'), ('schedule_time', '发布时间')):
                if actual[field] != was.get(field):
                    diffs.append(NAMES.get(platform, platform) + label + '与预览不同')
            if 'visibility' in was and actual['visibility'] != was['visibility']:
                diffs.append(NAMES[platform] + '可见范围与预览不同')
        # 实际使用的文件：成品按暂存后的成品重新计算摘要，封面按原件现在的内容核对。
        if record.get('render_digest'):
            digest = (render or {}).get('digest') or ''
            if digest != record['render_digest']:
                diffs.append('成品已变化（最终成品与预览不同）')
        else:
            names = [i['name'] for i in record['outputs']]
            if names and sorted(Path(f).name for f in frozen.values()) != sorted(names):
                diffs.append('成品已变化（最终成品与预览不同）')
        # 封面无条件核对：先比有无和路径，再比内容。预览时没有封面、现在多出封面同样拒绝，
        # 不能让确认、仅填写、提交用上预览里没有的封面。
        before, now = record.get('cover_path') or '', group.get('cover') or ''
        if not before and now:
            diffs.append('封面由无变为有（' + now + '）')
        elif before and not now:
            diffs.append('封面由有变为无（' + before + '）')
        elif before and before != now:
            diffs.append('封面文件已更换（' + before + ' → ' + now + '）')
        elif now and media_ledger.hashes([now])[0] != record['cover']:
            diffs.append('封面已更换')
        if record.get('video_path'):
            video = frozen.get(record['video_path'])
            cover = frozen.get(before, '')
            for platform, raw in targets.items():
                d = raw['payload'] if platform == 'xhs' else raw
                files = [d.get('video_path')] if platform == 'xhs' else d.get('files')
                if not video or files != [video] or (d.get('cover') or '') != cover:
                    diffs.append(NAMES[platform] + '成片或封面与预览不同')
            if before and (not cover or media_ledger.hashes([cover])[0] != record['cover']):
                diffs.append('最终封面内容与预览不同')
        return diffs

    def _clear_waiting(self, profile, c):
        if not c.get('plan_id'):
            return
        with self.app.db_connection() as db:
            db.execute("""UPDATE distribution_plans SET config=json_remove(config,'$.waiting'),error='',updated_at=?
                          WHERE profile=? AND plan_id=? AND version=? AND archived=0""",
                       (time.time(), profile, c['plan_id'], c['plan_version']))

    def _create(self, profile, c, group, slot, *, automatic=False, daily=False, manual_batch=False, prepare_only=False, immediate=False,
               verify=None):
        self._accounts(profile, c, check=True)
        if not immediate:
            # 计划里的每一次制作都必须带着有效的定时时刻：没有时段就停下，绝不改成立即发布。
            slot = slot or (self._slots(profile, c, datetime.now(TZ), HORIZON) or [''])[0]
            if not slot:
                raise WaitForUser('未来 14 天没有空余时段，请调整排期或在分发记录里取消不用的任务；不会改为立即发布')
        album = self._album(c, group)
        # 文案只在这里生成一次，缺口判断和最终任务共用同一份；分类还没确定时不白跑一次 AI 文案。
        content = None if album['unresolved'] else self._copy(profile, c, group)
        items = self._group_missing(profile, c, group, slot, album=album, content=content, immediate=immediate)
        if items:
            # 分类、时段这类缺口等本人处理即可补齐：不制作、不占用，也不停用计划。
            raise (WaitForUser if all(i['key'] in ('category', 'slot') for i in items) else ValueError)(
                '这一组还不能制作，没有占用素材和时段：' + '；'.join(i['message'] for i in items))
        targets = self._targets(profile, c, group, content, slot)
        self._accounts(profile, c, check=True)
        # Slots are reserved by the same transaction that creates the task.
        # A cancelled slot can subsequently receive a new, distinct confirmation.
        source = 'daily' if daily else 'manual-batch' if manual_batch else 'preview'
        request = {
            'profile_dir': profile, 'targets': targets, 'request_id': f'{source}:{uuid.uuid4().hex}',
            'expected_accounts': c['expected_accounts'], 'source_key': group['fingerprint'],
            'paused': not automatic,
            # 分发服务再核对一次：每个平台都必须是带时刻的定时发布，缺时刻就拒绝。
            'scheduled_only': not immediate,
            'source_info': {'name': group['name'], 'folder': group['folder'], 'kind': group['kind'],
                            # 05：这一组素材真正所在的叶目录。已发布标记加在它上面，客户目录这类混合文件夹不改名。
                            'source_folder': group.get('source_folder') or group['folder'],
                            'files': group['files'], 'hashes': group['hashes'], 'cover': group.get('cover', ''),
                            'relative_path': group['relative_path'], 'client_name': group['client_name']},
        }
        if prepare_only:
            # 仅填写：上传、填写并核对官方页面后停下，不点发布。
            request['prepare_only'] = True
        if 'xhs' in targets:
            request['sync_from'] = 'xhs'
        # 计划里沿用或重选过的图片参数：小红书不在目标里时也按同一份参数加工。
        if isinstance(c['xhs_settings'].get('fx_params'), dict):request['fx_params'] = c['xhs_settings']['fx_params']
        request['fx_mode'] = c.get('fx_mode', 'inherit')
        if c.get('plan_id'):
            request.update(plan_id=c['plan_id'], plan_version=c['plan_version'])
        if daily:
            self._require_running(profile, c)
            request.update(plan_run_id=c['run_id'], plan_day=c['plan_day'])
        # 从预览来的任务：在事务写入和唤醒队列之前，用最终任务和暂存文件逐项核对预览。
        def check(targets, frozen, render, bindings):
            diffs = self._final_check(verify, group, targets, frozen, render, bindings)
            if diffs:
                raise ValueError('最终制作与预览不一致，已取消，没有占用素材和时段，请重新预览：' + '；'.join(diffs))
        reservation = {**group, 'slot': slot}
        if daily:
            reservation['hosted_root'] = c['root_path']
        if daily and 'only_preview' in c:
            reservation['preview_id'] = c['only_preview']['id']
        result = self.distribution.create(request, reservation=reservation, final_check=check if verify else None)
        self._clear_waiting(profile, c)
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

    def build(self, profile, slot=None, automatic=False, *, plan_id=None, version=None, run_id=None, plan_day=None):
        with profile_scope(self.distribution.publisher, profile):
            plan = self.get(profile, plan_id, version)
            c = plan['config']
            c.update(plan_id=plan['plan_id'], plan_version=plan['version'])
            if 'only_preview' in c and (not run_id or c['only_preview'].get('batch_id')):
                raise ValueError('单组托管仅允许后台按预览制作一次')
            if run_id is None and c['enabled'] and not automatic:
                raise ValueError('请先暂停每日计划，再手动制作')
            if run_id is not None:
                c['plan_day'] = plan_day or datetime.now(TZ).date().isoformat()
                if c.get('run_id') != run_id or not c['enabled']:
                    raise ValueError('计划已暂停或发生变化')
                # 授权被撤销（例如平台要求验证后）时，计划照常制作，但停在待确认，不自动提交。
                with self.app.db_connection() as db:
                    automatic = c['mode'] == 'automatic' and automatic_allowed(db, profile, c)
            self._require_ready(profile, c)
            record = None
            if 'only_preview' in c:
                scope = c['only_preview']
                if not automatic or not slot or scope['slot'] != slot:
                    raise ValueError('单组托管授权已撤销或排期已变化')
                with self.app.db_connection() as db:
                    record = self._read_preview(db, profile, scope['id'], 'hosting')
                expected = {**self._checked_config(c, profile), 'plan_id': c['plan_id'],
                            'plan_version': plan['version'] - 1}
                expected['expected_accounts'], expected['account_names'] = self._accounts(profile, c, check=True)
                if record['config'] != expected or record['slot'] != slot:
                    raise ValueError('计划、账号或排期与预览不一致')
                for platform in record['accounts']:
                    publish_guard.ensure_allowed(self.app, profile, platform)
                # 使用独立暂存目录，两个后台并发核对时不能相互覆盖预览成品。
                temp_id = uuid.uuid4().hex
                try:
                    self._verify_preview(profile, c, temp_id, record)
                finally:
                    self._drop_preview_files(temp_id)
            groups = self.scan(profile, c, limit=1)
            if not groups:
                raise NoMaterials('暂无未使用且已保存完成的素材组。零字节、传输临时文件或未写完的封面会让整组等待，保存完成 1 分钟后重查。')
            return self._create(profile, c, groups[0], slot, automatic=automatic, daily=run_id is not None, verify=record)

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
                if day < (now + LEAD).date():
                    continue
                if day > (now + horizon).date():
                    break
                for hhmm in self._day_times(profile, c, day, now + LEAD, reserved):
                    when = datetime.fromisoformat(f'{day}T{hhmm}').replace(tzinfo=TZ)
                    if now + LEAD <= when <= now + horizon:
                        dates.append(when)
                if c.get('time_mode') == 'windows' and any(t.strftime('%Y-%m-%d %H:%M') not in reserved for t in dates):
                    break
        counts = {}
        counted = reserved
        # A draft has plan_id='' until first save. Count it like a separate plan,
        # keeping all occupied minutes blocked. Manual batches have no plan_id.
        if 'plan_id' in c:
            with self.app.db_connection() as db:
                others = {r[0] for r in db.execute("""SELECT s.slot FROM distribution_slots s
                    JOIN distribution_batches b ON b.id=s.batch_id WHERE s.profile=? AND b.plan_id<>'' AND b.plan_id<>?""",
                                                   (profile, c['plan_id']))}
            counted = reserved - others
        for slot in counted:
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

    def build_once(self, profile, slot=None, *, plan_id=None, version=None):
        """Run exactly one group with the saved rules, without enabling the daily plan.

        The plan keeps its paused/enabled flag. One content group becomes one
        batch with one valid slot; a second click, a second window or a service
        restart cannot produce another group for the same request.
        """
        with profile_scope(self.distribution.publisher, profile):
            plan = self.get(profile, plan_id, version)
            stored = plan['config']
            if stored['enabled']:
                raise ValueError('请先暂停每日计划，再执行单次一组')
            token = self.app.db_get_setting(f'one_run:{profile}', {}) or {}
            previous = token.get('batch_id') if isinstance(token, dict) else None
            if previous:
                item = self.distribution.snapshot(batch_id=previous)['batches']
                if item and item[0]['profile'] == profile and item[0]['state'] in ('queued', 'running', 'preparing'):
                    raise ValueError('上一组单次运行仍在处理，请先在分发记录里核对或取消')
            c = self._checked_config(stored, profile=profile)
            c.update(plan_id=plan['plan_id'], plan_version=plan['version'])
            self._require_ready(profile, c)
            c['expected_accounts'], c['account_names'] = self._accounts(profile, c)
            chosen = None
            if slot:
                chosen = self._slots(profile, c, datetime.now(TZ), HORIZON, [slot])
                if not chosen:
                    raise ValueError('指定的北京时间不可用，请更换或留空立即执行')
                slot = chosen[0]
            groups = self.scan(profile, c, limit=1)
            if not groups:
                raise NoMaterials('暂无未使用且已保存完成的素材组。零字节、传输临时文件或未写完的封面会让整组等待，保存完成 1 分钟后重查。')
            self.app.db_set_setting(f'one_run:{profile}', {'batch_id': '', 'started_at': time.time()})
            # 运行方式仍然是用户保存的规则：草稿模式只生成待确认，不自动提交。
            # 只有这里的「留空立即执行」是本人明确选择的立即发布；其余入口一律使用有效的定时时刻。
            result = self._create(profile, c, groups[0], slot,
                                  automatic=c['mode'] == 'automatic' and publish_guard.auto_submit_allowed(self.app, profile),
                                  immediate=not slot)
            batch = result['batches'][0]['id']
            self.app.db_set_setting(f'one_run:{profile}', {'batch_id': batch, 'slot': slot or '', 'started_at': time.time()})
            return result

    def build_many(self, profile, config, count=15, *, now=None):
        """Freeze only paused drafts. Never enable, update or resume the saved plan."""
        count = int(count)
        if count < 1 or count > 15:
            raise ValueError('每次可制作 1～15 条预览')
        c = self._checked_config(config, profile=profile)
        self._require_ready(profile, c)
        c['expected_accounts'], c['account_names'] = self._accounts(profile, c)
        explicit = config.get('batch_times')
        if explicit and (not isinstance(explicit, list) or len(explicit) != count):
            raise ValueError('请为每条预览指定一个北京时间，或留空自动排期')
        slots = self._slots(profile, c, now or datetime.now(TZ), HORIZON, explicit)
        if not slots:
            raise ValueError('未来 14 天没有空余时段，请调整排期或每天组数')
        groups = self.scan(profile, c, limit=min(count, len(slots)))
        if not groups:
            raise NoMaterials('没有符合条件的未使用素材。请检查同组零字节文件、传输临时文件和成片封面，保存完成 1 分钟后再试')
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

    # ---- 04 预览下一组：只读选材，在临时目录里真实加工一遍；不建批次、不占用、不排期、不改名、不发布 ----
    def _preview_root(self):
        return self.app.APP_ROOT / 'data' / 'distribution-preview'

    def _drop_preview_files(self, preview_id):
        """只回收这次预览自己的临时目录：必须就在预览根目录下、名字等于预览编号，否则什么都不动。"""
        if not re.fullmatch(r'[0-9a-f]{32}', str(preview_id or '')):
            return
        root = self._preview_root()
        target = root / preview_id
        if target.is_symlink() or not target.is_dir():
            return
        if target.resolve().parent != root.resolve() or target.name != preview_id:
            return
        shutil.rmtree(target, ignore_errors=True)

    def _expire_previews(self, profile):
        with self.app.db_connection() as db:
            rows = db.execute("SELECT id,created_at FROM distribution_previews WHERE profile=? AND state='open'",
                              (profile,)).fetchall()
        for preview_id, created_at in rows:
            if time.time() - float(created_at) > PREVIEW_TTL:
                self.cancel_preview(profile, preview_id, state='expired')

    def cancel_preview(self, profile, preview_id, state='cancelled', *, plan_id=None, version=None):
        """关闭预览：删掉这次预览加工出来的临时文件。素材、排期和批次本来就没有被动过。"""
        if state not in ('cancelled', 'consumed', 'expired'):
            raise ValueError('预览状态无效')
        with self.app.db_connection() as db:
            if plan_id is not None:
                row = db.execute('SELECT payload FROM distribution_previews WHERE id=? AND profile=?',
                                 (preview_id, profile)).fetchone()
                if not row or json.loads(row[0])['config'].get('plan_id', '') != plan_id:
                    raise ValueError('预览不属于当前计划，请刷新')
            changed = db.execute("UPDATE distribution_previews SET state=? WHERE id=? AND profile=? AND state='open'",
                                 (state, preview_id, profile)).rowcount
            if not changed and db.execute("""SELECT 1 FROM distribution_previews WHERE id=? AND profile=?
                                             AND state IN ('hosting','queued')""", (preview_id, profile)).fetchone():
                raise ValueError('这一组已交给后台，请使用「暂停计划」停止未提交步骤')
        if changed:
            self._drop_preview_files(preview_id)
        return {'id': preview_id, 'state': state}

    def _preview_group(self, profile, c, preview_id):
        """按规则选出下一组并实际加工一遍（写入 preview_id 的临时目录），返回这一组的预览内容。"""
        missing = []
        names = c.get('account_names') or {p: '' for p in c['targets']}
        result = {'id': preview_id, 'empty': False, 'profile': profile, 'purpose': c['purpose'],
                  'purpose_name': PURPOSES.get(c['purpose'], ''), 'missing': missing, 'ready': False,
                  'platforms': {}, 'platform_names': [], 'images': [], 'same_source': False}
        groups = self.scan(profile, c, limit=1)
        if not groups:
            return {**result, 'empty': True, 'message': '暂无未使用且已保存完成的素材组。零字节、传输临时文件或未写完的封面会让整组等待，保存完成 1 分钟后重查。'}
        group = groups[0]
        slots = self._slots(profile, c, datetime.now(TZ), HORIZON)
        slot = slots[0] if slots else ''
        content = self._copy(profile, c, group)
        album = self._album(c, group)
        # 这一组的缺口（时段、分类、文案、视频号短标题）与制作入口用的是同一份判断。
        missing.extend(self._group_missing(profile, c, group, slot, album=album, content=content))
        targets, errors = None, {}
        try:
            targets = self._targets(profile, c, group, content, slot)
        except ValueError:
            # 逐平台再试一次：能填的平台照常展示，填不了的平台写明原因，不留下空标题。
            targets = {}
            for single in group['targets']:
                try:
                    targets.update(self._targets(profile, c, {**group, 'targets': [single]}, content, slot))
                except ValueError as exc:
                    errors[single] = str(exc)
        video = group['kind'] == 'video'
        platforms = {}
        for platform in group['targets']:
            if platform not in targets:
                titled = not (platform == 'channels' and video)
                platforms[platform] = {'account': names.get(platform) or '未连接', 'account_id': c['expected_accounts'].get(platform, ''),
                                       'title': content['title'] if titled else '', 'title_filled': titled, 'content': content['content'],
                                       'tags': list(c['tags']), 'album': album['names'].get(platform, ''), 'schedule_time': slot,
                                       'short_title': '', 'note': errors[platform], 'files': [Path(f).name for f in group['files']], 'error': True}
        for platform, raw in targets.items():
            d = raw['payload'] if platform == 'xhs' else raw
            files = ([Path(p).name for p in (d.get('images') if platform == 'xhs' else d.get('files') or [])]
                     if not video else [Path(group['files'][0]).name])
            titled = not (platform == 'channels' and video)
            platforms[platform] = {
                'account': names.get(platform) or '未连接', 'account_id': c['expected_accounts'].get(platform, ''),
                'title': d.get('title', '') if titled else '', 'title_filled': titled,
                'content': d.get('content', ''), 'tags': list(d.get('tags') or []),
                'album': ((d.get('album') or '') if platform == 'xhs' else
                          ('' if d.get('collection') in ('', None, '不选择合集') else d.get('collection'))),
                'schedule_time': d.get('schedule_time', ''), 'visibility': d.get('visibility', ''),
                'short_title': d.get('short_title', '') if not titled else '',
                'note': FIELD_NOTES.get((platform, group['kind']), ''), 'files': files}
        # 同源核对：正文、话题、成品和顺序逐项相同；标题在填写标题的平台之间逐字相同，
        # 视频号视频只填由同一标题得到的短标题，且短标题必须有效。
        shared = {(p['content'], tuple(p['tags']), tuple(p['files'])) for p in platforms.values()}
        titles = {p['title'] for p in platforms.values() if p['title_filled']}
        # 只选视频号成片时没有平台填写完整标题：唯一有效的短标题同样可以通过。
        same = (not errors and bool(platforms) and len(shared) == 1 and len(titles) <= 1 and all(
            p['short_title'] for p in platforms.values() if not p['title_filled']))
        result['same_source'] = same
        result['platform_names'] = [NAMES[p] for p in platforms]
        if not errors and not same:
            missing.append({'key': 'source', 'fix': '', 'message': '所选平台的文案、话题或图片不一致，已阻止制作'})
        images, render_notes, render_digest = [], {}, ''
        if video and c.get('fx_mode') == 'custom':
            try:
                source = Path(group['files'][0])
                render = imagefx.render_video(source, c['xhs_settings']['fx_params'], self._preview_root() / preview_id,
                                              media_ledger.hashes([source])[0])
                render_digest = render['digest']
                render_notes = {'mode': 'video', 'params': render['params']}
                for item in platforms.values():
                    item['files'] = [render['outputs'][0]['name']]
            except (ValueError, OSError) as exc:
                missing.append({'key': 'render', 'fix': 'logo', 'message': str(exc)})
                result['same_source'] = False
        if (not video and not targets and 'douyin' in errors and
                c['platform_settings'].get('douyin', {}).get('visibility', 'public') != 'public'):
            # 非公开抖音不能定时。仅为预览图像核对即时表单，保留上面的定时错误和 missing，
            # 不能据此确认、上传、启用计划或改动排期。实际即时执行须由本人另行确认。
            try:
                targets = self._targets(profile, c, {**group, 'targets': ['douyin']}, content, '')
            except ValueError:
                pass
        if targets and not video:
            hashes = dict(zip(group['files'], media_ledger.hashes(group['files'])))
            request = {'fx_mode': c.get('fx_mode', 'inherit'), 'fx_params': c['xhs_settings'].get('fx_params')}
            try:
                render, _ = self.distribution._render_images(request, targets, profile, self._preview_root() / preview_id, {}, hashes)
                render = self.distribution._finish_render(render, targets,
                                                         [p for p in targets if targets[p].get('media_type') == 'image'])
            except (ValueError, OSError) as exc:
                render = None
                missing.append({'key': 'render', 'fix': 'logo', 'message': str(exc)})
            if render:
                files = self.distribution._target_images(targets, 'xhs' if 'xhs' in targets else next(iter(targets)))
                images = [{'path': path, 'name': out['name'], 'role': out['role'], 'sha256': out['sha256'],
                           'source': ([o['name'] for o in render['originals'][:4]] if out['role'] == 'collage'
                                      else render['originals'][out['source']]['name'])}
                          for path, out in zip(files, render['outputs'])]
                render_digest = render['digest']
                render_notes = {'collage': render['collage'], 'mode': render['mode'], 'params': render['params']}
                # 每个平台发出的都是这一份成品和这个顺序。
                for item in platforms.values():
                    item['files'] = [out['name'] for out in render['outputs']]
        cover = group.get('cover') or ''
        result.update({
            'slot': slot, 'tags': list(c['tags']), 'fingerprint': group['fingerprint'],
            'copy': {'title': content['title'], 'content': content['content']},
            'template': {'name': c['template_name'], 'source': 'account' if c['template_name'] else 'manual',
                         'title': c['fixed_title'], 'content': c['fixed_content']},
            'group': {'name': group['name'], 'client_name': group['client_name'], 'relative_path': group['relative_path'],
                      'source_folder': group['source_folder'],
                      'folder': group['folder'], 'kind': group['kind'], 'files': [Path(f).name for f in group['files']]},
            'images': images, 'order': [Path(f).name for f in group['files']],
            'cover': cover, 'cover_sha256': (media_ledger.hashes([cover])[0] if cover else ''),
            'video': group['files'][0] if video else '',
            'render': render_notes, 'render_digest': render_digest, 'platforms': platforms,
            'accounts': names,
            'album': {'mode': c['album_mode'], 'category': album['category'], 'source': album['source'],
                      'names': album['names'], 'field': {p: ALBUM_FIELD[p] for p in c['targets']}},
            'effects': c['xhs_settings'].get('fx_params') or {},
        })
        result['ready'] = not missing
        return result

    @staticmethod
    def _preview_record(result, c):
        """预览当时的事实：账号、素材与客户、文案与话题、合集、成品、封面、时段。确认前逐项对照。"""
        return {'config': c, 'fingerprint': result['fingerprint'], 'ready': result['ready'],
                'group': result['group'],
                'copy': result['copy'], 'tags': result['tags'],
                'album': {'category': result['album']['category'], 'source': result['album']['source'], 'names': result['album']['names']},
                'accounts': {p: v['account_id'] for p, v in result['platforms'].items()},
                'names': {p: v['account'] for p, v in result['platforms'].items()},
                'slot': result['slot'], 'cover': result['cover_sha256'], 'cover_path': result['cover'],
                'video_path': result['video'], 'rendered_video': bool(result['video'] and c.get('fx_mode') == 'custom'),
                'render_digest': result['render_digest'],
                'platforms': {p: {'title': v['title'] if v['title_filled'] else '', 'title_filled': v['title_filled'],
                                 'short_title': v['short_title'], 'content': v['content'], 'tags': list(v['tags']),
                                 'album': v['album'], 'schedule_time': v['schedule_time'], 'visibility': v.get('visibility', '')}
                              for p, v in result['platforms'].items()},
                'outputs': [{'name': i['name'], 'sha256': i['sha256']} for i in result['images']]}

    @staticmethod
    def _preview_changes(record, fresh):
        """预览之后会影响成品的变化，一项一条说清楚。"""
        changes = []
        for platform in sorted(set(record['accounts']) | set(fresh['platforms'])):
            before = record['accounts'].get(platform)
            after = fresh['platforms'].get(platform, {}).get('account_id')
            if before != after:
                before_name = (record['names'].get(platform) or '未连接') + (f' {before}' if before else '')
                after_info = fresh['platforms'].get(platform, {})
                changes.append(NAMES.get(platform, platform) + '账号已变化（' + before_name + ' → '
                                + (after_info.get('account') or '未连接') + (f" {after}" if after else '') + '）')
        if record['fingerprint'] != fresh['fingerprint']:
            changes.append('素材已变化（文件内容或数量）')
        if any(record['group'][key] != fresh['group'][key] for key in ('source_folder', 'files') if key in record['group']):
            changes.append('原件路径或顺序已变化')
        for key, label in (('client_name', '客户名'), ('name', '素材组'), ('relative_path', '素材目录')):
            if record['group'][key] != fresh['group'][key]:
                changes.append(label + '由「' + record['group'][key] + '」变为「' + fresh['group'][key] + '」')
        if record['copy'] != fresh['copy']:
            changes.append('标题或正文已变化')
        if record['tags'] != fresh['tags']:
            changes.append('话题已变化')
        if record['album'] != {'category': fresh['album']['category'], 'source': fresh['album']['source'], 'names': fresh['album']['names']}:
            changes.append('合集由「' + '、'.join(dict.fromkeys(v for v in record['album']['names'].values() if v)) + '」变为「'
                           + '、'.join(dict.fromkeys(v for v in fresh['album']['names'].values() if v)) + '」')
        if record['outputs'] != [{'name': i['name'], 'sha256': i['sha256']} for i in fresh['images']]:
            changes.append('成品已变化（预览 ' + str(len(record['outputs'])) + ' 张，现在 ' + str(len(fresh['images'])) + ' 张）')
        if record.get('rendered_video') and record['render_digest'] != fresh['render_digest']:
            changes.append('成片水印、Logo 或成品内容已变化')
        if record['cover'] != fresh['cover_sha256'] or record.get('cover_path', '') != fresh['cover']:
            changes.append('封面已更换')
        if record['slot'] != fresh['slot']:
            changes.append('发布时段由「' + record['slot'] + '」变为「' + fresh['slot'] + '」')
        return changes

    def preview(self, profile, config=None, *, plan_id=None, version=None):
        """预览下一组：按当前规则选材并真实加工，返回实际会发出的图序、大图、封面、文案、话题、合集、账号和时刻。

        整个过程只读素材，只往预览临时目录写成品；不建批次、不登记占用、不占排期、不改名、不发布。
        预览只在本机完成：AI 文案和识图不在这里调用。账号、模板或合集有缺口时照样返回，并列在 missing 里。
        """
        with self.lock, profile_scope(self.distribution.publisher, profile):
            plan = self.get(profile, plan_id, version)
            raw = {**plan['config'], **(config or {})} if plan['plan_id'] else (config or {})
            c = self._checked_config(raw, profile=profile)
            c.update(plan_id=plan['plan_id'], plan_version=plan['version'])
            self._expire_previews(profile)
            if c['copy_mode'] == 'ai' or c['use_vision']:
                return {'id': '', 'empty': True, 'local_only': True, 'ready': False, 'missing': [], 'platforms': {},
                        'images': [], 'message': '预览只在本机完成，不上传也不调用 AI。当前文案来源是 AI 生成（或开启了识图），'
                        '请改为「固定文案」或「读取发布文案.json」后再预览；AI 文案仍在原有的创作入口生成。'}
            missing = self.missing(profile, c)
            accounts, names = {}, {}
            for platform in c['targets']:
                try:
                    ids, labels = self._accounts(profile, {**c, 'targets': [platform]})
                    accounts[platform], names[platform] = ids[platform], labels[platform]
                except ValueError:
                    accounts[platform], names[platform] = '', ''
            c['expected_accounts'], c['account_names'] = accounts, names
            preview_id = uuid.uuid4().hex
            result = self._preview_group(profile, c, preview_id)
            if result['empty']:
                return {**result, 'id': ''}
            result['missing'] = missing + result['missing']
            result['ready'] = not result['missing']
            with self.app.db_connection() as db:
                db.execute('INSERT INTO distribution_previews VALUES (?,?,?,?,?)',
                           (preview_id, profile, time.time(), 'open',
                            json.dumps(self._preview_record(result, c), ensure_ascii=False)))
            return result

    @staticmethod
    def _read_preview(db, profile, preview_id, state):
        row = db.execute('SELECT created_at,payload FROM distribution_previews WHERE id=? AND profile=? AND state=?',
                         (str(preview_id or ''), profile, state)).fetchone()
        if not row or time.time() - float(row[0]) > PREVIEW_TTL:
            raise ValueError('这次预览已失效，请重新预览')
        record = json.loads(row[1])
        record['config'].setdefault('fx_mode', 'inherit')
        record['config'].setdefault('keyword_exact', False)
        record['config'].setdefault('copy_style', DEFAULT['copy_style'])
        return record

    def _verify_preview(self, profile, c, preview_id, record):
        fresh = self._preview_group(profile, c, preview_id)
        if fresh['empty']:
            raise ValueError('预览的这一组素材已不可用，请重新预览；没有制作任务')
        changes = self._preview_changes(record, fresh)
        if record['config'].get('plan_version') != c['plan_version'] - int('only_preview' in c):
            changes.append('计划版本已变化')
        if changes:
            raise ValueError('预览之后发生了变化，请重新预览再确认；没有制作任务：' + '；'.join(changes))
        if fresh['missing']:
            raise WaitForUser('这一组还不能制作，没有占用素材和时段：' + '；'.join(i['message'] for i in fresh['missing']))
        return fresh

    def confirm_preview(self, profile, preview_id, action, confirmed=False, *, plan_id=None, version=None):
        """预览之后的三个动作，含义各不相同：
        confirm 确认：占用这一组和时段，冻结为待确认任务，不上传；
        fill 仅填写：上传、填写并核对官方页面后停下，不点发布；
        submit 提交：上传、填写并提交官方定时发布（必须本人确认）。

        入队和占用之前，先把账号、素材、客户、文案、话题、分类、合集、成品、封面和时段与预览当时逐项对照，
        任何一项变化都停下并要求重新预览；这一组仍有缺口（例如等待指定分类）时同样不制作、不占用。
        """
        if action not in ('confirm', 'fill', 'submit'):
            raise ValueError('预览之后的操作无效')
        if action == 'submit' and confirmed is not True:
            raise ValueError('请先确认提交这一组：会上传并提交官方定时发布')
        with self.lock, profile_scope(self.distribution.publisher, profile):
            with self.app.db_connection() as db:
                record = self._read_preview(db, profile, preview_id, 'open')
            original_id = record['config'].get('plan_id')
            if original_id is None or (plan_id is not None and original_id != plan_id):
                raise ValueError('预览不属于当前计划，请重新预览')
            plan = self.get(profile, original_id, version)
            if plan['config']['enabled']:
                raise ValueError('每日计划运行中，由计划到点自动处理；请先暂停计划，再手动处理这一组')
            # 分类记忆以现在生效的为准：预览之后本人重新指定过分类，旧预览就不能再用。
            c = self._checked_config({**record['config'], 'category_map': plan['config']['category_map']},
                                     profile=profile)
            c.update(plan_id=original_id, plan_version=plan['version'])
            self._require_ready(profile, c)
            c['expected_accounts'], c['account_names'] = self._accounts(profile, c)
            fresh = self._verify_preview(profile, c, preview_id, record)
            groups = self.scan(profile, c, limit=1)
            try:
                result = self._create(profile, c, groups[0], record['slot'], automatic=action != 'confirm',
                                      prepare_only=action == 'fill', verify=record)
            except ValueError as exc:
                if str(exc).startswith('最终制作与预览不一致'):
                    self.cancel_preview(profile, preview_id)
                raise
            digest = (result['batches'][0].get('render') or {}).get('digest') or ''
            same = (digest == fresh['render_digest']) if fresh['render_digest'] else None
            self.cancel_preview(profile, preview_id, state='consumed')
            message = {'confirm': '已确认这一组：素材和时段已占用，任务停在待确认，没有上传',
                       'fill': '已交给后台仅填写：上传并核对官方页面后停下，不点发布',
                       'submit': '已交给后台提交：将上传并提交官方定时发布'}[action]
            if record['slot']:
                message += '（北京时间 ' + record['slot'] + '）'
            if same is not None:
                message += '；成品与预览' + ('一致' if same else '不一致，请先在分发记录里核对')
            return {'batches': result['batches'], 'message': message, 'same_as_preview': same}

    def _daily_slots(self, profile, c, now):
        # 只看各时刻下一个可用的自然日，不回填休眠时错过的任务，也不向后找更多日期。
        slots = self._slots(profile, c, now, LEAD + timedelta(days=1) - timedelta(microseconds=1))
        with self.app.db_connection() as db:
            return [slot for slot in slots if _daily_available(
                db, profile, c['plan_id'], c['daily_count'], now.date().isoformat(), slot)]

    def _schedule_error(self, profile, c, exc):
        with self.app.db_connection() as db:
            db.execute('BEGIN IMMEDIATE')
            row = db.execute("""SELECT config FROM distribution_plans
                                WHERE profile=? AND plan_id=? AND version=? AND archived=0""",
                             (profile, c['plan_id'], c['plan_version'])).fetchone()
            if not row:
                return
            current = json.loads(row[0])
            if not current.get('enabled') or current.get('run_id') != c.get('run_id'):
                return
            waiting = isinstance(exc, (WaitForUser, NoMaterials, FileNotFoundError, NotADirectoryError))
            if 'only_preview' in current:
                if current['only_preview'].get('batch_id'):
                    return  # 另一窗口已把唯一一组入队，仍让原批次继续。
                _end_preview(db, profile, current, 'cancelled')
                waiting = False
                exc = ValueError('单组托管已停止，不会改期或更换客户，请重新预览。' + str(exc))
            if waiting:
                current['waiting'] = str(exc)[:1000]
            else:
                current.pop('waiting', None)
                current['enabled'] = False
            db.execute("""UPDATE distribution_plans SET config=?,error=?,updated_at=?,version=version+?
                          WHERE profile=? AND plan_id=?""",
                       (json.dumps(current, ensure_ascii=False), '' if waiting else str(exc)[:1000],
                        time.time(), int(not waiting), profile, c['plan_id']))

    def tick(self, now=None):
        now = now or datetime.now(TZ)
        now = now.astimezone(TZ) if now.tzinfo else now.replace(tzinfo=TZ)
        with self.app.db_connection() as db:
            rows = db.execute("""SELECT profile,plan_id,version,config FROM distribution_plans
                                 WHERE archived=0 AND json_extract(config,'$.enabled')=1 ORDER BY profile,rowid""").fetchall()
        due = []
        for profile, plan_id, version, raw in rows:
            c = {**_stored_config(raw), 'plan_id': plan_id, 'plan_version': version}
            scope = c.get('only_preview')
            if scope and scope.get('batch_id'):
                continue
            try:
                self._require_running(profile, c)
                self._accounts(profile, c, check=True)
                self._require_ready(profile, c)
                if scope and datetime.fromisoformat(scope['slot']).replace(tzinfo=TZ) < now + LEAD:
                    raise ValueError('预览时段已错过或提前量不足')
                slots = self._daily_slots(profile, c, now)
                if scope:
                    if scope['slot'] not in slots:
                        raise ValueError('预览时段已错过、提前量不足或已被占用')
                    slots = [scope['slot']]
                for slot in slots:
                    due.append((profile, slot, c))
            except Exception as exc:
                self._schedule_error(profile, c, exc)
        stopped = set()
        for profile, slot, c in sorted(due, key=lambda item: item[:2]):
            if c['plan_id'] in stopped:
                continue
            try:
                self.build(profile, slot, plan_id=c['plan_id'], version=c['plan_version'],
                           run_id=c['run_id'], plan_day=now.date().isoformat())
            except Exception as exc:
                stopped.add(c['plan_id'])
                # 双窗口同时检查时，另一个窗口已经成功落库的时段不应导致本计划停用。
                with self.app.db_connection() as db:
                    if 'only_preview' not in c and db.execute('SELECT 1 FROM distribution_slots WHERE profile=? AND slot=?',
                                  (profile, slot)).fetchone():
                        continue
                self._schedule_error(profile, c, exc)

    def start(self):
        if self.thread and self.thread.is_alive():
            return

        def run():
            while not self.stop.is_set():
                try:
                    self.tick()
                    if not self.stop.is_set():
                        mark_recovery.scan(self, time.time())
                    self.last_scan_at = time.time()
                    self.scan_count += 1
                except Exception:
                    logging.exception('每日分发检查失败')
                self.stop.wait(30)

        self.thread = threading.Thread(target=run, name='daily-distribution', daemon=True)
        self.thread.start()
