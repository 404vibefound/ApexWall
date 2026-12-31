"""Configuration, paths, theme palette, and HTTP headers for ApexWall."""

from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "ApexWall"
APP_VERSION = "1.0.0"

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


# Cyberpunk Command-Center Palette
THEME = {
    "bg_root": "#07070D",        # Deep obsidian base
    "bg_glass": "#0D0E17",       # Carbon HUD panel
    "bg_card": "#121422",        # Elevated tactical card
    "bg_card_hover": "#1A1D33",  # Card hover state
    "bg_input": "#090A12",       # Command input background
    "border_glass": "#23263E",   # Subtle carbon edge
    "border_neon": "#00F0FF",    # Electric Cyan highlight
    "accent_cyan": "#00F0FF",    # Electric Cyan
    "accent_cyan_hover": "#00C8D6",
    "accent_magenta": "#FF0055", # Cyber Magenta
    "accent_magenta_hover": "#D90048",
    "accent_violet": "#9D4EDD",  # Acid Purple
    "accent_violet_hover": "#8435C7",
    "text_primary": "#F8FAFC",   # Crisp HUD white
    "text_secondary": "#94A3B8", # Muted slate
    "text_muted": "#64748B",
    "success": "#00FF9D",
    "warning": "#FFB800",
    "error": "#FF0055",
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
