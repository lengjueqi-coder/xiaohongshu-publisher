"""Read-only, shared discovery of client shoots and individual videos.

Only a leaf containing one clip and its optional matching cover can carry
a video label. A labelled photo shoot never marks its other clips as sent.
"""
from __future__ import annotations

import os
import re
import stat
import time
from collections import defaultdict
from datetime import date
from pathlib import Path

from publishing_policy import natural_key, natural_path_key


PLATFORMS = {"xhs": "XHS", "douyin": "DY", "channels": "SPH"}
# Hosted purposes (托管用途): retouched photos, behind-the-scenes photos, edited final cut.
PURPOSES = {"retouched": "精修图", "behind": "花絮照", "final": "剪辑成片"}
# Files written less than this many seconds ago may still be copying.
_SETTLE_SECONDS = 60
_TRANSFER = re.compile(r"(?:\.(?:part|crdownload|tmp|download))+$", re.I)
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
_UNFINISHED = re.compile(r"原片|原图|底片|待精修|未精修|待修|未修|待选|选片|备份|未调色|待调色|毛片|样片水印|未剪")
_AUXILIARY = re.compile(r"片头|片尾|混剪|[（(]\s*已发(?:布)?\s*[）)]")
_COVER = re.compile(r"(?:[\s._-]*(?:视频封面|封面|cover|poster|thumbnail))(?:[\s._-]*\d+)?$", re.I)
_PREVIEW = re.compile(r"预览|preview", re.I)
_NOT_FINAL = re.compile(r"未成片|待成片|未剪|粗剪|草稿|样片")
_SENT = re.compile(r"[\s_—\-]*[(（\[【]?\s*已发布?\s*[)）\]】]?$")
# Purpose words name a production step, never a client: 精修图片, 剪辑成片, 花絮照, 成片视频 ...
_LABEL = (r"(?:演员资料照?|写真成片|(?:剪辑|最终)?成片|精修(?:图片|照片|照|图)?|修图|简修|调色"
          r"|花絮(?:照片|图片|照|图)?|精选|视频|照片|图片)")
_PURPOSE_SUFFIX = re.compile(rf"[\s_—\-]*{_LABEL}(?:\s*[(（]?\d+[）)]?)?$")
_PURE_LABEL = re.compile(rf"{_LABEL}(?:图片|照片|照|图|视频)?(?:\s*[(（]?\d+[）)]?)?")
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


def _has_media(folder, limit=5000):
    """目录树里是否有媒体文件；目录过大读不完时按“有”处理，宁可不去遮盖它。"""
    seen = 0
    for _current, dirs, files in os.walk(folder, followlinks=False, onerror=lambda _exc: None):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        seen += len(dirs) + len(files)
        if seen > limit:
            return True
        if any(Path(name).suffix.casefold() in _IMAGES | _VIDEOS for name in files if not name.startswith(".")):
            return True
    return False


def _mixed(parent, path):
    """带标记的父目录里，除了 `path` 这一组的目录链之外，是否还有别的素材（散图、其他子目录里的媒体）。
    有就是混合文件夹：它的标记只代表它自己直接装着的那一组，不能遮住同一位客户的其他素材。"""
    child = Path(path)
    if child.suffix.casefold() in _IMAGES | _VIDEOS and not child.is_dir():
        child = child.parent
    chain = []
    current = child
    while current != parent and current != current.parent:
        chain.append(current)
        current = current.parent
    if current != parent:
        return False
    chain.reverse()  # parent 之下依次到本组自己的目录
    for depth in range(len(chain)):
        here = chain[depth].parent
        try:
            entries = list(os.scandir(here))
        except OSError:
            return True
        for entry in entries:
            if entry.name.startswith("."):
                continue
            if Path(entry.name).suffix.casefold() in _IMAGES | _VIDEOS:
                return True  # 本组目录之外直接放着媒体
            if entry.is_dir(follow_symlinks=False) and Path(entry.path) != chain[depth] and _has_media(Path(entry.path)):
                return True  # 别的子目录里还有媒体
    return False


