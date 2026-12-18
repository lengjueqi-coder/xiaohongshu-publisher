"""Read the connected account's identity without navigating or publishing."""

from __future__ import annotations

import json
import re
import browser_profiles
from pathlib import Path
from typing import Any
from urllib.parse import urlparse


class IdentityUnavailable(Exception):
    pass


def safe_avatar_url(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    value = value.strip()
    if value.startswith("//"):
        value = "https:" + value
    try:
        parsed = urlparse(value)
        host = (parsed.hostname or "").lower()
    except ValueError:
        return ""
    if parsed.scheme != "https" or parsed.username or parsed.password:
        return ""
    if not any(host == domain or host.endswith("." + domain) for domain in ("xhscdn.com", "xiaohongshu.com", "xhsimg.com")):
        return ""
    return value[:2048]


def normalize_identity(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise IdentityUnavailable("小红书未返回账号资料")
    if raw.get("logged_in") is False:
        return {"logged_in": False, "nickname": "", "user_id": "", "avatar": "", "status": "logged_out"}
    nickname = str(raw.get("nickname") or "").strip()[:120]
    user_id = raw.get("user_id")
    if not isinstance(user_id, str) or user_id == "0" or not re.fullmatch(r"[a-zA-Z0-9_-]{1,128}", user_id):
        user_id = ""
    if raw.get("logged_in") is not True or not (nickname or user_id):
        raise IdentityUnavailable(str(raw.get("error") or "未识别到当前登录的小红书账号")[:300])
    return {
        "logged_in": True,
        "nickname": nickname,
        "user_id": user_id,
        "avatar": safe_avatar_url(raw.get("avatar")),
        "status": "verified" if user_id else "unavailable",
    }


def _bridge_call(method: str, params: dict[str, Any] | None = None, timeout: float = 10, *, client=None) -> Any:
    from websockets.sync.client import connect

    with connect("ws://localhost:9333", open_timeout=2, close_timeout=1, proxy=None, max_size=1024 * 1024) as ws:
        ws.send(json.dumps({"role": "cli", "method": method, "params": params or {}, **({"client_id": client} if client else {})}))
        response = json.loads(ws.recv(timeout=timeout))
    if response.get("error"):
        raise IdentityUnavailable(str(response["error"])[:300])
    return response.get("result")


def account_pages(client: str):
    """Sample existing official pages in exactly one paired browser profile."""
    if not client:
        raise IdentityUnavailable("请先连接本工作室的 Chrome 用户资料")
    tabs = browser_profiles.control("list_tabs", _client=client)
    expression = (Path(__file__).parent / "static" / "account-identity.js").read_text("utf-8")
    for tab in tabs:
        if (type(tab.get("id")) is int and tab["id"] > 0
                and re.match(r"^https://(?:(?:creator|www)\.)?xiaohongshu\.com/", tab.get("url") or "")):
            yield browser_profiles.control("evaluate", _client=client, tabId=tab["id"], readOnly=True, expression=expression)


def read_connected_identity(skill_dir: Path, *, client: str) -> dict[str, Any]:
    """Fail closed on stale, ambiguous or incomplete operator data."""
    found = None
    for raw in account_pages(client):
        if not isinstance(raw, dict):
            raise IdentityUnavailable("官方页面未返回可核实的账号资料")
        if raw.get("risky"):
            raise IdentityUnavailable("官方要求本人安全验证，已停止核对")
        if raw.get("conflict"):
            raise IdentityUnavailable("页面账号信息冲突，请切回工作室原账号再核对")
        if raw.get("logged_in") is False:
            return normalize_identity(raw)
        if not raw.get("user_id"):
            continue
        identity = normalize_identity(raw)
        if not identity.get("user_id"):
            raise IdentityUnavailable("无法确认小红书账号 ID")
        if found and found["user_id"] != identity["user_id"]:
            raise IdentityUnavailable("多个官方页的账号 ID 不一致，请切回工作室原账号再核对")
        if not found or not found["nickname"]:
            found = identity
    if not found:
        raise IdentityUnavailable("未读到小红书账号 ID，请在此资料中打开已登录的本人主页并核对，检查扩展是否已重载")
    return found
