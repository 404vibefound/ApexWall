"""Live Wallpaper 4K downloader (direct MP4 + yt-dlp + ffmpeg) and desktop playback."""

from __future__ import annotations

import ctypes
import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup

from .config import APPDATA_ROOT, DEFAULT_HEADERS, LIVE_DIR, ensure_directories
from .http_client import http_get

_NATIVE_VIDEO_PROC: subprocess.Popen[str] | None = None
_LIVE_PID_FILE = APPDATA_ROOT / "live_video.pid"


def find_lively_cli() -> str | None:
    """Locate livelycu.exe on PATH or in standard Lively Wallpaper install folders."""
    on_path = shutil.which("livelycu.exe") or shutil.which("livelycu")
    if on_path:
        return on_path

    candidates = [
        Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "Lively Wallpaper" / "livelycu.exe",
        Path("C:/Program Files/Lively Wallpaper/livelycu.exe"),
        Path("C:/Program Files (x86)/Lively Wallpaper/livelycu.exe"),
    ]
    for path in candidates:
        if path.exists():
            return str(path)
    return None


def _get_ffmpeg_path() -> str | None:
    on_path = shutil.which("ffmpeg")
    if on_path:
        return on_path
    try:
        import imageio_ffmpeg  # type: ignore

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def _extract_direct_mp4_from_page(page_url: str) -> str | None:
    """Scrape direct .mp4/.webm links from live wallpaper sites (MotionBGs, MoeWalls, DesktopHut, etc.)."""
    lower = page_url.lower()
    if lower.split("?")[0].endswith((".mp4", ".webm", ".mkv")):
        return page_url
    if any(d in lower for d in ("youtube.com", "youtu.be", "vimeo.com", "tiktok.com")):
        return None

    resp = http_get(page_url, headers=DEFAULT_HEADERS, timeout=15)
    if not resp.ok:
        return None

    ctype = (resp.headers.get("Content-Type") or "").lower()
    if ctype.startswith("video/"):
        return page_url

    html = resp.text
    soup = BeautifulSoup(html, "lxml")

    candidates: list[str] = []
    for tag in soup.select("video source[src], video[src], a[href*='.mp4'], a[download]"):
        val = tag.get("src") or tag.get("href") or ""
        if ".mp4" in val.lower() or ".webm" in val.lower():
            candidates.append(urljoin(page_url, val))

    # Regex fallback for inline JS/JSON mp4 URLs
    for match in re.findall(r'["\']((?:https?:)?//[^"\']+\.mp4[^"\']*|/[^"\']+\.mp4[^"\']*)["\']', html):
        candidates.append(urljoin(page_url, match))

    # Prefer 4K / 2160p / 1080p / download links over low-res 960x540 previews
    candidates.sort(
        key=lambda u: (
            "3840" in u or "2160" in u or "4k" in u.lower(),
            "1920" in u or "1080" in u or "download" in u.lower(),
            "960x" not in u and "preview" not in u.lower(),
        ),
        reverse=True,
    )
    return candidates[0] if candidates else None


def resolve_preview_url(page_or_video_url: str) -> str:
    """Resolve a playable MP4 or YouTube URL for fast preview."""
    if any(d in page_or_video_url.lower() for d in ("youtube.com", "youtu.be")):
        return page_or_video_url
    direct = _extract_direct_mp4_from_page(page_or_video_url)
    return direct or page_or_video_url


