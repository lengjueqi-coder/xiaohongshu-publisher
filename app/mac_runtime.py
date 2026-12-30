"""Optional per-user login/crash recovery; no administrator permission needed."""
from __future__ import annotations

import os
import plistlib
import subprocess
import sys
import tempfile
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


def _spec(root, *, legacy=False):
    # launchd 在进入 Python 前创建日志并切换工作目录，不能依赖外置盘。
    local = Path.home() / "Library" / "Logs" / "XHSAssistant"
    log = str((root / "data" if legacy else local) / "background.log")
    return {"Label": LABEL, "ProgramArguments": [str(root / ".venv/bin/python"), str(root / "app/background_service.py")],
            "WorkingDirectory": str(root if legacy else local), "RunAtLoad": True, "KeepAlive": True,
            "AbandonProcessGroup": True, "ThrottleInterval": 30,
            "StandardOutPath": log, "StandardErrorPath": log}


def _launchctl(*args):
    try:
        return subprocess.run(["/bin/launchctl", *args], capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError("无法核实登录项状态，请检查 Mac 登录项后重试") from exc


def _read_agent(root):
    """同名旧安装、无归属的已加载服务、损坏文件和符号链接都不能覆盖或卸载。"""
    path = agent_path()
    if path.is_symlink() or path.parent.is_symlink() or path.parent.parent.is_symlink():
        raise ValueError("登录项路径是符号链接，未更改")
    saved = None
    if path.exists():
        try:
            saved = plistlib.loads(path.read_bytes())
        except (OSError, ValueError, plistlib.InvalidFileException, OverflowError, ExpatError) as exc:
            raise ValueError("登录项无法识别，未更改") from exc
        # 只接受完整的两个版本，禁止拼接旧、新目录或混用其他安装的参数。
        spec = _spec(root)
        if (saved not in (spec, _spec(root, legacy=True))
                or any(type(saved[key]) is not type(value) for key, value in spec.items())):
            raise ValueError("同名登录项不属于当前安装目录或内容已变化，未更改")
    result = _launchctl("print", f"gui/{os.getuid()}/{LABEL}")
    if result.returncode:
        if result.returncode == 113 or "Could not find service" in result.stderr:
            return saved, None
        raise ValueError("无法查询当前用户的登录项，未更改")
    if saved is None:
        raise ValueError("已加载的同名服务与当前安装目录不符，未更改")
    raw = result.stdout.splitlines()
    entries = [line.strip() for line in raw]
    try:
        start = entries.index("arguments = {") + 1
        arguments = entries[start:entries.index("}", start)]
    except ValueError:
        arguments = []
    if arguments != saved["ProgramArguments"] or entries.count("arguments = {") != 1:
        raise ValueError("已加载的登录项启动参数无法核实，未更改")
    expected = {"path": str(path), "program": saved["ProgramArguments"][0],
                "working directory": saved["WorkingDirectory"], "stdout path": saved["StandardOutPath"],
                "stderr path": saved["StandardErrorPath"]}
    for key, value in expected.items():
        matches = [line for line in entries if line.startswith(f"{key} = ")]
        if matches != [f"{key} = {value}"]:
            raise ValueError("已加载服务归属冲突，未更改")
    # 保留原始缩进。launchctl 也可能在子项里列出其他进程的 state 和 pid。
    path_line = raw[entries.index(f"path = {path}")]
    indent = len(path_line) - len(path_line.lstrip())
    fields = {}
    for line in raw:
        if len(line) - len(line.lstrip()) == indent:
            key, _, value = line.strip().partition(" = ")
            if key in ("state", "pid", "last exit code"):
                fields[key] = value if key not in fields else ""
    return saved, fields


def _inspect(root):
    """停用与卸载看注册状态，即使进程反复启动失败也要能停用。"""
    saved, fields = _read_agent(root)
    return saved is not None, fields is not None


def _supervisor_status(fields):
    pid = fields.get("pid", "")
    if (fields.get("state") == "running" and pid.isascii() and pid.isdecimal()
            and len(pid) <= 10 and 0 < int(pid) <= 2147483647):
        return int(pid), ""
    exit_code = fields.get("last exit code", "").partition(":")[0].strip()
    message = "登录项已注册，未确认后台监督进程运行，服务退出后可能无法自动恢复。"
    if exit_code.isdecimal() and len(exit_code) <= 3:
        message += f"上次退出码 {exit_code}。"
        if exit_code == "78":
            message += "请检查启动配置和安装目录、日志路径的访问权限。"
    return None, message


def status(app):
    supported = sys.platform == "darwin"
    present = loaded = False
    supervisor_pid = None
    message = ""
    if supported:
        with _LOCK:
            try:
                root = app.APP_ROOT.resolve()
                saved, fields = _read_agent(root)
                present = saved is not None
                loaded = fields is not None
                if loaded:
                    supervisor_pid, message = _supervisor_status(fields)
                    if message and saved == _spec(root, legacy=True):
                        message += "保留登录启动勾选并保存，可迁移到本机日志目录。"
            except ValueError as exc:
                message = str(exc)
    return {"supported": supported, "login_start": present, "loaded": loaded, "warning": message,
            "running": supervisor_pid is not None, "supervisor_pid": supervisor_pid,
            "pid": os.getpid(), "prevent_sleep": bool(app.db_get_setting("prevent_sleep", False))}


def _prepare_install(root, spec):
    python, wrapper = spec["ProgramArguments"]
    if not (os.access(python, os.X_OK) and Path(python).is_file()
            and Path(wrapper).is_file() and (root / "app/server.py").is_file()):
        raise ValueError("当前安装目录缺少可执行的 Python 或后台程序，请先完成本机安装")
    log = Path(spec["StandardOutPath"])
    for directory in (log.parents[2], log.parents[1], log.parent):
        if directory.is_symlink():
            raise ValueError("本机日志目录是符号链接，未更改登录项")
        directory.mkdir(mode=0o700, exist_ok=True)
    if log.is_symlink() or (log.exists() and (not log.is_file() or log.stat().st_nlink != 1)):
        raise ValueError("本机日志路径不是普通文件，未更改登录项")
    if not os.access(log if log.exists() else log.parent, os.W_OK):
        raise ValueError("本机日志路径不可写，未更改登录项")


def _unload(root, saved, loaded):
    if loaded:
        result = _launchctl("bootout", f"gui/{os.getuid()}", str(agent_path()))
        if result.returncode:
            raise ValueError("停用登录启动失败，已保留登录项")
    if _read_agent(root) != (saved, None):
        raise ValueError("登录项尚未停止或发生变化，请稍后重新检查")


def _bootstrap(root, spec):
    result = _launchctl("bootstrap", f"gui/{os.getuid()}", str(agent_path()))
    saved, fields = _read_agent(root)
    if result.returncode or saved != spec or fields is None:
        raise ValueError("注册登录启动失败，请检查系统登录项权限")


def _replace_plist(path, expected, data):
    """同目录原子替换，落盘前再次核对未被其他安装改写。"""
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    temp = Path(stream.name)
    try:
        with stream:
            stream.write(data)
        if path.is_symlink() or path.parent.is_symlink() or path.read_bytes() != expected:
            raise ValueError("登录项已发生变化，未覆盖")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _install(root, saved, loaded):
    spec = _spec(root)
    _prepare_install(root, spec)
    path = agent_path()
    data = plistlib.dumps(spec)
    migrating = saved is not None and saved != spec
    if saved is not None:
        current, fields = _read_agent(root)
        if current != saved or (fields is not None) != loaded:
            raise ValueError("登录项已发生变化，请重新核对")
    if migrating:
        original = path.read_bytes()
        _unload(root, saved, loaded)
    elif saved is None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as stream:
            stream.write(data)
    try:
        if migrating:
            _replace_plist(path, original, data)
        _bootstrap(root, spec)
    except (OSError, ValueError):
        # 只处理未加载且仍是本次内容的文件。查询失败、已加载或归属不明时不覆盖。
        current, fields = _read_agent(root)
        if fields is None and current is not None:
            if current == spec and path.read_bytes() == data:
                if migrating:
                    _replace_plist(path, data, original)
                elif saved is None:
                    path.unlink()
            if migrating and loaded and path.read_bytes() == original:
                _bootstrap(root, saved)
        raise


def configure(app, enabled, prevent_sleep):
    if sys.platform != "darwin":
        raise ValueError("后台启动只支持 macOS")
    if type(enabled) is not bool or type(prevent_sleep) is not bool:
        raise ValueError("请明确选择登录启动和防止闲置睡眠设置")
    with _LOCK, lifecycle.maintenance(app.APP_ROOT.resolve(), shared=True):
        root = app.APP_ROOT.resolve()
        saved, fields = _read_agent(root)
        loaded = fields is not None
        if enabled:
            if background_service.port_owner(root, os.getpid()) != "ours":
                raise ValueError("无法确认 5818 端口属于当前服务，未开启登录启动")
            if not loaded or saved != _spec(root):
                _install(root, saved, loaded)
        elif saved is not None:
            _unload(root, saved, loaded)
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
