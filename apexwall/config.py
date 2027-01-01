"""Configuration, paths, theme palette, and HTTP headers for ApexWall."""

from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "ApexWall"
APP_VERSION = "2.4.0"

# Storage directories inside %APPDATA%/ApexWall
APPDATA_ROOT = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / APP_NAME
WALLPAPERS_DIR = APPDATA_ROOT / "wallpapers"
LIVE_DIR = APPDATA_ROOT / "live"
THUMBNAILS_DIR = APPDATA_ROOT / "thumbnails"
HISTORY_FILE = APPDATA_ROOT / "history.json"


def ensure_directories() -> None:
    """Create application data directories if they do not exist."""
    for folder in (APPDATA_ROOT, WALLPAPERS_DIR, LIVE_DIR, THUMBNAILS_DIR):
        folder.mkdir(parents=True, exist_ok=True)


# iOS-Inspired Liquid Glass Obsidian Palette
THEME = {
    "bg_root": "#060913",        # Deep atmospheric obsidian
    "bg_glass": "#0E1525",       # Frosted glass panel
    "bg_card": "#141D30",        # Elevated liquid glass card
    "bg_card_hover": "#1B2740",  # Specular hover lift
    "bg_input": "#0B101D",       # Deep glass search pill
    "border_glass": "#2D3D5A",   # Specular ice-rim border
    "border_neon": "#BAE6FD",    # Ice highlight rim
    "accent_cyan": "#0A84FF",    # System Blue primary
    "accent_cyan_hover": "#2E96FF",
    "accent_magenta": "#38BDF8", # Crystal Sky Ice
    "accent_magenta_hover": "#7DD3FC",
    "accent_violet": "#6366F1",  # Deep Indigo refraction
    "accent_violet_hover": "#818CF8",
    "text_primary": "#F8FAFC",   # Crisp off-white
    "text_secondary": "#CBD5E1", # Frosted slate
    "text_muted": "#64748B",
    "success": "#34D399",
    "warning": "#FBBF24",
    "error": "#FB7185",
}

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "DNT": "1",
    "Connection": "keep-alive",
    "Upgrade-Insecure-Requests": "1",
}

IMAGE_HEADERS = {
    "User-Agent": DEFAULT_HEADERS["User-Agent"],
    "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff", ".tif"}
VIDEO_EXTENSIONS = {".mp4", ".webm", ".mkv", ".mov", ".gif"}
VIDEO_HOST_DOMAINS = (
    "youtube.com",
    "youtu.be",
    "vimeo.com",
    "tiktok.com",
    "twitch.tv",
    "streamable.com",
    "gfycat.com",
    "redgifs.com",
)
