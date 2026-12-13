"""Native CameraPhone virtual camera: NV12/BGR24 shared memory + DirectShow DLL registration."""
from __future__ import annotations

import ctypes
import hashlib
import math
import os
import shutil
import struct
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path
from typing import Optional

from PIL import Image

MAGIC = 0x50435643  # CVCP
HEADER_SIZE = 48
MAX_PIXELS = 1920 * 1080 * 3
MMF_NAME = "Local\\CameraPhoneVCam"
EVENT_NAME = "Local\\CameraPhoneVCamFrame"
DLL_NAME = "CameraPhoneVCam.dll"

FMT_BGR24 = 0
FMT_NV12 = 1

# DirectShow CLSID used by the native filter (matches CameraPhoneVCam.cpp).
VCAM_CLSID = "{C8E5A1B2-4D3F-4A9E-9C21-7F0B6D5E4A11}"
VIDEO_INPUT_CAT = "{860BB310-5D01-11d0-BD3B-00A0C911CE86}"
DSHOW_FILTER_CAT = "{083863F1-70DE-11D0-BD40-00A0C911CE86}"
VCAM_FRIENDLY = "CameraPhone Virtual Camera"

PAGE_READWRITE = 0x04
FILE_MAP_ALL_ACCESS = 0xF001F
EVENT_MODIFY_STATE = 0x0002
SYNCHRONIZE = 0x00100000
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR = 0x00000100
LOAD_LIBRARY_SEARCH_SYSTEM32 = 0x00000800
SEE_MASK_NOCLOSEPROCESS = 0x00000040
WAIT_OBJECT_0 = 0x00000000


class _SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("nLength", wintypes.DWORD),
        ("lpSecurityDescriptor", wintypes.LPVOID),
        ("bInheritHandle", wintypes.BOOL),
    ]


class _SHELLEXECUTEINFOW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("fMask", wintypes.ULONG),
        ("hwnd", wintypes.HWND),
        ("lpVerb", wintypes.LPCWSTR),
        ("lpFile", wintypes.LPCWSTR),
        ("lpParameters", wintypes.LPCWSTR),
        ("lpDirectory", wintypes.LPCWSTR),
        ("nShow", ctypes.c_int),
        ("hInstApp", wintypes.HINSTANCE),
        ("lpIDList", wintypes.LPVOID),
        ("lpClass", wintypes.LPCWSTR),
        ("hkeyClass", wintypes.HKEY),
        ("dwHotKey", wintypes.DWORD),
        ("hIconOrMonitor", wintypes.HANDLE),
        ("hProcess", wintypes.HANDLE),
    ]


# ---------------------------------------------------------------------------
# Fast C helper bindings from CameraPhoneVCam.dll (NV12 preview & transform)
# ---------------------------------------------------------------------------

_helper_lock = threading.Lock()
_helper_dll: Optional[ctypes.CDLL] = None
_helper_loaded_path: Optional[str] = None


def _get_helper_dll() -> Optional[ctypes.CDLL]:
    global _helper_dll, _helper_loaded_path
    if sys.platform != "win32":
        return None
    if _helper_dll is not None:
        return _helper_dll
    with _helper_lock:
        if _helper_dll is not None:
            return _helper_dll
        dll = find_dll()
        if not dll or not dll.exists():
            return None
        try:
            lib = ctypes.CDLL(str(dll))
            lib.cp_nv12_to_rgb24_resize.argtypes = [
                ctypes.c_char_p,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
            ]
            lib.cp_nv12_to_rgb24_resize.restype = None

            lib.cp_transform_nv12.argtypes = [
                ctypes.c_char_p,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_int,
            ]
            lib.cp_transform_nv12.restype = None
            _helper_dll = lib
            _helper_loaded_path = str(dll)
            return lib
        except Exception:
            return None


def nv12_to_rgb24_resize(
    nv12: bytes,
    sw: int,
    sh: int,
    dw: int,
    dh: int,
    rot_deg: int = 0,
    mirror: bool = False,
) -> Optional[bytes]:
    """Convert and scale NV12 directly to RGB24 bytes in native C (sub-millisecond preview)."""
    lib = _get_helper_dll()
    if (
        lib is None
        or sw < 2
        or sh < 2
        or dw < 1
        or dh < 1
        or sw > 4096
        or sh > 4096
        or dw > 4096
        or dh > 4096
        or (sw & 1)
        or (sh & 1)
    ):
        return None
    need = sw * sh * 3 // 2
    if len(nv12) < need:
        return None
    out = ctypes.create_string_buffer(dw * dh * 3)
    lib.cp_nv12_to_rgb24_resize(
        nv12,
        int(sw),
        int(sh),
        ctypes.byref(out),
        int(dw),
        int(dh),
        int(rot_deg),
        1 if mirror else 0,
    )
    return out.raw


