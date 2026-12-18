"""03 水印和拼图：图文托管的独立加工步骤。

全部用脱敏编号样图、临时 Logo 和临时数据库；不读真实数据、不联网、不启动浏览器。
用法：
    python -B -m unittest hosted_images_tests
    python -B hosted_images_tests.py --acceptance <验收目录>   # 生成前后对照、拼图预览、样片和摘要
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import warnings
from pathlib import Path
from unittest.mock import Mock, patch

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps

import imagefx
import platform_xhs
import publish_guard
import server
from distribution_plans import DailyPlans
from distribution_service import DistributionService

# 固定测试配置：写进临时数据库，当作“账号保存的图片参数”读取；每项都可以被覆盖。
FIXED_TEST_CONFIG = {
    "fx_enabled": True,
    "watermark_enabled": True, "watermark_text": "摄影师示例", "watermark_opacity": 5, "watermark_scale": 60,
    "logo_enabled": True, "logo_scale": 18, "logo_position": "89%,50%", "logo_opacity": 100,
    "collage_threshold": 4,
}
PALETTE = [(58, 96, 150), (150, 74, 96), (64, 128, 110), (168, 128, 52), (96, 84, 140), (150, 92, 60)]


def _big_font(size):
    try:
        return ImageFont.truetype("/System/Library/Fonts/Hiragino Sans GB.ttc", size, index=0)
    except Exception:
        try:
            return ImageFont.load_default(size=size)
        except TypeError:
            return ImageFont.load_default()


def marked(first, second, threshold):
    """两张同尺寸图片里，差值超过 threshold 的像素个数；用来数水印画了多少像素。"""
    with Image.open(first) as a, Image.open(second) as b:
        diff = ImageChops.difference(a.convert("RGB"), b.convert("RGB"))
    red, green, blue = diff.split()
    strongest = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    return sum(1 for value in strongest.getdata() if value > threshold)


def strong_bbox(first, second, threshold=60):
    """两张同尺寸图片里差值明显的区域；用来定位 Logo，忽略 5% 的淡水印。"""
    with Image.open(first) as a, Image.open(second) as b:
        diff = ImageChops.difference(a.convert("RGB"), b.convert("RGB"))
    red, green, blue = diff.split()
    strongest = ImageChops.lighter(ImageChops.lighter(red, green), blue)
    return strongest.point(lambda value: 255 if value > threshold else 0).getbbox()


def sample_image(path, index, size=(1200, 1600)):
    """脱敏编号样图：渐变底色加一个大号编号，用来肉眼核对图序和拼图位置。"""
    width, height = size
    top, bottom = PALETTE[index % len(PALETTE)], PALETTE[(index + 2) % len(PALETTE)]
    image = Image.new("RGB", size)
    draw = ImageDraw.Draw(image)
    for y in range(height):
        ratio = y / max(1, height - 1)
        draw.line([(0, y), (width, y)], fill=tuple(int(a + (b - a) * ratio) for a, b in zip(top, bottom)))
    draw.ellipse([width * 0.2, height * 0.12, width * 0.8, height * 0.12 + width * 0.6], fill=(236, 226, 208))
    draw.polygon([(width * 0.3, height), (width * 0.7, height), (width * 0.5, height * 0.5)], fill=(228, 214, 196))
    text = f"{index + 1:02d}"
    font = _big_font(int(width * 0.42))
    box = draw.textbbox((0, 0), text, font=font)
    draw.text(((width - box[2] + box[0]) / 2, (height - box[3] + box[1]) / 2), text, font=font, fill=(255, 255, 255))
    image.save(path, "JPEG", quality=95)
    return path


def color_count(image, color, tolerance=40):
    """图片里接近某个颜色的像素个数；用来找样图上的标记色带。"""
    red, green, blue = image.convert("RGB").split()
    mask = Image.new("L", image.size, 255)
    for band, value in ((red, color[0]), (green, color[1]), (blue, color[2])):
        mask = ImageChops.multiply(mask, band.point(lambda v, want=value: 255 if abs(v - want) <= tolerance else 0))
    return mask.histogram()[255]


def portrait_image(path, index, ratio_w, ratio_h):
    """脱敏竖版人像样图：比例各不相同。最顶端一条红色标记带、最底端一条蓝色标记带，
    画面上方是头部、下方是肩部，用来核对拼图有没有裁掉头顶或整张图是否完整。"""
    height = 1600
    width = int(height * ratio_w / ratio_h)
    image = Image.new("RGB", (width, height), (232, 226, 216))
    draw = ImageDraw.Draw(image)
    draw.rectangle([0, 0, width, int(height * 0.03)], fill=(214, 40, 40))
    draw.rectangle([0, int(height * 0.97), width, height], fill=(40, 80, 214))
    head = width * 0.21
    draw.ellipse([width / 2 - head, height * 0.05, width / 2 + head, height * 0.05 + head * 2.4], fill=(226, 190, 160))
    draw.polygon([(width * 0.08, height), (width * 0.92, height), (width * 0.72, height * 0.52), (width * 0.28, height * 0.52)], fill=(70, 86, 120))
    text = f"{index + 1:02d}"
    font = _big_font(int(width * 0.3))
    box = draw.textbbox((0, 0), text, font=font)
    draw.text(((width - box[2] + box[0]) / 2, height * 0.72), text, font=font, fill=(255, 255, 255))
    image.save(path, "JPEG", quality=95)
    return path


def make_logo(path):
    """临时 Logo：带透明通道的 PNG，内容是色块加字母，不代表任何真实品牌。"""
    logo = Image.new("RGBA", (600, 240), (0, 0, 0, 0))
    draw = ImageDraw.Draw(logo)
    draw.rounded_rectangle([8, 8, 592, 232], radius=48, fill=(20, 20, 24, 225))
    draw.ellipse([36, 52, 156, 188], fill=(236, 190, 92, 255))
    font = _big_font(120)
    draw.text((190, 48), "TT", font=font, fill=(255, 255, 255, 255))
    logo.save(path, "PNG")
    return path


def sha(path):
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def digests(paths):
    return [sha(p) for p in paths]


def labeled_strip(pairs, height=520, title=None):
    """把若干（说明文字, 图片）左右拼成一张对照图，方便独立打开查看。"""
    tiles = []
    for caption, picture in pairs:
        tile = picture.convert("RGB").copy()
        tile.thumbnail((2000, height), Image.LANCZOS)
        canvas = Image.new("RGB", (tile.width, tile.height + 46), (24, 24, 28))
        canvas.paste(tile, (0, 46))
        ImageDraw.Draw(canvas).text((10, 10), caption, font=_big_font(28), fill=(255, 255, 255))
        tiles.append(canvas)
    sheet = Image.new("RGB", (sum(t.width for t in tiles) + 12 * (len(tiles) - 1), tiles[0].height + (60 if title else 0)), (24, 24, 28))
    x = 0
    if title:
        ImageDraw.Draw(sheet).text((12, 12), title, font=_big_font(32), fill=(255, 220, 150))
    for tile in tiles:
        sheet.paste(tile, (x, 60 if title else 0))
        x += tile.width + 12
    return sheet


class HostedRenderStep(unittest.TestCase):
    """imagefx.render_post：纯加工步骤，只碰副本。"""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.logo = make_logo(self.root / "logo.png")
        self.fx = {**imagefx.DEFAULT_PARAMS, **FIXED_TEST_CONFIG, "logo_path": str(self.logo)}
        self.source = self.root / "原图"
        self.source.mkdir()
        self.before = {}

    def images(self, count):
        for stale in self.source.iterdir():
            stale.unlink()  # 同一测试里多次取样时，文件夹里只留这一次的样图
        paths = [sample_image(self.source / f"{i + 1:02d}.jpg", i) for i in range(count)]
        self.before = {p.name: sha(p) for p in paths}
        return [str(p) for p in paths]

    def render(self, count, out="post", fx=None, limit=None):
        return imagefx.render_post(self.images(count), fx or self.fx, self.root / out, limit=limit)

    def assert_originals_untouched(self):
        self.assertEqual({p.name: sha(p) for p in self.source.iterdir()}, self.before)

    def test_two_and_three_images_keep_order_without_collage(self):
        for count in (2, 3):
            result = self.render(count, f"post-{count}")
            self.assertEqual([o["role"] for o in result["manifest"]["outputs"]], ["single"] * count)
            self.assertFalse(result["manifest"]["collage"])
            for single, original in zip(result["files"], result["sources"]):
                with Image.open(single) as a, Image.open(original) as b:
                    self.assertEqual(a.size, b.size)
                    self.assertIsNotNone(ImageChops.difference(a.convert("RGB"), b.convert("RGB")).getbbox())
            self.assertEqual([o["name"] for o in result["manifest"]["originals"]], [f"{i + 1:02d}.jpg" for i in range(count)])
            self.assertEqual([o["sha256"] for o in result["manifest"]["originals"]], [self.before[f"{i + 1:02d}.jpg"] for i in range(count)])
            self.assert_originals_untouched()

    def test_four_and_five_images_lead_with_collage_and_keep_every_single(self):
        for count in (4, 5):
            result = self.render(count, f"post-{count}")
            outputs = result["manifest"]["outputs"]
            self.assertTrue(result["manifest"]["collage"])
            self.assertEqual([o["role"] for o in outputs], ["collage"] + ["single"] * count)
            self.assertEqual([o["source"] for o in outputs], [None] + list(range(count)))
            self.assertEqual(len(result["files"]), count + 1)
            with Image.open(result["files"][0]) as collage:
                self.assertEqual(collage.size, (1242, 1652))  # 3:4 竖版封面：两行 617×822 的格子加 8 像素间隔
            for single, original in zip(result["files"][1:], result["sources"]):
                with Image.open(single) as a, Image.open(original) as b:
                    self.assertEqual(a.size, b.size)  # 单图保持原尺寸和原顺序
            self.assertEqual(len(set(o["sha256"] for o in outputs)), count + 1)
            self.assertEqual([f["path"] for f in result["frozen"]], result["files"])
            self.assert_originals_untouched()

    def test_each_output_carries_watermark_and_logo_exactly_once(self):
        result = self.render(4, "post-4")
        fx = self.fx
        # 单图 = 原图叠一次水印和 Logo 后的编码结果；叠了两次就不会逐字节相同。
        for single, original in zip(result["files"][1:], result["sources"]):
            expected = imagefx._jpeg_bytes(imagefx.compose_one(Path(original), fx, logo_by_width=True))
            self.assertEqual(Path(single).read_bytes(), expected)
        # 拼图由原图拼成后再整体套印一次，不是用套印过的单图再拼一遍。
        strong = {**fx, "watermark_opacity": 100, "logo_enabled": False}
        sources = [Path(p) for p in result["sources"][:4]]
        stamped = [imagefx.compose_one(p, strong) for p in sources]
        once = imagefx._apply_overlays(imagefx._collage_canvas(sources, 2, 2, imagefx.COLLAGE_GAP, imagefx.COLLAGE_BG, contain=True), strong)
        twice = imagefx._apply_overlays(imagefx._collage_canvas([self.save(p, self.root / f"stamped-{i}.jpg") for i, p in enumerate(stamped)], 2, 2, imagefx.COLLAGE_GAP, imagefx.COLLAGE_BG, contain=True), strong)
        strong_result = imagefx.render_post([str(p) for p in sources], strong, self.root / "strong-4")
        self.assertEqual(Path(strong_result["files"][0]).name, "post-00-collage.jpg")
        reference = self.save(imagefx._collage_canvas(sources, 2, 2, imagefx.COLLAGE_GAP, imagefx.COLLAGE_BG, contain=True), self.root / "reference.jpg")
        ours = marked(strong_result["files"][0], reference, 30)
        single_pass = marked(self.save(once, self.root / "once.jpg"), reference, 30)
        double_pass = marked(self.save(twice, self.root / "twice.jpg"), reference, 30)
        self.assertLess(abs(ours - single_pass), single_pass * 0.15)  # 只套印一次
        self.assertLess(ours, double_pass * 0.75)  # 没有把单图里的水印再带进拼图
        # 拼图自己也带 Logo：中心在水平 50%、垂直 89%，位置与账号保存的一致。
        box = strong_bbox(result["files"][0], reference)
        self.assertIsNotNone(box)
        center = ((box[0] + box[2]) / 2 / 1242, (box[1] + box[3]) / 2 / 1652)
        self.assertAlmostEqual(center[0], 0.50, delta=0.01)
        self.assertAlmostEqual(center[1], 0.89, delta=0.01)
        self.assertGreater(box[1], 0)
        self.assertLess(box[3], 1652)  # Logo 完整落在拼图画面内

    @staticmethod
    def save(image, path):
        image.save(path, "JPEG", quality=100)
        return str(path)

    def test_hosted_logo_width_is_a_share_of_the_picture_width(self):
        # 600×240 不带透明边的横版 Logo：托管按成品画面宽度 × 18% 定宽，不再按短边算法放大。
        opaque = Image.new("RGB", (600, 240), (0, 0, 0))
        opaque.save(self.root / "opaque.png")
        fx = {**self.fx, "logo_path": str(self.root / "opaque.png"), "watermark_enabled": False, "collage_threshold": 0}
        small = sample_image(self.root / "small.jpg", 0, (600, 800))
        result = imagefx.render_post([small], fx, self.root / "logo-small")
        box = strong_bbox(result["files"][0], result["sources"][0])
        self.assertEqual(box, (246, 690, 354, 733))  # 宽 108 = 600 × 18%，中心在水平 50%、垂直 89%
        self.assertEqual(box[2] - box[0], round(600 * 0.18))
        self.assertAlmostEqual((box[1] + box[3]) / 2 / 800, 0.89, delta=0.01)
        singles = self.render(4, "logo-large", fx=fx)
        box = strong_bbox(singles["files"][0], singles["sources"][0])
        self.assertEqual(box[2] - box[0], round(1200 * 0.18))  # 1200 宽的单图：216 像素
        collage_fx = {**fx, "collage_threshold": 4}
        result = self.render(4, "logo-collage", fx=collage_fx)
        bare = self.save(imagefx._collage_canvas([Path(p) for p in result["sources"]], 2, 2, imagefx.COLLAGE_GAP, imagefx.COLLAGE_BG, contain=True), self.root / "bare.jpg")
        box = strong_bbox(result["files"][0], bare)
        self.assertEqual(box[2] - box[0], round(1242 * 0.18))  # 1242 宽的拼图：224 像素
        self.assertAlmostEqual((box[1] + box[3]) / 2 / 1652, 0.89, delta=0.01)
        # 工作台手动设置沿用原来的短边算法，没有改动。
        legacy = imagefx._jpeg_bytes(imagefx.compose_one(Path(small), fx))
        (self.root / "legacy.jpg").write_bytes(legacy)
        self.assertEqual(strong_bbox(self.root / "legacy.jpg", small)[2] - strong_bbox(self.root / "legacy.jpg", small)[0], 270)

    def test_logo_sits_at_saved_position_and_is_not_cropped(self):
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            result = self.render(1, "post-1", fx={**self.fx, "collage_threshold": 0})
        self.assertEqual([w for w in caught if issubclass(w.category, ResourceWarning)], [])  # Logo 文件读完即关闭
        box = strong_bbox(result["files"][0], result["sources"][0])
        width, height = 1200, 1600
        center = ((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)
        self.assertAlmostEqual(center[0] / width, 0.50, delta=0.02)
        self.assertAlmostEqual(center[1] / height, 0.89, delta=0.02)
        self.assertGreater(box[1], 0)
        self.assertLess(box[3], height)  # Logo 完整落在画面内，没有被裁切
        self.assertTrue(200 <= box[2] - box[0] <= 216)  # 1200 宽 × 18% = 216；带透明边的测试 Logo 略窄

    def test_collage_keeps_every_portrait_whole_and_never_cuts_the_head(self):
        ratios = [(2, 3), (9, 16), (3, 4), (4, 5)]
        images = [str(portrait_image(self.source / f"p{index}.jpg", index, w, h)) for index, (w, h) in enumerate(ratios)]
        result = imagefx.render_post(images, self.fx, self.root / "portrait-4")
        collage = Image.open(result["files"][0]).convert("RGB")
        cells = [(0, 0, 617, 822), (625, 0, 1242, 822), (0, 830, 617, 1652), (625, 830, 1242, 1652)]
        for (x0, y0, x1, y1), original in zip(cells, images):
            cell = collage.crop((x0, y0, x1, y1))
            whole = ImageOps.contain(Image.open(original).convert("RGB"), (617, 822), Image.LANCZOS)
            ox, oy = (617 - whole.width) // 2, (822 - whole.height) // 2
            placed = cell.crop((ox, oy, ox + whole.width, oy + whole.height))
            self.assertEqual(placed.size, whole.size)
            diff = ImageChops.difference(placed, whole)
            self.assertLess(sum(sum(band.getdata()) for band in diff.split()) / (whole.width * whole.height * 3), 8)  # 只差 5% 的网格水印
            self.assertGreater(color_count(cell, (214, 40, 40)), 1500)  # 画面最顶端的红色标记带还在：头顶没有被裁掉
            self.assertGreater(color_count(cell, (40, 80, 214)), 1500)  # 画面最底端的蓝色标记带也在：整张图完整
        cropped = imagefx._collage_canvas([Path(p) for p in result["sources"]], 2, 2, imagefx.COLLAGE_GAP, imagefx.COLLAGE_BG)
        self.assertLess(color_count(cropped.crop(cells[1]), (214, 40, 40)), 300)  # 对照：旧的居中裁剪方式会裁掉 9:16 竖版的顶端

    def test_watermark_uses_saved_text_opacity_and_density(self):
        src = Path(self.images(1)[0])
        plain = self.root / "plain-1.jpg"
        plain.write_bytes(imagefx._jpeg_bytes(imagefx.compose_one(src, {**self.fx, "logo_enabled": False, "watermark_enabled": False})))
        faint = self.render(1, "faint-1", fx={**self.fx, "logo_enabled": False})["files"][0]
        strong = self.render(1, "strong-1", fx={**self.fx, "logo_enabled": False, "watermark_opacity": 60})["files"][0]
        faint_marks = marked(faint, plain, 3)  # 5% 的网格水印确实画上去了
        self.assertGreater(faint_marks, 3000)
        self.assertGreater(marked(strong, plain, 20), faint_marks)  # 透明度越高，越明显
        named = self.render(1, "named-1", fx={**self.fx, "logo_enabled": False, "watermark_text": "别的文字", "watermark_scale": 30})
        self.assertEqual(named["manifest"]["params"]["watermark_text"], "别的文字")
        self.assertEqual(named["manifest"]["params"]["watermark_scale"], 30)
        self.assertNotEqual(named["manifest"]["outputs"][0]["sha256"], imagefx.sha256_file(faint))

    def test_threshold_is_configurable(self):
        self.assertFalse(self.render(4, "off-4", fx={**self.fx, "collage_threshold": 0})["manifest"]["collage"])
        self.assertFalse(self.render(4, "five-4", fx={**self.fx, "collage_threshold": 5})["manifest"]["collage"])
        self.assertTrue(self.render(5, "five-5", fx={**self.fx, "collage_threshold": 5})["manifest"]["collage"])
        self.assertFalse(self.render(3, "three-3", fx={**self.fx, "collage_threshold": 2})["manifest"]["collage"])  # 2×2 至少要四张

    def test_account_without_saved_effects_only_copies(self):
        result = self.render(4, "copy-4", fx=dict(imagefx.DEFAULT_PARAMS))
        self.assertEqual(result["manifest"]["mode"], "copy")
        self.assertEqual(len(result["files"]), 4)
        self.assertEqual([Path(f).read_bytes() for f in result["files"]], [Path(s).read_bytes() for s in result["sources"]])
        self.assert_originals_untouched()

    def test_missing_logo_blocks_instead_of_returning_originals(self):
        self.logo.unlink()
        with self.assertRaisesRegex(imagefx.RenderError, "LOGO 文件不存在.*已阻止提交"):
            self.render(4, "gone-4")
        self.assertFalse((self.root / "gone-4").exists())
        with self.assertRaisesRegex(imagefx.RenderError, "没有指定 LOGO"):
            self.render(2, "empty-2", fx={**self.fx, "logo_path": ""})
        broken = self.root / "broken.png"
        broken.write_bytes(b"not an image")
        with self.assertRaisesRegex(imagefx.RenderError, "LOGO"):
            self.render(2, "broken-2", fx={**self.fx, "logo_path": str(broken)})
        self.assert_originals_untouched()

    def test_over_common_limit_is_reported_and_nothing_is_dropped(self):
        with self.assertRaisesRegex(imagefx.RenderError, "18 张原图加上拼图共 19 张，超过所选平台每条 18 张的上限"):
            self.render(18, "over-18", limit=18)
        with self.assertRaisesRegex(imagefx.RenderError, "超出的 1 张（18.jpg）会留在素材目录，不上传也不删除"):
            self.render(18, "over-18b", limit=18)
        with self.assertRaisesRegex(imagefx.RenderError, "超出的 2 张（18.jpg、19.jpg）"):
            self.render(19, "over-19", limit=18)
        self.assertEqual(len(self.render(18, "ok-35", limit=35)["files"]), 19)  # 只发抖音时上限是 35 张
        self.assertEqual(len(self.render(18, "ok-none")["files"]), 19)
        with self.assertRaisesRegex(imagefx.RenderError, "19 张，超过"):
            self.render(19, "plain-19", fx={**self.fx, "collage_threshold": 0}, limit=18)
        self.assert_originals_untouched()

    def test_heic_source_is_converted_and_processed(self):
        heic = self.source / "heic.heic"
        kept = Path(__file__).resolve().parent.parent / "验收" / "03-水印和拼图" / "HEIC样片.heic"
        if kept.is_file():
            shutil.copy2(kept, heic)  # 验收目录里带着一张脱敏 HEIC 样片，不依赖本机 sips
        elif not shutil.which("sips"):
            self.skipTest("此系统缺少 macOS HEIC 转换工具")
        else:
            made = subprocess.run(["sips", "-s", "format", "heic", str(sample_image(self.source / "h.jpg", 0)), "--out", str(heic)], capture_output=True)
            if made.returncode != 0 or not heic.is_file():
                self.skipTest("本机没有可用的 HEIC 样图（sips 不能生成）")
            (self.source / "h.jpg").unlink()
        result = imagefx.render_post([str(heic)], self.fx, self.root / "heic-post")
        self.assertTrue(result["sources"][0].endswith("source-00.jpg"))
        self.assertEqual(len(result["files"]), 1)
        self.assertEqual(result["manifest"]["mode"], "render")

    def test_missing_or_unsupported_image_blocks(self):
        with self.assertRaisesRegex(imagefx.RenderError, "图片不存在或格式不支持"):
            imagefx.render_post([str(self.source / "没有这张.jpg")], self.fx, self.root / "missing")
        weird = self.source / "样本.txt"
        weird.write_text("x")
        with self.assertRaisesRegex(imagefx.RenderError, "格式不支持：样本.txt"):
            imagefx.render_post([str(weird)], self.fx, self.root / "weird")


class HostedDistribution(unittest.TestCase):
    """分发与计划入口：小红书在不在、单独补发、三端共用、视频不变。"""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.patches = [patch.object(server, "DB_PATH", self.root / "data" / "test.sqlite3"),
                        patch.object(server, "APP_ROOT", self.root),
                        patch.object(server, "PREPARED_DIR", self.root / "data" / "prepared"),
                        patch.object(imagefx, "ASSETS_DIR", self.root / "data" / "assets"),
                        patch.object(imagefx, "BACKUP_DIR", self.root / "data" / "backup"),
                        patch.object(server, "chrome_profiles", return_value=[{"dir": "Default", "label": "测试"}])]
        for item in self.patches:
            item.start()
            self.addCleanup(item.stop)
        server.init_db()
        self.logo = make_logo(self.root / "logo.png")
        for key, value in {**FIXED_TEST_CONFIG, "logo_path": str(self.logo)}.items():
            server.db_set_setting(key, value)
        server.db_set_setting("account_identity:Default", {"status": "verified", "user_id": "xhs-1", "nickname": "小红书测试号", "logged_in": True})
        self.publisher = Mock()
        self.publisher.binding.return_value = {"platform": "douyin", "account_id": "dy-1", "account": "抖音测试号", "client_id": "c", "tab_id": 1}
        self.service = DistributionService(server, self.publisher)
        self.plans = DailyPlans(server, self.service)
        self.materials = self.root / "materials" / "客户甲"
        self.materials.mkdir(parents=True)

    def images(self, count):
        paths = []
        for index in range(count):
            path = sample_image(self.materials / f"{index + 1:02d}.jpg", index)
            os.utime(path, (time.time() - 120, time.time() - 120))
            paths.append(path)
        self.before = {p.name: sha(p) for p in paths}
        return [str(p) for p in paths]

    def xhs(self, images):
        return {"media_type": "image", "payload": {"profile_dir": "Default", "images": list(images), "title": "测试标题", "content": "测试正文",
                                                   "tags": [], "visibility": "公开可见", "material_mode": "mixed"}}

    @staticmethod
    def platform(platform, images):
        return {"platform": platform, "media_type": "image", "title": "测试标题", "content": "测试正文", "files": list(images), "tags": [],
                "declaration": "无需添加自主声明" if platform == "douyin" else "无需标注", "visibility": "public"}

    def create(self, request_id, targets, **extra):
        return self.service.create({"request_id": request_id, "targets": targets, "paused": True, **extra})["batches"][0]

    def step(self, batch, platform):
        return next(s for s in self.service.snapshot(batch_id=batch["id"])["batches"][0]["steps"] if s["platform"] == platform)

    def files(self, step):
        payload = step["payload"]
        return list(payload["payload"]["images"]) if step["platform"] == "xhs" else list(payload["files"])

    def test_xhs_not_selected_still_renders_watermark_logo_and_collage(self):
        images = self.images(4)
        draft = self.xhs(images)["payload"]
        batch = self.create("xhs-not-selected", {"douyin": self.platform("douyin", images), "channels": self.platform("channels", images)},
                           sync_from="xhs", source_payload=draft)
        record = self.service.snapshot(batch_id=batch["id"])["batches"][0]["render"]
        self.assertEqual(record["mode"], "render")
        self.assertTrue(record["collage"])
        for platform in ("douyin", "channels"):
            files = self.files(self.step(batch, platform))
            self.assertEqual(len(files), 5)  # 拼图在最前，后面是 4 张原顺序单图
            self.assertEqual(digests(files), [o["sha256"] for o in record["outputs"]])
            self.assertEqual(Path(files[0]).name, "post-00-collage.jpg")
        self.assertEqual({p.name: sha(p) for p in self.materials.iterdir()}, self.before)

    def test_three_platforms_share_one_rendered_set(self):
        images = self.images(5)
        batch = self.create("three", {"xhs": self.xhs(images), "douyin": self.platform("douyin", images), "channels": self.platform("channels", images)},
                           sync_from="xhs", source_payload=self.xhs(images)["payload"])
        item = self.service.snapshot(batch_id=batch["id"])["batches"][0]
        lists = {p: self.files(self.step(batch, p)) for p in ("xhs", "douyin", "channels")}
        self.assertEqual(lists["xhs"], lists["douyin"])
        self.assertEqual(lists["douyin"], lists["channels"])
        self.assertEqual(len(lists["xhs"]), 6)
        record = item["render"]
        self.assertEqual(digests(lists["xhs"]), [o["sha256"] for o in record["outputs"]])
        self.assertEqual(record["digest"], hashlib.sha256("|".join(o["sha256"] for o in record["outputs"]).encode()).hexdigest()[:16])
        self.assertEqual([o["sha256"] for o in record["originals"]], [self.before[f"{i + 1:02d}.jpg"] for i in range(5)])
        server.verify_frozen_images(self.step(batch, "xhs")["payload"]["payload"])
        self.assertEqual({p.name: sha(p) for p in self.materials.iterdir()}, self.before)

    def test_original_digest_dedupes_across_batches_per_platform(self):
        images = self.images(4)
        first = self.create("first", {"douyin": self.platform("douyin", images)})
        with self.assertRaisesRegex(ValueError, "抖音 已使用或已预留这份素材"):
            self.create("again", {"douyin": self.platform("douyin", images)})
        other = self.create("other-platform", {"channels": self.platform("channels", images)})  # 按平台分别占用
        self.assertEqual(other["state"], "paused")
        shuffled = [images[i] for i in (1, 0, 2, 3)]
        with self.assertRaisesRegex(ValueError, "已使用或已预留"):
            self.create("reordered", {"douyin": self.platform("douyin", shuffled)})
        self.assertEqual(len(self.service.snapshot("Default")["batches"]), 2)
        self.service.cancel(first["id"])
        self.assertEqual(self.create("after-cancel", {"douyin": self.platform("douyin", images)})["state"], "paused")

    def test_plan_without_xhs_reads_saved_params_and_honors_snapshot(self):
        self.images(4)
        config = {"root_path": str(self.materials.parent), "targets": ["douyin", "channels"], "copy_mode": "fixed",
                  "fixed_title": "27届艺考生 × {客户名}", "fixed_content": "一路顺风", "max_images": 9}
        self.plans.save("Default", config)
        batch = self.plans.build("Default")["batches"][0]
        record = self.service.snapshot(batch_id=batch["id"])["batches"][0]["render"]
        self.assertEqual(record["mode"], "render")
        self.assertTrue(record["collage"])
        self.assertEqual(record["params"]["watermark_text"], "摄影师示例")
        self.assertEqual((record["params"]["watermark_opacity"], record["params"]["watermark_scale"]), (5, 60))
        self.assertEqual(record["params"]["logo_position"], "89%,50%")
        self.assertEqual(len(self.files(self.step(batch, "douyin"))), 5)
        self.service.cancel(batch["id"])
        # 计划里重新选择过的图片参数优先于账号保存的参数。
        self.plans.save("Default", {**config, "xhs_settings": {"fx_params": {"collage_threshold": 0, "watermark_text": "计划里的文字"}}})
        second = self.plans.build("Default")["batches"][0]
        record = self.service.snapshot(batch_id=second["id"])["batches"][0]["render"]
        self.assertFalse(record["collage"])
        self.assertEqual(record["params"]["watermark_text"], "计划里的文字")
        self.assertEqual(len(self.files(self.step(second, "channels"))), 4)

    def test_plan_with_xhs_renders_once_for_every_platform(self):
        self.images(4)
        config = {"root_path": str(self.materials.parent), "targets": ["xhs", "douyin", "channels"], "copy_mode": "fixed",
                  "fixed_title": "27届艺考生 × {客户名}", "fixed_content": "一路顺风"}
        self.plans.save("Default", config)
        batch = self.plans.build("Default")["batches"][0]
        record = self.service.snapshot(batch_id=batch["id"])["batches"][0]["render"]
        self.assertTrue(record["collage"])
        for platform in ("xhs", "douyin", "channels"):
            self.assertEqual(digests(self.files(self.step(batch, platform))), [o["sha256"] for o in record["outputs"]])

    def test_missing_logo_blocks_submission_and_creates_nothing(self):
        images = self.images(3)
        self.logo.unlink()
        with self.assertRaisesRegex(ValueError, "LOGO 文件不存在.*已阻止提交"):
            self.create("no-logo", {"xhs": self.xhs(images), "douyin": self.platform("douyin", images)}, sync_from="xhs")
        self.assertEqual(self.service.snapshot("Default")["batches"], [])
        self.assertEqual(sorted(p.name for p in (self.root / "data" / "distribution").iterdir()), [])  # 临时目录已回收
        self.assertEqual({p.name: sha(p) for p in self.materials.iterdir()}, self.before)
        with server.db_connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM media_claims").fetchone()[0], 0)

    def test_over_common_limit_is_reported_when_creating(self):
        images = self.images(18)
        with self.assertRaisesRegex(ValueError, "加上拼图共 19 张，超过所选平台每条 18 张的上限"):
            self.create("too-many", {"xhs": self.xhs(images), "douyin": self.platform("douyin", images)}, sync_from="xhs")
        self.assertEqual(self.service.snapshot("Default")["batches"], [])
        self.assertEqual({p.name: sha(p) for p in self.materials.iterdir()}, self.before)
        with self.assertRaisesRegex(ValueError, "图片或顺序不一致"):
            self.create("mixed", {"douyin": self.platform("douyin", images[:2]), "channels": self.platform("channels", images[1:3])})

    def assert_nothing_created(self):
        """被拦截的制作不留痕迹：没有批次、步骤、加工记录、素材占用，临时目录也已回收。"""
        self.assertEqual(self.service.snapshot("Default")["batches"], [])
        self.assertEqual([p.name for p in (self.root / "data" / "distribution").iterdir()], [])
        with server.db_connection() as db:
            for table in ("distribution_batches", "distribution_steps", "distribution_renders", "media_claims", "distribution_materials"):
                self.assertEqual(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0], 0, table)

    def test_logo_enabled_without_a_file_blocks_even_when_watermark_is_off(self):
        images = self.images(4)
        server.db_set_setting("watermark_enabled", False)
        for empty in ("", str(self.root / "不存在的图片.png"), str(self.root / "logo.png") + ".bak"):
            server.db_set_setting("logo_path", empty)
            with self.assertRaisesRegex(ValueError, "LOGO.*已阻止提交"):
                self.create("logo-missing", {"channels": self.platform("channels", images)}, sync_from="xhs", source_payload=self.xhs(images)["payload"])
            self.assert_nothing_created()
        self.assertEqual({p.name: sha(p) for p in self.materials.iterdir()}, self.before)

    def test_collage_threshold_is_stored_per_account(self):
        server.db_set_setting("collage_threshold", 6)
        server.db_set_setting("active_chrome_profile", "Profile 7")
        server.db_set_setting("collage_threshold", 0)
        server.db_set_setting("logo_path", str(self.logo))
        server.db_set_setting("active_chrome_profile", "Default")
        self.assertEqual(server.get_fx_params(profile_dir="Default")["collage_threshold"], 6)
        self.assertEqual(server.get_fx_params(profile_dir="Profile 7")["collage_threshold"], 0)
        with server.db_connection() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM settings WHERE key='collage_threshold'").fetchone())  # 没有存成全局值
        images = self.images(4)
        batch = self.create("profile7", {"douyin": self.platform("douyin", images)}, profile_dir="Profile 7")
        record = self.service.snapshot("Profile 7")["batches"][0]["render"]
        self.assertFalse(record["collage"])  # Profile 7 保存的是 0：不拼图
        self.assertEqual(len(self.files(self.step(batch, "douyin"))), 4)
        self.assertEqual(record["params"]["collage_threshold"], 0)
        self.assertEqual(len(self.service.snapshot("Default")["batches"]), 0)  # 不记到 Default 名下

    def test_request_level_fx_params_win_with_or_without_xhs(self):
        images = self.images(4)
        top = {"collage_threshold": 0, "watermark_text": "顶层的文字"}
        targets = {"xhs": self.xhs(images), "douyin": self.platform("douyin", images), "channels": self.platform("channels", images)}
        three = self.create("top-three", targets, sync_from="xhs", fx_params=top)
        record = self.service.snapshot(batch_id=three["id"])["batches"][0]["render"]
        self.assertFalse(record["collage"])
        self.assertEqual(record["params"]["watermark_text"], "顶层的文字")
        self.service.cancel(three["id"])
        one = self.create("top-one", {"douyin": self.platform("douyin", images)}, sync_from="xhs", source_payload=self.xhs(images)["payload"], fx_params=top)
        record = self.service.snapshot(batch_id=one["id"])["batches"][0]["render"]
        self.assertFalse(record["collage"])
        self.assertEqual(record["params"]["watermark_text"], "顶层的文字")
        self.service.cancel(one["id"])
        # 草稿里自己带的参数同样生效；顶层和草稿都有时，以顶层为准。
        draft = self.xhs(images)["payload"] | {"fx_params": {"collage_threshold": 0, "watermark_text": "草稿里的文字"}}
        two = self.create("draft", {"xhs": {"media_type": "image", "payload": draft}, "douyin": self.platform("douyin", images)}, sync_from="xhs", fx_params={"watermark_text": "顶层的文字"})
        record = self.service.snapshot(batch_id=two["id"])["batches"][0]["render"]
        self.assertFalse(record["collage"])
        self.assertEqual(record["params"]["watermark_text"], "顶层的文字")
        self.service.cancel(two["id"])
        plain = self.create("saved", {"douyin": self.platform("douyin", images)})
        record = self.service.snapshot(batch_id=plain["id"])["batches"][0]["render"]
        self.assertTrue(record["collage"])  # 没有任何覆盖时读取账号保存的参数
        self.assertEqual(record["params"]["watermark_text"], "摄影师示例")

    def test_platforms_with_different_pictures_or_order_cannot_create_a_batch(self):
        images = self.images(5)
        targets = {"xhs": self.xhs(images[:4]), "channels": self.platform("channels", images[:4]), "douyin": self.platform("douyin", images[1:5])}
        for extra in ({}, {"sync_from": "xhs"}):
            with self.assertRaisesRegex(ValueError, "抖音与小红书选择的图片或顺序不一致"):
                self.create("mixed", targets, **extra)
            self.assert_nothing_created()  # 实际成品和素材占用不会脱节
        swapped = {"xhs": self.xhs(images[:4]), "douyin": self.platform("douyin", [images[1], images[0], images[2], images[3]])}
        with self.assertRaisesRegex(ValueError, "顺序不一致"):
            self.create("swapped", swapped, sync_from="xhs")
        self.assert_nothing_created()

    def test_original_rewritten_during_creation_is_rejected(self):
        images = self.images(3)
        real = imagefx.shutil.copy2
        seen = []

        def copy_after_rewrite(src, dst, *args, **kwargs):
            if not seen:
                seen.append(1)
                sample_image(Path(images[0]), 9)  # 外部程序在算完摘要之后、复制之前改写了第 1 张
            return real(src, dst, *args, **kwargs)

        with patch.object(imagefx.shutil, "copy2", side_effect=copy_after_rewrite):
            with self.assertRaisesRegex(ValueError, "制作过程中素材发生变化"):
                self.create("rewritten", {"douyin": self.platform("douyin", images)})
        self.assertTrue(seen)
        self.assert_nothing_created()

    def test_copy_mode_keeps_the_real_format_and_verifies_every_digest(self):
        pngs = []
        for index in range(4):  # 内容真正是 PNG 的样图
            path = self.materials / f"{index + 1:02d}.png"
            Image.open(sample_image(self.root / f"tmp-{index}.jpg", index)).save(path, "PNG")
            os.utime(path, (time.time() - 120, time.time() - 120))
            pngs.append(str(path))
        before = {p: sha(p) for p in pngs}
        server.db_set_setting("logo_enabled", False)
        server.db_set_setting("watermark_enabled", False)
        batch = self.create("png", {"douyin": self.platform("douyin", pngs)})
        files = self.files(self.step(batch, "douyin"))
        for path in files:  # 扩展名和实际格式一致，不再把 PNG 改名叫 .jpg
            self.assertTrue(path.endswith(".png"), path)
            with Image.open(path) as picture:
                self.assertEqual(picture.format, "PNG")
        self.assertEqual(digests(files), list(before.values()))
        record = self.service.snapshot(batch_id=batch["id"])["batches"][0]["render"]
        self.assertEqual(record["mode"], "copy")
        shutil.copy2(files[3], files[0])  # 把第 1 张换成第 4 张
        self.service.set_step(batch["id"], "douyin", "failed")
        self.service.set_batch(batch["id"], "attention")
        with self.assertRaisesRegex(ValueError, "与加工记录不一致"):
            self.service.resume(batch["id"], remaining_only=True, platforms=["douyin"])
        self.publisher.prepare.assert_not_called()
        self.publisher.submit.assert_not_called()
        self.service.set_batch(batch["id"], "queued")
        self.service.execute(batch["id"])
        self.assertEqual(self.step(batch, "douyin")["state"], "failed")
        self.publisher.prepare.assert_not_called()
        self.assertEqual({p: sha(p) for p in pngs}, before)

    def test_douyin_only_uses_the_douyin_picture_limit(self):
        for count, outputs in ((18, 19), (19, 20), (34, 35)):
            batch = self.create(f"dy-{count}", {"douyin": self.platform("douyin", self.images(count))})
            self.assertEqual(len(self.files(self.step(batch, "douyin"))), outputs)
            self.service.cancel(batch["id"])
        batches = len(self.service.snapshot("Default")["batches"])
        staged = sorted(p.name for p in (self.root / "data" / "distribution").iterdir())
        with self.assertRaisesRegex(ValueError, "本组 35 张原图加上拼图共 36 张，超过所选平台每条 35 张的上限"):
            self.create("dy-35", {"douyin": self.platform("douyin", self.images(35))})
        self.assertEqual(len(self.service.snapshot("Default")["batches"]), batches)  # 超限的这一组没有生成任务
        self.assertEqual(sorted(p.name for p in (self.root / "data" / "distribution").iterdir()), staged)
        with server.db_connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM media_claims").fetchone()[0], 0)  # 也没有占用素材
        # 小红书普通单发的规则保持原样。
        with self.assertRaisesRegex(server.PublishError, "小红书图文最多发布 18 张图片"):
            server.freeze_payload({"profile_dir": "Default", "images": self.images(19)})

    def test_video_is_copied_untouched_and_never_rendered(self):
        video = self.materials / "成片.mp4"
        video.write_bytes(b"finished video bytes that must stay identical" * 1000)
        os.utime(video, (time.time() - 120, time.time() - 120))
        cover = self.materials / "封面.jpg"
        sample_image(cover, 0, (600, 800))
        os.utime(cover, (time.time() - 120, time.time() - 120))
        xhs = {"media_type": "video", "payload": {"profile_dir": "Default", "video_path": str(video), "cover": str(cover), "images": [],
                                                  "title": "视频标题", "content": "视频正文", "tags": [], "visibility": "公开可见"}}
        douyin = {"platform": "douyin", "media_type": "video", "title": "视频标题", "content": "视频正文", "files": [str(video)], "cover": str(cover),
                  "tags": [], "declaration": "无需添加自主声明", "visibility": "public"}
        batch = self.create("video", {"xhs": xhs, "douyin": douyin}, sync_from="xhs")
        item = self.service.snapshot(batch_id=batch["id"])["batches"][0]
        self.assertNotIn("render", item)
        for platform in ("xhs", "douyin"):
            payload = self.step(batch, platform)["payload"]
            staged = payload["payload"]["video_path"] if platform == "xhs" else payload["files"][0]
            self.assertEqual(Path(staged).read_bytes(), video.read_bytes())  # 成片视频原样复制，一个字节都不改
        self.assertEqual(sha(self.step(batch, "douyin")["payload"]["cover"]), sha(cover))
        with server.db_connection() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM distribution_renders").fetchone()[0], 0)
        self.service.resume(batch["id"])  # 视频任务继续或补发不受图片核对影响
        self.publisher.prepare.return_value = {"verified": True, "receipt": "v"}
        self.publisher.submit.return_value = {"status": "submitted", "message": "ok"}
        with patch.object(platform_xhs, "prepare", return_value={"verified": True, "receipt": "x"}), patch.object(platform_xhs, "submit", return_value={"status": "submitted", "message": "ok"}):
            self.service.execute(batch["id"])
        self.assertEqual([s["state"] for s in self.service.snapshot(batch_id=batch["id"])["batches"][0]["steps"]], ["submitted", "submitted"])

    def test_resending_one_platform_reuses_the_same_rendered_outputs(self):
        images = self.images(4)
        batch = self.create("resend", {"xhs": self.xhs(images), "douyin": self.platform("douyin", images), "channels": self.platform("channels", images)},
                           sync_from="xhs", source_payload=self.xhs(images)["payload"])
        before = {p: digests(self.files(self.step(batch, p))) for p in ("xhs", "douyin", "channels")}
        self.publisher.submit.side_effect = lambda request: {"status": "failed", "message": "抖音要求本人安全验证（扫码）"} if request["receipt"] == "dy" else {"status": "submitted", "message": "ok"}
        self.publisher.prepare.side_effect = lambda payload: {"verified": True, "receipt": "dy"} if payload["platform"] == "douyin" else {"verified": True, "receipt": "ch"}
        with patch.object(platform_xhs, "prepare", return_value={"verified": True, "receipt": "x"}), \
             patch.object(platform_xhs, "submit", return_value={"status": "submitted", "message": "ok"}):
            self.service.set_batch(batch["id"], "queued")
            self.service.execute(batch["id"])
        states = {s["platform"]: s["state"] for s in self.service.snapshot(batch_id=batch["id"])["batches"][0]["steps"]}
        self.assertEqual(states, {"xhs": "submitted", "douyin": "failed", "channels": "submitted"})
        publish_guard.release(server, "Default", "douyin", True)
        self.publisher.prepare.side_effect = None
        self.publisher.prepare.return_value = {"verified": True, "receipt": "dy"}
        self.service.resume(batch["id"], remaining_only=True, platforms=["douyin"])
        step = self.step(batch, "douyin")
        self.assertEqual(step["state"], "queued")
        self.assertEqual(digests(self.files(step)), before["douyin"])  # 同一份成品、同一个顺序
        self.publisher.submit.side_effect = None
        self.publisher.submit.return_value = {"status": "submitted", "message": "ok"}
        self.service.execute(batch["id"])
        sent = self.publisher.prepare.call_args.args[0]["files"]
        self.assertEqual(digests(sent), before["douyin"])
        self.assertEqual(self.step(batch, "douyin")["state"], "submitted")

    def test_tampered_output_blocks_resend_and_upload(self):
        images = self.images(3)
        batch = self.create("tamper", {"douyin": self.platform("douyin", images), "channels": self.platform("channels", images)},
                           sync_from="xhs", source_payload=self.xhs(images)["payload"])
        target = Path(self.files(self.step(batch, "douyin"))[-1])
        target.write_bytes(Path(images[0]).read_bytes())  # 被换回未加工的原图
        self.service.set_step(batch["id"], "douyin", "failed")
        self.service.set_batch(batch["id"], "attention")
        with self.assertRaisesRegex(ValueError, "抖音待上传图片与加工记录不一致.*不会改用原图"):
            self.service.resume(batch["id"], remaining_only=True, platforms=["douyin"])
        self.publisher.prepare.assert_not_called()
        self.service.set_batch(batch["id"], "queued")
        self.service.execute(batch["id"])
        states = {s["platform"]: s["state"] for s in self.service.snapshot(batch_id=batch["id"])["batches"][0]["steps"]}
        self.assertEqual(states, {"douyin": "failed", "channels": "failed"})  # 成品三端共用，改了一张，各端都不再上传
        self.assertIn("与加工记录不一致", self.step(batch, "douyin")["message"])
        self.publisher.prepare.assert_not_called()

    def test_legacy_batch_without_render_record_cannot_resend_raw_images(self):
        images = self.images(2)
        batch = self.create("legacy", {"douyin": self.platform("douyin", images)})
        with server.db_connection() as db:
            db.execute("DELETE FROM distribution_renders WHERE batch_id=?", (batch["id"],))
        self.service.set_step(batch["id"], "douyin", "failed")
        self.service.set_batch(batch["id"], "attention")
        with self.assertRaisesRegex(ValueError, "没有图片加工记录.*请取消后重新制作"):
            self.service.resume(batch["id"], remaining_only=True, platforms=["douyin"])
        self.service.set_batch(batch["id"], "queued")
        self.service.execute(batch["id"])
        self.assertEqual(self.step(batch, "douyin")["state"], "failed")
        self.publisher.prepare.assert_not_called()

    def test_deleted_output_is_reported_before_upload(self):
        images = self.images(2)
        batch = self.create("deleted", {"douyin": self.platform("douyin", images)})
        Path(self.files(self.step(batch, "douyin"))[0]).unlink()
        self.service.set_batch(batch["id"], "queued")
        self.service.execute(batch["id"])
        self.assertEqual(self.step(batch, "douyin")["state"], "failed")
        self.assertIn("与加工记录不一致", self.step(batch, "douyin")["message"])
        self.publisher.prepare.assert_not_called()


def write_acceptance(out_dir: Path) -> dict:
    """生成验收材料：2/3/4/5 张的真实前后对照、拼图预览和完整保留对照、可独立打开的样片、摘要表。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    logo = Image.new("RGB", (600, 240), (20, 20, 24))  # 600×240 横版、不带透明边，用来核对 Logo 宽度
    draw = ImageDraw.Draw(logo)
    draw.rounded_rectangle([8, 8, 592, 232], radius=48, fill=(20, 20, 24))
    draw.ellipse([36, 52, 156, 188], fill=(236, 190, 92))
    draw.text((190, 48), "TT", font=_big_font(120), fill=(255, 255, 255))
    logo.save(out_dir / "临时Logo.png")
    fx = {**imagefx.DEFAULT_PARAMS, **FIXED_TEST_CONFIG, "logo_path": str(out_dir / "临时Logo.png")}
    work = out_dir / "工作副本"
    if work.exists():
        shutil.rmtree(work)
    source = work / "原图"
    source.mkdir(parents=True)
    ratios = [(3, 4), (2, 3), (9, 16), (4, 5), (3, 4)]  # 比例各不相同的竖版人像样图
    summary = {"固定测试配置": {**FIXED_TEST_CONFIG, "logo_path": "临时Logo.png（600×240 横版、不带透明边，仅用于测试）",
                             "Logo 宽度算法": "成品画面宽度 × 18%", "拼图格子": "整张图完整放进格子，不裁切"},
               "各组": {}}
    for count in (2, 3, 4, 5):
        images = [portrait_image(source / f"{index + 1:02d}.jpg", index, *ratios[index]) for index in range(count)]
        folder = out_dir / f"{count}张"
        if folder.exists():
            shutil.rmtree(folder)
        folder.mkdir()
        result = imagefx.render_post([str(p) for p in images], fx, work / f"加工-{count}")
        record = result["manifest"]
        first = Image.open(result["files"][1 if record["collage"] else 0])
        pairs = [("原图 01（3:4 竖版）", Image.open(images[0])), ("加工后单图 01", first)]
        if record["collage"]:
            pairs.append(("2×2 拼图（插在最前）", Image.open(result["files"][0])))
        pairs.append((f"加工后单图 {count:02d}", Image.open(result["files"][-1])))
        labeled_strip(pairs, title=f"{count} 张原图：{'拼图 + ' if record['collage'] else ''}{count} 张单图，共 {len(result['files'])} 张成品").save(folder / "前后对照.jpg", "JPEG", quality=90)
        # Logo 所在的底部中间区域，按原始像素 1:1 截取；Logo 宽度 = 成品画面宽度 × 18%
        width, height = first.size
        box = (int(width * 0.25), int(height * 0.80), int(width * 0.75), height)
        labeled_strip([(f"原图 01（局部 1:1）", Image.open(images[0]).crop(box)), (f"加工后单图 01（局部 1:1，Logo 宽 {round(width * 0.18)} 像素 = 画面宽度的 18%）", first.crop(box))]).save(folder / "水印和Logo细节对照.jpg", "JPEG", quality=92)
        shutil.copy2(result["sources"][0], folder / "原图-01.jpg")
        for path, item in zip(result["files"], record["outputs"]):
            shutil.copy2(path, folder / f"样片-{item['name']}")
            if item["role"] == "collage":
                shutil.copy2(path, folder / "拼图预览.jpg")
                whole = imagefx._collage_canvas([Path(p) for p in result["sources"][:4]], 2, 2, imagefx.COLLAGE_GAP, imagefx.COLLAGE_BG, contain=False)
                labeled_strip([("现在的拼图：四张比例不同的竖版人像都完整放进格子，不裁头顶", Image.open(result["files"][0])),
                               ("对照：原来的居中裁剪方式（只作对照，没有使用）", whole)], title="托管拼图：完整保留 与 居中裁剪 的对照").save(folder / "拼图完整保留对照.jpg", "JPEG", quality=90)
        summary["各组"][f"{count}张"] = record
        for path in result["files"]:
            with Image.open(path) as check:
                check.verify()
    shutil.rmtree(work, ignore_errors=True)  # 中间文件不留在验收目录里
    (out_dir / "摘要.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), "utf-8")
    rows = []
    for count in (2, 3, 4, 5):
        outputs = summary["各组"][f"{count}张"]["outputs"]
        rows.append(f"<tr><td>{count}</td><td>{len(outputs)}</td><td>{'有' if summary['各组'][f'{count}张']['collage'] else '无'}</td>" +
                    "".join(f"<td><code>{o['sha256'][:16]}…</code></td>" for o in outputs) + "</tr>")
    html = ["<!doctype html><meta charset='utf-8'><title>03 水印和拼图验收样片（返修后）</title>",
            "<style>body{font-family:-apple-system,'PingFang SC',sans-serif;background:#18181c;color:#eee;margin:24px}"
            "h2{margin-top:36px}img{max-height:520px;max-width:100%;margin:6px;vertical-align:top;border-radius:6px}"
            "table{border-collapse:collapse}td,th{border:1px solid #444;padding:4px 10px;font-size:13px}code{color:#9fd}</style>",
            "<h1>03 水印和拼图 · 验收样片（返修后）</h1><p>脱敏编号的竖版人像样图（3:4、2:3、9:16、4:5 四种比例）+ 600×240 横版临时 Logo + 固定测试配置（摄影师示例 5%，密度 60；Logo 宽度为画面宽度的 18%，水平 50%、垂直 89%，不透明度 100%）。"
            "托管拼图把整张图完整放进格子，不裁头顶。三端共用同一份成品，所以小红书 / 抖音 / 视频号的输出摘要相同。</p>",
            "<table><tr><th>原图张数</th><th>成品张数</th><th>拼图</th>" + "".join(f"<th>第 {i} 张输出摘要</th>" for i in range(1, 7)) + "</tr>", *rows, "</table>"]
    for count in (2, 3, 4, 5):
        html.append(f"<h2>{count} 张：前后对照</h2><img src='{count}张/前后对照.jpg'><img src='{count}张/水印和Logo细节对照.jpg'>")
        if count >= 4:
            html.append(f"<h2>{count} 张：拼图完整保留对照</h2><img src='{count}张/拼图完整保留对照.jpg'>")
    (out_dir / "验收总览.html").write_text("\n".join(html), "utf-8")
    return summary


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--acceptance":
        written = write_acceptance(Path(sys.argv[2]))
        print("已写入验收目录：", sys.argv[2], "各组成品张数：", {k: len(v["outputs"]) for k, v in written["各组"].items()})
    else:
        unittest.main()
