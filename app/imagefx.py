"""图像叠加与拼图模块：logo/水印合成、实时预览、拼图。

依赖 Pillow；未安装时功能自动降级（发布链路跳过合成，用原图）。
"""
from __future__ import annotations

import io
import hashlib
import os
import re
import shutil
import json
import subprocess
from functools import lru_cache
from datetime import datetime
from pathlib import Path
from typing import Any

try:
    from PIL import Image, ImageOps

    HAS_PIL = True
except ImportError:  # pragma: no cover
    Image = ImageOps = None  # type: ignore
    HAS_PIL = False

APP_ROOT = Path(__file__).resolve().parents[1]
ASSETS_DIR = APP_ROOT / "data" / "assets"
BACKUP_DIR = APP_ROOT / "data" / "backup"
PREVIEW_MAX = 1600
THUMB_MAX = 420  # 缩略图网格用，避免浏览器解码整张原图
COLLAGE_MAX_SIDE = 1242  # 小红书 3:4 竖版宽度基准

# 九宫格位置
POSITIONS = {"tl", "tc", "tr", "ml", "center", "mr", "bl", "bc", "br"}

# 拼图布局：名称 -> (列, 行)
LAYOUTS = {
    "1x2": (1, 2),
    "2x1": (2, 1),
    "2x2": (2, 2),
    "3x3": (3, 3),
    "2x3": (2, 3),
    "3x2": (3, 2),
}

DEFAULT_PARAMS: dict[str, Any] = {
    "fx_enabled": True,
    "logo_enabled": False,
    "logo_path": "",
    "logo_position": "br",
    "logo_margin": 3,      # 相对短边百分比
    "logo_scale": 18,      # 相对短边百分比
    "logo_opacity": 100,
    "watermark_enabled": False,
    "watermark_text": "",
    "watermark_path": "",
    "watermark_position": "center",
    "watermark_opacity": 40,
    "watermark_scale": 60,
    "output_mode": "merge",  # merge | replace | suffix
    "collage_threshold": 4,  # 图文托管：原图达到这个张数就先做 2×2 拼图；0 表示关闭
}

# 图文托管的独立加工步骤：三个平台里最严的单张上限；同一组成品各平台共用，所以统一按它控制大小。
HOSTED_MAX_BYTES = 15 * 1024 * 1024
COLLAGE_TAKE = 4  # 2×2 拼图固定取排好序的前四张
COLLAGE_GAP, COLLAGE_BG = 8, "#ffffff"  # 与工作台拼图接口的默认值一致
SUPPORTED_SOURCES = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic", ".heif", ".bmp", ".tif", ".tiff"}
RENDER_PARAM_KEYS = (
    "watermark_text", "watermark_opacity", "watermark_scale",
    "logo_path", "logo_position", "logo_scale", "logo_opacity", "collage_threshold",
)


class RenderError(ValueError):
    """托管加工没有完成：直接阻止提交，绝不改用原图。"""


def collage_threshold(params: dict[str, Any]) -> int:
    """拼图阈值：0 或负数表示关闭；小于 4 的正值按 4 算（2×2 拼图需要四张）。"""
    try:
        value = int(float(params.get("collage_threshold", 4)))
    except (TypeError, ValueError):
        return COLLAGE_TAKE
    return 0 if value <= 0 else max(COLLAGE_TAKE, value)


def hosted_active(params: dict[str, Any]) -> bool:
    """托管是否需要加工：开了 Logo 或水印就要加工。开了 Logo 一律先核对文件（见 _require_logo），
    不能因为路径是空的就悄悄改成只复制原图。"""
    if not params.get("fx_enabled"):
        return False
    if params.get("logo_enabled"):
        return True
    return bool(params.get("watermark_enabled") and (str(params.get("watermark_text") or "").strip() or params.get("watermark_path")))


