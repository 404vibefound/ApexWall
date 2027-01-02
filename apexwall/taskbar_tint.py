"""Native Windows 10/11 Translucent/Acrylic Taskbar tinting matched to the active wallpaper."""

from __future__ import annotations

import ctypes
import json
from ctypes import wintypes
from pathlib import Path
from typing import Iterable

from PIL import Image

WCA_ACCENT_POLICY = 19
ACCENT_DISABLED = 0
ACCENT_ENABLE_TRANSPARENTGRADIENT = 2
ACCENT_ENABLE_BLURBEHIND = 3
ACCENT_ENABLE_ACRYLICBLURBEHIND = 4


class ACCENT_POLICY(ctypes.Structure):
    _fields_ = [
        ("AccentState", ctypes.c_int),
        ("AccentFlags", ctypes.c_int),
        ("GradientColor", ctypes.c_uint32),
        ("AnimationId", ctypes.c_int),
    ]


class WINDOWCOMPOSITIONATTRIBDATA(ctypes.Structure):
    _fields_ = [
        ("Attribute", ctypes.c_int),
        ("Data", ctypes.POINTER(ACCENT_POLICY)),
        ("SizeOfData", ctypes.c_size_t),
    ]


def _get_taskbar_hwnds() -> list[int]:
    """Find primary (Shell_TrayWnd) and secondary monitor (Shell_SecondaryTrayWnd) taskbar handles."""
    hwnds: list[int] = []
    user32 = ctypes.windll.user32

    primary = user32.FindWindowW("Shell_TrayWnd", None)
    if primary:
        hwnds.append(primary)

    # Enumerate secondary monitor taskbars
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    buf = ctypes.create_unicode_buffer(64)

    def _cb(hwnd: int, _lparam: int) -> bool:
        user32.GetClassNameW(hwnd, buf, 64)
        if buf.value == "Shell_SecondaryTrayWnd":
            hwnds.append(hwnd)
        return True

    user32.EnumWindows(EnumWindowsProc(_cb), 0)
    return hwnds


def extract_taskbar_color(image_path: Path | str) -> tuple[int, int, int]:
    """Extract a balanced dominant RGB color from the bottom 12% of the wallpaper (behind the taskbar)."""
    with Image.open(image_path) as img:
        rgb = img.convert("RGB")
        top = max(0, int(rgb.height * 0.88))
        strip = rgb.crop((0, top, rgb.width, rgb.height)).resize((64, 12), Image.Resampling.BILINEAR)
        quant = strip.quantize(colors=4, method=Image.Quantize.MEDIANCUT)
        palette = quant.getpalette() or [12, 16, 28]
        # Pick the most vibrant/representative bucket, clamped so white taskbar icons remain crisp
        best = (palette[0], palette[1], palette[2])
        best_score = -1
        for i in range(0, min(len(palette), 12), 3):
            r, g, b = palette[i], palette[i + 1], palette[i + 2]
            sat = max(r, g, b) - min(r, g, b)
            lum = 0.299 * r + 0.587 * g + 0.114 * b
            # Prefer colorful yet dark-enough tones for high contrast
            score = sat * 1.4 - max(0, lum - 140) * 1.5
            if score > best_score:
                best_score = score
                best = (r, g, b)

        # Gently cap brightness so taskbar text/icons stay legible
        r, g, b = best
        lum = 0.299 * r + 0.587 * g + 0.114 * b
        if lum > 135:
            scale = 135.0 / lum
            r, g, b = int(r * scale), int(g * scale), int(b * scale)
        return max(0, min(255, r)), max(0, min(255, g)), max(0, min(255, b))


