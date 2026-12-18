"""作品管理回执的共同规则。创建时刻用于定位，预约分钟和最终状态分别核实。"""
from datetime import datetime
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from publishing_policy import schedule_minute

BEIJING = ZoneInfo('Asia/Shanghai')
_DATE = re.compile(r'(?<!\d)(20\d{2})[-/.年](\d{1,2})[-/.月](\d{1,2})(?:日\s*|[ T]+)(\d{1,2}):(\d{2})(?!\d)')
_REJECTED = re.compile(r'未通过|不通过|未获通过|不予通过|驳回|退回|失败|未成功|不成功|未能成功|违规|已删除|已下架|被删除|被下架|已撤回|已撤销|已取消|已屏蔽|禁止发布|无法发布')
_HIDDEN = re.compile(r'未公开|未上线|(?:不|未|禁止|暂停|不可|无法)展示|已隐藏|被隐藏|不可访问|不予显示|暂不显示')
_PENDING = re.compile(r'将于[^\n]{0,36}(?:发表|发布|公开)|(?:待|定时|预约|等待)(?:发表|发布|公开)|已预约|已定时')
_REVIEW = re.compile(r'审核中|待审|正在审核|审核尚未完成|复审中|申诉中|处理中|转码中|上传中|发布中|发表中|排队中|待处理|未发布|未发表|草稿')
_SUCCESS = re.compile(r'(?:^|[\s：:])(?:已发布|发布成功|已发表|发表成功)(?=$|[\s，,。])')
_SCOPES = {'public': 'public', '公开': 'public', '公开可见': 'public', '所有人可见': 'public',
           'private': 'private', '仅自己可见': 'private', '仅作者可见': 'private', '私密': 'private',
           'friends': 'friends', '好友可见': 'friends', '仅好友可见': 'friends',
           '仅互关好友可见': 'friends'}


def slot_epoch(payload):
    raw = payload.get('schedule_time')
    mode = payload.get('publish_mode')
    if not raw and mode != 'scheduled' and not payload.get('schedule_epoch'):
        return None
    if mode == 'immediate' or not raw:
        raise ValueError('发布方式和预约时间不一致，需人工核对')
    try:
        zone = ZoneInfo(payload.get('timezone') or 'Asia/Shanghai')
        slot = datetime.fromisoformat(schedule_minute(raw)).replace(tzinfo=zone)
        epoch = int(slot.timestamp())
        if payload.get('schedule_epoch') is not None and float(payload['schedule_epoch']) != epoch:
            raise ValueError
    except (ValueError, TypeError, ZoneInfoNotFoundError):
        raise ValueError('预约日期、分钟或时区无法核实，需人工核对') from None
    return epoch


def require_due(payload, now):
    target = slot_epoch(payload)
    if target is not None and now < target:
        raise ValueError('预约时间未到，不能标为已发布，请到点后核对官方作品')


def work_id(result):
    return str(result.get('work_id') or result.get('note_id') or '').strip()


def prior_evidence(*results):
    """旧回执可能只有作品号。没有核实过的预约分钟不能靠旧的状态名补出。"""
    ids = {work_id(r) for r in results if r and work_id(r)}
    slots = {r['verified_slot'] for r in results if r and work_id(r) and r.get('verified_slot')}
    if len(ids) > 1 or len(slots) > 1:
        raise ValueError('历史回执的作品 ID 或预约时间冲突，请人工核对')
    return {'expected_work_id': next(iter(ids), ''), 'verified_slot': next(iter(slots), None)}


def status_text(row, payload):
    """独立标签不删除同名文案。整卡文本只去掉一份文案，还要保留其他状态和权限提示。"""
    body = str(row.get('text') or '')
    status = str(row.get('status_text') or '').strip()
    source = row.get('status_source')
    # 老版抖音返回独立状态，视频号可能返回带正文的多行整卡。单独的否定标签优先。
    independent = source == 'label' or (not source and (
        payload.get('platform') == 'douyin' or '\n' not in status))
    copy = {str(value or '').strip() for value in (
        row.get('title'), row.get('description'), row.get('content'),
        payload.get('title'), payload.get('content'), payload.get('short_title'))}
    copy.update('#' + str(tag).lstrip('#') for tag in payload.get('tags') or [])

    def without_copy(text):
        removed = []
        for value in sorted(copy - {''}, key=len, reverse=True):
            # 正文和「正文 + 话题」可能同时出现于字段中，不能删完长文案再删一次同名标签。
            if any(value in earlier for earlier in removed):
                continue
            pattern = r'(?<!\w)' + r'\s*'.join(re.escape(part) for part in value.split()) + r'(?!\w)'
            text, count = re.subn(pattern, '\n', text, count=1)
            if count:
                removed.append(value)
        return text.strip()

    if source == 'card':
        status = ''  # 整卡原文在 body 中统一剔除一次文案。
    elif not independent or (not source and status in copy and re.search('已发布|发布成功|已发表|发表成功|播放量?',status)):
        status = without_copy(status)
    return '\n'.join(part for part in (status, without_copy(body)) if part)


