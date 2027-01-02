"""
Only one process may write one record. The system releases the claim when a process ends, also after a crash.

Claims are per process: several desks inside one process share it.
"""

from __future__ import annotations

import hashlib
import os
import sys
import threading
import time

_held: dict[str, object] = {}
_lock = threading.Lock()


def _take(name: str) -> object | None:
    label = "TradeVex-" + hashlib.sha256(name.encode()).hexdigest()[:32]
    if sys.platform == "win32":
        import ctypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateMutexW.restype = ctypes.c_void_p
        kernel.CreateMutexW.argtypes = (ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p)
        ctypes.set_last_error(0)
        handle = kernel.CreateMutexW(None, False, f"Global\\{label}")
        if not handle:
            return None  # another user's process holds it
        if ctypes.get_last_error() == 183:  # it exists already
            kernel.CloseHandle(ctypes.c_void_p(handle))
            return None
        return lambda: kernel.CloseHandle(ctypes.c_void_p(handle))
    import fcntl
    import tempfile

    file = open(os.path.join(tempfile.gettempdir(), label), "w")  # noqa: SIM115  kept open as long as the claim
    try:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        file.close()
        return None
    return file.close


def claim(name: str) -> bool:
    """True if this process is now, or was already, the only one with this name."""
    name = os.path.normcase(name)
    with _lock:
        if name not in _held and (taken := _take(name)):
            _held[name] = taken
        return name in _held


def release(name: str) -> None:
    with _lock:
        if free := _held.pop(os.path.normcase(name), None):
            free()


def awake() -> float:
    """Seconds this computer has been awake. Time asleep must not look like a frozen program."""
    if sys.platform == "win32":
        import ctypes

        value = ctypes.c_ulonglong()
        if ctypes.WinDLL("kernel32").QueryUnbiasedInterruptTime(ctypes.byref(value)):
            return value.value / 1e7
    return time.monotonic()
