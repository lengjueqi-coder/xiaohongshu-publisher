from __future__ import annotations

import argparse
import fcntl
from contextlib import contextmanager
import hashlib
import io
import json
import mimetypes
import os
import random
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import uuid
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from datetime import date, datetime, time as dt_time, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import imagefx
import material_catalog
import media_ledger
import cover_service
import browser_profiles
import publishing_resources
from platform_publishing import Publisher
from automation_engine import AutomationEngine, init_tables as init_automation_tables
import mac_notifications
import mac_runtime
import background_service
import lifecycle
from account_identity import read_connected_identity, safe_avatar_url, IdentityUnavailable
from update_service import UpdateError, check_for_update, launch_update
from publishing_policy import schedule_minute, require_schedule_lead, natural_key, natural_path_key
import vision_service
import copywriting
from distribution_service import DistributionService
from distribution_plans import DailyPlans, HOSTED_TEMPLATE, PURPOSES, TAG_LIMIT, PREVIEW_TTL, schedule_windows
import human_pace
import publish_guard
import receipt_policy as receipts


APP_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = APP_ROOT.parent
DB_PATH = APP_ROOT / "data" / "assistant.sqlite3"
SELFTEST_LOG_PATH = PROJECT_ROOT / "04_MVP开发验收记录.md"
_BUNDLED_XHS_SKILL_DIR = APP_ROOT / "app" / "vendor" / "xiaohongshu-skills"
_EXTERNAL_XHS_SKILL_DIR = PROJECT_ROOT / "tool-eval" / "xiaohongshu-skills"
XHS_SKILL_DIR = _BUNDLED_XHS_SKILL_DIR if _BUNDLED_XHS_SKILL_DIR.exists() else _EXTERNAL_XHS_SKILL_DIR
DEFAULT_TEST_ROOT = PROJECT_ROOT / "小红书软件测试"
PREPARED_DIR = APP_ROOT / "data" / "prepared"
IMPORTED_DIR = APP_ROOT / "data" / "imported"
IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic", ".heif"}
VIDEO_EXTENSIONS = {".mp4", ".mov", ".m4v"}
MAX_IMAGE_BYTES = 15 * 1024 * 1024
MAX_IMPORT_IMAGE_BYTES = 100 * 1024 * 1024
MAX_NOTE_IMAGES = 18
APP_VERSION = "2026.12.31.1"


COPY_STYLES = {
    "praise": "夸赞出镜人型",
    "professional": "专业展示型",
    "process": "制作过程分享型",
    "opinion": "观点讨论型",
    "story": "案例故事型",
    "painpoint": "行业痛点视角型",
    "knowledge": "行业干货分享型",
    "advantage": "自我优势型",
}

# 仅对需要明确切入角度的风格补充写作指引，避免 AI 只按风格名自由发挥。
COPY_STYLE_HINTS = {
    "painpoint": "从目标客户在资料照上的真实困扰切入，先点出问题，再给出判断和建议，不贩卖焦虑。",
    "knowledge": "以可执行的拍摄或准备经验为主，条理清楚，不夸大效果。",
    "advantage": "围绕本工作室的做法与标准讲优势，用具体流程和取舍说明，不贬低同行、不承诺效果。",
}


@dataclass
class FolderCandidate:
    name: str
    path: str
    model_name: str
    image_count: int
    video_count: int
    latest_mtime: float
    latest_mtime_label: str
    shooting_date: str
    published_count: int
    last_used_at: str | None
    score_reason: str
    images: list[str]
    material_signature: str
    duplicate_status: str
    relative_path: str = ""
    year: str = ""
    month: str = ""
    hierarchy: list[str] | None = None
    display_name: str = ""


class PublishError(Exception):
    """A user-facing publish preparation or browser automation error."""


BROWSER_LOCK = threading.RLock()
QUEUE_WAKE = threading.Event()
QUEUE_STOP = threading.Event()
QUEUE_THREAD: threading.Thread | None = None
HTTP_SERVER: ThreadingHTTPServer | None = None
QUEUE_GAP_MIN_SECONDS = 480
QUEUE_GAP_MAX_SECONDS = 1200
QUEUE_RESERVING_STATUSES = ("queued", "submitting", "reviewed_page", "draft", "paused", "unknown")
PLATFORM_PUBLISHER = None
AUTOMATION: AutomationEngine | None = None
ACCOUNT_KEYS = {"root_path", "default_album", "manual_albums", "default_location", "default_schedule_time", "default_schedule_window", "schedule_windows", "topic_templates", "local_topic_templates", "last_tags", "last_local_topic_template", "daily_limit", "visibility", "publish_mode", "original_enabled", "moments_tag", "fx_enabled", "logo_enabled", "logo_path", "logo_position", "logo_margin", "logo_scale", "logo_opacity", "watermark_enabled", "watermark_text", "watermark_path", "watermark_position", "watermark_opacity", "watermark_scale", "output_mode", "collage_threshold"}
# 新增的账号级图片参数必须同时写进 ACCOUNT_KEYS，否则会存成所有账号共用的全局值。
SHARED_AI_KEYS = ("text_provider", "text_base_url", "pptoken_api_key", "pptoken_model", "deepseek_model", "deepseek_api_key", "copy_engine", "apiyi_key", "apiyi_base")


