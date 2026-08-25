"""Native CameraPhone virtual camera: shared memory + DirectShow DLL registration."""
from __future__ import annotations

import ctypes
import math
import os
import shutil
import struct
import subprocess
import sys
import threading
from ctypes import wintypes
from pathlib import Path
from typing import Optional

from PIL import Image

MAGIC = 0x50435643  # CVCP
HEADER_SIZE = 48
MAX_PIXELS = 1920 * 1080 * 3
MMF_NAME = "Local\\CameraPhoneVCam"
DLL_NAME = "CameraPhoneVCam.dll"

# DirectShow CLSID used by the native filter.
VCAM_CLSID = "{C8E5A1B2-4D3F-4A9E-9C21-7F0B6D5E4A11}"
VIDEO_INPUT_CAT = "{860BB310-5D01-11d0-BD3B-00A0C911CE86}"
DSHOW_FILTER_CAT = "{083863F1-70DE-11D0-BD40-00A0C911CE86}"
VCAM_FRIENDLY = "CameraPhone Virtual Camera"

PAGE_READWRITE = 0x04
FILE_MAP_ALL_ACCESS = 0xF001F
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value


class _SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [
        ("nLength", wintypes.DWORD),
        ("lpSecurityDescriptor", wintypes.LPVOID),
        ("bInheritHandle", wintypes.BOOL),
    ]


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
        if target.exists() and target.stat().st_size == dll.stat().st_size:
            return target
        target_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(dll, target)
        return target
    except Exception:
        # Usually the DLL is loaded by a COM consumer (OBS, 会议软件) and that
        # locks the file against overwriting. The stable copy is still the right
        # answer -- it is what those processes have open and what stays
        # registered. Falling back to the path we found would point the filter at
        # the unpacked folder this process deletes on exit, which is the exact
        # bug this function exists to prevent.
        return target if target.exists() else dll


def find_dll() -> Optional[Path]:
    for p in _dll_candidates():
        if p.exists():
            # Only a frozen build needs the copy; from source the path is stable.
            return _persist(p) if getattr(sys, "frozen", False) else p
    return None


def _null_dacl_sa() -> Optional[_SECURITY_ATTRIBUTES]:
    """SECURITY_ATTRIBUTES with NULL DACL so admin OBS can open the mapping."""
    if sys.platform != "win32":
        return None
    try:
        advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
        advapi32.InitializeSecurityDescriptor.argtypes = [
            wintypes.LPVOID, wintypes.DWORD
        ]
        advapi32.InitializeSecurityDescriptor.restype = wintypes.BOOL
        sd = ctypes.create_string_buffer(64)
        ok = advapi32.InitializeSecurityDescriptor(ctypes.byref(sd), 1)
        if not ok:
            return None
        # TRUE, pDacl=NULL, bDaclPresent=FALSE? Use present+NULL for full access.
        advapi32.SetSecurityDescriptorDacl.argtypes = [
            wintypes.LPVOID, wintypes.BOOL, wintypes.LPVOID, wintypes.BOOL
        ]
        if not advapi32.SetSecurityDescriptorDacl(ctypes.byref(sd), True, None, False):
            return None
        sa = _SECURITY_ATTRIBUTES()
        sa.nLength = ctypes.sizeof(_SECURITY_ATTRIBUTES)
        sa.lpSecurityDescriptor = ctypes.cast(sd, wintypes.LPVOID)
        sa.bInheritHandle = False
        # Keep buffer alive on the structure
        sa._sd = sd  # type: ignore[attr-defined]
        return sa
    except Exception:
        return None