def _minutes(text):
    for match in _DATE.finditer(text):
        yield int(datetime(*map(int, match.groups()), tzinfo=BEIJING).timestamp())


def matches_time(row, text, target, attempt, pinned_slot=None):
    """定时必须有同一分钟的证据，或之前已按该分钟核实的同一作品号。"""
    try:
        created = float(row.get('created_at') or 0)
        if created > 10**12:
            created /= 1000
        shown = set(_minutes(str(row.get('time') or '')))
        explicit = set()
        for name in ('schedule_time', 'publish_time'):
            if row.get(name):
                minutes = set(_minutes(str(row[name])))
                if not minutes:
                    return False
                explicit.update(minutes)
        for line in text.splitlines():
            if re.search('创建|提交|上传', line) and not _PENDING.search(line):
                continue
            if _PENDING.search(line) or re.search('发布时间|发表时间|发布于|发表于|将于', line):
                dates = set(_minutes(line))
                if target is not None and not dates and re.search(r'\d{1,2}:\d{2}',line):
                    return False
                explicit.update(dates)
            else:
                shown.update(_minutes(line))
    except (ValueError, TypeError, OverflowError):
        return False
    if target is None:
        times = [created] if created else list(shown or explicit)
        return bool(attempt and times and all(abs(t - attempt) <= 300 for t in times))
    if explicit and explicit != {target}:
        return False
    # 部分管理页只在预约期间写「将于…发表」，公开后只剩创建时间。
    # 创建时间不能独自证明预约，也不允许拿相邻一分钟的作品替代。
    verified = bool(explicit) or pinned_slot == target
    for value in [*shown, *([created] if created else [])]:
        if target <= value < target + 60:
            verified = True
        elif not (attempt and abs(value - attempt) <= 300 and abs(attempt - target) > 600):
            return False
    return verified and bool(shown or created or explicit)


def _visibility_matches(row, text, expected, platform):
    scopes = set()
    if row.get('visibility'):
        scopes.add(_SCOPES.get(row['visibility'], 'other'))
    if row.get('private') is True or row.get('is_private') is True or re.search(
            r'仅(?:自己|本人|我|作者)(?:可见|能看)|私密|不公开', text):
        scopes.add('private')
    if re.search('好友可见|朋友可见|仅好友|互关可见', text):
        scopes.add('friends')
    if re.search('仅粉丝可见|部分(?:人|用户|好友)?可见|不可见|限制可见|指定人可见|仅关注', text):
        scopes.add('other')
    if re.search(r'(?:^|[\s：:])(?:公开(?:可见)?|所有人可见|已公开)(?:$|\s)', text):
        scopes.add('public')
    scope = _SCOPES.get(expected or 'public')
    if not scope or scopes - {scope}:
        return False
    # 旧版小红书私密发布必须读回私密标签。抖音表单已核实权限，管理页可能省略标签。
    return platform != 'xhs' or scope == 'public' or scope in scopes


def classify(platform, row, payload, text, target, now):
    """返回管理页状态。拒绝、可见范围冲突和非终态优先于原生值及统计数。"""
    if _REJECTED.search(text):
        return 'rejected', '官方作品审核未通过、已删除或发布失败，请人工核对'
    if _HIDDEN.search(text):
        return 'unconfirmed', '官方作品尚未公开展示，请继续核对'
    if not _visibility_matches(row, text, payload.get('visibility'), platform):
        return 'unconfirmed', '官方作品可见范围与任务不符或无法核实，未标注素材'
    if row.get('scheduled') is True or _PENDING.search(text):
        if target is None:
            return 'reviewing', '官方仍显示待发布，请核对发布时间'
        return 'scheduled', '官方作品仍为定时待发布，到点后继续核对'
    if _REVIEW.search(text):
        return 'reviewing', '官方作品仍在审核或处理中'
    if target is not None and now < target:
        return 'unconfirmed', '预约时间未到，待到点后再次核对官方作品'
    native = row.get('native_status')
    if platform == 'channels' and native is not None and native != 1:
        return 'unconfirmed', '视频号原生状态尚未确认发表'
    if _SUCCESS.search(text):
        return 'published', '官方列表明确显示已发布'
    if platform == 'channels' and native == 1 and row.get('id'):
        return 'published', '视频号官方作品状态和作品 ID 已核实'
    if platform == 'douyin' and re.search(r'(?:^|\s)播放(?:量)?[\s：:]*\d', text):
        return 'published', '抖音作品管理已显示该作品和播放数据'
    if platform == 'xhs':
        if row.get('published_context') is True and row.get('note_id'):
            return 'published', '已在官方已发布列表核对笔记 ID'
        if all(re.search(r'(?:^|\s)' + word + r'[\s：:]*\d', text) for word in ('浏览', '点赞')):
            return 'published', '笔记管理已显示浏览和点赞数据'
    return 'unresolved', '已找到对应作品，最终发布状态仍需核实'