def _published(path):
    """Platforms labelled on this folder itself, plus labels on ancestors that hold no other
    media outside this folder's chain. A mixed folder's label never covers the other material in it."""
    path = Path(path)
    done = set(parse_marker(path.name)[1])
    for parent in path.parents:
        codes = parse_marker(parent.name)[1]
        if codes and not _mixed(parent, path):
            done |= codes
    return done


def _video_published(path):
    """只认成片自己的叶目录。以原始清单判定归属，不能漏掉尚在写入的另一条视频或散图。"""
    path = Path(path)
    codes = parse_marker(path.parent.name)[1]
    if not codes:
        return set()
    images, videos = [], []
    for entry in path.parent.iterdir():
        if entry.name.startswith("."):
            continue
        if entry.is_symlink() or (entry.is_dir() and _has_media(entry)):
            return set()
        if entry.is_file():
            ext = entry.suffix.casefold()
            if ext in _VIDEOS:
                videos.append(entry)
            elif ext in _IMAGES:
                images.append(entry)
    if videos != [path] or len(images) > 1:
        return set()
    if images and path not in _split_covers(images, videos)[1]:
        return set()
    return codes


def remaining_targets(path, targets, *, kind=None):
    targets = _platforms(targets)
    if kind is None:
        kind = "video" if Path(path).suffix.casefold() in _VIDEOS else "image"
    if kind == "image" and is_video_cover(path):
        return []
    done = _video_published(path) if kind == "video" else _published(path)
    return [t for t in targets if t not in done]


def _exclude(name):
    base = parse_marker(name)[0].casefold()
    return (base.startswith(".") or base in _EXCLUDED or _UNFINISHED.search(base)
            or _AUXILIARY.search(base) or _PREVIEW.search(base)
            or ("已发布" in base and not _MARK.search(name)) or bool(_SENT.search(base)))


def _technical(base):
    # A folder whose whole name is a purpose word (成片, 剪辑成片, 精修图片) belongs to its parent.
    return (base in _TECHNICAL or _OUTPUT.match(base) or _PURE_LABEL.fullmatch(base)
            or re.fullmatch(r"\d+星", base) or "花絮" in base)


def _unit(root, folder):
    # Keep numeric dates/customers as real directories. Only move past a
    # production subdirectory or a duplicated name such as 张三/Output/张三.
    while folder != root:
        name = parse_marker(folder.name)[0].casefold()
        parent = folder.parent
        # 花絮照 under a client is that client's subfolder, but "11月2号 客户乙 花絮照"
        # placed beside the dated folders carries a client name and is a unit of its own.
        if not _technical(name) or (clean_client_name(name) and not clean_client_name(parent.name)):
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


def media_in_transfer(name):
    output = _TRANSFER.sub("", name)
    return name != output and Path(output).suffix.casefold() in _IMAGES | _VIDEOS


def _media(folder, filenames, settle=0):
    """Keep unfinished videos for cover matching only, never for publishing."""
    images, videos, pending, writing = [], [], [], set()
    now = time.time()
    for name in sorted(filenames, key=natural_key):
        # 仅托管检查传输中的目标名。手选继续只展示现有的非空媒体。
        target = _TRANSFER.sub("", name) if settle else name
        partial = target != name
        if name.startswith(".") and not partial:
            continue
        path = folder / (target.lstrip(".") if partial else target)
        ext, stem = path.suffix.casefold(), path.stem.casefold()
        if ext not in _IMAGES and ext not in _VIDEOS:
            continue
        if stem.startswith(("四宫格_", "九宫格_", "collage-")) or stem.endswith(("-logo", "-xhs")):
            continue
        if _UNFINISHED.search(stem) or _AUXILIARY.search(stem) or _PREVIEW.search(stem):
            continue
        if not partial:
            try:
                info = path.lstat()
            except OSError:
                if not settle:
                    continue
                partial = True
            else:
                if not stat.S_ISREG(info.st_mode) or (not settle and not info.st_size):
                    continue
                partial = settle and (not info.st_size or now - info.st_mtime < settle)
        if ext in _IMAGES:
            (pending if partial else images).append(path)
        else:
            # 未完视频也保留封面归属，不能把其封面误作照片发出。
            if partial:
                writing.add(path)
            if path not in videos:
                videos.append(path)
    return images, videos, pending, writing


