"""Persistent wallpaper history manager (%APPDATA%/ApexWall/history.json)."""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import HISTORY_FILE, ensure_directories


def load_history() -> list[dict[str, Any]]:
    """Load wallpaper history entries, newest first."""
    ensure_directories()
    if not HISTORY_FILE.exists():
        return []
    try:
        data = json.loads(HISTORY_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_history(entries: list[dict[str, Any]]) -> None:
    ensure_directories()
    HISTORY_FILE.write_text(json.dumps(entries, indent=2), encoding="utf-8")


def add_history_entry(
    *,
    title: str,
    source_url: str,
    image_url: str,
    local_path: str,
    thumb_path: str,
    width: int,
    height: int,
    file_size: int,
    format_name: str,
    media_type: str = "image",
) -> dict[str, Any]:
    """Add or update an entry at the top of the history list."""
    entries = load_history()
    # Deduplicate by local_path
    entries = [e for e in entries if e.get("local_path") != local_path]

    entry = {
        "id": uuid.uuid4().hex[:12],
        "title": title,
        "source_url": source_url,
        "image_url": image_url,
        "local_path": local_path,
        "thumb_path": thumb_path,
        "width": width,
        "height": height,
        "file_size": file_size,
        "format_name": format_name,
        "media_type": media_type,
        "applied_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }
    entries.insert(0, entry)
    save_history(entries[:60])
    return entry


def delete_history_entry(entry_id: str, delete_files: bool = True) -> list[dict[str, Any]]:
    """Remove an entry from history and optionally delete its local PNG & thumbnail."""
    entries = load_history()
    remaining: list[dict[str, Any]] = []
    for entry in entries:
        if entry.get("id") == entry_id:
            if delete_files:
                for key in ("local_path", "thumb_path"):
                    p = entry.get(key)
                    if p and Path(p).exists():
                        try:
                            Path(p).unlink()
                        except OSError:
                            pass
        else:
            remaining.append(entry)
    save_history(remaining)
    return remaining
