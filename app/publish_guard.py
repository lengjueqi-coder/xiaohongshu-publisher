"""停发保护：平台要求验证、登录失效、限制操作或提交结果不明时，按「账号组 + 平台」停发。

- 停发记录写入数据库，软件重启后仍然有效。
- 只有本人确认「已核对」才解除；软件不会自动解除，也不会换账号、换任务继续提交。
- 停发只阻止新的发布页操作和提交；读取官方作品管理、核对结果不受影响。
"""
from __future__ import annotations

import hashlib
import json
import re
import time

PLATFORMS = ('xhs', 'douyin', 'channels')
LABELS = {'xhs': '小红书', 'douyin': '抖音', 'channels': '视频号'}
CATEGORIES = ('verification', 'login', 'restricted', 'unknown')
REASONS = {
    'verification': '平台要求本人安全验证',
    'login': '登录失效或账号与已核验账号不一致',
    'restricted': '平台提示操作频繁或限制发布',
    'unknown': '提交后结果不明或超时',
}
# 软件自己的频率上限和冷却提示不是平台的限制，不记为停发。
_OWN_LIMITS = ('本小时已尝试发布', '今天已尝试发布', '上次点发布被平台要求验证，冷却中')
_RULES = (
    ('verification', re.compile(r'安全验证|扫码验证|验证码|人机验证|滑块|登录/安全验证|完成登录和验证')),
    ('restricted', re.compile(r'频繁|限制发布|限制操作|操作受限')),
    ('login', re.compile(r'登录失效|登录已过期|未登录|请先登录|重新登录|扫码登录|'
                         r'账号(?:已经)?(?:已)?(?:变化|已切换|已变)|'
                         r'账号(?:已经)?与[^，。；]{0,12}(?:不一致|不同)')),
    # 官方命令已经点了发布却没有拿到确认：结果不明，核对前不能重提。排在最后，避免盖过更具体的原因。
    ('unknown', re.compile(r'已触发发布但未收到平台确认')),
)


class Halted(ValueError):
    """该平台已停发：任何新的发布页操作都被阻止。"""


def classify(text) -> str | None:
    """按平台提示判断停发原因；判断不了就不停发，避免把普通失败误记成平台限制。"""
    text = str(text or '')
    if text.startswith(_OWN_LIMITS):
        return None
    for category, rule in _RULES:
        if rule.search(text):
            return category
    return None


def init(db) -> None:
    db.execute('''CREATE TABLE IF NOT EXISTS publish_halts (
        profile TEXT NOT NULL, platform TEXT NOT NULL, category TEXT NOT NULL, reason TEXT NOT NULL,
        first_at REAL NOT NULL, updated_at REAL NOT NULL, PRIMARY KEY(profile, platform))''')
    db.execute('''CREATE TABLE IF NOT EXISTS publish_halt_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT, profile TEXT NOT NULL, platform TEXT NOT NULL,
        action TEXT NOT NULL, category TEXT NOT NULL, reason TEXT NOT NULL, at REAL NOT NULL)''')
    db.execute("""CREATE TABLE IF NOT EXISTS publish_halt_reviews (
        profile TEXT NOT NULL, platform TEXT NOT NULL, kind TEXT NOT NULL, event TEXT NOT NULL,
        reviewed_at REAL NOT NULL, PRIMARY KEY (profile, platform, kind, event))""")
    db.execute('CREATE TABLE IF NOT EXISTS auto_submit_consent (profile TEXT PRIMARY KEY, granted_at REAL NOT NULL)')


def _check(platform) -> None:
    if platform not in PLATFORMS:
        raise ValueError('平台无效')


def _revoke(db, profile):
    db.execute('DELETE FROM auto_submit_consent WHERE profile=?', (profile,))
    # 单组只授权这张预览，不授予手动单次或其他计划账号级提交权。停发和本人撤权同时覆盖它。
    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='distribution_previews'").fetchone():
        db.execute("""UPDATE distribution_previews SET state='revoked'
                      WHERE profile=? AND state IN ('hosting','queued')""", (profile,))


def _write(db, profile, platform, category, detail=''):
    init(db)
    now = time.time()
    text = REASONS[category] + (f'：{detail}' if detail else '')
    # 已有停发时保留最初的原因和时间；只在第一次停发时写日志，之后的情况不重复记录。
    # 平台出现验证、限制或结果不明后，此前的自动提交授权随之作废，需要本人重新确认。
    _revoke(db, profile)
    inserted = db.execute('INSERT OR IGNORE INTO publish_halts VALUES (?,?,?,?,?,?)',
                          (profile, platform, category, text[:500], now, now)).rowcount
    if inserted:
        db.execute('INSERT INTO publish_halt_log (profile,platform,action,category,reason,at) VALUES (?,?,?,?,?,?)',
                   (profile, platform, 'halt', category, text[:500], now))


