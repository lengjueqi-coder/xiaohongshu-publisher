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


def channels_album(payload):
    return (payload.get('platform') == 'channels' and payload.get('media_type') == 'image'
            and payload.get('visibility') == 'public' and payload.get('publish_mode') == 'scheduled'
            and isinstance(payload.get('files'), list) and 3 <= len(payload['files']) <= 18)


def _album_fields(row, payload):
    album = row.get('album')
    title = payload.get('title') or ''
    topics = ['#' + tag for tag in payload.get('tags', [])]
    caption = title + '\n' + payload.get('content', '') + ''.join(' ' + tag for tag in topics)
    if (not isinstance(album, dict) or not title or row.get('title') != title
            or album.get('title') != title or album.get('caption') != caption or album.get('topics') != topics
            or type(album.get('visible_type')) is not int or album['visible_type'] != 1
            or type(row.get('native_status')) is not int or row['native_status'] != 1
            or not re.fullmatch(r'export/[A-Za-z0-9_-]{8,192}={0,2}', str(row.get('id') or ''))):
        return None
    media = album.get('media')
    if not isinstance(media, list) or len(media) != len(payload['files']):
        return None
    for item in media:
        if (not isinstance(item, dict) or set(item) != {'uuid', 'size', 'width', 'height'}
                or not isinstance(item['uuid'], str)
                or not re.fullmatch(r'[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}', item['uuid'], re.I)
                or any(type(item[k]) is not int or item[k] <= 0 for k in ('size', 'width', 'height'))):
            return None
    if len({item['uuid'].lower() for item in media}) != len(media):
        return None
    return dict(title=title, caption=caption, topics=topics, media=media,
                visible_type=album['visible_type'], native_status=row['native_status'])


def scheduled_album_card(row, payload, attempt, checked):
    """Require both the native slot and the actual visible timestamp on the same card."""
    target = slot_epoch(payload)
    if not channels_album(payload) or not target or not 0 < attempt <= checked < target:
        return None
    fields = _album_fields(row, payload)
    if not fields:
        return None
    album, title = row['album'], fields['title']
    details = status_text(row, payload)
    lines = (row.get('text') or '').splitlines()
    if (len(lines) < 2 or lines[0] != title or _REVIEW.search(details)
            or classify('channels', row, payload, details, target, checked)[0] != 'scheduled'
            or not matches_time(row, details, target, attempt)):
        return None
    shown = re.fullmatch(r'将于\s*(' + _DATE.pattern + r')\s*发表', lines[1])
    created = row.get('created_at')
    if (not shown or _SUCCESS.search(details) or type(created) is not int
            or abs(created-attempt) > 300 or created >= target
            or type(album.get('effective_time')) is not int or album['effective_time'] != target
            or list(_minutes(lines[1])) != [target]):
        return None
    return dict(work_id=row['id'], verified_slot=target, checked_at=checked, created_at=created,
                effective_time=target, shown_time=shown[1], **fields)