def _split_covers(images, videos, finals=None):
    """Associate unambiguous sidecars and keep them out of the photo queue.

    Every video claims the images named after it, but only `finals` (default: all
    videos) may take a cover. A cover named after an excluded clip is never handed
    to another video, and a plain photo sharing a clip's name stays a photo.
    """
    finals = videos if finals is None else finals
    stems = defaultdict(list)
    for path in videos:
        stems[path.stem.casefold()].append(path)
    covers = defaultdict(list)
    ambiguous = set()
    photos = []
    for image in images:
        stem = image.stem.casefold()
        clean = _COVER.sub("", stem)
        plain = stem == clean and "封面" not in stem and not stem.startswith(("cover-", "cover_", "poster-"))
        matches = stems.get(clean, []) if clean else list(finals)
        if len(matches) == 1:
            if matches[0] in finals or not plain:
                covers[matches[0]].append(image)
            else:
                photos.append(image)
        elif matches:
            ambiguous.update(v for v in matches if v in finals)
            continue
        elif plain:
            photos.append(image)
        elif len(finals) == 1 and finals[0].stem.startswith("成片"):
            # Some exports are named 客户精选-封面.jpg next to a generic 成片.mp4.
            covers[finals[0]].append(image)
    ambiguous.update(v for v, paths in covers.items() if v in finals and len(paths) > 1)
    return photos, {v: str(paths[0]) for v, paths in covers.items() if v in finals and len(paths) == 1}, ambiguous


def clean_client_name(value):
    """Keep the original filename for display, but strip shoot labels for copy."""
    name = _SHOOT_DATE.sub("", parse_marker(value)[0]).strip(" \t_-.—")
    name = re.sub(r"^河马\s*[-_—]+\s*", "", name)
    # Dates, purposes (精修/花絮/成片) and sent marks are labels, never part of a client's name.
    for _ in range(3):
        stripped = _SENT.sub("", _PURPOSE_SUFFIX.sub("", name)).strip(" \t_-.—")
        if stripped == name:
            break
        name = stripped
    if (name.casefold() in _TECHNICAL or name in {"小红书", "抖音", "视频号", "照片", "客户", "素材", "导出"}
            or re.fullmatch(r"[\d年月日号. _-]+|(?:IMG|DSC|VID|PXL|MVI)[_ -]?\d+|[\da-f]{20,}", name, re.I)):
        return ""
    return name


def _item(root, unit, source, paths, targets, kind, cover="", behind=False, purpose=""):
    name = parse_marker(unit.name)[0]
    client = clean_client_name(name)
    if not client and root == unit and _technical(name.casefold()):
        client = clean_client_name(unit.parent.name)
    if not client and kind == "video":
        client = clean_client_name(paths[0].stem)
    year, month = _calendar(unit)
    if not month and root != unit and re.fullmatch(r"0?[1-9]|1[0-2]", root.name):
        month = root.name.zfill(2)
    done = _published(source) if kind == "image" else _video_published(paths[0])
    row = {
        "folder": str(unit), "source_folder": str(source), "client_name": client,
        "role": ("behind_" + kind) if behind else ("photo" if kind == "image" else "video"),
        "name": name if kind == "image" else paths[0].stem,
        "relative_path": str(unit.relative_to(root)) if unit != root else unit.name,
        "files": [str(p) for p in paths], "kind": kind, "cover": cover,
        "published": [t for t in PLATFORMS if t in done],
        "targets": [t for t in targets if t not in done],
        "latest_mtime": max(p.stat().st_mtime for p in paths), "year": year, "month": month,
    }
    if purpose:
        row.update(purpose=purpose, purpose_name=PURPOSES[purpose])
    return row


def _raise_io(exc):
    raise exc


