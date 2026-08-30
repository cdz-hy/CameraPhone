"""Compile-check and import smoke for lightweight desktop."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1] / "desktop"
sys.path.insert(0, str(ROOT))

def main() -> int:
    from camphone_desktop import protocol, native_vcam, usb_helper, receiver, settings
    assert protocol.pack_message(1, b"abc")[:4] == b"CPHS"
    assert native_vcam.HEADER_SIZE == 48
    print("modules OK")
    print("adb", usb_helper.find_adb())
    print("dll", native_vcam.find_dll())
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