def _is_translucent_tb_running() -> bool:
    """Fast in-process check (no subprocess) for TranslucentTB.exe."""
    try:
        # TranslucentTB creates a hidden tray/message window class or can be checked via CreateToolhelp32Snapshot
        TH32CS_SNAPPROCESS = 0x00000002

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260),
            ]

        kernel32 = ctypes.windll.kernel32
        snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if snap == -1:
            return False
        try:
            pe = PROCESSENTRY32W()
            pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
            if not kernel32.Process32FirstW(snap, ctypes.byref(pe)):
                return False
            while True:
                if pe.szExeFile.lower() == "translucenttb.exe":
                    return True
                if not kernel32.Process32NextW(snap, ctypes.byref(pe)):
                    break
            return False
        finally:
            kernel32.CloseHandle(snap)
    except Exception:
        return False


def apply_translucent_taskbar(r: int = 0, g: int = 0, b: int = 0, alpha: int = 0x00) -> bool:
    """Apply built-in crystal-clear transparent taskbar on Windows 10/11 (no external app required)."""
    if _is_translucent_tb_running():
        return True

    user32 = ctypes.windll.user32
    dwmapi = getattr(ctypes.windll, "dwmapi", None)
    set_wca = getattr(user32, "SetWindowCompositionAttribute", None)
    if set_wca is None:
        return False

    # AccentState=2 (ACCENT_ENABLE_TRANSPARENTGRADIENT) with AccentFlags=0 (no border/seam)
    # and GradientColor=0x00000000 makes the taskbar fully transparent on Windows 10/11.
    abgr = ((alpha & 0xFF) << 24) | ((b & 0xFF) << 16) | ((g & 0xFF) << 8) | (r & 0xFF)
    policy = ACCENT_POLICY(
        AccentState=ACCENT_ENABLE_TRANSPARENTGRADIENT,
        AccentFlags=0,
        GradientColor=abgr,
        AnimationId=0,
    )
    data = WINDOWCOMPOSITIONATTRIBDATA(
        Attribute=WCA_ACCENT_POLICY,
        Data=ctypes.pointer(policy),
        SizeOfData=ctypes.sizeof(policy),
    )

    dwm_none = ctypes.c_int(1)  # DWMSBT_NONE
    dwm_color_none = ctypes.c_uint(0xFFFFFFFE)  # DWMWA_COLOR_NONE
    ok_any = False
    for hwnd in _get_taskbar_hwnds():
        if set_wca(hwnd, ctypes.byref(data)):
            ok_any = True
        if dwmapi is not None:
            try:
                dwmapi.DwmSetWindowAttribute(hwnd, 38, ctypes.byref(dwm_none), ctypes.sizeof(dwm_none))
                dwmapi.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(dwm_color_none), ctypes.sizeof(dwm_color_none))
            except Exception:
                pass

    _sync_translucent_tb_config(0, 0, 0, 0)
    return ok_any


def reset_translucent_taskbar() -> None:
    """Restore default Windows taskbar appearance."""
    user32 = ctypes.windll.user32
    set_wca = getattr(user32, "SetWindowCompositionAttribute", None)
    if set_wca is None:
        return

    policy = ACCENT_POLICY(AccentState=ACCENT_DISABLED, AccentFlags=0, GradientColor=0, AnimationId=0)
    data = WINDOWCOMPOSITIONATTRIBDATA(
        Attribute=WCA_ACCENT_POLICY,
        Data=ctypes.pointer(policy),
        SizeOfData=ctypes.sizeof(policy),
    )
    for hwnd in _get_taskbar_hwnds():
        set_wca(hwnd, ctypes.byref(data))


def _sync_translucent_tb_config(r: int, g: int, b: int, alpha: int) -> None:
    """If TranslucentTB Store/Portable config exists, sync its desktop accent color too."""
    import os

    hex_rgba = f"#{r:02X}{g:02X}{b:02X}{alpha:02X}"
    local_app = Path(os.environ.get("LOCALAPPDATA", ""))
    candidates: Iterable[Path] = list((local_app / "Packages").glob("*TranslucentTB*/LocalState/settings.json"))
    for cfg_path in candidates:
        try:
            cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(cfg, dict):
                desktop = cfg.setdefault("desktop_appearance", {})
                if isinstance(desktop, dict):
                    desktop["accent"] = "clear"
                    desktop["color"] = "#00000000"
                    cfg_path.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
        except Exception:
            pass