@contextmanager
def db_connection():
    """Open a short-lived SQLite connection with explicit commit/close semantics."""
    db = sqlite3.connect(DB_PATH, timeout=30)
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with db_connection() as db:
        db.execute("BEGIN IMMEDIATE")
        old_cols = {r[1] for r in db.execute("PRAGMA table_info(publish_history)")}
        plan_cols = {r[1] for r in db.execute("PRAGMA table_info(distribution_plans)")}
        upgrading = (old_cols and "receipt_note_id" not in old_cols) or (plan_cols and "plan_id" not in plan_cols)
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
            """
        )
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS publish_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                platform TEXT NOT NULL,
                folder_path TEXT NOT NULL,
                folder_name TEXT NOT NULL,
                image_paths TEXT NOT NULL,
                title TEXT NOT NULL,
                content TEXT NOT NULL,
                tags TEXT NOT NULL,
                copy_style TEXT NOT NULL,
                model_name TEXT,
                album TEXT,
                location TEXT,
                original INTEGER NOT NULL DEFAULT 1,
                visibility TEXT NOT NULL DEFAULT '公开可见',
                status TEXT NOT NULL DEFAULT 'prefilled',
                created_at TEXT NOT NULL,
                confirmed_at TEXT,
                image_manifest TEXT,
                material_signature TEXT,
                schedule_time TEXT,
                schedule_window TEXT,
                topic_template TEXT,
                shooting_date TEXT,
                shooting_location TEXT,
                warnings TEXT,
                profile_dir TEXT NOT NULL DEFAULT 'Default'
            )
            """
        )
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS publish_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_key TEXT NOT NULL UNIQUE,
                payload TEXT NOT NULL,
                schedule_time TEXT NOT NULL,
                profile_dir TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'queued',
                history_id INTEGER,
                attempts INTEGER NOT NULL DEFAULT 0,
                last_error TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                started_at TEXT,
                completed_at TEXT
            )
            """
        )
        existing_cols = {row[1] for row in db.execute("PRAGMA table_info(publish_history)").fetchall()}
        for col, ddl in {
            "image_manifest": "ALTER TABLE publish_history ADD COLUMN image_manifest TEXT",
            "material_signature": "ALTER TABLE publish_history ADD COLUMN material_signature TEXT",
            "schedule_time": "ALTER TABLE publish_history ADD COLUMN schedule_time TEXT",
            "schedule_window": "ALTER TABLE publish_history ADD COLUMN schedule_window TEXT",
            "topic_template": "ALTER TABLE publish_history ADD COLUMN topic_template TEXT",
            "shooting_date": "ALTER TABLE publish_history ADD COLUMN shooting_date TEXT",
            "shooting_location": "ALTER TABLE publish_history ADD COLUMN shooting_location TEXT",
            "warnings": "ALTER TABLE publish_history ADD COLUMN warnings TEXT",
            "profile_dir": "ALTER TABLE publish_history ADD COLUMN profile_dir TEXT NOT NULL DEFAULT 'Default'",
            "archive_info": "ALTER TABLE publish_history ADD COLUMN archive_info TEXT",
            "archive_result": "ALTER TABLE publish_history ADD COLUMN archive_result TEXT",
            "work_tab_id": "ALTER TABLE publish_history ADD COLUMN work_tab_id INTEGER",
            "receipt_note_id": "ALTER TABLE publish_history ADD COLUMN receipt_note_id TEXT NOT NULL DEFAULT ''",
            "receipt_slot": "ALTER TABLE publish_history ADD COLUMN receipt_slot INTEGER",
            "receipt_attempted_at": "ALTER TABLE publish_history ADD COLUMN receipt_attempted_at REAL",
        }.items():
            if col not in existing_cols:
                db.execute(ddl)
        db.execute("UPDATE publish_history SET profile_dir = 'Default' WHERE profile_dir IS NULL OR profile_dir = ''")
        recovered_jobs = db.execute(
            """
            UPDATE publish_jobs
            SET status = 'unknown', last_error = '服务重启时任务处于提交中，需人工确认', updated_at = ?
            WHERE status IN ('submitting', 'reviewed_page')
            """,
            (now_iso(),),
        ).rowcount
        init_automation_tables(db)
        media_ledger.init(db)
        owner = db.execute("SELECT value FROM settings WHERE key='active_chrome_profile'").fetchone()
        db.execute("INSERT OR IGNORE INTO settings(key,value) VALUES('legacy_settings_owner',?)", (owner[0] if owner else json.dumps("Default"),))
        if db.execute("SELECT COUNT(*) FROM settings WHERE key!='legacy_settings_owner'").fetchone()[0] == 0:
            db.execute(
                "INSERT OR REPLACE INTO settings(key, value) VALUES(?, ?)",
                ("root_path", json.dumps(str(DEFAULT_TEST_ROOT), ensure_ascii=False)),
            )
            db.execute(
                "INSERT OR REPLACE INTO settings(key, value) VALUES(?, ?)",
                ("default_album", json.dumps("演员资料照", ensure_ascii=False)),
            )
            db.execute(
                "INSERT OR REPLACE INTO settings(key, value) VALUES(?, ?)",
                ("default_location", json.dumps("", ensure_ascii=False)),
            )
            db.execute(
                "INSERT OR REPLACE INTO settings(key, value) VALUES(?, ?)",
                ("default_schedule_time", json.dumps("", ensure_ascii=False)),
            )
            db.execute(
                "INSERT OR REPLACE INTO settings(key, value) VALUES(?, ?)",
                ("schedule_windows", json.dumps(["早上 10:00", "晚上 22:00-24:00"], ensure_ascii=False)),
            )
            db.execute(
                "INSERT OR REPLACE INTO settings(key, value) VALUES(?, ?)",
                ("topic_templates", json.dumps(["演员资料", "艺考录制"], ensure_ascii=False)),
            )
            db.execute(
                "INSERT OR REPLACE INTO settings(key, value) VALUES(?, ?)",
                ("copy_engine", json.dumps("auto", ensure_ascii=False)),
            )
        # Keep settings portable with the application directory. Existing values are preserved.
        if db.execute("SELECT 1 FROM settings WHERE key = 'queue_enabled'").fetchone() is None:
            db.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?)",
                ("queue_enabled", json.dumps(False)),
            )
        if upgrading:
            # 旧版的队列、自动计划和已入队分发没有新版逐项确认，迁移时一律暂停。
            db.execute("UPDATE settings SET value='false' WHERE key='queue_enabled' OR key LIKE 'queue_enabled:%'")
            db.execute("UPDATE automation_plans SET enabled=0,state='paused' WHERE enabled<>0")
            db.execute("UPDATE publish_jobs SET status='paused' WHERE status='queued'")
            if db.execute("PRAGMA table_info(distribution_batches)").fetchone():
                db.execute("""UPDATE distribution_batches SET state='attention',message='升级前的批次，请核对后手动继续'
                              WHERE state IN ('queued','running')""")
            if db.execute("PRAGMA table_info(auto_submit_consent)").fetchone():
                db.execute("DELETE FROM auto_submit_consent")
        media_ledger.recover_legacy(db)
        if recovered_jobs:
            db.execute(
                "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                ("queue_enabled", json.dumps(False)),
            )
            db.execute("DELETE FROM settings WHERE key LIKE 'queue_enabled:%'")
            db.execute("UPDATE automation_plans SET enabled=0,state='attention',last_error='服务重启时存在提交中任务，请先核对平台结果'")
            # 重启时处于提交中的任务结果不明：对应账号组的小红书保持停发，直到本人核对并解除。
            for (owner,) in db.execute("SELECT DISTINCT profile_dir FROM publish_jobs WHERE status='unknown' AND last_error=?",
                                       ("服务重启时任务处于提交中，需人工确认",)).fetchall():
                publish_guard._write(db, owner, "xhs", "unknown", "服务重启时任务处于提交中，请先到笔记管理核对")
            db.execute("INSERT INTO automation_alerts(profile_dir,plan_id,kind,message,created_at) VALUES(?,?,?,?,?)", ("全部账号", "", "restart", "服务重启时存在提交中的任务，已暂停。请先核对平台结果，避免重复发布。", now_iso()))
        # 手动提交中断：停在「提交中」的发布记录转为待核对，对应账号组的小红书停发，直到本人核对并解除。
        unfinished = db.execute("SELECT DISTINCT profile_dir FROM publish_history WHERE status='submitting'").fetchall()
        if unfinished:
            db.execute("UPDATE publish_history SET status='unknown' WHERE status='submitting'")
            for (owner,) in unfinished:
                publish_guard._write(db, owner, "xhs", "unknown", "手动发布在提交阶段中断，请先到笔记管理核对")
        if db.execute("PRAGMA table_info(platform_xhs_receipts)").fetchone():
            db.execute("""UPDATE platform_xhs_receipts SET status='unknown',message='提交中断，请核对官方作品管理'
                          WHERE status='submitting'""")
        publish_guard.protect_database(db)
        db.commit()
    migrate_shared_ai_settings()


def migrate_shared_ai_settings() -> None:
    profile = active_profile_dir()
    candidates = [profile]
    if "Default" not in candidates:
        candidates.append("Default")
    with db_connection() as db:
        for key in SHARED_AI_KEYS:
            if db.execute("SELECT 1 FROM settings WHERE key=?", (key,)).fetchone():
                continue
            row = None
            for candidate in candidates:
                row = db.execute(
                    "SELECT value FROM settings WHERE key=?",
                    (f"account_defaults:{candidate}:{key}",),
                ).fetchone()
                if row:
                    break
            if not row:
                row = db.execute(
                    "SELECT value FROM settings WHERE key LIKE ? ORDER BY key LIMIT 1",
                    (f"account_defaults:%:{key}",),
                ).fetchone()
            if row:
                db.execute(
                    "INSERT INTO settings(key, value) VALUES(?, ?)",
                    (key, row[0]),
                )
        db.commit()


def db_get_setting(key: str, default: Any = None) -> Any:
    if key in ACCOUNT_KEYS:
        return account_setting(key, default)
    with db_connection() as db:
        row = db.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    if not row:
        return default
    try:
        return json.loads(row[0])
    except json.JSONDecodeError:
        return row[0]


def db_set_setting(key: str, value: Any) -> None:
    if key in ACCOUNT_KEYS:
        key = f"account_defaults:{active_profile_dir()}:{key}"
    with db_connection() as db:
        db.execute(
            "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, json.dumps(value, ensure_ascii=False)),
        )
        db.commit()


def account_setting(key: str, default: Any = None, profile_dir: str | None = None) -> Any:
    profile = profile_dir or active_profile_dir()
    with db_connection() as db:
        row = db.execute("SELECT value FROM settings WHERE key=?", (f"account_defaults:{profile}:{key}",)).fetchone()
        owner = db.execute("SELECT value FROM settings WHERE key='legacy_settings_owner'").fetchone()
        if row is None and profile == (json.loads(owner[0]) if owner else "Default"):
            row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return json.loads(row[0]) if row else default


def draft_key(profile_dir: str) -> str:
    return f"publish_draft:{profile_dir}"


def get_publish_draft(profile_dir: str | None = None) -> dict[str, Any] | None:
    profile = profile_dir or active_profile_dir()
    value = db_get_setting(draft_key(profile))
    return value if isinstance(value, dict) else None


def _clean_draft_text(value: Any, limit: int) -> str:
    text = str(value or "").replace("\x00", "")
    return text[:limit]


def _clean_draft_list(value: Any, limit: int, item_limit: int) -> list[str]:
    if not isinstance(value, list):
        return []
    result = []
    for item in value[:limit]:
        text = _clean_draft_text(item, item_limit).strip()
        if text:
            result.append(text)
    return result


def _clean_style_drafts(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError('分类型草稿格式不正确')
    limits = {'title': 300, 'content': 20000, 'engine': 250, 'model': 160,
              'provider': 80, 'provider_label': 80, 'warning': 500}
    drafts = {}
    for style in COPY_STYLES:
        entry = value.get(style)
        if not isinstance(entry, dict):
            continue
        fields = {key: _clean_draft_text(entry[key], limit) for key, limit in limits.items()
                  if isinstance(entry.get(key), str)}
        edited = entry.get('edited') is True
        if edited or fields.get('title') or fields.get('content'):
            drafts[style] = {'title': '', 'content': '', **fields,
                             'edited': edited, 'ai_used': entry.get('ai_used') is True}
    return drafts


def normalize_publish_draft(draft: Any) -> dict[str, Any]:
    if not isinstance(draft, dict):
        raise ValueError("草稿格式不正确")
    folder = draft.get("folder")
    clean_folder = None
    if isinstance(folder, dict) and _clean_draft_text(folder.get("path"), 4096).strip():
        clean_folder = {
            "path": _clean_draft_text(folder.get("path"), 4096).strip(),
            "name": _clean_draft_text(folder.get("name"), 500).strip(),
            "material_root": _clean_draft_text(folder.get("material_root"), 4096).strip(),
            "material_mode": _clean_draft_text(folder.get("material_mode"), 30).strip() or "mixed",
            "all_images": _clean_draft_list(folder.get("all_images"), 100, 4096),
            "excluded": _clean_draft_list(folder.get("excluded"), 100, 4096),
        }
    return {
        "version": 1,
        "saved_at": now_iso(),
        "title": _clean_draft_text(draft.get("title"), 300),
        "content": _clean_draft_text(draft.get("content"), 20000),
        "tags": _clean_draft_list(draft.get("tags"), 20, 50),
        "mentions": _clean_draft_list(draft.get("mentions"), 20, 50),
        "selected_local_template": _clean_draft_text(draft.get("selected_local_template"), 80).strip(),
        "model_name": _clean_draft_text(draft.get("model_name"), 80).strip(),
        "shooting_date": _clean_draft_text(draft.get("shooting_date"), 40).strip(),
        "notes": _clean_draft_text(draft.get("notes"), 5000),
        "album": _clean_draft_text(draft.get("album"), 100).strip(),
        "location": _clean_draft_text(draft.get("location"), 200).strip(),
        "visibility": _clean_draft_text(draft.get("visibility"), 30).strip(),
        "publish_mode": _clean_draft_text(draft.get("publish_mode"), 30).strip(),
        "schedule_window": _clean_draft_text(draft.get("schedule_window"), 80).strip(),
        "schedule_preview": _clean_draft_text(draft.get("schedule_preview"), 40).strip(),
        "original": bool(draft.get("original", True)),
        "style": _clean_draft_text(draft.get("style"), 30).strip(),
        # Older drafts only store visible text. An explicit empty map means the cache was cleared.
        **({"style_drafts": _clean_style_drafts(draft["style_drafts"])} if "style_drafts" in draft else {}),
        "folder": clean_folder,
    }


def save_publish_draft(profile_dir: str, draft: Any) -> dict[str, Any]:
    clean = normalize_publish_draft(draft)
    db_set_setting(draft_key(profile_dir), clean)
    return clean


def queue_enabled_key(profile_dir: str) -> str:
    return f"queue_enabled:{profile_dir}"


def manual_queue_enabled(profile_dir: str | None = None) -> bool:
    profile = profile_dir or active_profile_dir()
    return bool(db_get_setting(queue_enabled_key(profile), False))


def set_manual_queue_enabled(profile_dir: str, enabled: bool) -> None:
    db_set_setting(queue_enabled_key(profile_dir), bool(enabled))


def any_manual_queue_enabled() -> bool:
    with db_connection() as db:
        rows = db.execute(
            "SELECT value FROM settings WHERE key LIKE 'queue_enabled:%'"
        ).fetchall()
    for row in rows:
        try:
            if json.loads(row[0]):
                return True
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
    return False


def queue_master_enabled() -> bool:
    return bool(db_get_setting("queue_enabled", False)) or any_manual_queue_enabled()


def pause_manual_queue(profile_dir: str) -> None:
    set_manual_queue_enabled(profile_dir, False)
    if not any_manual_queue_enabled() and not has_active_plans():
        db_set_setting("queue_enabled", False)


def save_publish_preferences(profile_dir: str, values: dict[str, Any]) -> None:
    allowed = {
        "visibility": {"公开可见", "仅自己可见", "仅互关好友可见"},
        "publish_mode": {"immediate", "scheduled"},
        "original_enabled": None,
        "default_schedule_window": None,
        "album": None,
        "location": None,
        "tags": None,
        "local_topic_template": None,
    }
    key_map = {
        "album": "default_album",
        "location": "default_location",
        "tags": "last_tags",
        "local_topic_template": "last_local_topic_template",
    }
    normalized = {}
    for key, options in allowed.items():
        if key not in values:
            continue
        value = values[key]
        if key == "original_enabled":
            if type(value) is not bool:
                raise ValueError("原创声明设置必须为布尔值")
        elif key == "default_schedule_window":
            value = str(value or "").strip()
            windows = account_setting(
                "schedule_windows",
                ["早上 10:00", "晚上 22:00-24:00"],
                profile_dir=profile_dir,
            )
            if not isinstance(windows, list):
                windows = ["早上 10:00", "晚上 22:00-24:00"]
            if value and value not in {str(item) for item in windows if item}:
                raise ValueError("默认时间段必须来自当前账号已保存的时间段列表")
        elif key == "album":
            value = str(value or "").strip()
            if len(value) > 100:
                raise ValueError("合集名称不能超过 100 字")
        elif key == "location":
            value = str(value or "").strip()
            if len(value) > 200:
                raise ValueError("地点不能超过 200 字")
        elif key == "tags":
            if not isinstance(value, list) or len(value) > 10:
                raise ValueError("话题最多 10 个")
            tags = []
            for item in value:
                tag = str(item or "").strip().lstrip("#").strip()
                if not tag:
                    continue
                if len(tag) > 50 or any(ord(char) < 32 for char in tag):
                    raise ValueError("单个话题不能超过 50 字")
                if tag not in tags:
                    tags.append(tag)
            value = tags
        elif key == "local_topic_template":
            value = str(value or "").strip()
            templates = account_setting("local_topic_templates", [], profile_dir=profile_dir)
            names = {
                str(item.get("name") or "")
                for item in templates
                if isinstance(item, dict)
            } if isinstance(templates, list) else set()
            if value and value not in names:
                raise ValueError("话题模板不存在或已被删除，请重新选择")
        elif options is not None and value not in options:
            raise ValueError(f"无效的发布设置：{key}")
        normalized[key_map.get(key, key)] = value
    with db_connection() as db:
        for key, value in normalized.items():
            db.execute("INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                       (f"account_defaults:{profile_dir}:{key}", json.dumps(value, ensure_ascii=False)))


# ---------- AI 封面（API易）配置：流程与 Key 均迁移自样片工厂已验证实现 ----------

APIYI_BASE_DEFAULT = "https://api.apiyi.com"
APIYI_KEY_ENV = "APIYI_API_KEY"

APIYI_MODELS = [
    {
        "id": "gemini-3.1-flash-image-preview",
        "label": "Nano Banana 2 快速版（约¥0.18/张）",
        "model": "gemini-3.1-flash-image-preview",
        "protocol": "gemini-native",
        "resolutions": ["1k", "2k", "4k"],
        "default_resolution": "2k",
    },
    {
        "id": "gemini-3-pro-image",
        "label": "Nano Banana Pro 高质量（约¥0.52/张）",
        "model": "gemini-3-pro-image",
        "protocol": "gemini-native",
        "resolutions": ["2k", "4k"],
        "default_resolution": "4k",
    },
]

COVER_TEMPLATES_DEFAULT = [
    "保留人物与构图，整体调成暖调胶片感，轻微颗粒，适合小红书封面",
    "清透日系色调，肤色白皙通透，画面干净明亮",
    "柔和电影感光晕，突出人物主体，背景轻微虚化",
    "服装细节严格保持不变，背景替换为简约奶油色摄影棚背景",
    "画面顶部留出标题文字区域，构图整体下移，高级简约排版感",
    "整体提亮并增强对比，突出服装质感与色彩",
    "复古港风调色，浓郁胶片质感，情绪氛围感强",
    "高级灰调，杂志大片质感，锐度适中",
]


def mask_key(key: str) -> str:
    key = str(key or "")
    if len(key) <= 10:
        return "****" if key else ""
    return f"{key[:8]}****{key[-4:]}"


def ensure_ai_defaults() -> None:
    """初始化本地接入配置，不把共享密钥写进源码或新数据库。"""
    if db_get_setting("apiyi_key") is None:
        env_key = os.environ.get(APIYI_KEY_ENV, "").strip()
        if env_key:
            db_set_setting("apiyi_key", env_key)
    if db_get_setting("apiyi_base") is None:
        db_set_setting("apiyi_base", APIYI_BASE_DEFAULT)
    if db_get_setting("cover_templates") is None:
        db_set_setting("cover_templates", COVER_TEMPLATES_DEFAULT)


def save_cover_settings(payload: dict) -> None:
    # Empty password inputs preserve the stored credential.
    base = cover_service.normalize_base_url(payload["apiyi_base"]) if payload.get("apiyi_base") else None
    if base:
        db_set_setting("apiyi_base", base)
    if str(payload.get("apiyi_key") or "").strip():
        db_set_setting("apiyi_key", str(payload["apiyi_key"]).strip())


# ---------- 多账号（Chrome Profile 隔离）：每个 Profile 独立保存一个小红书登录态 ----------

CHROME_DATA_DIR = Path.home() / "Library" / "Application Support" / "Google" / "Chrome"


def chrome_profiles() -> list[dict[str, str]]:
    """列出本机 Chrome 的所有 Profile（含用户起的昵称）。"""
    out: list[dict[str, str]] = []
    if not CHROME_DATA_DIR.is_dir():
        return out
    dirs = ["Default"] + sorted(p.name for p in CHROME_DATA_DIR.glob("Profile *"))
    for name in dirs:
        prefs = CHROME_DATA_DIR / name / "Preferences"
        label = name
        try:
            data = json.loads(prefs.read_text(encoding="utf-8"))
            label = str(((data.get("profile") or {}).get("name")) or name)
        except Exception:
            pass
        out.append({"dir": name, "label": label})
    return out


def account_identity(profile_dir: str) -> dict[str, Any]:
    saved = db_get_setting(f"account_identity:{profile_dir}", {})
    if not isinstance(saved, dict):
        return {}
    return {**saved, "avatar": safe_avatar_url(saved.get("avatar"))}


def account_list() -> dict[str, Any]:
    # Listing cached labels must remain responsive while browser jobs hold the lock.
    profiles = [{**profile, "identity": account_identity(profile["dir"])} for profile in chrome_profiles()]
    return {"ok": True, "profiles": profiles, "active": active_profile_dir()}


def clear_account_identity(profile_dir: str) -> None:
    db_set_setting(f"account_identity:{profile_dir}", {
        "nickname": "", "avatar": "", "user_id": account_identity(profile_dir).get("user_id", ""), "logged_in": False,
        "status": "logged_out", "checked_at": now_iso(), "failed_at":time.time(),
    })


def identity_conflict(profile_dir: str, identity: dict[str, Any]) -> dict[str, Any] | None:
    """Return the known account when a live read belongs to a different one."""
    cached = account_identity(profile_dir)
    cached_user = str(cached.get("user_id") or "").strip()
    observed_user = str(identity.get("user_id") or "").strip()
    if identity.get("status") == "verified" and cached_user and observed_user and observed_user != cached_user:
        return cached
    return None


def identity_conflict_message(profile_dir: str, identity: dict[str, Any], cached: dict[str, Any]) -> str:
    return (
        f"「{profile_dir}」上次识别的账号为「{cached.get('nickname') or '原账号'} · {cached.get('user_id')}」，"
        f"当前页面为「{identity.get('nickname') or '未知账号'} · {identity.get('user_id')}」。"
        "账号 ID 不符，已保留原绑定。请在该 Chrome 资料切回原账号再核对。"
    )


class AccountMismatch(PublishError):
    """浏览器实时读到的账号与软件记录不一致，保留原绑定并停止。"""

    def __init__(self, profile: str, identity: dict[str, Any], cached: dict[str, Any]):
        super().__init__(identity_conflict_message(profile, identity, cached))
        self.profile = profile
        self.identity = identity
        self.cached = cached

    def payload(self) -> dict[str, Any]:
        return {
            "ok": False,
            "error": str(self),
            "profile": self.profile,
            "conflict": {
                "observed": self.identity,
                "cached": self.cached,
            },
        }


def verified_profile_identity(profile: str, client: str) -> dict[str, Any]:
    """Only explicit pairing can introduce a client. A refresh never adopts another account."""
    if not client:
        raise PublishError("请先在账号菜单点选当前 Chrome 用户资料进行配对")
    identity = read_connected_identity(XHS_SKILL_DIR, client=client)
    if not identity.get("logged_in"):
        raise PublishError("登录已过期，请在原 Chrome 资料中登录原账号再核对")
    if identity.get("status") != "verified" or not identity.get("user_id"):
        raise PublishError("未读到稳定的小红书账号 ID，请打开本人主页后重新核对")
    conflict = identity_conflict(profile, identity)
    if conflict:
        raise AccountMismatch(profile, identity, conflict)
    return {**identity, "checked_at": now_iso(), "live": True}


def refresh_account_identity(profile_dir: str | None = None, adopt: bool = False) -> dict[str, Any]:
    """Legacy adopt/snooze requests have no authority over a stored account ID."""
    with BROWSER_LOCK:
        profile = profile_dir or active_profile_dir()
        if profile != active_profile_dir():
            raise PublishError("账号已经切换，请刷新当前账号资料")
        cached = account_identity(profile)
        try:
            client = select_profile_connection(profile)
            identity = verified_profile_identity(profile, client)
            if profile != active_profile_dir() or bridge_client(profile) != client:
                raise PublishError("Chrome 用户资料已切换，请重新核对")
        except Exception as exc:
            identity = {**cached, "status": "unavailable", "error": str(exc)[:300], "live": False,"failed_at":time.time()}
            db_set_setting(f"account_identity:{profile}", identity)
            if isinstance(exc, AccountMismatch):
                raise
            return {"ok": True, "profile": profile, "identity": identity}
        db_set_setting(f"account_identity:{profile}", identity)
        return {"ok": True, "profile": profile, "identity": identity}


# 打开官方登录页后，在这个标签里轻量探测当前登录的是谁：
# 只读侧栏"我"的链接，不触发跳转、不刷新页面，用户输密码时不受打扰。
LOGIN_PROBE_JS = """(() => {
  const a = document.querySelector('.main-container .user a[href*="/user/profile/"], .side-bar .user a[href*="/user/profile/"]');
  const m = a && (a.getAttribute('href') || '').match(/\\/user\\/profile\\/([A-Za-z0-9_-]+)/);
  return { user_id: m ? m[1] : '', login_box: !!document.querySelector('.login-container, form[action*="login"], .login-box') };
})()"""
LOGIN_SESSION: dict[str, Any] = {}
LOGIN_SESSION_LOCK = threading.Lock()
LOGIN_SESSION_TTL = 600


def open_account_login_page() -> dict[str, Any]:
    """在工作台当前 Chrome 资料里打开小红书官方页面，开始监听登录结果。"""
    profile = active_profile_dir()
    with LOGIN_SESSION_LOCK:
        existing = dict(LOGIN_SESSION)
    # 连点两次不重复开窗口：上一次的登录页还活着就继续用它。
    if existing.get("profile") == profile and existing.get("client") == bridge_client(profile) and existing.get("state") == "waiting" and time.time() - float(existing.get("started_at") or 0) < LOGIN_SESSION_TTL:
        try:
            browser_profiles.control(
                "evaluate", _client=existing["client"],
                tabId=existing["tab_id"], readOnly=True, expression=LOGIN_PROBE_JS,
            )
            return {
                "ok": True, "state": "waiting", "reused": True, "profile": existing["profile"],
                "tab_id": existing["tab_id"], "baseline": account_identity(existing["profile"]),
                "expires_in": int(LOGIN_SESSION_TTL - (time.time() - float(existing["started_at"]))),
            }
        except Exception:
            pass
    with BROWSER_LOCK:
        client, _ = _select_profile_connection(profile)
        cached = account_identity(profile)
        # 不另开窗口：在这个资料已有的 Chrome 窗口里打开一个标签并切到前台。
        try:
            tab = browser_profiles.control(
                "open_tab", _client=client,
                url="https://www.xiaohongshu.com/explore", active=True,
            )
        except Exception as exc:
            raise PublishError(f"打开小红书官方页面失败：{exc}") from None
    tab_id = tab.get("id") if isinstance(tab, dict) else tab
    with LOGIN_SESSION_LOCK:
        LOGIN_SESSION.clear()
        LOGIN_SESSION.update({
            "profile": profile,
            "client": client,
            "tab_id": tab_id,
            "baseline_user_id": str(cached.get("user_id") or ""),
            "started_at": time.time(),
            "state": "waiting",
            "identity": None,
            "retries": 0,
        })
    return {"ok": True, "state": "waiting", "profile": profile, "tab_id": tab_id,
            "baseline": cached, "expires_in": LOGIN_SESSION_TTL}


def account_login_status() -> dict[str, Any]:
    """Read the login tab only on an explicit login request. Never switch an existing ID."""
    with LOGIN_SESSION_LOCK:
        session = dict(LOGIN_SESSION)
    if not session:
        return {"ok": True, "state": "idle"}
    if time.time() - float(session.get("started_at") or 0) > LOGIN_SESSION_TTL:
        cancel_account_login()
        return {"ok": True, "state": "expired"}
    if not BROWSER_LOCK.acquire(blocking=False):
        return {"ok": True, "state": "waiting", "detail": "服务正忙，等待重新核对"}
    try:
        profile, client = session["profile"], session["client"]
        if profile != active_profile_dir() or client != bridge_client(profile):
            return {"ok": True, "state": "failed", "detail": "工作室或 Chrome 资料已变化，请重新核对"}
        if session.get("state") == "bound":
            return {"ok": True, "state": "bound", "identity": session["identity"]}
        try:
            probe = browser_profiles.control("evaluate", _client=client, tabId=session["tab_id"], readOnly=True, expression=LOGIN_PROBE_JS)
            observed = str((probe or {}).get("user_id") or "").strip()
            if not observed:
                return {"ok": True, "state": "waiting", "detail": "等待你在小红书页面完成登录…"}
            if session.get("baseline_user_id") and observed != session["baseline_user_id"]:
                return {"ok": True, "state": "failed", "detail": "检测到不同账号 ID，已保留原绑定。请登录原账号再核对。"}
            identity = verified_profile_identity(profile, client)
            if identity["user_id"] != observed:
                raise PublishError("页面账号信息不一致，请刷新官方页后再核对")
        except (PublishError, IdentityUnavailable) as exc:
            return {"ok": True, "state": "failed", "detail": str(exc)[:200]}
        except Exception:
            return {"ok": True, "state": "waiting", "detail": "暂未读到原标签，请确认官方页面仍打开"}
        with LOGIN_SESSION_LOCK:
            if (session != LOGIN_SESSION or profile != active_profile_dir() or client != bridge_client(profile)
                    or time.time()-session["started_at"] > LOGIN_SESSION_TTL):
                return {"ok": True, "state": "failed", "detail": "检测已结束，请重新核对"}
            db_set_setting(f"account_identity:{profile}", identity)
            LOGIN_SESSION.update({"state": "bound", "identity": identity})
        return {"ok": True, "state": "bound", "profile": profile, "identity": identity}
    finally:
        BROWSER_LOCK.release()


def cancel_account_login() -> None:
    with LOGIN_SESSION_LOCK:
        LOGIN_SESSION.clear()



def wait_extension_ready(seconds: int = 30) -> bool:
    """轮询等待 Chrome 扩展接入 Bridge。"""
    for _ in range(seconds):
        try:
            result = run_xhs_cli(["check-login"], timeout=20)
            if result["ok"] and "not connected" not in result["stdout"].lower():
                return True
        except Exception:
            pass
        time.sleep(1)
    return False


FX_KEYS = (
    "fx_enabled",
    "logo_enabled",
    "logo_path",
    "logo_position",
    "logo_margin",
    "logo_scale",
    "logo_opacity",
    "watermark_enabled",
    "watermark_text",
    "watermark_path",
    "watermark_position",
    "watermark_opacity",
    "watermark_scale",
    "output_mode",
    "collage_threshold",
)


def get_fx_params(overrides: dict[str, Any] | None = None, profile_dir: str | None = None) -> dict[str, Any]:
    stored = {key: account_setting(key, profile_dir=profile_dir) for key in FX_KEYS}
    stored = {k: v for k, v in stored.items() if v is not None}
    merged = {**imagefx.DEFAULT_PARAMS, **stored}
    if overrides:
        for key in FX_KEYS:
            if key in overrides and overrides[key] is not None:
                merged[key] = overrides[key]
    return merged


# ---------- LOGO 素材库（全局最多 10 个，保存在 data/assets/logo-library） ----------

LOGO_LIBRARY_KEY = "logo_library"
LOGO_LIBRARY_LIMIT = 10
LOGO_LIBRARY_DIR = imagefx.ASSETS_DIR / "logo-library"


def logo_library_items() -> list[dict[str, Any]]:
    raw = db_get_setting(LOGO_LIBRARY_KEY, [])
    if not isinstance(raw, list):
        return []
    items: list[dict[str, Any]] = []
    for entry in raw:
        if not isinstance(entry, dict):
            continue
        path = str(entry.get("path") or "")
        if not path or not Path(path).is_file():
            continue
        items.append({
            "id": str(entry.get("id") or ""),
            "name": str(entry.get("name") or Path(path).name),
            "path": path,
            "hash": str(entry.get("hash") or ""),
            "created_at": str(entry.get("created_at") or ""),
        })
    return items[:LOGO_LIBRARY_LIMIT]


def save_logo_library(items: list[dict[str, Any]]) -> None:
    db_set_setting(LOGO_LIBRARY_KEY, items[:LOGO_LIBRARY_LIMIT])


def set_account_logo_path(profile_dir: str, path: str) -> None:
    with db_connection() as db:
        rows = [(f"account_defaults:{profile_dir}:logo_path", json.dumps(path, ensure_ascii=False))]
        if path:
            rows.append((f"account_defaults:{profile_dir}:logo_enabled", json.dumps(True)))
        for key, value in rows:
            db.execute(
                "INSERT INTO settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )
        db.commit()


def forget_logo_path(path: str) -> None:
    """删除素材库 LOGO 时，清理所有账号对它的引用。"""
    with db_connection() as db:
        rows = db.execute("SELECT key FROM settings WHERE key LIKE '%:logo_path' OR key='logo_path'").fetchall()
        for (key,) in rows:
            row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
            if not row:
                continue
            try:
                value = json.loads(row[0])
            except (TypeError, json.JSONDecodeError):
                value = row[0]
            if value != path:
                continue
            db.execute("UPDATE settings SET value=? WHERE key=?", (json.dumps(""), key))
            enabled_key = f"{key[:-len(':logo_path')]}:logo_enabled" if key.endswith(":logo_path") else "logo_enabled"
            db.execute("UPDATE settings SET value=? WHERE key=?", (json.dumps(False), enabled_key))
        db.commit()


def adopt_current_logo() -> list[dict[str, Any]]:
    """把旧版本已上传的单个 LOGO 自动纳入素材库，避免升级后丢失。"""
    items = logo_library_items()
    path = str(account_setting("logo_path", "", active_profile_dir()) or "")
    if path and Path(path).is_file() and all(item["path"] != path for item in items) and len(items) < LOGO_LIBRARY_LIMIT:
        items.append({
            "id": uuid.uuid4().hex[:12],
            "name": f"已有 LOGO · {Path(path).name}",
            "path": path,
            "hash": "",
            "created_at": datetime.now().isoformat(timespec="seconds"),
        })
        save_logo_library(items)
    return items


def save_overlay_png(target: Path, raw: bytes) -> None:
    # 自动裁掉透明边缘：用户 PNG 画布可能远大于实际图形，
    # 不裁剪会导致叠加时可见内容极小（看起来像"没显示"）
    try:
        from PIL import Image as PILImage

        im = PILImage.open(io.BytesIO(raw))
        if im.mode in ("RGBA", "LA", "P"):
            im = im.convert("RGBA")
            bbox = im.getchannel("A").getbbox()
            if bbox:
                im = im.crop(bbox)
        elif im.mode != "RGB":
            im = im.convert("RGB")
        im.save(target, "PNG")
    except Exception:
        target.write_bytes(raw)  # 解析失败存原始字节


def read_json(handler: BaseHTTPRequestHandler) -> dict[str, Any]:
    length = int(handler.headers.get("Content-Length", "0"))
    if length < 0 or length > 2 * 1024 * 1024:
        raise ValueError("请求数据超过允许大小")
    if length == 0:
        return {}
    raw = handler.rfile.read(length)
    payload = json.loads(raw.decode("utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("请求内容必须是 JSON 对象")
    return payload


def store_imported_image(filename: str, raw: bytes, target_root: Path | None = None) -> Path:
    if not raw:
        raise ValueError("没有收到图片数据")
    if len(raw) > MAX_IMPORT_IMAGE_BYTES:
        raise ValueError("单张拖入图片不能超过 100MB")
    safe_name = Path(str(filename or "").replace("\\", "/")).name.strip()
    suffix = Path(safe_name).suffix.lower()
    if not safe_name or suffix not in IMAGE_EXTENSIONS:
        raise ValueError("只支持拖入 JPG、PNG、WebP、GIF 或 HEIC 图片")
    folder = Path(target_root or IMPORTED_DIR) / uuid.uuid4().hex
    folder.mkdir(parents=True, exist_ok=False)
    target = folder / safe_name
    target.write_bytes(raw)
    return target


def validate_note_image_count(images: list[Any], require_one: bool = False) -> None:
    if require_one and not images:
        raise PublishError("每条笔记至少需要 1 张图片")
    if len(images) > MAX_NOTE_IMAGES:
        raise PublishError(f"小红书图文最多发布 {MAX_NOTE_IMAGES} 张图片，请从列表移除多余图片后再继续")


def json_response(handler: BaseHTTPRequestHandler, payload: Any, status: int = 200) -> None:
    data = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    handler.wfile.write(data)


def text_response(handler: BaseHTTPRequestHandler, text: str, content_type: str = "text/plain; charset=utf-8") -> None:
    data = text.encode("utf-8")
    handler.send_response(200)
    handler.send_header("Content-Type", content_type)
    handler.send_header("Content-Length", str(len(data)))
    handler.send_header("Cache-Control", "no-cache")  # 防止浏览器缓存旧页面/旧脚本
    handler.end_headers()
    handler.wfile.write(data)


def error_response(handler: BaseHTTPRequestHandler, message: str, status: int = 400, details: Any = None) -> None:
    json_response(handler, {"ok": False, "error": message, "details": details}, status)


def image_files(folder: Path) -> list[Path]:
    files: list[Path] = []
    for p in folder.iterdir():
        if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS:
            # 跳过本软件合成的产物（-logo 后缀 / prepared 压缩副本），避免当素材二次发布
            if p.stem.endswith("-logo") or p.stem.endswith("-xhs") or p.name.startswith(("四宫格_", "九宫格_", "collage-")):
                continue
            files.append(p)
    # 同一文件夹内的图片也按文件名自然顺序（第一个、第二个…），不再按修改时间倒序，
    # 避免编辑某张图后它的位置发生漂移。
    return sorted(files, key=lambda p: natural_key(p.name))


def file_manifest(paths: list[str] | list[Path]) -> list[dict[str, Any]]:
    manifest: list[dict[str, Any]] = []
    for raw in paths:
        p = Path(raw)
        if not p.exists() or not p.is_file():
            continue
        stat = p.stat()
        manifest.append(
            {
                "name": p.name,
                "path": str(p),
                "size": stat.st_size,
                "mtime": int(stat.st_mtime),
            }
        )
    return sorted(manifest, key=lambda item: item["name"])


def material_signature(paths: list[str] | list[Path]) -> str:
    manifest = file_manifest(paths)
    parts = [f"{item['name']}:{item['size']}:{item['mtime']}" for item in manifest]
    return "|".join(parts)


def prepare_images_for_xhs(paths: list[str]) -> tuple[list[str], list[str]]:
    """Return upload-safe image paths without mutating originals."""
    PREPARED_DIR.mkdir(parents=True, exist_ok=True)
    prepared: list[str] = []
    notes: list[str] = []
    for raw in paths:
        p = Path(raw)
        if not p.exists() or not p.is_file():
            raise PublishError(f"发布图片不存在：{p.name}")
        if p.stat().st_size <= MAX_IMAGE_BYTES:
            prepared.append(str(p))
            continue
        source_key = hashlib.sha256(str(p.resolve()).encode()).hexdigest()[:16]
        target = PREPARED_DIR / f"{p.stem}-{source_key}-xhs.jpg"
        max_dims = [2600, 2200, 1800, 1500, 1200]
        for dim in max_dims:
            subprocess.run(
                ["sips", "-s", "format", "jpeg", "-Z", str(dim), str(p), "--out", str(target)],
                text=True,
                capture_output=True,
                timeout=60,
            )
            if target.exists() and target.stat().st_size <= MAX_IMAGE_BYTES:
                prepared.append(str(target))
                notes.append(f"{p.name} 已压缩到 {target.name}")
                break
        else:
            if target.exists():
                prepared.append(str(target))
                notes.append(f"{p.name} 已压缩但仍可能超过15MB，请验收时确认")
            else:
                prepared.append(str(p))
                notes.append(f"{p.name} 超过15MB且压缩失败，已使用原图")
    return prepared, notes


def freeze_payload(payload: dict[str, Any], task_dir: Path | None = None) -> dict[str, Any]:
    """Freeze reviewed image bytes and effects so execution cannot change them."""
    if not payload.get("frozen_images"):
        payload = publishing_resources.resolve_template(payload, account_setting("local_topic_templates", [], payload.get("profile_dir")))
    images = payload.get("images") or []
    if payload.get("frozen_images"):
        verify_frozen_images(payload)
        return payload
    hosted = bool(payload.get("hosted_images"))
    # 图文托管的张数按所选平台的共同上限核对（见 imagefx.render_post），小红书不在目标里时不套用小红书的规则。
    if not hosted:
        validate_note_image_count(images, require_one=True)
    payload = {**payload, "archive_info": make_archive_info(payload)}
    task_dir = task_dir or APP_ROOT / "data" / "tasks" / uuid.uuid4().hex
    task_dir.mkdir(parents=True, exist_ok=True)
    fx = get_fx_params(payload.get("fx_params"), profile_dir=payload.get("profile_dir"))
    fx["output_mode"] = "merge"
    if hosted:
        # 图文托管走独立的加工步骤（水印、Logo、拼图）：任何一步没完成都直接阻止，不退回原图。
        return imagefx.hosted_freeze(payload, task_dir, fx)
    for enabled, path_key in (("logo_enabled", "logo_path"), ("watermark_enabled", "watermark_path")):
        if fx.get(enabled) and not (enabled == "watermark_enabled" and fx.get("watermark_text")) and not Path(fx.get(path_key) or "").is_file():
            raise PublishError("已开启的 LOGO/图片水印文件不存在，请重新选择")
    copied = []
    for index, raw in enumerate(images):
        source = Path(raw)
        if not source.is_file() or source.suffix.lower() not in IMAGE_EXTENSIONS:
            raise PublishError(f"图片不存在或格式不支持：{source.name}")
        if source.suffix.lower() in {".heic", ".heif"}:
            target = task_dir / f"source-{index:02d}.jpg"
            result = subprocess.run(
                ["sips", "-s", "format", "jpeg", "-Z", "2600", str(source), "--out", str(target)],
                text=True,
                capture_output=True,
                timeout=60,
            )
            if result.returncode != 0 or not target.is_file():
                raise PublishError(f"HEIC 图片转换失败：{source.name}")
        else:
            target = task_dir / f"source-{index:02d}{source.suffix.lower()}"
            if source.resolve() != target.resolve():
                shutil.copy2(source, target)
        copied.append(str(target))
    outputs, notes = imagefx.apply_for_publish(copied, fx, task_dir / "rendered")
    if notes:
        raise PublishError("图片处理未完成：" + "；".join(notes))
    outputs, notes = prepare_images_for_xhs(outputs)
    if any("失败" in n or "仍可能" in n for n in notes):
        raise PublishError("图片压缩未完成：" + "；".join(notes))
    final, manifest = [], []
    for index, raw in enumerate(outputs):
        source = Path(raw)
        target = task_dir / f"upload-{index:02d}{source.suffix.lower()}"
        shutil.copy2(source, target)
        from PIL import Image
        with Image.open(target) as image:
            image.verify()
        final.append(str(target))
        manifest.append({"path": str(target), "sha256": hashlib.sha256(target.read_bytes()).hexdigest()})
    return {**payload, "images": final, "source_images": copied, "fx_params": fx, "frozen_images": manifest}


def archive_manifest(folder: Path) -> list[list[Any]]:
    entries = []
    for current, dirs, files in os.walk(folder, followlinks=False):
        base = Path(current)
        for name in sorted(dirs + files):
            path = base / name
            if path.is_symlink():
                raise ValueError("素材组包含符号链接")
            stat = path.stat()
            entries.append([str(path.relative_to(folder)), stat.st_size, stat.st_mtime_ns, path.is_dir()])
        if base == folder and any(name != "AI封面" for name in dirs):
            raise ValueError("素材组包含其他子文件夹")
    return sorted(entries)


def make_archive_info(payload: dict[str, Any]) -> dict[str, Any]:
    if payload.get("material_mode") != "folder":
        return {"skip": "临时或混合选图，不移动原素材"}
    try:
        raw_root = Path(os.path.abspath(os.path.expanduser(str(payload.get("material_root") or ""))))
        root = raw_root.resolve(strict=True)
        raw_folder = Path(os.path.abspath(os.path.expanduser(str(payload.get("folder_path") or ""))))
        raw_folder.relative_to(raw_root)
        folder = raw_folder.resolve(strict=True)
        relative = folder.relative_to(root)
        if not relative.parts or "已发布" in relative.parts or root == Path(root.anchor):
            raise ValueError("素材组不能是根目录或已发布目录")
        if "已发布" in folder.name:
            raise ValueError("素材组已标注已发布")
        for path in [raw_folder, *raw_folder.parents]:
            if path.is_symlink():
                raise ValueError("素材路径包含符号链接")
            if path == raw_root:
                break
        if not folder.is_dir():
            raise ValueError("素材组不存在")
        for image in payload.get("archive_source_images", payload.get("images") or []):
            resolved = Path(image).resolve(strict=True)
            if not resolved.is_relative_to(folder) and not resolved.is_relative_to(PREPARED_DIR.resolve()):
                raise ValueError("图片来自其他文件夹")
        return {"root": str(root), "folder": str(folder), "manifest": archive_manifest(folder)}
    except (OSError, ValueError) as exc:
        return {"skip": f"未自动归档：{exc}"}


def archive_history(history_id: int) -> str:
    try:
        with db_connection() as db:
            row = db.execute("SELECT archive_info, archive_result FROM publish_history WHERE id=?", (history_id,)).fetchone()
        if not row:
            return "记录不存在"
        if row[1] and str(row[1]).startswith(("已归档：", "已标记已发布：")):
            return row[1]
        info = json.loads(row[0] or "{}")
        if info.get("skip"):
            result = info["skip"]
        elif not info.get("root") or not info.get("folder"):
            result = "旧记录没有素材来源快照，未移动"
        else:
            root, folder = Path(info["root"]), Path(info["folder"])
            relative = folder.relative_to(root)
            if not relative.parts or folder.is_symlink() or folder.resolve() != folder or root.resolve() != root:
                raise ValueError("素材路径已变化")
            if archive_manifest(folder) != info.get("manifest"):
                raise ValueError("素材文件夹内容已变化")
            if "已发布" in folder.name:
                result = f"已标记已发布：{folder}"
            else:
                import published_marks
                day = published_marks.today_day()
                # 单条工作台只发小红书，标记按 XHS 追加，日期按北京时间首次确认当天。
                name = material_catalog.marked_name(folder.name, ["xhs"], day=day)
                target = folder.with_name(name)
                suffix = 2
                while target.exists() or target.is_symlink():
                    target = folder.with_name(f"{name}-{suffix}")
                    suffix += 1
                os.rename(folder, target)
                with db_connection() as db:
                    published_marks.init(db)
                    db.execute("""INSERT OR IGNORE INTO published_marks
                        (batch,platform,profile,first_day,first_at,evidence,fingerprint,
                         folder_original,folder_current,rename_state,rename_message)
                        VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                               (f"history:{history_id}", "xhs", active_profile_dir(),
                                published_marks._stamp(day), time.time(), json.dumps({"history_id": history_id}),
                                "", str(folder), str(target), "renamed", "已改名为 " + target.name))
                result = f"已标记已发布：{target}"
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
        result = f"未自动归档：{exc}"
    with db_connection() as db:
        db.execute("UPDATE publish_history SET archive_result=? WHERE id=?", (result, history_id))
    return result


def verify_frozen_images(payload: dict[str, Any]) -> None:
    manifest = payload.get("frozen_images") or []
    if [m["path"] for m in manifest] != payload.get("images"):
        raise PublishError("任务图片清单发生变化，请重新制作")
    for item in manifest:
        path = Path(item["path"])
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != item["sha256"]:
            raise PublishError("已确认的图片已被改动或删除，已停止提交")


def video_count(folder: Path) -> int:
    return sum(1 for p in folder.iterdir() if p.is_file() and p.suffix.lower() in VIDEO_EXTENSIONS)


def infer_model_name(folder_name: str) -> str:
    name = re.sub(r"^\d{4}[-_.年]\d{1,2}[-_.月]\d{1,2}[日]?\s*[-_ ]*", "", folder_name)
    name = re.sub(r"^\d{2,4}[.年-]\d{1,2}(?:[.月-]\d{1,2})?[日]?\s*[-_ ]*", "", name)
    name = re.sub(r"^(模特|演员|艺人)\s*[-_:：]?\s*", "", name)
    name = re.sub(r"^(艺考|演员|模特|艺人)\s*", "", name)
    parts = re.split(r"[-_｜| ]+", name)
    fallback = ""
    for part in parts:
        cleaned = part.strip()
        if cleaned and not fallback:
            fallback = cleaned
        if cleaned and not re.search(r"(棚拍|演员|资料|形象|见组|写真|照片|成片)", cleaned):
            return cleaned[:12]
    return (fallback or folder_name)[:12]


def infer_shooting_date(folder_name: str, today_ref: date | None = None) -> str:
    """Infer a shooting date from common folder names, returning YYYY-MM-DD or empty."""
    today_ref = today_ref or date.today()
    patterns = [
        (r"(20\d{2})[-_.年](\d{1,2})[-_.月](\d{1,2})[日]?", "full"),
        (r"(?<!\d)(\d{2})[-_.年](\d{1,2})[-_.月](\d{1,2})[日]?", "short_year"),
        (r"(?<!\d)(\d{1,2})[.月/-](\d{1,2})[日]?", "month_day"),
    ]
    for pattern, kind in patterns:
        match = re.search(pattern, folder_name)
        if not match:
            continue
        try:
            if kind == "full":
                year, month, day = map(int, match.groups())
            elif kind == "short_year":
                yy, month, day = map(int, match.groups())
                year = 2000 + yy
            else:
                month, day = map(int, match.groups())
                year = today_ref.year
                candidate = date(year, month, day)
                if candidate > today_ref:
                    year -= 1
            return date(year, month, day).isoformat()
        except ValueError:
            continue
    return ""