def _final(path, lineage, *, behind_cut=False):
    """Only an explicit final cut qualifies: its own name says 成片, or it sits in a 成片 folder
    with no unfinished step (未剪/粗剪/草稿/样片) in between."""
    stem = path.stem.casefold()
    if _NOT_FINAL.search(stem) or any(_NOT_FINAL.search(part) for part in lineage):
        return False
    if behind_cut:
        return "花絮" not in stem or "成片" in stem
    if "花絮" in stem:
        return False
    if "成片" in stem:
        return True
    return any("成片" in part and "花絮" not in part for part in lineage)


def _cover_pending(video, finals, pending):
    """A final cut waits while the cover written for it is still settling."""
    stems = {_COVER.sub("", path.stem.casefold()) for path in pending}
    return (video.stem.casefold() in stems or "" in stems
            or any(_COVER.search(p.stem) or "封面" in p.stem or
                   p.stem.casefold().startswith(("cover-", "cover_", "poster-")) for p in pending))


def is_video_cover(path):
    """手选图片也排除成片的配套封面。花絮照片与原始片段同名时保留照片。"""
    image = Path(path)
    if image.suffix.casefold() not in _IMAGES:
        return False
    named = _COVER.search(image.stem) or '封面' in image.stem
    if not named and '成片' not in image.stem and '成片' not in image.parent.name:
        return False
    if not image.is_file():
        return False
    videos = [p for p in image.parent.iterdir()
              if p.suffix.casefold() in _VIDEOS and not p.name.startswith('.') and p.is_file() and not p.is_symlink()]
    finals = videos if named else [v for v in videos if _final(v, (image.parent.name,)) and '花絮' not in image.parent.name]
    _, covers, ambiguous = _split_covers([image], videos, finals)
    return bool(covers or ambiguous)