def halt(app, profile, platform, category, detail='') -> dict | None:
    """记录停发原因；已有更早的停发时只追加日志，不覆盖最初的原因和时间。"""
    _check(platform)
    if category not in CATEGORIES:
        raise ValueError('停发原因类别无效')
    with app.db_connection() as db:
        _write(db, profile, platform, category, str(detail or '')[:300])
    return status(app, profile, platform)


def _digest(values):
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def _unreviewed(db):
    """只关联本次提交。回查会改 message 和时间，不应把同一张回执算成新提交。"""
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    pending = set()
    def add(owner, platform, kind, *identity):
        if platform in PLATFORMS:
            pending.add((owner, platform, kind, _digest(identity)))

    if 'publish_history' in tables:
        for owner, row_id, created in db.execute(
                "SELECT profile_dir,id,created_at FROM publish_history WHERE status='unknown'"):
            add(owner, 'xhs', 'history', row_id, created)
    if 'publish_jobs' in tables:
        for owner, row_id, created, attempt in db.execute(
                "SELECT profile_dir,id,created_at,attempts FROM publish_jobs WHERE status='unknown'"):
            add(owner, 'xhs', 'job', row_id, created, attempt)
    linked = set()
    if {'distribution_steps', 'distribution_batches'} <= tables:
        for owner, platform, batch, receipt, state in db.execute(
                """SELECT b.profile,s.platform,s.batch_id,s.receipt,s.state FROM distribution_steps s
                   JOIN distribution_batches b ON b.id=s.batch_id
                   WHERE s.state='unknown' OR s.receipt<>''"""):
            if receipt:
                linked.add((platform, receipt))
            if state == 'unknown':
                add(owner, platform, 'step', batch, receipt)
    for table, field in (('platform_receipts', 'platform'), ('platform_xhs_receipts', "'xhs'")):
        if table not in tables or 'binding' not in {r[1] for r in db.execute(f'PRAGMA table_info({table})')}:
            continue
        for owner, platform, token in db.execute(f"""SELECT
                CASE WHEN json_valid(binding) THEN json_extract(binding,'$.profile_dir') END,
                {field},id FROM {table} WHERE status='unknown'"""):
            if owner and (platform, token) not in linked:
                add(owner, platform, 'receipt', token)
    return pending.difference(tuple(r) for r in db.execute(
        "SELECT profile,platform,kind,event FROM publish_halt_reviews"))


def reviewed_xhs_pair(db, profile, history_id, created_at, batch, receipt):
    """只认本人解除停发时已逐项核对的原历史和原步骤。新风险仍须单独核实。"""
    if db.execute("SELECT 1 FROM publish_halts WHERE profile=? AND platform='xhs'", (profile,)).fetchone():
        return False
    if any(item[:2] == (profile, 'xhs') for item in _unreviewed(db)):
        return False
    for kind, identity in [('history', (history_id, created_at)), ('step', (batch, receipt))]:
        if not db.execute("""SELECT 1 FROM publish_halt_reviews r JOIN publish_halt_log l
                             ON l.profile=r.profile AND l.platform=r.platform AND l.at=r.reviewed_at
                             WHERE r.profile=? AND r.platform='xhs' AND r.kind=? AND r.event=?
                             AND l.action='release'""", (profile, kind, _digest(identity))).fetchone():
            return False
    return True


def protect_database(db):
    init(db)
    for profile, platform in {(p, t) for p, t, _, _ in _unreviewed(db)}:
        _write(db, profile, platform, 'unknown', '存在未核实的提交，请先逐条核对官方作品管理')


def protect_unresolved(app) -> None:
    with app.db_connection() as db:
        protect_database(db)


def _review(db, profile, platform, first):
    items = sorted(r for r in _unreviewed(db) if r[:2] == (profile, platform))
    return items, _digest((profile, platform, first, items))


def status(app, profile, platform) -> dict | None:
    _check(platform)
    with app.db_connection() as db:
        init(db)
        row = db.execute('SELECT category,reason,first_at,updated_at FROM publish_halts WHERE profile=? AND platform=?',
                         (profile, platform)).fetchone()
        if not row:
            return None
        items, key = _review(db, profile, platform, row[2])
    return {'platform': platform, 'category': row[0], 'reason': row[1], 'first_at': row[2], 'updated_at': row[3],
            'review_key': key, 'review_count': len(items)}


