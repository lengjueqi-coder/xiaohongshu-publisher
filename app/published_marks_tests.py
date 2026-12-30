"""已发布标记与目录改名的回归用例。"""
import hashlib
import json
import sqlite3
import tempfile
import unittest
import uuid
from contextlib import contextmanager
from pathlib import Path

import distribution_service
import media_ledger
import published_marks


class FakeApp:
    def __init__(self, root, db_path):
        self.root = root
        self.db_path = db_path

    @contextmanager
    def db_connection(self):
        db = sqlite3.connect(self.db_path)
        db.row_factory = sqlite3.Row
        try:
            yield db
            db.commit()
        finally:
            db.close()

    def active_profile_dir(self):
        return "profile"


class PublishedMarkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        # macOS 的 /var 是符号链接，改名检查用物理临时路径。
        self.root = Path(self.tmp.name).resolve()
        self.app = FakeApp(self.root, str(self.root / "app.sqlite3"))
        with self.app.db_connection() as db:
            distribution_service.init_tables(db)
            media_ledger.init(db)

    @staticmethod
    def insert_batch(db, batch, state):
        db.execute("""INSERT INTO distribution_batches (id, request_id, profile, state, created_at, updated_at)
                      VALUES (?,?, 'profile', ?, 0.0, 0.0)""", (batch, "req-" + batch, state))

    def group(self, relative, names=("a.jpg", "b.jpg"), batch=None, platforms=("xhs",), mtimes=None):
        folder = self.root / relative
        folder.mkdir(parents=True, exist_ok=True)
        files = []
        for index, name in enumerate(names):
            path = folder / name
            path.write_bytes(b"content-" + name.encode())
            files.append(str(path))
            if mtimes:
                import os
                os.utime(path, (mtimes[index], mtimes[index]))
        batch = batch or uuid.uuid4().hex
        with self.app.db_connection() as db:
            self.insert_batch(db, batch, "paused")
            db.execute("INSERT INTO media_sources VALUES (?,?,?,?)",
                       (batch, json.dumps({"folder": str(folder), "files": files}, ensure_ascii=False), "{}", ""))
            for platform in platforms:
                for name in files:
                    digest = hashlib.sha256(Path(name).read_bytes()).hexdigest()
                    db.execute("INSERT OR IGNORE INTO media_claims VALUES (?,?,?,?)",
                               ("profile", platform, digest, "batch:" + batch))
        return batch, folder, files

    def hashes(self, folder):
        return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(Path(folder).iterdir()) if p.is_file()}

    def test_first_platform_adds_code_and_later_platforms_append(self):
        batch, folder, files = self.group("materials/张三/精修")
        before = self.hashes(folder)
        published_marks.record(self.app, batch, "xhs")
        renamed = self.root / "materials/张三" / next(p.name for p in (self.root / "materials/张三").iterdir())
        self.assertRegex(renamed.name, r"^精修-已发布\d{2}\.\d{1,2}\.\d{1,2}-XHS$")
        self.assertEqual(self.hashes(renamed), before)  # 改名不改内容
        day = renamed.name.split("-已发布")[1][:-4]
        published_marks.record(self.app, batch, "douyin")
        again = self.root / "materials/张三" / next(p.name for p in (self.root / "materials/张三").iterdir())
        self.assertEqual(again.name, f"精修-已发布{day}-XHS-DY")
        self.assertEqual(self.hashes(again), before)
        # 重复回查不追加、不改日期
        published_marks.record(self.app, batch, "douyin")
        published_marks.record(self.app, batch, "xhs")
        final = self.root / "materials/张三" / next(p.name for p in (self.root / "materials/张三").iterdir())
        self.assertEqual(final.name, f"精修-已发布{day}-XHS-DY")
        published_marks.record(self.app, batch, "channels")
        final = self.root / "materials/张三" / next(p.name for p in (self.root / "materials/张三").iterdir())
        self.assertEqual(final.name, f"精修-已发布{day}-XHS-DY-SPH")

    def test_old_style_label_counts_as_xhs_and_keeps_its_date(self):
        batch, folder, files = self.group("materials/李四/精修-已发布26.12.11", platforms=("xhs", "douyin"))
        published_marks.record(self.app, batch, "douyin")
        target = self.root / "materials/李四" / next(p.name for p in (self.root / "materials/李四").iterdir())
        self.assertEqual(target.name, "精修-已发布26.12.11-XHS-DY")

    def test_folder_with_unpublished_media_is_not_renamed(self):
        batch, folder, files = self.group("materials/王五/精修")
        (folder / "c.jpg").write_bytes(b"extra")
        result = published_marks.record(self.app, batch, "xhs")
        self.assertEqual(result["state"], "skipped")
        self.assertIn("不属于本组", result["message"])
        self.assertTrue(folder.is_dir())
        self.assertFalse(list((self.root / "materials/王五").glob("*已发布*")))
        with self.app.db_connection() as db:
            row = db.execute("SELECT first_day, rename_state FROM published_marks WHERE batch=?", (batch,)).fetchone()
        self.assertTrue(row[0])
        self.assertEqual(row[1], "skipped")

    def test_conflicting_target_keeps_published_fact_and_original_folder(self):
        batch, folder, files = self.group("materials/赵六/精修")
        day = published_marks.today_day()
        conflict = self.root / "materials/赵六" / f"精修-已发布{day.year % 100:02d}.{day.month}.{day.day}-XHS"
        conflict.mkdir(parents=True)
        (conflict / "old.jpg").write_bytes(b"old")
        result = published_marks.record(self.app, batch, "xhs")
        self.assertEqual(result["state"], "failed")
        self.assertIn("已存在", result["message"])
        self.assertTrue(folder.is_dir())
        with self.app.db_connection() as db:
            self.assertEqual(db.execute("SELECT rename_state FROM published_marks WHERE batch=?", (batch,)).fetchone()[0], "failed")

    def test_manual_daily_label_is_skipped(self):
        batch, folder, files = self.group("materials/钱七/11.18（已发）")
        result = published_marks.record(self.app, batch, "xhs")
        self.assertEqual(result["state"], "skipped")
        self.assertIn("人工整日标识", result["message"])
        self.assertTrue(folder.is_dir())

    def test_missing_folder_record_keeps_mark_and_explains(self):
        batch = uuid.uuid4().hex
        with self.app.db_connection() as db:
            self.insert_batch(db, batch, "attention")
        result = published_marks.record(self.app, batch, "douyin")
        self.assertEqual(result["state"], "skipped")
        self.assertIn("缺少素材目录", result["message"])
        with self.app.db_connection() as db:
            rows = published_marks.for_batch(db, batch)
        self.assertEqual([r["platform"] for r in rows], ["douyin"])

    def test_calendar_and_parent_directories_are_not_renamed(self):
        batch, folder, files = self.group("materials/11.9")
        result = published_marks.record(self.app, batch, "xhs")
        self.assertEqual(result["state"], "skipped")
        self.assertIn("年月/日期", result["message"])

    def test_subfolder_media_blocks_rename(self):
        batch, folder, files = self.group("materials/孙八")
        (folder / "花絮").mkdir()
        (folder / "花絮" / "c.jpg").write_bytes(b"extra")
        result = published_marks.record(self.app, batch, "xhs")
        self.assertEqual(result["state"], "skipped")
        self.assertIn("子目录", result["message"])

    def scheduled_customer(self):
        # 三份原件互不重叠，但小红书三条历史的 folder_path 都指向同一个客户目录。
        base = Path("materials/11.26/客户甲")
        with self.app.db_connection() as db:
            db.execute("""CREATE TABLE publish_history(id INTEGER PRIMARY KEY, platform TEXT, profile_dir TEXT,
                       folder_path TEXT, image_paths TEXT, status TEXT)""")
            db.execute("""CREATE TABLE platform_xhs_receipts(id TEXT PRIMARY KEY, binding TEXT, prepared TEXT,
                       status TEXT, payload TEXT)""")
        for batch, leaf, name in (("behind", "花絮照", "1.jpg"), ("retouched", "精修", "2.jpg"),
                                  ("final", "", "成片.mp4")):
            _, folder, files = self.group(base / leaf, (name,), batch, platforms=published_marks.NAMES)
            source = {"folder": str(self.root / base), "source_folder": str(folder), "files": files,
                      "kind": "image" if leaf else "video", "hashes": media_ledger.hashes(files)}
            with self.app.db_connection() as db:
                db.execute("UPDATE media_sources SET source=? WHERE batch=?", (json.dumps(source), batch))
                db.execute("UPDATE distribution_batches SET state='scheduled' WHERE id=?", (batch,))
                history = db.execute("""INSERT INTO publish_history(platform,profile_dir,folder_path,image_paths,status)
                                     VALUES ('xhs','profile',?,'[]','scheduled')""", (source["folder"],)).lastrowid
                db.execute("""INSERT INTO platform_xhs_receipts VALUES
                           (?, '{"profile_dir":"profile","user_id":"demo"}', ?, 'submitted', '{}')""",
                           ("xhs-" + batch, json.dumps({"history_id": history})))
                for platform in published_marks.NAMES:
                    db.execute("""INSERT INTO distribution_steps VALUES
                               (?,?,'{}','{"profile_dir":"profile","account_id":"demo"}','scheduled',?,'',0)""",
                               (batch, platform, platform + "-" + batch))
        return self.root / base

    def test_scheduled_siblings_allow_each_leaf_mark_without_moving_mixed_parent(self):
        customer = self.scheduled_customer()
        for batch, leaf in (("behind", "花絮照"), ("retouched", "精修"), ("final", "")):
            before = self.hashes(customer / leaf)
            for platform in published_marks.NAMES:
                with self.app.db_connection() as db:
                    db.execute("UPDATE distribution_steps SET state='published' WHERE batch_id=? AND platform=?",
                               (batch, platform))
                    if platform == "xhs":
                        db.execute("""UPDATE publish_history SET status='published' WHERE id=(
                                   SELECT json_extract(prepared,'$.history_id') FROM platform_xhs_receipts WHERE id=?)""",
                                   ("xhs-" + batch,))
                result = published_marks.record(self.app, batch, platform)
                self.assertEqual(result["state"], "renamed" if leaf else "skipped", result)
            current = Path(result["folder"])
            self.assertEqual(self.hashes(current), before)
            if leaf:
                self.assertTrue(current.name.startswith(leaf + "-已发布"))
                self.assertTrue(current.name.endswith("-XHS-DY-SPH"))
            else:
                self.assertEqual(current, customer)
                self.assertTrue((customer / "成片.mp4").is_file())
                self.assertIn("子目录", result["message"])
        with self.app.db_connection() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM published_marks").fetchone()[0], 9)

    def test_same_customer_conflicts_and_unlinked_history_still_block(self):
        customer = self.scheduled_customer()
        leaf = customer / "花絮照"
        for sql, params in (
                ("UPDATE media_sources SET source=json_remove(source,'$.hashes') WHERE batch='final'", ()),
                ("UPDATE media_sources SET source=json_set(source,'$.cover',?,'$.cover_hash',?) WHERE batch='final'",
                 (str(leaf / "1.jpg"), "a"*64)),
                ("UPDATE media_sources SET source=json_set(source,'$.source_folder',?) WHERE batch='final'",
                 (str(leaf),)),
                ("UPDATE distribution_steps SET state='unknown' WHERE batch_id='final'", ()),
                ("UPDATE distribution_steps SET receipt='missing' WHERE batch_id='retouched'", ()),
                ("UPDATE publish_history SET image_paths=? WHERE id=2", (json.dumps([str(leaf / "1.jpg")]),)),
                ("UPDATE publish_history SET status='unknown' WHERE id=3", ()),
                ("INSERT INTO publish_history VALUES (4,'xhs','profile',?,'[]','scheduled')", (str(customer),))):
            with self.subTest(sql=sql):
                with self.app.db_connection() as db:
                    db.execute(sql, params)
                self.assertTrue(published_marks._blocked(self.app, "behind", leaf))
                self.assertTrue(leaf.is_dir())
                # 隔离各项冲突，避免前一个失败遮住后续检查。
                with self.app.db_connection() as db:
                    db.execute("DELETE FROM publish_history WHERE id=4")
                    db.execute("UPDATE publish_history SET status='scheduled',image_paths='[]'")
                    db.execute("UPDATE distribution_steps SET state='scheduled',receipt=platform||'-'||batch_id")
                    files = [str(customer / "成片.mp4")]
                    source = {"folder": str(customer), "source_folder": str(customer), "files": files,
                              "kind": "video", "hashes": media_ledger.hashes(files)}
                    db.execute("UPDATE media_sources SET source=? WHERE batch='final'", (json.dumps(source),))
                self.assertEqual(published_marks._blocked(self.app, "behind", leaf), "")

    def test_old_group_with_only_known_count_renames_when_count_matches(self):
        batch, folder, files = self.group("materials/吴十/精修")
        with self.app.db_connection() as db:
            db.execute("DELETE FROM media_sources WHERE batch=?", (batch,))
        result = published_marks.record(self.app, batch, "xhs", folder=str(folder), count=2)
        self.assertEqual(result["state"], "renamed")
        self.assertTrue(Path(result["folder"]).is_dir())
        mismatch, other, _ = self.group("materials/郑十一/精修")
        with self.app.db_connection() as db:
            db.execute("DELETE FROM media_sources WHERE batch=?", (mismatch,))
        bad = published_marks.record(self.app, mismatch, "xhs", folder=str(other), count=3)
        self.assertEqual(bad["state"], "skipped")
        self.assertIn("不一致", bad["message"])
        self.assertTrue(other.is_dir())

    def test_rename_log_keeps_original_path_for_rollback(self):
        batch, folder, files = self.group("materials/周九/精修")
        published_marks.record(self.app, batch, "xhs")
        with self.app.db_connection() as db:
            before, after, state = db.execute("SELECT path_before,path_after,state FROM folder_renames WHERE batch=?", (batch,)).fetchone()
        self.assertEqual(before, str(folder))
        self.assertNotEqual(before, after)
        self.assertEqual(state, "renamed")
        self.assertTrue(Path(after).is_dir())


if __name__ == "__main__":
    unittest.main()