def extract_preview_frames(stream_url: str, max_frames: int = 8) -> list[bytes]:
    """Extract animated JPEG preview frames from an MP4/video stream using ffmpeg (no popup window)."""
    ffmpeg_exe = _get_ffmpeg_path()
    if not ffmpeg_exe:
        return []

    target_url = stream_url
    if "youtube.com" in stream_url or "youtu.be" in stream_url:
        try:
            import yt_dlp  # type: ignore

            with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True, "format": "best[height<=480]/worst"}) as ydl:
                info = ydl.extract_info(stream_url, download=False)
                target_url = (info or {}).get("url") or ""
        except Exception:
            return []

    if not target_url:
        return []

    cmd = [
        ffmpeg_exe,
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        "1",
        "-t",
        "4",
        "-i",
        target_url,
        "-vf",
        "fps=2,scale=310:-1",
        "-vframes",
        str(max_frames),
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "pipe:1",
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            timeout=12,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if proc.returncode != 0 or not proc.stdout:
            return []
        data = proc.stdout
        frames: list[bytes] = []
        start = 0
        while True:
            soi = data.find(b"\xff\xd8", start)
            if soi == -1:
                break
            eoi = data.find(b"\xff\xd9", soi + 2)
            if eoi == -1:
                break
            frames.append(data[soi : eoi + 2])
            start = eoi + 2
        return frames
    except Exception:
        return []


def download_live_video(url: str) -> Path:
    """Download the highest quality video loop (direct MP4 or yt-dlp 4K) into %APPDATA%/ApexWall/live/."""
    ensure_directories()

    # 1. Try direct MP4 / site MP4 extraction first (MotionBGs, MoeWalls, DesktopHut, Lullpane, Backiee)
    direct_mp4 = _extract_direct_mp4_from_page(url)
    if direct_mp4:
        short_hash = hashlib.sha256(direct_mp4.encode("utf-8", errors="ignore")).hexdigest()[:10]
        raw_name = Path(urlparse(direct_mp4).path).stem or "live_loop"
        safe_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", raw_name)[:45]
        out_path = LIVE_DIR / f"{safe_name}_{short_hash}.mp4"
        if out_path.exists() and out_path.stat().st_size > 100_000:
            return out_path
        r = http_get(direct_mp4, headers={**DEFAULT_HEADERS, "Referer": url}, timeout=60)
        if r.ok and len(r.content) > 50_000:
            out_path.write_bytes(r.content)
            return out_path

    # 2. Fallback to yt-dlp + ffmpeg for YouTube / streaming pages
    try:
        import yt_dlp  # type: ignore
    except ImportError as exc:
        raise RuntimeError("yt-dlp is not installed. Run: pip install yt-dlp") from exc

    ffmpeg_exe = _get_ffmpeg_path()
    out_template = str(LIVE_DIR / "%(title).60s_%(id)s.%(ext)s")

    fmt = (
        "bestvideo[ext=mp4]/bestvideo/best[ext=mp4]/best"
        if ffmpeg_exe
        else "best[ext=mp4]/best"
    )
    ydl_opts: dict = {
        "format": fmt,
        "outtmpl": out_template,
        "merge_output_format": "mp4",
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
    }
    if ffmpeg_exe:
        ydl_opts["ffmpeg_location"] = ffmpeg_exe
        ydl_opts["postprocessors"] = [{"key": "FFmpegVideoConvertor", "preferedformat": "mp4"}]

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        filename = ydl.prepare_filename(info)
        mp4_candidate = Path(filename).with_suffix(".mp4")
        if mp4_candidate.exists():
            return mp4_candidate
        return Path(filename)


def _kill_pid_tree(pid: int) -> None:
    """Terminate a process and all its WebView2 child processes silently."""
    try:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            capture_output=True,
            timeout=5,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
    except Exception:
        pass


def _cleanup_live_layer_windows() -> None:
    """Close any lingering ApexWall_LiveVideoLayer child window and repaint WorkerW/Progman."""
    try:
        user32 = ctypes.windll.user32
        WM_CLOSE = 0x0010
        SW_HIDE = 0
        progman = user32.FindWindowW("Progman", None)
        parents = [0]
        if progman:
            parents.append(progman)
            w = user32.FindWindowExW(progman, 0, "WorkerW", None)
            if w:
                parents.append(w)
        # Also scan top-level WorkerW windows
        prev = 0
        for _ in range(16):
            ww = user32.FindWindowExW(0, prev, "WorkerW", None)
            if not ww:
                break
            parents.append(ww)
            prev = ww

        for parent in parents:
            hwnd = user32.FindWindowExW(parent, 0, None, "ApexWall_LiveVideoLayer")
            if hwnd:
                user32.ShowWindow(hwnd, SW_HIDE)
                user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
            if parent:
                user32.InvalidateRect(parent, None, True)
    except Exception:
        pass


def stop_native_video_wallpaper() -> None:
    """Stop any running native ApexWall desktop video loop or Lively Wallpaper session."""
    global _NATIVE_VIDEO_PROC
    pids: set[int] = set()
    if _NATIVE_VIDEO_PROC is not None:
        if _NATIVE_VIDEO_PROC.poll() is None:
            pids.add(_NATIVE_VIDEO_PROC.pid)
        _NATIVE_VIDEO_PROC = None

    try:
        if _LIVE_PID_FILE.exists():
            raw = _LIVE_PID_FILE.read_text(encoding="utf-8").strip()
            if raw.isdigit():
                pids.add(int(raw))
            _LIVE_PID_FILE.unlink(missing_ok=True)
    except Exception:
        pass

    for pid in pids:
        _kill_pid_tree(pid)

    _cleanup_live_layer_windows()

    # Also close active Lively Wallpaper if Lively is installed
    cli = find_lively_cli()
    if cli:
        try:
            subprocess.run(
                [cli, "closewp", "--monitor", "-1"],
                capture_output=True,
                timeout=6,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
        except Exception:
            pass


def set_lively_wallpaper(video_path: Path | str) -> str:
    """Apply a video loop via Lively Wallpaper CLI if installed, or native WorkerW desktop layer."""
    global _NATIVE_VIDEO_PROC
    abs_path = str(Path(video_path).resolve())

    cli = find_lively_cli()
    if cli:
        stop_native_video_wallpaper()
        proc = subprocess.run(
            [cli, "setwp", "--file", abs_path],
            capture_output=True,
            text=True,
            timeout=20,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        if proc.returncode != 0:
            raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or "livelycu.exe failed.")
        return f"Lively Wallpaper updated (4K Loop): {abs_path}"

    stop_native_video_wallpaper()
    cmd = (
        [sys.executable, "--video-player", abs_path]
        if getattr(sys, "frozen", False)
        else [sys.executable, "-m", "apexwall.video_player", abs_path]
    )
    _NATIVE_VIDEO_PROC = subprocess.Popen(
        cmd,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    try:
        ensure_directories()
        _LIVE_PID_FILE.write_text(str(_NATIVE_VIDEO_PROC.pid), encoding="utf-8")
    except Exception:
        pass
    return f"Desktop 4K Live Wallpaper active: {Path(abs_path).name}"
