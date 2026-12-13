"""Read-only, shared discovery of client shoots and individual videos.

Folder labels describe photo sets. A video keeps its own identity in the
publisher's file ledger, even when it lives in an already labelled shoot.
"""
from __future__ import annotations

import os
import re
from collections import defaultdict
from datetime import date
from pathlib import Path

from publishing_policy import natural_key, natural_path_key


PLATFORMS = {"xhs": "XHS", "douyin": "DY", "channels": "SPH"}
_CODES = {code: platform for platform, code in PLATFORMS.items()}
_MARK = re.compile(
    r"-已发布(?P<day>(?:20)?\d{2}\.\d{1,2}\.\d{1,2})"
    r"(?P<codes>(?:-(?:XHS|DY|SPH))*)(?:-\d+)?$", re.IGNORECASE
)
_IMAGES = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".heic", ".heif", ".bmp", ".tif", ".tiff"}
_VIDEOS = {".mp4", ".mov", ".m4v", ".webm"}
_EXCLUDED = {
    "ai封面", "prepared", "自动发布产物", "已发布", "已使用", "archive", "__macosx",
    "trash", "captureone", "raw", "raws", "selects", "original", "originals", "backup",
    "cache", "proxies", "proxy", "预览", "缩略图", "废片", "废纸篓",
}
_UNFINISHED = re.compile(r"原片|原图|底片|待精修|未精修|待修|未修|待选|选片|备份|未调色|待调色|毛片|样片水印")
_AUXILIARY = re.compile(r"片头|片尾|混剪|[（(]\s*已发(?:布)?\s*[）)]")
_COVER = re.compile(r"(?:[\s._-]*(?:视频封面|封面|cover|poster|thumbnail))(?:[\s._-]*\d+)?$", re.I)
_OUTPUT = re.compile(r"精修|修图|简修|调色|导出|输出|成片|视频|花絮|多出的图|用所选项目新建|第[一二三]次")
_TECHNICAL = {"capture", "output", "export", "exports", "edited", "retouched", "video", "videos"}
_SHOOT_DATE = re.compile(
    r"(?<!\d)(?:(?:20)?\d{2}[年._/-])?(?:0?[1-9]|1[0-2])[月._/-](?:0?[1-9]|[12]\d|3[01])(?!\d)[日号]?"
    r"|(?<!\d)20\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])(?!\d)"
)


def parse_marker(name):
    """Return original name and published platforms, including old XHS-only labels."""
    match = _MARK.search(name)
    if not match:
        return name, set()
    codes = match["codes"].upper().split("-")[1:]
    return name[:match.start()], {_CODES[code] for code in codes} or {"xhs"}


def _platforms(targets):
    result = list(dict.fromkeys([targets] if isinstance(targets, str) else targets))
    if any(t not in PLATFORMS for t in result):
        raise ValueError("素材平台无效，请选择小红书、抖音或视频号")
    return result


def marked_name(name, platforms, day=None):
    """Produce one idempotent label, retaining the original day when adding a platform."""
    base, existing = parse_marker(name)
    pending = set(_platforms(platforms)) - existing
    if not pending:
        return name
    match = _MARK.search(name)
    if day is None and match:
        stamp = match["day"]
    else:
        day = day or date.today()
        stamp = f"{day.year % 100:02d}.{day.month}.{day.day}"
    codes = "-".join(code for p, code in PLATFORMS.items() if p in existing | pending)
    return f"{base}-已发布{stamp}-{codes}"


def _published(path):
    return {p for part in Path(path).parts for p in parse_marker(part)[1]}


def remaining_targets(path, targets, *, kind=None):
    targets = _platforms(targets)
    if kind is None:
        kind = "video" if Path(path).suffix.casefold() in _VIDEOS else "image"
    done = set() if kind == "video" else _published(path)
    return [t for t in targets if t not in done]


def _exclude(name):
    base = parse_marker(name)[0].casefold()
    return (base.startswith(".") or base in _EXCLUDED or _UNFINISHED.search(base)
            or _AUXILIARY.search(base)
            or ("已发布" in base and not _MARK.search(name)))


def _technical(base):
    return (base in _TECHNICAL or _OUTPUT.match(base)
            or re.fullmatch(r"\d+星", base) or "花絮" in base)


