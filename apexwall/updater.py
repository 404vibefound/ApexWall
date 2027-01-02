"""Inbuilt standalone background auto-updater for ApexWall Desktop."""

from __future__ import annotations

import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .config import APPDATA_ROOT, APP_VERSION, DEFAULT_HEADERS
from .http_client import http_get

UPDATES_DIR = APPDATA_ROOT / "updates"
RELEASES_API = "https://api.github.com/repos/404vibefound/ApexWall/releases?per_page=15"


@dataclass
class DesktopUpdateInfo:
    latest_version: str
    download_url: str
    release_notes: str


def _parse_ver(ver: str) -> tuple[int, ...]:
    parts: list[int] = []
    for token in ver.lstrip("vV").split("."):
        digits = "".join(ch for ch in token if ch.isdigit())
        parts.append(int(digits) if digits else 0)
    return tuple(parts)


def is_newer_version(remote: str, current: str = APP_VERSION) -> bool:
    r = _parse_ver(remote)
    c = _parse_ver(current)
    max_len = max(len(r), len(c))
    r_pad = r + (0,) * (max_len - len(r))
    c_pad = c + (0,) * (max_len - len(c))
    return r_pad > c_pad


def cleanup_old_updates() -> None:
    """Delete leftover downloaded update EXEs and swap scripts."""
    try:
        if UPDATES_DIR.exists():
            for p in UPDATES_DIR.iterdir():
                try:
                    p.unlink(missing_ok=True)
                except Exception:
                    pass
            try:
                UPDATES_DIR.rmdir()
            except Exception:
                pass
    except Exception:
        pass


def check_for_update() -> DesktopUpdateInfo | None:
    """Check GitHub Releases for a newer release containing ApexWall.exe."""
    headers = dict(DEFAULT_HEADERS)
    headers["Accept"] = "application/vnd.github+json"
    headers["User-Agent"] = f"ApexWall-Desktop/{APP_VERSION}"

    resp = http_get(RELEASES_API, headers=headers, timeout=12)
    if not resp.ok:
        return None

    releases = resp.json()
    if not isinstance(releases, list):
        return None

    for rel in releases:
        tag = str(rel.get("tag_name") or "").lstrip("vV")
        if not tag or not is_newer_version(tag, APP_VERSION):
            continue
        for asset in rel.get("assets") or []:
            name = str(asset.get("name") or "")
            if name.lower() == "apexwall.exe":
                dl = str(asset.get("browser_download_url") or "")
                if dl:
                    return DesktopUpdateInfo(
                        latest_version=tag,
                        download_url=dl,
                        release_notes=str(rel.get("body") or "New desktop update available."),
                    )
    return None


def download_and_apply_update(
    download_url: str,
    on_progress: Callable[[float], None] | None = None,
) -> Path:
    """Download ApexWall.exe to %APPDATA%/ApexWall/updates and stage self-replacement."""
    cleanup_old_updates()
    UPDATES_DIR.mkdir(parents=True, exist_ok=True)
    staged_exe = UPDATES_DIR / "ApexWall_update.exe"

    headers = dict(DEFAULT_HEADERS)
    headers["User-Agent"] = f"ApexWall-Desktop/{APP_VERSION}"
    with http_get(download_url, headers=headers, stream=True, timeout=60) as resp:
        resp.raise_for_status()
        total = int(resp.headers.get("Content-Length") or 0)
        downloaded = 0
        last_pct = -1
        with open(staged_exe, "wb") as f:
            for chunk in resp.iter_content(chunk_size=262144):
                if not chunk:
                    continue
                f.write(chunk)
                downloaded += len(chunk)
                if on_progress and total > 0:
                    pct = int((downloaded / total) * 100)
                    if pct != last_pct and (pct % 2 == 0 or pct >= 100):
                        last_pct = pct
                        on_progress(min(1.0, downloaded / total))

    if getattr(sys, "frozen", False):
        current_exe = Path(sys.executable).resolve()
        swap_bat = UPDATES_DIR / "apply_update.bat"
        swap_bat.write_text(
            "@echo off\r\n"
            "setlocal\r\n"
            'set "_MEIPASS2="\r\n'
            'set "_PYI_APPLICATION_HOME_DIR="\r\n'
            'set "_PYI_PARENT_PROCESS_LEVEL="\r\n'
            'set "_PYI_ARCHIVE_FILE="\r\n'
            "set /a tries=0\r\n"
            ":waitloop\r\n"
            "ping 127.0.0.1 -n 2 >nul\r\n"
            f'move /y "{staged_exe}" "{current_exe}" >nul 2>&1\r\n'
            f'if exist "{staged_exe}" (\r\n'
            "  set /a tries+=1\r\n"
            "  if %tries% lss 25 goto waitloop\r\n"
            ")\r\n"
            "ping 127.0.0.1 -n 2 >nul\r\n"
            f'if exist "{current_exe}" start "" "{current_exe}"\r\n'
            'del "%~f0" >nul 2>&1\r\n',
            encoding="utf-8",
        )
        clean_env = os.environ.copy()
        for pyi_var in (
            "_MEIPASS2",
            "_PYI_APPLICATION_HOME_DIR",
            "_PYI_PARENT_PROCESS_LEVEL",
            "_PYI_ARCHIVE_FILE",
            "TCL_LIBRARY",
            "TK_LIBRARY",
        ):
            clean_env.pop(pyi_var, None)
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        subprocess.Popen(
            ["cmd", "/c", str(swap_bat)],
            env=clean_env,
            creationflags=creationflags,
            close_fds=True,
        )
    return staged_exe