def transform_nv12(
    nv12: bytes,
    sw: int,
    sh: int,
    rot_deg: int = 0,
    mirror: bool = False,
) -> Optional[tuple[bytes, int, int]]:
    """Rotate (0/90/180/270 CW) and/or horizontally mirror an NV12 frame in native C."""
    rot = ((int(rot_deg) % 360) + 360) % 360
    if sw < 2 or sh < 2 or sw > 4096 or sh > 4096 or (sw & 1) or (sh & 1):
        return None
    need = sw * sh * 3 // 2
    if len(nv12) < need:
        return None
    if rot == 0 and not mirror:
        return nv12, sw, sh
    lib = _get_helper_dll()
    if lib is None:
        return None
    dw, dh = (sh, sw) if rot in (90, 270) else (sw, sh)
    out = ctypes.create_string_buffer(dw * dh * 3 // 2)
    lib.cp_transform_nv12(
        nv12,
        int(sw),
        int(sh),
        ctypes.byref(out),
        rot,
        1 if mirror else 0,
    )
    return out.raw, dw, dh


# ---------------------------------------------------------------------------
# DLL discovery, SHA-256 persistence, clean-PATH load test
# ---------------------------------------------------------------------------

def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _dll_candidates() -> list[Path]:
    here = Path(__file__).resolve()
    roots = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        roots.append(Path(sys._MEIPASS))
        roots.append(Path(sys.executable).parent)
    roots.append(here.parents[1])
    roots.append(here.parents[2])
    roots.append(here.parents[2] / "native" / "vcam")
    out = []
    for r in roots:
        out.append(r / DLL_NAME)
        out.append(r / "native" / "vcam" / DLL_NAME)
        out.append(r / "vcam" / DLL_NAME)
    seen = set()
    uniq = []
    for p in out:
        rp = str(p.resolve()) if p.exists() else str(p)
        if rp not in seen:
            seen.add(rp)
            uniq.append(p)
    return uniq


def _cleanup_old_dlls(target_dir: Path) -> None:
    try:
        for old in target_dir.glob("CameraPhoneVCam.*.old"):
            try:
                old.unlink()
            except OSError:
                pass
    except Exception:
        pass


def _persist(dll: Path) -> Path:
    """
    Copy the DLL somewhere that outlives this process.

    PyInstaller onefile unpacks to %TEMP%\\_MEIxxxxxx and deletes that folder on
    exit, so registering the path we found there leaves the DirectShow filter
    pointing at a DLL that no longer exists -- and the folder name changes every
    run anyway. OBS then shows a camera that never produces a picture.
    """
    target_dir = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "CameraPhone"
    target = target_dir / DLL_NAME
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        _cleanup_old_dlls(target_dir)
        if target.exists():
            try:
                if target.resolve() == dll.resolve():
                    return target
            except OSError:
                pass
            try:
                if (
                    target.stat().st_size == dll.stat().st_size
                    and _sha256(target) == _sha256(dll)
                ):
                    return target
            except OSError:
                pass
            # Renaming an open DLL succeeds on Windows where overwriting fails.
            old = target.with_suffix(f".{int(time.time())}.old")
            try:
                target.rename(old)
            except Exception:
                pass
        shutil.copy2(dll, target)
        return target
    except Exception:
        return target if target.exists() else dll


def find_dll() -> Optional[Path]:
    for p in _dll_candidates():
        if p.exists():
            # Always persist frozen builds; from source, return stable path.
            return _persist(p) if getattr(sys, "frozen", False) else p
    return None


def check_dll_loadable(dll: Path) -> tuple[bool, str]:
    """Verify DLL loads under clean Windows System32 search rules (same as OBS/WeChat)."""
    if sys.platform != "win32":
        return False, "非 Windows 平台"
    if not dll.exists():
        return False, f"DLL 不存在: {dll}"
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.LoadLibraryExW.argtypes = [wintypes.LPCWSTR, wintypes.HANDLE, wintypes.DWORD]
        k32.LoadLibraryExW.restype = wintypes.HMODULE
        k32.FreeLibrary.argtypes = [wintypes.HMODULE]
        k32.FreeLibrary.restype = wintypes.BOOL
        flags = LOAD_LIBRARY_SEARCH_DLL_LOAD_DIR | LOAD_LIBRARY_SEARCH_SYSTEM32
        mod = k32.LoadLibraryExW(str(dll.resolve()), None, flags)
        if not mod:
            err = ctypes.get_last_error()
            return False, f"无法在纯净环境加载 DLL（错误码 {err}，可能缺少运行库）"
        k32.FreeLibrary(mod)
        return True, "纯净环境加载通过"
    except Exception as exc:
        return False, f"DLL 检测异常: {exc}"


# ---------------------------------------------------------------------------
# Cross-integrity security descriptor + Shared Memory + Named Event
# ---------------------------------------------------------------------------

def _current_user_sid() -> Optional[str]:
    """Resolve current process user's Windows SID string (S-1-5-21-...)."""
    if sys.platform != "win32":
        return None
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
        kernel32.LocalFree.restype = wintypes.HLOCAL
        advapi32.OpenProcessToken.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.HANDLE),
        ]
        advapi32.OpenProcessToken.restype = wintypes.BOOL
        advapi32.GetTokenInformation.argtypes = [
            wintypes.HANDLE,
            ctypes.c_int,
            wintypes.LPVOID,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD),
        ]
        advapi32.GetTokenInformation.restype = wintypes.BOOL
        advapi32.ConvertSidToStringSidW.argtypes = [
            wintypes.LPVOID,
            ctypes.POINTER(wintypes.LPWSTR),
        ]
        advapi32.ConvertSidToStringSidW.restype = wintypes.BOOL

        tok = wintypes.HANDLE()
        if not advapi32.OpenProcessToken(kernel32.GetCurrentProcess(), 0x0008, ctypes.byref(tok)):
            return None
        try:
            need = wintypes.DWORD(0)
            advapi32.GetTokenInformation(tok, 1, None, 0, ctypes.byref(need))
            if not need.value or need.value > 4096:
                return None
            buf = ctypes.create_string_buffer(need.value)
            if not advapi32.GetTokenInformation(tok, 1, ctypes.byref(buf), need.value, ctypes.byref(need)):
                return None
            sid_ptr = ctypes.cast(buf, ctypes.POINTER(wintypes.LPVOID))[0]
            sid_w = wintypes.LPWSTR()
            if advapi32.ConvertSidToStringSidW(sid_ptr, ctypes.byref(sid_w)) and sid_w.value:
                res = str(sid_w.value)
                kernel32.LocalFree(sid_w)
                return res
        finally:
            kernel32.CloseHandle(tok)
    except Exception:
        pass
    return None


