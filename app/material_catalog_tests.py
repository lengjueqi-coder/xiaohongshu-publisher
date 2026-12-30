"""Fixture-only tests for the scanner shared by manual, queue and daily work."""
import os
import time
from datetime import date
from pathlib import Path
import tempfile
import unittest

from material_catalog import clean_client_name, group_complete, marked_name, parse_marker, remaining_targets, scan


ALL = ["xhs", "douyin", "channels"]


class CatalogTests(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root = Path(area.name).resolve()

    def media(self, name, mtime=100):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"catalog fixture")
        os.utime(path, (mtime, mtime))
        return str(path)

    def test_calendar_entry_points_and_client_grouping(self):
        first = self.media("2026年/11月/11月2号/张三/精修/2.JPG")
        second = self.media("2026年/11月/11月2号/张三/精修/10.jpg")
        self.media("2026年/11月/11月2号/张三/其他.jpg")
        self.media("2026年/11月/11月2号/李四/1.jpeg")
        self.media("2026年/11月/11月2号/李四/2.JPEG")
        self.media("2026年/11月/11月12号王五/1.jpg")
        for entry in ("2026年", "2026年/11月", "2026年/11月/11月2号", "2026年/11月/11月2号/张三"):
            with self.subTest(entry=entry):
                rows = scan(self.root / entry)
                expected = 1 if entry.endswith("张三") else 2 if entry.endswith("2号") else 3
                self.assertEqual(len(rows), expected)
                self.assertTrue(all((r["year"], r["month"]) == ("2026", "11") for r in rows))
                zhang = next(r for r in rows if r["name"] == "张三")
                self.assertEqual(zhang["files"], [first, second])
                self.assertEqual(zhang["source_folder"], str(Path(first).parent))
                self.assertEqual(zhang["folder"], str(Path(first).parent.parent))

    def test_standalone_month_and_numeric_client_name(self):
        self.media("2026/10/批量测试/03/01.jpg")
        row, = scan(self.root / "2026/10")
        self.assertEqual((row["year"], row["month"], row["relative_path"]), ("2026", "10", "批量测试/03"))
        self.media("2026年9月/1.jpg")
        row, = scan(self.root / "2026年9月")
        self.assertEqual((row["year"], row["month"], row["relative_path"]), ("2026", "09", "2026年9月"))
        self.media("11月/客户/1.jpg")
        self.assertEqual(scan(self.root / "11月")[0]["month"], "11")
        self.media("09/客户/1.jpg")
        self.assertEqual(scan(self.root / "09")[0]["month"], "09")

    def test_filters_unfinished_generated_and_linked_data(self):
        original = self.media("客户/精修/2.jpg")
        for name in ("原图", "待精修", "未精修", "已发布", "自动发布产物", "Capture", "CaptureOne",
                     "AI封面", "RAW", ".隐藏", "prepared", "Trash", "原片", "备份", "archive"):
            self.media(f"额外/{name}/01.jpg")
        for name in ("四宫格_20261105", "九宫格_1", "collage-a", "one-logo", "two-xhs", ".shadow"):
            self.media(f"客户/精修/{name}.jpg")
        self.media("客户/Capture/001/01.jpg")
        self.media("客户/封面/001/frame.jpg")
        (self.root / "别的客户").symlink_to(self.root / "客户", target_is_directory=True)
        (self.root / "客户/精修/link.jpg").symlink_to(original)
        row, = scan(self.root)
        self.assertEqual(row["files"], [original])
        with self.assertRaises(ValueError):
            scan(self.root / "别的客户")
        self.assertEqual([r["files"] for r in scan(self.root, keyword="精修")], [[original]])

    def test_nested_camera_output_keyword_explicit_bts_only(self):
        p = self.media("9.27董奕萱/Output/9.27董奕萱精修/1.jpg")
        b = self.media("9.27董奕萱/董奕轩花絮/1.jpg")
        self.media("9.30/Output/9.30/9.30王子轩/2.jpg")
        self.media("9.30/Output/9.30/刘羽梦/3.jpg")
        rows = scan(self.root)
        self.assertEqual({r["name"] for r in rows}, {"9.27董奕萱", "9.30王子轩", "刘羽梦"})
        self.assertEqual([r["files"] for r in scan(self.root, keyword="精修")], [[p]])
        self.assertEqual([r["files"] for r in scan(self.root, keyword="花絮")], [[b]])
        self.assertEqual([r["files"] for r in scan(self.root, kind="image", keyword="董奕萱")], [[p]])

    def test_clients_whose_own_names_include_retouched_are_not_merged(self):
        first = self.media("11月/2日/张三精修/a.jpg")
        second = self.media("11月/2日/李四精修/a.jpg")
        self.assertCountEqual([row["files"] for row in scan(self.root)], [[first], [second]])

    def test_exact_photo_keyword_separates_one_clients_folders_on_rescan(self):
        photos = {name: self.media(f"客户甲/{name}/1.jpg")
                  for name in ("精修", "花絮精修", "花絮", "成片照片")}
        larger = [self.media(f"客户甲/精修大图/{n}.jpg") for n in (1, 2)]
        self.media("客户乙/张三精修/1.jpg")
        self.media("客户丙/精修.jpg")
        self.media("客户甲/成片照片/成片.mp4")
        self.media("客户甲/成片照片/成片.jpg")
        options = dict(kind="image", hosted=True, keyword_exact=True)
        for keyword, photo in photos.items():
            with self.subTest(keyword=keyword):
                row, = scan(self.root, keyword=keyword, **options)
                self.assertEqual(row["files"], [photo])
                self.assertTrue(group_complete(row))
        self.assertEqual(scan(self.root, keyword="花絮精修", purpose="retouched", **options), [])
        self.media("客户丁/花絮/精修/1.jpg")
        row, = scan(self.root, keyword="精修", purpose="retouched", **options)
        self.assertEqual(row["files"], [photos["精修"]])
        # 旧的包含匹配仍可能选中同一客户照片更多的“精修大图”。
        row, = scan(self.root / "客户甲", kind="image", keyword="精修", hosted=True)
        self.assertEqual(row["files"], larger)
        self.assertTrue(group_complete(row))

    def test_exact_behind_cut_folder_requires_deliberate_selection_and_skips_unfinished_clips(self):
        target = self.media("客户甲/花絮成片/花絮成片.mp4")
        cover = self.media("客户甲/花絮成片/花絮成片-封面.jpg")
        for name in ("花絮/素材.mp4", "花絮成片/粗剪.mov", "花絮成片/未剪.mp4",
                     "花絮成片/花絮片段.mp4", "花絮成片/其他/原片.mp4", "花絮成片预览/1.mp4"):
            self.media("客户甲/" + name)
        options = dict(kind="video", purpose="final")
        self.assertEqual(scan(self.root, **options), [])
        self.assertEqual(scan(self.root, keyword="花絮成片", **options), [])
        row, = scan(self.root, keyword="花絮成片", keyword_exact=True, **options)
        self.assertEqual((row["files"], row["cover"]), ([target], cover))
        self.assertTrue(group_complete(row))

    def test_exact_keyword_includes_selected_root_and_intermediate_directories_only(self):
        photo = self.media("花絮精修/11月/客户甲/Output/1.jpg")
        for root in (self.root, self.root / "花絮精修"):
            with self.subTest(root=root):
                row, = scan(root, kind="image", keyword=" 花絮精修 ", keyword_exact=True, hosted=True)
                self.assertEqual(row["files"], [photo])
                self.assertTrue(group_complete(row))
                self.assertFalse(group_complete(dict(row, keyword="花絮")))
                legacy = dict(row)
                legacy["hosted_root"] = legacy.pop("scan_root")
                self.assertTrue(group_complete(legacy))
                self.assertEqual(scan(root, kind="image", keyword="花絮精修"), [])
        self.assertEqual(scan(self.root / "花絮精修/11月", keyword="花絮精修", keyword_exact=True), [])
        row, = scan(self.root, purpose="behind", keyword="output", keyword_exact=True)
        self.assertTrue(group_complete(row))
        self.assertEqual(scan(self.root, keyword="  ", keyword_exact=True), scan(self.root))
        row, = scan(self.root, purpose="behind")
        self.assertTrue(group_complete(row))
        month = self.root / "花絮精修/11月"
        moved = month.rename(month.with_name("其他目录"))
        month.symlink_to(moved, target_is_directory=True)
        self.assertFalse(group_complete(row))

    def test_exact_keyword_respects_exclusions_and_per_platform_markers(self):
        photo = self.media("客户甲/精修-已发布26.12.11-XHS-DY-2/a.jpg")
        for folder in ("原片", "待精修", ".隐藏", "封面", "备份", "11.9（已发）", "已发布"):
            self.media(f"{folder}/精修/b.jpg")
        self.media("客户乙/精修/预览.jpg")
        options = dict(keyword="精修", keyword_exact=True, kind="image", hosted=True)
        for root in (self.root, Path(photo).parent):
            with self.subTest(root=root):
                self.assertEqual(scan(root, **options), [])
                row, = scan(root, ALL, **options)
                self.assertEqual((row["files"], row["targets"]), ([photo], ["channels"]))
                self.assertTrue(group_complete(row))

    def test_filtered_rescan_rechecks_parent_marker_when_other_material_is_removed(self):
        owner = "客户甲-已发布26.12.11-XHS"
        self.media(f"{owner}/精修/1.jpg")
        other = self.media(f"{owner}/花絮精修/2.jpg")
        row, = scan(self.root, kind="image", hosted=True, keyword="精修", keyword_exact=True)
        self.assertTrue(group_complete(row))
        Path(other).unlink()
        self.assertFalse(group_complete(row))

    def test_filtered_rescan_checks_complete_manifest_and_legacy_groups(self):
        photos = [self.media(f"客户甲/成片照片/{n}.jpg") for n in (1, 2)]
        row, = scan(self.root, kind="image", hosted=True, keyword="成片照片", keyword_exact=True)
        old = {k: row[k] for k in ("folder", "source_folder", "files", "kind")}
        self.assertTrue(group_complete(old))
        chunk = dict(row, all_files=photos, files=photos[:1])
        self.media("客户甲/精修/3.jpg")
        self.assertFalse(group_complete(old))
        self.assertTrue(group_complete(chunk))
        pending = self.media("客户甲/成片照片/3.jpg.part")
        self.assertFalse(group_complete(chunk))
        Path(pending).unlink()
        self.media("客户甲/成片照片/3.jpg")
        self.assertFalse(group_complete(chunk))

    def test_latest_uses_original_media_times_and_preserves_photo_order(self):
        self.media("组2/精修/01.jpg", 10)
        self.media("组2/封面.jpg", 90)
        p1 = self.media("组10/2.jpg", 20)
        p2 = self.media("组10/11.jpg", 40)
        self.media("组3/成片.mp4", 30)
        self.assertEqual([r["name"] for r in scan(self.root)], ["组2", "成片", "组10"])
        rows = scan(self.root, order="latest")
        self.assertEqual([r["latest_mtime"] for r in rows], [40, 30, 10])
        self.assertEqual(rows[0]["files"], [p1, p2])

    def test_dedup_partial_platform_marker_for_selected_subfolder_and_parent(self):
        image = self.media("客户-已发布26.12.11-xhs/精修-已发布26.12.11-DY/A.jpg")
        for root in (self.root, Path(image).parent, Path(image).parent.parent):
            self.assertEqual(scan(root), [])
            row, = scan(root, ALL)
            self.assertEqual(row["targets"], ["channels"])
            self.assertEqual(row["published"], ["xhs", "douyin"])
            self.assertEqual(scan(root, include_published=True)[0]["targets"], [])
        self.assertEqual(remaining_targets(image, ALL), ["channels"])
        self.assertEqual(remaining_targets(image, ALL, kind="video"), ALL)

    def test_labelled_retouched_set_does_not_fall_back_to_loose_jpgs(self):
        self.media("客户/松散.jpg")
        p = self.media("客户/精修-已发布26.12.3/已修.jpg")
        self.assertEqual(scan(self.root), [])
        self.assertEqual(scan(self.root, ["douyin"])[0]["files"], [p])

    def test_markers_are_backward_compatible_and_idempotent(self):
        self.assertEqual(parse_marker("张三-已发布26.12.3-2"), ("张三", {"xhs"}))
        self.assertEqual(parse_marker("客户一"), ("客户一", set()))
        label = marked_name("张三", ["douyin"], date(2026, 12, 3))
        self.assertEqual(label, "张三-已发布26.12.3-DY")
        label = marked_name(label, ["channels", "xhs", "xhs"])
        self.assertEqual(label, "张三-已发布26.12.3-XHS-DY-SPH")
        self.assertEqual(marked_name(label, ALL), label)
        self.assertEqual(parse_marker(label + "-2"), ("张三", set(ALL)))
        self.assertEqual(marked_name("张三-已发布26.12.3", ["douyin"]), "张三-已发布26.12.3-XHS-DY")
        with self.assertRaises(ValueError):
            marked_name("客户", ["bad"])

    def test_photo_markers_do_not_hide_videos_or_make_cover_images_into_posts(self):
        folder = "客户-已发布26.12.3-XHS"
        image = self.media(f"{folder}/成品.jpg")
        v1 = self.media(f"{folder}/片子1.MOV")
        c1 = self.media(f"{folder}/片子1_封面.JPG")
        v2 = self.media(f"{folder}/片子2.mp4")
        self.media(f"{folder}/封面.png")
        rows = scan(self.root, ALL)
        self.assertEqual([r["files"] for r in rows], [[image], [v1], [v2]])
        self.assertEqual([r["cover"] for r in rows], ["", c1, ""])
        self.assertEqual([r["targets"] for r in rows], [ALL[1:], ALL, ALL])
        self.assertEqual([r["files"] for r in scan(self.root)], [[v1], [v2]])
        self.assertEqual(scan(self.root, kind="image"), [])
        self.assertEqual(remaining_targets(v1, ALL), ALL)

    def test_explicit_leaf_still_has_client_name_and_generic_video_can_use_named_cover(self):
        image = self.media("11.14/张三/精修/1.jpg")
        row, = scan(Path(image).parent, kind="image")
        self.assertEqual(row["client_name"], "张三")
        video = self.media("11.14/张三/成片.mp4")
        cover = self.media("11.14/张三/张三精选-封面.jpg")
        row, = scan(self.root, kind="video")
        self.assertEqual(row["files"], [video])
        self.assertEqual(row["cover"], cover)

    def test_sidecar_optional_and_matching_without_renaming(self):
        for i, cover in enumerate(("封面.png", "photo.jpg", "photo-cover.jpg", "")):
            self.media(f"客户{i}/photo.mp4")
            if cover:
                self.media(f"客户{i}/{cover}")
        rows = scan(self.root)
        self.assertEqual(len(rows), 4)
        self.assertEqual([Path(r["cover"]).name for r in rows], ["封面.png", "photo.jpg", "photo-cover.jpg", ""])
        self.assertTrue(all(r["kind"] == "video" and Path(r["files"][0]).exists() for r in rows))

    def test_real_client_layouts_bare_final_clip_and_cover_inside_final_folder(self):
        # 客户真实目录只有两种：成片.mp4 直接放在客户目录（没有封面图，按平台默认帧）；
        # 或者 成片/ 文件夹里一条视频加一张封面（同名、cover、封面 三种命名）。
        bare = self.media("测试乙/成片.mp4")
        same = self.media("陈萱/成片/陈萱.mp4")
        same_cover = self.media("陈萱/成片/陈萱.jpg")
        clip = self.media("林可/成片/正片.mp4")
        cover = self.media("林可/成片/cover.jpg")
        final = self.media("周彤/成片/成片.mp4")
        final_cover = self.media("周彤/成片/封面.png")
        rows = scan(self.root, kind="video")
        got = {r["client_name"]: (r["files"], r["cover"]) for r in rows}
        self.assertEqual(got["测试乙"], ([bare], ""))
        self.assertEqual(got["陈萱"], ([same], same_cover))
        self.assertEqual(got["林可"], ([clip], cover))
        self.assertEqual(got["周彤"], ([final], final_cover))
        # 封面只作为视频封面，不能再被当成一条图文去发布。
        self.assertEqual(scan(self.root, kind="image"), [])
        self.assertTrue(all(Path(r["cover"]).is_file() for r in rows if r["cover"]))

    def test_archived_days_and_production_assets_never_enter_a_queue(self):
        for path in ("片尾.mp4", "片头1.MP4", "11.9/混剪.mp4", "11.9/混剪1.mp4",
                     "11.9/混剪/1.mp4", "11.18（已发）/客户/成片.mp4", "11.28(已发)/1.jpg",
                     "11.9/张三/张三精选-封面.jpg", "11.9/李四/封面_配图.jpg"):
            self.media(path)
        p = self.media("11.9/张三/成片11月27日 (2).mp4")
        self.assertEqual([r["files"] for r in scan(self.root)], [[p]])
        self.assertEqual(scan(self.root / "11.18（已发）/客户"), [])

    def test_separate_photo_and_bts_and_one_job_per_clip(self):
        p = self.media("11.9/张三/精修/2.jpg")
        b = self.media("11.9/张三/花絮照/2.jpg")
        v = self.media("11.9/张三/成片.mp4")
        clips = [self.media(f"11.9/张三/花絮照/IMG_{i}.MP4") for i in (2, 4, 10)]
        rows = scan(self.root)
        self.assertEqual([r["files"] for r in rows], [[p], [v], [b], *[[c] for c in clips]])
        self.assertEqual([r["role"] for r in rows],
                         ["photo", "video", "behind_image", "behind_video", "behind_video", "behind_video"])
        self.assertEqual([r["files"] for r in scan(self.root, kind="image")], [[p]])
        self.assertEqual([r["files"] for r in scan(self.root, kind="image", keyword="花絮")], [[b]])
        self.assertEqual([r["files"] for r in scan(self.root, kind="video", keyword="花絮")],
                         [[c] for c in clips])

    def test_clean_copy_names_without_changing_original_paths(self):
        fixtures = {
            "11.9/河马-张三 /精修/1.jpg": "张三",
            "11.14/ 李四-演员资料/成片.mp4": "李四",
            "2026-11-15_王五_演员资料照/2.jpg": "王五",
            "11月3号赵六/花絮照/IMG_666.MP4": "赵六",
            "11.16/成片.mp4": "",
            "11.25/张七-成片.mp4": "张七",
        }
        expected = {self.media(path): client for path, client in fixtures.items()}
        self.assertEqual({row["files"][0]: row["client_name"] for row in scan(self.root)}, expected)


