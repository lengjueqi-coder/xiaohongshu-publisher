"""Per-user LaunchAgent supervisor. Never replace or stop another service."""
from __future__ import annotations

import hashlib
import lifecycle
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import subprocess
import sys
import time

PORT = 5818


def identity(root):
    # /api/version 不泄露安装路径。不同安装目录即使版本相同也不共用调度器。
    return {"service": "xhs-assistant", "installation": hashlib.sha256(os.fsencode(root.resolve())).hexdigest(),
            "pid": os.getpid()}


def probe(root, expected_pid=None, *, port=None):
    """直连回环地址。不走代理、不跟随重定向，只有明确拒绝连接才算空闲。"""
    connection = HTTPConnection("127.0.0.1", PORT if port is None else port, timeout=2)
    try:
        try:
            connection.connect()
        except ConnectionRefusedError:
            return "free", {}
        connection.request("GET", "/api/version")
        response = connection.getresponse()
        if response.status != 200:
            return "occupied", {}
        data = json.loads(response.read(4096))
        local = identity(root)
        if (isinstance(data, dict) and data.get("ok") is True
                and all(data.get(k) == local[k] for k in ("service", "installation"))
                and type(data.get("pid")) is int and data["pid"] > 0
                and (expected_pid is None or data["pid"] == expected_pid)):
            return "ours", data
    except (HTTPException, OSError, ValueError):
        pass
    finally:
        connection.close()
    return "occupied", {}


def port_owner(root, expected_pid=None):
    return probe(root, expected_pid)[0]


def supervise_once(root):
    try:
        with lifecycle.maintenance(root, shared=True):
            owner = port_owner(root)
    except lifecycle.Busy:
        return "maintenance"
    if owner == "free":
        # server.py 先绑定 5818，再独占该安装目录的调度锁。竞争失败不会恢复或修改任务。
        subprocess.run([sys.executable, str(root / "app/server.py"), "--port", str(PORT)],
                       cwd=root, start_new_session=True)
    return owner


def main():
    root = Path(__file__).resolve().parents[1]
    previous = None
    while True:
        owner = supervise_once(root)
        if owner == "occupied" and previous != owner:
            print("5818 端口归属不明或由另一套软件使用，已停止尝试启动，等待端口空闲。", flush=True)
        previous = owner
        time.sleep(15)


if __name__ == "__main__":
    main()
