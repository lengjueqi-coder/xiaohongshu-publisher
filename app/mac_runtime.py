"""Optional per-user login/crash recovery; no administrator permission needed."""
from __future__ import annotations

import os
import plistlib
import subprocess
import sys
import threading
from pathlib import Path
from xml.parsers.expat import ExpatError

import background_service
import lifecycle

LABEL = "com.xhsassistant.publisher"
_LOCK = threading.RLock()
_AWAKE = None


def agent_path():
    return Path.home() / "Library" / "LaunchAgents" / (LABEL + ".plist")


def _spec(root):
    log = str(root / "data/background.log")
    return {"Label": LABEL, "ProgramArguments": [str(root / ".venv/bin/python"), str(root / "app/background_service.py")],
            "WorkingDirectory": str(root), "RunAtLoad": True, "KeepAlive": True,
            "AbandonProcessGroup": True, "ThrottleInterval": 30,
            "StandardOutPath": log, "StandardErrorPath": log}


def _launchctl(*args):
    try:
        return subprocess.run(["/bin/launchctl", *args], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError("无法核实登录项状态，请检查 Mac 登录项后重试") from exc


def _inspect(root):
    """同名旧安装、无归属的已加载服务、损坏文件和符号链接都不能覆盖或卸载。"""
    path = agent_path()
    spec = _spec(root)
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError("登录项路径是符号链接，未更改")
    present = path.exists()
    if present:
        try:
            saved = plistlib.loads(path.read_bytes())
        except (OSError, ValueError, plistlib.InvalidFileException, OverflowError, ExpatError) as exc:
            raise ValueError("登录项无法识别，未更改") from exc
        if saved != spec:
            raise ValueError("同名登录项不属于当前安装目录或内容已变化，未更改")
    result = _launchctl("print", f"gui/{os.getuid()}/{LABEL}")
    if result.returncode:
        if result.returncode == 113 or "Could not find service" in result.stderr:
            return present, False
        raise ValueError("无法查询当前用户的登录项，未更改")
    entries = [line.strip() for line in result.stdout.splitlines()]
    lines = set(entries)
    try:
        start = entries.index("arguments = {") + 1
        arguments = entries[start:entries.index("}", start)]
    except ValueError:
        arguments = []
    if arguments != spec["ProgramArguments"]:
        raise ValueError("已加载的登录项启动参数无法核实，未更改")
    python, wrapper = spec["ProgramArguments"]
    for key, value in (("program", python), ("working directory", str(root)), ("path", str(path))):
        if any(line.startswith(f"{key} = ") and line != f"{key} = {value}" for line in entries):
            raise ValueError("已加载服务归属冲突，未更改")
    if (not present or f"path = {path}" not in lines or wrapper not in lines
            or (python not in lines and f"program = {python}" not in lines)):
        raise ValueError("已加载的同名服务与当前安装目录不符，未更改")
    return present, True


def status(app):
    supported = sys.platform == "darwin"
    present = loaded = False
    message = ""
    if supported:
        with _LOCK:
            try:
                present, loaded = _inspect(app.APP_ROOT.resolve())
            except ValueError as exc:
                message = str(exc)
    return {"supported": supported, "login_start": present, "loaded": loaded, "warning": message,
            "pid": os.getpid(), "prevent_sleep": bool(app.db_get_setting("prevent_sleep", False))}


def _install(root, present):
    spec = _spec(root)
    python, wrapper = spec["ProgramArguments"]
    if not (os.access(python, os.X_OK) and Path(python).is_file()
            and Path(wrapper).is_file() and (root / "app/server.py").is_file()):
        raise ValueError("当前安装目录缺少可执行的 Python 或后台程序，请先完成本机安装")
    path = agent_path()
    if not present:
        path.parent.mkdir(parents=True, exist_ok=True)
        (root / "data").mkdir(exist_ok=True)
        with path.open("xb") as stream:
            plistlib.dump(spec, stream)
    try:
        result = _launchctl("bootstrap", f"gui/{os.getuid()}", str(path))
        if result.returncode or not _inspect(root)[1]:
            raise ValueError("注册登录启动失败，请检查系统登录项权限")
    except ValueError:
        # 只回收这次新建、确认未加载且未被修改的文件。旧文件留给原安装。
        if not present and _inspect(root) == (True, False):
            path.unlink()
        raise


def configure(app, enabled, prevent_sleep):
    if sys.platform != "darwin":
        raise ValueError("后台启动只支持 macOS")
    if type(enabled) is not bool or type(prevent_sleep) is not bool:
        raise ValueError("请明确选择登录启动和防止闲置睡眠设置")
    with _LOCK, lifecycle.maintenance(app.APP_ROOT.resolve(), shared=True):
        root = app.APP_ROOT.resolve()
        present, loaded = _inspect(root)
        if enabled:
            if background_service.port_owner(root, os.getpid()) != "ours":
                raise ValueError("无法确认 5818 端口属于当前服务，未开启登录启动")
            if not loaded:
                _install(root, present)
        elif present:
            if loaded:
                result = _launchctl("bootout", f"gui/{os.getuid()}", str(agent_path()))
                if result.returncode:
                    raise ValueError("停用登录启动失败，已保留登录项")
            if _inspect(root) != (True, False):
                raise ValueError("登录项尚未停止或发生变化，请稍后重新检查")
            agent_path().unlink()
        app.db_set_setting("prevent_sleep", prevent_sleep)
        apply_awake(app)
        return status(app)


def stop_awake():
    global _AWAKE
    if _AWAKE and _AWAKE.poll() is None:
        _AWAKE.terminate()
        _AWAKE.wait(timeout=5)
    _AWAKE = None


def apply_awake(app):
    global _AWAKE
    stop_awake()
    if sys.platform == "darwin" and app.db_get_setting("prevent_sleep", False):
        _AWAKE = subprocess.Popen(["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())],
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