def scan(root_path, targets=("xhs",), *, order="sequential", keyword="", keyword_exact=False, kind="all",
         include_published=False, purpose=None, hosted=False, _only_unit=None):
    """Discover a curated set, optional behind-the-scenes set and individual clips.

    A labelled retouched set must still outrank unlabelled direct JPGs. Filtering
    it before selecting a source would silently reintroduce the unedited files.

    Exact keywords match a whole directory name from the selected root down.
    Legacy substring searches stay scoped to the client and its subfolders.

    `purpose` selects the hosted material instead: retouched (精修图) and
    behind-the-scenes (花絮照) photos stay separate groups, and only an explicit
    final cut (剪辑成片) is offered as a video. Raw clips never enter that mode.
    """
    if kind not in ("image", "video", "all"):
        raise ValueError("素材类型无效")
    if purpose is not None:
        if purpose not in ("all", *PURPOSES):
            raise ValueError("素材用途无效")
        if order not in ("sequential", "latest"):
            raise ValueError("素材顺序无效")
    targets = _platforms(targets)
    raw = Path(os.path.abspath(os.path.expanduser(str(root_path or ""))))
    if not root_path or not raw.is_dir() or raw.is_symlink():
        raise ValueError(f"素材根目录不存在或不是文件夹: {raw}")
    root = raw.resolve()
    if _exclude(root.name) or any(_AUXILIARY.search(part) for part in root.parts):
        return []
    keyword = str(keyword or "").strip()
    search = keyword.casefold()
    # 复查沿原路径逐级检查排除标记和软链接，只遍历本组所在的分支。
    route = iter(_only_unit.relative_to(root).parts if _only_unit is not None else ())
    settled = hosted or purpose is not None
    choices = defaultdict(list)
    result = []
    for index, (current, dirs, filenames) in enumerate(os.walk(root, onerror=_raise_io, followlinks=False)):
        if index >= 5000:
            raise ValueError("素材目录超过 5000 个，请缩小根目录范围")
        folder = Path(current)
        if settled:
            # Safari 的 .download 可能是目录包，同样按待传媒体处理，不深入其临时内容。
            packages = [d for d in dirs if media_in_transfer(d)]
            filenames = [*filenames, *packages]
            dirs[:] = [d for d in dirs if d not in packages]
        dirs[:] = sorted((d for d in dirs if not _exclude(d) and not (folder / d).is_symlink()), key=natural_key)
        child = next(route, None)
        if child is not None:
            dirs[:] = [child] if child in dirs else []
            continue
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
        if search and keyword_exact and search not in lineage:
            continue
        unit = _unit(root, folder)
        if search and not keyword_exact:
            labels = lineage[len(unit.relative_to(root).parts):]
            if not any(search in part for part in labels):
                continue
        behind = any("花絮" in part for part in lineage)
        if purpose is None and kind == "image" and behind and "花絮" not in search:
            continue
        images, videos, pending, writing = _media(folder, filenames, _SETTLE_SECONDS if settled else 0)
        # Hosted mode never guesses: a raw clip or a date-named video without a final-cut
        # marker stays out until someone labels it explicitly. Only those final cuts take a
        # cover, so a behind-the-scenes photo sharing its name with a raw clip stays a photo.
        # Only an explicit exact folder choice opts a final-cut task into 花絮成片.
        # A generic scan must still keep raw behind-the-scenes footage out of the queue.
        behind_cut = (purpose == "final" and keyword_exact and "花絮" in search and "成片" in search
                      and lineage[-1] == search)
        finals = videos if purpose is None else [
            v for v in videos if (not behind or behind_cut) and _final(v, lineage, behind_cut=behind_cut)
        ]
        photos, covers, ambiguous = _split_covers(images, videos, finals)
        if kind != "image" and purpose not in ("retouched", "behind"):
            for video in finals:
                if video in writing or (settled and _cover_pending(video, finals, pending)):
                    continue
                item = _item(root, unit, folder, [video], targets, "video",
                             covers.get(video, ""), behind, "final" if purpose else "")
                if video in ambiguous:
                    item['cover_conflict'] = '成片「' + video.name + '」的封面匹配不唯一，请核对同目录中的视频和封面'
                if item["targets"] or include_published:
                    result.append(item)
        if kind == "video" or not (photos or (settled and pending)):
            continue
        if lineage[-1] in {"capture", "视频", "video", "videos"}:
            continue
        if purpose == "final" or (purpose == "retouched" and behind) or (purpose == "behind" and not behind):
            continue
        # Unsettled images still count when picking the retouched source, so a fresh 精修
        # folder is waited for instead of falling back to older loose JPGs.
        choices[unit, behind].append((_image_priority(unit, folder), -len(photos) - len(pending), folder, photos, pending))
    for (unit, behind), options in choices.items():
        _, _, source, images, waiting = min(options, key=lambda x: (x[0], x[1], natural_path_key(x[2])))
        if settled and waiting:
            continue
        selected = "behind" if behind else "retouched"
        row = _item(root, unit, source, images, targets, "image", behind=behind,
                    purpose=selected if purpose else "")
        if row["targets"] or include_published:
            result.append(row)
    if settled or search:
        for row in result:
            row['scan_root'] = str(root)
            if search:
                row.update(keyword=keyword, keyword_exact=keyword_exact)
    role_order = {"photo": 0, "video": 1, "behind_image": 2, "behind_video": 3}
    result.sort(key=lambda item: (natural_path_key(item["relative_path"]), role_order[item["role"]],
                                  natural_key(item["name"])))
    if order == "latest":
        result.sort(key=lambda item: item["latest_mtime"], reverse=True)
    return result


def group_complete(group):
    """制作期间若新增精修、同组照片、封面或待传文件，不按旧清单入队。"""
    expected = group.get('all_files') or group['files']
    root = group.get('scan_root') or group.get('hosted_root') or group['folder']
    unit = Path(group['folder']) if root != group['folder'] else None
    rows = scan(root, kind=group['kind'], purpose=group.get('purpose') or None,
                keyword=group.get('keyword', ''), keyword_exact=group.get('keyword_exact', False),
                hosted=True, include_published=True, _only_unit=unit)
    return any(row['source_folder'] == group['source_folder'] and row['files'] == expected
               and row['cover'] == group.get('cover', '') and not row.get('cover_conflict')
               and not set(row['published']).intersection(group.get('targets', ()))
               for row in rows)
