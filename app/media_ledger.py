"""One source fingerprint per profile and platform, independent of staged paths."""
from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from pathlib import Path

import material_catalog as catalog


@lru_cache(maxsize=24000)
def _digest(path, stamp):
    with open(path, 'rb') as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def hashes(files):
    result = []
    for name in files:
        p = Path(name).resolve(strict=True)
        s = p.stat()
        result.append(_digest(str(p), (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)))
    return result


def init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS media_claims(
        profile TEXT, platform TEXT, sha TEXT, owner TEXT,
        PRIMARY KEY(profile, platform, sha))""")
    db.execute("CREATE INDEX IF NOT EXISTS media_by_owner ON media_claims(owner)")
    db.execute("""CREATE TABLE IF NOT EXISTS media_sources(
        batch TEXT PRIMARY KEY, source TEXT NOT NULL, archive TEXT NOT NULL,
        archive_result TEXT NOT NULL DEFAULT '')""")
    db.execute("""CREATE TABLE IF NOT EXISTS receipt_checks(
        batch TEXT, platform TEXT, due REAL, tries INTEGER DEFAULT 0,
        PRIMARY KEY(batch,platform))""")
    db.execute("""CREATE TABLE IF NOT EXISTS media_history(
        history_id INTEGER PRIMARY KEY, user_id TEXT, attempted_at TEXT, source_owner TEXT)""")


def used(db, profile):
    result = {key: set() for key in catalog.PLATFORMS}
    for platform, digest in db.execute("SELECT platform,sha FROM media_claims WHERE profile=?", (profile,)):
        result[platform].add(digest)
    return result


def claim(db, profile, platforms, digests, owner):
    for platform in platforms:
        for digest in set(digests):
            count = db.execute("INSERT OR IGNORE INTO media_claims VALUES(?,?,?,?)",
                               (profile, platform, digest, owner)).rowcount
            if count != 1:
                raise ValueError(f"{catalog.PLATFORMS[platform]} 已使用或已预留这份素材，请先核对发布记录")


def release(db, owner):
    db.execute("DELETE FROM media_claims WHERE owner=?", (owner,))


def available(files, targets, ledger):
    """Never silently drop a photo or publish it twice within a shared post."""
    candidates = list(targets)
    for name in files:
        candidates = catalog.remaining_targets(name, candidates)
    if candidates and any(ledger[p] for p in candidates):
        digests = set(hashes(files))
        candidates = [p for p in candidates if not ledger[p].intersection(digests)]
    return candidates


def recover_batch_claims(db):
    """旧版迁移标志不能证明每个批次的占用都已落库。只补缺失项，不替换现有归属。"""
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if not {'distribution_batches', 'distribution_steps', 'distribution_assets'} <= tables:
        return
    # 旧表只指向最早一批，后续补发按当时冻结的原件摘要恢复。核实未接收已置为 failed，不再占回。
    db.execute("""WITH originals(profile,batch,sha) AS (
          SELECT profile,batch_id,sha256 FROM distribution_assets
          UNION
          SELECT b.profile,m.batch,h.value FROM media_sources m
          JOIN distribution_batches b ON b.id=m.batch
          JOIN json_each(CASE WHEN json_valid(m.source) THEN m.source ELSE '{}' END,'$.hashes') h
          WHERE h.type='text' AND length(h.value)=64
        )
        INSERT OR IGNORE INTO media_claims(profile,platform,sha,owner)
        SELECT a.profile,s.platform,a.sha,'batch:'||a.batch
        FROM originals a JOIN distribution_batches b ON b.id=a.batch AND b.profile=a.profile
        JOIN distribution_steps s ON s.batch_id=b.id
        WHERE b.state!='cancelled' AND s.platform IN ('xhs','douyin','channels')
        AND s.state IN ('queued','deferred','preparing','verified','submitting','unknown',
                        'submitted','accepted','reviewing','scheduled','published')
        ORDER BY s.state='published' DESC,b.created_at""")


def recover_legacy(db):
    """重复启动只修复分发占用。旧单发记录仅导入一次，不按重用路径重新推断原件。"""
    recover_batch_claims(db)
    if db.execute("SELECT 1 FROM settings WHERE key='media_migration_1'").fetchone():
        return
    def remember(profile, platform, digest, owner):
        db.execute("INSERT OR IGNORE INTO media_claims VALUES(?,?,?,?)", (profile,platform,digest,owner))
    for job, profile, encoded in db.execute(
            "SELECT id,profile_dir,payload FROM publish_jobs WHERE status NOT IN ('cancelled','failed')"):
        data = json.loads(encoded)
        for item in data.get('frozen_images') or []:
            if isinstance(item, dict) and item.get('sha256'):
                remember(profile, 'xhs', item['sha256'], f'job:{job}')
    for hid, profile, encoded in db.execute("""SELECT id,profile_dir,image_manifest FROM publish_history
            WHERE status IN ('published','accepted','reviewing','scheduled','unknown','submitting')"""):
        for item in json.loads(encoded or '[]'):
            try:
                path = Path(item['path'])
                s = path.stat()
                if s.st_size == item['size'] and int(s.st_mtime) == item['mtime']:
                    remember(profile, 'xhs', hashes([path])[0], f'history:{hid}')
            except (OSError, KeyError, TypeError):
                continue
    db.execute("INSERT OR IGNORE INTO settings VALUES('media_migration_1','true')")
