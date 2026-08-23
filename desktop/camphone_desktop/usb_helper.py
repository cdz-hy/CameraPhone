"""USB helper: auto-detect phone and setup ADB forward without user typing commands."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path
from shutil import which
from typing import Optional


def find_adb() -> Optional[str]:
    found = which("adb")
    if found:
        return found
    candidates = [
        r"D:\Android Studio\Sdk\platform-tools\adb.exe",
        r"C:\Android\Sdk\platform-tools\adb.exe",
        str(Path.home() / "AppData/Local/Android/Sdk/platform-tools/adb.exe"),
        str(Path.home() / "scoop/apps/adb/current/adb.exe"),
        r"C:\ProgramData\chocolatey\bin\adb.exe",
    ]
    # bundled next to exe
    if getattr(__import__("sys"), "frozen", False):
        candidates.insert(0, str(Path(__import__("sys").executable).parent / "platform-tools" / "adb.exe"))
        candidates.insert(0, str(Path(__import__("sys").executable).parent / "adb.exe"))
    for c in candidates:
        if Path(c).exists():
            return c
    return None


def _run(cmd: list[str], timeout: float = 10.0) -> tuple[int, str]:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        out = (proc.stdout or "") + (proc.stderr or "")
        return proc.returncode, out.strip()
    except Exception as exc:  # noqa: BLE001
        return -1, str(exc)


def parse_devices(out: str) -> list[tuple[str, str]]:
    """Return list of (serial, state) from `adb devices` output."""
    result: list[tuple[str, str]] = []
    for line in out.splitlines():
        line = line.strip()
        if not line or line.startswith("List of devices") or line.startswith("*"):
            continue
        parts = line.split()
        if len(parts) >= 2:
            result.append((parts[0], parts[1]))
    return result


def list_devices() -> list[str]:
    adb = find_adb()
    if not adb:
        return []
    code, out = _run([adb, "devices"], timeout=8)
    if code != 0:
        return []
    return [serial for serial, state in parse_devices(out) if state == "device"]


def describe_device_problem(out: str) -> str:
    devices = parse_devices(out)
    if not devices:
        return (
            "没有发现手机。\n"
            "请检查：\n"
            "1. 数据线已插好（建议原装线/后置 USB 口）\n"
            "2. 手机已解锁\n"
            "3. 开发者选项 → USB 调试已打开\n"
            "4. 手机弹窗点「允许 USB 调试」"
        )
    states = {s for _, s in devices}
    if "unauthorized" in states:
        return "手机已连接但未授权 USB 调试。\n请解锁手机，在弹窗上点「允许」。"
    if "offline" in states:
        return "手机显示 offline。\n请重新插拔数据线，或重启手机上的 USB 调试。"
    if "device" not in states:
        return f"手机状态异常：{', '.join(f'{a}={b}' for a, b in devices)}\n请重新插拔数据线后重试。"
    return "没有发现可用手机。"


def _forward_exists(adb: str, device: str, host_port: int, device_port: int) -> bool:
    """True when `adb forward` already maps host:host_port -> device:device_port."""
    code, out = _run([adb, "-s", device, "forward", "--list"], timeout=8)
    if code != 0:
        return False
    local = f"tcp:{host_port}"
    remote = f"tcp:{device_port}"
    for line in out.splitlines():
        parts = line.strip().split()
        if len(parts) >= 3 and parts[1] == local and parts[2] == remote:
            return True
    return False


def _port_in_use_hint(out: str) -> bool:
    text = (out or "").lower()
    return (
        "address already in use" in text
        or "only one usage of each socket address" in text
        or "10048" in text
    )


def try_forward_one(adb: str, device: str, host_port: int, device_port: int) -> tuple[bool, str]:
    """Create forward host:host_port -> device:device_port (host listens, device serves)."""
    if _forward_exists(adb, device, host_port, device_port):
        return True, ""
    _run([adb, "-s", device, "forward", "--remove", f"tcp:{host_port}"], timeout=8)
    code, out = _run(
        [adb, "-s", device, "forward", f"tcp:{host_port}", f"tcp:{device_port}"]
    )
    if code == 0:
        return True, ""
    if _port_in_use_hint(out) and _forward_exists(adb, device, host_port, device_port):
        return True, ""
    return False, out or "forward_failed"


def forward_port(port: int, device_port: Optional[int] = None) -> tuple[bool, str, int]:
    """Set up adb forward host:host_port -> device:device_port.

    Returns (ok, detail, host_port_used).
    Phone server always listens on `device_port` (defaults to `port`); the PC
    client dials 127.0.0.1:host_port. When the host port is busy, fall back to
    another *host* port only.
    """
    device_port = int(device_port or port)
    adb = find_adb()
    if not adb:
        return False, "no_adb", port
    code, out = _run([adb, "devices"], timeout=8)
    if code != 0:
        return False, out or "adb_devices_failed", port
    devices = [serial for serial, state in parse_devices(out) if state == "device"]
    if not devices:
        return False, describe_device_problem(out), port
    device = devices[0]

    host_candidates = []
    for p in (port, 8899, 18888, port + 1):
        if p not in host_candidates and 1024 <= p <= 65535:
            host_candidates.append(p)

    last_err = ""
    for p in host_candidates:
        ok, err = try_forward_one(adb, device, p, device_port)
        if ok:
            return True, device, p
        last_err = err

    _run([adb, "kill-server"], timeout=10)
    _run([adb, "start-server"], timeout=15)
    devices = list_devices()
    if not devices:
        return False, describe_device_problem(_run([adb, "devices"], timeout=8)[1]), port
    device = devices[0]
    for p in host_candidates:
        ok, err = try_forward_one(adb, device, p, device_port)
        if ok:
            return True, device, p
        last_err = err

    return False, (
        f"本机端口占用或 forward 失败（尝试主机端口 {host_candidates} → 手机端口 {device_port}）。\n"
        f"{last_err}\n"
        f"请关闭占用端口的程序后重试。"
    ), port


def ensure_adb_server() -> tuple[bool, str]:
    """Start adb server and return (ok, serial_or_error_detail)."""
    adb = find_adb()
    if not adb:
        return False, "no_adb"
    _run([adb, "start-server"], timeout=15)
    code, out = _run([adb, "devices"], timeout=8)
    if code != 0:
        return False, out or "adb_devices_failed"
    devices = [serial for serial, state in parse_devices(out) if state == "device"]
    if devices:
        return True, devices[0]
    return False, describe_device_problem(out)


def forward_list() -> str:
    adb = find_adb()
    if not adb:
        return ""
    _, out = _run([adb, "forward", "--list"], timeout=8)
    return out