def _open_sddl_sa(for_event: bool = False) -> Optional[_SECURITY_ATTRIBUTES]:
    """Least-privilege cross-integrity SDDL: Writer-only RW, Everyone Read/Sync-only.

    Previously `D:(A;;GA;;;WD)S:(ML;;NW;;;LW)` granted Everyone (`WD`) full write access,
    letting any untrusted process overwrite/spoof virtual camera frames. Now only SYSTEM,
    Administrators, and the current Desktop user SID receive GA; readers (OBS / browsers /
    AppContainer) receive read-only (`FR`) on the mapping and `SYNCHRONIZE` on the event.
    """
    if sys.platform != "win32":
        return None
    user_sid = _current_user_sid()
    if not user_sid:
        return None
    sddl = (
        f"D:(A;;GA;;;SY)(A;;GA;;;BA)(A;;GA;;;{user_sid})"
        f"(A;;0x00100000;;;WD)(A;;0x00100000;;;AC)S:(ML;;NW;;;LW)"
        if for_event
        else f"D:(A;;GA;;;SY)(A;;GA;;;BA)(A;;GA;;;{user_sid})"
             f"(A;;FR;;;WD)(A;;FR;;;AC)S:(ML;;NW;;;LW)"
    )
    try:
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
            wintypes.LPCWSTR,
            wintypes.DWORD,
            ctypes.POINTER(wintypes.LPVOID),
            ctypes.POINTER(wintypes.ULONG),
        ]
        advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.restype = wintypes.BOOL
        kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
        kernel32.LocalFree.restype = wintypes.HLOCAL

        psd = wintypes.LPVOID()
        if advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(
            sddl, 1, ctypes.byref(psd), None
        ) and psd.value:
            sa = _SECURITY_ATTRIBUTES()
            sa.nLength = ctypes.sizeof(_SECURITY_ATTRIBUTES)
            sa.lpSecurityDescriptor = psd
            sa.bInheritHandle = False
            sa._local_free = kernel32.LocalFree  # type: ignore[attr-defined]
            sa._psd = psd  # type: ignore[attr-defined]
            return sa
    except Exception:
        pass
    return None


def _free_sa(sa: Optional[_SECURITY_ATTRIBUTES]) -> None:
    if sa is None:
        return
    free_fn = getattr(sa, "_local_free", None)
    psd = getattr(sa, "_psd", None)
    if free_fn is not None and psd is not None and psd.value:
        try:
            free_fn(psd)
            sa._psd = None  # type: ignore[attr-defined]
        except Exception:
            pass


