"""按平台记录“已发布”，并给这一组的叶目录加平台标记。

规则（交接 01 的 B.4/B.5）：
- 首次确认已发布时按北京时间记下日期，之后补别的平台只追加平台代号，日期不变。
- 只改这一组自己的叶目录；年月、客户、含其他媒体的父目录都不改。
- 改名前后逐个文件比 SHA-256，内容被改写就算失败并回滚。
- 改名失败不影响“已发布”这个事实，只把原因写进记录，等人工修。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import material_catalog as catalog
import mark_recovery

BJ = timezone(timedelta(hours=8))
NAMES = {"xhs": "小红书", "douyin": "抖音", "channels": "视频号"}
IMAGES = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic", ".heif", ".bmp", ".tif", ".tiff"}
VIDEOS = {".mp4", ".mov", ".m4v", ".webm"}
# 年月/日期这类目录只用来分组，不能加发布标记。
_CALENDAR = re.compile(r"^(?:20)?\d{2}[年._/-]?(?:0?[1-9]|1[0-2])?[月._/-]?(?:0?[1-9]|[12]\d|3[01])?[日号]?$")
_ARCHIVE = {"已发布", "已使用", "archive"}


def init(db):
    mark_recovery.init(db)
    db.execute("""CREATE TABLE IF NOT EXISTS published_marks (
        batch TEXT NOT NULL, platform TEXT NOT NULL, profile TEXT NOT NULL,
        first_day TEXT NOT NULL, first_at REAL NOT NULL,
        evidence TEXT NOT NULL DEFAULT '{}', fingerprint TEXT NOT NULL DEFAULT '',
        folder_original TEXT NOT NULL DEFAULT '', folder_current TEXT NOT NULL DEFAULT '',
        rename_state TEXT NOT NULL DEFAULT '', rename_message TEXT NOT NULL DEFAULT '',
        expected_count INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(batch, platform))""")
    if "expected_count" not in {row[1] for row in db.execute("PRAGMA table_info(published_marks)")}:
        db.execute("ALTER TABLE published_marks ADD COLUMN expected_count INTEGER NOT NULL DEFAULT 0")
    db.execute("""CREATE TABLE IF NOT EXISTS folder_renames (
        id INTEGER PRIMARY KEY AUTOINCREMENT, batch TEXT NOT NULL,
        path_before TEXT NOT NULL, path_after TEXT NOT NULL,
        platforms TEXT NOT NULL DEFAULT '', state TEXT NOT NULL,
        message TEXT NOT NULL DEFAULT '', at REAL NOT NULL)""")


def today_day(now=None):
    return (now or datetime.now(BJ)).date()


def _stamp(day):
    return f"{day.year % 100:02d}.{day.month}.{day.day}"


def _parse_day(text):
    year, month, day = (int(part) for part in str(text).split("."))
    return date(2000 + year, month, day)


def _sha(path):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _media(folder):
    """目录里真正属于作品的媒体文件。"""
    found = []
    try:
        entries = list(folder.iterdir())
    except OSError:
        return found
    for path in entries:
        if path.name.startswith(".") or not path.is_file():
            continue
        if path.suffix.casefold() in IMAGES or path.suffix.casefold() in VIDEOS:
            found.append(path)
    return sorted(found)


def _sub_media(folder):
    """子目录里还有媒体，说明这不是一组独立叶目录。"""
    for current, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        if Path(current) == folder:
            continue
        if any(Path(name).suffix.casefold() in IMAGES | VIDEOS for name in files):
            return True
    return False


def _calendar_like(name):
    return bool(_CALENDAR.fullmatch(catalog.parse_marker(name)[0].strip()))


def _manual_label(name):
    """`（已发）` 这类人工整日标识不许自动推断，也不改名。"""
    base, codes = catalog.parse_marker(name)
    return "（已发）" in name or "(已发)" in name or ("已发布" in base and not codes)


def fingerprint(app, batch):
    """这一组素材的指纹：同组文件内容哈希排序后再取一次摘要。"""
    with app.db_connection() as db:
        rows = [r[0] for r in db.execute("SELECT sha FROM media_claims WHERE owner=?", ("batch:" + batch,))]
    if not rows:
        return ""
    return hashlib.sha256("\n".join(sorted(set(rows))).encode()).hexdigest()[:16]


def _source(app, batch):
    """回读这一组的素材目录与文件清单；查不到就返回空。"""
    folder, files, hashes = "", [], {}
    with app.db_connection() as db:
        row = db.execute("SELECT source FROM media_sources WHERE batch=?", (batch,)).fetchone()
        if row and row[0]:
            try:
                data = json.loads(row[0])
            except ValueError:
                data = {}
            folder = str(data.get("folder") or "")
            # 05：标记加在这一组素材自己的叶目录上（例如客户目录下的「精修」）。客户目录里还有花絮、成片等别的素材，
            # 属于混合文件夹，拿它改名会把同一位客户的其他素材一起遮住，所以只认叶目录。
            leaf = str(data.get("source_folder") or "")
            if leaf and leaf != folder:
                folder = leaf
            files = [str(p) for p in (data.get("files") or [])]
            hashes = {Path(name).name: sha for name, sha in zip(files, data.get("hashes") or [])}
            if data.get("cover"):
                files.append(str(data["cover"]))
                if data.get("cover_hash"):
                    hashes[Path(data["cover"]).name] = data["cover_hash"]
        if not folder:
            step = db.execute("SELECT receipt FROM distribution_steps WHERE batch_id=? AND platform='xhs'", (batch,)).fetchone()
            if step and step[0]:
                receipt = db.execute("SELECT prepared FROM platform_xhs_receipts WHERE id=?", (step[0],)).fetchone()
                history_id = None
                if receipt and receipt[0]:
                    try:
                        history_id = json.loads(receipt[0]).get("history_id")
                    except ValueError:
                        history_id = None
                if history_id:
                    history = db.execute("SELECT folder_path, image_paths FROM publish_history WHERE id=?", (history_id,)).fetchone()
                    if history and history[0]:
                        folder = history[0]
                        try:
                            files = [str(p) for p in json.loads(history[1] or "[]")]
                        except ValueError:
                            files = []
    return folder, [p for p in files if p], hashes


def _expected(files):
    """本组实际用到的媒体文件名；空集合表示无法确认，不能贸然改名。"""
    return {Path(p).name for p in files if Path(p).suffix.casefold() in IMAGES | VIDEOS}


def _linked_history(db, batch, tables):
    """只认指定批次已接收回执唯一指向的同账号历史，不能凭同路径、同标题推断。"""
    if 'platform_xhs_receipts' not in tables:
        return None
    accepted = {'accepted', 'submitted', 'scheduled', 'reviewing', 'published'}
    row = db.execute("""SELECT b.profile,s.binding,s.state,r.binding,r.status,r.prepared,r.payload
        FROM distribution_batches b JOIN distribution_steps s ON s.batch_id=b.id
        JOIN platform_xhs_receipts r ON r.id=s.receipt
        WHERE b.id=? AND s.platform='xhs' AND s.receipt<>''
          AND NOT EXISTS (SELECT 1 FROM distribution_steps x WHERE x.platform='xhs'
                          AND x.receipt=s.receipt AND x.batch_id<>b.id)""", (batch,)).fetchone()
    if not row or not row[0] or row[2] not in accepted or row[4] not in accepted:
        return None
    try:
        step, receipt, prepared, payload = (json.loads(row[i]) for i in (1,3,5,6))
        account = step['account_id']
        key = prepared['history_id']
        if (not account or type(key) is not int or key <= 0 or receipt['user_id'] != account
                or step['profile_dir'] != row[0] or receipt['profile_dir'] != row[0]
                or payload.get('profile_dir', row[0]) != row[0]
                or payload.get('expected_user_id', account) != account):
            return None
    except (KeyError, TypeError, ValueError, AttributeError):
        return None
    if db.execute("""SELECT 1 FROM publish_history WHERE id=? AND profile_dir=? AND platform='xhs'
                      AND status IN ('accepted','scheduled','reviewing','submitted')""", (key,row[0])).fetchone():
        return key
    return None


def _separate_group(data, aliases):
    """同客户目录里的另一组必须有明确原件清单，且改名不会移动其任何原件或封面。"""
    try:
        client = Path(data["folder"])
        source = Path(data["source_folder"])
        # 成片可能直接放在客户目录，照片分别放在其下的精修、花絮照目录。
        if (not all(client in leaf.parents for leaf in aliases) or not source.is_relative_to(client)
                or any(source.is_relative_to(leaf) for leaf in aliases)):
            return False
        files, hashes = data["files"], data["hashes"]
        if (not isinstance(files, list) or not files or not isinstance(hashes, list)
                or len(files) != len(hashes) or len(set(files)) != len(files)):
            return False
        media = {"video": VIDEOS, "image": IMAGES}[data["kind"]]
        if data["kind"] == "video" and len(files) != 1:
            return False
        entries = [(Path(name), sha, media) for name, sha in zip(files, hashes)]
        if data.get("cover"):
            entries.append((Path(data["cover"]), data["cover_hash"], IMAGES))
        return all(path.parent == source and path.suffix.casefold() in extensions
                   and path.resolve() == path and re.fullmatch(r"[a-f0-9]{64}", sha)
                   for path, sha, extensions in entries)
    except (KeyError, TypeError, ValueError, OSError, RuntimeError):
        return False


def _blocked(app, batch, folder):
    """这个目录是否正被别的未结束任务占用。"""
    aliases = {folder.resolve()}

    def overlaps(path):
        if not path:
            return False
        other = Path(path).resolve()
        return any(other.is_relative_to(leaf) or leaf.is_relative_to(other) for leaf in aliases)

    with app.db_connection() as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for before, after in db.execute("""SELECT path_before,path_after FROM folder_renames
                                           WHERE batch=? AND state='renamed' ORDER BY id DESC""", (batch,)):
            if Path(after).resolve() in aliases:
                aliases.add(Path(before).resolve())
        if db.execute("""SELECT 1 FROM distribution_steps WHERE batch_id=?
                         AND state IN ('unknown','submitting')""", (batch,)).fetchone():
            return "本批还有未核实的提交"
        independent = {}
        for other, encoded in db.execute("SELECT batch, source FROM media_sources"):
            try:
                data = json.loads(encoded or "{}")
                source = data.get("source_folder") or data.get("folder")
                if not overlaps(source) and not overlaps(data.get("folder")):
                    continue
            except (AttributeError, TypeError, ValueError, OSError, RuntimeError):
                return "有任务的原始目录记录损坏，需核实"
            if other != batch and _separate_group(data, aliases):
                if db.execute("""SELECT 1 FROM distribution_steps WHERE batch_id=?
                                  AND state IN ('submitting','unknown')""", (other,)).fetchone():
                    return "同一目录有待核实的分发记录"
                # 托管历史以客户目录为路径。只豁免能精确关联到独立素材的那条历史。
                if 'publish_history' in tables:
                    key = _linked_history(db, other, tables)
                    if key is not None:
                        independent[key] = data["folder"]
                continue
            if other != batch and db.execute("SELECT 1 FROM distribution_batches WHERE id=? AND state IN ('queued','running')", (other,)).fetchone():
                return "同一目录还有未结束的任务"
            if db.execute("""SELECT 1 FROM distribution_steps WHERE batch_id=?
                AND (state IN ('submitting','unknown')
                     OR (batch_id<>? AND state IN ('submitted','accepted','reviewing','scheduled')))""", (other, batch)).fetchone():
                return "同一目录有待核实的分发记录"
        # 仅填表不等于提交。实际提交、审核、预约和结果未知的原始路径不能移动。
        if 'publish_history' in tables:
            linked = _linked_history(db, batch, tables)
            has_images = any(r[1] == 'image_paths' for r in db.execute("PRAGMA table_info(publish_history)"))
            for key, path in db.execute("""SELECT rowid,folder_path FROM publish_history
                    WHERE status IN ('accepted','submitted','scheduled','reviewing','unknown','submitting')"""):
                if key == linked or not overlaps(path):
                    continue
                if independent.get(key) == path and has_images:
                    raw = db.execute("SELECT image_paths FROM publish_history WHERE rowid=?", (key,)).fetchone()
                    try:
                        images = json.loads(raw[0])
                        if isinstance(images, list) and all(isinstance(p, str) and Path(p).is_absolute()
                                                            and not overlaps(p) for p in images):
                            continue
                    except (TypeError, ValueError, OSError, RuntimeError):
                        pass
                return "同一目录还有未结束的发布记录"
        if 'publish_jobs' in tables:
            for raw, in db.execute("""SELECT payload FROM publish_jobs
                    WHERE status IN ('queued','reviewed_page','submitting','unknown','paused','draft')"""):
                try:
                    job = json.loads(raw)
                    if overlaps(job.get('folder_path')) or any(overlaps(p) for p in job.get('image_paths') or []):
                        return "同一目录还有队列任务或草稿"
                except (TypeError, ValueError, AttributeError):
                    return "队列记录不完整，需先核实"
    return ""


def _originals(app, batch, files, hashes):
    # 新记录按文件名逐一核对。旧记录缺名时，全部内容须一对一匹配原账中的摘要。
    if files and set(hashes) == _expected(files) and all(hashes.values()):
        return hashes, set()
    with app.db_connection() as db:
        ledger = {r[0] for r in db.execute("SELECT sha FROM media_claims WHERE owner=?", ("batch:" + batch,))}
    return hashes, ledger


def _rename(folder, platforms, day, expected, expected_count, busy_check, hashes, ledger=None, *, move=None):
    """给叶目录加平台标记；返回 (state, message, current)。"""
    if folder.is_symlink() or not folder.is_dir():
        return "skipped", "素材目录已不存在或不是普通目录", str(folder)
    if any(part in _ARCHIVE for part in folder.parts):
        return "skipped", "目录已经在已发布归档里", str(folder)
    if _manual_label(folder.name):
        return "skipped", "目录带人工整日标识（已发），按要求跳过", str(folder)
    if _calendar_like(folder.name):
        return "skipped", "年月/日期目录不加发布标记", str(folder)
    if any(catalog.media_in_transfer(p.name) for p in folder.iterdir()):
        return "skipped", "目录有未传完的媒体，未改名", str(folder)
    if _sub_media(folder):
        return "skipped", "目录下还有子目录媒体，不能代表单独一组", str(folder)
    _, existing = catalog.parse_marker(folder.name)
    # 旧式 `-已发布26.12.11` 按仅小红书处理：它已有的代号也要算进目标标记里。
    platforms = sorted(set(platforms) | existing)
    target = folder.with_name(catalog.marked_name(folder.name, platforms, day=None if existing else day))
    present = _media(folder)
    if any(p.is_symlink() for p in present) or any(p.is_symlink() for p in folder.parents):
        return "skipped", "路径含符号链接或跳转，未改名", str(folder)
    if expected_count and len(present) != expected_count:
        return "skipped", "媒体数量与记录不一致，未改名", str(folder)
    if expected:
        if {p.name for p in present} != expected:
            extra = sorted({p.name for p in present} - expected)
            return "skipped", "目录里还有不属于本组的媒体：" + "、".join(extra[:3]), str(folder)
    elif not expected_count:
        return "skipped", "缺少本组素材清单，无法确认目录里没有其他未发内容", str(folder)
    if target != folder and (target.exists() or target.is_symlink()):
        return "failed", "目标目录已存在，未改名：" + target.name, str(folder)
    busy = busy_check(folder)
    if busy:
        return "failed", busy + "，未改名", str(folder)
    try:
        before = {p.name: _sha(p) for p in present}
    except OSError as exc:
        return "failed", "改名前无法读取原件：" + str(exc), str(folder)
    if any(before.get(name) != digest for name, digest in hashes.items()):
        return "skipped", "同名文件已被替换，与制作时原件摘要不一致，未改名", str(folder)
    if set(hashes) != set(before) or not before:
        if not ledger or len(before) != len(ledger) or set(before.values()) != ledger:
            return "skipped", "缺少完整摘要或原件与记录不一致，未改名", str(folder)
    if target == folder:
        return "renamed", "目录已经是这一组的最新标记", str(folder)
    try:
        (move or os.rename)(folder, target)
    except OSError as exc:
        return "failed", "改名失败：" + str(exc), str(folder)
    try:
        after = {p.name: _sha(p) for p in _media(target)}
    except OSError as exc:
        after = {"__error__": str(exc)}
    if after != before:
        try:
            if os.path.lexists(folder):
                raise FileExistsError
            os.rename(target, folder)
        except OSError:
            return "failed", "改名后核对失败，原路径冲突或无法自动回滚，请人工核对", str(target)
        return "failed", "改名后文件内容或数量不一致，已回滚", str(folder)
    return "renamed", "已改名为 " + target.name, str(target)


def record(app, batch, platform, evidence=None, when=None, folder=None, count=None):
    """确认某平台已发布：先落库，再尝试给叶目录加标记，全程幂等。"""
    if platform not in NAMES:
        raise ValueError("平台无效")
    with app.db_connection() as db:
        init(db)
        row = db.execute("SELECT profile FROM distribution_batches WHERE id=?", (batch,)).fetchone()
        profile = row[0] if row else app.active_profile_dir()
        if not db.execute("SELECT 1 FROM published_marks WHERE batch=? AND platform=?", (batch, platform)).fetchone():
            db.execute("""INSERT INTO published_marks (batch,platform,profile,first_day,first_at,evidence,fingerprint,folder_original,expected_count)
                VALUES (?,?,?,?,?,?,?,?,?)""", (batch, platform, profile, _stamp(today_day(when)),
                                              time.time(), json.dumps(evidence or {}, ensure_ascii=False),
                                              fingerprint(app, batch), str(folder or ""), int(count or 0)))
        elif folder or count:
            db.execute("""UPDATE published_marks SET
                folder_original=CASE WHEN folder_original='' THEN ? ELSE folder_original END,
                expected_count=CASE WHEN expected_count=0 THEN ? ELSE expected_count END
                WHERE batch=? AND platform=?""", (str(folder or ""), int(count or 0), batch, platform))
    return rename(app, batch)


def rename(app, batch):
    """按这一组已发布的平台集合重算目录名；未记录任何平台时不动。"""
    folder_hint, files, hashes = _source(app, batch)
    with app.db_connection() as db:
        init(db)
        rows = db.execute("SELECT platform, first_day, folder_original, folder_current, expected_count, profile, fingerprint FROM published_marks WHERE batch=? ORDER BY first_at", (batch,)).fetchall()
        # 两批可能在第一次改名前都已建好。只沿用同账号、同原件指纹及同路径的成功改名记录。
        if folder_hint and hashes and rows and rows[0][6]:
            moves = db.execute("""SELECT f.path_before,f.path_after FROM folder_renames f
                WHERE f.state='renamed' AND f.message NOT LIKE '副本：%' AND EXISTS (
                    SELECT 1 FROM published_marks m WHERE m.batch=f.batch AND m.profile=? AND m.fingerprint=?)
                ORDER BY f.id""", (rows[0][5], rows[0][6]))
            for before, after in moves:
                if before == folder_hint:
                    folder_hint = after
    if not rows:
        return {"state": "", "message": "尚未记录任何平台的已发布"}
    # 上一次已经改过名时，原路径就不存在了，接着在当前路径上追加平台代号。
    if folder_hint and not Path(folder_hint).is_dir():
        moved = next((row[3] for row in rows if row[3] and Path(row[3]).is_dir()), "")
        if moved:
            folder_hint = moved
    platforms = [row[0] for row in rows]
    day = min(_parse_day(row[1]) for row in rows)
    if not folder_hint:
        folder_hint = next((row[3] or row[2] for row in rows if (row[3] or row[2])), "")
    if not folder_hint:
        message = "缺少素材目录记录，无法自动改名；请人工核对这一组的原始目录"
        _save(app, batch, platforms, "", "", "skipped", message)
        return {"state": "skipped", "message": message, "folder": ""}
    folder = folder_hint if isinstance(folder_hint, Path) else Path(folder_hint)
    if mark_recovery.defer(app, batch, folder, time.time()):
        state, message, current = "waiting_disk", "等原盘恢复，全部平台核实公开后自动复核原件并补标。", str(folder)
    else:
        hashes, ledger = _originals(app, batch, files, hashes)
        state, message, current = _rename(folder, platforms, day, _expected(files),
                                          max(int(row[4] or 0) for row in rows),
                                          lambda path: _blocked(app, batch, path), hashes, ledger)
    original = folder_hint
    _save(app, batch, platforms, original, current, state, message)
    with app.db_connection() as db:
        db.execute("""INSERT INTO folder_renames (batch,path_before,path_after,platforms,state,message,at)
            VALUES (?,?,?,?,?,?,?)""", (batch, original, current,
                                        "-".join(catalog.PLATFORMS[p].upper() for p in platforms),
                                        state, message, time.time()))
    return {"state": state, "message": message, "folder": current}


def _state(app, batch):
    """取这一组已发布的平台与首次日期（多份副本共用同一份标记）。"""
    with app.db_connection() as db:
        init(db)
        rows = db.execute("SELECT platform, first_day FROM published_marks WHERE batch=? ORDER BY first_at", (batch,)).fetchall()
    if not rows:
        return [], None
    return [row[0] for row in rows], min(_parse_day(row[1]) for row in rows)


def rename_copy(app, batch, folder, expected_count=0):
    """同一组素材的另一份副本也改名，只记 folder_renames，不覆盖主目录记录。"""
    platforms, day = _state(app, batch)
    if not platforms:
        return {"state": "skipped", "message": "该组还没有已发布标记", "folder": str(folder)}
    folder = folder if isinstance(folder, Path) else Path(folder)
    _, files, hashes = _source(app, batch)
    hashes, ledger = _originals(app, batch, files, hashes)
    state, message, current = _rename(folder, platforms, day, _expected(files), int(expected_count or len(ledger)),
                                      lambda path: _blocked(app, batch, path), hashes, ledger)
    with app.db_connection() as db:
        init(db)
        db.execute("""INSERT INTO folder_renames (batch,path_before,path_after,platforms,state,message,at)
            VALUES (?,?,?,?,?,?,?)""", (batch, str(folder), current,
                                        "-".join(catalog.PLATFORMS[p] for p in platforms),
                                        state, "副本：" + message, time.time()))
    return {"state": state, "message": message, "folder": current}


def _save(app, batch, platforms, original, current, state, message):
    with app.db_connection() as db:
        init(db)
        for platform in platforms:
            db.execute("""UPDATE published_marks SET
                folder_original=CASE WHEN folder_original='' THEN ? ELSE folder_original END,
                folder_current=CASE WHEN ?='skipped' AND folder_current<>'' THEN folder_current ELSE ? END, rename_state=?, rename_message=? WHERE batch=? AND platform=?""",
                       (original, state, current, state, str(message)[:600], batch, platform))


def for_batch(db, batch):
    try:
        rows = db.execute("SELECT * FROM published_marks WHERE batch=? ORDER BY first_at", (batch,)).fetchall()
    except sqlite3.OperationalError:
        return []
    result = []
    for row in rows:
        item = dict(row)
        try:
            item["evidence"] = json.loads(item.get("evidence") or "{}")
        except ValueError:
            item["evidence"] = {}
        item["platform_name"] = NAMES.get(item["platform"], item["platform"])
        result.append(item)
    return result


def plan(app):
    """列出库里所有已发布平台的组，供生成改名清单。"""
    with app.db_connection() as db:
        init(db)
        rows = db.execute("""SELECT batch, platform, first_day, folder_current, folder_original, rename_state
            FROM published_marks ORDER BY batch, first_at""").fetchall()
    groups = {}
    for row in rows:
        item = groups.setdefault(row["batch"], {"batch": row["batch"], "platforms": [], "folders": set(), "states": set(), "first_day": row["first_day"]})
        item["platforms"].append(row["platform"])
        item["folders"].add(row["folder_current"] or row["folder_original"])
        item["states"].add(row["rename_state"] or "")
    for item in groups.values():
        item["folders"] = sorted(f for f in item["folders"] if f)
        item["states"] = sorted(s for s in item["states"] if s)
    return sorted(groups.values(), key=lambda x: x["batch"])