class PurposeCatalogTests(unittest.TestCase):
    """托管选材：同一组临时数据从年、月、客户各层进入，三类用途一致且互不合并。"""

    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root = Path(area.name).resolve()

    def media(self, name, mtime=100, content=b"catalog fixture", root=None):
        path = (root or self.root) / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return str(path)

    def purpose_rows(self, root, **options):
        return scan(root, ALL, purpose="all", **options)

    def build(self):
        """两种真实布局加三类用途，以及一律不进托管的文件。"""
        self.media("2026年/11月/11月1号 客户甲/1.JPG", 10)
        self.media("2026年/11月/11月1号 客户甲/2.JPG", 11)
        self.media("2026年/11月/11月2号/客户乙/精修图片/a.jpg", 20)
        self.media("2026年/11月/11月2号/客户乙/精修图片/b.jpg", 21)
        self.media("2026年/11月/11月2号/客户乙/精修图片/c.jpg", 22)
        self.media("2026年/11月/11月2号/客户乙/花絮照/d.jpg", 30)
        self.media("2026年/11月/11月2号/客户乙/成片/11.2.mp4", 40)
        self.media("2026年/11月/11月2号/客户乙/成片/11.2.jpg", 41)
        self.media("2026年/11月/11月3号/客户丙/成片.mp4", 50)
        self.media("2026年/11月/11月3号/客户丙/1.jpg", 51)
        self.media("2026年/12月/12月5号/客户戊/精修/1.jpg", 60)
        self.media("2026年/12月/12月5号/客户戊/花絮照片/d.jpg", 61)
        for name in ("2026年/11月/11月3号/客户丙/花絮照片/IMG_0001.MOV",
                     "2026年/11月/11月3号/客户丙/11.3.mp4", "2026年/11月/11月3号/客户丙/片尾.mp4",
                     "2026年/11月/11月4号/客户丁/封面.jpg", "2026年/11月/11月4号/客户丁/成片/预览.mp4"):
            self.media(name)
        return self.root / "2026年"

    def summary(self, rows):
        return [(r["relative_path"], r["purpose"], [Path(f).name for f in r["files"]],
                 Path(r["cover"]).name if r["cover"] else "", r["client_name"], r["year"], r["month"])
                for r in rows]

    def test_year_month_and_customer_entries_agree_on_the_same_groups(self):
        year = self.build()
        expected = [
            ("11月/11月1号 客户甲", "retouched", ["1.JPG", "2.JPG"], "", "客户甲", "2026", "11"),
            ("11月/11月2号/客户乙", "retouched", ["a.jpg", "b.jpg", "c.jpg"], "", "客户乙", "2026", "11"),
            ("11月/11月2号/客户乙", "final", ["11.2.mp4"], "11.2.jpg", "客户乙", "2026", "11"),
            ("11月/11月2号/客户乙", "behind", ["d.jpg"], "", "客户乙", "2026", "11"),
            ("11月/11月3号/客户丙", "retouched", ["1.jpg"], "", "客户丙", "2026", "11"),
            ("11月/11月3号/客户丙", "final", ["成片.mp4"], "", "客户丙", "2026", "11"),
            ("12月/12月5号/客户戊", "retouched", ["1.jpg"], "", "客户戊", "2026", "12"),
            ("12月/12月5号/客户戊", "behind", ["d.jpg"], "", "客户戊", "2026", "12"),
        ]
        self.assertEqual(self.summary(self.purpose_rows(year)), expected)
        self.assertTrue(all(r["purpose_name"] == {"retouched": "精修图", "behind": "花絮照", "final": "剪辑成片"}[r["purpose"]]
                            for r in self.purpose_rows(year)))
        month = self.summary(self.purpose_rows(year / "11月"))
        self.assertEqual([(f"11月/{p}", *rest) for p, *rest in month], expected[:6])
        for entry, prefix in ((year / "11月/11月2号", "11月/11月2号"), (year / "11月/11月2号/客户乙", "11月/11月2号")):
            with self.subTest(entry=entry.name):
                rows = self.summary(self.purpose_rows(entry))
                self.assertEqual([(f"{prefix}/{p}", *rest) for p, *rest in rows], expected[1:4])
        self.assertTrue(all((r["year"], r["month"]) == ("2026", "11") for r in self.purpose_rows(year / "11月/11月2号/客户乙")))

    def test_client_names_lose_dates_purposes_and_sent_marks_but_never_become_technical_names(self):
        sent = self.media("11月/11月1号 客户甲-已发布26.12.11-XHS/精修/1.jpg")
        self.media("11月/11月2号 客户乙 精修图片/2.jpg")
        self.media("11月/11月2号 客户乙 花絮照/3.jpg")
        self.media("11月/11月2号 客户乙 剪辑成片/4.mp4")
        sent_folder = self.media("11月/11月3号 客户丙-已发/5.jpg")
        self.media("11月/11月3号/客户丁 成片/6.mp4")
        got = {(r["purpose"], r["client_name"]): r for r in self.purpose_rows(self.root)}
        self.assertCountEqual(list(got), [("retouched", "客户甲"), ("retouched", "客户乙"), ("behind", "客户乙"),
                                          ("final", "客户乙"), ("final", "客户丁")])
        # A folder somebody marked as sent by hand is never offered again, in either mode.
        self.assertNotIn(sent_folder, [f for r in scan(self.root, ALL) for f in r["files"]])
        self.assertEqual(scan(Path(sent_folder).parent, ALL, purpose="all"), [])
        self.assertEqual(got["retouched", "客户甲"]["files"], [sent])
        self.assertEqual((got["retouched", "客户甲"]["published"], got["retouched", "客户甲"]["targets"]),
                         (["xhs"], ["douyin", "channels"]))
        self.assertEqual(scan(self.root, ["xhs"], purpose="all", keyword="客户甲"), [])
        for label in ("精修图片", "精修图", "花絮照片", "剪辑成片", "成片视频", "Output", "11月1号", "11月1号 精修图片"):
            with self.subTest(label=label):
                self.assertEqual(clean_client_name(label), "")
        self.assertEqual(clean_client_name("河马-客户甲-已发"), "客户甲")
        self.assertEqual(clean_client_name("11月2号 客户乙 成片"), "客户乙")
        self.assertEqual(clean_client_name("客户甲 精修图片 "), "客户甲")

    def test_same_client_name_on_different_days_or_other_clients_is_never_merged(self):
        first = self.media("11月/11月1号/张三/精修/1.jpg")
        second = self.media("11月/11月2号/张三/精修/2.jpg")
        third = self.media("11月/11月2号/李四/精修/3.jpg")
        rows = scan(self.root / "11月", ALL, purpose="retouched")
        self.assertEqual([r["files"] for r in rows], [[first], [second], [third]])
        self.assertEqual([r["client_name"] for r in rows], ["张三", "张三", "李四"])
        self.assertEqual(len({r["folder"] for r in rows}), 3)
        self.assertEqual(len({r["relative_path"] for r in rows}), 3)

    def test_only_explicit_final_cuts_are_offered_and_covers_pair_only_when_unambiguous(self):
        paired = self.media("客户甲/成片/11.27.mp4")
        cover = self.media("客户甲/成片/封面.jpg")
        two = [self.media(f"客户乙/成片/{n}.mp4") for n in ("11.27", "11.28")]
        self.media("客户乙/成片/封面.jpg")
        bare = self.media("客户丙/成片.mp4")
        inside = self.media("客户丁/成片/张三.mp4")
        dated = self.media("客户丁/成片/2026-11-27.mov")
        for name in ("客户戊/张三.mp4", "客户己/2026-11-27.mp4", "客户庚/成片/花絮成片.mp4",
                     "客户辛/成片/成片-粗剪.mp4", "客户壬/花絮照/成片.mp4", "客户癸/成片/成片_片尾.mp4",
                     "客户子/成片/样片.mp4"):
            self.media(name)
        rows = scan(self.root, ALL, purpose="final")
        offered = sorted((Path(r["files"][0]).name, r["client_name"], Path(r["cover"]).name if r["cover"] else "")
                         for r in rows)
        self.assertEqual(offered, sorted([(Path(paired).name, "客户甲", "封面.jpg"), (Path(bare).name, "客户丙", ""),
                                          (Path(inside).name, "客户丁", ""), (Path(dated).name, "客户丁", ""),
                                          *[(Path(t).name, "客户乙", "") for t in two]]))
        paired_row = next(r for r in rows if r["client_name"] == "客户甲")
        self.assertEqual((paired_row["files"], paired_row["cover"]), ([paired], cover))
        self.assertTrue(all(r["kind"] == "video" and r["purpose"] == "final" for r in rows))

    def test_retouched_outranks_loose_jpgs_and_bts_photos_are_not_swallowed_by_raw_clips(self):
        refined = self.media("客户甲/精修/1.jpg")
        self.media("客户甲/2.jpg")
        bts = [self.media(f"客户甲/花絮照/IMG_{n:04d}.JPG") for n in (1, 2)]
        clip = self.media("客户甲/花絮照/IMG_0001.MOV")
        loose = self.media("客户乙/1.jpg")
        loose_bts = self.media("客户乙/花絮照/2.jpg")
        labelled = self.media("客户丙/精修图片/1.jpg")
        self.media("客户丙/2.jpg")
        rows = scan(self.root, ALL, purpose="all")
        # Sequential order follows the natural folder order (丙, 乙, 甲 here), never the creation order.
        self.assertEqual([(r["purpose"], r["files"]) for r in rows],
                         [("retouched", [labelled]), ("retouched", [loose]), ("behind", [loose_bts]),
                          ("retouched", [refined]), ("behind", bts)])
        # The old entry still pairs a clip with its same-named photo, as it always did.
        old = {r["role"]: r for r in scan(self.root / "客户甲")}
        self.assertEqual((old["photo"]["files"], old["behind_image"]["files"], old["behind_video"]["cover"]),
                         ([refined], [bts[1]], bts[0]))

    def test_unfinished_hidden_and_generated_files_stay_out(self):
        fresh = Path(self.media("客户甲/精修/1.jpg", mtime=None))
        self.media("客户甲/精修/2.jpg", content=b"")
        kept = self.media("客户甲/精修/3.jpg")
        for name in (".4.jpg", "四宫格_5.jpg", "6-logo.jpg"):
            self.media(f"客户甲/精修/{name}")
        clip = Path(self.media("客户甲/成片.mp4", mtime=None))
        self.media("客户甲/成片_preview.mp4")
        # The old entry keeps listing a freshly written file; the hosted one waits for the
        # whole retouched folder to settle instead of offering the part that is already there.
        self.assertEqual([r["files"] for r in scan(self.root, kind="image")], [[str(fresh), kept]])
        self.assertEqual([r["files"] for r in scan(self.root, kind="video")], [[str(clip)]])
        self.assertEqual(self.purpose_rows(self.root), [])
        for path in (fresh, clip):
            os.utime(path, (time.time() - 61, time.time() - 61))
        self.assertEqual([(r["purpose"], r["files"]) for r in self.purpose_rows(self.root)],
                         [("final", [str(clip)])])  # 2.jpg 仍是空文件，不能只取其余两张。
        (self.root / "客户甲/精修/2.jpg").unlink()
        rows = self.purpose_rows(self.root)
        self.assertEqual([(r["purpose"], r["files"]) for r in rows],
                         [("retouched", [str(fresh), kept]), ("final", [str(clip)])])

    def test_old_entry_is_unchanged_and_hosted_rescans_are_stable(self):
        p = self.media("11.9/张三/精修/2.jpg", 20)
        b = self.media("11.9/张三/花絮照/IMG_1.MOV", 30)
        v = self.media("11.9/张三/11.9.mp4", 40)
        final = self.media("11.9/张三/成片.mp4", 10)
        self.assertEqual(sorted(f for r in scan(self.root) for f in r["files"]), sorted([p, b, v, final]))
        self.assertEqual([r["role"] for r in scan(self.root)], ["photo", "video", "video", "behind_video"])
        expected = [("retouched", [p]), ("final", [final])]
        first = [(r["purpose"], r["files"]) for r in self.purpose_rows(self.root)]
        self.assertEqual(first, expected)
        self.assertEqual([(r["purpose"], r["files"]) for r in self.purpose_rows(self.root)], first)
        self.assertEqual([(r["purpose"], r["files"]) for r in self.purpose_rows(self.root, order="latest")], first)
        os.utime(final, (90, 90))
        self.assertEqual([(r["purpose"], r["files"]) for r in self.purpose_rows(self.root, order="latest")],
                         [("final", [final]), ("retouched", [p])])
        # Creating the same folders in the opposite order must not change the sequential order.
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        other = Path(area.name).resolve()
        for name in ("11.9/张三/成片.mp4", "11.9/张三/11.9.mp4", "11.9/张三/花絮照/IMG_1.MOV", "11.9/张三/精修/2.jpg"):
            self.media(name, root=other)
        self.assertEqual([Path(f).name for r in scan(other, ALL, purpose="all") for f in r["files"]],
                         ["2.jpg", "成片.mp4"])
        with self.assertRaisesRegex(ValueError, "用途"):
            scan(self.root, purpose="guess")
        with self.assertRaisesRegex(ValueError, "顺序"):
            scan(self.root, purpose="all", order="random")

    def test_single_purpose_filters_and_platform_marks_still_apply(self):
        self.media("客户甲/精修/1.jpg")
        self.media("客户甲/花絮照/2.jpg")
        self.media("客户甲/成片.mp4")
        self.assertEqual([r["purpose"] for r in scan(self.root, ALL, purpose="retouched")], ["retouched"])
        self.assertEqual([r["purpose"] for r in scan(self.root, ALL, purpose="behind")], ["behind"])
        self.assertEqual([r["purpose"] for r in scan(self.root, ALL, purpose="final")], ["final"])
        self.assertEqual([r["purpose"] for r in scan(self.root, ALL, purpose="all", kind="video")], ["final"])
        self.assertEqual([r["purpose"] for r in scan(self.root, ALL, purpose="all", kind="image")], ["retouched", "behind"])
        self.media("已发客户-已发布26.12.11-xhs/精修/1.jpg")
        self.assertEqual({r["client_name"] for r in scan(self.root, ["xhs"], purpose="all")}, {"客户甲"})
        row, = scan(self.root, ["xhs", "douyin"], purpose="retouched", keyword="已发客户")
        self.assertEqual((row["client_name"], row["published"], row["targets"]), ("已发客户", ["xhs"], ["douyin"]))
        self.assertEqual(scan(self.root, ["xhs"], purpose="all", include_published=True, keyword="已发客户")[0]["targets"], [])