def _unit(root, folder):
    # Keep numeric dates/customers as real directories. Only move past a
    # production subdirectory or a duplicated name such as 张三/Output/张三.
    while folder != root:
        name = parse_marker(folder.name)[0].casefold()
        parent = folder.parent
        if not _technical(name):
            while parent != root and _technical(parse_marker(parent.name)[0].casefold()):
                parent = parent.parent
            owner = parse_marker(parent.name)[0].casefold()
            repeated = parent != folder.parent and owner == name
            # 张三/Output/张三精修 belongs to 张三, but two siblings named
            # 张三精修 and 李四精修 must never be treated as one customer.
            labelled = name.startswith(owner) and _OUTPUT.match(name[len(owner):].lstrip("-_ "))
            if not (repeated or labelled):
                break
        folder = parent
    return folder


def _calendar(folder):
    year = month = ""
    after_year = False
    for part in folder.parts:
        name = parse_marker(part)[0]
        full = re.search(r"(?<!\d)(20\d\d)[年._-](0?[1-9]|1[0-2])(?!\d)", name)
        only_year = re.fullmatch(r"(20\d\d)年?", name)
        only_month = re.fullmatch(r"(0?[1-9]|1[0-2])(月?)", name)
        if full:
            year, month = full[1], full[2].zfill(2)
        elif only_year:
            year, month = only_year[1], ""
        elif only_month and (after_year or only_month[2]):
            month = only_month[1].zfill(2)
        elif not month:
            md = re.match(r"(0?[1-9]|1[0-2])[月.](?:0?[1-9]|[12]\d|3[01])(?!\d)", name)
            if md:
                month = md[1].zfill(2)
        after_year = bool(only_year)
    return year, month


def _image_priority(unit, folder):
    parts = [parse_marker(part)[0].casefold() for part in folder.relative_to(unit).parts]
    if any("精修" in part or part == "retouched" for part in parts):
        return 0
    if any(re.search("修图|简修|调色", part) or part == "edited" for part in parts):
        return 1
    if not parts:
        return 2
    return 3


def _media(folder, filenames):
    images, videos = [], []
    for name in sorted(filenames, key=natural_key):
        if name.startswith("."):
            continue
        path = folder / name
        ext, stem = path.suffix.casefold(), path.stem.casefold()
        if ext not in _IMAGES and ext not in _VIDEOS:
            continue
        if path.is_symlink() or not path.is_file():
            continue
        if stem.startswith(("四宫格_", "九宫格_", "collage-")) or stem.endswith(("-logo", "-xhs")):
            continue
        if _UNFINISHED.search(stem) or _AUXILIARY.search(stem):
            continue
        if ext in _IMAGES:
            images.append(path)
        elif ext in _VIDEOS:
            videos.append(path)
    return images, videos


def _split_covers(images, videos):
    """Associate unambiguous sidecars and keep them out of the photo queue."""
    stems = defaultdict(list)
    for path in videos:
        stems[path.stem.casefold()].append(path)
    covers = defaultdict(list)
    photos = []
    for image in images:
        stem = image.stem.casefold()
        clean = _COVER.sub("", stem)
        matches = stems.get(clean, []) if clean else videos
        if len(matches) == 1:
            covers[matches[0]].append(image)
        elif matches:
            continue
        elif stem == clean and "封面" not in stem and not stem.startswith(("cover-", "cover_", "poster-")):
            photos.append(image)
        elif len(videos) == 1 and videos[0].stem.startswith("成片"):
            # Some exports are named 客户精选-封面.jpg next to a generic 成片.mp4.
            covers[videos[0]].append(image)
    return photos, {v: str(paths[0]) for v, paths in covers.items() if len(paths) == 1}


def clean_client_name(value):
    """Keep the original filename for display, but strip shoot labels for copy."""
    name = _SHOOT_DATE.sub("", parse_marker(value)[0]).strip(" \t_-.—")
    name = re.sub(r"^河马\s*[-_—]+\s*", "", name)
    name = re.sub(r"[\s_—-]*(?:演员资料照?|写真成片|精修照?|精选|成片|花絮照?|视频)(?:\s*[(（]?\d+[）)]?)?$", "", name)
    name = name.strip(" \t_-.—")
    if (name.casefold() in _TECHNICAL or name in {"小红书", "抖音", "视频号", "照片", "客户", "素材", "导出"}
            or re.fullmatch(r"[\d年月日号. _-]+|(?:IMG|DSC|VID|PXL|MVI)[_ -]?\d+|[\da-f]{20,}", name, re.I)):
        return ""
    return name


