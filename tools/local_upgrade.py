"""在独立安装副本执行离线升级或回退。试启动只提供版本检查，随后自动退出。"""
import argparse
from pathlib import Path
import sys
import tempfile
import shutil

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
import updater
import lifecycle
import mac_runtime
import plistlib


def check_old_supervisor(root):
    # 本工具仅用于离线试装，旧监督器还不认识新锁。不能动正在由登录项守护的旧安装。
    path = mac_runtime.agent_path()
    if path.is_symlink() or path.parent.is_symlink():
        raise updater.UpdateInstallError("登录项归属未核实，未更改")
    if not path.exists():
        return
    try:
        job = plistlib.loads(path.read_bytes())
        args = job["ProgramArguments"]
        if (Path(job["WorkingDirectory"]).resolve() == root or
                any(Path(arg).resolve() == root / "app/background_service.py" for arg in args)):
            raise updater.UpdateInstallError("目标仍配置着登录监督，请使用独立离线副本")
    except (ValueError, TypeError, KeyError, plistlib.InvalidFileException) as exc:
        raise updater.UpdateInstallError("无法确认同名登录项归属，未更改") from exc



def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app-root", type=Path, required=True)
    parser.add_argument("--port", required=True, type=int)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--package", type=Path)
    action.add_argument("--rollback")
    args = parser.parse_args()
    root = args.app_root.absolute()
    if not 1024 <= args.port <= 65535 or args.port == 5818:
        parser.error("本机试装请指定独立的非 5818 高位端口")
    if root.is_symlink() or root.resolve() == ROOT:
        parser.error("请选择独立安装副本")
    root = root.resolve()
    updater.check_root(root)
    check_old_supervisor(root)
    if args.rollback:
        updater.rollback_local(root, args.rollback, args.port)
        print("回退完成，应用和数据库已逐个核验原摘要。")
        return
    with lifecycle.maintenance(root) as fd, tempfile.TemporaryDirectory(dir=root, prefix=".xhs-update-") as tmp:
        package = Path(tmp) / updater.PACKAGE_ASSET
        shutil.copyfile(args.package, package)
        updater.verify_sha256(package, updater.read_expected_sha256(Path(str(args.package) + ".sha256")))
        actual = updater.validate_archive(package)
        def manifest(name):
            return {n: h for h,n in (row.split("  ",1) for row in (ROOT / "tools" / name).read_text().splitlines())}
        approved = manifest("runtime.sha256")
        if set(actual) != set(approved):
            raise updater.UpdateInstallError("包内容不符合本版审核清单")
        import zipfile, hashlib
        with zipfile.ZipFile(package) as archive:
            if any(hashlib.sha256(archive.read(n)).hexdigest() != approved[n] for n in actual):
                raise updater.UpdateInstallError("包内文件与交付源码审核摘要不同")
        baseline = manifest("from-2026.12.15.1.sha256") if (root / "app/server.py").exists() else {}
        # 2026.12.15.1 另有仅修正 Chrome 启动错误提示的版本。其余文件仍按原清单逐一核对。
        profile = "app/browser_profiles.py"
        hotfix = "fbac21d9a6ae85c091919822515fe1051142377d482ff82bf6044de2fff6b303"
        if baseline and updater.digest_file(updater._safe_target(root, profile)) == hotfix:
            baseline[profile] = hotfix
        if not baseline and (root / updater.DATABASE).exists():
            raise updater.UpdateInstallError("发现独立旧库，请使用完整应用副本")
        version = updater.package_version(package)
        name = updater.install_checked(package, root, version, args.port, fd, before=baseline)
        print(f"隔离试启动通过 {version}，服务已退出，回退编号 {name}")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, updater.UpdateInstallError) as exc:
        print(f"操作未完成。{exc}", file=sys.stderr)
        raise SystemExit(1)
