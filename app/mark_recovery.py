"""只补新托管批次因素材根目录离线而缺失的目录标记。无平台调用和计划操作。"""
from __future__ import annotations

import hashlib
import json
import math
import os
from pathlib import Path
import stat
import threading
import time

import receipt_policy

# 首几次跟随日常扫描，随后每五分钟一次。每次最多一批，最长两天。
LIMIT = 580
MAX_AGE = 48 * 3600


def init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS mark_origins(
        batch TEXT PRIMARY KEY, root TEXT NOT NULL, leaf TEXT NOT NULL, proof TEXT NOT NULL,
        state TEXT NOT NULL DEFAULT 'fresh', started REAL NOT NULL DEFAULT 0,
        checks INTEGER NOT NULL DEFAULT 0, due REAL NOT NULL DEFAULT 0)""")
    db.execute("CREATE INDEX IF NOT EXISTS pending_disk_marks ON mark_origins(state,due)")


def _stamp(path, directory):
    info = path.lstat()
    if not (stat.S_ISDIR if directory else stat.S_ISREG)(info.st_mode):
        raise ValueError("路径含链接或文件类型变化")
    return [info.st_dev, info.st_ino, getattr(info, 'st_birthtime_ns', 0),
            0 if directory else info.st_size, 0 if directory else info.st_mtime_ns]


def _identity(root, leaf, names):
    if (not root.is_absolute() or not leaf.is_absolute() or '..' in leaf.parts or leaf == root
            or not leaf.is_relative_to(root) or root == Path(root.anchor)):
        raise ValueError("素材原路径无法核实")
    # 从根逐级 lstat，不跟随任一层符号链接。每层必须是原目录本身。
    dirs = [_stamp(p, True) for p in [*reversed(leaf.parents), leaf]]
    files = {}
    for entry in leaf.iterdir():
        stamp = _stamp(entry, False)
        if entry.name == '.DS_Store':
            continue
        if entry.name not in names:
            raise ValueError("原目录新增文件或子目录")
        files[entry.name] = stamp
    if not files or set(files) != set(names):
        raise ValueError("原件数量不符")
    return dirs, files


def _proof(db, batch, root, leaf):
    raw, profile, plan, run = db.execute("""SELECT m.source,b.profile,b.plan_id,b.plan_run FROM media_sources m
        JOIN distribution_batches b ON b.id=m.batch WHERE m.batch=?""", (batch,)).fetchone()
    data = json.loads(raw)
    if not profile or not plan or not run or str(leaf) != data['source_folder']:
        raise ValueError("托管批次的原路径已变化")
    files, hashes = list(data['files']), list(data['hashes'])
    if data.get('cover'):
        files.append(data['cover'])
        hashes.append(data['cover_hash'])
    names = {Path(f).name: h for f,h in zip(files,hashes,strict=True)}
    if (not files or len(names)!=len(files) or any(Path(p).parent!=leaf for p in files)
            or any(not isinstance(h,str) or len(h)!=64 for h in hashes)):
        raise ValueError("原件清单不完整")
    bindings = [tuple(r) for r in db.execute("""SELECT platform,binding,payload FROM distribution_steps
                WHERE batch_id=? ORDER BY platform""", (batch,))]
    stamp = _identity(root, leaf, names)
    proof = json.dumps([batch,profile,plan,run,str(root),raw,bindings,stamp], sort_keys=True)
    return hashlib.sha256(proof.encode()).hexdigest(), names, set(data['hashes'])


def capture(db, batch, root_name, source):
    """只在新计划的入队事务调用。不能完整冻结身份时禁用事后补标。"""
    try:
        root, leaf = Path(root_name), Path(source['source_folder'])
        proof, _, _ = _proof(db, batch, root, leaf)
    except (OSError, ValueError, TypeError, KeyError):
        return
    db.execute("INSERT INTO mark_origins(batch,root,leaf,proof) VALUES(?,?,?,?)",
               (batch,str(root),str(leaf),proof))


def _missing(root):
    # 只有根目录消失才能等待。权限错误、同名文件、路径跳转和单个叶目录丢失都不候补。
    for part in [*reversed(root.parents),root]:
        try:
            _stamp(part, True)
        except FileNotFoundError:
            return True
    return False


def defer(app, batch, folder, now):
    with app.db_connection() as db:
        row = db.execute("""SELECT root,state FROM mark_origins WHERE batch=? AND leaf=?
                       AND state IN ('fresh','waiting')""", (batch,str(folder))).fetchone()
        if not row:
            return False
        try:
            # 断盘后另一端也被确认公开时，不能绕过原盘身份核对。
            if row[1] != 'waiting' and not _missing(Path(row[0])):
                return False
        except (OSError, ValueError):
            return False
        return bool(db.execute("""UPDATE mark_origins SET state='waiting',
            started=CASE WHEN started=0 THEN ? ELSE started END WHERE batch=? AND state IN ('fresh','waiting')
            AND NOT EXISTS(SELECT 1 FROM published_marks WHERE batch=? AND rename_state NOT IN ('','waiting_disk'))
            AND NOT EXISTS(SELECT 1 FROM distribution_steps WHERE batch_id=?
                           AND state NOT IN ('published','scheduled','reviewing','accepted','submitted'))""",
            (now,batch,batch,batch)).rowcount)


def _evidence(db, batch, leaf, assets, now):
    """批次、目标平台、作品号、原回执、时间、素材占用必须一致。"""
    rows = db.execute("""SELECT s.platform,s.state,s.receipt,s.payload,r.result,m.evidence,m.first_day,
               m.rename_state,m.folder_original,m.folder_current,b.state,b.profile,m.profile,s.updated_at
        FROM distribution_steps s JOIN distribution_batches b ON b.id=s.batch_id
        LEFT JOIN distribution_results r ON r.batch_id=s.batch_id AND r.platform=s.platform
        LEFT JOIN published_marks m ON m.batch=b.id AND m.platform=s.platform WHERE b.id=?
        ORDER BY s.platform""", (batch,)).fetchall()
    if not rows or len(rows)!=db.execute('SELECT count(*) FROM published_marks WHERE batch=?',(batch,)).fetchone()[0]:
        raise ValueError("平台数量已变化")
    days = {}
    for platform,state,token,raw,result,record,day,mark,original,current,group,owner,profile,at in rows:
        if (group!='published' or state!='published' or not token or profile!=owner
                or mark!='waiting_disk' or original!=str(leaf) or current!=str(leaf)):
            raise ValueError("平台或原路径待核实")
        result, record, payload = json.loads(result),json.loads(record),json.loads(raw)
        payload = payload.get('payload',payload)
        work = receipt_policy.work_id(result)
        target = receipt_policy.slot_epoch(payload)
        checked = float(result.get('checked_at') or 0)
        if (payload.get('visibility') not in (None,'','public','公开','公开可见','所有人可见')
                or not work or result.get('status')!='published' or record.get('receipt')!=token
                or work!=record.get('work_id') or not target or not math.isfinite(checked)
                or not target<=checked<=now or not target<=at<=now
                or (result.get('verified_slot') and result['verified_slot']!=target)):
            raise ValueError("公开回执或预约时间无法核实")
        if result.get('official_text'):
            card = {'text':result['official_text']}
            label = receipt_policy.status_text(card, payload)
            if receipt_policy.classify(platform,card,payload,label,target,checked)[0] in (
                    'unconfirmed','rejected','scheduled','reviewing'):
                raise ValueError("公开状态与回执不一致")
        claims = {r[0] for r in db.execute("SELECT sha FROM media_claims WHERE profile=? AND platform=? AND owner=?",
                                           (profile,platform,'batch:'+batch))}
        if claims != assets:
            raise ValueError("原素材占用已变化")
        days[platform] = day
    return days


def _finish(app, batch, leaf, state, message, current):
    with app.db_connection() as db:
        db.execute("UPDATE mark_origins SET state='closed' WHERE batch=?", (batch,))
        db.execute("""UPDATE published_marks SET rename_state=?,rename_message=?,folder_current=?
                      WHERE batch=? AND rename_state='waiting_disk'""", (state,message,current,batch))
        db.execute("""INSERT INTO folder_renames(batch,path_before,path_after,platforms,state,message,at)
                   SELECT ?,?, ?,group_concat(platform,'-'),?,?,? FROM published_marks WHERE batch=?""",
                   (batch,str(leaf),current,state,message,time.time(),batch))


def repair_one(app, now):
    import published_marks as marks
    with app.db_connection() as db:
        row = db.execute("""SELECT m.batch,m.root,m.leaf,m.proof,m.started,m.checks FROM mark_origins m
                JOIN distribution_batches b ON b.id=m.batch
                WHERE m.state='waiting' AND m.due<=? AND b.state='published'
                ORDER BY m.due,m.rowid LIMIT 1""", (now,)).fetchone()
        if not row:
            return
        batch,root,leaf,proof,started,checks = row
        if not db.execute("""UPDATE mark_origins SET checks=checks+1,due=?
                WHERE batch=? AND checks=? AND state='waiting'""",
                (now+(25 if checks<8 else 300),batch,checks)).rowcount:
            return
    root,leaf = Path(root),Path(leaf)
    try:
        if checks>=LIMIT or now-started>MAX_AGE:
            raise ValueError("等待原盘超时")
        if _missing(root):
            return
        # 路径恢复后仅尝试一次。中断也不能重放已进行的移动。
        with app.db_connection() as db:
            if not db.execute("UPDATE mark_origins SET state='checking' WHERE batch=? AND state='waiting'",
                              (batch,)).rowcount:
                return
        with app.db_connection() as db:
            current,names,assets = _proof(db,batch,root,leaf)
            if current!=proof:
                raise ValueError("目录、原件或批次身份不一致")
            days = _evidence(db,batch,leaf,assets,now)
        if not set(days)<=set(marks.NAMES):
            raise ValueError("平台标识不一致")

        def move(folder,target):
            # 摘要计算不占用数据库写锁。移动前按实际路径和当下占用再次检查。
            with app.db_connection() as db:
                db.execute("BEGIN IMMEDIATE")
                if (_proof(db,batch,root,leaf)[0]!=proof or _evidence(db,batch,leaf,assets,now)!=days
                        or marks._blocked(app,batch,folder) or os.path.lexists(target)):
                    raise ValueError("原件、占用、目标或凭证已变化")
                os.rename(folder,target)

        state,message,current = marks._rename(leaf,list(days),min(marks._parse_day(d) for d in days.values()),
                set(names),len(names),lambda path: marks._blocked(app,batch,path),names,move=move)
        if state!='renamed':
            message = '自动补标已停止，请人工核对。' + message
    except (OSError,ValueError,TypeError,KeyError,AttributeError,OverflowError) as exc:
        detail = str(exc) if isinstance(exc,ValueError) else '目录或证据不可读'
        state,message,current = 'skipped','自动补标已停止，请人工核对。'+detail[:160],str(leaf)
    _finish(app,batch,leaf,state,message,current)


def scan(plans, now):
    """扫描只读待办索引。最多一个独立线程，不占用计划和分发线程做大文件摘要。"""
    thread = getattr(plans,'mark_thread',None)
    if thread and thread.is_alive():
        return
    with plans.app.db_connection() as db:
        if not db.execute("""SELECT 1 FROM mark_origins m JOIN distribution_batches b ON b.id=m.batch
            WHERE m.state='waiting' AND m.due<=? AND b.state='published' LIMIT 1""",(now,)).fetchone():
            return
    plans.mark_thread=threading.Thread(target=repair_one,args=(plans.app,now),name='disk-mark-check',daemon=True)
    plans.mark_thread.start()
