"""Check the connected account, restoring only a discarded, inactive note manager."""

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


_MANAGER = "https://creator.xiaohongshu.com/new/note-manager"
_ACCESS_ERROR = "Cannot access contents of the page. Extension manifest must request permission to access the respective host."


def _official_tabs(client):
    return [tab for tab in browser_profiles.control("list_tabs", _client=client)
            if type(tab.get("id")) is int and tab["id"] > 0
            and re.match(r"^https://(?:(?:creator|www)\.)?xiaohongshu\.com/", tab.get("url") or "")]


def _check_manager(client, original, manager, *, discarded):
    # list_tabs 里的 url 隐去了查询串。扩展只在原始地址完整相等时才返回 discarded_manager。
    def snapshot(tabs):
        return {t["id"]: (t.get("window_id"), t["url"], t.get("active")) for t in tabs}

    tabs = _official_tabs(client)
    current = next((t for t in tabs if t["id"] == manager["id"]), {})
    if (len(original) != len(tabs) or len(snapshot(tabs)) != len(tabs)
            or snapshot(tabs) != snapshot(original) or current.get("active") is not False
            or current.get("discarded_manager") is not discarded):
        raise IdentityUnavailable("小红书后台页面或窗口已变化，请手动核对笔记管理页")


def _same_account(pages, owner=None):
    # 仅自动恢复时要求每张页面都明确读到同一账号，不用某张可读页替代失联页。
    for raw in pages:
        if not isinstance(raw, dict) or raw.get("risky") or raw.get("conflict"):
            raise IdentityUnavailable("官方账号信息冲突或需要安全验证，已停止恢复")
        user_id = normalize_identity(raw)["user_id"]
        if not user_id or (owner and owner != user_id):
            raise IdentityUnavailable("多个官方页的账号 ID 不一致或登录已失效，已停止恢复")
        owner = user_id
    if not owner:
        raise IdentityUnavailable("缺少可核对的原账号，请手动打开笔记管理页后再核对")
    return owner


def account_pages(client: str):
    """Sample one profile. Never yield a partial sample across a recovery."""
    if not client:
        raise IdentityUnavailable("请先连接本工作室的 Chrome 用户资料")
    tabs = _official_tabs(client)
    expression = (Path(__file__).parent / "static" / "account-identity.js").read_text("utf-8")

    def read(tab, *, recovered=False):
        probe = expression
        if recovered:
            probe = (f"location.href === {json.dumps(_MANAGER)} && document.wasDiscarded === true "
                     f"&& document.visibilityState === 'hidden' ? ({expression}) : null")
        return browser_profiles.control("evaluate", _client=client, tabId=tab["id"], readOnly=True,
                                        expression=probe)

    manager = None
    pages = []
    for tab in tabs:
        try:
            pages.append(read(tab))
        except RuntimeError as exc:
            if (str(exc) != _ACCESS_ERROR or manager or tab["url"] != _MANAGER
                    or tab.get("active") is not False):
                raise
            if not browser_profiles.supports(client, "xhs_reload_discarded_manager_v1"):
                raise IdentityUnavailable("请在当前 Chrome 用户资料中更新并重载 XHS Bridge 1.4.1，再核对登录") from exc
            if (tab.get("discarded_manager") is not True or type(tab.get("window_id")) is not int
                    or tab["window_id"] <= 0):
                raise
            manager = tab
    if manager:
        owner = _same_account(pages)
        _check_manager(client, tabs, manager, discarded=True)
        result = _bridge_call("xhs_reload_discarded_manager",
                              {"tabId": manager["id"], "windowId": manager["window_id"]},
                              timeout=70, client=client)
        if (not isinstance(result, dict) or result.get("restored") is not True
                or result.get("id") != manager["id"] or result.get("window_id") != manager["window_id"]):
            raise IdentityUnavailable("未确认原后台笔记管理页已恢复，请手动核对")
        _check_manager(client, tabs, manager, discarded=False)
        pages = [read(tab, recovered=tab is manager) for tab in tabs]  # 不重复进入刷新分支
        _same_account(pages, owner)
        _check_manager(client, tabs, manager, discarded=False)
    yield from pages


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
