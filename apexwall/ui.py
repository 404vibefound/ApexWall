"""Cyberpunk Command-Center CustomTkinter UI for ApexWall v2."""

from __future__ import annotations

import io
import json
import math
import os
import subprocess
import sys
import threading
import tkinter as tk
import tkinter.font as tkfont
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from tkinter import filedialog
from typing import Any

import customtkinter as ctk
from PIL import Image

from .config import APPDATA_ROOT, APP_NAME, APP_VERSION, DEFAULT_HEADERS, LIVE_DIR, THEME, WALLPAPERS_DIR, ensure_directories
from .extractor import ExtractionResult, extract_from_local_file, extract_from_url
from .history import add_history_entry, delete_history_entry, load_history
from .http_client import http_get
from .live_wallpaper import (
    download_live_video,
    extract_preview_frames,
    find_lively_cli,
    resolve_preview_url,
    set_lively_wallpaper,
    stop_native_video_wallpaper,
)
from .taskbar_tint import _is_translucent_tb_running, apply_translucent_taskbar, extract_taskbar_color, reset_translucent_taskbar
from .updater import DesktopUpdateInfo, check_for_update, cleanup_old_updates, download_and_apply_update
from .wallpaper import apply_lockscreen, apply_wallpaper, get_physical_screen_size, save_lossless_png
from .web_discover import DiscoverItem, fetch_trending_themes, search_discover

try:
    import winsound  # type: ignore

    WINSOUND_AVAILABLE = True
except ImportError:
    WINSOUND_AVAILABLE = False

try:
    from tkinterdnd2 import DND_FILES, DND_TEXT, TkinterDnD  # type: ignore

    class _BaseCTk(ctk.CTk, TkinterDnD.DnDWrapper):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self.TkdndVersion = TkinterDnD._require(self)

    DND_AVAILABLE = True
except Exception:
    _BaseCTk = ctk.CTk  # type: ignore
    DND_FILES = None
    DND_TEXT = None
    DND_AVAILABLE = False


def _pick_font(preferred: tuple[str, ...], fallback: str = "Segoe UI") -> str:
    try:
        available = set(tkfont.families())
        for name in preferred:
            if name in available:
                return name
    except Exception:
        pass
    return fallback


def _format_bytes(num_bytes: int) -> str:
    if num_bytes <= 0:
        return "—"
    if num_bytes >= 1024 * 1024:
        return f"{num_bytes / (1024 * 1024):.2f} MB"
    return f"{num_bytes / 1024:.1f} KB"


def _resolution_tier(width: int, height: int) -> str:
    if width >= 7680 or height >= 4320:
        return "8K ULTRA"
    if width >= 3840 or height >= 2160:
        return "4K ULTRA"
    if width >= 2560 or height >= 1440:
        return "2K QHD"
    if width >= 1920 or height >= 1080:
        return "FHD 1080P"
    if width > 0:
        return "STD"
    return "UNKNOWN"


def _aspect_label(w: int, h: int) -> str:
    if w <= 0 or h <= 0:
        return "UNKNOWN"
    g = math.gcd(w, h)
    rw, rh = w // g, h // g
    ratio = w / h
    if abs(ratio - 21 / 9) < 0.12:
        return "21:9 ULTRAWIDE"
    if abs(ratio - 16 / 9) < 0.08:
        return "16:9 WIDESCREEN"
    if abs(ratio - 16 / 10) < 0.08:
        return "16:10 STUDIO"
    if abs(ratio - 32 / 9) < 0.15:
        return "32:9 SUPERWIDE"
    return f"{rw}:{rh}"


def _extract_palette(pil_img: Image.Image, count: int = 6) -> list[str]:
    """Extract dominant hex color swatches from a Pillow image."""
    small = pil_img.convert("RGB").resize((96, 54), Image.Resampling.BILINEAR)
    quant = small.quantize(colors=count, method=Image.Quantize.MEDIANCUT)
    palette = quant.getpalette() or []
    hex_colors: list[str] = []
    for i in range(0, min(len(palette), count * 3), 3):
        r, g, b = palette[i], palette[i + 1], palette[i + 2]
        hex_colors.append(f"#{r:02X}{g:02X}{b:02X}")
    return hex_colors