def _item(root, unit, source, paths, targets, kind, cover="", behind=False):
    name = parse_marker(unit.name)[0]
    client = clean_client_name(name)
    if not client and root == unit and _technical(name.casefold()):
        client = clean_client_name(unit.parent.name)
    if not client and kind == "video":
        client = clean_client_name(paths[0].stem)
    year, month = _calendar(unit)
    if not month and root != unit and re.fullmatch(r"0?[1-9]|1[0-2]", root.name):
        month = root.name.zfill(2)
    done = _published(source) if kind == "image" else set()
    return {
        "folder": str(unit), "source_folder": str(source), "client_name": client,
        "role": ("behind_" + kind) if behind else ("photo" if kind == "image" else "video"),
        "name": name if kind == "image" else paths[0].stem,
        "relative_path": str(unit.relative_to(root)) if unit != root else unit.name,
        "files": [str(p) for p in paths], "kind": kind, "cover": cover,
        "published": [t for t in PLATFORMS if t in done],
        "targets": [t for t in targets if t not in done],
        "latest_mtime": max(p.stat().st_mtime for p in paths), "year": year, "month": month,
    }


def _raise_io(exc):
    raise exc


def scan(root_path, targets=("xhs",), *, order="sequential", keyword="", kind="all",
         include_published=False):
    """Discover a curated set, optional behind-the-scenes set and individual clips.

    A labelled retouched set must still outrank unlabelled direct JPGs. Filtering
    it before selecting a source would silently reintroduce the unedited files.
    """
    if kind not in ("image", "video", "all"):
        raise ValueError("素材类型无效")
    targets = _platforms(targets)
    raw = Path(os.path.abspath(os.path.expanduser(str(root_path or ""))))
    if not root_path or not raw.is_dir() or raw.is_symlink():
        raise ValueError(f"素材根目录不存在或不是文件夹: {raw}")
    root = raw.resolve()
    if _exclude(root.name) or any(_AUXILIARY.search(part) for part in root.parts):
        return []
    search = str(keyword or "").strip().casefold()
    choices = defaultdict(list)
    result = []
    for index, (current, dirs, filenames) in enumerate(os.walk(root, onerror=_raise_io, followlinks=False)):
        if index >= 5000:
            raise ValueError("素材目录超过 5000 个，请缩小根目录范围")
        folder = Path(current)
        dirs[:] = sorted((d for d in dirs if not _exclude(d) and not (folder / d).is_symlink()), key=natural_key)
        if not filenames:
            continue
        lineage = [parse_marker(p)[0].casefold() for p in (root.name, *folder.relative_to(root).parts)]
        if any(part in {"封面", "cover", "covers"} for part in lineage):
            continue
        if "capture" in lineage:
            # Do not publish JPEGs in a camera session's unprocessed tree.
            after = lineage[len(lineage) - lineage[::-1].index("capture"):]
            if not any("精修" in part or part in {"output", "retouched"} for part in after):
                continue
        unit = _unit(root, folder)
        labels = [parse_marker(p)[0].casefold() for p in (unit.name, *folder.relative_to(unit).parts)]
        if search and not any(search in part for part in labels):
            continue
        behind = any("花絮" in part for part in lineage)
        if kind == "image" and behind and "花絮" not in search:
            continue
        images, videos = _media(folder, filenames)
        photos, covers = _split_covers(images, videos)
        if kind != "image":
            for video in videos:
                result.append(_item(root, unit, folder, [video], targets, "video",
                                    covers.get(video, ""), behind))
        if kind == "video" or not photos:
            continue
        if labels[-1] in {"capture", "视频", "video", "videos"}:
            continue
        choices[unit, behind].append((_image_priority(unit, folder), -len(photos), folder, photos))
    for (unit, behind), options in choices.items():
        _, _, source, images = min(options, key=lambda x: (x[0], x[1], natural_path_key(x[2])))
        row = _item(root, unit, source, images, targets, "image", behind=behind)
        if row["targets"] or include_published:
            result.append(row)
    role_order = {"photo": 0, "video": 1, "behind_image": 2, "behind_video": 3}
    result.sort(key=lambda item: (natural_path_key(item["relative_path"]), role_order[item["role"]],
                                  natural_key(item["name"])))
    if order == "latest":
        result.sort(key=lambda item: item["latest_mtime"], reverse=True)
    return result
