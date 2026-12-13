"""Fixture-only tests for the scanner shared by manual, queue and daily work."""
import os
from datetime import date
from pathlib import Path
import tempfile
import unittest

from material_catalog import marked_name, parse_marker, remaining_targets, scan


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


if __name__ == "__main__":
    unittest.main()