def all(app, profile) -> dict:
    result = {}
    for platform in PLATFORMS:
        record = status(app, profile, platform)
        if record:
            result[platform] = record
    return result


def message(record) -> str:
    platform = record['platform']
    return (f"{LABELS[platform]}已停发（{record['reason']}）。请先到官方页面核对处理，再在「运行状态」里解除；"
            "解除前软件不会再次提交，也不会换账号发布")


def ensure_allowed(app, profile, platform) -> None:
    """碰发布页之前统一检查：停发中的平台直接拒绝，不做任何页面操作。"""
    record = status(app, profile, platform)
    if record:
        raise Halted(message(record))


def release(app, profile, platform, confirmed, *, review_key=None) -> dict:
    """只由本人核对后解除；不接受自动解除，也不代其他账号组解除。"""
    _check(platform)
    if confirmed is not True:
        raise ValueError('解除停发前，请先到官方页面核对处理，并明确确认已处理')
    with app.db_connection() as db:
        init(db)
        db.execute('BEGIN IMMEDIATE')
        row = db.execute('SELECT first_at FROM publish_halts WHERE profile=? AND platform=?',
                         (profile, platform)).fetchone()
        if not row:
            raise ValueError('停发记录已变化，请刷新后再核对')
        items, current = _review(db, profile, platform, row[0])
        if review_key is not None and review_key != current:
            raise ValueError('待核实的提交已变化，请刷新后逐条核实')
        # 本人解除只确认本次停发，原任务状态、回执和素材占用保持原样。
        now = time.time()
        db.executemany('INSERT INTO publish_halt_reviews VALUES (?,?,?,?,?)',
                       [(*r, now) for r in items])
        deleted = db.execute('DELETE FROM publish_halts WHERE profile=? AND platform=?', (profile, platform)).rowcount
        db.execute('INSERT INTO publish_halt_log (profile,platform,action,category,reason,at) VALUES (?,?,?,?,?,?)',
                   (profile, platform, 'release', '', f'本人已核对 {len(items)} 条记录', now))
    return {'released': bool(deleted), 'halts': all(app, profile)}


def log(app, profile) -> list:
    with app.db_connection() as db:
        init(db)
        rows = db.execute('SELECT platform,action,category,reason,at FROM publish_halt_log WHERE profile=? ORDER BY id',
                          (profile,)).fetchall()
    return [dict(zip(('platform', 'action', 'category', 'reason', 'at'), row)) for row in rows]


def note_error(app, profile, platform, error) -> str | None:
    """提交前的报错里出现验证、限制或登录失效时记为停发；其他报错照常失败，不停发。"""
    category = classify(error)
    if not category:
        return None
    try:
        halt(app, profile, platform, category, str(error))
    except Exception:
        # 记录失败不能盖掉原始报错；该任务仍然按失败处理，不会提交。
        pass
    return category


def note_result(app, profile, platform, result) -> str | None:
    """提交后的结果：结果不明或平台拒收时停发该平台；平台已接收则不停发。"""
    state = str((result or {}).get('status') or '')
    text = str((result or {}).get('message') or '')
    if state == 'unknown':
        category = classify(text) or 'unknown'
    elif state == 'failed':
        category = classify(text)
    else:
        return None
    if not category:
        return None
    try:
        halt(app, profile, platform, category, text)
    except Exception:
        pass
    return category


# 自动提交授权：全自动提交必须由本人明确确认。授权缺失、被撤销或不清不楚时，只生成待确认的草稿，不自动点击发布。
CONSENT_MESSAGE = '尚未确认自动提交授权：请先在界面明确确认「允许自动提交」；确认之前只生成待确认的草稿，不会自动点击发布'


class ConsentMissing(ValueError):
    """没有本人确认过的自动提交授权，全自动提交被拦下。"""


def grant_auto_submit(app, profile) -> None:
    with app.db_connection() as db:
        init(db)
        db.execute('INSERT OR REPLACE INTO auto_submit_consent VALUES (?,?)', (profile, time.time()))


def revoke_auto_submit(app, profile) -> None:
    with app.db_connection() as db:
        init(db)
        _revoke(db, profile)


def auto_submit_allowed(app, profile) -> bool:
    with app.db_connection() as db:
        init(db)
        return db.execute('SELECT 1 FROM auto_submit_consent WHERE profile=?', (profile,)).fetchone() is not None


def require_auto_submit(app, profile) -> None:
    if not auto_submit_allowed(app, profile):
        raise ConsentMissing(CONSENT_MESSAGE)