class _WinMMF:
    """CreateFileMappingW + MapViewOfFile + Named Frame Event with least-privilege ACL."""

    def __init__(self, name: str, size: int) -> None:
        self._size = size
        self._handle = None
        self._ptr = None
        self._event = None
        self._closed = True
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._declare_signatures()
        sa_mmf = _open_sddl_sa(for_event=False)
        sa_ev = _open_sddl_sa(for_event=True)
        sa_mmf_ptr = ctypes.byref(sa_mmf) if sa_mmf is not None else None
        sa_ev_ptr = ctypes.byref(sa_ev) if sa_ev is not None else None
        try:
            handle = self._kernel32.CreateFileMappingW(
                INVALID_HANDLE_VALUE,
                sa_mmf_ptr,
                PAGE_READWRITE,
                0,
                size,
                name,
            )
            if not handle:
                raise OSError(f"CreateFileMappingW failed: {ctypes.get_last_error()}")
            self._handle = handle
            ptr = self._kernel32.MapViewOfFile(handle, FILE_MAP_ALL_ACCESS, 0, 0, size)
            if not ptr:
                self._kernel32.CloseHandle(handle)
                self._handle = None
                raise OSError(f"MapViewOfFile failed: {ctypes.get_last_error()}")
            self._ptr = ptr

            # Auto-reset named event to wake DirectShow pin with sub-millisecond latency.
            ev = self._kernel32.CreateEventW(sa_ev_ptr, False, False, EVENT_NAME)
            if not ev:
                ev = self._kernel32.OpenEventW(EVENT_MODIFY_STATE | SYNCHRONIZE, False, EVENT_NAME)
            self._event = ev or None
            self._closed = False
        finally:
            _free_sa(sa_mmf)
            _free_sa(sa_ev)

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    def _declare_signatures(self) -> None:
        """
        Declare every entry point we call.

        Without argtypes ctypes passes ints as 32-bit C ints, so
        INVALID_HANDLE_VALUE (0xFFFFFFFFFFFFFFFF) overflows. Worse, without
        restype the returned 64-bit pointer is truncated to 32 bits and we
        would write the frame into a bogus address.
        """
        k = self._kernel32
        k.CreateFileMappingW.argtypes = [
            wintypes.HANDLE,
            ctypes.POINTER(_SECURITY_ATTRIBUTES),
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.LPCWSTR,
        ]
        k.CreateFileMappingW.restype = wintypes.HANDLE

        k.MapViewOfFile.argtypes = [
            wintypes.HANDLE,
            wintypes.DWORD,
            wintypes.DWORD,
            wintypes.DWORD,
            ctypes.c_size_t,
        ]
        k.MapViewOfFile.restype = wintypes.LPVOID

        k.UnmapViewOfFile.argtypes = [wintypes.LPVOID]
        k.UnmapViewOfFile.restype = wintypes.BOOL

        k.CloseHandle.argtypes = [wintypes.HANDLE]
        k.CloseHandle.restype = wintypes.BOOL

        k.CreateEventW.argtypes = [
            ctypes.POINTER(_SECURITY_ATTRIBUTES),
            wintypes.BOOL,
            wintypes.BOOL,
            wintypes.LPCWSTR,
        ]
        k.CreateEventW.restype = wintypes.HANDLE

        k.OpenEventW.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.LPCWSTR]
        k.OpenEventW.restype = wintypes.HANDLE

        k.SetEvent.argtypes = [wintypes.HANDLE]
        k.SetEvent.restype = wintypes.BOOL

    def write_at(self, offset: int, data: bytes) -> None:
        if self._closed or not data or self._ptr is None:
            return
        n = len(data)
        if offset < 0 or offset + n > self._size:
            raise ValueError(f"MMF write out of bounds: offset={offset} len={n} size={self._size}")
        ctypes.memmove(self._ptr + offset, data, n)

    def signal_frame(self) -> None:
        if self._closed or not self._event:
            return
        try:
            self._kernel32.SetEvent(self._event)
        except Exception:
            pass

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        if self._event:
            try:
                self._kernel32.CloseHandle(self._event)
            except Exception:
                pass
            self._event = None
        if self._ptr:
            try:
                self._kernel32.UnmapViewOfFile(self._ptr)
            except Exception:
                pass
            self._ptr = None
        if self._handle:
            try:
                self._kernel32.CloseHandle(self._handle)
            except Exception:
                pass
            self._handle = None


# ---------------------------------------------------------------------------
# Native Virtual Camera Controller
# ---------------------------------------------------------------------------