def published_album(rows, payload, reservation, attempt, checked):
    """Verify a second ID without substituting it for the original scheduled ID."""
    target = slot_epoch(payload)
    if (not channels_album(payload) or not target or not isinstance(reservation, dict)
            or not rows or not 0 < attempt < target <= checked):
        return None
    old = reservation.get('work_id')
    if (not isinstance(old, str) or not re.fullmatch(r'export/[A-Za-z0-9_-]{8,192}={0,2}', old)
            or reservation.get('verified_slot') != target or reservation.get('effective_time') != target
            or reservation.get('attempted_at') != attempt or type(reservation.get('created_at')) is not int
            or abs(reservation['created_at'] - attempt) > 300 or reservation['created_at'] >= target
            or type(reservation.get('checked_at')) not in (int, float)
            or not attempt <= reservation['checked_at'] < target):
        return None
    shown = reservation.get('shown_time')
    if not isinstance(shown, str) or not _DATE.fullmatch(shown) or list(_minutes(shown)) != [target]:
        return None
    # Only a complete, unambiguous manager list can establish absence. An empty
    # read, a partial page or a duplicate card never authorizes a transition.
    ids = [r.get('id') for r in rows]
    if (any(type(r.get('album_total')) is not int or r['album_total'] != len(rows) for r in rows)
            or any(not isinstance(i, str) or not i.strip() for i in ids)
            or old in ids or len(set(ids)) != len(ids)):
        return None
    candidates = [r for r in rows if r.get('title') == payload.get('title')]
    if len(candidates) != 1:
        return None
    row = candidates[0]
    fields = _album_fields(row, payload)
    if (not fields or any(reservation.get(k) != v for k, v in fields.items())
            or row['album'].get('effective_time', False) is not None):
        return None
    uuids = {item['uuid'] for item in fields['media']}
    if any(m.get('uuid') in uuids for other in rows if other is not row
           for m in (other.get('album') or {}).get('media', [])):
        return None
    lines = (row.get('text') or '').splitlines()
    created = row.get('created_at')
    details = status_text(row, payload)
    if (type(created) is not int or not target <= created < target + 60 or created > checked
            or len(lines) < 4 or lines[0] != fields['title'] or not _DATE.fullmatch(lines[1])
            or list(_minutes(lines[1])) != [target] or not {'分享', '评论管理'} <= set(lines[2:])
            or not matches_time(row, details, target, None)
            or classify('channels', row, payload, details, target, checked)[0] != 'published'):
        return None
    return dict(**fields, published_work_id=row['id'], work_id=old, verified_slot=target,
                checked_at=checked, created_at=created, shown_time=lines[1], effective_time=None,
                original_absent=True, list_count=len(rows), official_text=row['text'][:1500])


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
    native_scope = None
    if platform == 'douyin' and 'native_visibility' in row:
        flags = row['native_visibility']
        if (not isinstance(flags, dict) or type(flags.get('is_private')) is not bool
                or type(flags.get('self_see')) is not bool or type(flags.get('private_status')) is not int):
            return False
        # Only observed, internally consistent combinations establish scope.
        # These are never evidence that review or publication has completed.
        native_scope = {(True, True, 1): 'private', (False, False, 0): 'public'}.get(
            (flags['is_private'], flags['self_see'], flags['private_status']))
        if native_scope is None:
            return False
        scopes.add(native_scope)
    if row.get('visibility'):
        scopes.add(_SCOPES.get(row['visibility'], 'other'))
    if row.get('private') is True or row.get('is_private') is True or re.search(
            r'仅(?:自己|本人|我|作者)(?:可见|能看)|私密|不公开', text):
        scopes.add('private')
    if re.search('好友可见|朋友可见|仅好友|互关可见', text):
        scopes.add('friends')
    if re.search('仅粉丝可见|部分(?:人|用户|好友)?可见|不可见|限制可见|指定人可见|仅关注', text):
        scopes.add('other')
    public_text = re.sub(r'[、，,。；;]', ' ', text) if platform == 'douyin' else text
    if re.search(r'(?:^|[\s：:])(?:公开(?:可见)?|所有人可见|已公开)(?:$|\s)', public_text):
        scopes.add('public')
    scope = _SCOPES.get(expected or 'public')
    if not scope or scopes - {scope}:
        return False
    if scope == 'public':
        return True
    if platform == 'douyin':
        # 表单选项、播放量及发布成功均不能证明最终权限。只接收独立、无冲突的权限证据。
        # 审核中且未显示权限时只能继续核对，不能把统计数当作审核通过。
        if not scopes and _REVIEW.search(text):
            return True
        if native_scope == scope or _SCOPES.get(row.get('visibility')) == scope:
            return True
        if scope == 'private' and (row.get('private') is True or row.get('is_private') is True):
            return True
        label = (r'仅(?:自己|本人|我|作者)(?:可见|能看)|私密|不公开' if scope == 'private'
                 else r'仅?(?:互关)?(?:好友|朋友)可见|互关可见')
        return bool(re.search(r'(?:^|[\s：:，,])(?:' + label + r')(?=$|[\s，,。])', text))
    return platform != 'xhs' or scope in scopes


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


def channels_video(payload):
    return (payload.get('platform')=='channels' and payload.get('media_type')=='video'
            and payload.get('visibility')=='public' and payload.get('publish_mode')=='scheduled'
            and isinstance(payload.get('files'),list) and len(payload['files'])==1
            and bool(payload.get('short_title')) and bool(payload.get('content')))


def _video_id(value):
    return isinstance(value,str) and bool(re.fullmatch(r'export/[A-Za-z0-9_-]{8,192}={0,2}',value))


