"""Shared scheduling rules for the platform's native scheduled publishing."""
import re
import time
from datetime import datetime
from zoneinfo import ZoneInfo

MIN_SCHEDULE_LEAD_SECONDS = 60 * 60
PLAN_LEAD_MINUTES = 90  # Leave time for uploading and the serial queue.

_NATURAL_SPLIT = re.compile(r"(\d+)")


def natural_key(text):
    """人眼自然排序键：数字段按数值比，文本段不区分大小写。

    每个 token 包成 (type_tag, payload) 元组，避免 Python 3 直接比较 int 与 str
    抛 TypeError（例如 "abc" 与 "123" 同列时）。数字段排在文本段之前。
    用于「第一个、第二个文件夹」的稳定顺序，避免用修改时间排序导致顺序漂移
    （图片被编辑后 mtime 变化，会把同一组素材悄无声息地排到别的位置）。
    """
    tokens = []
    for token in _NATURAL_SPLIT.split(str(text or "")):
        if token == "":
            continue
        if token.isdigit():
            tokens.append((0, int(token), ""))
        else:
            tokens.append((1, "", token.lower()))
    return tokens


def natural_path_key(path):
    """按相对路径自然排序：父目录先于子目录，同级按自然顺序。"""
    return [natural_key(part) for part in str(path or "").split("/")]


def schedule_minute(value):
    """Only complete local minutes; reject a missing day, nonzero seconds or trailing text."""
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}(?::00)?", value.strip()):
        raise ValueError("定时请填写完整日期和时间，精确到分钟")
    try:
        return datetime.fromisoformat(value.strip()).strftime("%Y-%m-%d %H:%M")
    except ValueError:
        raise ValueError("定时日期或分钟无效，请重新核对") from None


def schedule_epoch(payload):
    raw = str(payload.get("schedule_time") or "").strip()
    if not raw:
        return None
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None and payload.get("timezone"):
        dt = dt.replace(tzinfo=ZoneInfo(payload["timezone"]))
    epoch = dt.timestamp()
    if payload.get("schedule_epoch") is not None and abs(float(payload["schedule_epoch"]) - epoch) >= 60:
        raise ValueError("排期时间与时区记录不一致，请重新排期")
    return epoch


def require_schedule_lead(payload, now=None):
    if payload.get("publish_mode") == "immediate":
        return
    epoch = schedule_epoch(payload)
    if epoch is None:
        if payload.get("publish_mode") == "scheduled":
            raise ValueError("缺少定时发布时间，请重新排期")
        return
    if epoch < (time.time() if now is None else now) + MIN_SCHEDULE_LEAD_SECONDS:
        raise ValueError("小红书定时发布需要至少提前 1 小时；时间已过或不足，请重新排期")
