"""Window placement helpers (multi-monitor aware on Windows)."""
from __future__ import annotations

import sys
import tkinter as tk


def _monitor_work_area(anchor: tk.Misc) -> tuple[int, int, int, int]:
    """Return (left, top, right, bottom) of the work area of the monitor containing `anchor`.

    Uses the Win32 MonitorFromWindow API so dialogs open on the same monitor as the main
    window; falls back to the primary screen size on other platforms or on any failure.
    """
    if sys.platform == "win32":
        try:
            import ctypes  # noqa: PLC0415
            from ctypes import wintypes  # noqa: PLC0415

            class _MonitorInfo(ctypes.Structure):
                _fields_ = [
                    ("cbSize", wintypes.DWORD),
                    ("rcMonitor", wintypes.RECT),
                    ("rcWork", wintypes.RECT),
                    ("dwFlags", wintypes.DWORD),
                ]

            user32 = ctypes.windll.user32  # type: ignore[attr-defined]
            hwnd = int(anchor.winfo_toplevel().wm_frame(), 16)
            monitor = user32.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
            info = _MonitorInfo()
            info.cbSize = ctypes.sizeof(_MonitorInfo)
            if monitor and user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
                rc = info.rcWork
                return rc.left, rc.top, rc.right, rc.bottom
        except (OSError, AttributeError, ValueError, tk.TclError):
            pass
    return 0, 0, anchor.winfo_screenwidth(), anchor.winfo_screenheight()


def center_on_monitor(
    window: tk.Toplevel | tk.Tk,
    anchor: tk.Misc,
    width: int | None = None,
    height: int | None = None,
) -> None:
    """Centre `window` on the monitor showing `anchor`.

    When width/height are omitted the window keeps its natural (requested) size and only its
    position is set, so self-sizing dialogs aren't clipped if fonts change later.
    """
    left, top, right, bottom = _monitor_work_area(anchor)
    if width is None or height is None:
        window.update_idletasks()
        w = min(window.winfo_reqwidth(), right - left)
        h = min(window.winfo_reqheight(), bottom - top)
        x = left + (right - left - w) // 2
        y = top + (bottom - top - h) // 2
        window.geometry(f"+{x}+{y}")
        return
    width = min(width, right - left)
    height = min(height, bottom - top)
    x = left + (right - left - width) // 2
    y = top + (bottom - top - height) // 2
    window.geometry(f"{width}x{height}+{x}+{y}")