def infer_shooting_date_from_sources(folder_name: str, image_paths: list[Path], today_ref: date | None = None) -> str:
    """Infer shooting date from folder name, image filename, EXIF/metadata, else 3-5 days before publish day."""
    from_name = infer_shooting_date(folder_name, today_ref)
    if from_name:
        return from_name

    for image_path in image_paths:
        from_file_name = infer_shooting_date(image_path.name, today_ref)
        if from_file_name:
            return from_file_name

    for image_path in image_paths[:5]:
        metadata_date = read_image_capture_date(image_path)
        if metadata_date:
            return metadata_date

    # 兜底：无法识别时，取发布日往前推 3~5 天之间的随机一天
    today_ref = today_ref or date.today()
    return (today_ref - timedelta(days=random.randint(3, 5))).isoformat()


def read_image_capture_date(image_path: Path) -> str:
    """Read camera capture date with macOS metadata; return YYYY-MM-DD or empty."""
    try:
        proc = subprocess.run(
            ["mdls", "-raw", "-name", "kMDItemContentCreationDate", str(image_path)],
            text=True,
            capture_output=True,
            timeout=8,
        )
    except Exception:
        return ""
    raw = proc.stdout.strip()
    if not raw or raw == "(null)":
        return ""
    match = re.search(r"(20\d{2})-(\d{2})-(\d{2})", raw)
    if not match:
        return ""
    return f"{match.group(1)}-{match.group(2)}-{match.group(3)}"


def parse_schedule_window(raw: str) -> dict[str, Any]:
    """Parse labels like '早上 10:00' or '晚上 22:00-24:00'."""
    label = raw.strip()
    matches = re.findall(r"(?<!\d)([01]?\d|2[0-4]):([0-5]\d)(?!\d)", label)
    if not label or not matches:
        raise ValueError("发布时间段需要包含 HH:MM，例如：晚上 22:00-24:00")
    minutes: list[int] = []
    for hour_raw, minute_raw in matches[:2]:
        hour = int(hour_raw)
        minute = int(minute_raw)
        if hour == 24 and minute != 0:
            raise ValueError("24 点只能写成 24:00")
        minutes.append(hour * 60 + minute)
    if len(minutes) == 1:
        return {"label": label, "kind": "fixed", "start": minutes[0], "end": minutes[0]}
    return {"label": label, "kind": "range", "start": minutes[0], "end": minutes[1]}


def normalize_schedule_windows(raw: Any) -> list[str]:
    """Validate and deduplicate the account's common publishing windows."""
    if not isinstance(raw, list):
        raise ValueError("发布时间段列表格式无效")
    windows: list[str] = []
    for index, item in enumerate(raw, 1):
        label = str(item or "").strip()
        if not label:
            continue
        try:
            parse_schedule_window(label)
        except ValueError:
            raise ValueError(f"第 {index} 个发布时间段格式无效，请使用 HH:MM 或 HH:MM-HH:MM") from None
        if label not in windows:
            windows.append(label)
    if not windows:
        raise ValueError("至少保留一个常用发布时间段")
    if len(windows) > 12:
        raise ValueError("最多设置 12 个常用发布时间段")
    return windows


