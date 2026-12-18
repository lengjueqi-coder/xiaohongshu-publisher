from __future__ import annotations

import argparse
import ast
import json
import unicodedata
import lifecycle
import background_service
import hashlib
import os
import re
import shutil
import ssl
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from typing import Iterable
from urllib.parse import urlparse

import certifi


GITHUB_REPOSITORY = "lengjueqi-coder/xiaohongshu-publisher"
PACKAGE_ASSET = "xhs-assistant-mac.zip"
MAX_PACKAGE_BYTES = 200 * 1024 * 1024
MAX_UNPACKED_BYTES = 500 * 1024 * 1024
ALLOWED_ASSET_HOSTS = {
    "api.github.com",
    "release-assets.githubusercontent.com",
    "objects.githubusercontent.com",
}
ALLOWED_ROOTS = {"app", "moments"}
ALLOWED_ROOT_FILES = {
    "README.md",
    "安装教程-Mac-M芯片.md",
    "requirements-mac.txt",
    "install.command",
    "start.command",
    "stop.command",
}
FORBIDDEN_PARTS = {
    ".git",
    ".venv",
    "__pycache__",
    ".pytest_cache",
    "data",
    "config",
    "logs",
}


VENDOR = "app/vendor/xiaohongshu-skills/"
OBSOLETE = {
    VENDOR + "extension/content.js": {
        "342f5282fc87dced1cdd83a7672bcb4aaeccad63f90b587bb8cc82a94edd62e6",
        "9b1bb9fad0a888556de93e7f8f000ca86128c485bbf93bf77f82194ac1e9105d",
    },
    VENDOR + "scripts/xhs/cookies.py": {"f89d2acfb2b3b1c20d346e4279814ca06abe02134a30ebcde4aac111879fa5b7"},
}


class UpdateInstallError(Exception):
    """The downloaded update is unsafe or could not be installed."""


def log(message: str) -> None:
    print(message, flush=True)