def _enable_windows_liquid_glass(window: tk.Misc) -> None:
    """Apply Windows 11 DWM immersive dark mode, Mica/Acrylic backdrop, and glass border."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        window.update_idletasks()
        hwnd = ctypes.windll.user32.GetParent(window.winfo_id()) or window.winfo_id()
        dwmapi = ctypes.windll.dwmapi
        dark_val = ctypes.c_int(1)
        dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark_val), ctypes.sizeof(dark_val))
        # DWMWA_SYSTEMBACKDROP_TYPE (38): 2 = Mica, 3 = Acrylic
        backdrop = ctypes.c_int(3)
        dwmapi.DwmSetWindowAttribute(hwnd, 38, ctypes.byref(backdrop), ctypes.sizeof(backdrop))
        # Subtle glass border color (BGR: 0x005A3D2D)
        border_col = ctypes.c_int(0x005A3D2D)
        dwmapi.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(border_col), ctypes.sizeof(border_col))
    except Exception:
        pass


class ApexWallApp(_BaseCTk):
    """iOS-Inspired Liquid Glass Studio UI for ApexWall."""

    def __init__(self) -> None:
        ctk.set_appearance_mode("dark")
        ctk.set_default_color_theme("dark-blue")
        super().__init__()

        ensure_directories()

        self.font_hud = _pick_font(("Segoe UI Variable Display", "Segoe UI Semibold", "Segoe UI"), "Segoe UI")
        self.font_ui = _pick_font(("Segoe UI Variable Text", "Segoe UI"), "Segoe UI")
        self.font_mono = _pick_font(("JetBrains Mono", "Cascadia Code", "Consolas"), "Consolas")

        self.title(f"{APP_NAME} — Liquid Glass Studio")
        self.geometry("1280x820")
        self.minsize(1060, 700)
        self.configure(fg_color=THEME["bg_root"])
        self._apply_app_icon()
        self.after(60, lambda: _enable_windows_liquid_glass(self))

        self.current_result: ExtractionResult | None = None
        self.preview_ctk_image: ctk.CTkImage | None = None
        self.library_thumbs: list[ctk.CTkImage] = []
        self.discover_thumbs: list[ctk.CTkImage] = []
        self.live_thumbs: list[ctk.CTkImage] = []
        self.discover_page: int = 1
        self.live_page: int = 1
        self._discover_loading: bool = False
        self._live_loading: bool = False
        self._live_initialized: bool = False
        self._seen_discover_urls: set[str] = set()
        self._seen_live_urls: set[str] = set()
        self._browser_proc: subprocess.Popen[str] | None = None
        self._hover_after_id: str | None = None
        self._anim_after_id: str | None = None
        self._active_anim_lbl: ctk.CTkLabel | None = None
        self._active_static_img: ctk.CTkImage | None = None
        self._preview_url_cache: dict[str, str] = {}
        self._live_frame_cache: dict[str, list[ctk.CTkImage]] = {}
        self._busy = False
        self._pulse_step = 0
        self._scan_pos = 0.0
        self._scan_dir = 1
        self._toast_after_id: str | None = None

        self.live_mode_var = ctk.BooleanVar(value=False)
        self.tb_sync_var = ctk.BooleanVar(value=True)
        self.sfx_enabled_var = ctk.BooleanVar(value=True)
        self._active_tb_rgb: tuple[int, int, int] | None = None

        self._build_background_grid()
        self._build_layout()
        self._setup_drag_and_drop()
        self._refresh_library()
        self._update_hud_telemetry()

        self.after(250, self._init_daily_refresh)
        self.after(600, self._animate_hud_pulse)
        self.after(900, self._init_taskbar_sync)
        self.after(1500, self._check_background_update)

        self.log("INFO", f"{APP_NAME} // ENGINE v2 online. Vault: {WALLPAPERS_DIR}")
        if DND_AVAILABLE:
            self.log("INFO", "Drag-and-drop armed for URLs & local media.")
        lively = find_lively_cli()
        if lively:
            self.log("INFO", f"Lively Wallpaper CLI linked: {lively}")

    def _apply_app_icon(self) -> None:
        base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
        assets_dir = base / "apexwall" / "assets"
        if not assets_dir.exists():
            assets_dir = Path(__file__).resolve().parent / "assets"
        ico_path = assets_dir / "apexwall.ico"
        png_path = assets_dir / "apexwall.png"
        try:
            if ico_path.exists():
                self.iconbitmap(str(ico_path))
            if png_path.exists():
                with Image.open(png_path) as im:
                    from PIL import ImageTk

                    self._app_icon_photo = ImageTk.PhotoImage(im)
                    self.wm_iconphoto(True, self._app_icon_photo)
        except Exception:
            pass

    # ------------------------------------------------------------------ #
    # Audio & Visual Effects
    # ------------------------------------------------------------------ #
    def _play_sfx(self, kind: str = "click") -> None:
        if not self.sfx_enabled_var.get() or not WINSOUND_AVAILABLE:
            return

        def _beep() -> None:
            try:
                if kind == "click":
                    winsound.Beep(920, 28)
                elif kind == "ignite":
                    winsound.Beep(680, 35)
                    winsound.Beep(1180, 45)
                elif kind == "deploy":
                    winsound.Beep(740, 40)
                    winsound.Beep(980, 40)
                    winsound.Beep(1480, 75)
                elif kind == "error":
                    winsound.Beep(320, 90)
            except Exception:
                pass

        threading.Thread(target=_beep, daemon=True).start()

    def _check_background_update(self, manual: bool = False) -> None:
        """Check and download desktop updates silently in the background."""
        def _worker() -> None:
            cleanup_old_updates()
            info: DesktopUpdateInfo | None = None
            try:
                info = check_for_update()
            except Exception as exc:
                if manual:
                    self.after(0, lambda: self.log("WARN", f"Update check failed: {exc}"))
                return

            if info is None:
                if manual:
                    self.after(0, lambda: self._show_toast(f"APEXWALL v{APP_VERSION} IS UP TO DATE"))
                return

            self.after(0, lambda: self.update_btn.configure(text=f"UPDATING v{info.latest_version}", width=130))
            self.after(0, lambda: self.log("INFO", f"Downloading desktop update v{info.latest_version} in background..."))

            def _on_prog(p: float) -> None:
                pct = int(p * 100)
                self.after(0, lambda: self.update_btn.configure(text=f"v{info.latest_version} • {pct}%"))

            try:
                staged = download_and_apply_update(info.download_url, on_progress=_on_prog)
                if getattr(sys, "frozen", False):
                    self.after(0, lambda: self._show_toast(f"RESTARTING TO APPLY v{info.latest_version}..."))
                    def _quit_for_update() -> None:
                        try:
                            self.destroy()
                        finally:
                            os._exit(0)
                    self.after(900, _quit_for_update)
                else:
                    self.after(0, lambda: self.update_btn.configure(text=f"v{APP_VERSION}", width=74))
                    self.after(0, lambda: self._show_toast(f"UPDATE v{info.latest_version} READY AT {staged.name}"))
            except Exception as exc:
                self.after(0, lambda: self.update_btn.configure(text=f"v{APP_VERSION}", width=74))
                self.after(0, lambda: self.log("WARN", f"Background update failed: {exc}"))

        threading.Thread(target=_worker, daemon=True).start()

    def _render_discover_chips(self, tags: list[str]) -> None:
        for w in self.chips_row.winfo_children():
            w.destroy()
        for tag in tags:
            q = "" if tag == "TRENDING" else tag.lower()
            chip_btn = ctk.CTkButton(
                self.chips_row,
                text=tag,
                width=72,
                height=24,
                corner_radius=12,
                fg_color=THEME["bg_card"],
                hover_color=THEME["bg_card_hover"],
                border_width=1,
                border_color=THEME["border_glass"],
                font=ctk.CTkFont(family=self.font_mono, size=10, weight="bold"),
                command=lambda query=q: self._quick_discover(query),
            )
            self._bind_hover_glow(chip_btn, THEME["border_glass"], THEME["accent_cyan"])
            chip_btn.pack(side="left", padx=(0, 4))

    def _init_daily_refresh(self) -> None:
        """Auto-refresh Trending wallpapers & live trending themes once per day."""
        self._check_daily_refresh(initial=True)
        threading.Thread(
            target=lambda: self.after(0, lambda t=fetch_trending_themes(): self._render_discover_chips(t)),
            daemon=True,
        ).start()

    def _check_daily_refresh(self, initial: bool = False) -> None:
        today = datetime.now().strftime("%Y-%m-%d")
        state_file = APPDATA_ROOT / "daily_state.json"
        last_day = ""
        try:
            if state_file.exists():
                last_day = json.loads(state_file.read_text(encoding="utf-8")).get("last_refresh_day", "")
        except Exception:
            last_day = ""

        if last_day != today:
            try:
                state_file.write_text(json.dumps({"last_refresh_day": today}), encoding="utf-8")
            except Exception:
                pass
            self._seen_discover_urls.clear()
            self._seen_live_urls.clear()
            self.log("INFO", f"Daily Trending refresh active for {today}.")
            if not initial:
                self._run_discover_search(self.discover_entry.get())
                if self._live_initialized:
                    self._run_live_search(self.live_entry.get())
        if initial:
            self._run_discover_search("")
        self.after(3600_000, lambda: self._check_daily_refresh(initial=False))

    def _bind_hover_glow(self, widget: ctk.CTkFrame | ctk.CTkButton, normal_border: str, glow_border: str) -> None:
        widget.bind("<Enter>", lambda _e: widget.configure(border_color=glow_border), add="+")
        widget.bind("<Leave>", lambda _e: widget.configure(border_color=normal_border), add="+")

    def _build_background_grid(self) -> None:
        self.bg_canvas = tk.Canvas(self, bg=THEME["bg_root"], highlightthickness=0, bd=0)
        self.bg_canvas.place(relx=0, rely=0, relwidth=1, relheight=1)
        self.bg_canvas.bind("<Configure>", self._draw_grid_texture)

    def _draw_grid_texture(self, event: Any = None) -> None:
        self.bg_canvas.delete("grid")
        w = self.bg_canvas.winfo_width()
        h = self.bg_canvas.winfo_height()
        if w < 10 or h < 10:
            return
        # Lightweight cyber grid (low item count for fast Tkinter compositing)
        step = 72
        for x in range(0, w, step):
            self.bg_canvas.create_line(x, 0, x, h, fill="#0E101C", width=1, tags="grid")
        for y in range(0, h, step):
            self.bg_canvas.create_line(0, y, w, y, fill="#0E101C", width=1, tags="grid")

    def _animate_hud_pulse(self) -> None:
        self._pulse_step = (self._pulse_step + 1) % 2
        if self._busy:
            dot_color = THEME["accent_cyan"] if self._pulse_step == 0 else THEME["accent_magenta"]
            self.hud_ready_lbl.configure(text="● PROCESSING", text_color=dot_color)
            self._scan_pos += 0.06 * self._scan_dir
            if self._scan_pos >= 0.96:
                self._scan_dir = -1
            elif self._scan_pos <= 0.02:
                self._scan_dir = 1
            self.scanner_line.place(relx=0.01, rely=self._scan_pos, relwidth=0.98, height=2)
            self.scanner_line.lift()
            self.after(75, self._animate_hud_pulse)
            return

        self.scanner_line.place_forget()
        dot_color = THEME["success"] if self._pulse_step == 0 else "#00A86B"
        self.hud_ready_lbl.configure(text="● SYSTEM READY", text_color=dot_color)
        # Slow 650ms idle tick so UI stays completely idle and lag-free
        self.after(650, self._animate_hud_pulse)

    # ------------------------------------------------------------------ #
    # Layout Construction
    # ------------------------------------------------------------------ #
    def _build_layout(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(2, weight=1)

        # 1. TOP HUD TELEMETRY & COMMAND HEADER
        header = ctk.CTkFrame(
            self,
            fg_color=THEME["bg_glass"],
            corner_radius=2,
            border_width=1,
            border_color=THEME["accent_cyan"],
        )
        header.grid(row=0, column=0, sticky="ew", padx=16, pady=(14, 8))
        header.grid_columnconfigure(1, weight=1)

        brand = ctk.CTkFrame(header, fg_color="transparent")
        brand.grid(row=0, column=0, padx=14, pady=10, sticky="w")

        ctk.CTkLabel(
            brand,
            text="A P E X W A L L  //  E N G I N E  v 2",
            font=ctk.CTkFont(family=self.font_hud, size=17, weight="bold"),
            text_color=THEME["accent_cyan"],
        ).pack(side="left")

        # Telemetry Strip
        telemetry = ctk.CTkFrame(header, fg_color="transparent")
        telemetry.grid(row=0, column=1, padx=12, pady=8, sticky="ew")

        self.hud_res_lbl = self._make_hud_chip(telemetry, "ACTIVE RES", "—", THEME["accent_cyan"])
        self.hud_aspect_lbl = self._make_hud_chip(telemetry, "ASPECT", "—", THEME["accent_violet"])
        self.hud_lib_lbl = self._make_hud_chip(telemetry, "LIBRARY", "0 FILES", THEME["accent_magenta"])

        self.hud_ready_lbl = ctk.CTkLabel(
            telemetry,
            text="● SYSTEM READY",
            font=ctk.CTkFont(family=self.font_mono, size=11, weight="bold"),
            text_color=THEME["success"],
        )
        self.hud_ready_lbl.pack(side="left", padx=(10, 0))

        # Top-Right Controls
        controls = ctk.CTkFrame(header, fg_color="transparent")
        controls.grid(row=0, column=2, padx=14, pady=8, sticky="e")

        self.update_btn = ctk.CTkButton(
            controls,
            text=f"v{APP_VERSION}",
            width=74,
            height=30,
            corner_radius=15,
            fg_color=THEME["bg_card"],
            hover_color=THEME["bg_card_hover"],
            border_width=1,
            border_color=THEME["border_glass"],
            font=ctk.CTkFont(family=self.font_mono, size=11, weight="bold"),
            text_color=THEME["border_neon"],
            command=lambda: self._check_background_update(manual=True),
        )
        self.update_btn.pack(side="left", padx=(0, 8))

        self.sfx_btn = ctk.CTkButton(
            controls,
            text="SFX: ON",
            width=74,
            height=30,
            corner_radius=2,
            fg_color=THEME["bg_card"],
            hover_color=THEME["bg_card_hover"],
            border_width=1,
            border_color=THEME["border_glass"],
            font=ctk.CTkFont(family=self.font_mono, size=11, weight="bold"),
            text_color=THEME["accent_cyan"],
            command=self._toggle_sfx,
        )
        self.sfx_btn.pack(side="left", padx=(0, 8))

        self.tb_switch = ctk.CTkSwitch(
            controls,
            text="CLEAR TB",
            variable=self.tb_sync_var,
            progress_color=THEME["accent_cyan"],
            button_color=THEME["accent_magenta"],
            font=ctk.CTkFont(family=self.font_mono, size=11, weight="bold"),
            text_color=THEME["text_primary"],
            command=self._on_tb_sync_toggled,
        )
        self.tb_switch.pack(side="left", padx=(0, 10))

        self.live_switch = ctk.CTkSwitch(
            controls,
            text="LIVE LOOP",
            variable=self.live_mode_var,
            progress_color=THEME["accent_magenta"],
            button_color=THEME["accent_cyan"],
            font=ctk.CTkFont(family=self.font_mono, size=11, weight="bold"),
            text_color=THEME["text_primary"],
        )
        self.live_switch.pack(side="left", padx=(0, 10))

        browser_btn = ctk.CTkButton(
            controls,
            text="WEB BROWSER",
            width=116,
            height=30,
            corner_radius=2,
            fg_color=THEME["accent_violet"],
            hover_color=THEME["accent_violet_hover"],
            border_width=1,
            border_color=THEME["accent_cyan"],
            text_color="#FFFFFF",
            font=ctk.CTkFont(family=self.font_mono, size=11, weight="bold"),
            command=self._open_builtin_browser,
        )
        browser_btn.pack(side="left", padx=(0, 6))

        folder_btn = ctk.CTkButton(
            controls,
            text="VAULT DIR",
            width=92,
            height=30,
            corner_radius=2,
            fg_color=THEME["bg_card"],
            hover_color=THEME["bg_card_hover"],
            border_width=1,
            border_color=THEME["border_glass"],
            font=ctk.CTkFont(family=self.font_mono, size=11, weight="bold"),
            command=self._open_wallpapers_folder,
        )
        folder_btn.pack(side="left")

        # 2. TARGET URL // DROP ZONE COMMAND BAR
        cmd_bar = ctk.CTkFrame(
            self,
            fg_color=THEME["bg_glass"],
            corner_radius=2,
            border_width=1,
            border_color=THEME["border_glass"],
        )
        cmd_bar.grid(row=1, column=0, sticky="ew", padx=16, pady=(0, 10))
        cmd_bar.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            cmd_bar,
            text="TARGET URL // DROP ZONE",
            font=ctk.CTkFont(family=self.font_mono, size=11, weight="bold"),
            text_color=THEME["accent_magenta"],
        ).grid(row=0, column=0, padx=(14, 10), pady=12)

        self.url_entry = ctk.CTkEntry(
            cmd_bar,
            placeholder_text="Paste webpage/image URL (Wallhaven, ArtStation, Unsplash, Reddit) or drop local file...",
            height=40,
            corner_radius=2,
            fg_color=THEME["bg_input"],
            border_width=2,
            border_color=THEME["border_glass"],
            text_color=THEME["text_primary"],
            font=ctk.CTkFont(family=self.font_mono, size=12),
        )
        self.url_entry.grid(row=0, column=1, sticky="ew", padx=(0, 8), pady=10)
        self.url_entry.bind("<Return>", lambda _e: self._on_analyze_clicked())
        self.url_entry.bind("<FocusIn>", lambda _e: self.url_entry.configure(border_color=THEME["accent_cyan"]))
        self.url_entry.bind("<FocusOut>", lambda _e: self.url_entry.configure(border_color=THEME["border_glass"]))

        btn_group = ctk.CTkFrame(cmd_bar, fg_color="transparent")
        btn_group.grid(row=0, column=2, padx=(0, 14), pady=10)

        paste_btn = ctk.CTkButton(
            btn_group,
            text="PASTE",
            width=68,
            height=40,
            corner_radius=2,
            fg_color=THEME["bg_card"],
            hover_color=THEME["bg_card_hover"],
            border_width=1,
            border_color=THEME["border_glass"],
            font=ctk.CTkFont(family=self.font_mono, size=11, weight="bold"),
            command=self._paste_clipboard,
        )
        paste_btn.pack(side="left", padx=(0, 6))
        self._bind_hover_glow(paste_btn, THEME["border_glass"], THEME["accent_cyan"])

        browse_btn = ctk.CTkButton(
            btn_group,
            text="FILE",
            width=64,
            height=40,
            corner_radius=2,
            fg_color=THEME["bg_card"],
            hover_color=THEME["bg_card_hover"],
            border_width=1,
            border_color=THEME["border_glass"],
            font=ctk.CTkFont(family=self.font_mono, size=11, weight="bold"),
            command=self._browse_local_file,
        )
        browse_btn.pack(side="left", padx=(0, 8))
        self._bind_hover_glow(browse_btn, THEME["border_glass"], THEME["accent_cyan"])

        self.deploy_target_var = ctk.StringVar(value="Desktop")
        ctk.CTkOptionMenu(
            btn_group,
            variable=self.deploy_target_var,
            values=["Desktop", "Lock Screen", "Both"],
            width=118,
            height=40,
            corner_radius=2,
            fg_color=THEME["bg_card"],
            button_color=THEME["bg_card_hover"],
            dropdown_fg_color=THEME["bg_glass"],
            text_color=THEME["accent_cyan"],
            font=ctk.CTkFont(family=self.font_mono, size=11, weight="bold"),
        ).pack(side="left", padx=(0, 8))

        self.fetch_btn = ctk.CTkButton(
            btn_group,
            text="EXTRACT & IGNITE",
            width=158,
            height=40,
            corner_radius=2,
            fg_color=THEME["accent_cyan"],
            hover_color=THEME["accent_magenta"],
            border_width=1,
            border_color="#FFFFFF",
            text_color="#05070E",
            font=ctk.CTkFont(family=self.font_hud, size=12, weight="bold"),
            command=self._on_analyze_clicked,
        )
        self.fetch_btn.pack(side="left")

        # 3. FULL-WIDTH COMMAND DECK (COMPACT COLLAPSIBLE TARGET STRIP + 3-COL GALLERY)
        body = ctk.CTkFrame(self, fg_color="transparent")
        body.grid(row=2, column=0, sticky="nsew", padx=16, pady=(0, 10))
        body.grid_columnconfigure(0, weight=1)
        body.grid_rowconfigure(1, weight=1)

        # Compact Collapsible Target Inspector Strip (hidden when idle)
        self.target_strip = ctk.CTkFrame(
            body,
            fg_color=THEME["bg_glass"],
            corner_radius=2,
            border_width=1,
            border_color=THEME["accent_cyan"],
        )
        self.target_strip.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        self.target_strip.grid_columnconfigure(1, weight=1)
        self.target_strip.grid_remove()

        self.preview_label = ctk.CTkLabel(
            self.target_strip,
            text="",
            width=128,
            height=72,
            fg_color=THEME["bg_input"],
            corner_radius=2,
        )
        self.preview_label.grid(row=0, column=0, padx=10, pady=8)

        info_col = ctk.CTkFrame(self.target_strip, fg_color="transparent")
        info_col.grid(row=0, column=1, sticky="ew", padx=(4, 10), pady=8)
        info_col.grid_columnconfigure(0, weight=1)

        badges_row = ctk.CTkFrame(info_col, fg_color="transparent")
        badges_row.grid(row=0, column=0, sticky="w", pady=(0, 4))

        self.badge_tier = self._make_overlay_badge(badges_row, "READY", THEME["border_glass"], THEME["accent_cyan"])
        self.badge_fmt = self._make_overlay_badge(badges_row, "LOSSLESS PNG", THEME["accent_violet"], "#FFFFFF")
        self.res_pill = self._make_overlay_badge(badges_row, "—", THEME["border_glass"], THEME["text_primary"])
        self.size_pill = self._make_overlay_badge(badges_row, "—", THEME["border_glass"], THEME["text_secondary"])
        self.fmt_pill = self._make_overlay_badge(badges_row, "—", THEME["border_glass"], THEME["text_secondary"])

        self.palette_strip = ctk.CTkFrame(info_col, fg_color="transparent")
        self.palette_strip.grid(row=1, column=0, sticky="w", pady=(2, 0))
        self._render_palette_swatches(["#07070D", "#00F0FF", "#FF0055", "#9D4EDD", "#121422", "#F8FAFC"])

        action_row = ctk.CTkFrame(self.target_strip, fg_color="transparent")
        action_row.grid(row=0, column=2, padx=10, pady=8, sticky="e")

        self.apply_btn = ctk.CTkButton(
            action_row,
            text="DEPLOY LOSSLESS //",
            width=185,
            height=40,
            corner_radius=2,
            fg_color=THEME["accent_magenta"],
            hover_color=THEME["accent_magenta_hover"],
            border_width=2,
            border_color=THEME["accent_cyan"],
            text_color="#FFFFFF",
            font=ctk.CTkFont(family=self.font_hud, size=12, weight="bold"),
            state="disabled",
            command=self._on_apply_clicked,
        )
        self.apply_btn.pack(side="left", padx=(0, 6))

        self.save_only_btn = ctk.CTkButton(
            action_row,
            text="ARCHIVE",
            width=84,
            height=40,
            corner_radius=2,
            fg_color=THEME["bg_card"],
            hover_color=THEME["bg_card_hover"],
            border_width=1,
            border_color=THEME["border_glass"],
            font=ctk.CTkFont(family=self.font_mono, size=11, weight="bold"),
            state="disabled",
            command=lambda: self._on_apply_clicked(apply_to_desktop=False),
        )
        self.save_only_btn.pack(side="left", padx=(0, 6))

        ctk.CTkButton(
            action_row,
            text="✕",
            width=36,
            height=40,
            corner_radius=2,
            fg_color=THEME["bg_card"],
            hover_color="#3A1222",
            border_width=1,
            border_color=THEME["border_glass"],
            text_color=THEME["text_secondary"],
            font=ctk.CTkFont(family=self.font_mono, size=12, weight="bold"),
            command=self.target_strip.grid_remove,
        ).pack(side="left")

        # FULL-WIDTH COMMAND DECK TABS
        right_card = ctk.CTkFrame(
            body,
            fg_color=THEME["bg_glass"],
            corner_radius=2,
            border_width=1,
            border_color=THEME["border_glass"],
        )
        right_card.grid(row=1, column=0, sticky="nsew")
        right_card.grid_rowconfigure(0, weight=1)
        right_card.grid_columnconfigure(0, weight=1)

        self.scanner_line = ctk.CTkFrame(right_card, fg_color=THEME["accent_cyan"], height=2, corner_radius=0)

        self.tabs = ctk.CTkTabview(
            right_card,
            fg_color="transparent",
            corner_radius=2,
            segmented_button_fg_color=THEME["bg_input"],
            segmented_button_selected_color=THEME["accent_cyan"],
            segmented_button_selected_hover_color=THEME["accent_cyan_hover"],
            segmented_button_unselected_color=THEME["bg_card"],
            text_color=THEME["text_primary"],
            command=self._on_tab_changed,
        )
        self.tabs.grid(row=0, column=0, sticky="nsew", padx=10, pady=8)

        self.tab_discover = self.tabs.add("WEB DISCOVER")
        self.tab_live = self.tabs.add("LIVE WALLPAPERS")
        self.tab_library = self.tabs.add("HISTORY GALLERY")
        self.tab_logs = self.tabs.add("SYS LOG")

        self._build_discover_tab()
        self._build_live_tab()

        self.tab_library.grid_rowconfigure(0, weight=1)
        self.tab_library.grid_columnconfigure(0, weight=1)

        self.library_scroll = ctk.CTkScrollableFrame(self.tab_library, fg_color="transparent")
        self.library_scroll.grid(row=0, column=0, sticky="nsew")
        self.library_scroll.grid_columnconfigure((0, 1, 2), weight=1)
        self._enable_fast_scroll(self.library_scroll)

        self.tab_logs.grid_rowconfigure(0, weight=1)
        self.tab_logs.grid_columnconfigure(0, weight=1)

        self.log_box = ctk.CTkTextbox(
            self.tab_logs,
            fg_color=THEME["bg_input"],
            text_color=THEME["accent_cyan"],
            font=ctk.CTkFont(family=self.font_mono, size=11),
            corner_radius=2,
            border_width=1,
            border_color=THEME["border_glass"],
            wrap="word",
        )
        self.log_box.grid(row=0, column=0, sticky="nsew", pady=(4, 8))
        self.log_box.configure(state="disabled")

        ctk.CTkButton(
            self.tab_logs,
            text="PURGE LOG",
            width=100,
            height=28,
            corner_radius=2,
            fg_color=THEME["bg_card"],
            hover_color=THEME["bg_card_hover"],
            border_width=1,
            border_color=THEME["border_glass"],
            font=ctk.CTkFont(family=self.font_mono, size=11, weight="bold"),
            command=self._clear_log,
        ).grid(row=1, column=0, sticky="e")

        # 4. BOTTOM CYBER STATUS BAR
        status_bar = ctk.CTkFrame(self, fg_color=THEME["bg_glass"], corner_radius=2, border_width=1, border_color=THEME["border_glass"])
        status_bar.grid(row=3, column=0, sticky="ew", padx=16, pady=(0, 12))
        status_bar.grid_columnconfigure(0, weight=1)

        self.status_label = ctk.CTkLabel(
            status_bar,
            text="READY // LOSSLESS PNG + JPEGImportQuality=100 ARMED",
            font=ctk.CTkFont(family=self.font_mono, size=11),
            text_color=THEME["text_secondary"],
            anchor="w",
        )
        self.status_label.grid(row=0, column=0, sticky="w", padx=12, pady=6)

        self.progress_bar = ctk.CTkProgressBar(
            status_bar,
            width=220,
            height=8,
            corner_radius=0,
            progress_color=THEME["accent_cyan"],
            fg_color=THEME["bg_input"],
        )
        self.progress_bar.grid(row=0, column=1, sticky="e", padx=12, pady=6)
        self.progress_bar.set(0)

        # Floating Toast Banner (hidden until triggered)
        self.toast_frame = ctk.CTkFrame(
            self,
            fg_color="#09131E",
            corner_radius=2,
            border_width=2,
            border_color=THEME["success"],
        )
        self.toast_label = ctk.CTkLabel(
            self.toast_frame,
            text="",
            font=ctk.CTkFont(family=self.font_hud, size=12, weight="bold"),
            text_color=THEME["success"],
        )
        self.toast_label.pack(padx=18, pady=10)

    def _make_hud_chip(self, parent: ctk.CTkFrame, label: str, value: str, color: str) -> ctk.CTkLabel:
        box = ctk.CTkFrame(
            parent,
            fg_color=THEME["bg_card"],
            corner_radius=2,
            border_width=1,
            border_color=THEME["border_glass"],
        )
        box.pack(side="left", padx=(0, 6))
        ctk.CTkLabel(
            box,
            text=f"{label}:",
            font=ctk.CTkFont(family=self.font_mono, size=10, weight="bold"),
            text_color=THEME["text_muted"],
        ).pack(side="left", padx=(8, 4), pady=4)
        lbl = ctk.CTkLabel(
            box,
            text=value,
            font=ctk.CTkFont(family=self.font_mono, size=10, weight="bold"),
            text_color=color,
        )
        lbl.pack(side="left", padx=(0, 8), pady=4)
        return lbl

    def _make_overlay_badge(self, parent: ctk.CTkFrame, text: str, border_color: str, text_color: str) -> ctk.CTkLabel:
        lbl = ctk.CTkLabel(
            parent,
            text=text,
            font=ctk.CTkFont(family=self.font_mono, size=10, weight="bold"),
            text_color=text_color,
            fg_color=THEME["bg_card"],
            corner_radius=2,
            padx=8,
            pady=2,
        )
        lbl.pack(side="left", padx=(6, 0))
        return lbl

    def _make_meta_pill(self, parent: ctk.CTkFrame, label: str, value: str, col: int) -> ctk.CTkLabel:
        pill = ctk.CTkFrame(
            parent,
            fg_color=THEME["bg_card"],
            corner_radius=2,
            border_width=1,
            border_color=THEME["border_glass"],
        )
        pill.grid(row=0, column=col, sticky="ew", padx=3)
        ctk.CTkLabel(
            pill,
            text=label,
            font=ctk.CTkFont(family=self.font_mono, size=9, weight="bold"),
            text_color=THEME["text_muted"],
        ).pack(anchor="w", padx=10, pady=(5, 0))
        val_lbl = ctk.CTkLabel(
            pill,
            text=value,
            font=ctk.CTkFont(family=self.font_mono, size=12, weight="bold"),
            text_color=THEME["text_primary"],
        )
        val_lbl.pack(anchor="w", padx=10, pady=(0, 5))
        return val_lbl

    def _render_palette_swatches(self, colors: list[str]) -> None:
        for w in self.palette_strip.winfo_children():
            w.destroy()
        for col, hex_code in enumerate(colors[:6]):
            self.palette_strip.grid_columnconfigure(col, weight=1)
            chip = ctk.CTkFrame(
                self.palette_strip,
                fg_color=hex_code,
                height=18,
                corner_radius=1,
                border_width=1,
                border_color="#2A2E45",
            )
            chip.grid(row=0, column=col, sticky="ew", padx=2)
            ctk.CTkLabel(
                self.palette_strip,
                text=hex_code,
                font=ctk.CTkFont(family=self.font_mono, size=9),
                text_color=THEME["text_muted"],
            ).grid(row=1, column=col, pady=(1, 0))

    def _show_toast(self, message: str, color: str | None = None) -> None:
        accent = color or THEME["success"]
        if self._toast_after_id:
            try:
                self.after_cancel(self._toast_after_id)
            except Exception:
                pass
        self.toast_frame.configure(border_color=accent)
        self.toast_label.configure(text=message, text_color=accent)
        self.toast_frame.place(relx=0.5, y=68, anchor="n")
        self.toast_frame.lift()
        self._toast_after_id = self.after(3200, self.toast_frame.place_forget)

    def _update_hud_telemetry(self) -> None:
        sw, sh = get_physical_screen_size()
        self.hud_res_lbl.configure(text=f"{sw}×{sh}")
        self.hud_aspect_lbl.configure(text=_aspect_label(sw, sh))

        entries = load_history()
        total_bytes = sum(int(e.get("file_size") or 0) for e in entries)
        mb = total_bytes / (1024 * 1024)
        self.hud_lib_lbl.configure(text=f"{len(entries)} ({mb:.1f} MB)")

    def _toggle_sfx(self) -> None:
        new_val = not self.sfx_enabled_var.get()
        self.sfx_enabled_var.set(new_val)
        self.sfx_btn.configure(
            text="SFX: ON" if new_val else "SFX: OFF",
            text_color=THEME["accent_cyan"] if new_val else THEME["text_muted"],
        )
        if new_val:
            self._play_sfx("click")

    def _init_taskbar_sync(self) -> None:
        """Match Windows taskbar translucency to the current active wallpaper on startup."""
        if self.tb_sync_var.get():
            try:
                import winreg

                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Desktop") as k:
                    wp, _ = winreg.QueryValueEx(k, "Wallpaper")
                if wp and Path(wp).exists():
                    self._sync_taskbar_to_image(wp)
            except Exception:
                pass
        self.after(2000, self._keep_taskbar_tint)

    def _keep_taskbar_tint(self) -> None:
        """Reinforce built-in transparent taskbar so Windows Explorer doesn't reset it."""
        if self.tb_sync_var.get() and self._active_tb_rgb is not None:
            try:
                apply_translucent_taskbar(*self._active_tb_rgb)
            except Exception:
                pass
        delay_ms = 6000 if _is_translucent_tb_running() else 350
        self.after(delay_ms, self._keep_taskbar_tint)

    def _on_tab_changed(self) -> None:
        if self.tabs.get() == "LIVE WALLPAPERS" and not self._live_initialized:
            self._live_initialized = True
            self._run_live_search(self.live_entry.get())

    def _on_tb_sync_toggled(self) -> None:
        self._play_sfx("click")
        if self.tb_sync_var.get():
            if self._active_tb_rgb is not None:
                apply_translucent_taskbar(*self._active_tb_rgb)
            else:
                self._init_taskbar_sync()
            self.log("INFO", "Translucent Taskbar Sync enabled.")
        else:
            reset_translucent_taskbar()
            self.log("INFO", "Translucent Taskbar Sync disabled; restored default taskbar.")

    def _sync_taskbar_to_image(self, image_path: Path | str) -> None:
        if not self.tb_sync_var.get():
            return
        try:
            self._active_tb_rgb = (0, 0, 0)
            apply_translucent_taskbar(0, 0, 0, alpha=0x00)
            self.log("SUCCESS", "Transparent Taskbar applied (clear mode).")
        except Exception as exc:
            self.log("WARN", f"Transparent taskbar skipped: {exc}")

    # ------------------------------------------------------------------ #
    # Web Discover & Built-in Browser
    # ------------------------------------------------------------------ #
    def _build_discover_tab(self) -> None:
        self.tab_discover.grid_rowconfigure(2, weight=1)
        self.tab_discover.grid_columnconfigure(0, weight=1)

        search_row = ctk.CTkFrame(self.tab_discover, fg_color="transparent")
        search_row.grid(row=0, column=0, sticky="ew", pady=(4, 6))
        search_row.grid_columnconfigure(1, weight=1)

        self.discover_source_var = ctk.StringVar(value="All Sources")
        ctk.CTkOptionMenu(
            search_row,
            variable=self.discover_source_var,
            values=[
                "All Sources",
                "Wallhaven",
                "Pinterest",
                "Alpha Coders",
                "WallpapersDen",
                "4KWallpapers",
                "HDQWalls",
                "UHDpaper",
                "ArtStation",
                "NASA Space",
                "Web Search (All Sites)",
            ],
            width=150,
            height=34,
            corner_radius=2,
            fg_color=THEME["bg_card"],
            button_color=THEME["bg_card_hover"],
            dropdown_fg_color=THEME["bg_glass"],
            font=ctk.CTkFont(family=self.font_mono, size=11),
            command=lambda _v: self._run_discover_search(self.discover_entry.get()),
        ).grid(row=0, column=0, padx=(0, 6))

        self.discover_entry = ctk.CTkEntry(
            search_row,
            placeholder_text="Search 4K wallpapers across all websites...",
            height=34,
            corner_radius=2,
            fg_color=THEME["bg_input"],
            border_color=THEME["border_glass"],
            font=ctk.CTkFont(family=self.font_mono, size=12),
        )
        self.discover_entry.grid(row=0, column=1, sticky="ew", padx=(0, 6))
        self.discover_entry.bind("<Return>", lambda _e: (self._run_discover_search(self.discover_entry.get()), "break")[1])
        self.discover_entry._canvas.bind("<Button-1>", lambda _e: self.after_idle(lambda: self.discover_entry._entry.focus_set()), add="+")

        sw, sh = get_physical_screen_size()
        self._auto_fit_label = f"Auto Fit ({sw}×{sh})"
        self.discover_res_var = ctk.StringVar(value=self._auto_fit_label)
        ctk.CTkOptionMenu(
            search_row,
            variable=self.discover_res_var,
            values=[self._auto_fit_label, "4K+ Only", "All HD+", "Ultrawide"],
            width=165,
            height=34,
            corner_radius=2,
            fg_color=THEME["bg_card"],
            button_color=THEME["bg_card_hover"],
            dropdown_fg_color=THEME["bg_glass"],
            font=ctk.CTkFont(family=self.font_mono, size=11),
            command=lambda _v: self._run_discover_search(self.discover_entry.get()),
        ).grid(row=0, column=2, padx=(0, 6))

        ctk.CTkButton(
            search_row,
            text="SCAN",
            width=72,
            height=34,
            corner_radius=2,
            fg_color=THEME["accent_cyan"],
            hover_color=THEME["accent_magenta"],
            text_color="#05070E",
            font=ctk.CTkFont(family=self.font_hud, size=11, weight="bold"),
            command=lambda: self._run_discover_search(self.discover_entry.get()),
        ).grid(row=0, column=3, padx=(0, 6))

        reload_btn = ctk.CTkButton(
            search_row,
            text="RELOAD NEW",
            width=102,
            height=34,
            corner_radius=2,
            fg_color=THEME["bg_card"],
            hover_color=THEME["bg_card_hover"],
            border_width=1,
            border_color=THEME["accent_violet"],
            text_color=THEME["accent_cyan"],
            font=ctk.CTkFont(family=self.font_mono, size=11, weight="bold"),
            command=self._reload_new_wallpapers,
        )
        reload_btn.grid(row=0, column=4)
        self._bind_hover_glow(reload_btn, THEME["accent_violet"], THEME["accent_cyan"])

        self.chips_row = ctk.CTkFrame(self.tab_discover, fg_color="transparent")
        self.chips_row.grid(row=1, column=0, sticky="ew", pady=(0, 6))
        self._render_discover_chips(["TRENDING", "AMOLED", "CYBERPUNK", "SPACE", "MINIMAL", "NATURE", "ABSTRACT", "CARS"])

        self.discover_scroll = ctk.CTkScrollableFrame(self.tab_discover, fg_color="transparent")
        self.discover_scroll.grid(row=2, column=0, sticky="nsew")
        self.discover_scroll.grid_columnconfigure((0, 1, 2), weight=1)
        self._enable_fast_scroll(self.discover_scroll)
        self._discover_load_more_btn: ctk.CTkButton | None = None

    def _build_live_tab(self) -> None:
        self.tab_live.grid_rowconfigure(2, weight=1)
        self.tab_live.grid_columnconfigure(0, weight=1)

        search_row = ctk.CTkFrame(self.tab_live, fg_color="transparent")
        search_row.grid(row=0, column=0, sticky="ew", pady=(4, 6))
        search_row.grid_columnconfigure(0, weight=1)

        self.live_entry = ctk.CTkEntry(
            search_row,
            placeholder_text="Search 4K/60fps live video wallpapers (e.g. cyberpunk, anime, space, cars)...",
            height=34,
            corner_radius=2,
            fg_color=THEME["bg_input"],
            border_color=THEME["border_glass"],
            font=ctk.CTkFont(family=self.font_mono, size=12),
        )
        self.live_entry.grid(row=0, column=0, sticky="ew", padx=(0, 6))
        self.live_entry.bind("<Return>", lambda _e: (self._run_live_search(self.live_entry.get()), "break")[1])
        self.live_entry._canvas.bind("<Button-1>", lambda _e: self.after_idle(lambda: self.live_entry._entry.focus_set()), add="+")

        ctk.CTkButton(
            search_row,
            text="SCAN 4K LOOPS",
            width=126,
            height=34,
            corner_radius=2,
            fg_color=THEME["accent_magenta"],
            hover_color=THEME["accent_magenta_hover"],
            text_color="#FFFFFF",
            font=ctk.CTkFont(family=self.font_hud, size=11, weight="bold"),
            command=lambda: self._run_live_search(self.live_entry.get()),
        ).grid(row=0, column=1, padx=(0, 6))

        reload_live_btn = ctk.CTkButton(
            search_row,
            text="RELOAD NEW",
            width=102,
            height=34,
            corner_radius=2,
            fg_color=THEME["bg_card"],
            hover_color=THEME["bg_card_hover"],
            border_width=1,
            border_color=THEME["accent_cyan"],
            text_color=THEME["accent_cyan"],
            font=ctk.CTkFont(family=self.font_mono, size=11, weight="bold"),
            command=self._reload_new_live,
        )
        reload_live_btn.grid(row=0, column=2, padx=(0, 6))

        ctk.CTkButton(
            search_row,
            text="STOP LOOP",
            width=92,
            height=34,
            corner_radius=2,
            fg_color="#230E18",
            hover_color="#471528",
            border_width=1,
            border_color=THEME["accent_magenta"],
            text_color=THEME["accent_magenta"],
            font=ctk.CTkFont(family=self.font_mono, size=11, weight="bold"),
            command=self._stop_live_loop,
        ).grid(row=0, column=3)

        chips_row = ctk.CTkFrame(self.tab_live, fg_color="transparent")
        chips_row.grid(row=1, column=0, sticky="ew", pady=(0, 6))
        for tag in ("CYBERPUNK", "ANIME", "SPACE", "CARS", "NEON", "NATURE", "ABSTRACT", "GAMING"):
            q = tag.lower()
            chip_btn = ctk.CTkButton(
                chips_row,
                text=tag,
                width=72,
                height=24,
                corner_radius=2,
                fg_color=THEME["bg_card"],
                hover_color=THEME["bg_card_hover"],
                border_width=1,
                border_color=THEME["border_glass"],
                font=ctk.CTkFont(family=self.font_mono, size=10, weight="bold"),
                command=lambda query=q: self._quick_live(query),
            )
            chip_btn.pack(side="left", padx=(0, 4))
            self._bind_hover_glow(chip_btn, THEME["border_glass"], THEME["accent_magenta"])

        self.live_scroll = ctk.CTkScrollableFrame(self.tab_live, fg_color="transparent")
        self.live_scroll.grid(row=2, column=0, sticky="nsew")
        self.live_scroll.grid_columnconfigure((0, 1, 2), weight=1)
        self._enable_fast_scroll(self.live_scroll)
        self._live_load_more_btn: ctk.CTkButton | None = None

    def _stop_live_loop(self) -> None:
        self._play_sfx("click")
        stop_native_video_wallpaper()
        self.log("INFO", "Stopped active native live video wallpaper.")
        self._show_toast("LIVE LOOP STOPPED", THEME["warning"])

    def _quick_live(self, query: str) -> None:
        self._play_sfx("click")
        self.live_entry.delete(0, "end")
        self.live_entry.insert(0, query)
        self._run_live_search(query)

    def _reload_new_live(self) -> None:
        if self._live_loading:
            return
        self._play_sfx("ignite")
        self.live_page += 1
        self._run_live_search(self.live_entry.get(), append=False, preserve_page=True)

    def _run_live_search(self, query: str, append: bool = False, preserve_page: bool = False) -> None:
        if append and self._live_loading:
            return
        self._live_loading = True
        if not append:
            if not preserve_page:
                self.live_page = 1
                self._seen_live_urls.clear()
            if getattr(self, "_live_bar", None) is not None:
                try:
                    self._live_bar.stop()
                except Exception:
                    pass
                self._live_bar = None
            for widget in self.live_scroll.winfo_children():
                widget.destroy()
            self.live_thumbs.clear()
            self.live_scroll._parent_canvas.yview_moveto(0.0)
            ctk.CTkLabel(
                self.live_scroll,
                text=f"SEARCHING 4K LIVE LOOPS (PAGE {self.live_page})...",
                text_color=THEME["accent_magenta"],
                font=ctk.CTkFont(family=self.font_mono, size=12, weight="bold"),
            ).grid(row=0, column=0, columnspan=3, pady=(36, 10))
            self._live_bar = ctk.CTkProgressBar(
                self.live_scroll,
                mode="indeterminate",
                width=280,
                height=6,
                corner_radius=3,
                fg_color=THEME["bg_input"],
                progress_color=THEME["accent_magenta"],
            )
            self._live_bar.grid(row=1, column=0, columnspan=3, pady=(0, 32))
            self._live_bar.start()
            self.live_entry.configure(state="normal")
            self.after_idle(lambda: self.live_entry._entry.focus_set())
        else:
            self.live_page += 1
            if self._live_load_more_btn:
                self._live_load_more_btn.configure(state="disabled", text="LOADING MORE 4K LOOPS...")

        page = self.live_page

        def worker() -> None:
            try:
                items = search_discover("Live Videos (4K)", query=query, page=page)
                fresh_items: list[DiscoverItem] = []
                for it in items:
                    if it.full_url not in self._seen_live_urls:
                        self._seen_live_urls.add(it.full_url)
                        fresh_items.append(it)
                if not fresh_items and not append and items:
                    fresh_items = items

                def _fetch_thumb(it: DiscoverItem) -> tuple[DiscoverItem, Image.Image | None] | None:
                    try:
                        r = http_get(it.thumb_url, headers=DEFAULT_HEADERS, timeout=7)
                        if r.ok:
                            with Image.open(io.BytesIO(r.content)) as im:
                                # Strictly landscape live wallpapers only (>= 1.25 aspect ratio)
                                if im.width < im.height * 1.25:
                                    return None
                                cp = im.copy()
                                cp.thumbnail((560, 320), Image.Resampling.LANCZOS)
                                return it, cp
                    except Exception:
                        pass
                    return None

                with ThreadPoolExecutor(max_workers=8) as pool:
                    raw_loaded = list(pool.map(_fetch_thumb, fresh_items[:36]))
                loaded = [pair for pair in raw_loaded if pair is not None]

                self.after(0, lambda: self._render_live_results(loaded, append=append))
            except Exception as exc:
                self.log("ERROR", f"Live Video search failed: {exc}")
                self._live_loading = False

        threading.Thread(target=worker, daemon=True).start()

    def _render_live_results(
        self, loaded: list[tuple[DiscoverItem, Image.Image | None]], append: bool = False
    ) -> None:
        self._live_loading = False
        if self._live_load_more_btn:
            self._live_load_more_btn.destroy()
            self._live_load_more_btn = None

        if not append:
            if getattr(self, "_live_bar", None) is not None:
                try:
                    self._live_bar.stop()
                except Exception:
                    pass
                self._live_bar = None
            for widget in self.live_scroll.winfo_children():
                widget.destroy()
            self.live_thumbs.clear()
            start_idx = 0
        else:
            start_idx = len(self.live_thumbs)

        if not loaded and not append:
            ctk.CTkLabel(
                self.live_scroll,
                text="NO NEW LIVE LOOPS FOUND. TRY ANOTHER QUERY.",
                text_color=THEME["text_muted"],
                font=ctk.CTkFont(family=self.font_mono, size=12),
            ).grid(row=0, column=0, columnspan=3, pady=40)
            return

        self._render_live_batch(loaded, start_idx, 0)

    def _render_live_batch(
        self,
        loaded: list[tuple[DiscoverItem, Image.Image | None]],
        start_idx: int,
        offset: int,
    ) -> None:
        batch_end = min(offset + 6, len(loaded))
        for i in range(offset, batch_end):
            item, pil_img = loaded[i]
            idx = start_idx + i
            row, col = divmod(idx, 3)
            card = ctk.CTkFrame(
                self.live_scroll,
                fg_color=THEME["bg_card"],
                corner_radius=2,
                border_width=1,
                border_color=THEME["border_glass"],
            )
            card.grid(row=row, column=col, sticky="nsew", padx=5, pady=5)
            card.grid_columnconfigure(0, weight=1)

            if pil_img is not None:
                disp_w = 310
                disp_h = max(140, min(195, int(disp_w * pil_img.height / max(1, pil_img.width))))
                ctk_img = ctk.CTkImage(pil_img, pil_img, size=(disp_w, disp_h))
                self.live_thumbs.append(ctk_img)
                img_lbl = ctk.CTkLabel(card, image=ctk_img, text="")
                img_lbl.grid(row=0, column=0, padx=6, pady=(6, 4))
                img_lbl.bind("<Enter>", lambda _e, c=card, lbl=img_lbl, st=ctk_img, it=item: self._schedule_hover_preview(c, lbl, st, it), add="+")
                img_lbl.bind("<Leave>", lambda _e, c=card: self._cancel_hover_preview(c), add="+")

            card.bind("<Leave>", lambda _e, c=card: self._cancel_hover_preview(c), add="+")

            ctk.CTkLabel(
                card,
                text=item.title[:30],
                font=ctk.CTkFont(family=self.font_ui, size=12, weight="bold"),
                text_color=THEME["text_primary"],
            ).grid(row=1, column=0, sticky="w", padx=8, pady=(0, 6))

            btn_row = ctk.CTkFrame(card, fg_color="transparent")
            btn_row.grid(row=3, column=0, sticky="ew", padx=8, pady=(0, 8))
            btn_row.grid_columnconfigure(0, weight=1)

            ctk.CTkButton(
                btn_row,
                text="DEPLOY 4K",
                height=28,
                corner_radius=2,
                fg_color=THEME["accent_magenta"],
                hover_color=THEME["accent_magenta_hover"],
                font=ctk.CTkFont(family=self.font_mono, size=10, weight="bold"),
                command=lambda it=item: self._select_live_item(it),
            ).grid(row=0, column=0, sticky="ew")

        if batch_end < len(loaded):
            self.after(16, lambda: self._render_live_batch(loaded, start_idx, batch_end))
            return

        next_row = (start_idx + len(loaded) + 2) // 3 + 1
        self._live_load_more_btn = ctk.CTkButton(
            self.live_scroll,
            text="LOAD MORE 4K LOOPS //",
            height=34,
            corner_radius=2,
            fg_color=THEME["bg_card"],
            hover_color=THEME["bg_card_hover"],
            border_width=1,
            border_color=THEME["accent_magenta"],
            text_color=THEME["accent_magenta"],
            font=ctk.CTkFont(family=self.font_hud, size=11, weight="bold"),
            command=lambda: self._run_live_search(self.live_entry.get(), append=True),
        )
        self._live_load_more_btn.grid(row=next_row, column=0, columnspan=3, pady=10, padx=12, sticky="ew")

    def _enable_fast_scroll(self, scroll_frame: ctk.CTkScrollableFrame) -> None:
        """Register fast Windows mousewheel scrolling (150px per notch)."""
        if not hasattr(self, "_fast_scroll_targets"):
            self._fast_scroll_targets: list[ctk.CTkScrollableFrame] = []
            # Replace CTk's 1px-per-unit handler so scrolling is responsive
            self.bind_all("<MouseWheel>", self._on_global_mousewheel)
        if scroll_frame not in self._fast_scroll_targets:
            self._fast_scroll_targets.append(scroll_frame)

    def _on_global_mousewheel(self, event: Any) -> str | None:
        """Scroll whichever visible CTkScrollableFrame contains the cursor by ~150px per notch."""
        targets = getattr(self, "_fast_scroll_targets", [])
        mx, my = self.winfo_pointerxy()
        for sf in targets:
            if not sf.winfo_viewable():
                continue
            rx, ry = sf.winfo_rootx(), sf.winfo_rooty()
            rw, rh = sf.winfo_width(), sf.winfo_height()
            if rx <= mx <= rx + rw and ry <= my <= ry + rh:
                # CTkScrollableFrame uses 1px per unit by default -> 150 units = 150px per notch
                notches = -event.delta / 120.0
                pixels = int(notches * 150)
                if pixels == 0:
                    pixels = -150 if event.delta > 0 else 150
                sf._parent_canvas.yview_scroll(pixels, "units")
                # Check infinite scroll only when user scrolls down
                if pixels > 0:
                    try:
                        _top, bottom = sf._parent_canvas.yview()
                        if bottom >= 0.85:
                            if sf is self.discover_scroll and not self._discover_loading and len(self.discover_thumbs) >= 6:
                                self._run_discover_search(self.discover_entry.get(), append=True)
                            elif sf is self.live_scroll and not self._live_loading and len(self.live_thumbs) >= 6:
                                self._run_live_search(self.live_entry.get(), append=True)
                    except Exception:
                        pass
                return "break"
        return None

    def _reload_new_wallpapers(self) -> None:
        """Advance to the next page and replace the grid with strictly unseen wallpapers."""
        if self._discover_loading:
            return
        self._play_sfx("ignite")
        self.discover_page += 1
        self._run_discover_search(self.discover_entry.get(), append=False, preserve_page=True)

    def _quick_live_discover(self) -> None:
        self._play_sfx("ignite")
        self.tabs.set("LIVE WALLPAPERS")

    def _quick_discover(self, query: str) -> None:
        self._play_sfx("click")
        self.discover_entry.delete(0, "end")
        if query:
            self.discover_entry.insert(0, query)
        self._run_discover_search(query)

    def _min_res_and_ratios(self) -> tuple[str, str]:
        choice = self.discover_res_var.get()
        if choice == getattr(self, "_auto_fit_label", "") or choice.startswith("Auto Fit"):
            sw, sh = get_physical_screen_size()
            ratio = sw / max(1, sh)
            if abs(ratio - 21 / 9) < 0.15:
                ratios = "21x9"
            elif abs(ratio - 32 / 9) < 0.2:
                ratios = "32x9"
            elif abs(ratio - 16 / 10) < 0.08:
                ratios = "16x10,16x9"
            elif abs(ratio - 16 / 9) < 0.08:
                ratios = "16x9,16x10"
            else:
                ratios = "16x10,16x9"
            min_r = f"{sw}x{sh}" if sw >= 1920 and sh >= 1080 else "1920x1080"
            return min_r, ratios
        if choice == "4K+ Only":
            return "3840x2160", "16x10,16x9"
        if choice == "Ultrawide":
            return "3440x1440", "21x9"
        return "1920x1080", ""

    def _check_infinite_scroll(self) -> None:
        """Auto-load next page when scrolling near the bottom of Web Discover or Live Wallpapers."""
        try:
            active = self.tabs.get()
            if active == "WEB DISCOVER" and not self._discover_loading and len(self.discover_thumbs) >= 6:
                _top, bottom = self.discover_scroll._parent_canvas.yview()
                if bottom >= 0.85:
                    self._run_discover_search(self.discover_entry.get(), append=True)
            elif active == "LIVE WALLPAPERS" and not self._live_loading and len(self.live_thumbs) >= 6:
                _top, bottom = self.live_scroll._parent_canvas.yview()
                if bottom >= 0.85:
                    self._run_live_search(self.live_entry.get(), append=True)
        except Exception:
            pass
        self.after(400, self._check_infinite_scroll)

    def _run_discover_search(self, query: str, append: bool = False, preserve_page: bool = False) -> None:
        if append and self._discover_loading:
            return
        self._discover_loading = True
        source = self.discover_source_var.get()
        min_res, ratios = self._min_res_and_ratios()
        if not append:
            if not preserve_page:
                self.discover_page = 1
                self._seen_discover_urls.clear()
            if getattr(self, "_disc_bar", None) is not None:
                try:
                    self._disc_bar.stop()
                except Exception:
                    pass
                self._disc_bar = None
            for widget in self.discover_scroll.winfo_children():
                widget.destroy()
            self.discover_thumbs.clear()
            self.discover_scroll._parent_canvas.yview_moveto(0.0)
            ctk.CTkLabel(
                self.discover_scroll,
                text=f"SEARCHING {source.upper()} (PAGE {self.discover_page})...",
                text_color=THEME["accent_cyan"],
                font=ctk.CTkFont(family=self.font_mono, size=12, weight="bold"),
            ).grid(row=0, column=0, columnspan=3, pady=(36, 10))
            self._disc_bar = ctk.CTkProgressBar(
                self.discover_scroll,
                mode="indeterminate",
                width=280,
                height=6,
                corner_radius=3,
                fg_color=THEME["bg_input"],
                progress_color=THEME["accent_cyan"],
            )
            self._disc_bar.grid(row=1, column=0, columnspan=3, pady=(0, 32))
            self._disc_bar.start()
            self.discover_entry.configure(state="normal")
            self.after_idle(lambda: self.discover_entry._entry.focus_set())
        else:
            self.discover_page += 1
            if self._discover_load_more_btn:
                self._discover_load_more_btn.configure(state="disabled", text="STREAMING NEXT BATCH...")

        page = self.discover_page

        def worker() -> None:
            try:
                items = search_discover(source, query=query, page=page, min_res=min_res, ratios=ratios)
                # Strictly exclude any wallpaper already seen in this session
                fresh_items: list[DiscoverItem] = []
                for it in items:
                    if it.full_url not in self._seen_discover_urls and it.thumb_url not in self._seen_discover_urls:
                        self._seen_discover_urls.add(it.full_url)
                        self._seen_discover_urls.add(it.thumb_url)
                        fresh_items.append(it)

                if not fresh_items and not append and items:
                    fresh_items = items

                def _fetch_thumb(it: DiscoverItem) -> tuple[DiscoverItem, Image.Image | None] | None:
                    try:
                        hdrs = dict(DEFAULT_HEADERS)
                        if "pinimg.com" in it.thumb_url.lower():
                            hdrs["Referer"] = "https://www.pinterest.com/"
                        r = http_get(it.thumb_url, headers=hdrs, timeout=7)
                        if r.ok:
                            with Image.open(io.BytesIO(r.content)) as im:
                                # Strictly reject portrait & square thumbnails (require landscape >= 1.25 ratio)
                                if im.width < im.height * 1.25:
                                    return None
                                cp = im.copy()
                                cp.thumbnail((560, 320), Image.Resampling.LANCZOS)
                                return it, cp
                    except Exception:
                        pass
                    return None

                with ThreadPoolExecutor(max_workers=12) as pool:
                    raw_loaded = list(pool.map(_fetch_thumb, fresh_items[:56]))
                loaded = [pair for pair in raw_loaded if pair is not None]

                self.after(0, lambda: self._render_discover_results(loaded, append=append))
            except Exception as exc:
                self.log("ERROR", f"Web Discover failed ({source}): {exc}")
                self._discover_loading = False
                if not append:
                    self.after(0, lambda: self._render_discover_error(str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def _render_discover_error(self, msg: str) -> None:
        for widget in self.discover_scroll.winfo_children():
            widget.destroy()
        ctk.CTkLabel(
            self.discover_scroll,
            text=f"FEED ERROR:\n{msg[:120]}",
            text_color=THEME["error"],
            font=ctk.CTkFont(family=self.font_mono, size=11),
        ).grid(row=0, column=0, columnspan=2, pady=40)

    def _render_discover_results(
        self, loaded: list[tuple[DiscoverItem, Image.Image | None]], append: bool = False
    ) -> None:
        self._discover_loading = False
        if self._discover_load_more_btn:
            self._discover_load_more_btn.destroy()
            self._discover_load_more_btn = None

        if not append:
            if getattr(self, "_disc_bar", None) is not None:
                try:
                    self._disc_bar.stop()
                except Exception:
                    pass
                self._disc_bar = None
            for widget in self.discover_scroll.winfo_children():
                widget.destroy()
            self.discover_thumbs.clear()
            start_idx = 0
        else:
            start_idx = len(self.discover_thumbs)

        if not loaded and not append:
            ctk.CTkLabel(
                self.discover_scroll,
                text="NO TARGETS FOUND.",
                text_color=THEME["text_muted"],
                font=ctk.CTkFont(family=self.font_mono, size=12),
            ).grid(row=0, column=0, columnspan=2, pady=40)
            return

        self._render_discover_batch(loaded, start_idx, 0)

    def _render_discover_batch(
        self,
        loaded: list[tuple[DiscoverItem, Image.Image | None]],
        start_idx: int,
        offset: int,
    ) -> None:
        batch_end = min(offset + 6, len(loaded))
        for i in range(offset, batch_end):
            item, pil_img = loaded[i]
            idx = start_idx + i
            row, col = divmod(idx, 3)
            card = ctk.CTkFrame(
                self.discover_scroll,
                fg_color=THEME["bg_card"],
                corner_radius=2,
                border_width=1,
                border_color=THEME["border_glass"],
            )
            card.grid(row=row, column=col, sticky="nsew", padx=5, pady=5)
            card.grid_columnconfigure(0, weight=1)

            if pil_img is not None:
                disp_w = 310
                disp_h = max(140, min(195, int(disp_w * pil_img.height / max(1, pil_img.width))))
                ctk_img = ctk.CTkImage(pil_img, pil_img, size=(disp_w, disp_h))
                self.discover_thumbs.append(ctk_img)
                img_lbl = ctk.CTkLabel(card, image=ctk_img, text="")
                img_lbl.grid(row=0, column=0, padx=6, pady=(6, 4))

            ctk.CTkLabel(
                card,
                text=item.title[:28],
                font=ctk.CTkFont(family=self.font_ui, size=12, weight="bold"),
                text_color=THEME["text_primary"],
            ).grid(row=1, column=0, sticky="w", padx=8)

            ctk.CTkLabel(
                card,
                text=item.source.upper(),
                font=ctk.CTkFont(family=self.font_mono, size=10),
                text_color=THEME["accent_violet"],
            ).grid(row=2, column=0, sticky="w", padx=8, pady=(0, 6))

            btn_row = ctk.CTkFrame(card, fg_color="transparent")
            btn_row.grid(row=3, column=0, sticky="ew", padx=8, pady=(0, 8))
            btn_row.grid_columnconfigure((0, 1, 2), weight=1)

            ctk.CTkButton(
                btn_row,
                text="PREVIEW",
                height=26,
                corner_radius=2,
                fg_color=THEME["bg_glass"],
                hover_color=THEME["bg_card_hover"],
                border_width=1,
                border_color=THEME["border_glass"],
                font=ctk.CTkFont(family=self.font_mono, size=10, weight="bold"),
                command=lambda it=item: self._select_discover_item(it, auto_apply=False),
            ).grid(row=0, column=0, sticky="ew", padx=(0, 3))

            ctk.CTkButton(
                btn_row,
                text="DESKTOP",
                height=26,
                corner_radius=2,
                fg_color=THEME["accent_cyan"],
                hover_color=THEME["accent_magenta"],
                text_color="#05070E",
                font=ctk.CTkFont(family=self.font_mono, size=10, weight="bold"),
                command=lambda it=item: self._select_discover_item(it, auto_apply=True, target_override="Desktop"),
            ).grid(row=0, column=1, sticky="ew", padx=3)

            ctk.CTkButton(
                btn_row,
                text="LOCK SCREEN",
                height=26,
                corner_radius=2,
                fg_color=THEME["accent_magenta"],
                hover_color=THEME["accent_magenta_hover"],
                font=ctk.CTkFont(family=self.font_mono, size=10, weight="bold"),
                command=lambda it=item: self._select_discover_item(it, auto_apply=True, target_override="Lock Screen"),
            ).grid(row=0, column=2, sticky="ew", padx=(3, 0))

        if batch_end < len(loaded):
            self.after(16, lambda: self._render_discover_batch(loaded, start_idx, batch_end))
            return

        next_row = (start_idx + len(loaded) + 2) // 3 + 1
        self._discover_load_more_btn = ctk.CTkButton(
            self.discover_scroll,
            text="LOAD MORE TARGETS //",
            height=34,
            corner_radius=2,
            fg_color=THEME["bg_card"],
            hover_color=THEME["bg_card_hover"],
            border_width=1,
            border_color=THEME["accent_cyan"],
            text_color=THEME["accent_cyan"],
            font=ctk.CTkFont(family=self.font_hud, size=11, weight="bold"),
            command=lambda: self._run_discover_search(self.discover_entry.get(), append=True),
        )
        self._discover_load_more_btn.grid(row=next_row, column=0, columnspan=3, pady=10, padx=12, sticky="ew")

    def _select_discover_item(
        self,
        item: DiscoverItem,
        auto_apply: bool = False,
        target_override: str | None = None,
    ) -> None:
        if self._busy:
            return
        if target_override:
            self.deploy_target_var.set(target_override)
        self._play_sfx("ignite")
        self.url_entry.delete(0, "end")
        self.url_entry.insert(0, item.full_url)
        self.log("INFO", f"Target locked from {item.source}: {item.full_url}")
        self._analyze_url(item.full_url, auto_apply=auto_apply)

    def _schedule_hover_preview(
        self, card: ctk.CTkFrame, thumb_lbl: ctk.CTkLabel, static_img: ctk.CTkImage, item: DiscoverItem
    ) -> None:
        if self._hover_after_id:
            try:
                self.after_cancel(self._hover_after_id)
            except Exception:
                pass
        self._hover_after_id = self.after(
            180, lambda: self._show_hover_preview(card, thumb_lbl, static_img, item)
        )

    def _cancel_hover_preview(self, card: ctk.CTkFrame) -> None:
        mx, my = self.winfo_pointerxy()
        rx, ry = card.winfo_rootx(), card.winfo_rooty()
        rw, rh = card.winfo_width(), card.winfo_height()
        if rx <= mx <= rx + rw and ry <= my <= ry + rh:
            return
        if self._hover_after_id:
            try:
                self.after_cancel(self._hover_after_id)
            except Exception:
                pass
            self._hover_after_id = None
        if self._anim_after_id:
            try:
                self.after_cancel(self._anim_after_id)
            except Exception:
                pass
            self._anim_after_id = None
        if self._active_anim_lbl is not None and self._active_static_img is not None:
            try:
                if self._active_anim_lbl.winfo_exists():
                    self._active_anim_lbl.configure(image=self._active_static_img)
            except Exception:
                pass
        self._active_anim_lbl = None
        self._active_static_img = None

    def _show_hover_preview(
        self, card: ctk.CTkFrame, thumb_lbl: ctk.CTkLabel, static_img: ctk.CTkImage, item: DiscoverItem
    ) -> None:
        cached_frames = self._live_frame_cache.get(item.full_url)
        if cached_frames:
            self._start_thumb_animation(card, thumb_lbl, static_img, cached_frames)
            return

        target_size = static_img._size

        def worker() -> None:
            stream = self._preview_url_cache.get(item.full_url) or resolve_preview_url(item.full_url)
            self._preview_url_cache[item.full_url] = stream
            raw_frames = extract_preview_frames(stream, max_frames=8)
            if not raw_frames:
                return
            pil_frames: list[Image.Image] = []
            for raw in raw_frames:
                try:
                    with Image.open(io.BytesIO(raw)) as im:
                        cp = im.copy()
                        cp.thumbnail(target_size, Image.Resampling.BILINEAR)
                        pil_frames.append(cp)
                except Exception:
                    pass

            def _build_and_play() -> None:
                if not pil_frames or not thumb_lbl.winfo_exists():
                    return
                ctk_frames = [ctk.CTkImage(p, p, size=target_size) for p in pil_frames]
                self._live_frame_cache[item.full_url] = ctk_frames
                self._start_thumb_animation(card, thumb_lbl, static_img, ctk_frames)

            self.after(0, _build_and_play)

        threading.Thread(target=worker, daemon=True).start()

    def _start_thumb_animation(
        self,
        card: ctk.CTkFrame,
        thumb_lbl: ctk.CTkLabel,
        static_img: ctk.CTkImage,
        frames: list[ctk.CTkImage],
        idx: int = 0,
    ) -> None:
        if not frames or not thumb_lbl.winfo_exists():
            return
        mx, my = self.winfo_pointerxy()
        rx, ry = card.winfo_rootx(), card.winfo_rooty()
        if not (rx <= mx <= rx + card.winfo_width() and ry <= my <= ry + card.winfo_height()):
            thumb_lbl.configure(image=static_img)
            return

        self._active_anim_lbl = thumb_lbl
        self._active_static_img = static_img
        thumb_lbl.configure(image=frames[idx % len(frames)])
        self._anim_after_id = self.after(
            180,
            lambda: self._start_thumb_animation(card, thumb_lbl, static_img, frames, idx + 1),
        )

    def _select_live_item(self, item: DiscoverItem) -> None:
        if self._busy:
            return
        self._play_sfx("ignite")
        self.url_entry.delete(0, "end")
        self.url_entry.insert(0, item.full_url)
        self.log("INFO", f"Deploying 4K live wallpaper from {item.source}: {item.full_url}")
        res = ExtractionResult(
            source_url=item.full_url,
            image_url=item.full_url,
            title=item.title,
            format_name="MP4",
            is_video=True,
        )
        self.current_result = res
        self._on_apply_clicked(apply_to_desktop=True)

    def _open_builtin_browser(self) -> None:
        self._play_sfx("click")
        if self._browser_proc and self._browser_proc.poll() is None:
            self.log("INFO", "Built-in Web Browser is already active.")
            return

        start_url = self.url_entry.get().strip()
        if not start_url.startswith(("http://", "https://")):
            start_url = "https://wallhaven.cc/toplist"

        self.log("INFO", f"Launching Edge WebView2 Browser -> {start_url}")
        cmd = (
            [sys.executable, "--web-browser", start_url]
            if getattr(sys, "frozen", False)
            else [sys.executable, "-m", "apexwall.web_browser", start_url]
        )
        self._browser_proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )

        def listen_browser() -> None:
            assert self._browser_proc is not None and self._browser_proc.stdout is not None
            for line in self._browser_proc.stdout:
                line = line.strip()
                if line.startswith("APEXWALL_SELECT:"):
                    try:
                        payload = json.loads(line[len("APEXWALL_SELECT:") :])
                        chosen = payload.get("image_url") or payload.get("page_url") or ""
                        if chosen:
                            self.after(0, lambda u=chosen: self._on_browser_picked(u))
                    except Exception as exc:
                        self.log("WARN", f"Browser selection parse error: {exc}")

        threading.Thread(target=listen_browser, daemon=True).start()

    def _on_browser_picked(self, url: str) -> None:
        self._play_sfx("ignite")
        self.url_entry.delete(0, "end")
        self.url_entry.insert(0, url)
        self.log("SUCCESS", f"Captured from Web Browser: {url}")
        self.lift()
        self.focus_force()
        self._analyze_url(url, auto_apply=False)

    # ------------------------------------------------------------------ #
    # Drag & Drop + Helpers
    # ------------------------------------------------------------------ #
    def _setup_drag_and_drop(self) -> None:
        if not DND_AVAILABLE:
            return
        try:
            self.drop_target_register(DND_FILES, DND_TEXT)
            self.dnd_bind("<<Drop>>", self._handle_drop)
        except Exception as exc:
            self.log("WARN", f"Drag-and-drop registration skipped: {exc}")

    def _handle_drop(self, event: Any) -> None:
        raw_data = str(getattr(event, "data", "")).strip()
        if not raw_data:
            return
        if raw_data.startswith("{") and "}" in raw_data:
            raw_data = raw_data[1 : raw_data.index("}")]
        self._play_sfx("ignite")
        self.url_entry.delete(0, "end")
        self.url_entry.insert(0, raw_data)
        self.log("INFO", f"Dropped target: {raw_data}")
        self._on_analyze_clicked()

    def _paste_clipboard(self) -> None:
        self._play_sfx("click")
        try:
            text = self.clipboard_get().strip()
            self.url_entry.delete(0, "end")
            self.url_entry.insert(0, text)
        except tk.TclError:
            self.log("WARN", "Clipboard empty.")

    def _browse_local_file(self) -> None:
        self._play_sfx("click")
        path = filedialog.askopenfilename(
            title="Select Wallpaper Image or Video",
            filetypes=[
                ("Images & Videos", "*.png *.jpg *.jpeg *.webp *.bmp *.mp4 *.webm *.mkv"),
                ("All Files", "*.*"),
            ],
        )
        if path:
            self.url_entry.delete(0, "end")
            self.url_entry.insert(0, path)
            self._on_analyze_clicked()

    def _open_wallpapers_folder(self) -> None:
        self._play_sfx("click")
        ensure_directories()
        target = LIVE_DIR if self.live_mode_var.get() else WALLPAPERS_DIR
        os.startfile(str(target))

    def log(self, level: str, message: str) -> None:
        timestamp = datetime.now().strftime("%H:%M:%S")
        line = f"[{timestamp}] [{level}] {message}\n"

        def _append() -> None:
            self.log_box.configure(state="normal")
            self.log_box.insert("end", line)
            self.log_box.see("end")
            self.log_box.configure(state="disabled")

        self.after(0, _append)

    def _clear_log(self) -> None:
        self._play_sfx("click")
        self.log_box.configure(state="normal")
        self.log_box.delete("1.0", "end")
        self.log_box.configure(state="disabled")

    def _set_busy(self, busy: bool, status_text: str) -> None:
        self._busy = busy

        def _update() -> None:
            self.status_label.configure(text=status_text.upper())
            if busy:
                self.progress_bar.configure(mode="indeterminate", progress_color=THEME["accent_magenta"])
                self.progress_bar.start()
                self.fetch_btn.configure(state="disabled")
                self.apply_btn.configure(state="disabled")
                self.save_only_btn.configure(state="disabled")
            else:
                self.progress_bar.stop()
                self.progress_bar.configure(mode="determinate", progress_color=THEME["accent_cyan"])
                self.progress_bar.set(1.0)
                self.fetch_btn.configure(state="normal")
                if self.current_result is not None:
                    self.apply_btn.configure(state="normal")
                    self.save_only_btn.configure(state="normal")

        self.after(0, _update)

    # ------------------------------------------------------------------ #
    # Extraction & Deployment Workflows
    # ------------------------------------------------------------------ #
    def _on_analyze_clicked(self) -> None:
        if self._busy:
            return
        raw_input = self.url_entry.get().strip()
        if not raw_input:
            self._play_sfx("error")
            self._show_toast("INPUT REQUIRED // PASTE URL OR DROP FILE", THEME["warning"])
            return
        self._play_sfx("ignite")
        self._analyze_url(raw_input, auto_apply=False)

    def _analyze_url(self, raw_input: str, auto_apply: bool = False) -> None:
        if self._busy:
            return
        self._set_busy(True, "SCANNING TARGET // PROBING MAX RESOLUTION...")
        live_mode = self.live_mode_var.get()

        def worker() -> None:
            try:
                if Path(raw_input.strip('"')).exists():
                    result = extract_from_local_file(raw_input, log=self.log)
                else:
                    result = extract_from_url(raw_input, live_mode=live_mode, log=self.log)
                self.after(0, lambda: self._on_extract_success(result, auto_apply=auto_apply))
            except Exception as exc:
                self.log("ERROR", str(exc))
                self.after(0, lambda: self._on_extract_error(str(exc)))

        threading.Thread(target=worker, daemon=True).start()

    def _on_extract_success(self, result: ExtractionResult, auto_apply: bool = False) -> None:
        self.current_result = result
        self.target_strip.grid()
        if result.is_video:
            self.preview_label.configure(
                image=None,
                text="LIVE LOOP",
                text_color=THEME["accent_cyan"],
            )
            self.badge_tier.configure(text="LIVE LOOP", text_color=THEME["accent_magenta"])
            self.badge_fmt.configure(text=result.format_name or "VIDEO")
            self.res_pill.configure(text="STREAM")
            self.size_pill.configure(text=_format_bytes(result.file_size))
            self.fmt_pill.configure(text=result.format_name or "MP4")
            self.apply_btn.configure(text="DEPLOY LIVE LOOP //")
            self._set_busy(False, "LIVE TARGET READY")
            if auto_apply:
                self._on_apply_clicked(apply_to_desktop=True)
            return

        with Image.open(io.BytesIO(result.image_bytes)) as img:
            preview = img.copy()
            preview.thumbnail((128, 72), Image.Resampling.LANCZOS)
            self.preview_ctk_image = ctk.CTkImage(
                light_image=preview,
                dark_image=preview,
                size=preview.size,
            )
            swatches = _extract_palette(preview, count=6)

        self.preview_label.configure(image=self.preview_ctk_image, text="")
        self._render_palette_swatches(swatches)

        tier = _resolution_tier(result.width, result.height)
        self.badge_tier.configure(text=tier, text_color=THEME["accent_cyan"])
        self.badge_fmt.configure(text=f"RAW {result.format_name} -> PNG")

        self.res_pill.configure(text=f"{result.width}×{result.height}")
        self.size_pill.configure(text=_format_bytes(result.file_size))
        self.fmt_pill.configure(text=result.format_name)
        self.apply_btn.configure(text="DEPLOY LOSSLESS //")
        self._set_busy(False, f"TARGET LOCKED // {result.width}×{result.height} {tier}")

        if auto_apply:
            self._on_apply_clicked(apply_to_desktop=True)

    def _on_extract_error(self, message: str) -> None:
        self._play_sfx("error")
        self.current_result = None
        self._set_busy(False, f"ERROR // {message[:70]}")
        self._show_toast(f"EXTRACTION FAILED // {message[:48]}", THEME["error"])
        self.tabs.set("SYS LOG")

    def _on_apply_clicked(self, apply_to_desktop: bool = True) -> None:
        if self._busy or self.current_result is None:
            return
        res = self.current_result
        self._set_busy(True, "ENCODING UNCOMPRESSED PNG // DEPLOYING TO WINDOWS...")

        def worker() -> None:
            try:
                if res.is_video:
                    video_path = Path(res.local_path) if res.is_local else download_live_video(res.source_url)
                    self.log("SUCCESS", f"Saved live video loop: {video_path}")
                    if apply_to_desktop:
                        try:
                            msg = set_lively_wallpaper(video_path)
                            self.log("SUCCESS", msg)
                        except FileNotFoundError as exc:
                            self.log("WARN", str(exc))
                    add_history_entry(
                        title=res.title,
                        source_url=res.source_url,
                        image_url=res.image_url,
                        local_path=str(video_path),
                        thumb_path="",
                        width=0,
                        height=0,
                        file_size=video_path.stat().st_size if video_path.exists() else 0,
                        format_name="MP4",
                        media_type="video",
                    )
                    self.after(0, self._refresh_library)
                    self.after(0, self._update_hud_telemetry)
                    self.after(0, lambda: self._play_sfx("deploy"))
                    self.after(0, lambda: self._show_toast(f"LIVE LOOP DEPLOYED // {video_path.name[:28]}"))
                    self._set_busy(False, f"LIVE LOOP ACTIVE // {video_path.name}")
                    return

                png_path, thumb_path = save_lossless_png(res.image_bytes, res.title, res.source_url)
                self.log("INFO", f"Saved uncompressed PNG: {png_path}")

                target = self.deploy_target_var.get()
                if apply_to_desktop:
                    if target in ("Desktop", "Both"):
                        stop_native_video_wallpaper()
                        for note in apply_wallpaper(png_path):
                            self.log("SUCCESS", note)
                        self._sync_taskbar_to_image(png_path)
                    if target in ("Lock Screen", "Both"):
                        for note in apply_lockscreen(png_path):
                            self.log("SUCCESS", note)

                add_history_entry(
                    title=res.title,
                    source_url=res.source_url,
                    image_url=res.image_url,
                    local_path=str(png_path),
                    thumb_path=str(thumb_path),
                    width=res.width,
                    height=res.height,
                    file_size=png_path.stat().st_size,
                    format_name="PNG",
                    media_type="image",
                )
                self.after(0, self._refresh_library)
                self.after(0, self._update_hud_telemetry)
                self.after(0, lambda: self._play_sfx("deploy"))
                target_tag = target.upper()
                toast_msg = (
                    f"{target_tag} DEPLOYED // {res.width}×{res.height}"
                    if apply_to_desktop
                    else f"ARCHIVED TO VAULT // {res.width}×{res.height}"
                )
                self.after(0, lambda m=toast_msg: self._show_toast(m))
                self._set_busy(False, toast_msg)
            except Exception as exc:
                self.log("ERROR", f"Deploy failed: {exc}")
                self.after(0, lambda: self._play_sfx("error"))
                self.after(0, lambda e=str(exc): self._show_toast(f"DEPLOY ERROR // {e[:45]}", THEME["error"]))
                self._set_busy(False, f"FAILED // {str(exc)[:60]}")

        threading.Thread(target=worker, daemon=True).start()

    # ------------------------------------------------------------------ #
    # History Gallery
    # ------------------------------------------------------------------ #
    def _refresh_library(self) -> None:
        for widget in self.library_scroll.winfo_children():
            widget.destroy()
        self.library_thumbs.clear()

        entries = load_history()
        if not entries:
            ctk.CTkLabel(
                self.library_scroll,
                text="VAULT EMPTY // DEPLOYED WALLPAPERS APPEAR HERE",
                text_color=THEME["text_muted"],
                font=ctk.CTkFont(family=self.font_mono, size=12),
            ).grid(row=0, column=0, columnspan=2, pady=60)
            return

        for idx, entry in enumerate(entries):
            row, col = divmod(idx, 3)
            card = ctk.CTkFrame(
                self.library_scroll,
                fg_color=THEME["bg_card"],
                corner_radius=2,
                border_width=1,
                border_color=THEME["border_glass"],
            )
            card.grid(row=row, column=col, sticky="nsew", padx=5, pady=5)
            card.grid_columnconfigure(0, weight=1)
            self._bind_hover_glow(card, THEME["border_glass"], THEME["accent_magenta"])

            thumb_path = entry.get("thumb_path", "")
            w, h = entry.get("width", 0), entry.get("height", 0)
            res_tag = f"{w}×{h}" if w else "LIVE"

            if thumb_path and Path(thumb_path).exists():
                try:
                    with Image.open(thumb_path) as im:
                        im_copy = im.copy()
                        im_copy.thumbnail((560, 320), Image.Resampling.LANCZOS)
                        disp_w = 290
                        disp_h = max(140, min(185, int(disp_w * im_copy.height / max(1, im_copy.width))))
                        ctk_img = ctk.CTkImage(im_copy, im_copy, size=(disp_w, disp_h))
                        self.library_thumbs.append(ctk_img)
                        ctk.CTkLabel(card, image=ctk_img, text="").grid(row=0, column=0, padx=6, pady=(6, 4))
                except Exception:
                    self._render_placeholder_thumb(card, entry)
            else:
                self._render_placeholder_thumb(card, entry)

            title = (entry.get("title") or "Wallpaper")[:28]
            ctk.CTkLabel(
                card,
                text=title,
                font=ctk.CTkFont(family=self.font_ui, size=12, weight="bold"),
                text_color=THEME["text_primary"],
            ).grid(row=1, column=0, sticky="w", padx=8)

            ctk.CTkLabel(
                card,
                text=f"{entry.get('format_name', 'PNG')} • {_format_bytes(int(entry.get('file_size') or 0))}",
                font=ctk.CTkFont(family=self.font_mono, size=10),
                text_color=THEME["accent_violet"],
            ).grid(row=2, column=0, sticky="w", padx=8, pady=(0, 6))

            btn_row = ctk.CTkFrame(card, fg_color="transparent")
            btn_row.grid(row=3, column=0, sticky="ew", padx=8, pady=(0, 8))
            btn_row.grid_columnconfigure(0, weight=1)

            ctk.CTkButton(
                btn_row,
                text="DESKTOP",
                height=26,
                corner_radius=2,
                fg_color=THEME["accent_cyan"],
                hover_color=THEME["accent_magenta"],
                text_color="#05070E",
                font=ctk.CTkFont(family=self.font_mono, size=10, weight="bold"),
                command=lambda e=entry: self._reapply_entry(e, target="Desktop"),
            ).grid(row=0, column=0, sticky="ew", padx=(0, 4))

            next_col = 1
            if entry.get("media_type") != "video":
                ctk.CTkButton(
                    btn_row,
                    text="LOCK",
                    width=54,
                    height=26,
                    corner_radius=2,
                    fg_color=THEME["bg_glass"],
                    hover_color=THEME["bg_card_hover"],
                    border_width=1,
                    border_color=THEME["accent_violet"],
                    text_color=THEME["accent_cyan"],
                    font=ctk.CTkFont(family=self.font_mono, size=10, weight="bold"),
                    command=lambda e=entry: self._reapply_entry(e, target="Lock Screen"),
                ).grid(row=0, column=1, padx=(0, 4))
                next_col = 2

            ctk.CTkButton(
                btn_row,
                text="DEL",
                width=46,
                height=26,
                corner_radius=2,
                fg_color="#230E18",
                hover_color="#471528",
                border_width=1,
                border_color=THEME["accent_magenta"],
                text_color=THEME["accent_magenta"],
                font=ctk.CTkFont(family=self.font_mono, size=10, weight="bold"),
                command=lambda eid=entry["id"]: self._delete_entry(eid),
            ).grid(row=0, column=next_col)

    def _render_placeholder_thumb(self, card: ctk.CTkFrame, entry: dict[str, Any]) -> None:
        label = "[ VIDEO LOOP ]" if entry.get("media_type") == "video" else "[ WALLPAPER ]"
        ctk.CTkLabel(
            card,
            text=label,
            height=96,
            fg_color=THEME["bg_input"],
            corner_radius=2,
            font=ctk.CTkFont(family=self.font_mono, size=11),
            text_color=THEME["text_muted"],
        ).grid(row=0, column=0, sticky="ew", padx=6, pady=(6, 4))

    def _reapply_entry(self, entry: dict[str, Any], target: str = "Desktop") -> None:
        local_path = entry.get("local_path", "")
        if not local_path or not Path(local_path).exists():
            self._play_sfx("error")
            self.log("ERROR", f"File missing on disk: {local_path}")
            self._show_toast("FILE MISSING ON DISK", THEME["error"])
            return

        def worker() -> None:
            try:
                if entry.get("media_type") == "video":
                    msg = set_lively_wallpaper(local_path)
                    self.log("SUCCESS", msg)
                    toast = f"LIVE LOOP DEPLOYED // {entry.get('title', 'VIDEO')[:24]}"
                elif target == "Lock Screen":
                    for note in apply_lockscreen(local_path):
                        self.log("SUCCESS", note)
                    w, h = entry.get("width", 0), entry.get("height", 0)
                    toast = f"LOCK SCREEN DEPLOYED // {w}×{h}"
                else:
                    stop_native_video_wallpaper()
                    logs = apply_wallpaper(local_path)
                    for note in logs:
                        self.log("SUCCESS", note)
                    self._sync_taskbar_to_image(local_path)
                    w, h = entry.get("width", 0), entry.get("height", 0)
                    toast = f"DESKTOP DEPLOYED // {w}×{h}"
                self.after(0, lambda: self._play_sfx("deploy"))
                self.after(0, lambda t=toast: self._show_toast(t))
                self._set_busy(False, toast)
            except Exception as exc:
                self.log("ERROR", f"Deploy failed: {exc}")
                self.after(0, lambda: self._play_sfx("error"))
                self._set_busy(False, f"ERROR // {str(exc)[:60]}")

        self._set_busy(True, "DEPLOYING FROM VAULT...")
        threading.Thread(target=worker, daemon=True).start()

    def _delete_entry(self, entry_id: str) -> None:
        self._play_sfx("click")
        delete_history_entry(entry_id, delete_files=True)
        self.log("INFO", f"Purged wallpaper {entry_id} from vault.")
        self._refresh_library()
        self._update_hud_telemetry()


def run_app() -> None:
    app = ApexWallApp()
    app.mainloop()