def _datetime_from_day_and_minute(day: date, minute: int) -> datetime:
    if minute >= 24 * 60:
        return datetime.combine(day + timedelta(days=1), dt_time.min)
    return datetime.combine(day, dt_time(hour=minute // 60, minute=minute % 60))


def resolve_schedule_time(raw_window: str, now_ref: datetime | None = None, rng: random.Random | None = None) -> str:
    """Pick the next usable time inside a configured window, precise to minute."""
    now_ref = now_ref or datetime.now()
    rng = rng or random.Random()
    parsed = parse_schedule_window(raw_window)
    start = int(parsed["start"])
    end = int(parsed["end"])

    if parsed["kind"] == "fixed":
        for offset in range(3):
            candidate = _datetime_from_day_and_minute(now_ref.date() + timedelta(days=offset), start)
            if candidate > now_ref:
                return candidate.isoformat(timespec="minutes")
        raise ValueError("没有找到可用的未来发布时间")

    for offset in range(3):
        base_day = now_ref.date() + timedelta(days=offset)
        start_dt = _datetime_from_day_and_minute(base_day, start)
        end_day = base_day if end > start else base_day + timedelta(days=1)
        end_dt = _datetime_from_day_and_minute(end_day, end)
        earliest = max(start_dt, now_ref + timedelta(minutes=1))
        earliest = earliest.replace(second=0, microsecond=0)
        latest = end_dt.replace(second=0, microsecond=0)
        if earliest <= latest:
            span_minutes = int((latest - earliest).total_seconds() // 60)
            selected = earliest + timedelta(minutes=rng.randint(0, span_minutes))
            return selected.isoformat(timespec="minutes")
    raise ValueError("没有找到可用的未来发布时间")


def normalize_schedule_time(raw: str) -> str:
    """Normalize datetime-local/API values to a local minute without seconds."""
    value = str(raw or "").strip().replace(" ", "T")
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("发布时间格式无法识别，请使用 YYYY-MM-DD HH:MM") from exc
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    return parsed.replace(second=0, microsecond=0).isoformat(timespec="minutes")


def reserved_schedule_times(
    profile_dir: str | None = None,
    exclude_job_id: int | None = None,
) -> list[str]:
    """Return future queue slots that still reserve an account's daily capacity."""
    profile = str(profile_dir or active_profile_dir())
    placeholders = ", ".join("?" for _ in QUEUE_RESERVING_STATUSES)
    params: list[Any] = [*QUEUE_RESERVING_STATUSES, profile]
    exclusion = ""
    if exclude_job_id is not None:
        exclusion = " AND id != ?"
        params.append(int(exclude_job_id))
    with db_connection() as db:
        rows = db.execute(
            f"""
            SELECT schedule_time
            FROM publish_jobs
            WHERE status IN ({placeholders})
              AND profile_dir = ?
              AND schedule_time != ''
              {exclusion}
            """,
            params,
        ).fetchall()
    values: list[str] = []
    for row in rows:
        try:
            values.append(normalize_schedule_time(row[0]))
        except ValueError:
            continue
    return values


def _planned_candidates_for_day(
    parsed: dict[str, Any],
    day: date,
    now_ref: datetime,
    rng: random.Random,
    min_lead_minutes: int = 6,
) -> list[datetime]:
    """Build shuffled minute candidates for one calendar window."""
    start = int(parsed["start"])
    end = int(parsed["end"])
    if parsed["kind"] == "fixed":
        candidate = _datetime_from_day_and_minute(day, start)
        # Keep the browser-safety buffer for today's fixed slot. Native XHS
        # scheduling passes a larger lead time; future days retain the exact time.
        if day == now_ref.date():
            return [candidate] if candidate >= now_ref + timedelta(minutes=min_lead_minutes) else []
        return [candidate] if candidate > now_ref else []

    start_dt = _datetime_from_day_and_minute(day, start)
    end_day = day if end > start else day + timedelta(days=1)
    end_dt = _datetime_from_day_and_minute(end_day, end)
    # Treat 24:00 as the end boundary, not as a second slot on the next day.
    latest = end_dt - timedelta(minutes=1) if end == 24 * 60 else end_dt
    earliest = start_dt
    if day == now_ref.date():
        earliest = max(earliest, now_ref + timedelta(minutes=min_lead_minutes))
    earliest = earliest.replace(second=0, microsecond=0)
    latest = latest.replace(second=0, microsecond=0)
    if earliest > latest:
        return []
    span_minutes = int((latest - earliest).total_seconds() // 60)
    offsets = list(range(span_minutes + 1))
    rng.shuffle(offsets)
    return [earliest + timedelta(minutes=offset) for offset in offsets]


def resolve_planned_schedule_time(
    raw_window: str,
    reserved_times: list[str] | None = None,
    profile_dir: str | None = None,
    now_ref: datetime | None = None,
    min_lead_minutes: int = 6,
    enforce_daily_limit: bool = True,
) -> str:
    """Choose a future slot while respecting queued slots and the daily account limit."""
    now_ref = now_ref or datetime.now()
    profile_dir = profile_dir or active_profile_dir()
    if reserved_times is None:
        reserved_list = reserved_schedule_times(profile_dir)
    else:
        reserved_list = []
        for value in reserved_times:
            try:
                reserved_list.append(normalize_schedule_time(str(value)))
            except ValueError:
                continue
    reserved = set(reserved_list)
    daily_limit = max(1, int(account_setting("daily_limit", 3, profile_dir)))
    parsed = parse_schedule_window(raw_window)
    for offset in range(31):
        day = now_ref.date() + timedelta(days=offset)
        reference = now_ref if offset == 0 else datetime.combine(day, dt_time.min) - timedelta(minutes=1)
        candidates = _planned_candidates_for_day(parsed, day, reference, random.SystemRandom(), min_lead_minutes)
        for candidate_dt in candidates:
            candidate = candidate_dt.isoformat(timespec="minutes")
            candidate_day = candidate_dt.date()
            reserved_for_day = sum(1 for value in reserved_list if value[:10] == candidate_day.isoformat())
            if enforce_daily_limit and usage_count_for_day(candidate_day, profile_dir) + reserved_for_day >= daily_limit:
                continue
            if candidate not in reserved:
                return candidate
    raise ValueError("未来 31 天内没有符合每日上限和时间段的可用发布时间")


def validate_explicit_schedule_time(
    raw_time: str,
    profile_dir: str | None = None,
    reserved_times: list[str] | None = None,
    now_ref: datetime | None = None,
    enforce_daily_limit: bool = True,
) -> str:
    """Validate a user-selected slot without silently changing it."""
    normalized = normalize_schedule_time(raw_time)
    now_ref = now_ref or datetime.now()
    selected = datetime.fromisoformat(normalized)
    if selected < now_ref + timedelta(minutes=5):
        raise ValueError("定时发布时间必须至少晚于当前时间 5 分钟")
    profile = profile_dir or active_profile_dir()
    reserved_list = reserved_schedule_times(profile) if reserved_times is None else reserved_times
    normalized_reserved = {normalize_schedule_time(value) for value in reserved_list}
    if normalized in normalized_reserved:
        raise ValueError("这个账号的该发布时间已被队列占用，请换一个时间")
    daily_limit = max(1, int(account_setting("daily_limit", 3, profile)))
    same_day = sum(1 for value in reserved_list if normalize_schedule_time(value)[:10] == normalized[:10])
    if enforce_daily_limit and usage_count_for_day(selected.date(), profile) + same_day >= daily_limit:
        raise ValueError(f"计划日已达到发布上限：{selected.date().isoformat()} {daily_limit}/{daily_limit}")
    return normalized


def resolve_queue_schedule(payload: dict[str, Any], requested_time: str = "") -> str:
    """Resolve a queue slot, preferring a valid requested time and replanning conflicts."""
    profile_dir = str(payload.get("profile_dir") or active_profile_dir())
    reserved = reserved_schedule_times(profile_dir)
    requested = str(requested_time or payload.get("schedule_time") or "").strip()
    # Replanning is opt-in. A missing flag represents a manually selected
    # time, so stale/conflicting requests must be rejected rather than moved.
    auto_schedule = payload.get("schedule_auto") is True
    if requested:
        try:
            return validate_explicit_schedule_time(requested, profile_dir, reserved)
        except ValueError:
            if not auto_schedule:
                raise
    window = str(payload.get("schedule_window") or "").strip()
    if not window:
        raise ValueError("请选择发布时间段，软件才能自动排期")
    return resolve_planned_schedule_time(window, reserved, profile_dir)


def get_folder_history(folder_path: str, signature: str = "") -> tuple[int, str | None]:
    """Return usage for this exact publish folder.

    The source directory is the unit of work. Its contents are intentionally not
    deduplicated across folders because the user has already curated them.
    ``signature`` remains in the signature for compatibility with old callers.
    """
    with db_connection() as db:
        row = db.execute(
            """
            SELECT COUNT(*), MAX(created_at)
            FROM publish_history
            WHERE status IN ('published','scheduled','accepted','reviewing')
              AND folder_path = ?
              AND profile_dir = ?
            """,
            (folder_path, active_profile_dir()),
        ).fetchone()
    return int(row[0] or 0), row[1]


def usage_count_for_day(day: date, profile_dir: str | None = None) -> int:
    """Count platform-accepted jobs scheduled for a calendar day."""
    prefix = day.isoformat()
    with db_connection() as db:
        row = db.execute(
            """
            SELECT COUNT(*)
            FROM publish_history
            WHERE status IN ('published','scheduled','accepted','reviewing')
              AND substr(CASE WHEN schedule_time != '' THEN schedule_time ELSE created_at END, 1, 10) = ?
              AND profile_dir = ?
            """,
            (prefix, profile_dir or active_profile_dir()),
        ).fetchone()
    return int(row[0] or 0)


def today_usage_count() -> int:
    return usage_count_for_day(date.today(), active_profile_dir())


def _calendar_context(root: Path, folder: Path) -> tuple[str, str, list[str], str]:
    """Infer year/month labels from the selected path and its publish unit.

    The selected root may itself be a year or month folder, so inspect the
    absolute folder path for calendar labels while keeping the returned
    hierarchy relative to the selected root.
    """
    relative = folder.relative_to(root) if folder != root else Path(folder.name)
    parts = list(relative.parts)
    year = ""
    month = ""
    path_parts = list(folder.parts)

    def month_number(value: str) -> int | None:
        value = value.rstrip("月")
        if not re.fullmatch(r"0?[1-9]|1[0-2]", value):
            return None
        return int(value)

    for index, part in enumerate(path_parts):
        full = re.search(r"(?<!\d)(20\d{2})[-_.年](\d{1,2})[-_.月]?(?:\d{1,2})?日?(?!\d)", part)
        if full:
            year, month = full.group(1), f"{int(full.group(2)):02d}"
            continue
        year_match = re.fullmatch(r"20\d{2}年?", part)
        if year_match:
            year = re.match(r"20\d{2}", part).group(0)
            if index + 1 < len(path_parts):
                next_month = month_number(path_parts[index + 1])
                if next_month is not None:
                    month = f"{next_month:02d}"
    return str(relative), year, month, parts


def used_media(profile):
    with db_connection() as db:
        return media_ledger.used(db, profile)


def remaining_media_targets(profile, files, targets):
    return media_ledger.available(files, targets, used_media(profile))


def scan_folders(root_path: str, targets=("xhs",), *, keyword="", profile=None) -> list[FolderCandidate]:
    ledger = used_media(profile) if profile else None
    candidates = []
    for group in material_catalog.scan(root_path, targets, kind="image", keyword=keyword):
        images = [Path(p) for p in group["files"] if Path(p).suffix.lower() in IMAGE_EXTENSIONS]
        if ledger:
            images = [p for p in images if media_ledger.available([p], group["targets"], ledger)]
        if not images:
            continue
        name = group["name"]
        relative = group["relative_path"]
        latest = group["latest_mtime"]
        candidates.append(FolderCandidate(
            name=name, path=group["source_folder"], model_name=infer_model_name(name),
            image_count=len(images), video_count=video_count(Path(group["source_folder"])),
            latest_mtime=latest, latest_mtime_label=datetime.fromtimestamp(latest).strftime("%Y-%m-%d %H:%M"),
            shooting_date=infer_shooting_date_from_sources(name, images), published_count=0,
            last_used_at=None, score_reason="按客户归组，优先使用精修图片",
            images=[str(p) for p in images], material_signature="", duplicate_status="not_scored",
            relative_path=relative, year=group["year"], month=group["month"],
            hierarchy=list(Path(relative).parts), display_name=relative,
        ))
    return candidates


FOLDER_ORDER_SEQUENTIAL = "sequential"
FOLDER_ORDER_LATEST = "latest"
FOLDER_ORDER_LATEST_EMPTY = (
    "这个素材文件夹里的内容都已经发过了。请先做二次编辑（P图 / 拼图 / 调色）再发新的内容，"
    "否则平台会把重复素材判成低质量内容。"
)


def folder_order_mode() -> str:
    value = str(db_get_setting("folder_order", FOLDER_ORDER_SEQUENTIAL) or "").strip()
    return FOLDER_ORDER_LATEST if value == FOLDER_ORDER_LATEST else FOLDER_ORDER_SEQUENTIAL


def published_folder_paths(profile_dir: str | None = None) -> set[str]:
    """已经提交过的素材文件夹；最新优先模式要跳过它们，避免重复发同一组。"""
    with db_connection() as db:
        rows = db.execute(
            "SELECT DISTINCT folder_path FROM publish_history WHERE profile_dir=? "
            "AND status IN ('submitting','accepted','scheduled','reviewing','published','unknown')",
            (str(profile_dir or active_profile_dir()),),
        ).fetchall()
    return {str(row[0]) for row in rows if row[0]}


def order_candidates(candidates: list["FolderCandidate"], mode: str, profile_dir: str | None = None) -> list["FolderCandidate"]:
    """顺序模式保持文件夹自然顺序；最新优先只改排序，是否已发由素材记录按平台判断。

    以前最新优先会把整个文件夹从候选里删掉，导致只发了小红书的客户无法再补抖音
    和视频号。现在已用素材由 media_ledger 按平台过滤，这里只负责排序。
    """
    if mode != FOLDER_ORDER_LATEST:
        return list(candidates)
    fresh = sorted(candidates, key=lambda c: (c.latest_mtime or 0, natural_path_key(c.relative_path)), reverse=True)
    return fresh


def scan_publish_units(root_path: str, keyword: str = "", *, profile=None) -> list[FolderCandidate]:
    return scan_folders(root_path, keyword=keyword, profile=profile)


def choose_image_group(images: list[str], max_count: int = MAX_NOTE_IMAGES) -> list[str]:
    selected = images[: max(1, min(int(max_count), MAX_NOTE_IMAGES))]
    return sorted(selected, key=lambda p: natural_key(Path(p).name))


def default_tags(model_name: str, style: str) -> list[str]:
    base = ["演员资料照", "形象照", "见组照", "摄影工作室", "棚拍"]
    if style == "praise":
        base += ["镜头表现力", "上镜"]
    elif style == "professional":
        base += ["演员资料", "职业形象照", "选角资料"]
    elif style == "process":
        base += ["拍摄花絮", "拍摄现场", "道具布置"]
    elif style == "opinion":
        base += ["演员成长", "拍照建议", "资料照怎么拍"]
    elif style == "story":
        base += ["拍摄案例", "客片分享", "写真案例"]
    elif style == "painpoint":
        base += ["资料照怎么拍", "选角", "演员日常"]
    elif style == "knowledge":
        base += ["拍照干货", "资料照拍摄", "试镜准备"]
    elif style == "advantage":
        base += ["工作室日常", "拍摄标准", "棚拍"]
    deduped: list[str] = []
    for tag in base:
        clean = tag.strip().lstrip("#")
        if clean and clean not in deduped:
            deduped.append(clean)
    return deduped[:10]


def generate_copy(payload: dict[str, Any]) -> dict[str, Any]:
    fixed = get_fixed_template()
    if fixed["enabled"] and not payload.get("ignore_fixed_template"):
        return build_fixed_copy(payload.get("folder_name") or "", fixed)
    profile = payload.get('profile_dir') or active_profile_dir()
    settings = get_copy_settings(profile)
    engine = copywriting.engine(sys.modules[__name__], settings, payload.get('copy_engine'))
    if engine in ("auto", "deepseek", "anthropic"):
        try:
            return generate_deepseek_copy({**payload, 'profile_dir': profile, 'strict_ai': True}, settings=settings)
        except PublishError as exc:
            # Auto may fall back, but the interface must explicitly say so.
            if engine == "deepseek":
                raise
            fallback = generate_template_copy(payload)
            fallback["warning"] = f"{exc}；本次使用本地模板"
            return fallback
    return generate_template_copy(payload)


def generate_template_copy(payload: dict[str, Any]) -> dict[str, Any]:
    style = payload.get("style") or "professional"
    model_name = (payload.get("model_name") or "出镜人").strip()
    style_label = COPY_STYLES.get(style, COPY_STYLES["professional"])
    title_map = {
        "praise": f"{model_name}的演员资料照",
        "professional": "演员资料照别只拍漂亮",
        "process": "拍资料照前可以做哪些准备",
        "opinion": "演员资料照到底要不要拍得很大片",
        "story": f"{model_name}的资料照分享",
        "painpoint": "资料照拍得漂亮，为什么还是没回音",
        "knowledge": "演员资料照怎么拍，选角才会多看一眼",
        "advantage": "资料照选片时可以关注什么",
    }
    body_map = {
        "praise": "资料照里，比起追求某一种标准的好看，我更关心人物有没有自己的辨识度。准备拍摄时，可以先想清楚照片的用途，再选择适合自己的造型和表达。让看到照片的人容易认出本人，是一个值得保留的方向。",
        "professional": "演员资料照不是单纯把人拍漂亮，而是让选角老师快速看到一个人的气质、可塑性和镜头可信度。干净的光线、自然的表情、不过度设计的造型，往往比复杂布景更重要。照片要像本人，也要让人愿意多看一眼。",
        "process": "拍资料照前，可以先整理用途、需要的景别和服装搭配。拍摄时不妨给表情和动作留一点调整空间，再根据实际成片挑选。每个人适合的表达不同，不必为了凑齐某种姿势而勉强自己。",
        "opinion": "演员资料照到底要不要拍得很“大片”？我的答案是不一定。真正有效的资料照，应该先让人相信这个演员，再让人记住这个演员。过度精修、过度造型，反而可能削弱真实感和投递时的可信度。",
        "story": "分享一组演员资料照。挑选这类照片时，可以先问自己：它是否适合当前的投递用途，是否容易辨认本人，和其他照片放在一起是否重复。具体怎么选择，还是要回到实际的照片和自己的需求。",
        "painpoint": "投递资料后没有收到反馈，不一定是照片的问题，也可能与角色需求、时间安排等因素有关。能先检查的是：信息是否清楚，照片是否便于辨认本人，风格是否适合这次用途。资料照是沟通的一部分，不能保证投递结果。",
        "knowledge": "拍演员资料照，先想清楚三件事：一是用途，投组照和宣传照的侧重点不同；二是造型，干净比时髦更重要，别让发型和妆面抢掉人物；三是状态，眼神和肩颈放松，照片才耐看。拍摄时多留一点自然表情，比全程硬凹更有说服力。资料照不是作品集，是让人快速认识你的工具。",
        "advantage": "选资料照时，我会建议先看三个问题：人物是否清楚、照片是否像本人、是否适合准备使用的场景。再看看同一组里有没有表达重复的照片。把用途想明白，比单纯追求一张很惊艳的照片更有参考价值。",
    }
    tags = default_tags(model_name, style)
    return {
        "title": title_map.get(style, title_map["professional"])[:20],
        "content": body_map.get(style, body_map["professional"]),
        "tags": tags,
        "style": style,
        "style_label": style_label,
        "ai_used": False,
        "engine": "local-template",
    }


def generate_ai_copy(payload: dict[str, Any]) -> dict[str, Any] | None:
    return generate_deepseek_copy(payload)


def _ssl_context():
    """本机有代理拦截 HTTPS 时，Python 默认证书库会验证失败，改用 certifi。"""
    import ssl

    try:
        import certifi

        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        return ssl.create_default_context()


TEXT_PROVIDER_LABELS = {"deepseek": "DeepSeek", "pptoken": "PPToken"}


def text_model_config(
    profile_dir: str | None = None,
    settings: dict[str, Any] | None = None,
    deepseek_model_override: str | None = None,
) -> dict[str, str]:
    """Resolve the shared AI provider and model configuration."""
    settings = settings if isinstance(settings, dict) else {}
    provider = str(
        settings["text_provider"] if "text_provider" in settings
        else db_get_setting("text_provider", "deepseek")
    ).strip()
    if provider not in TEXT_PROVIDER_LABELS:
        raise PublishError("模型平台无效")
    if provider == "pptoken":
        model = str(
            settings["pptoken_model"] if "pptoken_model" in settings
            else db_get_setting("pptoken_model", "")
        ).strip()
        base = str(
            settings["text_base_url"] if "text_base_url" in settings
            else db_get_setting("text_base_url", "")
        ).strip()
        supplied_key = str(settings.get("pptoken_api_key") or "").strip()
        token = supplied_key or str(db_get_setting("pptoken_api_key", "") or "").strip()
    else:
        configured_model = str(
            settings["deepseek_model"] if "deepseek_model" in settings
            else db_get_setting("deepseek_model", "deepseek-v4-pro")
        ).strip()
        model = str(deepseek_model_override or configured_model).strip()
        base = "https://api.deepseek.com"
        supplied_key = str(settings.get("deepseek_api_key") or "").strip()
        token = supplied_key or str(
            db_get_setting("deepseek_api_key", "") or os.environ.get("DEEPSEEK_API_KEY") or ""
        ).strip()
    return {
        "provider": provider,
        "provider_label": TEXT_PROVIDER_LABELS[provider],
        "model": model,
        "model_label": model,
        "base_url": base,
        "api_key": token,
    }


def public_text_model_config(config: dict[str, str]) -> dict[str, str]:
    return {key: config[key] for key in ("provider", "provider_label", "model", "model_label", "base_url")}


def call_deepseek_json(system: str, prompt: str, timeout: int = 120,
                       profile_dir: str | None = None, model: str | None = None,
                       strict: bool = False, settings: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Call the account-selected OpenAI-compatible JSON model."""
    model_config = text_model_config(profile_dir, settings, deepseek_model_override=model)
    label = model_config["provider_label"]
    token = model_config["api_key"]
    if not token:
        if strict:
            raise PublishError(f"尚未设置 {label} API Key")
        return None
    model = model_config["model"]
    base = model_config["base_url"]
    parsed_url = urllib.parse.urlsplit(base)
    if not model or parsed_url.scheme != "https" or not parsed_url.hostname or parsed_url.username or parsed_url.password or parsed_url.query or parsed_url.fragment:
        if strict:
            raise PublishError(f"请填写 {label} 的 HTTPS API 基础地址和模型名称")
        return None
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ],
        "stream": False,
        "response_format": {"type": "json_object"},
    }
    try:
        req = urllib.request.Request(
            base.rstrip("/") + "/chat/completions",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {token}",
            },
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        text = data["choices"][0]["message"]["content"]
        parsed = json.loads(text)
        if not isinstance(parsed, dict):
            raise ValueError("模型未返回 JSON 对象")
        return parsed
    except Exception as exc:
        status = getattr(exc, "code", None)
        reason = {401: "API Key 无效", 402: "余额不足", 429: "请求过于频繁", 400: "模型或请求参数无效"}.get(status)
        message = f"{label} 调用失败（{reason or ('HTTP ' + str(status) if status else type(exc).__name__)}）"
        print(message)
        if strict:
            raise PublishError(message) from None
        return None


def check_text_model_connection(
    profile_dir: str,
    settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Test either saved account settings or explicit unsaved form values."""
    model_config = text_model_config(profile_dir, settings)
    result = call_deepseek_json(
        '请只返回一个 JSON 对象。',
        '返回 {"ok":true}',
        profile_dir=profile_dir,
        timeout=30,
        strict=True,
        settings=settings,
    )
    if not result or result.get("ok") is not True:
        raise PublishError("模型未返回预期格式，请检查模型是否支持 JSON 输出")
    return {"ok": True, **public_text_model_config(model_config)}


def active_profile_dir() -> str:
    return str(db_get_setting("active_chrome_profile", "Default") or "Default")


def require_active_profile(payload: dict[str, Any] | None = None) -> str:
    """Return the active Chrome profile and reject stale request context."""
    active = active_profile_dir()
    requested = str((payload or {}).get("profile_dir") or "").strip()
    if requested and requested != active:
        raise PublishError("账号已切换，请刷新后再提交当前任务")
    return requested or active


def _profile_setting_key(profile_dir: str | None = None) -> str:
    profile = profile_dir or active_profile_dir()
    return f"account_profile:{profile}"


DEFAULT_COPY_PROMPTS = {
    "generate": "先想清楚这条笔记是拍给谁看的，再从这次拍摄里挑一个最具体的点切入，像跟熟人说话一样把事说明白。关键词只用来理解账号定位，不要堆进正文。写你看到的、你判断的、你不太满意的，别写正确的废话。",
    "regenerate": "信息不变，换一个开头方式和切入角度重写；句式和节奏不要跟上一条重复。",
    "natural": "把书面语改成日常说话，句子长短拉开，删掉客套话、总结句和夸张形容，保留所有真实信息。",
}

# 人味约束单独放在代码里，不随用户提示词覆盖而失效。
COPY_HUMAN_VOICE_RULES = """通用语感参考（与当前类型冲突时以本类型为准）
1. 长短句自然穿插，跟随本类型范本的说话节奏。
2. 不用排比和对仗，不用"不是……而是……""既……又……"这类对称句式。
3. 结尾不升华、不总结、不喊口号、不反问，停在一个具体动作、一句实话或一个画面上就行。
4. 少用抽象大词：质感、氛围感、情绪价值、治愈、记录、定格、拿捏、高级感、满满的、值得被记住。
5. 有真实依据时优先写本次拍摄的具体细节，材料不足时宁可少写，不能编造经历、对话或效果。
6. 标点可以口语化：允许逗号连成一长句、允许破折号、允许句末不打句号，不要每句都收得整整齐齐。
7. 标题不用疑问句套路人，不堆 emoji，不用"｜"硬拼关键词。
8. 禁止这些腔调：你会发现、说到底、稳稳接住、这才是……该有的样子、狠狠、绝了、谁懂啊、姐妹们冲、拿捏住了。"""

COPY_SAMPLES_LIMIT = 5
COPY_SAMPLE_MAX_CHARS = 2000


def get_copy_prompts(profile_dir: str | None = None) -> dict[str, str]:
    saved = db_get_setting(f"copy_prompts:{profile_dir or active_profile_dir()}", {})
    return {key: str(saved.get(key) or value) for key, value in DEFAULT_COPY_PROMPTS.items()} if isinstance(saved, dict) else dict(DEFAULT_COPY_PROMPTS)


def get_copy_samples(profile_dir: str | None = None) -> list[str]:
    raw = db_get_setting(f"copy_samples:{profile_dir or active_profile_dir()}", [])
    if not isinstance(raw, list):
        return []
    samples = [str(item).strip()[:COPY_SAMPLE_MAX_CHARS] for item in raw]
    return [item for item in samples if item][:COPY_SAMPLES_LIMIT]


def save_copy_samples(profile_dir: str, samples: Any) -> list[str]:
    if not isinstance(samples, list):
        raise PublishError("风格样本格式无效")
    cleaned = []
    for item in samples[:COPY_SAMPLES_LIMIT]:
        text = str(item or "").strip()[:COPY_SAMPLE_MAX_CHARS]
        if text:
            cleaned.append(text)
    db_set_setting(f"copy_samples:{profile_dir}", cleaned)
    return cleaned


def copy_samples_block(profile_dir: str | None = None) -> str:
    samples = get_copy_samples(profile_dir)
    if not samples:
        return "【本人以往文案样本】尚未填写。按下面的语感要求写，不要套用任何小红书模板。"
    joined = "\n\n---\n\n".join(samples)
    return "【本人以往真实文案（只模仿语气、用词和断句习惯；不要复用其中的人、事、地点和数据）】\n" + joined


FIXED_TEMPLATE_DEFAULT = {
    "enabled": False,
    "title_prefix": "27届艺考生",
    "content": HOSTED_TEMPLATE["content"],
    "tags": list(HOSTED_TEMPLATE["tags"]),
}
FIXED_TEMPLATE_SEPARATOR = " × "
FOLDER_DATE_PREFIX = re.compile(r"^(?:(?:20)?\d{2}[年._/-])?(?:0?[1-9]|1[0-2])[月._/-](?:0?[1-9]|[12]\d|3[01])(?!\d)[日号]?[-_\s]*")


def get_fixed_template() -> dict[str, Any]:
    saved = db_get_setting("fixed_template", {})
    merged = dict(FIXED_TEMPLATE_DEFAULT)
    if isinstance(saved, dict):
        merged["enabled"] = bool(saved.get("enabled", merged["enabled"]))
        for key in ("title_prefix", "content"):
            value = str(saved.get(key) or "").strip()
            if value:
                merged[key] = value[:40]
        tags = saved.get("tags")
        if isinstance(tags, list):
            cleaned = [str(item).strip().lstrip("#") for item in tags if str(item).strip()]
            if cleaned:
                merged["tags"] = cleaned[:10]
    return merged


def save_fixed_template(raw: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise PublishError("固定模板设置无效")
    merged = get_fixed_template()
    if "enabled" in raw:
        merged["enabled"] = bool(raw["enabled"])
    for key in ("title_prefix", "content"):
        if key in raw:
            merged[key] = str(raw.get(key) or "").strip()[:40]
    if "tags" in raw:
        tags = raw.get("tags")
        if isinstance(tags, str):
            tags = tags.replace("，", ",").replace("、", ",").split(",")
        if not isinstance(tags, list):
            raise PublishError("固定模板话题格式无效")
        merged["tags"] = [str(item).strip().lstrip("#") for item in tags if str(item).strip()][:10]
    if not merged["title_prefix"]:
        raise PublishError("固定模板的标题前缀不能为空")
    if not merged["content"]:
        raise PublishError("固定模板的正文不能为空")
    db_set_setting("fixed_template", merged)
    return get_fixed_template()


def fixed_copy_title(folder_name: str, prefix: str = "") -> str:
    """标题＝前缀×文件夹名；文件夹名开头的日期会先去掉。"""
    name = FOLDER_DATE_PREFIX.sub("", str(folder_name or "").strip()).strip(" -_")
    prefix = str(prefix or get_fixed_template()["title_prefix"]).strip()
    if not name:
        return prefix[:20]
    return f"{prefix}{FIXED_TEMPLATE_SEPARATOR}{name}"[:20]


def build_fixed_copy(folder_name: str, template: dict[str, Any] | None = None) -> dict[str, Any]:
    template = template or get_fixed_template()
    return {
        "title": fixed_copy_title(folder_name, template["title_prefix"]),
        "content": template["content"],
        "tags": list(template["tags"]),
        "style": "professional",
        "style_label": "固定模板",
        "ai_used": False,
        "engine": "fixed-template",
    }


def save_manual_profile(profile_dir: str, values: dict[str, Any]) -> dict[str, Any]:
    profile = dict(get_account_profile(profile_dir) or {})
    for key in ("manual_keywords", "manual_topics", "manual_notes"):
        profile[key] = str(values.get(key) or "").strip()[:10000]
    profile["source_profile"] = profile_dir
    db_set_setting(_profile_setting_key(profile_dir), profile)
    return profile


def get_account_profile(profile_dir: str | None = None) -> dict[str, Any] | None:
    """Read the saved profile for the active Chrome account."""
    raw = db_get_setting(_profile_setting_key(profile_dir), None)
    if raw is None and (profile_dir or active_profile_dir()) == "Default":
        # Migrate the original single-profile setting without losing it.
        raw = db_get_setting("account_profile", None)
    if isinstance(raw, dict) and raw:
        return raw
    return None


def generate_account_profile(
    max_count: int = 20,
    manual_keywords: str = "",
    manual_topics: str = "",
    manual_notes: str = "",
    expected_profile: str | None = None,
    source_mode: str = "recent",
) -> dict[str, Any]:
    """抓取创作平台近 N 条笔记 + 首页数据，交给 DeepSeek 总结为账号画像并保存。"""
    max_count = max(1, min(20, int(max_count)))
    if source_mode not in {"recent", "manual"}:
        raise PublishError("画像资料来源无效")
    manual_present = any((manual_keywords, manual_topics, manual_notes))
    if source_mode == "manual" and not manual_present:
        raise PublishError("请先填写账号关键词、长期话题或账号补充说明")
    source_error = ""
    with BROWSER_LOCK:
        source_profile = active_profile_dir()
        if expected_profile and source_profile != expected_profile:
            raise PublishError("账号已经切换，请在当前账号画像页面重新生成")
        result = {"ok": True, "json": {"success": True}}
        if source_mode == "recent":
            if manual_pending(source_profile):
                raise PublishError("此账号还有待人工提交的发布页，请先确认或放弃，读取笔记会离开该页面")
            try:
                result = run_xhs_cli(["creator-profile", "--max-count", str(max_count)], timeout=300)
            except Exception as exc:
                result = {"ok": False, "json": {}, "stderr": f"{type(exc).__name__}: {exc}"}
    data = result.get("json") or {}
    if not result.get("ok") or not data.get("success"):
        source_error = (data.get("error") or result.get("stderr") or "读取创作平台数据失败")[:300]
    notes = (data.get("notes") or {}).get("notes") or []
    home_text = ((data.get("datacenter") or {}).get("text") or "")[:3000]
    if not notes and not manual_present:
        return {"ok": False, "error": source_error or "未抓取到笔记数据，请填写关键词/话题或先登录创作平台"}
    notes_brief = "\n".join(
        f"- {n.get('title')}（{n.get('time')}）浏览{n.get('views')} 赞{n.get('likes')} 藏{n.get('collects')} 评{n.get('comments')}\n正文：{str(n.get('content') or '未读取')[:1500]}\n话题：{'、'.join(n.get('tags') or []) or '未读取'}"
        for n in notes[:max_count]
    )
    manual_context = f"""
【人工补充信息】
- 关键词：{manual_keywords or '未填写'}
- 常用话题：{manual_topics or '未填写'}
- 账号补充说明：{manual_notes or '未填写'}
""".strip()
    prompt = f"""
请根据以下小红书账号的可用数据，总结一份"账号画像"，用于指导后续文案生成。

【创作平台首页快照】
{home_text}

【近期笔记及数据】
{notes_brief or '未读取到近期笔记，请主要依据人工补充信息生成。'}
仅按实际取得的资料分析。缺少正文或话题时不要声称已理解全部内容，数据不足时不要编造表现规律。

{manual_context}

请输出严格 JSON（不要 Markdown，不要解释）：
{{
  "account_type": "账号类型，如 摄影工作室/个人摄影师",
  "positioning": "一句话账号定位",
  "track": "主赛道（细分到具体业务，如 艺考照/证件照/写真）",
  "audience": "目标受众画像（年龄/身份/需求）",
  "content_style": "内容风格与语气特点（从标题归纳）",
  "best_performing": "数据表现最好的内容类型及规律",
  "topics": ["建议长期使用的话题标签，5-10个，不带#"],
  "avoid": "应该避免的内容或做法"
}}
""".strip()
    model_config = text_model_config(source_profile)
    parsed = call_deepseek_json("你是资深小红书运营分析师，擅长从账号数据中提炼账号定位与内容策略。", prompt, timeout=120, profile_dir=source_profile)
    if not parsed or not parsed.get("positioning"):
        return {"ok": False, "error": "AI 总结画像失败，请重试"}
    detail_success = sum(
        str(note.get("detail_status") or "").lower() in {"complete", "empty", "success"}
        or (not note.get("detail_status") and ("content" in note or "tags" in note))
        for note in notes
    )
    detail_failed = len(notes) - detail_success
    content_success = sum(
        bool(str(note.get("content") or "").strip())
        for note in notes
        if str(note.get("detail_status") or "").lower() in {"complete", "empty", "success"}
        or (not note.get("detail_status") and ("content" in note or "tags" in note))
    )
    topic_success = sum(
        bool(note.get("tags"))
        for note in notes
        if str(note.get("detail_status") or "").lower() in {"complete", "empty", "success"}
        or (not note.get("detail_status") and ("content" in note or "tags" in note))
    )
    if detail_failed:
        detail_messages = list(dict.fromkeys(
            str(note.get("detail_error") or "").strip()
            for note in notes
            if str(note.get("detail_status") or "").lower() == "failed" and str(note.get("detail_error") or "").strip()
        ))
        detail_error = f"{detail_failed} 条笔记详情读取失败"
        if detail_messages:
            detail_error += "：" + "；".join(detail_messages[:2])
        source_error = "；".join(part for part in (source_error, detail_error) if part)[:500]

    parsed["generated_at"] = now_iso()
    parsed["note_count"] = len(notes)
    parsed["source_mode"] = source_mode
    parsed["source_completeness"] = {
        "requested": max_count if source_mode == "recent" else 0,
        "read": len(notes),
        "detail_success": detail_success,
        "detail_failed": detail_failed,
        "content_success": content_success,
        "content_empty": detail_success - content_success,
        "topic_success": topic_success,
        "topic_empty": detail_success - topic_success,
        # Keep the original keys for older frontends and saved profiles.
        "with_content": content_success,
        "with_topics": topic_success,
    }
    parsed["source_profile"] = source_profile
    parsed["ai_provider"] = model_config["provider"]
    parsed["ai_provider_label"] = model_config["provider_label"]
    parsed["ai_model"] = model_config["model"]
    parsed["manual_keywords"] = manual_keywords or "、".join(str(parsed.get(key) or "") for key in ("positioning", "track", "audience") if parsed.get(key))
    parsed["manual_topics"] = manual_topics or "、".join(parsed.get("topics") or [])
    parsed["manual_notes"] = manual_notes
    parsed["source_notes"] = notes[:max_count]
    if source_error:
        parsed["source_error"] = source_error
    db_set_setting(_profile_setting_key(source_profile), parsed)
    return {
        "ok": True,
        "profile": parsed,
        "source_notes": notes[:max_count],
        "source_error": source_error,
        "profile_dir": source_profile,
    }


def profile_prompt_block(profile_dir: str | None = None) -> str:
    """把账号画像转成 prompt 片段，注入文案生成；没有画像时返回空串。"""
    profile = get_account_profile(profile_dir)
    facts=('positioning','track','audience','content_style','best_performing','avoid','manual_keywords','manual_topics','manual_notes','topics')
    if not profile or not any(profile.get(key) for key in facts):
        return ""
    topics = "、".join(str(t) for t in (profile.get("topics") or [])[:10])
    return f"""
【账号画像，遵循事实和禁忌，写法以当前文案类型为准】
- 账号定位：{profile.get('positioning', '')}
- 主赛道：{profile.get('track', '')}
- 目标受众：{profile.get('audience', '')}
- 内容风格：{profile.get('content_style', '')}
- 表现好的规律：{profile.get('best_performing', '')}
- 推荐话题：{topics}
- 避免：{profile.get('avoid', '')}
- 手动关键词：{profile.get('manual_keywords', '')}
- 手动话题：{profile.get('manual_topics', '')}
- 用户补充：{profile.get('manual_notes', '')}
""".strip()


def _validated_copy(
    parsed: dict[str, Any] | None,
    payload: dict[str, Any],
    model_config: dict[str, str],
) -> dict[str, Any]:
    provider_label = model_config["provider_label"]
    if not isinstance(parsed, dict):
        raise PublishError(f"{provider_label} 未返回有效文案")
    title = str(parsed.get("title") or "").strip()
    content = str(parsed.get("content") or "").strip()
    tags = payload.get("tags", [])
    if not isinstance(tags, list):
        raise PublishError(f"{provider_label} 话题格式无效")
    if not title or not content or len(title) > 20 or len(content) > 1000:
        raise PublishError(f"{provider_label} 文案为空或超出字数限制，请重新生成")
    style = payload.get("style") or "professional"
    return {"title": title, "content": content, "tags": tags, "style": style,
            "style_label": COPY_STYLES.get(style, COPY_STYLES["professional"]),
            "ai_used": True,
            "engine": f'{provider_label} · {model_config["model"]}',
            "provider": model_config["provider"],
            "provider_label": provider_label,
            "model": model_config["model"]}


def get_copy_settings(profile_dir=None):
    return copywriting.load(sys.modules[__name__], profile_dir or active_profile_dir())


def copy_model_config(profile_dir, settings=None, override=None):
    options = copywriting.model_options(settings or get_copy_settings(profile_dir))
    return text_model_config(profile_dir, options, deepseek_model_override=None if options else override)


def text_copy_request(payload, settings, *, execute=True, polish=False):
    profile = payload['profile_dir']
    config = copy_model_config(profile, settings, str(payload.get('deepseek_model') or '') or None)
    preview = copywriting.compose(sys.modules[__name__], profile, payload, settings, config, polish=polish)
    if not execute:
        return preview, None
    # Freeze the resolved provider, endpoint and model for this request only.
    provider = config['provider']
    resolved = {'text_provider': provider, provider + '_model': config['model'],
                'text_base_url': config['base_url'], provider + '_api_key': config['api_key']}
    parsed = call_deepseek_json(preview['system'], preview['prompt'], timeout=90,
                                profile_dir=profile, settings=resolved, strict=True)
    return preview, _validated_copy(parsed, payload, config)


def generate_deepseek_copy(payload: dict[str, Any], *, settings=None) -> dict[str, Any] | None:
    profile = payload.get('profile_dir') or active_profile_dir()
    try:
        _, result = text_copy_request({**payload, 'profile_dir': profile}, settings or get_copy_settings(profile))
        return result
    except PublishError:
        if payload.get('strict_ai'):
            raise
        return None


def polish_copy(payload: dict[str, Any]) -> dict[str, Any]:
    profile = payload.get('profile_dir') or active_profile_dir()
    _, result = text_copy_request({**payload, 'profile_dir': profile}, get_copy_settings(profile), polish=True)
    return result


def copy_editor_action(path, payload):
    app = sys.modules[__name__]
    if not isinstance(payload.get('profile_dir'), str) or not payload['profile_dir'].strip():
        raise ValueError('请选择当前账号')
    profile = require_active_profile(payload)
    save = path == '/api/copy/settings'
    settings = copywriting.update(app, profile, payload, persist=save)
    if save:
        return copywriting.editor_data(app, profile, settings)
    # Trial/preview never save settings, modify the draft, or enqueue a publication.
    request = {key: payload[key] for key in ('style', 'model_name', 'notes', 'tags', 'files') if key in payload}
    request['profile_dir'] = profile
    execute = path == '/api/copy/trial'
    if payload.get('use_vision') is True:
        request['platform'] = 'xhs'
        preview, result = vision_service.vision_request(app, request, settings, execute=execute)
    elif copywriting.engine(app, settings) == 'local':
        preview = dict(style=request['style'], engine='local', provider='本地模板', model='', system='',
                       prompt='当前策略仅使用本地模板，不会发送提示词或调用模型。',
                       mode='none', sample_source='none', sample_count=0)
        result = generate_template_copy(request) if execute else None
    else:
        preview, result = text_copy_request(request, settings, execute=execute)
    return {'ok': True, 'profile_dir': profile, 'preview': preview, **({'copy': result} if execute else {})}


def run_xhs_cli(args: list[str], timeout: int = 180, extra_env: dict[str, str] | None = None) -> dict[str, Any]:
    bundled_python = APP_ROOT / ".venv" / "bin" / "python"
    if bundled_python.exists():
        prefix = [str(bundled_python)]
    elif shutil.which("uv"):
        prefix = ["uv", "run", "python"]
    else:
        prefix = [sys.executable]
    cmd = [*prefix, str(XHS_SKILL_DIR / "scripts" / "cli.py"), *args]
    started = time.monotonic()
    with BROWSER_LOCK:
        client = select_profile_connection()
        proc = subprocess.run(
            cmd,
            env={**os.environ, "XHS_BRIDGE_CLIENT": client,
                 "XHS_PACE": json.dumps(human_pace.config(sys.modules[__name__]), ensure_ascii=False),
                 **(extra_env or {})},
            cwd=XHS_SKILL_DIR,
            text=True,
            capture_output=True,
            timeout=timeout,
        )
    stdout = proc.stdout.strip()
    stderr = proc.stderr.strip()
    elapsed = round(time.monotonic() - started, 2)
    if args and args[0] == "fill-publish":
        log_path = APP_ROOT / "data" / "publish-fill.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        with log_path.open("a", encoding="utf-8") as log_file:
            log_file.write(f"\n[{now_iso()}] fill-publish {elapsed}s code={proc.returncode}\n{stderr}\n")
    parsed: Any = None
    if stdout:
        try:
            parsed = json.loads(stdout)
        except json.JSONDecodeError:
            for line in reversed(stdout.splitlines()):
                line = line.strip()
                if not line.startswith("{"):
                    continue
                try:
                    parsed = json.loads(line)
                    break
                except json.JSONDecodeError:
                    continue
    return {
        "ok": proc.returncode == 0,
        "code": proc.returncode,
        "stdout": stdout,
        "stderr": stderr,
        "json": parsed,
        "elapsed_seconds": elapsed,
    }


MOMENTS_DIR = APP_ROOT / "moments"


def run_moments_cli(payload: dict[str, Any], timeout: int = 240) -> dict[str, Any]:
    """调用朋友圈引擎：payload 写入临时文件 → node cli.js --payload → 解析 RESULT_JSON 行。"""
    payload_file = Path(tempfile.gettempdir()) / f"moments-payload-{int(time.time())}.json"
    payload_file.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    try:
        proc = subprocess.run(
            ["node", "cli.js", "--payload", str(payload_file)],
            cwd=MOMENTS_DIR,
            text=True,
            capture_output=True,
            timeout=timeout,
        )
    finally:
        payload_file.unlink(missing_ok=True)
    parsed: Any = None
    marker = proc.stdout.rfind("RESULT_JSON:")
    if marker >= 0:
        try:
            parsed = json.loads(proc.stdout[marker + len("RESULT_JSON:"):].strip())
        except json.JSONDecodeError:
            pass
    return {
        "ok": proc.returncode == 0 and bool(parsed and parsed.get("ok")),
        "code": proc.returncode,
        "stdout": proc.stdout.strip(),
        "stderr": proc.stderr.strip(),
        "json": parsed,
    }


def content_warnings(payload: dict[str, Any]) -> list[str]:
    warnings: list[str] = []
    title = (payload.get("title") or "").strip()
    content = (payload.get("content") or "").strip()
    tags = [str(t).strip().lstrip("#") for t in payload.get("tags") or [] if str(t).strip()]
    schedule_time = (payload.get("schedule_time") or "").strip()
    if len(title) > 20:
        warnings.append("标题超过小红书 20 字限制")
    if len(tags) > 10:
        warnings.append("话题超过 10 个，将截取前 10 个")
    if schedule_time:
        try:
            scheduled_at = datetime.fromisoformat(schedule_time)
            if scheduled_at <= datetime.now():
                warnings.append("定时发布时间早于当前时间，请改为未来时间")
        except ValueError:
            warnings.append("定时发布时间格式无法识别")
    return warnings


def record_history(payload: dict[str, Any], status: str, warnings: list[str] | None = None) -> int:
    image_paths = payload.get("images") or []
    manifest = file_manifest(image_paths)
    signature = material_signature(image_paths)
    with db_connection() as db:
        cur = db.execute(
            """
            INSERT INTO publish_history (
                platform, folder_path, folder_name, image_paths, title, content, tags,
                copy_style, model_name, album, location, original, visibility, status, created_at,
                image_manifest, material_signature, schedule_time, schedule_window,
                topic_template, shooting_date, shooting_location, warnings, profile_dir, archive_info, work_tab_id
            ) VALUES (
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?
            )
            """,
            (
                "xhs",
                payload.get("folder_path") or "",
                payload.get("folder_name") or "",
                json.dumps(image_paths, ensure_ascii=False),
                payload.get("title") or "",
                payload.get("content") or "",
                json.dumps(payload.get("tags") or [], ensure_ascii=False),
                payload.get("style") or "",
                payload.get("model_name") or "",
                payload.get("album") or "",
                payload.get("location") or "",
                1 if payload.get("original", True) else 0,
                payload.get("visibility") or "公开可见",
                status,
                now_iso(),
                json.dumps(manifest, ensure_ascii=False),
                signature,
                payload.get("schedule_time") or "",
                payload.get("schedule_window") or "",
                payload.get("topic_template") or "",
                payload.get("shooting_date") or "",
                payload.get("shooting_location") or payload.get("location") or "",
                json.dumps(warnings or [], ensure_ascii=False),
                payload.get("profile_dir") or active_profile_dir(),
                json.dumps(payload.get("archive_info") or {}, ensure_ascii=False),
                payload.get("work_tab_id"),
            ),
        )
        db.commit()
        return int(cur.lastrowid)


def history_rows(limit: int = 50, profile_dir: str | None = None) -> list[dict[str, Any]]:
    with db_connection() as db:
        db.row_factory = sqlite3.Row
        if profile_dir:
            rows = db.execute(
                "SELECT * FROM publish_history WHERE profile_dir = ? ORDER BY id DESC LIMIT ?",
                (profile_dir, limit),
            ).fetchall()
        else:
            rows = db.execute(
                "SELECT * FROM publish_history ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
    result = []
    for row in rows:
        item = dict(row)
        for key in ("image_paths", "tags", "image_manifest", "warnings"):
            try:
                item[key] = json.loads(item[key])
            except Exception:
                pass
        result.append(item)
    return result


def _job_key(payload: dict[str, Any], schedule_time: str, profile_dir: str) -> str:
    material = {
        "profile_dir": profile_dir,
        "schedule_time": schedule_time,
        "folder_path": payload.get("folder_path") or "",
        "title": payload.get("title") or "",
        "content": payload.get("content") or "",
        "images": payload.get("images") or [],
    }
    raw = json.dumps(material, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def queue_rows(limit: int = 100, profile_dir: str | None = None) -> list[dict[str, Any]]:
    with db_connection() as db:
        db.row_factory = sqlite3.Row
        if profile_dir:
            rows = db.execute(
                """SELECT jobs.*, history.status AS history_status, history.archive_result
                   FROM (SELECT * FROM publish_jobs WHERE profile_dir = ? ORDER BY id DESC LIMIT ?) AS jobs
                   LEFT JOIN publish_history AS history ON history.id = jobs.history_id
                   ORDER BY jobs.id ASC""",
                (profile_dir, limit),
            ).fetchall()
        else:
            rows = db.execute(
                """SELECT jobs.*, history.status AS history_status, history.archive_result
                   FROM (SELECT * FROM publish_jobs ORDER BY id DESC LIMIT ?) AS jobs
                   LEFT JOIN publish_history AS history ON history.id = jobs.history_id
                   ORDER BY jobs.id ASC""",
                (limit,),
            ).fetchall()
    result: list[dict[str, Any]] = []
    for row in rows:
        item = dict(row)
        try:
            item["payload"] = json.loads(item["payload"])
        except Exception:
            item["payload"] = {}
        item["done"] = item["status"] == "submitted"
        result.append(item)
    return result


def enqueue_job(payload: dict[str, Any], schedule_time: str, status: str = "queued") -> dict[str, Any]:
    profile_dir = str(payload.get("profile_dir") or active_profile_dir())
    schedule_time = "" if payload.get("publish_mode") == "immediate" else normalize_schedule_time(schedule_time)
    payload = {**payload, "schedule_time": schedule_time, "profile_dir": profile_dir}
    key = _job_key(payload, schedule_time, profile_dir)
    created = now_iso()
    with db_connection() as db:
        db.row_factory = sqlite3.Row
        existing = db.execute("SELECT * FROM publish_jobs WHERE job_key = ?", (key,)).fetchone()
        if existing:
            row = dict(existing)
        else:
            cur = db.execute(
                """
                INSERT INTO publish_jobs(
                    job_key, payload, schedule_time, profile_dir, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (key, json.dumps(payload, ensure_ascii=False), schedule_time, profile_dir, status, created, created),
            )
            row = dict(db.execute("SELECT * FROM publish_jobs WHERE id = ?", (cur.lastrowid,)).fetchone())
        db.commit()
    try:
        row["payload"] = json.loads(row["payload"])
    except Exception:
        row["payload"] = payload
    row["done"] = row["status"] == "submitted"
    return row


def update_job(job_id: int, **fields: Any) -> None:
    allowed = {
        "status",
        "history_id",
        "attempts",
        "last_error",
        "updated_at",
        "started_at",
        "completed_at",
    }
    fields = {key: value for key, value in fields.items() if key in allowed}
    if not fields:
        return
    fields.setdefault("updated_at", now_iso())
    assignments = ", ".join(f"{key} = ?" for key in fields)
    with db_connection() as db:
        db.execute(
            f"UPDATE publish_jobs SET {assignments} WHERE id = ?",
            (*fields.values(), int(job_id)),
        )
        db.commit()


def claim_next_job(respect_account_queue: bool = False) -> dict[str, Any] | None:
    with db_connection() as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        sql = "SELECT * FROM publish_jobs WHERE status='queued' AND COALESCE(json_extract(payload,'$.submit_after'),'')<=?"
        params: list[Any] = [now_iso()]
        if respect_account_queue:
            sql += """ AND (
                COALESCE(json_extract(payload,'$.automation'),0)=1
                OR EXISTS (
                    SELECT 1 FROM settings AS enabled
                    WHERE enabled.key = 'queue_enabled:' || publish_jobs.profile_dir
                      AND COALESCE(json_extract(enabled.value,'$'),0)=1
                )
            )"""
        sql += " ORDER BY id ASC LIMIT 1"
        row = db.execute(sql, params).fetchone()
        if not row:
            db.commit()
            return None
        now = now_iso()
        db.execute(
            "UPDATE publish_jobs SET status = 'submitting', attempts = attempts + 1, started_at = ?, updated_at = ? WHERE id = ?",
            (now, now, row["id"]),
        )
        db.commit()
    item = dict(row)
    item["attempts"] = int(item.get("attempts") or 0) + 1
    item["status"] = "submitting"
    item["payload"] = json.loads(item["payload"])
    return item


def bridge_client(profile_dir: str | None = None) -> str:
    return str(db_get_setting(f"profile_bridge_client:{profile_dir or active_profile_dir()}", "") or "")


def manual_pending(profile_dir: str | None = None) -> dict[str, Any] | None:
    value = db_get_setting(f"manual_pending:{profile_dir or active_profile_dir()}")
    return value if isinstance(value, dict) and value.get("history_id") else None


def clear_manual_pending(history_id: int, profile_dir: str) -> None:
    pending = manual_pending(profile_dir)
    if pending and int(pending["history_id"]) == history_id:
        db_set_setting(f"manual_pending:{profile_dir}", None)


def sync_publishing_resources(profile_dir: str) -> dict[str, Any]:
    with BROWSER_LOCK:
        if profile_dir != active_profile_dir():
            raise PublishError("账号已切换，请重新同步")
        try:
            client = select_profile_connection(profile_dir)
            target = {"profile_dir":profile_dir, "expected_user_id":account_identity(profile_dir).get("user_id"),
                      "expected_client":client}
            check_task_identity(target)
            result = publishing_resources.read_resources(XHS_SKILL_DIR,client=client)
            check_task_identity(target)
        except Exception as exc:
            message = str(exc)[:500]
            result = {
                "templates": [],
                "albums": [],
                "status": {
                    "templates": {"ok": False, "count": 0, "topics_complete": False, "message": message},
                    "albums": {"ok": False, "count": 0, "message": message},
                },
                "errors": [message],
            }
        old = db_get_setting(f"publishing_resources:{profile_dir}", {})
        old = old if isinstance(old, dict) else {}
        checked_at = now_iso()
        status = result.get("status") if isinstance(result.get("status"), dict) else {}
        # A failed read preserves the last confirmed list; a successful empty
        # read deliberately replaces stale data with an empty list.
        saved = {
            **old,
            "profile_dir": profile_dir,
            "checked_at": checked_at,
            "status": status,
            "errors": list(result.get("errors") or []),
        }
        successful = []
        for key in ("templates", "albums"):
            resource_status = status.get(key) if isinstance(status.get(key), dict) else {}
            if resource_status.get("ok") is True:
                saved[key] = list(result.get(key) or [])
                saved[f"{key}_synced_at"] = checked_at
                successful.append(key)
        saved["ok"] = len(successful) == 2
        saved["partial"] = bool(successful) and len(successful) != 2
        if saved["ok"]:
            saved["synced_at"] = checked_at
        db_set_setting(f"publishing_resources:{profile_dir}", saved)
        return saved


def _select_profile_connection(profile_dir: str | None = None) -> tuple[str, bool]:
    """A selected or sole extension is not proof of Chrome profile ownership."""
    target = profile_dir or active_profile_dir()
    client = bridge_client(target)
    if not client:
        raise PublishError(f"Chrome「{target}」尚未绑定扩展，请在账号菜单点选此资料进行配对")
    try:
        browser_profiles.ensure_server(XHS_SKILL_DIR)
        browser_profiles.select(client)
    except Exception:
        raise PublishError(f"Chrome「{target}」的原扩展没有连接，请打开对应资料并核对扩展版本") from None
    return client, True


def select_profile_connection(profile_dir: str | None = None) -> str:
    return _select_profile_connection(profile_dir)[0]


def switch_chrome_profile(profile_dir: str, *, allow_pair: bool = True) -> dict[str, Any]:
    """Pair/select exactly one extension, retaining other Chrome windows."""
    profile_dir = str(profile_dir or "Default").strip()
    if profile_dir not in {p["dir"] for p in chrome_profiles()}:
        raise PublishError(f"未知浏览器账号目录：{profile_dir}")
    with BROWSER_LOCK:
        if not allow_pair and active_profile_dir() != profile_dir:
            raise PublishError("当前工作室已切换，后台任务已暂停，请切回原工作室后核对")
        try:
            browser_profiles.ensure_server(XHS_SKILL_DIR)
            paired = False
            try:
                client = select_profile_connection(profile_dir)
            except Exception:
                if not allow_pair:
                    raise PublishError(f"Chrome「{profile_dir}」未连接，请在工作台连接该账号后继续")
                client = browser_profiles.pair(profile_dir, XHS_SKILL_DIR)
                paired = True
            # Even explicit pairing never changes a saved operator or borrows another workspace.
            with db_connection() as db:
                if any(json.loads(row[0]) == client for row in db.execute(
                        "SELECT value FROM settings WHERE key LIKE 'profile_bridge_client:%' AND key<>?",
                        (f"profile_bridge_client:{profile_dir}",))):
                    raise PublishError("该扩展已属于其他工作室，请核对 Chrome 用户资料")
            identity = verified_profile_identity(profile_dir, client)
        except Exception as exc:
            old_client = bridge_client()
            if old_client:
                try:
                    browser_profiles.select(old_client)
                except Exception:
                    pass
            raise PublishError(str(exc)) from None
        # 只有账号核对通过才落库，避免把一个没登录的用户资料记成已绑定。
        if paired:
            db_set_setting(f"profile_bridge_client:{profile_dir}", client)
        if allow_pair:
            db_set_setting("active_chrome_profile", profile_dir)
        db_set_setting(f"account_identity:{profile_dir}", {**identity, "checked_at": now_iso(), "live": True})
    return {"ready": True, "profile": profile_dir, "login": {"ok": True}, "client": client}


WORKBENCH_URL = "http://127.0.0.1:5818/"


def focus_account_workspace(profile_dir: str, client_id: str | None = None) -> dict[str, Any]:
    """在刚切换到的 Chrome 用户资料里打开并聚焦工作台页面。"""
    url = f"{WORKBENCH_URL}?profile={urllib.parse.quote(profile_dir)}"
    try:
        browser_profiles.open_app_tab(url, client_id)
        return {"ok": True, "url": url}
    except Exception as exc:
        return {"ok": False, "url": url, "error": str(exc)[:200]}


def minimize_previous_window(client_id: str) -> dict[str, Any]:
    """最小化切换前那个 Chrome 用户资料的窗口，不影响其它窗口。"""
    if not client_id:
        return {"ok": False, "reason": "旧账号未绑定扩展，未自动最小化"}
    try:
        browser_profiles.minimize_window(client_id)
        return {"ok": True}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:200]}


def pace_environment() -> dict[str, str]:
    """把发布节奏设置传给填页子进程。"""
    try:
        low = float(db_get_setting("pace_min", 40) or 40)
        high = float(db_get_setting("pace_max", 90) or 90)
        cap = float(db_get_setting("pace_cap", 0) or 0)
    except (TypeError, ValueError):
        low, high, cap = 40.0, 90.0, 0.0
    low = max(15.0, min(low, 600.0))
    high = max(low, min(high, 900.0))
    return {
        "XHS_PACE_MIN": str(low),
        "XHS_PACE_MAX": str(high),
        "XHS_PACE_CAP": str(max(0.0, cap)),
        "XHS_PACE_TEST": "1" if db_get_setting("pace_test", False) else "0",
    }


def _automatic_plan(profile: str) -> bool:
    """该账号组的小红书计划是否处于“全自动提交”模式。"""
    with db_connection() as db:
        row = db.execute("SELECT json_extract(config,'$.mode') FROM automation_plans WHERE profile_dir=?", (profile,)).fetchone()
    return bool(row and row[0] == "automatic")


def _ensure_xhs_not_halted(profile: str) -> None:
    """停发中的小红书不碰发布页：旧版填表、单条提交和最终点击前都先查停发保护。"""
    try:
        publish_guard.ensure_allowed(sys.modules[__name__], profile, "xhs")
    except publish_guard.Halted as exc:
        raise PublishError(str(exc)) from exc


def prepare_publish(payload: dict[str, Any], reservation_job_id: int | None = None) -> dict[str, Any]:
    """Fill the XHS page and persist a prefilled history row, without clicking submit."""
    profile_dir = str(payload.get("profile_dir") or active_profile_dir())
    _ensure_xhs_not_halted(profile_dir)
    # 每日发布上限只约束全自动托管；人工单条和人工确认后的批量队列由用户
    # 自己决定发多少条，软件不额外拦截，最终由小红书官方定时发布执行。
    manual = not payload.get("automation") or bool(payload.get("manual_review"))
    if manual_pending(profile_dir):
        raise PublishError("当前账号还有待人工确认的发布页面，请先确认已发布或放弃待确认记录，避免覆盖")
    if not payload.get("frozen_images"):
        payload = publishing_resources.resolve_template(payload, account_setting("local_topic_templates", [], profile_dir))
        payload = {**payload, "archive_info": make_archive_info(payload)}
    title = (payload.get("title") or "").strip()
    content = (payload.get("content") or "").strip()
    images = payload.get("images") or []
    tags = [str(t).strip().lstrip("#") for t in payload.get("tags") or [] if str(t).strip()]
    if not title or not content or not images:
        raise PublishError("标题、正文和图片不能为空")
    if len(title) > 20 or len(content) > 1000:
        raise PublishError("标题最多 20 字、正文最多 1000 字，请修改后再发布")
    validate_note_image_count(images, require_one=True)

    # Load reservations once and exclude the queue row currently being
    # submitted. Otherwise a retry would count its own slot twice and could
    # incorrectly trip the daily limit or force an unnecessary replan.
    reserved = reserved_schedule_times(profile_dir, exclude_job_id=reservation_job_id)
    if payload.get("publish_mode")=="immediate" and payload.get("schedule_time"):
        raise PublishError("立即发布与已有定时冲突，请重新核对")
    schedule_time = "" if payload.get("publish_mode") == "immediate" else str(payload.get("schedule_time") or "").strip()
    if schedule_time:
        schedule_time = schedule_minute(schedule_time)
    if payload.get("publish_mode") == "scheduled" and not schedule_time:
        try:
            schedule_time = resolve_planned_schedule_time(
                str(payload.get("schedule_window") or ""),
                reserved_times=reserved,
                profile_dir=profile_dir,
                enforce_daily_limit=not manual,
            )
        except ValueError as exc:
            raise PublishError(str(exc)) from exc
        payload = {**payload, "schedule_time": schedule_time}
    elif schedule_time:
        try:
            schedule_time = validate_explicit_schedule_time(
                schedule_time,
                profile_dir=profile_dir,
                reserved_times=reserved,
                enforce_daily_limit=not manual,
            )
        except ValueError as exc:
            # A suggested slot may be replanned, but a manually entered slot
            # must fail loudly instead of silently changing the user's choice.
            if payload.get("schedule_auto") is True:
                try:
                    schedule_time = resolve_planned_schedule_time(
                        str(payload.get("schedule_window") or ""),
                        reserved_times=reserved,
                        profile_dir=profile_dir,
                        enforce_daily_limit=not manual,
                    )
                except ValueError as replanning_exc:
                    raise PublishError(str(replanning_exc)) from replanning_exc
            else:
                raise PublishError(str(exc)) from exc
        payload = {**payload, "schedule_time": schedule_time}
    elif payload.get("publish_mode") == "immediate":
        payload = {**payload, "schedule_time": ""}

    daily_limit = int(account_setting("daily_limit", 3, payload.get("profile_dir")))
    if payload.get("automation") and AUTOMATION:
        daily_limit = int(AUTOMATION.get_plan(payload["profile_dir"])["config"]["daily_count"])
    try:
        scheduled_day = date.fromisoformat((schedule_time or date.today().isoformat())[:10])
    except ValueError:
        scheduled_day = date.today()
    usage = usage_count_for_day(scheduled_day, profile_dir)
    reserved_for_day = sum(1 for value in reserved if value[:10] == scheduled_day.isoformat())
    if not manual and usage + reserved_for_day >= daily_limit:
        raise PublishError(f"计划日已达到发布上限：{scheduled_day.isoformat()} {usage}/{daily_limit}")

    if payload.get("frozen_images"):
        verify_frozen_images(payload)
        upload_images, image_notes, fx_notes = images, [], []
    else:
        fx_params = get_fx_params(payload.get("fx_params"), profile_dir=profile_dir)
        fx_images, fx_notes = imagefx.apply_for_publish(images, fx_params, PREPARED_DIR)
        upload_images, image_notes = prepare_images_for_xhs(fx_images)
    if not upload_images:
        raise PublishError("发布图片缺失，请重新选择完整素材")
    client = select_profile_connection(profile_dir)
    if payload.get("expected_client") and client != payload["expected_client"]:
        raise PublishError("工作室 Chrome 配对已变化，未操作草稿")
    payload = {**payload, "expected_client": client, "profile_dir":profile_dir,
               "expected_user_id":payload.get("expected_user_id") or account_identity(profile_dir).get("user_id")}
    check_task_identity(payload)
    warnings = content_warnings({**payload, "tags": tags[:10]}) + image_notes + fx_notes
    title_path = ""
    content_path = ""
    try:
        with tempfile.NamedTemporaryFile("w", suffix="-xhs-title.txt", encoding="utf-8", delete=False) as title_file:
            title_file.write(title)
            title_path = title_file.name
        with tempfile.NamedTemporaryFile("w", suffix="-xhs-content.txt", encoding="utf-8", delete=False) as content_file:
            content_file.write(content)
            content_path = content_file.name
        args = [
            "fill-publish",
            "--title-file",
            title_path,
            "--content-file",
            content_path,
            "--images",
            *upload_images,
        ]
        if tags:
            args += ["--tags", *tags[:10]]
        if payload.get("original", True):
            args.append("--original")
        args += ["--visibility", payload.get("visibility") or "公开可见"]
        if payload.get("album"):
            args += ["--album", str(payload.get("album"))]
        if payload.get("location"):
            args += ["--location", str(payload.get("location"))]
        if payload.get("topic_template"):
            args += ["--topic-template", str(payload.get("topic_template"))]
        if schedule_time:
            args += ["--schedule-at", schedule_time]
        legacy_source = "declaration" not in payload
        if legacy_source and payload.get("shooting_date"):
            args += ["--shooting-date", str(payload.get("shooting_date"))]
        shooting_location = payload.get("shooting_location") or payload.get("location")
        if legacy_source and shooting_location:
            args += ["--shooting-location", str(shooting_location)]
        env = pace_environment()
        if payload.get("work_tab_id"):
            env["XHS_EXPECTED_PUBLISH_TAB"] = str(payload["work_tab_id"])
        result = run_xhs_cli(args, timeout=480, extra_env=env)
    finally:
        for path in (title_path, content_path):
            if path:
                try:
                    os.unlink(path)
                except OSError:
                    pass
    if not result["ok"]:
        raw = (result.get("stderr") or result.get("stdout") or "").strip()
        # 真正的异常在日志末尾（traceback / ERROR 行），前面都是 INFO 步骤。
        # 只截取开头会把关键报错截掉，所以优先保留结尾。
        detail = raw if len(raw) <= 900 else "…" + raw[-900:]
        raise PublishError(detail or "填入发布页失败")
    for line in result.get("stderr", "").splitlines():
        if "WARNING" in line or "警告" in line:
            warnings.append(line[-300:])
    from publish_checks import apply_extra_settings
    actual_tab = (result.get("json") or {}).get("work_tab_id")
    if not actual_tab or (payload.get("work_tab_id") and payload["work_tab_id"] != actual_tab):
        raise PublishError("小红书工作页已变化，请重新核对")
    payload = {**payload, "work_tab_id":actual_tab}
    apply_extra_settings(XHS_SKILL_DIR,payload)
    history_id = record_history({**payload, "tags": tags[:10], "profile_dir": profile_dir}, "prefilled", warnings)
    return {
        "ok": True,
        "history_id": history_id,
        "result": result,
        "warnings": warnings,
        "payload": payload,
        "verification_payload": {**payload, "images": upload_images, "tags": tags[:10],
                                 "native_image_refs": (result.get("json") or {}).get("native_image_refs")},
        "manual_fields": {
            "album": payload.get("album") or "",
            "location": payload.get("location") or "",
            "schedule_time": payload.get("schedule_time") or "",
            "schedule_window": payload.get("schedule_window") or "",
            "shooting_date": payload.get("shooting_date") or "",
            "shooting_location": payload.get("shooting_location") or payload.get("location") or "",
            "note": "专辑/地点采用保守尝试；若页面未响应，请人工补选后再确认。",
        },
    }


def _click_timing(started, stderr):
    """只保存提交各阶段耗时。不记录命令输出、错误正文、网址、账号或作品信息。"""
    marks = re.findall(r'\bXHS_TIMING (start|dispatch|clicked|readback|confirmed|timeout) (\d{1,9})\b', str(stderr))
    timing = {key + '_ms': int(value) for key, value in marks}
    timing['total_ms'] = round((time.monotonic() - started) * 1000)
    try:
        logfile = APP_ROOT / 'data' / 'publish-click.log'
        logfile.parent.mkdir(parents=True, exist_ok=True)
        with logfile.open('a', encoding='utf-8') as stream:
            stream.write(json.dumps({'at': now_iso(), **timing}) + '\n')
    except OSError:
        pass  # 日志不可写不影响已提交的回执。


def click_publish(history_id: int | None = None) -> dict[str, Any]:
    """Submit the reviewed page and mark history only after platform confirmation."""
    profile = active_profile_dir()
    with BROWSER_LOCK:
        # 最终点击前再查一次停发保护：停发中的小红书不发出点击命令。
        _ensure_xhs_not_halted(profile)
        try:
            with db_connection() as db:
                binding = db.execute("SELECT work_tab_id, schedule_time, visibility FROM publish_history WHERE id=? AND profile_dir=?", (history_id,profile)).fetchone()
            # A legacy history entry has no reviewed background tab to submit.
            expected_tab = str(binding[0] if binding and binding[0] else -1)
            scheduled = schedule_minute(binding[1]) if binding and binding[1] else ""
            if binding:
                with db_connection() as db:
                    db.execute("UPDATE publish_history SET receipt_attempted_at=? WHERE id=?", (time.time(), history_id))
            # Allow the existing 90 s bridge call and 35 s confirmation
            # window to finish. A timeout is never permission to click again.
            expected = {"XHS_EXPECTED_PUBLISH_TAB":expected_tab,"XHS_EXPECTED_SCHEDULE":scheduled}
            if binding and binding[2]:
                expected["XHS_EXPECTED_VISIBILITY"] = binding[2]
            started = time.monotonic()
            trace = ""
            try:
                result = run_xhs_cli(["click-publish"], timeout=150, extra_env=expected)
                trace = result.get("stderr", "")
            except subprocess.TimeoutExpired as exc:
                trace = exc.stderr or ""
                raise
            finally:
                _click_timing(started, trace)
        except subprocess.TimeoutExpired as exc:
            if history_id:
                update_history_status(history_id, "unknown")
            # 点过发布后超时：结果不明，小红书停发，等本人到笔记管理核对。
            publish_guard.halt(sys.modules[__name__], profile, "xhs", "unknown", "点击发布后超时，平台状态不确定")
            raise PublishError("点击发布超时，平台状态不确定，请人工检查后再决定是否重试") from exc
    confirmation = result.get("json") if isinstance(result.get("json"), dict) else {}
    if result["ok"] and confirmation.get("confirmed") is True:
        if history_id:
            with db_connection() as db:
                history = db.execute("SELECT schedule_time FROM publish_history WHERE id=?", (history_id,)).fetchone()
            update_history_status(history_id, "scheduled" if history and history[0] else "accepted")
        return {"ok": True, "result": result, "confirmation": confirmation}
    if result["ok"]:
        message = "发布命令返回成功，但没有收到平台确认，状态不明，请人工检查"
        if history_id:
            update_history_status(history_id, "unknown")
        publish_guard.halt(sys.modules[__name__], profile, "xhs", "unknown", message)
        return {"ok": False, "uncertain": True, "message": message, "result": result}
    failure = result.get("json") if isinstance(result.get("json"), dict) else {}
    reason = str(failure.get("error") or failure.get("message") or result.get("stderr") or "")
    reason = re.sub(r"(?:blob:|data:|https?://|//)[^\s]+", "[链接已省略]", reason, flags=re.I)
    reason = " ".join(reason.split())[:300] or "小红书提交命令失败，结果待核对，请勿重复发布"
    if "安全验证" in reason:
        # 平台要求本人验证：小红书停发，等本人完成验证并解除停发；软件不会再次点击发布。
        if history_id:
            update_history_status(history_id, "failed")
        publish_guard.halt(sys.modules[__name__], profile, "xhs", "verification", reason.strip())
        return {"ok": False, "message": reason.strip(), "result": result}
    if history_id:
        update_history_status(history_id, "unknown")
    # 没点到按钮、页面未就绪等失败不记停发；只有平台要求验证、限制或登录失效时才停发。
    category = publish_guard.classify(reason)
    if category:
        publish_guard.halt(sys.modules[__name__], profile, "xhs", category, reason.strip())
    return {"ok": False, "message": reason, "uncertain": True, "result": result}


def submit_manual_pending(history_id: int, payload: dict[str, Any]) -> dict[str, Any]:
    with BROWSER_LOCK:
        profile = require_active_profile(payload)
        # 停发中的小红书不碰发布页：在占用这条记录之前就拒绝。
        publish_guard.ensure_allowed(sys.modules[__name__], profile, "xhs")
        pending = manual_pending(profile) or {}
        reviewed = pending.get("verification_payload")
        if (pending.get("history_id") != history_id or not reviewed or not reviewed.get("expected_user_id")
                or not reviewed.get("expected_client") or not reviewed.get("work_tab_id")):
            raise PublishError("当前账号没有对应的手动核对凭证，请从工作台重新填写")
        with db_connection() as db:
            row = db.execute("SELECT status FROM publish_history WHERE id=? AND profile_dir=?", (history_id, profile)).fetchone()
        if not row or row[0] != "prefilled":
            raise PublishError("这条记录已尝试提交或状态发生变化，请到官方作品管理核对")
        select_profile_connection(profile)
        check_task_identity(reviewed)
        verify_prepared_publish({"verification_payload": reviewed}, reviewed)
        with db_connection() as db:
            claimed = db.execute("UPDATE publish_history SET status='submitting' WHERE id=? AND profile_dir=? AND status='prefilled'",
                                 (history_id, profile)).rowcount
        if not claimed:
            raise PublishError("这条记录已有提交尝试，请核对官方结果")
        try:
            result = click_publish(history_id)
        except Exception:
            update_history_status(history_id, "unknown")
            raise
        if result["ok"]:
            clear_manual_pending(history_id, profile)
        return result


def submit_publish(payload: dict[str, Any]) -> dict[str, Any]:
    """Fill the XHS publish page and submit it in one synchronous browser session."""
    profile = str(payload.get("profile_dir") or active_profile_dir())
    mode = str(payload.get("publish_mode") or "immediate")
    if mode == "scheduled":
        try:
            schedule_time = normalize_schedule_time(schedule_minute(payload.get("schedule_time")))
        except ValueError as exc:
            raise PublishError(f"定时发布时间格式错误：{exc}") from exc
        if datetime.fromisoformat(schedule_time) < datetime.now() + timedelta(minutes=60):
            raise PublishError("小红书定时发布需要至少提前 1 小时，请选择更晚的时间")
        payload = {**payload, "publish_mode": "scheduled", "schedule_time": schedule_time}
    elif mode == "immediate":
        if payload.get("schedule_time"):
            raise PublishError("立即发布与已有定时冲突，请重新核对")
        payload = {**payload, "publish_mode": "immediate", "schedule_time": ""}
    else:
        raise PublishError("不支持的发布方式")

    with BROWSER_LOCK:
        if profile != active_profile_dir():
            raise PublishError("账号已切换，请重新发布")
        _ensure_xhs_not_halted(profile)
        if manual_pending(profile):
            raise PublishError("当前账号还有待人工确认的发布页面，请先确认已发布或放弃待确认记录，避免覆盖")
        prepared = prepare_publish(payload)
        history_id = int(prepared["history_id"])
        # Keep a pending record from the moment the page is filled, so an
        # interrupted process never leaves an unaccounted submitted page.
        db_set_setting(f"manual_pending:{profile}", {
            "history_id": history_id,
            "title": payload.get("title"),
            "created_at": now_iso(),
        })
        warnings = list(prepared.get("warnings") or [])
        schedule_time = str(prepared.get("payload", {}).get("schedule_time") or "")
        try:
            verify_prepared_publish(prepared, payload)
            clicked = click_publish(history_id)
        except (PublishError, ValueError) as exc:
            clicked = {"ok": False, "message": str(exc), "result": {}}
        if clicked.get("ok"):
            clear_manual_pending(history_id, profile)
            return {
                "ok": True,
                "submitted": True,
                "history_id": history_id,
                "schedule_time": schedule_time,
                "confirmation": clicked.get("confirmation") or {},
                "warnings": warnings,
            }
        message = str(
            clicked.get("message")
            or (clicked.get("result") or {}).get("stderr")
            or (clicked.get("result") or {}).get("stdout")
            or "点击发布失败"
        )[:500]
        return {
            "ok": True,
            "submitted": False,
            "uncertain": bool(clicked.get("uncertain")),
            "history_id": history_id,
            "schedule_time": schedule_time,
            "message": message,
            "warnings": warnings,
        }


def title_matches(expected: str, observed: str) -> bool:
    """标题比对：忽略空白，允许平台卡片把长标题截断。"""
    a = re.sub(r"\s+", "", str(expected or ""))
    b = re.sub(r"\s+", "", str(observed or ""))
    if not a or not b:
        return False
    if a == b:
        return True
    return (len(b) >= 8 and a.startswith(b)) or (len(a) >= 8 and b.startswith(a))


def history_evidence(db, item, step=None):
    """手动核对也要沿用旧队列和分发批次中已确认的笔记号。"""
    results = [dict(note_id=item.get('receipt_note_id'), verified_slot=item.get('receipt_slot'))]
    for (raw,) in db.execute("""SELECT r.receipt FROM automation_receipts r JOIN publish_jobs j ON j.id=r.job_id
                                WHERE j.history_id=?""", (item['id'],)):
        results.append(json.loads(raw))
    if step is not None:
        results.append(step.get('result'))
    elif db.execute("""SELECT count(*) FROM sqlite_master WHERE type='table' AND name IN
                        ('platform_xhs_receipts','distribution_steps','distribution_results')""").fetchone()[0] == 3:
        for (raw,) in db.execute("""SELECT r.result FROM platform_xhs_receipts x JOIN distribution_steps s
                ON s.receipt=x.id AND s.platform='xhs' JOIN distribution_results r
                ON r.batch_id=s.batch_id AND r.platform=s.platform
                WHERE json_extract(x.prepared,'$.history_id')=?""", (item['id'],)):
            results.append(json.loads(raw))
    return receipts.prior_evidence(*results)


def verify_history_published(history_id: int, reference_time: str | None = None, *, step=None) -> dict[str, Any]:
    """Read the creator note manager and archive only after a unique published receipt."""
    with db_connection() as db:
        db.row_factory = sqlite3.Row
        row = db.execute("SELECT * FROM publish_history WHERE id=?", (int(history_id),)).fetchone()
        job = db.execute(
            "SELECT completed_at,payload FROM publish_jobs WHERE history_id=? ORDER BY id DESC LIMIT 1",
            (int(history_id),),
        ).fetchone()
        if row:
            prior = history_evidence(db, dict(row), step)
    if not row:
        raise ValueError("发布记录不存在")
    item = dict(row)
    attempted = item.get('receipt_attempted_at')
    if attempted and not reference_time:
        reference_time = datetime.fromtimestamp(attempted, receipts.BEIJING).isoformat()
    # 旧版手动填页可能由本人在官网点击。已接收的记录不能拿今天的核对时间套同名新作品。
    fallback = now_iso() if item['status'] == 'prefilled' else item['created_at']
    receipt_reference_time = reference_time or (job[0] if job else "") or fallback
    task = step['payload']['payload'] if step is not None else json.loads(job[1]) if job else {}
    payload = {**prior, "title": item["title"], "content": item["content"],
               "schedule_time": item.get("schedule_time") or "", "receipt_reference_time": receipt_reference_time,
               "visibility": item.get("visibility") or "公开可见", "timezone": task.get("timezone")}
    if step is not None and (task.get('title') != item['title'] or
                             (task.get('visibility') or '公开可见') != payload['visibility'] or
                             receipts.slot_epoch(task) != receipts.slot_epoch(payload)):
        return {"status": "unconfirmed", "reason": "笔记历史和分发任务的标题、可见范围或预约不一致"}
    profile = str(item.get("profile_dir") or "Default")
    expected_identity = account_identity(profile)
    with BROWSER_LOCK:
        if active_profile_dir()!=profile or not expected_identity.get("user_id"):
            raise PublishError("请先在原工作室核对小红书账号，再核实发布记录")
        client=select_profile_connection(profile)
        live_identity = read_connected_identity(XHS_SKILL_DIR, client=client)
        if live_identity.get("status") != "verified" or live_identity.get("user_id") != expected_identity["user_id"]:
            raise PublishError("当前小红书账号与这条记录不一致或登录已失效，已停止核验")
        from publish_checks import match_receipt, read_latest_note, read_management
        latest = None
        try:
            latest = read_latest_note(XHS_SKILL_DIR,client=client)
        except Exception:
            latest = None
        receipt = match_receipt(read_management(XHS_SKILL_DIR,client=client), payload, now=time.time())
        # 仅在唯一笔记没有最终状态时读“已发布”筛选，不能抹掉可见范围冲突或审核信号。
        if receipt.get('check_published_filter') and step is not None:
            check_task_identity({'profile_dir':profile, 'expected_user_id':step['binding']['account_id'],
                                 'expected_client':step['binding'].get('client_id')})
            filtered = read_management(XHS_SKILL_DIR,published_only=True,client=client)
            checked = match_receipt(filtered, {**payload, **receipts.prior_evidence(receipt)}, now=time.time())
            if checked.get('note_id') == receipt['note_id']:
                receipt = checked
        # The home page 「最新笔记」 only proves that *a* note with this title
        # exists. Fixed templates repeat the same title across clients, so it is
        # never used to prove this submission. It may only explain a mismatch.
        if latest and title_matches(item["title"], latest.get("title")) and receipt.get("status") == "unconfirmed":
            receipt = {**receipt, "reason": (receipt.get("reason") or "") + "；首页最新笔记同标题，但管理列表无法唯一定位，需人工核对"}
    if step is not None:
        # 批次核对仍可能被另一个窗口的操作取代。由 set_step 在同一事务中写两本记录。
        return receipt
    status = str(receipt.get("status") or "unconfirmed")
    if status in {"published", "reviewing", "scheduled", "rejected"}:
        update_history_status(history_id, status, receipt=receipt)
    archive_result = "尚未确认平台已发布，不标注素材"
    if status == "published":
        with db_connection() as db:
            saved = db.execute("SELECT archive_result FROM publish_history WHERE id=?", (int(history_id),)).fetchone()
        archive_result = (saved[0] if saved else "") or "平台已发布，但未生成归档结果"
    return {**receipt, "status": status, "archive_result": archive_result}


def write_history_status(db, history_id, status, receipt=None):
    """外层持有写事务，作品号一旦确认不可被覆盖。人工确认同样受预约时间约束。"""
    row = db.execute("SELECT schedule_time,receipt_note_id,receipt_slot,status FROM publish_history WHERE id=?",
                     (int(history_id),)).fetchone()
    if not row:
        raise ValueError("发布记录不存在")
    if status == 'published':
        job = db.execute('SELECT payload FROM publish_jobs WHERE history_id=? ORDER BY id DESC LIMIT 1',
                         (history_id,)).fetchone()
        task = json.loads(job[0]) if job else {}
        receipts.require_due({'schedule_time':row[0], 'timezone':task.get('timezone')}, time.time())
        if task:
            receipts.require_due(task, time.time())
    if receipt is not None and row[1] and receipts.work_id(receipt) != row[1]:
        raise ValueError('笔记 ID 与已有记录不一致，未更改发布标记')
    if row[3] == 'published' and status != 'published':
        raise ValueError('笔记已核实发布，未覆盖历史状态')
    evidence = receipts.prior_evidence({'note_id':row[1], 'verified_slot':row[2]}, receipt)
    db.execute("""UPDATE publish_history SET status=?,confirmed_at=?,receipt_note_id=?,receipt_slot=?
                  WHERE id=?""", (status, now_iso() if status == "published" else None,
                  evidence['expected_work_id'], evidence['verified_slot'], int(history_id)))


def update_history_status(history_id: int, status: str, *, receipt=None) -> None:
    with db_connection() as db:
        db.execute('BEGIN IMMEDIATE')
        write_history_status(db, history_id, status, receipt)
    # 只有平台作品管理明确显示「已发布」才标注素材。已接收、审核中、定时待发、
    # 结果不明都还不能证明公开可见，改名会把素材从可补发范围里错误地拿掉。
    if status == "published":
        try:
            archive_history(history_id)
        except Exception as exc:
            print(f"记录 #{history_id} 归档失败：{exc}", file=sys.stderr, flush=True)


def verify_prepared_publish(prepared: dict[str, Any], payload: dict[str, Any]) -> None:
    from publish_checks import verify
    effective = prepared.get("verification_payload") or prepared.get("payload") or payload
    if effective.get("expected_user_id"):
        # Keep the original pause before the last read, never between verification and click.
        time.sleep(random.uniform(2.2, 5.5))
        check_task_identity(effective)
    verify(XHS_SKILL_DIR, effective, apply_mentions=True)
    # Uploading may take minutes; check the deadline again immediately before clicking.
    require_schedule_lead(effective)


def check_task_identity(payload: dict[str, Any]) -> None:
    expected = payload.get("expected_user_id")
    if not expected:
        raise PublishError("任务未绑定小红书用户 ID，请先识别账号并重新确认任务")
    profile = payload.get("profile_dir") or active_profile_dir()
    if profile != active_profile_dir():
        raise PublishError("Chrome 用户资料已变化，请重新核对")
    client = bridge_client(profile)
    if payload.get("expected_client") and client != payload["expected_client"]:
        raise PublishError("工作室的 Chrome 配对已变化，请重新核对")
    try:
        identity = read_connected_identity(XHS_SKILL_DIR, client=client)
    except IdentityUnavailable as exc:
        raise PublishError(str(exc)) from exc
    if identity.get("status") != "verified":
        raise PublishError("当前小红书账号登录失效，请在此 Chrome 用户资料中打开已登录的小红书页面后刷新")
    observed_user_id = str(identity.get("user_id") or "").strip()
    if not observed_user_id:
        # 读不到真实 user_id 时不能拿"计划里绑定的值"来比对——那样永远相等，
        # 等于跳过了账号校验，可能把内容发到错误的账号上。
        raise PublishError("无法确认当前 Chrome 登录的小红书账号 ID，请在小红书页面确认已登录后重试")
    if observed_user_id != expected or account_identity(profile).get("user_id") != expected:
        raise PublishError("当前小红书账号与任务绑定账号不一致或登录失效，已阻止提交")


def defer_for_rate_limit(job: dict[str, Any]) -> bool:
    payload = job["payload"]
    now = datetime.now()
    hour_limit = max(1, int(payload.get("submission_hour_limit", 3)))
    day_limit = max(1, int(payload.get("submission_day_limit", 12)))
    with db_connection() as db:
        rows = db.execute("""SELECT started_at FROM publish_jobs WHERE profile_dir=? AND id!=?
            AND status IN ('submitted','submitting','reviewed_page','unknown') AND started_at>=?""",
            (job["profile_dir"], job["id"], (now-timedelta(days=1)).isoformat(timespec="seconds"))).fetchall()
        times = [datetime.fromisoformat(r[0]) for r in rows if r[0]]
        hour_times = sorted(t for t in times if t >= now-timedelta(hours=1))
        delays = []
        if len(hour_times) >= hour_limit:
            delays.append(hour_times[-hour_limit] + timedelta(hours=1, seconds=10))
        if len(times) >= day_limit:
            delays.append(sorted(times)[-day_limit] + timedelta(days=1, seconds=10))
        if not delays:
            return False
        payload = {**payload, "submit_after": max(delays).isoformat(timespec="seconds")}
        db.execute("UPDATE publish_jobs SET payload=?,status='queued',attempts=MAX(0,attempts-1),updated_at=? WHERE id=?",
                   (json.dumps(payload, ensure_ascii=False), now_iso(), job["id"]))
    return True


def process_queue_job(job: dict[str, Any]) -> bool:
    # One lock covers account selection, upload, final checks and submission.
    with BROWSER_LOCK:
        return _process_queue_job(job)


def _process_queue_job(job: dict[str, Any]) -> bool:
    payload = job["payload"]
    job_id = int(job["id"])
    submitted = False
    try:
        # 停发中的小红书不碰发布页：这条任务按失败处理，队列按原有逻辑暂停。
        publish_guard.ensure_allowed(sys.modules[__name__], str(job.get("profile_dir") or active_profile_dir()), "xhs")
        owner = str(job.get("profile_dir") or active_profile_dir())
        if payload.get("automation") and not payload.get("manual_review") and _automatic_plan(owner):
            # 全自动计划的任务必须有本人确认过且未被撤销的授权；缺少时这条不提交，计划暂停并提示。
            # 逐条确认过的草稿任务不在此列：确认本身就是授权。
            publish_guard.require_auto_submit(sys.modules[__name__], owner)
        require_schedule_lead(payload)
        if payload.get("strict_fields"):
            if payload.get("schedule_epoch") and float(payload["schedule_epoch"]) <= time.time() + 3600:
                raise PublishError("任务发布时间已过或不足 1 小时，已停止补发，请重新排期")
            if defer_for_rate_limit(job):
                return True
        switch_chrome_profile(str(job.get("profile_dir") or active_profile_dir()), allow_pair=False)
        check_task_identity(payload)
        for attempt in range(2):
            try:
                prepared = prepare_publish(payload, reservation_job_id=job_id)
                break
            except (OSError, subprocess.TimeoutExpired):
                if attempt:
                    raise
                time.sleep(2)  # safe only before the final submit operation
        history_id = int(prepared["history_id"])
        update_job(job_id, history_id=history_id)
        verify_prepared_publish(prepared, payload)
        check_task_identity(payload)
        update_job(job_id, history_id=history_id, status="reviewed_page")
        submitted = True
        clicked = click_publish(history_id)
        if not clicked["ok"]:
            message = (
                clicked.get("message")
                or clicked["result"].get("stderr")
                or clicked["result"].get("stdout")
                or "点击发布失败"
            )[:500]
            update_job(job_id, status="unknown", last_error=message)
            if AUTOMATION and payload.get("automation"):
                AUTOMATION.incident(job["profile_dir"], f"任务 #{job_id} 提交结果不明：{message}。请先到平台核对，禁止直接重试。")
            else:
                pause_manual_queue(job["profile_dir"])
                mac_notifications.add_alert(sys.modules[__name__], job["profile_dir"], "", "publish_error", f"任务 #{job_id} 提交结果不明，请到平台核对。")
            return False
        update_job(job_id, status="submitted", completed_at=now_iso(), last_error="")
        return True
    except Exception as exc:
        message = f"任务 #{job_id}：{exc}"
        update_job(job_id, status="unknown" if submitted else "failed", last_error=message[:1000])
        if submitted:
            publish_guard.halt(sys.modules[__name__], str(job.get("profile_dir") or ""), "xhs",
                               publish_guard.classify(exc) or "unknown", str(exc)[:200])
        else:
            publish_guard.note_error(sys.modules[__name__], str(job.get("profile_dir") or ""), "xhs", exc)
        if AUTOMATION and payload.get("automation"):
            AUTOMATION.incident(job["profile_dir"], message)
        else:
            pause_manual_queue(job["profile_dir"])
            mac_notifications.add_alert(sys.modules[__name__], job["profile_dir"], "", "publish_error", message)
        return False


def queue_worker_loop() -> None:
    while not QUEUE_STOP.is_set():
        if not queue_master_enabled():
            QUEUE_WAKE.wait(2)
            QUEUE_WAKE.clear()
            continue
        try:
            job = claim_next_job(respect_account_queue=True)
        except (sqlite3.Error, OSError) as exc:
            if AUTOMATION:
                AUTOMATION.storage_failure(exc)
            QUEUE_STOP.wait(30)
            continue
        if not job:
            QUEUE_WAKE.wait(2)
            QUEUE_WAKE.clear()
            continue
        if not process_queue_job(job):
            continue
        if queue_master_enabled():
            # Producer wakeups must not shorten the mandatory gap between submissions.
            QUEUE_STOP.wait(random.uniform(QUEUE_GAP_MIN_SECONDS, QUEUE_GAP_MAX_SECONDS))


def start_queue_worker() -> None:
    global QUEUE_THREAD
    if QUEUE_THREAD and QUEUE_THREAD.is_alive():
        return
    QUEUE_STOP.clear()
    QUEUE_THREAD = threading.Thread(target=queue_worker_loop, name="xhs-queue-worker", daemon=True)
    QUEUE_THREAD.start()


def has_active_plans() -> bool:
    with db_connection() as db:
        return bool(db.execute("SELECT COUNT(*) FROM automation_plans WHERE enabled=1").fetchone()[0])


LIFECYCLE_LOCK = threading.Lock()
QUIESCING = threading.Event()
ACTIVE_POSTS = 0


def begin_shutdown():
    QUIESCING.set()
    QUEUE_STOP.set()
    QUEUE_WAKE.set()
    if HTTP_SERVER:
        threading.Timer(0.1, HTTP_SERVER.shutdown).start()


def update_install_block_reason() -> str:
    if DISTRIBUTION is not None:
        with db_connection() as db:
            busy=db.execute("SELECT COUNT(*) FROM distribution_batches WHERE state IN ('queued','running')").fetchone()[0]
            plans=db.execute('SELECT config FROM distribution_plans').fetchall() if DAILY_PLANS is not None else []
        if DISTRIBUTION.active or busy or any(json.loads(r[0]).get('enabled') for r in plans):
            return '多平台分发正在运行，请先暂停每日计划并等待当前任务结束'
    if not BROWSER_LOCK.acquire(blocking=False):
        return '浏览器正在上传、填写或提交，请等待操作结束后更新'
    BROWSER_LOCK.release()
    if PLATFORM_PUBLISHER is not None:
        with db_connection() as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='platform_receipts'").fetchone():
                if db.execute("SELECT 1 FROM platform_receipts WHERE status='submitting' LIMIT 1").fetchone():
                    return '平台存在待核对的提交，请先确认结果后更新'
    if has_active_plans():
        return "请先暂停自动发布计划，再安装更新"
    if queue_master_enabled() or any(
        row["status"] in {"submitting", "reviewed_page"} for row in queue_rows()
    ):
        return "发布队列正在运行，请先暂停并等待当前任务结束后再更新"
    return ""


def distribution_video(kind: str, key: str) -> Path | None:
    """Only serve the active workspace's open preview or frozen batch. Never accept a file path."""
    if not re.fullmatch(r'[0-9a-f]{32}', key):
        return None
    profile = active_profile_dir()
    with db_connection() as db:
        if kind == 'preview':
            row = db.execute("""SELECT payload FROM distribution_previews
                WHERE id=? AND profile=? AND state='open' AND created_at>=?""",
                (key, profile, time.time() - PREVIEW_TTL)).fetchone()
            if not row:
                return None
            data = json.loads(row[0])
            if data.get('rendered_video') or data.get('config', {}).get('fx_mode') == 'custom':
                if not data.get('render_digest'):
                    return None
                root = APP_ROOT / 'data' / 'distribution-preview' / key
                path = root / 'post.mp4'
            else:
                path = Path(data.get('video_path') or '')
                root = Path(data['group']['folder'])
        elif kind == 'batch':
            row = db.execute("""SELECT s.payload FROM distribution_steps s JOIN distribution_batches b
                ON b.id=s.batch_id WHERE b.id=? AND b.profile=? LIMIT 1""", (key, profile)).fetchone()
            if not row:
                return None
            step = json.loads(row[0])
            if step.get('media_type') != 'video':
                return None
            data = step.get('payload', step)
            path = Path(data.get('video_path') or (data.get('files') or [''])[0])
            root = APP_ROOT / 'data' / 'distribution' / key
        else:
            return None
    if (path.suffix.lower() not in VIDEO_EXTENSIONS or not path.is_absolute() or path.is_symlink()
            or not path.is_file() or not path.resolve().is_relative_to(root.resolve())):
        return None
    return path


class Handler(BaseHTTPRequestHandler):
    def serve_distribution_video(self, kind: str, key: str) -> None:
        # WebKit requests short byte ranges before playback. Stream large clips without buffering them.
        try:
            path = distribution_video(kind, key)
            if path is None:
                self.send_error(404)
                return
            stream = path.open('rb')
        except (OSError, ValueError, KeyError, sqlite3.Error):
            self.send_error(404)
            return
        with stream:
            size = os.fstat(stream.fileno()).st_size
            start, end = 0, size - 1
            requested = self.headers.get('Range')
            if requested:
                span = re.fullmatch(r'bytes=(\d{0,20})-(\d{0,20})', requested.strip())
                if span and span[1]:
                    start = int(span[1])
                    if span[2]:
                        end = min(end, int(span[2]))
                elif span and span[2]:
                    start = max(0, size - int(span[2]))
                else:
                    start = size
                if start > end:
                    self.send_response(416)
                    self.send_header('Content-Range', f'bytes */{size}')
                    self.send_header('Content-Length', '0')
                    self.end_headers()
                    return
            self.send_response(206 if requested else 200)
            if requested:
                self.send_header('Content-Range', f'bytes {start}-{end}/{size}')
            self.send_header('Accept-Ranges', 'bytes')
            self.send_header('Content-Type', 'video/quicktime' if path.suffix.lower() == '.mov' else 'video/mp4')
            self.send_header('Cache-Control', 'private, no-store')
            self.send_header('Content-Length', str(end - start + 1))
            self.end_headers()
            stream.seek(start)
            try:
                while stream.tell() <= end:
                    chunk = stream.read(min(256 * 1024, end - stream.tell() + 1))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
            except (BrokenPipeError, ConnectionResetError):
                pass  # Seeking or dismissing the preview can close the previous range.

    def trusted_request(self) -> bool:
        """Reject cross-site browser requests and DNS rebinding to the local service."""
        host = self.headers.get("Host", "")
        port = self.server.server_port
        allowed = {f"127.0.0.1:{port}", f"localhost:{port}", f"[::1]:{port}"}
        origin = self.headers.get("Origin")
        if host not in allowed or (origin and origin not in {"http://" + h for h in allowed}):
            self.send_error(403, "Local same-origin requests only")
            return False
        if self.headers.get("Sec-Fetch-Site") == "cross-site":
            self.send_error(403, "Cross-site requests are not allowed")
            return False
        return True

    def log_message(self, fmt: str, *args: Any) -> None:
        print(f"[{now_iso()}] {self.address_string()} {fmt % args}")

    def do_GET(self) -> None:
        if not self.trusted_request():
            return
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        video = re.fullmatch(r'/api/distribution/video/(preview|batch)/([0-9a-f]{32})', path)
        if video:
            self.serve_distribution_video(*video.groups())
            return
        if path == "/api/accounts/login/status":
            json_response(self, account_login_status())
            return
        if path == '/api/distribution':
            profile=urllib.parse.parse_qs(parsed.query).get('profile_dir',[active_profile_dir()])[0]
            service,plans=distribution_services()
            # 04：规则缺口、账号话题模板、可用合集和已确认的托管模板一并返回，界面据此提供重新读取和手动保存。
            plan_rows=plans.list_plans(profile)
            first=plan_rows[0] if plan_rows and not plan_rows[0]['archived'] else plans.status(profile,'')
            json_response(self,{'ok':True,**service.snapshot(profile), 'plan':first, 'plans':plan_rows, 'vision':vision_service.public_config(sys.modules[__name__]),'personas':{p:db_get_setting(f'distribution_persona:{profile}:{p}',{}) for p in ('xhs','douyin','channels')},'profile_dir':profile,
                         'scheduler':{'running':bool(plans.thread and plans.thread.is_alive() and service.thread and service.thread.is_alive()),
                                      'last_scan_at':plans.last_scan_at,'scan_count':plans.scan_count},
                         'schedule_windows':schedule_windows(sys.modules[__name__],profile),
                         'templates':plans.templates(profile),'albums':plans.albums_available(profile),
                         'logo_library':logo_library_items(), 'collage_threshold':account_setting('collage_threshold', 4, profile),
                         'hosted_template':{**HOSTED_TEMPLATE,'purposes':PURPOSES,'tag_limits':TAG_LIMIT}})
            return
        if path == "/api/automation":
            profile = urllib.parse.parse_qs(parsed.query).get("profile_dir", [active_profile_dir()])[0]
            result = automation_engine().snapshot(profile)
            json_response(self, {**result, "runtime": mac_runtime.status(sys.modules[__name__])})
            return
        if path == "/api/notifications/options":
            json_response(self, {"ok": True, "sounds": list(mac_notifications.SOUNDS), "voices": mac_notifications.voices(), "runtime": mac_runtime.status(sys.modules[__name__])})
            return
        if path == "/":
            html = (APP_ROOT / "app" / "templates" / "index.html").read_text("utf-8")
            text_response(self, html, "text/html; charset=utf-8")
            return
        if path.startswith("/static/"):
            static_root = (APP_ROOT / "app" / "static").resolve()
            file_path = (APP_ROOT / "app" / urllib.parse.unquote(path).lstrip("/")).resolve()
            if not file_path.is_relative_to(static_root) or not file_path.is_file():
                self.send_error(404)
                return
            content_type = mimetypes.guess_type(str(file_path))[0] or "application/octet-stream"
            data = file_path.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-cache")  # 静态资源改动后立即生效
            self.end_headers()
            self.wfile.write(data)
            return
        if path == "/api/pair-status":
            token = urllib.parse.parse_qs(parsed.query).get("token", [""])[0]
            connected, client = False, ""
            if re.fullmatch(r"[a-f0-9]{32}", token):
                try:
                    status = browser_profiles.control("pair_status", token=token)
                    client = str(status.get("client_id") or "")
                    connected = bool(client)
                except Exception:
                    connected = False
            json_response(self, {"connected": connected, "client_id": client})
            return
        if path == "/bridge-pair":
            body = """<!doctype html><meta charset='utf-8'><title>连接 Chrome 账号</title>
<style>body{font:15px/1.7 -apple-system,"PingFang SC",sans-serif;margin:48px;color:#222}
h1{font-size:20px;margin:0 0 8px}#state{margin:18px 0;padding:14px 16px;border-radius:10px;background:#f4f6f8}
p{margin:6px 0;color:#555}.ok{background:#e9f7ee!important;color:#1a7f37}</style>
<h1 id="title">正在连接此 Chrome 用户资料</h1>
<div id="state">请保持本页打开，软件正在等待扩展回连。</div>
<p>连接成功后本页会变成绿色，可以直接关闭。</p>
<p>如果超过 1 分钟仍为未连接：先确认此窗口中右上角是你自己的 Chrome 账号，再到 chrome://extensions 点一下 XHS Bridge 的「重新加载」，然后回到软件点「连接账号」。软件不会自己反复打开本页。</p>
<script>
const token = new URLSearchParams(location.search).get('token') || '';
const box = document.getElementById('state');
const started = Date.now();
async function poll() {
  try {
    const r = await fetch('/api/pair-status?token=' + encodeURIComponent(token), {cache: 'no-store'});
    const d = await r.json();
    if (d.connected) {
      document.getElementById('title').textContent = '已连接，可以关闭本页';
      box.className = 'ok';
      box.textContent = '这个 Chrome 用户资料已经连上软件，请回到软件继续。';
      clearInterval(timer);
      return;
    }
    box.textContent = '等待扩展回连…（' + Math.round((Date.now() - started) / 1000) + ' 秒）';
  } catch (e) {}
}
poll();
const timer = setInterval(poll, 1000);
</script>""".encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/api/config":
            root_path = db_get_setting("root_path", str(DEFAULT_TEST_ROOT))
            model_config = public_text_model_config(text_model_config(active_profile_dir()))
            json_response(
                self,
                {
                    "ok": True,
                    "config": {
                        "root_path": root_path,
                        "folder_order": folder_order_mode(),
                        "default_album": db_get_setting("default_album", ""),
                        "manual_albums": db_get_setting("manual_albums", []),
                        "default_location": db_get_setting("default_location", ""),
                        "default_schedule_time": db_get_setting("default_schedule_time", ""),
                        "default_schedule_window": db_get_setting("default_schedule_window", ""),
                        "schedule_windows": db_get_setting("schedule_windows", ["早上 10:00", "晚上 22:00-24:00"]),
                        "topic_templates": db_get_setting("topic_templates", ["演员资料", "艺考录制"]),
                        "local_topic_templates": db_get_setting("local_topic_templates", []),
                        "last_tags": db_get_setting("last_tags", []),
                        "last_local_topic_template": db_get_setting("last_local_topic_template", ""),
                        "publishing_resources": db_get_setting(f"publishing_resources:{active_profile_dir()}", {}),
                        "manual_pending": manual_pending(),
                        "text_provider": db_get_setting("text_provider", "deepseek"),
                        "text_base_url": db_get_setting("text_base_url", ""),
                        "pptoken_model": db_get_setting("pptoken_model", ""),
                        "has_pptoken_key": bool(db_get_setting("pptoken_api_key", "")),
                        "text_model": model_config,
                        "text_provider_label": model_config["provider_label"],
                        "text_model_label": model_config["model_label"],
                        "daily_limit": db_get_setting("daily_limit", 3),
                        "human_pace": human_pace.config(sys.modules[__name__]),
                        "pace_min": db_get_setting("pace_min", 40),
                        "pace_max": db_get_setting("pace_max", 90),
                        "pace_cap": db_get_setting("pace_cap", 0),
                        "pace_test": db_get_setting("pace_test", False),
                        "visibility": db_get_setting("visibility", "公开可见"),
                        "publish_mode": db_get_setting("publish_mode", "scheduled"),
                        "original_enabled": db_get_setting("original_enabled", True),
                        "copy_engine": db_get_setting("copy_engine", "auto"),
                        "fixed_template": get_fixed_template(),
                        "moments_tag": db_get_setting("moments_tag", ""),
                        "editor_app_path": db_get_setting("editor_app_path", ""),
                        "deepseek_model": db_get_setting("deepseek_model", "deepseek-v4-pro"),
                        "has_deepseek_key": bool(db_get_setting("deepseek_api_key", "") or os.environ.get("DEEPSEEK_API_KEY")),
                        "today_usage_count": today_usage_count(),
                        "xhs_skill_dir": str(XHS_SKILL_DIR),
                        "active_profile": active_profile_dir(),
                        "queue_enabled": manual_queue_enabled(active_profile_dir()),
                        "app_version": APP_VERSION,
                    },
                },
            )
            return
        if path == "/api/version":
            json_response(self, {"ok": True, "version": APP_VERSION, "xhs_sync_review": True,
                                 **background_service.identity(APP_ROOT)})
            return
        if path == "/api/update/check":
            try:
                json_response(self, check_for_update(APP_VERSION))
            except UpdateError as exc:
                error_response(self, str(exc), 502)
            return
        if path == "/api/status":
            daily_limit = int(db_get_setting("daily_limit", 3))
            json_response(
                self,
                {
                    "ok": True,
                    "status": {
                        "today_usage_count": today_usage_count(),
                        "daily_limit": daily_limit,
                        "remaining_today": max(0, daily_limit - today_usage_count()),
                        "test_root_exists": DEFAULT_TEST_ROOT.exists(),
                        "test_root": str(DEFAULT_TEST_ROOT),
                    },
                },
            )
            return
        if path == "/api/draft":
            profile = urllib.parse.parse_qs(parsed.query).get("profile_dir", [active_profile_dir()])[0]
            json_response(
                self,
                {
                    "ok": True,
                    "profile_dir": profile,
                    "draft": get_publish_draft(profile),
                },
            )
            return
        if path == "/api/history":
            profile = urllib.parse.parse_qs(parsed.query).get("profile_dir", [active_profile_dir()])[0]
            json_response(self, {"ok": True, "profile_dir": profile, "items": history_rows(profile_dir=profile)})
            return
        if path == "/api/queue":
            profile = urllib.parse.parse_qs(parsed.query).get("profile_dir", [active_profile_dir()])[0]
            json_response(
                self,
                {
                    "ok": True,
                    "profile_dir": profile,
                    "items": queue_rows(profile_dir=profile),
                    "enabled": manual_queue_enabled(profile),
                },
            )
            return
        if path == "/api/copy/settings":
            try:
                query = urllib.parse.parse_qs(parsed.query)
                profile = require_active_profile({'profile_dir': query.get('profile_dir', [''])[0]})
                json_response(self, copywriting.editor_data(sys.modules[__name__], profile))
            except (PublishError, ValueError) as exc:
                error_response(self, str(exc), 409)
            return
        if path == "/api/profile":
            with BROWSER_LOCK:
                profile_dir = urllib.parse.parse_qs(parsed.query).get("profile_dir", [active_profile_dir()])[0]
                data = {"ok": True, "profile": get_account_profile(profile_dir), "profile_dir": profile_dir,
                        "prompts": get_copy_prompts(profile_dir), "samples": get_copy_samples(profile_dir)}
            json_response(self, data)
            return
        if path == "/api/logo/library":
            json_response(self, {"ok": True, "items": adopt_current_logo(), "max": LOGO_LIBRARY_LIMIT})
            return
        if path == "/api/logo/settings":
            profile = urllib.parse.parse_qs(parsed.query).get("profile_dir", [active_profile_dir()])[0]
            json_response(self, {"ok": True, "settings": get_fx_params(profile_dir=profile)})
            return
        if path == "/api/image/preview":
            query = urllib.parse.parse_qs(parsed.query)
            p = Path(query.get("path", [""])[0])
            if not p.is_file() or p.suffix.lower() not in IMAGE_EXTENSIONS:
                self.send_error(404)
                return
            raw_overrides = {
                key: query.get(key, [None])[0]
                for key in (
                    "fx_enabled",
                    "logo_enabled",
                    "logo_position",
                    "logo_margin",
                    "logo_scale",
                    "logo_opacity",
                    "watermark_enabled",
                    "watermark_text",
                    "watermark_position",
                    "watermark_opacity",
                    "watermark_scale",
                    "output_mode",
                )
            }
            bool_keys = {"fx_enabled", "logo_enabled", "watermark_enabled"}
            overrides = {}
            for key, value in raw_overrides.items():
                if value is None:
                    continue
                if key in bool_keys:
                    overrides[key] = str(value).lower() in ("1", "true", "yes", "on")
                else:
                    overrides[key] = value
            params = get_fx_params(overrides, profile_dir=query.get("profile_dir", [None])[0])
            try:
                data = imagefx.render_preview(p, params)
            except Exception:
                self.send_error(500, "Image composition failed")
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if path == "/api/image/thumb":
            query = urllib.parse.parse_qs(parsed.query)
            p = Path(query.get("path", [""])[0])
            if not p.is_file() or p.suffix.lower() not in IMAGE_EXTENSIONS:
                self.send_error(404)
                return
            try:
                max_dim = int(query.get("w", [imagefx.THUMB_MAX])[0])
            except (TypeError, ValueError):
                max_dim = imagefx.THUMB_MAX
            try:
                data = imagefx.render_thumb(p, max_dim)
            except Exception:
                self.send_error(500, "Image thumbnail failed")
                return
            if data is None:
                data = p.read_bytes()
                content_type = mimetypes.guess_type(str(p))[0] or "image/jpeg"
            else:
                content_type = "image/jpeg"
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "private, max-age=86400")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if path == "/api/image":
            query = urllib.parse.parse_qs(parsed.query)
            p = Path(query.get("path", [""])[0])
            if not p.is_file() or p.suffix.lower() not in IMAGE_EXTENSIONS:
                self.send_error(404)
                return
            try:
                from PIL import Image
                with Image.open(p) as img:
                    img.verify()
            except Exception:
                self.send_error(415, "Not a supported image")
                return
            content_type = mimetypes.guess_type(str(p))[0] or "image/jpeg"
            data = p.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", "max-age=3600")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        self.send_error(404)

    def do_POST(self) -> None:
        if not self.trusted_request():
            return
        global ACTIVE_POSTS
        action = urllib.parse.urlparse(self.path).path
        exclusive = action in ("/api/update/install", "/api/lifecycle/stop")
        with LIFECYCLE_LOCK:
            if QUIESCING.is_set() or (exclusive and ACTIVE_POSTS):
                error_response(self, "有其他操作正在进行，请稍后重试", 409)
                return
            if exclusive:
                QUIESCING.set()
            ACTIVE_POSTS += 1
        accepted = False
        try:
            if action == "/api/lifecycle/stop":
                if (not HTTP_SERVER or self.headers.get("Origin") or
                        self.headers.get("X-Assistant-Stop") != "local" or
                        read_json(self) != background_service.identity(APP_ROOT)):
                    raise ValueError("停止请求与当前安装不匹配")
                reason = update_install_block_reason()
                if reason:
                    raise PublishError(reason)
                accepted = True
                begin_shutdown()
                json_response(self, {"ok": True}, 202)
                return
            accepted = self._post() is True
        except PublishError as exc:
            error_response(self, str(exc), 409)
        except UpdateError as exc:
            error_response(self, str(exc), 502)
        except ValueError as exc:
            error_response(self, str(exc), 400)
        except subprocess.TimeoutExpired:
            error_response(self, "命令执行超时，发布页可能卡住了", 504)
        except Exception as exc:
            error_response(self, str(exc), 500)

        finally:
            with LIFECYCLE_LOCK:
                ACTIVE_POSTS -= 1
                if exclusive and not accepted and not QUEUE_STOP.is_set():
                    QUIESCING.clear()

    def import_material_image(self) -> None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise ValueError("图片数据长度无效") from exc
        if length <= 0:
            raise ValueError("没有收到图片数据")
        if length > MAX_IMPORT_IMAGE_BYTES:
            raise ValueError("单张拖入图片不能超过 100MB")
        raw = self.rfile.read(length)
        if len(raw) != length:
            raise ValueError("图片数据未完整接收，请重新拖入")
        filename = urllib.parse.unquote(self.headers.get("X-File-Name", ""))
        target = store_imported_image(filename, raw)
        json_response(self, {
            "ok": True,
            "path": str(target),
            "folder_path": str(target.parent),
        })

    def _post(self) -> None:
        path = urllib.parse.urlparse(self.path).path
        if path.startswith('/api/distribution/') or path.startswith('/api/vision/'):
            payload=read_json(self);app=sys.modules[__name__]
            profile=require_active_profile(payload)
            service,plans=distribution_services()
            if payload.get('id'):
                matched=service.snapshot(batch_id=payload['id'])['batches']
                if not matched or matched[0]['profile']!=profile:
                    raise ValueError('分发任务不属于当前账号，请刷新后重试')
            action=path.rsplit('/',1)[-1]
            if action.startswith('plan-'):
                identity={'plan_id':payload.get('plan_id'),'version':payload.get('version')}
                if not isinstance(identity['plan_id'],str) or type(identity['version']) is not int:
                    raise ValueError('计划编号或版本缺失，请刷新页面')
                if not identity['plan_id'] and action not in ('plan-save','plan-preview','plan-preview-confirm','plan-preview-cancel'):
                    raise ValueError('请先保存每日计划')
            if path.startswith('/api/vision/'):
                if action=='save':result={'vision':vision_service.save(app,payload)}
                elif action=='test':result=vision_service.test(app,payload)
                elif action=='generate':result={'copy':vision_service.generate(app,payload)}
                else:raise ValueError('未知识图操作')
            elif action=='create':result=service.create(payload)
            elif action=='build-many':
                require_active_profile(payload)
                result=plans.build_many(profile,payload.get('config') or {},payload.get('count',15))
            elif action=='approve-many':
                require_active_profile(payload)
                result=service.approve_many(profile,payload.get('ids'))
            elif action=='rebook':result=service.rebook(payload)
            elif action=='resume':result=service.resume(payload['id'],payload.get('remaining_only') is True,payload.get('platforms'))
            elif action=='cancel':result=service.cancel(payload['id'])
            elif action=='resolve':
                if payload.get('state')=='not_received' and payload.get('step_updated_at') is None:
                    raise ValueError('请刷新页面后重新核对原回执')
                result=service.resolve(payload)
            elif action=='marks':
                # 已发布标记与目录改名清单：只读回数据库，不做推断。
                import published_marks
                with app.db_connection() as db:published_marks.init(db)
                result={'marks':published_marks.plan(app)}
            elif action=='rename':
                # 素材盘重新挂载后补做改名；仍然走同一套冲突、占用和哈希核对。
                import published_marks
                if not payload.get('batch'):raise ValueError('请指定要补做改名的任务')
                result={'rename':published_marks.rename(app,str(payload['batch']))}
            elif action=='reconcile':result=service.reconcile(payload['id'],payload['platform'])
            elif action=='confirm-channels-video':result=service.confirm_channels_video(payload)
            elif action=='plan-save':
                result={'plan':plans.save(profile,payload.get('config') or {},name=payload.get('name'),**identity)}
            elif action=='plan-enable':
                result={'plan':plans.enabled(profile,payload.get('enabled') is True,
                                             payload.get('auto_submit_confirmed') is True,**identity)}
            elif action=='plan-host-preview':
                result={'plan':plans.enabled(profile,True,payload.get('auto_submit_confirmed') is True,
                                             preview_id=str(payload.get('preview_id') or ''),**identity)}
            elif action=='plan-archive':result={'plan':plans.archive(profile,**identity)}
            elif action=='plan-preview':result={'preview':plans.preview(profile,payload.get('config') or {},**identity)}
            elif action=='plan-preview-confirm':
                result=plans.confirm_preview(profile,payload.get('preview_id'),str(payload.get('action') or ''),
                                             payload.get('confirmed') is True,**identity)
            elif action=='plan-preview-cancel':
                result={'preview':plans.cancel_preview(profile,payload.get('preview_id'),**identity)}
            elif action=='plan-category':
                result={'plan':plans.remember_category(profile,payload.get('client'),payload.get('category'),**identity)}
            elif action=='plan-build':result=plans.build(profile,**identity)
            elif action=='plan-run-once':
                slot=str(payload.get('slot') or '').strip()
                if slot and not re.fullmatch(r'\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}',slot):
                    raise ValueError('单次时段格式应为 YYYY-MM-DD HH:MM，或留空立即执行')
                result=plans.build_once(profile,slot.replace('T',' ') or None,**identity)
            elif action=='persona-research':result=vision_service.research_persona(app,payload)
            elif action=='persona-save':
                platform=payload.get('platform')
                if platform not in ('xhs','douyin','channels'):raise ValueError('平台无效')
                if payload.get('confirmed') is not True:raise ValueError('请先确认账号定位内容')
                brief=str(payload.get('brief') or '').strip()
                if len(brief)>40000:raise ValueError('账号补充信息最多 40000 字')
                db_set_setting(f'distribution_persona:{profile}:{platform}',{'brief':brief,'confirmed_at':now_iso()})
                result={'message':'已确认并保存，后续生成文案会重新读取'}
            else:raise ValueError('未知分发操作')
            json_response(self,{'ok':True,**result});return
        if path.startswith("/api/platforms/"):
            global PLATFORM_PUBLISHER
            if PLATFORM_PUBLISHER is None:
                PLATFORM_PUBLISHER = Publisher(sys.modules[__name__])
            payload = read_json(self)
            result = PLATFORM_PUBLISHER.handle(path.rsplit("/", 1)[-1], payload)
            json_response(self, {"ok": True, **result})
            return
        if path == "/api/material/import":
            self.import_material_image()
            return
        payload = read_json(self)
        if path in ("/api/copy/settings", "/api/copy/preview", "/api/copy/trial"):
            json_response(self, copy_editor_action(path, payload))
            return
        if path == "/api/copy/fixed":
            json_response(self, {"ok": True, "fixed_template": save_fixed_template(payload)})
            return
        if path == "/api/profile/samples":
            profile = str(payload.get("profile_dir") or active_profile_dir())
            if profile != active_profile_dir():
                raise PublishError("账号已切换，请重新打开账号画像")
            saved_samples = save_copy_samples(profile, payload.get("samples") or [])
            json_response(self, {"ok": True, "profile_dir": profile, "samples": saved_samples})
            return
        if path == "/api/profile/save":
            profile = str(payload.get("profile_dir") or active_profile_dir())
            if profile != active_profile_dir():
                raise PublishError("账号已切换，请重新打开账号画像")
            prompts = payload.get("prompts") or {}
            if not isinstance(prompts, dict):
                raise ValueError("提示词格式无效")
            saved = {key: str(prompts.get(key) or default).strip()[:10000] for key, default in DEFAULT_COPY_PROMPTS.items()}
            windows = normalize_schedule_windows(payload["schedule_windows"]) if "schedule_windows" in payload else None
            result = save_manual_profile(profile, payload)
            if windows is not None:
                db_set_setting("schedule_windows", windows)
                preferred = str(db_get_setting("default_schedule_window", "") or "").strip()
                if preferred not in windows:
                    preferred = windows[0]
                    db_set_setting("default_schedule_window", preferred)
            db_set_setting(f"copy_prompts:{profile}", saved)
            samples = save_copy_samples(profile, payload["samples"]) if "samples" in payload else get_copy_samples(profile)
            json_response(self, {
                "ok": True,
                "profile_dir": profile,
                "profile": result,
                "prompts": saved,
                "samples": samples,
                "schedule_windows": db_get_setting("schedule_windows", []),
                "default_schedule_window": db_get_setting("default_schedule_window", ""),
            })
            return
        if path == "/api/publish/preferences":
            profile = str(payload.get("profile_dir") or active_profile_dir())
            if profile != active_profile_dir():
                raise PublishError("账号已切换，请刷新后重新设置发布方式")
            save_publish_preferences(profile, payload)
            json_response(self, {"ok": True})
            return
        if path == "/api/draft":
            profile = require_active_profile(payload)
            draft = save_publish_draft(profile, payload.get("draft"))
            json_response(self, {"ok": True, "profile_dir": profile, "draft": draft})
            return
        if path.startswith("/api/automation/") or path.startswith("/api/notifications/"):
            self.automation_post(path, payload)
            return
        if path == "/api/update/install":
            block_reason = update_install_block_reason()
            if block_reason:
                error_response(self, block_reason, 409)
                return
            state = check_for_update(APP_VERSION)
            release = state["release"]
            requested_version = str(payload.get("version") or "").strip().removeprefix("v")
            if not state["update_available"] or requested_version != release["version"]:
                error_response(self, "版本信息已变化，请重新检查更新", 409)
                return
            if not HTTP_SERVER or HTTP_SERVER.server_port != background_service.PORT:
                raise UpdateError("仅能从当前安装的主服务执行在线升级")
            launch_update(release, APP_ROOT, os.getpid())
            begin_shutdown()
            json_response(self, {"ok": True, "accepted": True, "version": release["version"]}, 202)
            return True
        if path == "/api/config":
            if payload.get("profile_dir") and payload["profile_dir"] != active_profile_dir():
                raise PublishError("后台任务已切换账号，请刷新后再保存当前账号设置")
            if "original_enabled" in payload and type(payload["original_enabled"]) is not bool:
                raise ValueError("原创声明设置必须为布尔值")
            if "folder_order" in payload:
                order = str(payload.get("folder_order") or "").strip()
                payload["folder_order"] = FOLDER_ORDER_LATEST if order == FOLDER_ORDER_LATEST else FOLDER_ORDER_SEQUENTIAL
            schedule_windows = None
            if "schedule_windows" in payload:
                schedule_windows = normalize_schedule_windows(payload.get("schedule_windows"))
                payload["schedule_windows"] = schedule_windows
            if "default_schedule_window" in payload or schedule_windows is not None:
                windows = schedule_windows if schedule_windows is not None else db_get_setting(
                    "schedule_windows", ["早上 10:00", "晚上 22:00-24:00"]
                )
                if not isinstance(windows, list):
                    raise ValueError("发布时间段列表格式无效")
                preferred_window = str(
                    payload.get("default_schedule_window", db_get_setting("default_schedule_window", "")) or ""
                ).strip()
                if schedule_windows is not None:
                    if preferred_window not in windows:
                        preferred_window = windows[0]
                    payload["default_schedule_window"] = preferred_window
                elif preferred_window and preferred_window not in {str(item) for item in windows if item}:
                    raise ValueError("默认时间段必须来自当前账号已保存的时间段列表")
            local_templates = None
            if "local_topic_templates" in payload:
                local_templates = publishing_resources.normalize_templates(payload["local_topic_templates"])
            manual_albums = None
            if "manual_albums" in payload:
                items = payload["manual_albums"]
                if not isinstance(items, list) or len(items) > 50:
                    raise ValueError("最多保存 50 个常用合集")
                manual_albums = []
                for item in items:
                    name = str(item or "").strip()
                    if not name:
                        continue
                    if len(name) > 100:
                        raise ValueError("合集名称不能超过 100 字")
                    if name not in manual_albums:
                        manual_albums.append(name)
            if payload.get("text_provider", "deepseek") not in {"deepseek", "pptoken"}:
                raise ValueError("模型平台无效")
            try:
                save_cover_settings(payload)
            except cover_service.CoverError as exc:
                error_response(self, str(exc), exc.status)
                return
            if "pace_min" in payload or "pace_max" in payload:
                try:
                    low = float(payload.get("pace_min", db_get_setting("pace_min", 40)))
                    high = float(payload.get("pace_max", db_get_setting("pace_max", 90)))
                except (TypeError, ValueError):
                    raise ValueError("发布节奏时长必须是数字")
                if not 15 <= low <= 600 or not 15 <= high <= 900 or low > high:
                    raise ValueError("发布节奏需满足 15 秒 ≤ 下限 ≤ 上限 ≤ 900 秒")
                payload["pace_min"], payload["pace_max"] = low, high
            if "pace_cap" in payload:
                try:
                    cap = float(payload["pace_cap"] or 0)
                except (TypeError, ValueError):
                    raise ValueError("发布节奏上限必须是数字")
                if cap and not 15 <= cap <= 900:
                    raise ValueError("单条最长耗时需在 15–900 秒之间，或填 0 表示不限制")
                payload["pace_cap"] = cap
            if "pace_test" in payload and type(payload["pace_test"]) is not bool:
                raise ValueError("测试模式设置必须为布尔值")
            for key in (
                "root_path",
                "default_album",
                "default_location",
                "default_schedule_time",
                "default_schedule_window",
                "schedule_windows",
                "topic_templates",
                "daily_limit",
                "pace_min",
                "pace_max",
                "pace_cap",
                "pace_test",
                "visibility",
                "copy_engine",
                "original_enabled",
                "deepseek_model",
                "text_provider",
                "text_base_url",
                "pptoken_model",
                "moments_tag",
                "folder_order",
                "human_pace",
            ):
                if key in payload:
                    db_set_setting(key, payload[key])
            if payload.get("deepseek_api_key"):
                db_set_setting("deepseek_api_key", payload["deepseek_api_key"])
            if payload.get("pptoken_api_key"):
                db_set_setting("pptoken_api_key", payload["pptoken_api_key"])
            if local_templates is not None:
                db_set_setting("local_topic_templates", local_templates)
            if manual_albums is not None:
                db_set_setting("manual_albums", manual_albums)
            json_response(self, {"ok": True})
            return
        if path == "/api/publishing/activities":
            from publish_checks import page_for
            with BROWSER_LOCK:
                profile = require_active_profile(payload)
                client = select_profile_connection(profile)
                check_task_identity({"expected_user_id": account_identity(profile).get("user_id"), "expected_client":client})
                page = page_for(XHS_SKILL_DIR, client=client)
                activities = page.evaluate("""(() => {
                    if (location.hostname !== 'creator.xiaohongshu.com' || !document.querySelector('.publish-page-content-setting-content'))
                        throw Error('请先在当前账号的官方小红书发布页添加素材，再读取活动');
                    return [...new Set([...document.querySelectorAll('.activity-card .activity-name')]
                        .filter(e => e.getClientRects().length).map(e => e.innerText.trim()).filter(Boolean))];
                })()""")
            json_response(self, {"ok": True, "activities": activities})
            return
        if path == "/api/publishing/resources/sync":
            profile = str(payload.get("profile_dir") or active_profile_dir())
            json_response(self, {"ok": True, "profile_dir": profile, "resources": sync_publishing_resources(profile)})
            return
        if path == "/api/model/test":
            profile = str(payload.get("profile_dir") or active_profile_dir())
            if profile != active_profile_dir():
                raise PublishError("账号已切换，请刷新后重新测试模型")
            setting_keys = {
                "text_provider", "text_base_url", "pptoken_model", "pptoken_api_key",
                "deepseek_model", "deepseek_api_key",
            }
            temporary_settings = {key: payload[key] for key in setting_keys if key in payload}
            json_response(self, check_text_model_connection(profile, temporary_settings))
            return
        if path == "/api/schedule/preview":
            window = payload.get("schedule_window") or ""
            if not window:
                error_response(self, "请选择发布时间段", 400)
                return
            # The preview is submitted to XHS as native scheduled publishing,
            # which requires at least one hour of lead time.
            schedule_time = resolve_planned_schedule_time(
                str(window),
                profile_dir=str(payload.get("profile_dir") or active_profile_dir()),
                min_lead_minutes=65,
            )
            json_response(self, {"ok": True, "schedule_time": schedule_time})
            return
        if path == "/api/queue/enqueue":
            queued_payload = payload.get("payload") or {}
            # Queue requests carry the actual task under ``payload``. Validate
            # both contexts before touching reservations or freezing files so a
            # stale page cannot enqueue work for another Chrome account.
            profile = require_active_profile(payload)
            nested_profile = require_active_profile(queued_payload)
            if nested_profile != profile:
                raise PublishError("请求中的账号资料不一致，请刷新后再提交")
            queued_payload = {**queued_payload, "profile_dir": profile}
            if manual_pending(profile):
                raise PublishError("当前账号还有待人工确认的发布页面，请先确认已发布或放弃待确认记录，避免覆盖")
            if not queued_payload.get("images") or not queued_payload.get("title") or not queued_payload.get("content"):
                error_response(self, "入队前必须确认图片、标题和正文", 400)
                return
            try:
                schedule_time = resolve_queue_schedule(
                    queued_payload,
                    str(payload.get("schedule_time") or queued_payload.get("schedule_time") or ""),
                )
            except ValueError as exc:
                error_response(self, str(exc), 409)
                return
            identity = account_identity(profile)
            if not identity.get("user_id"):
                raise PublishError("请先检测登录并识别当前小红书用户 ID")
            queued_payload = freeze_payload({**queued_payload, "schedule_time": schedule_time, "schedule_epoch": datetime.fromisoformat(schedule_time).timestamp(), "expected_user_id": identity["user_id"], "strict_fields": True})
            job = enqueue_job(queued_payload, schedule_time)
            set_manual_queue_enabled(profile, True)
            db_set_setting("queue_enabled", True)
            start_queue_worker()
            QUEUE_WAKE.set()
            json_response(self, {"ok": True, "job": job})
            return
        if path == "/api/plan/generate":
            profile = require_active_profile(payload)
            created = automation_engine().build_review_batch(
                profile,
                payload.get("total", 1),
                payload.get("daily", 1),
                str(payload.get("root_path") or ""),
                str(payload.get("copy_mode") or "") or None,
                str(payload.get("keyword") or ""),
                selection=payload.get("selection"),
            )
            json_response(self, {"ok": True, "created": created, "profile_dir": profile, "items": queue_rows(profile_dir=profile)})
            return
        if path == "/api/plan/confirm":
            profile = require_active_profile(payload)
            ids = payload.get("ids") or ([payload["id"]] if payload.get("id") else [])
            changed = automation_engine().confirm_drafts(profile, ids)
            json_response(self, {"ok": True, "confirmed": changed, "items": queue_rows(profile_dir=profile)})
            return
        if path == "/api/plan/update":
            profile = require_active_profile(payload)
            automation_engine().update_draft(profile, payload["id"], payload.get("fields") or {})
            json_response(self, {"ok": True, "items": queue_rows(profile_dir=profile)})
            return
        if path == "/api/plan/run":
            profile = require_active_profile(payload)
            ids = automation_engine().reviewed_draft_ids(profile)
            if not ids:
                error_response(self, "还没有已确认的队列，请先逐条确认或批量确认", 400)
                return
            automation_engine().approve(profile, ids)
            json_response(self, {"ok": True, "started": len(ids), "profile_dir": profile, "items": queue_rows(profile_dir=profile)})
            return
        if path == "/api/queue/start":
            profile = require_active_profile(payload)
            pending = [row for row in queue_rows(profile_dir=profile) if row["status"] == "queued"]
            if not pending:
                error_response(self, "没有待提交的已确认任务", 400)
                return
            set_manual_queue_enabled(profile, True)
            db_set_setting("queue_enabled", True)
            start_queue_worker()
            QUEUE_WAKE.set()
            json_response(self, {"ok": True, "profile_dir": profile, "items": queue_rows(profile_dir=profile), "enabled": True})
            return
        if path == "/api/queue/pause":
            profile = require_active_profile(payload)
            pause_manual_queue(profile)
            QUEUE_WAKE.set()
            json_response(self, {"ok": True, "profile_dir": profile, "items": queue_rows(profile_dir=profile), "enabled": False})
            return
        if path == "/api/queue/clear":
            profile = require_active_profile(payload)
            scope = str(payload.get("scope") or "").strip()
            if scope not in {"current", "all"}:
                raise ValueError("清除范围无效")
            job_id = None
            if scope == "current":
                try:
                    job_id = int(payload.get("job_id"))
                except (TypeError, ValueError):
                    raise ValueError("请指定要清除的队列任务") from None
            active_statuses = ("submitting", "reviewed_page")
            active_marks = ",".join("?" for _ in active_statuses)

            def active_count(db) -> int:
                return db.execute(
                    f"SELECT COUNT(*) FROM publish_jobs WHERE profile_dir=? AND status IN ({active_marks})",
                    (profile, *active_statuses),
                ).fetchone()[0]

            with db_connection() as db:
                active = active_count(db)
            if active:
                error_response(self, f"当前账号有 {active} 条任务正在填入或提交中，暂时不能清除。请等待完成后再试。", 409)
                return
            with BROWSER_LOCK:
                with db_connection() as db:
                    db.row_factory = sqlite3.Row
                    active = active_count(db)
                    if active:
                        error_response(self, f"当前账号有 {active} 条任务正在填入或提交中，暂时不能清除。请等待完成后再试。", 409)
                        return
                    if scope == "current":
                        row = db.execute(
                            "SELECT id FROM publish_jobs WHERE id=? AND profile_dir=?", (job_id, profile)
                        ).fetchone()
                        if not row:
                            error_response(self, "队列里找不到这条任务，可能已被清除。", 404)
                            return
                        ids = [int(row["id"])]
                    else:
                        ids = [
                            int(row["id"])
                            for row in db.execute(
                                "SELECT id FROM publish_jobs WHERE profile_dir=? ORDER BY id", (profile,)
                            ).fetchall()
                        ]
                    unknown_cleared = 0
                    if ids:
                        marks = ",".join("?" for _ in ids)
                        unknown_cleared = db.execute(
                            f"SELECT COUNT(*) FROM publish_jobs WHERE id IN ({marks}) AND status='unknown'", ids
                        ).fetchone()[0]
                        if unknown_cleared:
                            raise ValueError("队列含结果不明的任务，请先逐条核实，未清除任何任务")
                        db.execute(f"DELETE FROM publish_jobs WHERE id IN ({marks})", ids)
                        db.execute(f"DELETE FROM automation_materials WHERE job_id IN ({marks})", ids)
            QUEUE_WAKE.set()
            json_response(self, {
                "ok": True,
                "profile_dir": profile,
                "cleared": len(ids),
                "unknown_cleared": unknown_cleared,
                "items": queue_rows(profile_dir=profile),
                "enabled": manual_queue_enabled(profile),
            })
            return
        if path == "/api/material/cover":
            root = str(payload.get("root_path") or "")
            video = str(payload.get("video_path") or "")
            cover = ""
            if root and video:
                # 已发小红书的成片仍可补其他平台，保留其独立封面。
                for item in material_catalog.scan(root, kind="video", include_published=True):
                    if video in (item.get("files") or []):
                        if item.get("cover_conflict"):
                            raise ValueError(item["cover_conflict"])
                        cover = item.get("cover") or ""
                        break
            json_response(self, {"ok": True, "cover": cover})
            return
        if path == "/api/scan":
            root = payload.get("root_path") or db_get_setting("root_path", "")
            mode = str(payload.get("folder_order") or folder_order_mode())
            profile = str(payload.get("profile_dir") or active_profile_dir())
            targets = payload.get("targets") or ["xhs"]
            candidates = scan_folders(root, targets, profile=profile)
            total = len(candidates)
            if mode == FOLDER_ORDER_LATEST:
                candidates.sort(key=lambda c: c.latest_mtime, reverse=True)
            json_response(self, {
                "ok": True,
                "folder_order": mode,
                "exhausted": mode == FOLDER_ORDER_LATEST and total > 0 and not candidates,
                "items": [asdict(c) for c in candidates[:80]],
            })
            return
        if path == "/api/hot/open":
            profile = str(payload.get("profile_dir") or "")
            keyword = str(payload.get("keyword") or "").strip()
            if profile != active_profile_dir() or profile not in {p["dir"] for p in chrome_profiles()}:
                raise ValueError("当前 Chrome 账号已变化，请重新选择")
            if not keyword or len(keyword) > 200:
                raise ValueError("请输入不超过 200 字的搜索关键词")
            chrome = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
            url = "https://www.xiaohongshu.com/search_result?" + urllib.parse.urlencode({"keyword": keyword})
            subprocess.Popen([chrome, f"--profile-directory={profile}", "--new-tab", url])
            json_response(self, {"ok": True})
            return
        if path == "/api/recommend":
            root = payload.get("root_path") or db_get_setting("root_path", "")
            mode = str(payload.get("folder_order") or folder_order_mode())
            profile = str(payload.get("profile_dir") or active_profile_dir())
            scanned = scan_folders(root, payload.get("targets") or ["xhs"], profile=profile)
            candidates = sorted(scanned, key=lambda c: -c.latest_mtime) if mode == FOLDER_ORDER_LATEST else scanned
            if not candidates:
                error_response(
                    self,
                    FOLDER_ORDER_LATEST_EMPTY if scanned else "没有找到包含图片的素材文件夹",
                    404,
                )
                return
            candidate = candidates[0]
            data = asdict(candidate)
            data["selected_images"] = choose_image_group(candidate.images, int(payload.get("max_images") or MAX_NOTE_IMAGES))
            json_response(self, {"ok": True, "item": data})
            return
        if path in ("/api/polish", "/api/generate"):
            payload['profile_dir'] = require_active_profile(payload)
        if path == "/api/polish":
            json_response(self, {"ok": True, "copy": polish_copy(payload)})
            return
        if path == "/api/generate":
            json_response(self, {"ok": True, "copy": generate_copy(payload)})
            return
        if path == "/api/choose-app":
            script = 'POSIX path of (choose file with prompt "选择本地编辑软件（如 Photoshop.app）")'
            proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=600)
            if proc.returncode != 0:
                # 用户取消选择不算错误
                json_response(self, {"ok": True, "path": "", "cancelled": True})
                return
            app_path = proc.stdout.strip()
            if app_path:
                db_set_setting("editor_app_path", app_path)
            json_response(self, {"ok": True, "path": app_path})
            return
        if path == "/api/choose-folder":
            script = 'POSIX path of (choose folder with prompt "选择素材文件夹")'
            proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=600)
            if proc.returncode != 0:
                json_response(self, {"ok": True, "path": "", "cancelled": True})
                return
            folder = proc.stdout.strip().rstrip("/")
            json_response(self, {"ok": True, "path": folder})
            return
        if path == "/api/open-editor":
            paths = [p for p in (payload.get("paths") or []) if p]
            if not paths:
                error_response(self, "没有可打开的图片", 400)
                return
            for p in paths:
                if not os.path.exists(p):
                    error_response(self, f"文件不存在：{p}", 400)
                    return
            app_path = payload.get("app_path") or db_get_setting("editor_app_path", "")
            if app_path:
                cmd = ["open", "-a", app_path] + paths
            else:
                cmd = ["open"] + paths
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            if proc.returncode != 0:
                error_response(self, proc.stderr or "打开本地软件失败", 500)
                return
            json_response(self, {"ok": True, "opened": len(paths), "app": app_path})
            return
        if path == "/api/profile":
            max_count = int(payload.get("max_count") or 20)
            result = generate_account_profile(
                max_count=max_count,
                manual_keywords=str(payload.get("manual_keywords") or "").strip(),
                manual_topics=str(payload.get("manual_topics") or "").strip(),
                manual_notes=str(payload.get("manual_notes") or "").strip(),
                expected_profile=str(payload.get("profile_dir") or "") or None,
                source_mode=str(payload.get("source_mode") or "recent"),
            )
            if result.get("ok"):
                json_response(self, result)
            else:
                error_response(self, result.get("error") or "生成画像失败", 500)
            return
        if path == "/api/validate":
            validate_note_image_count(payload.get("images") or [])
            if payload.get("publish_mode") == "scheduled" and not payload.get("schedule_time"):
                try:
                    payload = {
                        **payload,
                        "schedule_time": resolve_planned_schedule_time(
                            str(payload.get("schedule_window") or ""),
                            profile_dir=str(payload.get("profile_dir") or active_profile_dir()),
                        ),
                    }
                except ValueError as exc:
                    json_response(
                        self,
                        {
                            "ok": True,
                            "warnings": [str(exc)],
                            "today_usage_count": today_usage_count(),
                            "daily_limit": int(db_get_setting("daily_limit", 3)),
                        },
                    )
                    return
            warnings = content_warnings(payload)
            json_response(
                self,
                {
                    "ok": True,
                    "warnings": warnings,
                    "schedule_time": payload.get("schedule_time") or "",
                    "today_usage_count": today_usage_count(),
                    "daily_limit": int(db_get_setting("daily_limit", 3)),
                },
            )
            return
        if path == "/api/xhs/check-login":
            with BROWSER_LOCK:
                result = run_xhs_cli(["check-login"], timeout=35)
                identity = refresh_account_identity() if result.get("ok") else None
            json_response(self, {"ok": result["ok"], "result": result, "account": identity})
            return
        if path == "/api/moments/publish":
            text = (payload.get("text") or "").strip()
            images = payload.get("images") or []
            if not text and not images:
                error_response(self, "朋友圈文案和图片不能都为空", 400)
                return
            moments_payload = {
                "images": images[:9],
                "text": text,
                "tag": (payload.get("tag") or db_get_setting("moments_tag", "")).strip(),
                "dryRun": payload.get("dryRun", True),
            }
            result = run_moments_cli(moments_payload, timeout=280)
            data = result.get("json") or {}
            if result["ok"]:
                json_response(self, {"ok": True, "result": data})
            else:
                error_response(self, (data.get("error") or result.get("stderr") or "朋友圈引擎执行失败")[:300], 500)
            return
        if path == "/api/logo/library/select":
            profile = str(payload.get("profile_dir") or active_profile_dir())
            if profile != active_profile_dir():
                raise PublishError("后台任务已切换浏览器账号，请稍后重新选择账号")
            item = next((entry for entry in logo_library_items() if entry["id"] == str(payload.get("id") or "")), None)
            if not item:
                error_response(self, "LOGO 不存在或已被删除", 404)
                return
            set_account_logo_path(profile, item["path"])
            json_response(self, {"ok": True, "path": item["path"], "items": logo_library_items()})
            return
        if path == "/api/logo/library/delete":
            target_id = str(payload.get("id") or "")
            items = logo_library_items()
            item = next((entry for entry in items if entry["id"] == target_id), None)
            if not item:
                error_response(self, "LOGO 不存在或已被删除", 404)
                return
            remaining = [entry for entry in items if entry["id"] != target_id]
            save_logo_library(remaining)
            try:
                Path(item["path"]).unlink(missing_ok=True)
            except OSError:
                pass
            forget_logo_path(item["path"])
            json_response(self, {"ok": True, "items": remaining})
            return
        if path == "/api/logo/upload":
            if payload.get("profile_dir") and payload["profile_dir"] != active_profile_dir():
                raise PublishError("后台任务已切换浏览器账号，请稍后重新选择账号再上传 LOGO")
            kind = "watermark" if payload.get("kind") == "watermark" else "logo"
            data_b64 = str(payload.get("data_base64") or "")
            if "," in data_b64:  # data:image/png;base64,xxx
                data_b64 = data_b64.split(",", 1)[1]
            if not data_b64:
                error_response(self, "没有收到图片数据", 400)
                return
            import base64

            try:
                raw = base64.b64decode(data_b64)
            except Exception:
                error_response(self, "图片数据解码失败", 400)
                return
            if kind == "logo":
                items = logo_library_items()
                digest = hashlib.sha256(raw).hexdigest()
                existing = next((entry for entry in items if entry.get("hash") and entry["hash"] == digest), None)
                if existing:
                    if payload.get("library_only") is not True:
                        set_account_logo_path(active_profile_dir(), existing["path"])
                    json_response(self, {"ok": True, "path": existing["path"], "items": items, "selected_id": existing["id"], "reused": True})
                    return
                if len(items) >= LOGO_LIBRARY_LIMIT:
                    error_response(self, f"LOGO 素材库已满（{LOGO_LIBRARY_LIMIT}/{LOGO_LIBRARY_LIMIT}），请先在右侧素材库删除一个再上传", 400)
                    return
                LOGO_LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
                entry_id = uuid.uuid4().hex[:12]
                target = LOGO_LIBRARY_DIR / f"{entry_id}.png"
                save_overlay_png(target, raw)
                name = Path(str(payload.get("name") or "")).name or f"LOGO-{entry_id}"
                items.append({
                    "id": entry_id,
                    "name": name,
                    "path": str(target),
                    "hash": digest,
                    "created_at": datetime.now().isoformat(timespec="seconds"),
                })
                save_logo_library(items)
                if payload.get("library_only") is not True:
                    set_account_logo_path(active_profile_dir(), str(target))
                json_response(self, {"ok": True, "path": str(target), "items": logo_library_items(), "selected_id": entry_id})
                return
            imagefx.ASSETS_DIR.mkdir(parents=True, exist_ok=True)
            account_key = hashlib.sha256(active_profile_dir().encode()).hexdigest()[:12]
            target = imagefx.ASSETS_DIR / f"{account_key}-{kind}.png"
            save_overlay_png(target, raw)
            key = f"{kind}_path"
            db_set_setting(key, str(target))
            json_response(self, {"ok": True, "path": str(target)})
            return
        if path == "/api/logo/settings":
            if payload.get("profile_dir") and payload["profile_dir"] != active_profile_dir():
                raise PublishError("后台任务已切换浏览器账号，请稍后重新选择账号再保存水印")
            for key in FX_KEYS:
                if key in payload:
                    db_set_setting(key, payload[key])
            json_response(self, {"ok": True, "settings": get_fx_params()})
            return
        if path == "/api/collage":
            images = payload.get("images") or []
            if len(images) < 2:
                error_response(self, "拼图至少选择 2 张图片", 400)
                return
            layout = str(payload.get("layout") or "2x2")
            gap = int(payload.get("gap") or 8)
            bg = str(payload.get("bg") or "#ffffff")
            out_name = f"collage-{datetime.now().strftime('%Y%m%d-%H%M%S')}.jpg"
            out_path = PREPARED_DIR / out_name
            try:
                result_path = imagefx.make_collage(images, layout, gap, bg, out_path, params=get_fx_params())
            except Exception as exc:
                error_response(self, str(exc), 500)
                return
            json_response(self, {"ok": True, "path": str(result_path)})
            return
        if path == "/api/save-generated":
            # 保存前端 canvas 合成的拼图/AI封面到指定素材文件夹
            import base64

            raw = str(payload.get("data_base64") or "")
            folder = str(payload.get("folder") or "").strip()
            filename = str(payload.get("filename") or "").strip()
            if not raw or not folder or not filename:
                error_response(self, "缺少图片数据、目录或文件名", 400)
                return
            Path(folder).mkdir(parents=True, exist_ok=True)  # AI封面 等子目录不存在时自动创建
            if raw.startswith("data:"):
                raw = raw.split(",", 1)[1]
            if re.search(r"[/\\:\*\?\"<>\|]", filename):
                error_response(self, "文件名含非法字符", 400)
                return
            out_path = os.path.join(folder, filename)
            try:
                with open(out_path, "wb") as f:
                    f.write(base64.b64decode(raw))
            except Exception as exc:
                error_response(self, f"保存失败：{exc}", 500)
                return
            json_response(self, {"ok": True, "path": out_path})
            return
        if path == "/api/accounts/list":
            json_response(self, account_list())
            return
        if path == "/api/accounts/refresh":
            profile = str(payload.get("profile") or active_profile_dir())
            if not BROWSER_LOCK.acquire(blocking=False):
                error_response(self, "浏览器正在处理任务，请稍后刷新账号资料", 409)
                return
            try:
                result = refresh_account_identity(profile)
            except AccountMismatch as exc:
                json_response(self, exc.payload(), 409)
                return
            except PublishError as exc:
                error_response(self, str(exc), 409)
                return
            finally:
                BROWSER_LOCK.release()
            json_response(self, result)
            return
        if path == "/api/accounts/login":
            # 用户主动打开官方页，仅确认原账号或首次绑定。
            if not BROWSER_LOCK.acquire(blocking=False):
                error_response(self, "浏览器正在处理任务，请稍后再开始登录", 409)
                return
            try:
                result = open_account_login_page()
            finally:
                BROWSER_LOCK.release()
            json_response(self, result)
            return
        if path == "/api/accounts/login/cancel":
            cancel_account_login()
            json_response(self, {"ok": True})
            return
        if path == "/api/accounts/switch":
            profile_dir = str(payload.get("profile") or "").strip()
            previous_profile = active_profile_dir()
            previous_client = bridge_client(previous_profile) if profile_dir != previous_profile else ""
            if queue_master_enabled() and any(
                row["status"] in {"queued", "submitting", "reviewed_page"} for row in queue_rows()
            ):
                error_response(self, "队列正在提交，请先暂停队列再切换账号", 409)
                return
            workspace: dict[str, Any] = {"ok": False, "reason": "账号未变化"}
            minimized: dict[str, Any] = {"ok": False, "reason": "账号未变化"}
            try:
                with BROWSER_LOCK:
                    switched = switch_chrome_profile(profile_dir)
                    identity = refresh_account_identity(profile_dir)
                    if profile_dir != previous_profile:
                        workspace = focus_account_workspace(profile_dir, switched.get("client"))
                        minimized = minimize_previous_window(previous_client)
            except PublishError as exc:
                error_response(self, str(exc), 502)
                return
            json_response(
                self,
                {
                    "ok": True,
                    "ready": switched["ready"],
                    "profile": profile_dir,
                    "previous_profile": previous_profile,
                    "identity": identity["identity"],
                    "workspace": workspace,
                    "previous_window": minimized,
                    "login_stdout": switched["login"].get("stdout", "")[-200:],
                },
            )
            return
        if path == "/api/accounts/logout":
            # 退出当前账号：清掉当前 Chrome Profile 的小红书登录 Cookie（账号列表不受影响）
            with BROWSER_LOCK:
                profile_dir = active_profile_dir()
                result = run_xhs_cli(["delete-cookies"], timeout=30)
                if result["ok"]:
                    clear_account_identity(profile_dir)
            if result["ok"]:
                json_response(self, {"ok": True, "result": result})
            else:
                error_response(self, (result.get("stderr") or result.get("stdout") or "退出失败")[:300], 502)
            return
        if path == "/api/cover/config":
            # AI封面：平台/模型清单与本机保存的接入配置
            ensure_ai_defaults()
            base = db_get_setting("apiyi_base") or APIYI_BASE_DEFAULT
            key = db_get_setting("apiyi_key") or ""
            json_response(
                self,
                {
                    "ok": True,
                    "platforms": [{"id": "apiyi", "label": "API易"}],
                    "models": APIYI_MODELS,
                    "base_url": base,
                    "key_masked": mask_key(key),
                    "key_ready": bool(key),
                    "templates": db_get_setting("cover_templates") or COVER_TEMPLATES_DEFAULT,
                    "default_model": APIYI_MODELS[0]["id"],
                },
            )
            return
        if path == "/api/cover/templates":
            templates = [str(t).strip() for t in (payload.get("templates") or []) if str(t).strip()]
            db_set_setting("cover_templates", templates[:50])
            json_response(self, {"ok": True, "templates": templates[:50]})
            return
        if path == "/api/cover/generate":
            ensure_ai_defaults()
            try:
                if payload.get("platform", "apiyi") != "apiyi":
                    raise cover_service.CoverError("当前 AI 封面仅支持 API易，请重新选择平台", 400)
                result = cover_service.generate_cover(
                    payload, db_get_setting("apiyi_key") or "",
                    db_get_setting("apiyi_base") or APIYI_BASE_DEFAULT, _ssl_context(),
                )
            except cover_service.CoverError as exc:
                error_response(self, str(exc), exc.status)
                return
            json_response(self, result)
            return
        if path == "/api/xhs/fill-publish":
            self.fill_publish(payload)
            return
        if path == "/api/xhs/publish-now":
            profile = require_active_profile(payload)
            if manual_pending(profile):
                raise PublishError("当前账号还有待人工确认的发布页面，请先确认已发布或放弃待确认记录，避免覆盖")
            identity = account_identity(profile)
            if not identity.get("user_id"):
                raise PublishError("请先识别当前小红书账号")
            if payload.get("publish_mode")=="scheduled" or payload.get("schedule_time"):
                raise PublishError("定时任务不能改为立即发布，请重新核对时间")
            frozen = freeze_payload({**payload, "profile_dir": profile, "publish_mode": "immediate", "schedule_time": "", "strict_fields": True, "expected_user_id": identity["user_id"]})
            job = enqueue_job(frozen, "")
            set_manual_queue_enabled(profile, True)
            db_set_setting("queue_enabled", True)
            start_queue_worker()
            QUEUE_WAKE.set()
            json_response(self, {"ok": True, "job": job})
            return
        if path == "/api/xhs/submit-publish":
            self.submit_publish(payload)
            return
        if path == "/api/xhs/click-publish":
            history_id = int(payload.get("history_id") or 0)
            if history_id <= 0:
                error_response(self, "缺少有效的历史记录 ID", 400)
                return
            result = submit_manual_pending(history_id, payload)
            if result["ok"]:
                json_response(self, result)
            else:
                error_response(
                    self,
                    (
                        result.get("message")
                        or result["result"].get("stderr")
                        or result["result"].get("stdout")
                        or "点击发布失败"
                    )[:300],
                    502,
                )
            return
        if path == "/api/xhs/click-publish-ignore":
            error_response(self, "提交前差异不能忽略，请核对账号、内容、素材和定时后重新填写", 409)
            return
        if path == "/api/history/mark-published":
            # 你在官方页面亲眼确认已发布，但软件没匹配到时，允许人工标注一次
            profile = require_active_profile(payload)
            item_id = int(payload.get("id") or 0)
            with db_connection() as db:
                row = db.execute(
                    "SELECT status, profile_dir FROM publish_history WHERE id=?", (item_id,)
                ).fetchone()
            if not row or row[1] != profile:
                raise ValueError("记录不存在或不属于当前账号")
            if row[0] not in ("prefilled", "unknown", "accepted", "scheduled", "reviewing"):
                raise ValueError("这条记录已经是其他状态，无需标注")
            update_history_status(item_id, "published")
            clear_manual_pending(item_id, profile)
            with db_connection() as db:
                saved = db.execute("SELECT archive_result FROM publish_history WHERE id=?", (item_id,)).fetchone()
            json_response(self, {"ok": True, "status": "published", "archive_result": saved[0] if saved else ""})
            return
        if path == "/api/history/confirm":
            profile = require_active_profile(payload)
            item_id = int(payload.get("id"))
            with db_connection() as db:
                row = db.execute("SELECT status,profile_dir FROM publish_history WHERE id=?", (item_id,)).fetchone()
            if not row or row[0] not in ("prefilled", "unknown", "scheduled", "accepted", "reviewing", "published"):
                raise ValueError("记录不存在或当前状态不能确认发布")
            if row[1] != profile:
                raise PublishError("这条记录属于另一个账号，请切换回对应账号再操作")
            receipt = verify_history_published(item_id)
            if receipt["status"] not in {"published", "reviewing", "scheduled"}:
                raise PublishError(f"笔记管理尚未确认发布：{receipt.get('reason') or receipt['status']}")
            clear_manual_pending(item_id, row[1])
            json_response(self, {"ok": True, **receipt})
            return
        if path == "/api/history/discard-pending":
            profile = str(payload.get("profile_dir") or active_profile_dir())
            pending = manual_pending(profile)
            if not pending or int(payload.get("id") or 0) != int(pending["history_id"]):
                raise ValueError("待确认记录已变化，请刷新")
            with db_connection() as db:
                changed = db.execute("""UPDATE publish_history SET status='abandoned'
                    WHERE id=? AND profile_dir=? AND status='prefilled'""", (pending["history_id"], profile)).rowcount
                if not changed:
                    raise ValueError("只有未提交的预填记录可丢弃，请先核实发布结果")
            clear_manual_pending(int(pending["history_id"]), profile)
            json_response(self, {"ok": True})
            return
        error_response(self, "未知接口", 404)

    def fill_publish(self, payload: dict[str, Any]) -> None:
        try:
            with BROWSER_LOCK:
                profile = str(payload.get("profile_dir") or active_profile_dir())
                if profile != active_profile_dir():
                    raise PublishError("账号已切换，请重新填入")
                identity = account_identity(profile)
                result = prepare_publish(payload)
                db_set_setting(f"manual_pending:{profile}", {"history_id": result["history_id"],
                    "title": payload.get("title"), "created_at": now_iso(),
                    "verification_payload": {**result["verification_payload"], "expected_user_id":identity.get("user_id")}})
            json_response(self, result)
        except PublishError as exc:
            error_response(self, str(exc), 400)
        return

    def submit_publish(self, payload: dict[str, Any]) -> None:
        try:
            profile = require_active_profile(payload)
            _ensure_xhs_not_halted(profile)
            if manual_pending(profile):
                raise PublishError("当前账号还有待人工确认的发布页面，请先确认已发布或放弃待确认记录，避免覆盖")
            if not payload.get("images") or not str(payload.get("title") or "").strip() or not str(payload.get("content") or "").strip():
                raise PublishError("请先确认图片、标题和正文")
            service, _ = distribution_services()
            result = service.submit_image(profile, {**payload, "profile_dir": profile})
            json_response(self, result)
        except PublishError as exc:
            error_response(self, str(exc), 400)
        return

    def automation_post(self, path, payload):
        engine = automation_engine()
        profile = str(payload.get("profile_dir") or active_profile_dir())
        if path == "/api/automation/save":
            engine.save_plan(profile, payload.get("config") or {})
        elif path == "/api/automation/bind":
            engine.bind_identity(profile)
        elif path == "/api/automation/enable":
            # 全自动启用必须带本人刚确认过的标记；后端不依赖界面是否弹过确认框。
            engine.set_enabled(profile, bool(payload.get("enabled")), payload.get("auto_submit_confirmed") is True)
        elif path == "/api/automation/build":
            engine.build_batch(profile, payload.get("limit", 10), preview=True)
        elif path == "/api/automation/apply":
            engine.apply_settings(profile)
        elif path == "/api/automation/approve":
            engine.approve(profile, payload.get("ids") or [])
        elif path == "/api/automation/cancel":
            engine.cancel(profile, payload["id"])
        elif path == "/api/automation/resolve":
            engine.resolve(profile, payload["id"], bool(payload.get("accepted")))
        elif path == "/api/automation/runtime":
            require_active_profile(payload)
            runtime = mac_runtime.configure(sys.modules[__name__], payload.get("login_start"), payload.get("prevent_sleep"))
            json_response(self, {**engine.snapshot(profile), "runtime": runtime})
            return
        elif path == "/api/notifications/save":
            mac_notifications.save_settings(sys.modules[__name__], payload)
        elif path == "/api/notifications/ack":
            mac_notifications.acknowledge(sys.modules[__name__], payload["id"])
        elif path == "/api/notifications/preview":
            config = {**mac_notifications.settings(sys.modules[__name__]), **{k: payload[k] for k in ("audio", "sound", "voice", "message", "burst_count") if k in payload}}
            config["burst_count"] = max(1, min(3, int(config["burst_count"])))
            if config["audio"] not in {"sound", "speech", "both", "silent", "custom"} or config["sound"] not in mac_notifications.SOUNDS:
                raise ValueError("提醒方式无效")
            mac_notifications.deliver(sys.modules[__name__], {"message": "这是一条测试提醒。系统通知是否显示取决于你的 macOS 通知设置。", "profile_dir": "提醒试听"}, config)
        elif path == "/api/notifications/import":
            script = 'POSIX path of (choose file with prompt "选择提醒录音（AIFF/WAV/MP3/M4A）")'
            proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=180)
            if proc.returncode:
                raise ValueError("已取消选择录音")
            mac_notifications.import_audio(sys.modules[__name__], proc.stdout.strip())
        else:
            raise ValueError("未知自动发布操作")
        json_response(self, engine.snapshot(profile))



def automation_engine() -> AutomationEngine:
    global AUTOMATION
    if AUTOMATION is None:
        AUTOMATION = AutomationEngine(sys.modules[__name__])
    return AUTOMATION


DISTRIBUTION=None
DAILY_PLANS=None
DISTRIBUTION_INIT_LOCK=threading.Lock()


def distribution_services(*, start=True):
    global DISTRIBUTION,DAILY_PLANS,PLATFORM_PUBLISHER
    with DISTRIBUTION_INIT_LOCK:
        if PLATFORM_PUBLISHER is None:PLATFORM_PUBLISHER=Publisher(sys.modules[__name__])
        PLATFORM_PUBLISHER.init()
        if DISTRIBUTION is None:
            DISTRIBUTION=DistributionService(sys.modules[__name__],PLATFORM_PUBLISHER)
            DAILY_PLANS=DailyPlans(sys.modules[__name__],DISTRIBUTION)
            if start:
                DISTRIBUTION.start()
        return DISTRIBUTION,DAILY_PLANS


@contextmanager
def running_services(*, check_only=False, gate=None):
    """一个库只能有一个调度者。先互斥再恢复数据库，避免第二个进程打断在途提交。"""
    global DISTRIBUTION, DAILY_PLANS, PLATFORM_PUBLISHER, AUTOMATION, QUEUE_THREAD
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with DB_PATH.with_suffix(".scheduler.lock").open("a") as lease:
        try:
            fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("本安装目录已有后台服务，请使用正在运行的发布助手") from None
        try:
            init_db()
            service, plans = distribution_services(start=False)
            if gate is not None:
                gate.close()
            if check_only:
                yield
                return
            QUIESCING.clear()
            start_queue_worker()
            automation_engine().start()
            service.start()
            plans.start()
            mac_runtime.apply_awake(sys.modules[__name__])
            yield
        finally:
            QUEUE_STOP.set()
            QUEUE_WAKE.set()
            threads = [QUEUE_THREAD]
            for worker in (DAILY_PLANS, DISTRIBUTION, AUTOMATION):
                if worker:
                    worker.stop.set()
                    threads.append(worker.thread)
            if AUTOMATION:
                threads.append(AUTOMATION.alert_thread)
            if DISTRIBUTION:
                DISTRIBUTION.wake.set()
            for thread in threads:
                if thread and thread.is_alive():
                    thread.join()
            marking = getattr(DAILY_PLANS, 'mark_thread', None)
            if marking and marking.is_alive():
                marking.join()
            mac_runtime.stop_awake()
            DISTRIBUTION = DAILY_PLANS = PLATFORM_PUBLISHER = AUTOMATION = QUEUE_THREAD = None


def main() -> None:
    global HTTP_SERVER
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", default=5818, type=int)
    parser.add_argument("--maintenance-fd", type=int)
    parser.add_argument("--check-upgrade", action="store_true")
    args = parser.parse_args()
    from contextlib import ExitStack
    with ExitStack() as gate:
        gate.enter_context(lifecycle.maintenance(APP_ROOT, shared=True, inherited=args.maintenance_fd))
        handler = UpgradeCheck if args.check_upgrade else Handler
        with ThreadingHTTPServer((args.host, args.port), handler) as server, running_services(
                check_only=args.check_upgrade, gate=gate):
            HTTP_SERVER = server
            server.daemon_threads = False
            print(f"XHS Assistant running at http://{args.host}:{server.server_port}", flush=True)
            try:
                if args.check_upgrade:
                    server.timeout = 20
                    server.handle_request()
                else:
                    server.serve_forever()
            finally:
                HTTP_SERVER = None


class UpgradeCheck(Handler):
    """试装只启动一次版本检查。无调度、回查、浏览器操作或页面服务。"""
    def do_GET(self):
        if self.path != "/api/version":
            self.send_error(404)
            return
        super().do_GET()

    def do_POST(self):
        self.send_error(403)




if __name__ == "__main__":
    main()