class ReviewReproTests(unittest.TestCase):
    """独立复验退回的五个最短复现，每条用独立临时目录。"""

    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.root = Path(area.name).resolve()

    def media(self, name, mtime=180):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"catalog fixture")
        if mtime is not None:
            os.utime(path, (time.time() - mtime, time.time() - mtime))
        return str(path)

    def rows(self, entry, **options):
        return scan(entry, ALL, purpose="all", **options)

    def entries(self, *parts):
        return [self.root / "2026年", self.root / "2026年/11月", self.root.joinpath("2026年/11月", *parts)]

    def test_unedited_video_under_a_final_folder_is_excluded(self):
        self.media("2026年/11月/11.9/客户甲/成片/未剪/IMG_0325.mov")
        self.media("2026年/11月/11.9/客户甲/成片/未剪1.mp4")
        self.media("2026年/11月/11.9/客户甲/成片/粗剪/11.9.mp4")
        kept = self.media("2026年/11月/11.9/客户甲/成片/11.9.mp4")
        for entry in self.entries("11.9/客户甲"):
            with self.subTest(entry=entry.name):
                self.assertEqual([r["files"] for r in self.rows(entry)], [[kept]])

    def test_dated_client_bts_folders_stay_separate_from_every_entry(self):
        first = self.media("2026年/11月/11月2号 客户乙 花絮照/a.jpg")
        second = self.media("2026年/11月/11月3号 客户丙 花絮照/b.jpg")
        for entry in (self.root / "2026年", self.root / "2026年/11月"):
            with self.subTest(entry=entry.name):
                self.assertEqual([(r["purpose"], r["client_name"], r["files"], r["year"], r["month"]) for r in self.rows(entry)],
                                 [("behind", "客户乙", [first], "2026", "11"), ("behind", "客户丙", [second], "2026", "11")])

    def test_fresh_retouched_folder_is_waited_for_instead_of_falling_back(self):
        loose = self.media("2026年/11月/11.9/客户甲/1.JPG")
        fresh = self.media("2026年/11月/11.9/客户甲/精修/2.jpg", mtime=None)
        for entry in self.entries("11.9/客户甲"):
            with self.subTest(entry=entry.name):
                self.assertEqual(self.rows(entry), [])
        os.utime(fresh, (time.time() - 181, time.time() - 181))
        self.media("2026年/11月/11.9/客户甲/3.jpg", mtime=None)
        for entry in self.entries("11.9/客户甲"):
            with self.subTest(entry=entry.name):
                self.assertEqual([(r["purpose"], r["client_name"], r["files"]) for r in self.rows(entry)],
                                 [("retouched", "客户甲", [fresh])])
        self.assertNotIn(loose, [f for r in self.rows(self.root / "2026年") for f in r["files"]])

    def test_final_folder_named_with_a_purpose_word_belongs_to_the_client(self):
        video = self.media("2026年/11月/11.9/客户甲/剪辑成片/11.9.mp4")
        for entry in self.entries("11.9/客户甲"):
            with self.subTest(entry=entry.name):
                row, = self.rows(entry)
                self.assertEqual((row["purpose"], row["client_name"], row["files"]), ("final", "客户甲", [video]))
                self.assertEqual(Path(row["folder"]).name, "客户甲")
                self.assertEqual(Path(row["source_folder"]).name, "剪辑成片")
        image = self.media("2026年/11月/11.9/客户乙/精修图片/1.jpg")
        row, = self.rows(self.root / "2026年/11月/11.9/客户乙")
        self.assertEqual((row["purpose"], row["client_name"], row["files"]), ("retouched", "客户乙", [image]))
        self.assertEqual(Path(row["folder"]).name, "客户乙")

    def test_cover_of_an_excluded_clip_is_never_given_to_the_final_cut(self):
        final = self.media("2026年/11月/11.9/客户甲/成片.mp4")
        self.media("2026年/11月/11.9/客户甲/未剪.mp4")
        self.media("2026年/11月/11.9/客户甲/未剪-封面.jpg")
        for entry in self.entries("11.9/客户甲"):
            with self.subTest(entry=entry.name):
                row, = self.rows(entry)
                self.assertEqual((row["files"], row["cover"]), ([final], ""))
        self.media("2026年/11月/11.9/客户甲/IMG_0001.mov")
        self.media("2026年/11月/11.9/客户甲/IMG_0001_封面.jpg")
        self.assertEqual([(r["files"], r["cover"]) for r in self.rows(self.root / "2026年")], [([final], "")])
        # A cover that belongs to nobody is still paired with the only final cut.
        self.media("2026年/11月/11.9/客户甲/成片-封面.jpg")
        row, = self.rows(self.root / "2026年")
        self.assertEqual(Path(row["cover"]).name, "成片-封面.jpg")

    def test_final_cut_waits_while_its_own_cover_is_still_being_written(self):
        final = self.media("2026年/11月/11.9/客户甲/成片.mp4")
        self.media("2026年/11月/11.9/客户甲/成片-封面.jpg", mtime=None)
        self.assertEqual(self.rows(self.root / "2026年"), [])
        self.media("2026年/11月/11.9/客户甲/花絮照/IMG_0001.jpg", mtime=None)
        self.assertEqual(self.rows(self.root / "2026年"), [])


if __name__ == "__main__":
    unittest.main()
