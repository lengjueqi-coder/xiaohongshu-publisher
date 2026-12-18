"""拟人节奏、验证冷却与频率上限：参数可配置，宁可慢也不要连续挑战平台验证。"""
from __future__ import annotations

import json
import math
import time

DEFAULTS = {
    "typing_delay_ms": 95,          # 逐字输入的每字间隔（毫秒）
    "typo_rate": 0.03,              # 打字偶发按错再退格的概率
    "mouse_steps": 14,              # 鼠标从起点移动到目标的步数
    "hover_ms": 260,                # 落点悬停多久再按下
    "submit_dwell_seconds": 6,      # 点发布前最后停留
    "captcha_cooldown_minutes": 20,  # 被要求验证后至少冷却多久
    "hourly_attempts": 2,           # 每小时最多点几次发布
    "daily_attempts": 6,            # 每天最多点几次发布
}


def config(app) -> dict:
    """读取可配置节奏；只接受已知键，坏值退回默认。"""
    saved = app.db_get_setting("human_pace", {}) or {}
    result = dict(DEFAULTS)
    if isinstance(saved, dict):
        for key, value in saved.items():
            if key in DEFAULTS and isinstance(value, (int, float)) and value >= 0:
                result[key] = value
    return result


def _cooldown_key(profile: str) -> str:
    return "captcha_cooldown_until:" + profile


def cooldown_remaining(app, profile: str) -> int:
    """还剩多少秒冷却时间。"""
    until = app.db_get_setting(_cooldown_key(profile), 0) or 0
    try:
        return max(0, int(float(until) - time.time()))
    except (TypeError, ValueError):
        return 0


def start_cooldown(app, profile: str, minutes: float | None = None) -> int:
    """被平台要求验证后进入冷却，冷却结束前不再碰发布页。"""
    if minutes is None:
        minutes = config(app)["captcha_cooldown_minutes"]
    until = time.time() + max(1.0, float(minutes)) * 60
    app.db_set_setting(_cooldown_key(profile), until)
    return int(until)


def clear_cooldown(app, profile: str) -> None:
    app.db_set_setting(_cooldown_key(profile), 0)


def _attempt_times(app, profile: str) -> list[float]:
    """从回执里取真实的“点过发布”的时间戳，作为频率上限的依据。"""
    try:
        with app.db_connection() as db:
            rows = db.execute(
                "SELECT attempts FROM platform_xhs_receipts WHERE json_extract(binding,'$.profile_dir')=?",
                (profile,)).fetchall()
    except Exception:
        return []
    stamps = []
    for (raw,) in rows:
        try:
            entries = json.loads(raw or "[]")
        except ValueError:
            continue
        for entry in entries if isinstance(entries, list) else []:
            if not isinstance(entry, dict) or entry.get("action") != "submit":
                continue
            try:
                stamps.append(time.mktime(time.strptime(str(entry.get("at"))[:19], "%Y-%m-%dT%H:%M:%S")))
            except (TypeError, ValueError):
                continue
    return stamps


def next_attempt_in(app, profile: str) -> float:
    """预排三端任务时先等到小红书可用。实际提交仍须经过 ensure_allowed。"""
    pace = config(app)
    now = time.time()
    stamps = sorted(_attempt_times(app, profile), reverse=True)
    delay = cooldown_remaining(app, profile)
    for key, period in (("hourly_attempts", 3600), ("daily_attempts", 86400)):
        limit = math.ceil(pace[key])
        if limit <= 0:
            return math.inf
        if len(stamps) >= limit:
            # 回执只存到秒，等完整的一秒，避免重启后按截断的时间抢跑。
            delay = max(delay, stamps[limit-1] + period + 1 - now)
    return max(0.0, delay)


def ensure_allowed(app, profile: str) -> None:
    """发布前统一门禁：冷却中或超过频率上限就停下，宁可慢。"""
    remaining = cooldown_remaining(app, profile)
    if remaining > 0:
        raise ValueError(
            f"上次点发布被平台要求验证，冷却中（还需约 {max(1, remaining // 60)} 分钟）。"
            "冷却结束前不会再碰发布页，避免连续挑战验证")
    pace = config(app)
    now = time.time()
    stamps = _attempt_times(app, profile)
    hourly = len([t for t in stamps if now - t < 3600])
    daily = len([t for t in stamps if now - t < 86400])
    if hourly >= pace["hourly_attempts"]:
        raise ValueError(f"本小时已尝试发布 {hourly} 次，达到上限 {int(pace['hourly_attempts'])} 次，稍后再试")
    if daily >= pace["daily_attempts"]:
        raise ValueError(f"今天已尝试发布 {daily} 次，达到上限 {int(pace['daily_attempts'])} 次，明天再试")


def note(app, profile: str, action: str, detail: str = "") -> None:
    """动作流水：时间 + 方式，便于事后回溯是不是机器人节奏。"""
    key = "xhs_action_log:" + profile
    log = app.db_get_setting(key, []) or []
    if not isinstance(log, list):
        log = []
    log.append({"at": app.now_iso(), "action": action, "detail": str(detail)[:200]})
    app.db_set_setting(key, log[-200:])


def recent(app, profile: str, limit: int = 20) -> list:
    log = app.db_get_setting("xhs_action_log:" + profile, []) or []
    return log[-limit:] if isinstance(log, list) else []