class _WinMMF:
    """CreateFileMappingW + MapViewOfFile with Everyone access."""

    def __init__(self, name: str, size: int) -> None:
        self._size = size
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._declare_signatures()
        sa = _null_dacl_sa()
        sa_ptr = ctypes.byref(sa) if sa is not None else None
        self._sa = sa  # keep alive
        handle = self._kernel32.CreateFileMappingW(
            INVALID_HANDLE_VALUE,
            sa_ptr,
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
            raise OSError(f"MapViewOfFile failed: {ctypes.get_last_error()}")
        self._ptr = ptr
        self._closed = False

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

    def write_at(self, offset: int, data: bytes) -> None:
        if self._closed or not data:
            return
        ctypes.memmove(self._ptr + offset, data, len(data))

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self._kernel32.UnmapViewOfFile(self._ptr)
        except Exception:
            pass
        try:
            self._kernel32.CloseHandle(self._handle)
        except Exception:
            pass


class NativeVirtualCamera:
    """Writes BGR24 frames into shared memory consumed by CameraPhoneVCam.dll."""

    def __init__(self) -> None:
        self._mmf: Optional[_WinMMF] = None
        self._size = HEADER_SIZE + MAX_PIXELS
        self._enabled = False
        self._width = 1280
        self._height = 720
        self._fps = 30
        self._seq = 0
        self._last_bgr: Optional[bytes] = None
        self._lock = threading.Lock()
        self.last_error = ""
        self.backend_name = "CameraPhone Virtual Camera"
        self.backend_hint = ""
        self.dll_path: Optional[Path] = None
        self.registered = False
        self.hklm_registered = False

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def size(self) -> tuple[int, int]:
        """Resolution the filter is currently publishing."""
        return self._width, self._height

    def ensure_registered(self) -> tuple[bool, str]:
        dll = find_dll()
        if not dll:
            return False, "未找到摄像头组件 CameraPhoneVCam.dll"
        self.dll_path = dll
        regsvr_ok = self._run_regsvr32(dll)
        hklm_ok = self._write_com_tree(dll, hive="HKLM")
        hkcu_ok = self._write_com_tree(dll, hive="HKCU")
        # IFilterMapper2 (inside DllRegisterServer) writes FilterData under HKCU.
        # Elevated OBS only enumerates HKLM, so copy the blob across.
        self._propagate_filter_data()
        self.hklm_registered = hklm_ok
        self.registered = regsvr_ok or hklm_ok or hkcu_ok
        if not self.registered:
            return False, (
                f"注册失败：无法写入 COM 注册表。请右键「以管理员身份运行」本程序后重试。"
                f"（DLL: {dll}）"
            )
        hklm_fd = self._read_filter_data_len("HKLM")
        hkcu_fd = self._read_filter_data_len("HKCU")
        obs_hint = (
            "OBS：来源 → 添加 → 视频采集设备 → 设备选 CameraPhone Virtual Camera；"
            "若仍没有，请先退出 OBS，以管理员运行一次本程序再开 OBS"
        )
        if hklm_fd <= 0 or (hkcu_fd > 0 and hklm_fd != hkcu_fd):
            obs_hint += (
                f"\n系统级 FilterData：HKLM={hklm_fd}B / HKCU={hkcu_fd}B"
                "（不一致时 OBS 可能看不到，需管理员运行一次）"
            )
        if hklm_ok or regsvr_ok:
            return True, f"虚拟摄像头已注册（系统级）\n{obs_hint}"
        return True, f"虚拟摄像头已注册（当前用户）\n{obs_hint}"

    def _read_filter_data_len(self, hive: str) -> int:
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
        src_path = rf"Software\Classes\CLSID\{cat}\Instance\{clsid}"
        dst_path = rf"SOFTWARE\Classes\CLSID\{cat}\Instance\{clsid}"
        try:
            src = winreg.OpenKey(winreg.HKEY_CURRENT_USER, src_path)
            data, typ = winreg.QueryValueEx(src, "FilterData")
            winreg.CloseKey(src)
            if typ != winreg.REG_BINARY or not data:
                return
            dst = winreg.CreateKeyEx(
                winreg.HKEY_LOCAL_MACHINE, dst_path, 0, winreg.KEY_SET_VALUE
            )
            try:
                # Always overwrite: an older smaller blob in HKLM is why OBS
                # could still miss the device after a DLL upgrade.
                winreg.SetValueEx(dst, "FilterData", 0, winreg.REG_BINARY, data)
            finally:
                winreg.CloseKey(dst)
        except OSError as exc:
            self.last_error = f"FilterData 同步失败: {exc}"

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
        if sys.platform != "win32":
            return False
        try:
            import winreg
        except ImportError:
            return False

        if hive == "HKLM":
            root = winreg.HKEY_LOCAL_MACHINE
            base_prefix = r"SOFTWARE\Classes"
            wow_prefix = r"SOFTWARE\Classes\WOW6432Node"
        else:
            root = winreg.HKEY_CURRENT_USER
            base_prefix = r"Software\Classes"
            wow_prefix = None

        path = str(dll.resolve())
        clsid = VCAM_CLSID
        friendly = VCAM_FRIENDLY

        def write_branch(prefix: str) -> bool:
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
                inst = rf"{prefix}\CLSID\{VIDEO_INPUT_CAT}\Instance\{clsid}"
                set_sz(inst, "CLSID", clsid)
                set_sz(inst, "FriendlyName", friendly)
                ds = rf"{prefix}\CLSID\{DSHOW_FILTER_CAT}\Instance\{clsid}"
                set_sz(ds, "CLSID", clsid)
                set_sz(ds, "FriendlyName", friendly)
                return True
            except OSError:
                return False

        ok = write_branch(base_prefix)
        if wow_prefix:
            ok = write_branch(wow_prefix) or ok
        return ok

    def start(self, width: int, height: int, fps: int) -> bool:
        width = max(16, int(width))
        height = max(16, int(height))
        # The mapping is one fixed size, so limit the pixel budget rather than
        # each axis. Clamping height to 1080 turned a portrait 720x1280 stream
        # into 720x1080 -- a silent aspect-ratio change, and a size that never
        # matched the incoming frames.
        budget = MAX_PIXELS // 3
        if width * height > budget:
            shrink = math.sqrt(budget / float(width * height))
            width = max(16, int(width * shrink))
            height = max(16, int(height * shrink))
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
                self.backend_hint = "在腾讯会议 / OBS / 直播姬中选择 CameraPhone Virtual Camera"
                self.last_error = ""
                return True
            except Exception as exc:  # noqa: BLE001
                # Surface the real error: a generic "check your permissions" hint
                # hid a ctypes signature bug for an entire release.
                self.last_error = str(exc)
                self.backend_hint = f"创建共享内存失败: {exc}"
                self._enabled = False
                return False

    def _pack_header(self, frame_size: int) -> bytes:
        return struct.pack(
            "<IIIIIIQQII",
            MAGIC,
            self._width,
            self._height,
            self._width * 3,
            0,
            self._fps,
            self._seq,
            0,
            frame_size,
            0,
        )

    def _write_placeholder_locked(self) -> None:
        if not self._mmf:
            return
        w, h = self._width, self._height
        # Dark gray-green test card with a lighter center bar (BGR24).
        row = bytearray(w * 3)
        for x in range(w):
            i = x * 3
            row[i] = 48
            row[i + 1] = 64
            row[i + 2] = 56
        mid0, mid1 = w // 4, w * 3 // 4
        for x in range(mid0, mid1):
            i = x * 3
            row[i] = 90
            row[i + 1] = 180
            row[i + 2] = 160
        payload = bytes(row) * h
        self._seq += 1
        self._mmf.write_at(0, self._pack_header(len(payload)))
        self._mmf.write_at(HEADER_SIZE, payload)
        self._last_bgr = payload

    def send(self, image_rgb: Image.Image) -> None:
        if not self._enabled or not self._mmf:
            return
        with self._lock:
            tw, th = self._width, self._height
            if image_rgb.size != (tw, th):
                image_rgb = image_rgb.resize((tw, th), Image.Resampling.BILINEAR)
            rgb = image_rgb.convert("RGB")
            # PIL does the channel swap in C: ~2.5ms vs ~7.9ms for the
            # tobytes() + three stride slices + bytearray round trip (720p).
            payload = rgb.tobytes("raw", "BGR")
            self._seq += 1
            self._mmf.write_at(0, self._pack_header(len(payload)))
            self._mmf.write_at(HEADER_SIZE, payload)
            self._last_bgr = payload

    def send_bgr(self, payload: bytes, width: int, height: int) -> bool:
        """
        Publish a frame that is already BGR24 at the published size.

        The H.264 decoder hands frames over in exactly this layout, so routing
        them through a PIL image only to convert RGB back to BGR costs a
        full-frame copy plus a channel swap for nothing -- measured at 6-10ms per
        1080p frame, against a 33ms budget at 30fps. Returns False if the frame
        needs resizing, which the caller has to do.
        """
        if not self._enabled or not self._mmf:
            return False
        with self._lock:
            if (width, height) != (self._width, self._height):
                return False
            self._seq += 1
            self._mmf.write_at(0, self._pack_header(len(payload)))
            self._mmf.write_at(HEADER_SIZE, payload)
            self._last_bgr = payload
            return True

    def send_placeholder(self) -> None:
        if not self._enabled or not self._mmf:
            return
        with self._lock:
            self._write_placeholder_locked()

    def keepalive(self) -> None:
        """Rewrite last frame so seq advances even when the phone stalls."""
        if not self._enabled or not self._mmf or not self._last_bgr:
            return
        with self._lock:
            if not self._enabled or not self._last_bgr:
                return
            self._seq += 1
            self._mmf.write_at(0, self._pack_header(len(self._last_bgr)))
            self._mmf.write_at(HEADER_SIZE, self._last_bgr)

    def stop(self) -> None:
        with self._lock:
            self._enabled = False
            if self._mmf is not None:
                try:
                    # Clear magic so filter falls back to placeholder gray.
                    self._mmf.write_at(0, struct.pack("<I", 0))
                    self._mmf.close()
                except Exception:
                    pass
                self._mmf = None
            self._last_bgr = None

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
            (winreg.HKEY_CURRENT_USER, rf"Software\Classes\CLSID\{clsid}"),
            (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Classes\CLSID\{VIDEO_INPUT_CAT}\Instance\{clsid}"),
            (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Classes\CLSID\{DSHOW_FILTER_CAT}\Instance\{clsid}"),
            (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Classes\CLSID\{clsid}"),
            (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Classes\WOW6432Node\CLSID\{VIDEO_INPUT_CAT}\Instance\{clsid}"),
            (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Classes\WOW6432Node\CLSID\{DSHOW_FILTER_CAT}\Instance\{clsid}"),
            (winreg.HKEY_LOCAL_MACHINE, rf"SOFTWARE\Classes\WOW6432Node\CLSID\{clsid}"),
        ]
        for root, sub in paths:
            try:
                winreg.DeleteKey(root, sub)
            except OSError:
                pass
