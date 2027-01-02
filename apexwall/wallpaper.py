"""Lossless PNG conversion, native physical-DPI fitting, and Windows wallpaper application."""

from __future__ import annotations

import ctypes
import hashlib
import io
import os
import re
import shutil
import subprocess
import winreg
from pathlib import Path

from PIL import Image, ImageFilter

from .config import THUMBNAILS_DIR, WALLPAPERS_DIR, ensure_directories

SPI_SETDESKWALLPAPER = 20
SPIF_UPDATEINIFILE = 0x01
SPIF_SENDCHANGE = 0x02


def get_physical_screen_size() -> tuple[int, int]:
    """Return exact physical pixel dimensions (e.g. 1920x1200) bypassing Windows DPI scaling."""
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass
    w = int(ctypes.windll.user32.GetSystemMetrics(0))
    h = int(ctypes.windll.user32.GetSystemMetrics(1))
    return (w, h) if w > 0 and h > 0 else (1920, 1080)


def _sanitize_filename(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" ._")
    return cleaned[:50] or "wallpaper"


def save_lossless_png(image_bytes: bytes, title: str, source_url: str) -> tuple[Path, Path]:
    """Fit image cleanly to native monitor resolution with Lanczos + crispness and save uncompressed PNG."""
    ensure_directories()
    short_hash = hashlib.sha256(source_url.encode("utf-8", errors="ignore")).hexdigest()[:10]
    stem = f"{_sanitize_filename(title)}_{short_hash}"

    png_path = WALLPAPERS_DIR / f"{stem}.png"
    thumb_path = THUMBNAILS_DIR / f"{stem}_thumb.png"

    target_w, target_h = get_physical_screen_size()

    with Image.open(io.BytesIO(image_bytes)) as img:
        rgb = img.convert("RGB")

        # Generate fast library thumbnail from original
        thumb = rgb.copy()
        thumb.thumbnail((420, 240), Image.Resampling.LANCZOS)
        thumb.save(thumb_path, format="PNG")

        # Preserve big original wallpapers at full native resolution (never crop or zoom/downscale)
        if rgb.width < target_w and rgb.height < target_h:
            src_ratio = rgb.width / rgb.height
            dst_ratio = target_w / target_h
            if abs(src_ratio - dst_ratio) > 0.01:
                if src_ratio > dst_ratio:
                    new_w = int(rgb.height * dst_ratio)
                    left = (rgb.width - new_w) // 2
                    rgb = rgb.crop((left, 0, left + new_w, rgb.height))
                else:
                    new_h = int(rgb.width / dst_ratio)
                    top = (rgb.height - new_h) // 2
                    rgb = rgb.crop((0, top, rgb.width, top + new_h))

            if rgb.size != (target_w, target_h):
                rgb = rgb.resize((target_w, target_h), Image.Resampling.LANCZOS)
                rgb = rgb.filter(ImageFilter.UnsharpMask(radius=0.9, percent=70, threshold=2))

        rgb.save(png_path, format="PNG", compress_level=0)

    return png_path, thumb_path


def configure_windows_desktop_registry() -> list[str]:
    """Set WallpaperStyle=10 (Fill detected screen), TileWallpaper=0, and JPEGImportQuality=100."""
    key_path = r"Control Panel\Desktop"
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_SET_VALUE) as key:
        winreg.SetValueEx(key, "WallpaperStyle", 0, winreg.REG_SZ, "10")
        winreg.SetValueEx(key, "TileWallpaper", 0, winreg.REG_SZ, "0")
        winreg.SetValueEx(key, "JPEGImportQuality", 0, winreg.REG_DWORD, 100)
    return ["Registry updated: WallpaperStyle=10 (Fill), TileWallpaper=0, JPEGImportQuality=100."]


def _clear_windows_wallpaper_cache() -> None:
    """Remove stale Windows TranscodedWallpaper cache so SystemParametersInfoW writes fresh 100% quality."""
    themes_dir = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Themes"
    transcoded = themes_dir / "TranscodedWallpaper"
    if transcoded.exists():
        try:
            transcoded.unlink()
        except OSError:
            pass
    cached_dir = themes_dir / "CachedFiles"
    if cached_dir.exists():
        shutil.rmtree(cached_dir, ignore_errors=True)


def apply_wallpaper(png_path: Path | str) -> list[str]:
    """Apply a local image file as the Windows desktop wallpaper."""
    from .live_wallpaper import stop_native_video_wallpaper

    stop_native_video_wallpaper()
    abs_path = str(Path(png_path).resolve())
    logs = configure_windows_desktop_registry()
    _clear_windows_wallpaper_cache()

    ok = ctypes.windll.user32.SystemParametersInfoW(
        SPI_SETDESKWALLPAPER,
        0,
        abs_path,
        SPIF_UPDATEINIFILE | SPIF_SENDCHANGE,
    )
    if not ok:
        raise ctypes.WinError()

    logs.append(f"Applied native-fitted lossless wallpaper: {abs_path}")
    return logs


def apply_lockscreen(image_path: Path | str) -> list[str]:
    """Set the Windows 10/11 Lock Screen image independently using WinRT LockScreen API."""
    abs_path = str(Path(image_path).resolve())
    escaped = abs_path.replace("'", "''")
    ps_script = (
        "Add-Type -AssemblyName System.Runtime.WindowsRuntime; "
        "$asTaskGeneric = ([System.WindowsRuntimeSystemExtensions].GetMethods() | "
        "Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and "
        "$_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' })[0]; "
        "$asTaskAction = ([System.WindowsRuntimeSystemExtensions].GetMethods() | "
        "Where-Object { $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and "
        "$_.GetParameters()[0].ParameterType.Name -eq 'IAsyncAction' })[0]; "
        "$null = [Windows.Storage.StorageFile, Windows.Storage, ContentType = WindowsRuntime]; "
        "$null = [Windows.System.UserProfile.LockScreen, Windows.System.UserProfile, ContentType = WindowsRuntime]; "
        f"$op = [Windows.Storage.StorageFile]::GetFileFromPathAsync('{escaped}'); "
        "$sf = $asTaskGeneric.MakeGenericMethod([Windows.Storage.StorageFile]).Invoke($null, @($op)).GetAwaiter().GetResult(); "
        "$act = [Windows.System.UserProfile.LockScreen]::SetImageFileAsync($sf); "
        "$asTaskAction.Invoke($null, @($act)).GetAwaiter().GetResult();"
    )
    proc = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", ps_script],
        capture_output=True,
        text=True,
        timeout=20,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
    )
    if proc.returncode != 0:
        err = proc.stderr.strip() or proc.stdout.strip() or f"Exit code {proc.returncode}"
        raise RuntimeError(f"Lock Screen update failed: {err}")
    return [f"Applied Windows Lock Screen wallpaper: {abs_path}"]
