from __future__ import annotations

import argparse
import ast
import hashlib
import re
import stat
import sys
import zipfile
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PACKAGE_NAME = "xhs-assistant-mac.zip"
ROOT_FILES = (
    "README.md",
    "安装教程-Mac-M芯片.md",
    "requirements-mac.txt",
    "install.command",
    "start.command",
    "stop.command",
)
MANIFEST = "tools/runtime.sha256"
VENDOR = "app/vendor/xiaohongshu-skills/"
REMOVED = {VENDOR + "extension/content.js", VENDOR + "scripts/xhs/cookies.py"}
MAX_PACKAGE_BYTES = 200 * 1024 * 1024


def app_version() -> str:
    source = (ROOT / "app/server.py").read_text("utf-8")
    module = ast.parse(source)
    for node in module.body:
        targets = node.targets if isinstance(node, ast.Assign) else [node.target] if isinstance(node, ast.AnnAssign) else []
        if any(isinstance(target, ast.Name) and target.id == "APP_VERSION" for target in targets):
            return str(ast.literal_eval(node.value))
    raise RuntimeError("app/server.py 中未定义静态 APP_VERSION")


def release_version(tag: str) -> str:
    if not re.fullmatch(r"v\d+(?:\.\d+){1,3}", tag):
        raise RuntimeError("Release 标签必须使用 v2026.11.4 这样的数字版本格式")
    return tag[1:]


def collect_files() -> list[tuple[Path, str]]:
    """只读取审核清单中的运行时文件，目录里新增的测试、素材或本地配置一律不入包。"""
    files = {}
    for line in (ROOT / MANIFEST).read_text("utf-8").splitlines():
        digest, relative = line.split("  ", 1)
        parts = Path(relative).parts
        if (not re.fullmatch(r"[a-f0-9]{64}", digest) or not parts or Path(relative).is_absolute()
                or Path(relative).as_posix() != relative or relative in files or relative in REMOVED
                or any(p.startswith(".") or p.lower() in {"data", "config", "logs", "node_modules", "__pycache__"}
                       for p in parts)):
            raise RuntimeError("发布文件清单无效")
        allowed = (relative in ROOT_FILES or relative in {"moments/cli.js", "moments/engine.js",
            "app/vendor/platform-adapters/NOTICE.md", "app/vendor/platform-adapters/LICENSE",
            VENDOR + "LICENSE", VENDOR + "extension/manifest.json", VENDOR + "extension/background.js"}
            or re.fullmatch(r"app/(?!.*tests\.py)[a-z_]+\.py", relative)
            or re.fullmatch(r"app/static/[a-z.-]+\.(?:css|js)", relative)
            or relative == "app/templates/index.html"
            or re.fullmatch(VENDOR + r"scripts/(?:xhs/)?[a-z_]+\.(?:py|js)", relative))
        if not allowed:
            raise RuntimeError("清单包含非运行文件")
        path = ROOT
        for part in parts:
            path = path / part
            if path.is_symlink():
                raise RuntimeError("清单包含符号链接")
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
            raise RuntimeError(f"发布源缺失或与审核摘要不一致：{relative}")
        files[relative] = path
    required = set(ROOT_FILES) | {"app/server.py", "app/updater.py", "app/lifecycle.py",
               VENDOR + "scripts/xhs/creator.py", VENDOR + "extension/background.js", VENDOR + "extension/manifest.json"}
    if required - set(files):
        raise RuntimeError("发布包缺少必要文件")
    return [(files[name], name) for name in sorted(files)]


def build_release(tag: str, output_dir: Path) -> tuple[Path, Path]:
    expected = release_version(tag)
    current = app_version()
    if expected != current:
        raise RuntimeError(f"Release 标签版本 {expected} 与 app/server.py 中的 {current} 不一致")

    output_dir.mkdir(parents=True, exist_ok=True)
    package_path = output_dir / PACKAGE_NAME
    checksum_path = output_dir / f"{PACKAGE_NAME}.sha256"
    files = collect_files()
    with zipfile.ZipFile(package_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as archive:
        for path, relative in files:
            info = zipfile.ZipInfo(relative, date_time=(1980, 1, 1, 0, 0, 0))
            info.create_system = 3
            mode = 0o755 if relative.endswith(".command") else 0o644
            info.external_attr = (stat.S_IFREG | mode) << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED, compresslevel=9)

    size = package_path.stat().st_size
    if size > MAX_PACKAGE_BYTES:
        package_path.unlink(missing_ok=True)
        raise RuntimeError(f"发布包超过更新器允许的 200 MiB：{size} bytes")
    digest_builder = hashlib.sha256()
    with package_path.open("rb") as package:
        for chunk in iter(lambda: package.read(1024 * 1024), b""):
            digest_builder.update(chunk)
    digest = digest_builder.hexdigest()
    checksum_path.write_text(f"{digest}  {PACKAGE_NAME}\n", encoding="ascii")
    return package_path, checksum_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Build a data-free macOS app update package and SHA-256 sidecar.")
    parser.add_argument("--tag", required=True, help="Version tag, for example v2026.11.4")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "dist")
    args = parser.parse_args()

    try:
        package, checksum = build_release(args.tag, args.output_dir.resolve())
    except Exception as exc:
        print(f"Release 打包失败：{exc}", file=sys.stderr)
        return 1
    print(f"已生成 {package} 和 {checksum}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