class NativeVirtualCamera:
    """Writes NV12 (fast path) or BGR24 frames into shared memory for CameraPhoneVCam.dll."""

    def __init__(self) -> None:
        self._mmf: Optional[_WinMMF] = None
        self._size = HEADER_SIZE + MAX_PIXELS
        self._enabled = False
        self._width = 1280
        self._height = 720
        self._fps = 30
        self._seq = 0
        self._last_frame: Optional[bytes] = None
        self._last_format: int = FMT_BGR24
        self._lock = threading.Lock()
        self.last_error = ""
        self.backend_name = "CameraPhone Virtual Camera"
        self.backend_hint = ""
        self.dll_path: Optional[Path] = None
        self.registered = False
        self.hklm_registered = False
        self.dll_loadable = False

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def size(self) -> tuple[int, int]:
        """Resolution the filter is currently publishing."""
        return self._width, self._height

    @property
    def active_format(self) -> str:
        return "NV12" if self._last_format == FMT_NV12 else "BGR24"

    def check_registration_status(self) -> dict:
        """Truthfully inspect HKCU, HKLM, FilterData, and clean-PATH DLL loadability."""
        dll = self.dll_path or find_dll()
        dll_str = str(dll.resolve()) if (dll and dll.exists()) else ""
        load_ok, load_msg = check_dll_loadable(dll) if dll else (False, "未找到 DLL")

        hkcu_dll = self._read_inproc_path("HKCU")
        hklm_dll = self._read_inproc_path("HKLM")
        hkcu_fd = self._read_filter_data_len("HKCU")
        hklm_fd = self._read_filter_data_len("HKLM")

        dll_hash = _sha256(dll) if (dll and dll.exists()) else ""

        def _path_matches(reg_path: str) -> bool:
            if not reg_path:
                return False
            rp = Path(reg_path)
            if not rp.exists():
                return False
            if not dll_str:
                return check_dll_loadable(rp)[0]
            try:
                if str(rp.resolve()).lower() == dll_str.lower():
                    return True
            except OSError:
                if reg_path.lower() == dll_str.lower():
                    return True
            # Registered persisted copy (e.g. %LOCALAPPDATA%\CameraPhone) is valid if identical binary.
            try:
                if (
                    dll is not None
                    and rp.stat().st_size == dll.stat().st_size
                    and _sha256(rp) == dll_hash
                    and check_dll_loadable(rp)[0]
                ):
                    return True
            except OSError:
                pass
            return False

        hkcu_ok = _path_matches(hkcu_dll) and hkcu_fd > 0 and load_ok
        hklm_ok = _path_matches(hklm_dll) and hklm_fd > 0 and load_ok
        if hklm_ok and hkcu_fd > 0 and hklm_fd != hkcu_fd:
            # Stale FilterData in HKLM (e.g. old v1.3.4 missing NV12)
            hklm_ok = False

        self.dll_loadable = load_ok
        self.hklm_registered = hklm_ok
        self.registered = hkcu_ok or hklm_ok

        if not load_ok:
            summary = f"组件加载异常：{load_msg}"
        elif hklm_ok:
            summary = "系统级就绪 (HKLM) — OBS / 直播姬 / 抖音 / 微信 / 腾讯会议 / 钉钉通用"
        elif hkcu_ok:
            summary = "当前用户已注册 (仅 HKCU) — 若 OBS 未显示，请点「管理员修复注册」"
        else:
            summary = "未注册虚拟摄像头 — 请点击「注册虚拟摄像头」"

        return {
            "hkcu_ok": hkcu_ok,
            "hklm_ok": hklm_ok,
            "dll_loadable": load_ok,
            "load_msg": load_msg,
            "dll_path": dll_str,
            "hkcu_dll": hkcu_dll,
            "hklm_dll": hklm_dll,
            "hkcu_fd": hkcu_fd,
            "hklm_fd": hklm_fd,
            "summary": summary,
        }

    def ensure_registered(self) -> tuple[bool, str]:
        dll = find_dll()
        if not dll:
            return False, "未找到摄像头组件 CameraPhoneVCam.dll"
        self.dll_path = dll
        load_ok, load_msg = check_dll_loadable(dll)
        self.dll_loadable = load_ok
        if not load_ok:
            return False, f"组件校验失败：{load_msg}（{dll}）"

        # regsvr32 runs C++ DllRegisterServer (registers CLSID + IFilterMapper2 + cleans stale entries).
        self._run_regsvr32(dll)
        self._write_com_tree(dll, hive="HKCU")
        self._write_com_tree(dll, hive="HKLM")
        self._propagate_filter_data()

        st = self.check_registration_status()
        if not self.registered:
            return False, (
                f"注册失败：无法写入 COM 注册表。请点击「管理员修复注册」后重试。"
                f"（DLL: {dll}）"
            )
        if st["hklm_ok"]:
            return True, (
                "虚拟摄像头已就绪（系统级 HKLM）\n"
                "在 OBS / 直播姬 / 抖音直播伴侣 / 腾讯会议 / 微信 / QQ / 钉钉 中选择 CameraPhone Virtual Camera"
            )
        return True, (
            "虚拟摄像头已注册（仅当前用户 HKCU）\n"
            "若以管理员运行的 OBS / 直播姬 未检测到设备，请点击「管理员修复注册」并重启目标软件"
        )

    def register_elevated(self) -> tuple[bool, str]:
        """Trigger UAC-elevated regsvr32 to write system-wide HKLM DirectShow registration."""
        if sys.platform != "win32":
            return False, "仅 Windows 支持虚拟摄像头注册"
        dll = find_dll()
        if not dll or not dll.exists():
            return False, "未找到 CameraPhoneVCam.dll"
        self.dll_path = dll
        load_ok, load_msg = check_dll_loadable(dll)
        if not load_ok:
            return False, f"DLL 加载检测未通过：{load_msg}"

        try:
            shell32 = ctypes.WinDLL("shell32", use_last_error=True)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            shell32.ShellExecuteExW.argtypes = [ctypes.POINTER(_SHELLEXECUTEINFOW)]
            shell32.ShellExecuteExW.restype = wintypes.BOOL
            kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
            kernel32.WaitForSingleObject.restype = wintypes.DWORD
            kernel32.GetExitCodeProcess.argtypes = [
                wintypes.HANDLE,
                ctypes.POINTER(wintypes.DWORD),
            ]
            kernel32.GetExitCodeProcess.restype = wintypes.BOOL
            kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
            kernel32.CloseHandle.restype = wintypes.BOOL

            sei = _SHELLEXECUTEINFOW()
            sei.cbSize = ctypes.sizeof(_SHELLEXECUTEINFOW)
            sei.fMask = SEE_MASK_NOCLOSEPROCESS
            sei.lpVerb = "runas"
            sei.lpFile = "regsvr32.exe"
            sei.lpParameters = f'/s "{dll.resolve()}"'
            sei.nShow = 0  # SW_HIDE

            ok = shell32.ShellExecuteExW(ctypes.byref(sei))
            if not ok:
                err = ctypes.get_last_error()
                if err == 1223:  # ERROR_CANCELLED
                    return False, "已取消管理员授权"
                return False, f"请求管理员权限失败（错误码 {err}）"

            exit_code = wintypes.DWORD(1)
            if sei.hProcess:
                kernel32.WaitForSingleObject(sei.hProcess, 15000)
                kernel32.GetExitCodeProcess(sei.hProcess, ctypes.byref(exit_code))
                kernel32.CloseHandle(sei.hProcess)

            # Sync HKCU as well so normal & elevated apps match identically.
            self._run_regsvr32(dll)
            self._propagate_filter_data()
            st = self.check_registration_status()
            if st["hklm_ok"]:
                return True, (
                    "系统级虚拟摄像头注册成功！(HKLM + HKCU 已同步)\n"
                    "请重启 OBS / 直播姬 / 抖音 / 会议软件，即可在设备列表看到 CameraPhone Virtual Camera"
                )
            return False, (
                f"管理员注册完成（退出码 {exit_code.value}），但 HKLM 校验未完全匹配："
                f"HKLM={st['hklm_dll'] or '无'} (FilterData={st['hklm_fd']}B)"
            )
        except Exception as exc:
            return False, f"管理员注册异常: {exc}"

    def _read_inproc_path(self, hive: str) -> str:
        if sys.platform != "win32":
            return ""
        try:
            import winreg
        except ImportError:
            return ""
        if hive == "HKLM":
            root = winreg.HKEY_LOCAL_MACHINE
            path = rf"SOFTWARE\Classes\CLSID\{VCAM_CLSID}\InprocServer32"
        else:
            root = winreg.HKEY_CURRENT_USER
            path = rf"Software\Classes\CLSID\{VCAM_CLSID}\InprocServer32"
        try:
            k = winreg.OpenKey(root, path)
            val, _ = winreg.QueryValueEx(k, None)
            winreg.CloseKey(k)
            return str(val or "")
        except OSError:
            return ""

    def _read_filter_data_len(self, hive: str) -> int:
        if sys.platform != "win32":
            return 0
        try:
            import winreg
        except ImportError:
            return 0
        cat = VIDEO_INPUT_CAT
        clsid = VCAM_CLSID
        if hive == "HKLM":
            root = winreg.HKEY_LOCAL_MACHINE
            path = rf"SOFTWARE\Classes\CLSID\{cat}\Instance\{clsid}"
        else:
            root = winreg.HKEY_CURRENT_USER
            path = rf"Software\Classes\CLSID\{cat}\Instance\{clsid}"
        try:
            k = winreg.OpenKey(root, path)
            data, _typ = winreg.QueryValueEx(k, "FilterData")
            winreg.CloseKey(k)
            return len(data) if isinstance(data, (bytes, bytearray)) else 0
        except OSError:
            return 0

    def _propagate_filter_data(self) -> None:
        if sys.platform != "win32":
            return
        try:
            import winreg
        except ImportError:
            return
        clsid = VCAM_CLSID
        cat = VIDEO_INPUT_CAT
        hkcu_path = rf"Software\Classes\CLSID\{cat}\Instance\{clsid}"
        hklm_path = rf"SOFTWARE\Classes\CLSID\{cat}\Instance\{clsid}"

        data = None
        # Prefer freshly written HKLM or HKCU FilterData generated by IFilterMapper2
        for root, p in (
            (winreg.HKEY_LOCAL_MACHINE, hklm_path),
            (winreg.HKEY_CURRENT_USER, hkcu_path),
        ):
            try:
                src = winreg.OpenKey(root, p)
                d, typ = winreg.QueryValueEx(src, "FilterData")
                winreg.CloseKey(src)
                if typ == winreg.REG_BINARY and d and (data is None or len(d) > len(data)):
                    data = d
            except OSError:
                pass

        if not data:
            return

        # Match OBS Virtual Camera: native bitness only, no fake DevicePath.
        for root, sub in (
            (winreg.HKEY_CURRENT_USER, hkcu_path),
            (winreg.HKEY_LOCAL_MACHINE, hklm_path),
        ):
            try:
                dst = winreg.CreateKeyEx(root, sub, 0, winreg.KEY_SET_VALUE)
                try:
                    winreg.SetValueEx(dst, "FilterData", 0, winreg.REG_BINARY, data)
                    try:
                        winreg.DeleteValue(dst, "DevicePath")
                    except OSError:
                        pass
                finally:
                    winreg.CloseKey(dst)
            except OSError:
                pass

    def _run_regsvr32(self, dll: Path) -> bool:
        try:
            proc = subprocess.run(
                ["regsvr32", "/s", str(dll)],
                capture_output=True,
                text=True,
                timeout=15,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            return proc.returncode == 0
        except Exception:
            return False

    def _write_com_tree(self, dll: Path, hive: str) -> bool:
        """Write native-bitness COM & VideoInputDeviceCategory entries (OBS standard)."""
        if sys.platform != "win32":
            return False
        try:
            import winreg
        except ImportError:
            return False

        if hive == "HKLM":
            root = winreg.HKEY_LOCAL_MACHINE
            prefix = r"SOFTWARE\Classes"
        else:
            root = winreg.HKEY_CURRENT_USER
            prefix = r"Software\Classes"

        path = str(dll.resolve())
        clsid = VCAM_CLSID
        cat = VIDEO_INPUT_CAT
        friendly = VCAM_FRIENDLY

        try:
            def set_sz(sub: str, name: Optional[str], value: str) -> None:
                key = winreg.CreateKeyEx(root, sub, 0, winreg.KEY_SET_VALUE)
                try:
                    winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)
                finally:
                    winreg.CloseKey(key)

            clsid_key = rf"{prefix}\CLSID\{clsid}"
            set_sz(clsid_key, None, friendly)
            set_sz(rf"{clsid_key}\InprocServer32", None, path)
            set_sz(rf"{clsid_key}\InprocServer32", "ThreadingModel", "Both")

            inst = rf"{prefix}\CLSID\{cat}\Instance\{clsid}"
            set_sz(inst, "CLSID", clsid)
            set_sz(inst, "FriendlyName", friendly)
            # Clean up any legacy fake DevicePath or LegacyAmFilterCategory entries.
            try:
                k = winreg.OpenKey(root, inst, 0, winreg.KEY_SET_VALUE)
                try:
                    winreg.DeleteValue(k, "DevicePath")
                except OSError:
                    pass
                finally:
                    winreg.CloseKey(k)
            except OSError:
                pass
            try:
                winreg.DeleteKey(root, rf"{prefix}\CLSID\{DSHOW_FILTER_CAT}\Instance\{clsid}")
            except OSError:
                pass
            return True
        except OSError:
            return False

    def start(self, width: int, height: int, fps: int) -> bool:
        width = max(16, int(width))
        height = max(16, int(height))
        # The mapping is one fixed size, so limit the pixel budget rather than
        # each axis. Clamping height to 1080 turned a portrait 720x1280 stream
        # into 720x1080 -- a silent aspect-ratio change.
        budget = MAX_PIXELS // 3
        if width * height > budget:
            shrink = math.sqrt(budget / float(width * height))
            width = max(16, int(width * shrink))
            height = max(16, int(height * shrink))
        # Keep even dimensions so NV12 chroma planes always align cleanly.
        width = max(16, width & ~1)
        height = max(16, height & ~1)
        fps = max(1, min(60, int(fps)))
        if not self.registered:
            ok, msg = self.ensure_registered()
            if not ok:
                self.last_error = msg
                self.backend_hint = msg
                return False
        if sys.platform != "win32":
            self.last_error = "当前系统暂不支持内置虚拟摄像头"
            return False

        with self._lock:
            try:
                if self._mmf is None:
                    self._mmf = _WinMMF(MMF_NAME, self._size)
                self._width = width
                self._height = height
                self._fps = fps
                self._seq = 0
                self._enabled = True
                # Immediate placeholder so OBS/会议 never show a dead black pin.
                self._write_placeholder_locked()
                self.backend_hint = "在 OBS / 直播姬 / 抖音 / 腾讯会议 / 微信 中选择 CameraPhone Virtual Camera"
                self.last_error = ""
                return True
            except Exception as exc:  # noqa: BLE001
                self.last_error = str(exc)
                self.backend_hint = f"创建共享内存失败: {exc}"
                self._enabled = False
                return False

    def _pack_header(self, frame_size: int, fmt: int = FMT_BGR24) -> bytes:
        stride = self._width if fmt == FMT_NV12 else self._width * 3
        pts_ms = int(time.monotonic() * 1000) & 0xFFFFFFFFFFFFFFFF
        return struct.pack(
            "<IIIIIIQQII",
            MAGIC,
            self._width,
            self._height,
            stride,
            fmt,
            self._fps,
            self._seq,
            pts_ms,
            frame_size,
            0,
        )

    def _publish_locked(self, payload: bytes, fmt: int) -> None:
        """Tear-free seqlock write + instant named-event wakeup to DirectShow pin."""
        if not self._mmf:
            return
        # Bump seq before writing pixels so any concurrent reader detects write-in-progress.
        self._seq += 1
        self._mmf.write_at(24, struct.pack("<Q", self._seq))
        self._mmf.write_at(HEADER_SIZE, payload)
        self._seq += 1
        self._mmf.write_at(0, self._pack_header(len(payload), fmt=fmt))
        self._mmf.signal_frame()
        self._last_frame = payload
        self._last_format = fmt

    def _write_placeholder_locked(self) -> None:
        if not self._mmf:
            return
        w, h = self._width, self._height
        # Dark studio slate-teal standby card with a mint center bar (BGR24).
        row = bytearray(w * 3)
        for x in range(w):
            i = x * 3
            row[i] = 38
            row[i + 1] = 44
            row[i + 2] = 34
        mid0, mid1 = w // 3, w * 2 // 3
        for x in range(mid0, mid1):
            i = x * 3
            row[i] = 129
            row[i + 1] = 185
            row[i + 2] = 16
        payload = bytes(row) * h
        self._publish_locked(payload, FMT_BGR24)

    def send(self, image_rgb: Image.Image) -> None:
        if not self._enabled or not self._mmf:
            return
        with self._lock:
            tw, th = self._width, self._height
            if image_rgb.size != (tw, th):
                image_rgb = image_rgb.resize((tw, th), Image.Resampling.BILINEAR)
            rgb = image_rgb.convert("RGB")
            payload = rgb.tobytes("raw", "BGR")
            self._publish_locked(payload, FMT_BGR24)

    def send_bgr(self, payload: bytes, width: int, height: int) -> bool:
        """Publish a frame that is already BGR24 at the published size."""
        if not self._enabled or not self._mmf:
            return False
        need = width * height * 3
        if need <= 0 or len(payload) < need:
            return False
        with self._lock:
            if (width, height) != (self._width, self._height):
                return False
            self._publish_locked(payload if len(payload) == need else payload[:need], FMT_BGR24)
            return True

    def send_nv12(self, payload: bytes, width: int, height: int) -> bool:
        """Zero-conversion NV12 fast path (1.5 bytes/px -> single memcpy in DirectShow)."""
        if not self._enabled or not self._mmf:
            return False
        need = width * height * 3 // 2
        if len(payload) < need:
            return False
        with self._lock:
            if (width, height) != (self._width, self._height):
                return False
            self._publish_locked(payload if len(payload) == need else payload[:need], FMT_NV12)
            return True

    def send_placeholder(self) -> None:
        if not self._enabled or not self._mmf:
            return
        with self._lock:
            self._write_placeholder_locked()

    def keepalive(self) -> None:
        """Rewrite last frame header & signal event so consumers never stall."""
        if not self._enabled or not self._mmf or not self._last_frame:
            return
        with self._lock:
            if not self._enabled or not self._last_frame:
                return
            # Bump by 2 so completed frame seq ALWAYS stays even for C++ seqlock readers.
            self._seq += 2
            self._mmf.write_at(0, self._pack_header(len(self._last_frame), fmt=self._last_format))
            self._mmf.signal_frame()

    def stop(self) -> None:
        with self._lock:
            self._enabled = False
            if self._mmf is not None:
                try:
                    # Clear magic so filter falls back to standby card.
                    self._mmf.write_at(0, struct.pack("<I", 0))
                    self._mmf.signal_frame()
                    self._mmf.close()
                except Exception:
                    pass
                self._mmf = None
            self._last_frame = None

    def unregister(self) -> None:
        dll = self.dll_path or find_dll()
        if not dll:
            return
        try:
            subprocess.run(
                ["regsvr32", "/u", "/s", str(dll)],
                capture_output=True,
                timeout=15,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
        except Exception:
            pass
        if sys.platform == "win32":
            self._delete_com_tree()
        self.registered = False
        self.hklm_registered = False

    def _delete_com_tree(self) -> None:
        try:
            import winreg
        except ImportError:
            return
        clsid = VCAM_CLSID
        paths = [
            (winreg.HKEY_CURRENT_USER, rf"Software\Classes\CLSID\{VIDEO_INPUT_CAT}\Instance\{clsid}"),
            (winreg.HKEY_CURRENT_USER, rf"Software\Classes\CLSID\{DSHOW_FILTER_CAT}\Instance\{clsid}"),
            (winreg.HKEY_CURRENT_USER, rf"Software\Classes\CLSID\{clsid}\InprocServer32"),
            (winreg.HKEY_CURRENT_USER, rf"Software\Classes\CLSID\{clsid}"),
            (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Classes\CLSID\{VIDEO_INPUT_CAT}\Instance\{clsid}"),
            (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Classes\CLSID\{DSHOW_FILTER_CAT}\Instance\{clsid}"),
            (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Classes\CLSID\{clsid}\InprocServer32"),
            (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Classes\CLSID\{clsid}"),
            (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Classes\WOW6432Node\CLSID\{VIDEO_INPUT_CAT}\Instance\{clsid}"),
            (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Classes\WOW6432Node\CLSID\{DSHOW_FILTER_CAT}\Instance\{clsid}"),
            (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Classes\WOW6432Node\CLSID\{clsid}\InprocServer32"),
            (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Classes\WOW6432Node\CLSID\{clsid}"),
        ]
        for root, sub in paths:
            try:
                winreg.DeleteKey(root, sub)
            except OSError:
                pass
