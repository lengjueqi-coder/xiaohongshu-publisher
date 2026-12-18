"""本安装的启停协调。停止只通过本服务的退出接口，不按端口发送系统信号。"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import sys
import time


class Busy(ValueError):
    pass


def marker(root):
    return root / ".xhs-upgrade-pending"


@contextlib.contextmanager
def maintenance(root, *, shared=False, inherited=None, recovery=False):
    """更新、手动停止互斥。启动只在初始化期间持共享锁，监督器不长期占锁。"""
    path = root / ".xhs-maintenance.lock"
    if inherited is not None:
        if not os.path.samestat(os.fstat(inherited), path.stat()):
            raise Busy("更新锁与安装目录不符")
        fd = inherited
    else:
        fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            mode = fcntl.LOCK_SH if shared and inherited is None else fcntl.LOCK_EX
            fcntl.flock(fd, mode | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Busy("正在启动、停止或更新，未重复操作") from None
        if inherited is None and not recovery and marker(root).exists():
            raise Busy("上次升级未完成，请先检查备份并回退")
        yield fd
    finally:
        # fork 继承相同的文件描述，最后一份关闭才释放锁。
        os.close(fd)


def stop(root, port, *, timeout=15):
    import background_service
    import mac_runtime
    with maintenance(root):
        saved, loaded = mac_runtime._inspect(root)
        state, details = background_service.probe(root, port=port)
        if state == "occupied":
            raise Busy("端口归属不明或是另一份安装，未停止任何程序")
        if state == "ours":
            body = {k: details[k] for k in ("service", "installation", "pid")}
            client = HTTPConnection("127.0.0.1", port, timeout=4)
            try:
                client.request("POST", "/api/lifecycle/stop", body=json.dumps(body),
                               headers={"Content-Type": "application/json", "X-Assistant-Stop": "local"})
                response = client.getresponse()
                if response.status != 202:
                    raise Busy("当前安装拒绝退出，请先暂停计划并核对进行中的提交")
            finally:
                client.close()
        if loaded:
            if mac_runtime._inspect(root) != (True, True):
                raise Busy("登录项已变化，未卸载")
            result = mac_runtime._launchctl("bootout", f"gui/{os.getuid()}", str(mac_runtime.agent_path()))
            if result.returncode or mac_runtime._inspect(root) != (saved, False):
                raise Busy("未能确认后台监督已退出，请检查登录项")
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            state, _ = background_service.probe(root, port=port)
            if state == "free":
                return
            # 服务排空连接时可能先重置一次连接。这里只等待，绝不再发第二次退出请求。
            time.sleep(.2)
        raise Busy("未确认本服务退出，未强制终止进程")


def main():
    import background_service
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["stop", "check-start"])
    parser.add_argument("--port", type=int, default=background_service.PORT)
    parser.add_argument("--version")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    try:
        if args.action == "stop":
            stop(root, args.port)
            print("本安装已停止，登录配置保留。")
        else:
            with maintenance(root, shared=True):
                state, details = background_service.probe(root, port=args.port)
                if state == "ours" and details.get("version") == args.version:
                    return 10
                if state != "free":
                    raise Busy("端口被占用，无法确认是同一安装和版本")
        return 0
    except (OSError, ValueError, HTTPException) as exc:
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