def validate_asset_url(url: str) -> None:
    parsed = urlparse(str(url))
    expected_path = f"/repos/{GITHUB_REPOSITORY}/releases/assets/"
    if (
        parsed.scheme != "https"
        or parsed.hostname != "api.github.com"
        or re.fullmatch(re.escape(expected_path) + r"\d+", parsed.path) is None
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise UpdateInstallError("更新下载地址不是本软件的 GitHub Release API 资产")


def download(url: str, target: Path, max_bytes: int = MAX_PACKAGE_BYTES) -> None:
    validate_asset_url(url)
    request = urllib.request.Request(
        url,
        headers={
            "Accept": "application/octet-stream",
            "User-Agent": "XHS-Publish-Assistant-Updater",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        context = ssl.create_default_context(cafile=certifi.where())
        with urllib.request.urlopen(request, timeout=45, context=context) as response:
            final_url = urlparse(response.geturl())
            if final_url.scheme != "https" or final_url.hostname not in ALLOWED_ASSET_HOSTS:
                raise UpdateInstallError("GitHub 更新资产重定向到了不受信任的主机")
            with target.open("wb") as out:
                total = 0
                while True:
                    chunk = response.read(1024 * 1024)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise UpdateInstallError("更新包超过允许大小")
                    out.write(chunk)
    except UpdateInstallError:
        raise
    except urllib.error.HTTPError as exc:
        raise UpdateInstallError(f"下载更新失败：HTTP {exc.code}") from exc
    except Exception as exc:
        raise UpdateInstallError(f"下载更新失败：{exc}") from exc


def read_expected_sha256(checksum_path: Path) -> str:
    raw = checksum_path.read_text("utf-8", errors="replace")
    match = re.search(r"(?m)^\s*([0-9a-fA-F]{64})(?:\s+\*?xhs-assistant-mac\.zip)?\s*$", raw)
    if not match:
        raise UpdateInstallError("SHA-256 文件格式无效")
    return match.group(1).lower()


def verify_sha256(package_path: Path, expected: str) -> None:
    digest = hashlib.sha256()
    with package_path.open("rb") as package:
        for chunk in iter(lambda: package.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != expected.lower():
        raise UpdateInstallError("更新包 SHA-256 校验失败，已取消安装")


def _member_path(name: str) -> PurePosixPath | None:
    if not name or "\\" in name:
        raise UpdateInstallError("更新包包含无效路径")
    path = PurePosixPath(name)
    if not path.parts or path.is_absolute() or path.as_posix() != name or any(part.startswith(".") for part in path.parts):
        raise UpdateInstallError("更新包包含越界路径")
    if any(part.casefold() in FORBIDDEN_PARTS for part in path.parts):
        raise UpdateInstallError("更新包试图覆盖本地数据或运行环境")
    if path.parts[0] not in ALLOWED_ROOTS and not (
        len(path.parts) == 1 and path.parts[0] in ALLOWED_ROOT_FILES
    ):
        raise UpdateInstallError(f"更新包包含非应用文件：{name}")
    if path.as_posix().casefold() in {name.casefold() for name in OBSOLETE}:
        raise UpdateInstallError("更新包含已停用的扩展脚本")
    if path.as_posix().casefold() == "moments/calibration.json":
        raise UpdateInstallError("更新包不能覆盖本机坐标校准")
    return path


def validate_archive(package_path: Path) -> list[str]:
    try:
        with zipfile.ZipFile(package_path) as archive:
            names: list[str] = []
            seen: set[str] = set()
            total_size = 0
            for info in archive.infolist():
                name = info.filename.rstrip("/") if info.is_dir() else info.filename
                if not name:
                    continue
                path = _member_path(name)
                mode = info.external_attr >> 16
                if stat.S_ISLNK(mode):
                    raise UpdateInstallError("更新包不能包含符号链接")
                if info.is_dir():
                    continue
                if path is None:
                    continue
                relative = path.as_posix()
                key = unicodedata.normalize("NFD", relative).casefold()
                if key in seen:
                    raise UpdateInstallError(f"更新包包含重复文件：{relative}")
                seen.add(key)
                total_size += info.file_size
                if total_size > MAX_UNPACKED_BYTES:
                    raise UpdateInstallError("更新包解压后的总大小超过允许范围")
                names.append(relative)
            required = {"app/server.py", "app/updater.py", "start.command", "requirements-mac.txt"}
            if not required.issubset(names):
                missing = ", ".join(sorted(required - set(names)))
                raise UpdateInstallError(f"更新包缺少必要文件：{missing}")
            return names
    except zipfile.BadZipFile as exc:
        raise UpdateInstallError("下载的更新文件不是有效 ZIP") from exc


def wait_for_process_exit(pid: int, timeout: float = 45) -> None:
    if pid <= 0 or pid == os.getpid():
        return
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        except PermissionError:
            raise UpdateInstallError("没有权限等待旧版服务退出")
        time.sleep(0.25)
    raise UpdateInstallError("旧版服务没有及时退出，已取消替换")


def _safe_target(app_root: Path, relative: str) -> Path:
    parts = PurePosixPath(relative).parts
    target = app_root.joinpath(*parts)
    current = app_root
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise UpdateInstallError(f"安装目标包含符号链接：{relative}")
    if not target.resolve(strict=False).is_relative_to(app_root.resolve()):
        raise UpdateInstallError(f"安装目标越出软件目录：{relative}")
    return target


def digest_file(path):
    if not path.exists():
        return None
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def check_root(root):
    if not root.is_dir() or root.is_symlink() or (root / "data").is_symlink():
        raise UpdateInstallError("安装路径无效或含符号链接")
    if any((p / ".git").exists() for p in (root, *root.parents, root / VENDOR)):
        raise UpdateInstallError("工作树只读，请使用独立安装副本")


def install_archive(package_path: Path, app_root: Path, backup_root: Path) -> list[str]:
    check_root(app_root)
    names = validate_archive(package_path)
    app_root = app_root.resolve()
    backup_root.mkdir(parents=True, exist_ok=True)
    installed: list[str] = []
    backed_up: set[str] = set()
    try:
        # 只退役已知旧文件。来源不明的同名文件拦截整次更新。
        for relative, approved in OBSOLETE.items():
            target = _safe_target(app_root, relative)
            if target.exists():
                if digest_file(target) not in approved:
                    raise UpdateInstallError("旧脚本存在本地修改，未执行升级")
                backup = backup_root / "original" / relative
                backup.parent.mkdir(parents=True, exist_ok=True)
                os.replace(target, backup)
                backed_up.add(relative)
                installed.append(relative)
        with zipfile.ZipFile(package_path) as archive:
            for relative in sorted(names):
                path = _member_path(relative)
                if path is None:
                    continue
                target = _safe_target(app_root, path.as_posix())
                target.parent.mkdir(parents=True, exist_ok=True)
                staged = backup_root / "staged" / path
                staged.parent.mkdir(parents=True, exist_ok=True)
                info = archive.getinfo(relative)
                staged.write_bytes(archive.read(info))
                mode = (info.external_attr >> 16) & 0o777
                if mode:
                    staged.chmod(mode)
                elif target.exists():
                    staged.chmod(stat.S_IMODE(target.stat().st_mode))

                if target.exists():
                    backup = backup_root / "original" / path
                    backup.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(target, backup)
                    backed_up.add(path.as_posix())
                os.replace(staged, target)
                installed.append(path.as_posix())
        return installed
    except Exception:
        rollback_archive(app_root, backup_root, installed, backed_up)
        raise


def rollback_archive(
    app_root: Path,
    backup_root: Path,
    installed: Iterable[str],
    backed_up: set[str],
) -> None:
    app_root = app_root.resolve()
    for relative in reversed(list(installed)):
        target = _safe_target(app_root, relative)
        backup = backup_root / "original" / PurePosixPath(relative)
        if relative in backed_up:
            if not backup.is_file() or backup.is_symlink():
                raise UpdateInstallError("缺少原始备份，停止回退")
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(backup, target)
        else:
            target.unlink(missing_ok=True)


def install_changed_requirements(app_root: Path, backup_root: Path) -> None:
    old_requirements = backup_root / "original" / "requirements-mac.txt"
    new_requirements = app_root / "requirements-mac.txt"
    if not old_requirements.is_file() or not new_requirements.is_file():
        return
    if old_requirements.read_bytes() == new_requirements.read_bytes():
        return

    log_path = app_root / "data" / "update.log"
    with log_path.open("ab") as log_file:
        try:
            result = subprocess.run(
                [sys.executable, "-m", "pip", "install", "-r", str(new_requirements)],
                cwd=str(app_root),
                stdin=subprocess.DEVNULL,
                stdout=log_file,
                stderr=subprocess.STDOUT,
                timeout=300,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise UpdateInstallError("更新 Python 依赖超时；旧版程序文件将恢复") from exc
    if result.returncode != 0:
        raise UpdateInstallError("更新 Python 依赖失败；旧版程序文件将恢复，请查看 data/update.log")


DATABASE = "data/assistant.sqlite3"


def package_version(package):
    with zipfile.ZipFile(package) as archive:
        source = ast.parse(archive.read("app/server.py").decode("utf-8"))
        for item in source.body:
            if isinstance(item, ast.Assign) and any(getattr(t, "id", "") == "APP_VERSION" for t in item.targets):
                return str(ast.literal_eval(item.value))
    raise UpdateInstallError("缺少版本号")


def start_server(app_root, log_path, *, port=5818, fd=None, check_only=False):
    args = [sys.executable, "-B", str(app_root / "app/server.py"), "--port", str(port)]
    if check_only:
        args.append("--check-upgrade")
    if fd is not None:
        args.extend(("--maintenance-fd", str(fd)))
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("ab") as log_file:
        return subprocess.Popen(args, cwd=str(app_root), stdin=subprocess.DEVNULL,
                                stdout=log_file, stderr=subprocess.STDOUT, start_new_session=True,
                                pass_fds=() if fd is None else (fd,))


def stop_child(process):
    if process and process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=8)


def verify_start(root, version, port, fd, *, check_only):
    process = start_server(root, root / "data/update.log", port=port, fd=fd, check_only=check_only)
    try:
        until = time.monotonic() + 35
        while time.monotonic() < until and process.poll() is None:
            owner, info = background_service.probe(root, process.pid, port=port)
            if owner == "ours" and info.get("version") == version:
                if check_only and process.wait(timeout=8) != 0:
                    break
                return process
            if owner != "free":
                break
            time.sleep(.1)
        raise UpdateInstallError("新服务未通过本安装、进程和版本检查")
    except BaseException:
        stop_child(process)
        raise


def offline(root, port):
    import fcntl
    if background_service.probe(root, port=port)[0] != "free":
        raise UpdateInstallError("端口非空闲，请先核对并退出原服务")
    lock = _safe_target(root, "data/assistant.scheduler.lock")
    if lock.exists():
        with lock.open("rb") as lease:
            try:
                fcntl.flock(lease, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise UpdateInstallError("本安装仍有调度器运行") from None
    for suffix in ("-wal", "-shm", "-journal"):
        file = _safe_target(root, DATABASE + suffix)
        if file.exists():
            raise UpdateInstallError("数据库仍有事务文件，请先正常关闭服务")


def fingerprint(root, names):
    return {n: digest_file(_safe_target(root, n)) for n in names}


def _backup_folder(root, name):
    if not re.fullmatch(r"v[0-9.]+-[a-z0-9_]+", name):
        raise UpdateInstallError("回退编号无效")
    return _safe_target(root, "data/update-backups/" + name)


def rollback_local(root, name, port):
    check_root(root)
    with lifecycle.maintenance(root, recovery=True):
        offline(root, port)
        backup = _backup_folder(root, name)
        ticket = json.loads(_safe_target(backup, "installed.json").read_text())
        installed = ticket["installed"]
        original = ticket["original"]
        if (ticket["installation"] != background_service.identity(root)["installation"]
                or set(installed) != set(original) or DATABASE not in original):
            raise UpdateInstallError("回退记录与本安装不符")
        for n in original:
            if n not in OBSOLETE and n != DATABASE:
                _member_path(n)
        pending = lifecycle.marker(root)
        if pending.exists() and pending.read_text() != name:
            raise UpdateInstallError("另一次升级未结束")
        current = fingerprint(root, installed)
        if current != installed:
            raise UpdateInstallError("升级后程序或数据库已有变化，禁止用旧备份覆盖")
        saved = {n for n, digest in original.items() if digest is not None}
        if fingerprint(backup / "original", saved) != {n: original[n] for n in saved}:
            raise UpdateInstallError("备份缺失或内容已变化")
        if not pending.exists():
            with pending.open("x") as stream:
                stream.write(name)
        rollback_archive(root, backup, installed, saved)
        if fingerprint(root, original) != original:
            raise UpdateInstallError("恢复后摘要不同，请保留现场")
        pending.unlink()
        (backup / "installed.json").rename(backup / "rolled-back.json")


def install_checked(package, root, version, port, fd, *, live=False, before=None):
    """调用方已持有独占锁。先保存停机数据库，再让真实新服务以禁止调度的模式试启动。"""
    check_root(root)
    offline(root, port)
    names = validate_archive(package)
    if package_version(package) != version or not re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,3}", version):
        raise UpdateInstallError("包内版本与指定版本不符")
    with zipfile.ZipFile(package) as archive:
        old = root / "requirements-mac.txt"
        if old.exists() and old.read_bytes() != archive.read("requirements-mac.txt"):
            raise UpdateInstallError("依赖发生变化，需先在独立环境验证，原环境未更改")
    original = fingerprint(root, [*names, *OBSOLETE, DATABASE])
    if before is not None:
        for n in names + list(OBSOLETE):
            if original[n] != before.get(n):
                raise UpdateInstallError("安装文件有本地修改或与指定基线不符，未覆盖")
    backups = _safe_target(root, "data/update-backups")
    backups.mkdir(parents=True, exist_ok=True, mode=0o700)
    backup = Path(tempfile.mkdtemp(dir=backups, prefix=f"v{version}-"))
    db_copy = backup / "original" / DATABASE
    if original[DATABASE] is not None:
        db_copy.parent.mkdir(parents=True)
        shutil.copy2(root / DATABASE, db_copy)
        if digest_file(db_copy) != original[DATABASE]:
            raise UpdateInstallError("数据库备份校验失败")
    pending = lifecycle.marker(root)
    with pending.open("x") as stream:
        stream.write(backup.name)
    installed = []
    process = None
    try:
        installed = install_archive(package, root, backup)
        verify_start(root, version, port, fd, check_only=True)
        if live:
            process = verify_start(root, version, port, fd, check_only=False)
        after = fingerprint(root, original)
        ticket = {"installation": background_service.identity(root)["installation"],
                  "original": original, "installed": after}
        (backup / "installed.json").write_text(json.dumps(ticket, ensure_ascii=False))
        pending.unlink()
        return backup.name
    except BaseException:
        stop_child(process)
        if installed:
            rollback_archive(root, backup, [*installed, DATABASE], {n for n,v in original.items() if v is not None})
        if fingerprint(root, original) != original:
            raise UpdateInstallError("未能完整回退，请保留备份并检查现场")
        pending.unlink()
        if not installed:
            shutil.rmtree(backup)
        else:
            shutil.rmtree(backup / "staged", ignore_errors=True)
        raise


def run_update(asset_url, checksum_url, version, parent_pid, app_root, *, lock_fd=None, ready_fd=None):
    root = app_root.resolve()
    check_root(root)
    with lifecycle.maintenance(root, inherited=lock_fd) as fd, tempfile.TemporaryDirectory(
            prefix=".xhs-update-", dir=root) as temp_name:
        package = Path(temp_name) / PACKAGE_ASSET
        checksum = package.with_suffix(".zip.sha256")
        download(asset_url, package)
        download(checksum_url, checksum, max_bytes=4096)
        verify_sha256(package, read_expected_sha256(checksum))
        validate_archive(package)
        if ready_fd is not None:
            if package_version(package) != version:
                raise UpdateInstallError("版本不一致，保留原服务")
            os.write(ready_fd, b"1")
            os.close(ready_fd)
        wait_for_process_exit(parent_pid)
        try:
            name = install_checked(package, root, version, background_service.PORT, fd, live=True)
        except Exception:
            # 回退不完整时保留停机标识，禁止用混合版本拉起服务。
            if not lifecycle.marker(root).exists() and background_service.port_owner(root) == "free":
                start_server(root, root / "data/update.log", fd=fd)
            raise
        log(f"更新完成 {version}，备份编号 {name}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--asset-url", required=True)
    parser.add_argument("--checksum-url", required=True)
    parser.add_argument("--version", required=True)
    parser.add_argument("--parent-pid", type=int, required=True)
    parser.add_argument("--app-root", type=Path, required=True)
    parser.add_argument("--lock-fd", type=int)
    parser.add_argument("--ready-fd", type=int)
    args = parser.parse_args()
    try:
        run_update(args.asset_url, args.checksum_url, args.version, args.parent_pid, args.app_root,
                   lock_fd=args.lock_fd, ready_fd=args.ready_fd)
        return 0
    except Exception as exc:
        log(f"更新失败：{exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