def sha256_file(path: str | Path) -> str:
    with open(path, "rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _require_logo(params: dict[str, Any]) -> None:
    """指定的 Logo 必须能读到：路径为空、文件不存在或打不开都阻止提交，不能悄悄不带 Logo。"""
    path = str(params.get("logo_path") or "").strip()
    hint = "请先在图片设置里选择已保存的 LOGO，再重新制作；已阻止提交，没有使用原图"
    if not path:
        raise RenderError("图片参数已开启 LOGO，但没有指定 LOGO 文件。" + hint)
    if not Path(path).is_file():
        raise RenderError("指定的 LOGO 文件不存在：" + path + "。" + hint)
    try:
        logo = _load_overlay(path)
    except Exception as exc:
        raise RenderError(f"指定的 LOGO 文件无法读取（{Path(path).name}）：{exc}。" + hint) from exc
    if logo is None:
        raise RenderError(f"指定的 LOGO 文件无法读取（{Path(path).name}）。" + hint)


def _require_watermark_image(params: dict[str, Any]) -> None:
    """用图片文件做水印时，文件同样必须能读到。"""
    path = str(params.get("watermark_path") or "").strip()
    if not (params.get("watermark_enabled") and path and not str(params.get("watermark_text") or "").strip()):
        return
    hint = "请重新选择图片水印文件后再制作；已阻止提交，没有使用原图"
    if not Path(path).is_file():
        raise RenderError("指定的图片水印文件不存在：" + path + "。" + hint)
    try:
        readable = _load_overlay(path) is not None
    except Exception as exc:
        raise RenderError(f"指定的图片水印文件无法读取（{Path(path).name}）：{exc}。" + hint) from exc
    if not readable:
        raise RenderError(f"指定的图片水印文件无法读取（{Path(path).name}）。" + hint)


def _convert_heic(src: Path, target: Path) -> None:
    """HEIC 副本转成 JPEG：先用 Pillow，打不开再用系统自带的 sips（都是本机处理，不联网）。"""
    try:
        with Image.open(src) as opened:
            ImageOps.exif_transpose(opened).convert("RGB").save(target, format="JPEG", quality=95)
        return
    except Exception:
        target.unlink(missing_ok=True)
    result = subprocess.run(
        ["sips", "-s", "format", "jpeg", "-Z", "2600", str(src), "--out", str(target)],
        text=True, capture_output=True, timeout=60,
    )
    if result.returncode != 0 or not target.is_file():
        raise RenderError(f"HEIC 图片转换失败：{src.name}")


def _jpeg_bytes(image: Image.Image, max_bytes: int = HOSTED_MAX_BYTES) -> bytes:
    """编码成 JPEG；超过上限时按档位缩小尺寸、降低质量，仍超过就报错而不是换回原图。"""
    frame = image
    for dim in (None, 2600, 2200, 1800, 1500, 1200):
        if dim and max(image.size) > dim:
            frame = ImageOps.contain(image, (dim, dim), Image.LANCZOS)
        for quality in (92, 88, 82):
            buffer = io.BytesIO()
            frame.save(buffer, format="JPEG", quality=quality)
            if buffer.tell() <= max_bytes:
                return buffer.getvalue()
    raise RenderError(f"图片压缩后仍超过 {max_bytes // (1024 * 1024)}MB 上限，已阻止提交")


def _collage_canvas(paths: list[Path], cols: int, rows: int, gap: int, bg: str, contain: bool = False) -> Image.Image:
    """固定网格拼图画布：3:4 竖版。contain=False 时每格居中裁剪填满（工作台手动拼图沿用）；
    contain=True 时整张图等比缩小后完整放进格子里，空出的地方用背景色补上，不裁掉任何部分。"""
    gap = int(_clamp(gap, 0, 40))
    cell_w = (COLLAGE_MAX_SIDE - gap * (cols - 1)) // cols
    cell_h = int(cell_w * 4 / 3)
    canvas = Image.new("RGB", (cell_w * cols + gap * (cols - 1), cell_h * rows + gap * (rows - 1)), bg or "#ffffff")
    for idx, p in enumerate(paths):
        with Image.open(p) as opened:
            picture = ImageOps.exif_transpose(opened).convert("RGB")
            cell = (ImageOps.contain(picture, (cell_w, cell_h), Image.LANCZOS) if contain
                    else ImageOps.fit(picture, (cell_w, cell_h), Image.LANCZOS))
        x, y = (idx % cols) * (cell_w + gap), (idx // cols) * (cell_h + gap)
        if contain:
            x, y = x + (cell_w - cell.width) // 2, y + (cell_h - cell.height) // 2
        canvas.paste(cell, (x, y))
    return canvas


def render_post(
    images: list[str],
    params: dict[str, Any],
    out_dir: Path,
    limit: int | None = None,
) -> dict[str, Any]:
    """图文托管的独立加工步骤：原图 →（2×2 拼图）→ 每张成品各叠一次水印和 Logo。

    只读取原图、只往 out_dir 写副本和成品，不改也不删原件。原图达到阈值时取排好序的前四张做拼图并插到最前，
    其后保留全部原顺序单图；拼图由原图拼成后再整体套印一次，所以不会和单图重复叠加。拼图格子完整放下整张图，
    不裁头。Logo 宽度按成品画面宽度的百分比计算。数量超过平台上限、指定的 Logo 缺失、任何一张处理失败都抛
    RenderError，由调用方阻止提交，不退回原图；核对失败时不生成任何文件。

    返回 files（成品路径）、sources（原图副本）、frozen（与 freeze_payload 同形的摘要清单）和 manifest（加工记录）。
    """
    sources = [Path(str(name)) for name in images or []]
    if not sources:
        raise RenderError("没有可加工的图片")
    bad = [p.name for p in sources if not p.is_file() or p.suffix.lower() not in SUPPORTED_SOURCES]
    if bad:
        raise RenderError("图片不存在或格式不支持：" + "、".join(bad))

    active = hosted_active(params)
    if active:
        if not HAS_PIL:
            raise RenderError("未安装 Pillow，无法给图片加水印和 LOGO；已阻止提交，没有使用原图")
        # 只要开了 Logo 就先核对文件，再决定怎么加工；这里失败时还没有生成任何副本。
        if params.get("logo_enabled"):
            _require_logo(params)
        _require_watermark_image(params)
    threshold = collage_threshold(params)
    collage = active and threshold > 0 and len(sources) >= threshold
    total = len(sources) + (1 if collage else 0)
    if limit is not None and total > int(limit):
        keep = int(limit) - (1 if collage else 0)
        extra = [p.name for p in sources[keep:]] if keep >= 0 else [p.name for p in sources]
        raise RenderError(
            f"本组 {len(sources)} 张原图" + (f"加上拼图共 {total} 张" if collage else f"共 {total} 张")
            + f"，超过所选平台每条 {int(limit)} 张的上限。超出的 {len(extra)} 张（{'、'.join(extra)}）会留在素材目录，"
            "不上传也不删除。请减少本组图片，或把拼图阈值改为 0 后再制作"
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    copies: list[Path] = []
    for index, src in enumerate(sources):
        suffix = src.suffix.lower()
        target = out_dir / f"source-{index:02d}{'.jpg' if suffix in ('.heic', '.heif') else suffix}"
        if suffix in (".heic", ".heif"):
            _convert_heic(src, target)
        else:
            shutil.copy2(src, target)
        copies.append(target)
    originals = [{"name": src.name, "sha256": sha256_file(copy)} for src, copy in zip(sources, copies)]

    outputs: list[dict[str, Any]] = []
    files: list[str] = []
    if not active:
        # 账号没有开水印和 Logo：原样复制，文件名和扩展名都保持原样（PNG 还是 .png）。
        for index, copy in enumerate(copies):
            outputs.append({"name": copy.name, "sha256": originals[index]["sha256"], "role": "single", "source": index})
            files.append(str(copy))
    else:
        frames: list[tuple[str, int | None, Image.Image]] = []
        if collage:
            canvas = _apply_overlays(_collage_canvas(copies[:COLLAGE_TAKE], 2, 2, COLLAGE_GAP, COLLAGE_BG, contain=True), params, logo_by_width=True)
            frames.append(("collage", None, canvas))
        frames += [("single", index, None) for index in range(len(copies))]
        for number, (role, source, ready) in enumerate(frames):
            name = f"post-{number:02d}{'-collage' if role == 'collage' else ''}.jpg"
            target = out_dir / name
            image = ready if ready is not None else compose_one(copies[source], params, logo_by_width=True)
            target.write_bytes(_jpeg_bytes(image))
            outputs.append({"name": name, "sha256": sha256_file(target), "role": role, "source": source})
            files.append(str(target))
    return {
        "files": files,
        "sources": [str(copy) for copy in copies],
        "frozen": [{"path": str(out_dir / item["name"]), "sha256": item["sha256"]} for item in outputs],
        "manifest": {
            "version": 2,
            "mode": "render" if active else "copy",
            "collage": collage,
            "limit": limit,
            "params": {key: params.get(key) for key in RENDER_PARAM_KEYS},
            "originals": originals,
            "outputs": outputs,
        },
    }


def render_video(source: Path, params: dict[str, Any], out_dir: Path, source_sha: str) -> dict[str, Any]:
    """只为明确选择了独立效果的托管成片生成一份共享 MP4。封面独立保留。"""
    if not hosted_active(params) or not HAS_PIL:
        raise RenderError("未设置有效水印或 Logo，或缺少图片组件，已阻止提交成片")
    if params.get("logo_enabled"):
        _require_logo(params)
    try:
        import imageio_ffmpeg
        ff = [imageio_ffmpeg.get_ffmpeg_exe(), "-nostdin", "-hide_banner", "-loglevel", "error", "-xerror"]
        # 读取一帧的显示尺寸，按 FFmpeg 实际应用的旋转方向计算 Logo 位置。
        first = subprocess.run(ff + ["-i", str(source), "-frames:v", "1", "-f", "image2pipe", "-vcodec", "png", "-"],
                               check=True, capture_output=True, timeout=45)
        with Image.open(io.BytesIO(first.stdout)) as frame:
            overlay = Image.new("RGBA", frame.size)
        _apply_overlays(overlay, params, logo_by_width=True)
        if not overlay.getbbox():
            raise RenderError("水印和 Logo 图层为空，请重新选择")
        out_dir.mkdir(parents=True, exist_ok=True)
        target = out_dir / "post.mp4"
        # 用相同的图层、编解码参数和线程数，预览与正式制作分别计算成品摘要。
        layer = io.BytesIO()
        overlay.save(layer, format="PNG")
        import tempfile
        with tempfile.TemporaryDirectory(dir=out_dir) as scratch:
            temp = Path(scratch) / "post.mp4"
            subprocess.run(ff + ["-i", str(source), "-f", "image2pipe", "-vcodec", "png", "-i", "pipe:0",
                                 "-filter_complex", "[0:v:0][1:v:0]overlay=0:0:repeatlast=1,pad=ceil(iw/2)*2:ceil(ih/2)*2[v]",
                                 "-map", "[v]", "-map", "0:a:0?", "-map_metadata", "-1", "-c:v", "libx264",
                                 "-threads:v", "3", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p",
                                 "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(temp)],
                           input=layer.getvalue(), capture_output=True, check=True, timeout=1800)
            if not temp.stat().st_size or sha256_file(source) != source_sha:
                raise RenderError("成片渲染期间原件变化或成品为空，已停止制作")
            temp.replace(target)
    except (ImportError, RuntimeError, OSError, subprocess.SubprocessError) as exc:
        detail = (exc.stderr or b"").decode(errors="replace")[-400:] if isinstance(exc, subprocess.CalledProcessError) else str(exc)
        raise RenderError("成片水印 / Logo 加工失败，已阻止提交，没有改用原片。" + detail) from exc
    sha = sha256_file(target)
    return {"version": 1, "mode": "video", "digest": sha, "collage": False,
            "params": {key: params.get(key) for key in RENDER_PARAM_KEYS},
            "originals": [{"name": source.name, "sha256": source_sha}],
            "outputs": [{"name": target.name, "sha256": sha, "role": "video", "source": 0}]}


def hosted_freeze(payload: dict[str, Any], out_dir: Path, fx: dict[str, Any] | None = None) -> dict[str, Any]:
    """把 payload 里的图片按给定参数加工，返回可直接并入草稿的字段（与 freeze_payload 的图片字段同形）。"""
    params = {**DEFAULT_PARAMS, **(fx or {})}
    params["output_mode"] = "merge"
    rendered = render_post(payload.get("images") or [], params, Path(out_dir) / "post", limit=payload.get("image_limit"))
    return {
        **payload,
        "images": rendered["files"],
        "source_images": rendered["sources"],
        "fx_params": params,
        "frozen_images": rendered["frozen"],
        "render": rendered["manifest"],
    }


def load_overlay_params(overrides: dict[str, Any] | None = None) -> dict[str, Any]:
    """合并 默认值 + db settings + 本次覆盖。db 读取由 server 注入（避免循环依赖）。"""
    params = dict(DEFAULT_PARAMS)
    if overrides:
        for key in DEFAULT_PARAMS:
            if key in overrides and overrides[key] is not None:
                params[key] = overrides[key]
    return params


def _clamp(value: float, low: int, high: int) -> float:
    return max(low, min(high, value))


def _load_overlay(path: str) -> Image.Image | None:
    if not path:
        return None
    p = Path(path)
    if not p.exists() or not p.is_file():
        return None
    with Image.open(p) as opened:
        opened.load()
        return opened.convert("RGBA") if opened.mode not in ("RGBA", "LA") else opened.copy()


def _paste_at(base: Image.Image, overlay: Image.Image, position: str, margin_px: int) -> None:
    """把 overlay（已缩放）贴到 base 上按九宫格位置。原地修改。"""
    bw, bh = base.size
    ow, oh = overlay.size
    # 自由坐标："垂直%,水平%"（中心点百分比），来自预览滑杆，保证所见即所得
    m = re.match(r"^\s*([\d.]+)\s*%\s*,\s*([\d.]+)\s*%\s*$", str(position))
    if m:
        fy = _clamp(float(m.group(1)), 0, 100) / 100
        fx = _clamp(float(m.group(2)), 0, 100) / 100
        x, y = int(bw * fx - ow / 2), int(bh * fy - oh / 2)
        base.paste(overlay, (x, y), overlay)
        return
    if position == "tl":
        x, y = margin_px, margin_px
    elif position == "tc":
        x, y = (bw - ow) // 2, margin_px
    elif position == "tr":
        x, y = bw - ow - margin_px, margin_px
    elif position == "ml":
        x, y = margin_px, (bh - oh) // 2
    elif position == "mr":
        x, y = bw - ow - margin_px, (bh - oh) // 2
    elif position == "bl":
        x, y = margin_px, bh - oh - margin_px
    elif position == "bc":
        x, y = (bw - ow) // 2, bh - oh - margin_px
    elif position == "br":
        x, y = bw - ow - margin_px, bh - oh - margin_px
    else:  # center
        x, y = (bw - ow) // 2, (bh - oh) // 2
    if base.mode == "RGBA":
        base.alpha_composite(overlay.convert("RGBA"), (x, y))
    else:
        base.paste(overlay, (x, y), overlay)


def _apply_watermark_alpha(overlay: Image.Image, opacity: int) -> Image.Image:
    """opacity 0-100，缩放 alpha 通道。"""
    if opacity >= 100:
        return overlay
    img = overlay.copy()
    alpha = img.getchannel("A").point(lambda a: int(a * _clamp(opacity, 0, 100) / 100))
    img.putalpha(alpha)
    return img


def _font(size: int):
    """水印字体：Hiragino Sans GB W3 优先（纤细精致），失败回退。"""
    for path, idx in (
        ("/System/Library/Fonts/Hiragino Sans GB.ttc", 0),
        ("/System/Library/Fonts/PingFang.ttc", 0),
    ):
        try:
            from PIL import ImageFont

            return ImageFont.truetype(path, max(8, int(size)), index=idx)
        except Exception:
            continue
    from PIL import ImageFont

    return ImageFont.load_default()


def _draw_dash_line(draw, p1, p2, dash, gap, width, fill):
    import math

    x1, y1 = p1
    x2, y2 = p2
    length = math.hypot(x2 - x1, y2 - y1)
    if length <= 0:
        return
    ux, uy = (x2 - x1) / length, (y2 - y1) / length
    d = 0.0
    while d < length:
        e = min(d + dash, length)
        draw.line([(x1 + ux * d, y1 + uy * d), (x1 + ux * e, y1 + uy * e)], fill=fill, width=width)
        d = e + gap


def draw_text_grid_watermark(base: Image.Image, text: str, scale_pct: float, opacity: int) -> None:
    """斜45度交叉网格虚线水印：交叉点放文字。原地修改。
    scale_pct：网格密度（相对短边百分比，与前端预览共用同一映射）。"""
    import math

    from PIL import ImageDraw

    if not text.strip():
        return
    w, h = base.size
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    short = min(w, h)
    cell = max(60.0, short * _clamp(float(scale_pct), 1, 300) / 100 * 0.22)
    font_size = max(10, int(cell * 0.13))
    font = _font(font_size)
    la = int(255 * _clamp(int(opacity), 0, 100) / 100 * 0.62)  # 线比字略淡
    ta = int(255 * _clamp(int(opacity), 0, 100) / 100)
    white = (255, 255, 255, la)
    total = w + h
    k = -total
    while k < total:
        _draw_dash_line(d, (k, 0), (k + h, h), dash=cell * 0.045, gap=cell * 0.032, width=1, fill=white)
        _draw_dash_line(d, (k, 0), (k - h, h), dash=cell * 0.045, gap=cell * 0.032, width=1, fill=white)
        k += cell
    bbox = d.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    # 预生成单条 45° 旋转文字贴图（左低右高，与 / 方向网格线平齐）
    text_img = Image.new("RGBA", (tw + 8, th + 8), (0, 0, 0, 0))
    ImageDraw.Draw(text_img).text((4 - bbox[0], 4 - bbox[1]), text, font=font, fill=(255, 255, 255, ta))
    text_img = text_img.rotate(45, expand=True, resample=Image.BICUBIC)
    rw, rh = text_img.size
    diag = int(math.hypot(w, h))
    step = int(cell)
    for i in range(-diag // step - 2, diag // step + 3):
        for j in range(-diag // step - 2, diag // step + 3):
            u, v = i * cell, j * cell
            x = (u - v) / math.sqrt(2)
            y = (u + v) / math.sqrt(2)
            if -step <= x <= w + step and -step <= y <= h + step:
                # Source-over preserves white RGB; masked paste on transparent
                # black premultiplied the color and applied alpha a second time.
                layer.alpha_composite(text_img, (int(x - rw / 2), int(y - rh / 2)))
    if base.mode == "RGBA":
        base.alpha_composite(layer)
    else:
        base.paste(layer, (0, 0), layer)


def _apply_overlays(base: Image.Image, params: dict[str, Any], logo_by_width: bool = False) -> Image.Image:
    """在 base 上按参数叠加 logo 和水印（原地）。"""
    short_side = min(base.size)
    margin = int(short_side * _clamp(float(params.get("logo_margin", 3)), 0, 30) / 100)

    if params.get("logo_enabled") and params.get("logo_path"):
        logo = _load_overlay(params["logo_path"])
        if logo is not None:
            scale = _clamp(float(params.get("logo_scale", 18)), 1, 100) / 100
            if logo_by_width:
                # 托管：Logo 宽度 = 画面宽度 × 比例，横版 Logo 不会被短边算法放大。
                ratio = max(1, round(base.width * scale)) / logo.width
            else:
                target = max(8, int(short_side * scale))
                ratio = target / min(logo.size)
            logo = logo.resize((max(1, int(logo.width * ratio)), max(1, int(logo.height * ratio))), Image.LANCZOS)
            logo = _apply_watermark_alpha(logo, float(params.get("logo_opacity", 100)))
            _paste_at(base, logo, str(params.get("logo_position", "br")), margin)

    # 文字网格水印优先：有文字就用软件自动生成，忽略上传的 PNG
    if params.get("watermark_enabled") and str(params.get("watermark_text", "")).strip():
        draw_text_grid_watermark(
            base,
            str(params.get("watermark_text")),
            float(params.get("watermark_scale", 120)),
            int(_clamp(float(params.get("watermark_opacity", 40)), 0, 100)),
        )
    elif params.get("watermark_enabled") and params.get("watermark_path"):
        wm = _load_overlay(params["watermark_path"])
        if wm is not None:
            target = int(short_side * _clamp(float(params.get("watermark_scale", 60)), 1, 200) / 100)
            ratio = target / min(wm.size)
            wm = wm.resize((max(1, int(wm.width * ratio)), max(1, int(wm.height * ratio))), Image.LANCZOS)
            wm = _apply_watermark_alpha(wm, int(_clamp(float(params.get("watermark_opacity", 40)), 0, 100)))
            _paste_at(base, wm, str(params.get("watermark_position", "center")), margin)
    return base


def has_overlays(params: dict[str, Any]) -> bool:
    has_wm = (str(params.get("watermark_text", "")).strip() or params.get("watermark_path")) if params.get("watermark_enabled") else False
    return bool(
        params.get("fx_enabled")
        and ((params.get("logo_enabled") and params.get("logo_path")) or has_wm)
    )


def compose_one(src: Path, params: dict[str, Any], max_dim: int | None = None, logo_by_width: bool = False) -> Image.Image:
    """打开原图 → 叠 logo → 叠水印。返回 PIL Image（不落盘）。"""
    base = ImageOps.exif_transpose(Image.open(src))
    if base.mode != "RGB":
        base = base.convert("RGB")
    if has_overlays(params):
        base = _apply_overlays(base, params, logo_by_width)
    # Render at source resolution for both preview and upload, then scale.
    if max_dim:
        base = ImageOps.contain(base, (max_dim, max_dim))
    return base


def render_thumb(src: str | Path, max_dim: int = THUMB_MAX) -> bytes | None:
    """生成网格缩略图（最长边 max_dim），按源文件修改时间缓存。"""
    if not HAS_PIL:
        return None
    path = Path(src)
    stat = path.stat()
    return _cached_thumb(str(path), stat.st_mtime_ns, stat.st_size, max(120, min(640, int(max_dim))))


@lru_cache(maxsize=600)
def _cached_thumb(src: str, mtime_ns: int, size: int, max_dim: int) -> bytes:
    with Image.open(src) as image:
        img = ImageOps.exif_transpose(image)
        if img.mode != "RGB":
            img = img.convert("RGB")
        img.thumbnail((max_dim, max_dim), Image.LANCZOS)
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=80, optimize=True)
        return buf.getvalue()


def render_preview(src: str | Path, params: dict[str, Any]) -> bytes:
    """合成预览：最长边 PREVIEW_MAX，JPEG bytes。预览含水印透明度实际效果。"""
    paths = [Path(src)] + [Path(params[k]) for k in ("logo_path", "watermark_path") if params.get(k)]
    stamps = tuple((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in paths if p.is_file())
    return _cached_preview(str(src), json.dumps(params, sort_keys=True), stamps)


@lru_cache(maxsize=8)
def _cached_preview(src: str, encoded_params: str, stamps: tuple) -> bytes:
    params = json.loads(encoded_params)
    img = compose_one(Path(src), params, max_dim=PREVIEW_MAX)
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=88)
    return buf.getvalue()


def _output_target(src: Path, mode: str, prepared_dir: Path) -> tuple[Path, bool]:
    """返回 (输出路径, 是否覆盖原图)。"""
    if mode == "replace":
        return src, True
    if mode == "suffix":
        return src.with_name(f"{src.stem}-logo{src.suffix.lower() if src.suffix.lower() in ('.jpg', '.jpeg') else '.jpg'}"), False
    source_key = hashlib.sha256(str(src.resolve()).encode()).hexdigest()[:16]
    return prepared_dir / f"{src.stem}-{source_key}-logo.jpg", False


def apply_for_publish(
    images: list[str],
    params: dict[str, Any],
    prepared_dir: Path,
) -> tuple[list[str], list[str]]:
    """按 output_mode 合成，返回 (图片路径列表, 提示列表)。失败的单张回退原图。"""
    if not HAS_PIL:
        return images, ["未安装 Pillow，已跳过 logo/水印合成（pip install Pillow 后可用）"]
    if not params.get("fx_enabled"):
        return images, []
    has_overlay = has_overlays(params)
    if not has_overlay:
        return images, []

    mode = str(params.get("output_mode", "merge"))
    notes: list[str] = []
    out_paths: list[str] = []
    backup_subdir: Path | None = None

    if mode == "replace":
        backup_subdir = BACKUP_DIR / datetime.now().strftime("%Y%m%d-%H%M%S")
        backup_subdir.mkdir(parents=True, exist_ok=True)
        notes.append(f"replace 模式：原图已备份到 {backup_subdir}")

    prepared_dir.mkdir(parents=True, exist_ok=True)
    for raw in images:
        src = Path(raw)
        if not src.exists() or not src.is_file():
            out_paths.append(raw)
            continue
        try:
            target, overwrite = _output_target(src, mode, prepared_dir)
            if overwrite and backup_subdir is not None:
                shutil.copy2(src, backup_subdir / src.name)
            composed = compose_one(src, params)
            tmp = target.with_name(f".{target.stem}-{os.getpid()}.tmp.jpg")
            composed.save(tmp, format="JPEG", quality=92)
            if overwrite:
                os.replace(tmp, target)
            else:
                if tmp.exists():
                    tmp.rename(target)
                elif not target.exists():
                    composed.save(target, format="JPEG", quality=92)
            out_paths.append(str(target))
        except Exception as exc:  # 单张失败不阻塞发布
            out_paths.append(raw)
            notes.append(f"{src.name} 合成失败已用原图：{exc}")
    return out_paths, notes


def make_collage(
    images: list[str],
    layout: str,
    gap: int,
    bg: str,
    out_path: Path,
    params: dict[str, Any] | None = None,
) -> Path:
    """固定网格拼图，3:4 竖版，居中裁剪填满单元格，最后叠加 logo/水印。"""
    if not HAS_PIL:
        raise RuntimeError("未安装 Pillow，无法拼图（请在终端执行 pip install Pillow）")
    if layout not in LAYOUTS:
        raise ValueError(f"不支持的布局：{layout}，可选 {'/'.join(LAYOUTS)}")
    cols, rows = LAYOUTS[layout]
    paths = [Path(p) for p in images[: cols * rows]]
    if len(paths) < 2:
        raise ValueError("拼图至少需要 2 张图片")

    canvas = _collage_canvas(paths, cols, rows, gap, bg)

    if params and has_overlays(params):
        _apply_overlays(canvas, params)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, format="JPEG", quality=92)
    return out_path