def video_card(row,payload,attempt,checked,*,scheduled):
    """Only native video data paired with a matching visible card, never title lookup alone."""
    if not channels_video(payload) or not isinstance(row,dict):
        return None
    native = row.get('channels_video')
    created = row.get('created_at')
    target = slot_epoch(payload)
    if (not isinstance(native,dict) or not _video_id(row.get('id')) or not target
            or type(created) is not int or not 0 < attempt < target or not attempt<=checked
            or type(row.get('native_status')) is not int or row['native_status']!=1
            or type(native.get('visible_type')) is not int or native['visible_type']!=1
            or any(type(native.get(k)) is not int or native[k]<=0 for k in ('width','height','length'))
            or native.get('short_title')!=payload['short_title'] or not isinstance(native.get('caption'),str)
            or row.get('status_source')!='card'):
        return None
    # The post object separates adjacent topics with one or two ASCII spaces.
    # Do not normalize the original caption or infer topics from a substring.
    topics=['#'+t for t in payload.get('tags',[])]
    if any(not re.fullmatch(r'#[^#\s]+',t) for t in topics):
        return None
    body=payload['content']
    expected=body+''.join(' '+topic for topic in topics)
    pattern=re.escape(body)+(' '+' {1,2}'.join(map(re.escape,topics)) if topics else '')+' ?'
    if not re.fullmatch(pattern,native['caption']) or row.get('title')!=expected:
        return None
    shown=str(row.get('status_text') or '')
    lines=shown.splitlines()
    if (not lines or row.get('text')!=expected+'\n'+shown or row.get('description')
            or not matches_time(row,shown,target,attempt if scheduled else None)
            or list(_minutes(shown))!=[target] or _REVIEW.search(shown)):
        return None
    status=classify('channels',row,payload,shown,target,checked)[0]
    if scheduled:
        if (status!='scheduled' or checked>=target or created>=target or abs(created-attempt)>300
                or type(native.get('effective_time')) is not int or native['effective_time']!=target
                or not re.fullmatch(r'将于\s*'+_DATE.pattern+r'\s*发表',lines[0]) or _SUCCESS.search(shown)):
            return None
    elif (status!='published' or native.get('effective_time',False) is not None
          or not target<=created<target+60 or created>checked or not _DATE.fullmatch(lines[0])
          or not {'分享','评论管理'}<=set(lines[1:]) or re.search('审核|定时|将于|预约',shown)):
        return None
    return dict(work_id=row['id'],verified_slot=target,short_title=payload['short_title'],
                caption=expected,topics=topics,created_at=created,shown_time=lines[0],
                width=native['width'],height=native['height'],length=native['length'],
                effective_time=native['effective_time'],visible_type=1,native_status=1,
                official_text=row['text'])


def video_reservation_text(text,caption,slot):
    """If legacy native reservation text survives, inconsistent evidence is a veto."""
    if not isinstance(text,str) or not text.startswith(caption+'\n'):
        return False
    status=text[len(caption)+1:]
    return (bool(status) and re.fullmatch(r'将于\s*'+_DATE.pattern+r'\s*发表',status.splitlines()[0])
            and list(_minutes(status))==[slot] and not _REJECTED.search(status)
            and not _HIDDEN.search(status) and not _REVIEW.search(status))


def video_candidate(rows,payload,attempt,checked,original,verified_slot):
    """Identify a *review candidate*. Never substitutes a new work ID on its own."""
    if (not rows or not _video_id(original) or not channels_video(payload)
            or type(verified_slot) is not int or verified_slot!=slot_epoch(payload)
            or not 0<attempt<verified_slot<=checked):
        return None
    ids=[row.get('id') for row in rows]
    if (original in ids or not all(_video_id(i) for i in ids) or len(set(ids))!=len(ids)
            or any(type(r.get('video_total')) is not int or r['video_total']!=len(rows)
                   or type(r.get('created_at')) is not int or r['created_at']<=0 for r in rows)):
        return None
    same=[r for r in rows if verified_slot<=r['created_at']<verified_slot+60]
    if len(same)!=1:
        return None
    final=video_card(same[0],payload,attempt,checked,scheduled=False)
    if not final:return None
    return dict(final,work_id=original,published_work_id=final['work_id'],list_count=len(rows),
                original_absent=True,stable_reads=2)


def video_review_comparison(card):
    """Only the five observed live counters may vary. Keep the reviewed text intact."""
    if not card:
        return card
    prefix=card['caption']+'\n'+card['shown_time']+'\n'
    actions='置顶\n分享\n评论管理\n修改描述和封面\n可见权限\n删除'
    text=card['official_text']
    if (not text.startswith(prefix) or not _DATE.fullmatch(card['shown_time'])
            or not re.fullmatch(r'(?:(?:0|[1-9][0-9]*)\n){5}'+re.escape(actions),text[len(prefix):])):
        return card
    # Retain a non-text representation so that no malformed row can equal a placeholder.
    return dict(card,official_text=(prefix,actions))


def video_read_pair(first,second,payload,attempt,checked,original,verified_slot):
    """Validate each unmodified full list before comparing copies of the selected card."""
    def sample(rows):
        card=video_candidate(rows,payload,attempt,checked,original,verified_slot)
        if not card:return None,None
        comparable=video_review_comparison(card)
        if comparable is card:return card,rows
        # video_card established text == caption + LF + status_text.
        prefix,actions=comparable['official_text']
        status=(card['shown_time'],actions)
        return card,[dict(row,text=(prefix,actions),status_text=status)
                     if row['id']==card['published_work_id'] else row for row in rows]
    before,a=sample(first)
    after,b=sample(second)
    if not before or not after or a!=b:return None
    return after,b
