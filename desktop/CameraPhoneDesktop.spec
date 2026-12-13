# -*- mode: python ; coding: utf-8 -*-
from pathlib import Path

block_cipher = None
root = Path(SPECPATH)
desktop = root
guide = root / "GUIDE.html"
vcam_dll = root / "CameraPhoneVCam.dll"
if not vcam_dll.exists():
    vcam_dll = root.parent / "native" / "vcam" / "CameraPhoneVCam.dll"

datas = []
if guide.exists():
    datas.append((str(guide), "."))
if vcam_dll.exists():
    datas.append((str(vcam_dll), "."))
icon_ico = desktop / "camera.ico"
if icon_ico.exists():
    datas.append((str(icon_ico), "."))
icons_dir = desktop / "camphone_desktop" / "assets" / "icons"
if icons_dir.exists():
    datas.append((str(icons_dir), "camphone_desktop/assets/icons"))

# H.264 decoding shells out to ffmpeg. Bundle it so the EXE stays self-contained;
# h264_decoder.find_ffmpeg() looks for it in sys._MEIPASS and beside the EXE.
ffmpeg_exe = None
try:
    import imageio_ffmpeg
    ffmpeg_exe = Path(imageio_ffmpeg.get_ffmpeg_exe())
except Exception:
    ffmpeg_exe = None
if ffmpeg_exe is None or not ffmpeg_exe.exists():
    for cand in (root / "ffmpeg.exe", root.parent / "ffmpeg.exe"):
        if cand.exists():
            ffmpeg_exe = cand
            break
if ffmpeg_exe is not None and ffmpeg_exe.exists():
    datas.append((str(ffmpeg_exe), "."))

hiddenimports = [
    "customtkinter",
    "PIL._tkinter_finder",
    "camphone_desktop",
    "camphone_desktop.app",
    "camphone_desktop.icons",
    "camphone_desktop.receiver",
    "camphone_desktop.protocol",
    "camphone_desktop.settings",
    "camphone_desktop.native_vcam",
    "camphone_desktop.usb_helper",
    "camphone_desktop.virtual_cam",
    "camphone_desktop.h264_decoder",
]

excludes = [
    "cv2", "opencv", "matplotlib", "scipy", "pandas", "torch",
    "tensorflow", "IPython", "jupyter", "notebook", "pytest",
    "unittest", "pydoc", "doctest", "lib2to3", "test",
    "tkinter.test", "numpy", "numpy.f2py", "mkl", "mkl_fft",
    "PyQt5", "PyQt6", "PySide2", "PySide6", "PIL.ImageQt",
    "tornado", "zmq", "babel", "lxml", "cryptography", "win32com",
    # ffmpeg is shipped as a data file; pulling in imageio_ffmpeg would
    # duplicate the same binary a second time.
    "imageio_ffmpeg", "imageio",
]

a = Analysis(
    [str(desktop / "run_desktop.py")],
    pathex=[str(desktop)],
    binaries=[],
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)

# Strip accidental Intel MKL / OpenBLAS / Qt bloat if pulled in via Anaconda hooks.
_DROP_BIN_PREFIXES = ("mkl_", "libiomp", "libopenblas", "qt5", "qt6", "pyside", "pyqt")
a.binaries = [
    b for b in a.binaries
    if not Path(b[0]).name.lower().startswith(_DROP_BIN_PREFIXES)
]

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name="CameraPhoneDesktop",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    # UPX on an 84MB ffmpeg is slow and can corrupt it.
    upx_exclude=["ffmpeg.exe", "ffmpeg-win-x86_64-v7.1.exe"],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(desktop / "camera.ico") if (desktop / "camera.ico").exists() else None,
)
