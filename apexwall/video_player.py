"""Native Windows 10/11 WorkerW desktop video wallpaper player & preview window."""

from __future__ import annotations

import ctypes
import functools
import http.server
import socketserver
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path
from urllib.parse import quote

import webview

GWL_STYLE = -16
WS_CHILD = 0x40000000
WS_POPUP = 0x80000000
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040


def _get_physical_screen() -> tuple[int, int]:
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass
    w = int(ctypes.windll.user32.GetSystemMetrics(0))
    h = int(ctypes.windll.user32.GetSystemMetrics(1))
    return (w, h) if w > 0 and h > 0 else (1920, 1080)


def _find_desktop_host() -> tuple[int, int]:
    """Return (parent_hwnd, shell_defview_hwnd) for Windows 10 & Windows 11 24H2."""
    user32 = ctypes.windll.user32
    progman = user32.FindWindowW("Progman", None)
    if progman:
        result = ctypes.c_ulong(0)
        user32.SendMessageTimeoutW(progman, 0x052C, 0xD, 1, 0, 1000, ctypes.byref(result))

    shell_view = 0
    workerw = 0

    # Windows 11 24H2: SHELLDLL_DefView and WorkerW are children of Progman
    if progman:
        shell_view = user32.FindWindowExW(progman, 0, "SHELLDLL_DefView", None)
        workerw = user32.FindWindowExW(progman, 0, "WorkerW", None)
        if workerw:
            return workerw, shell_view
        if shell_view:
            return progman, shell_view

    # Classic Windows 10/11: WorkerW is a top-level sibling after the window holding SHELLDLL_DefView
    EnumWindowsProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _enum_cb(hwnd: int, _lparam: int) -> bool:
        nonlocal workerw, shell_view
        sv = user32.FindWindowExW(hwnd, 0, "SHELLDLL_DefView", None)
        if sv:
            shell_view = sv
            workerw = user32.FindWindowExW(0, hwnd, "WorkerW", None)
            return False
        return True

    user32.EnumWindows(EnumWindowsProc(_enum_cb), 0)
    return workerw, shell_view


def _start_local_media_server(video_path: Path) -> tuple[int, socketserver.TCPServer]:
    directory = str(video_path.parent)
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=directory)
    handler.log_message = lambda *args, **kwargs: None  # type: ignore

    class _QuietServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True

    server = _QuietServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return port, server


def run_desktop_video(video_path_str: str) -> None:
    """Attach a borderless looping video layer strictly behind Windows desktop icons."""
    video_path = Path(video_path_str).resolve()
    if not video_path.exists():
        raise FileNotFoundError(f"Video not found: {video_path}")

    sw, sh = _get_physical_screen()
    port, server = _start_local_media_server(video_path)
    video_url = f"http://127.0.0.1:{port}/{quote(video_path.name)}"

    html = f"""<!DOCTYPE html>
<html>
<head><meta charset="utf-8">
<style>
  html, body {{ margin:0; padding:0; width:100%; height:100%; overflow:hidden; background:#000; }}
  video {{ width:100vw; height:100vh; object-fit:cover; display:block; }}
</style></head>
<body><video src="{video_url}" autoplay loop muted playsinline></video></body>
</html>"""

    title = "ApexWall_LiveVideoLayer"
    window = webview.create_window(
        title,
        html=html,
        width=sw,
        height=sh,
        x=0,
        y=0,
        frameless=True,
        resizable=False,
        on_top=False,
    )

    def _attach_to_desktop() -> None:
        user32 = ctypes.windll.user32
        parent_hwnd, shell_view = _find_desktop_host()
        if not parent_hwnd:
            return

        rect = wintypes.RECT()
        user32.GetClientRect(parent_hwnd, ctypes.byref(rect))
        pw = max(1, rect.right - rect.left)
        ph = max(1, rect.bottom - rect.top)

        def _do_attach() -> None:
            hwnd = int(window.native.Handle.ToInt64()) if getattr(window, "native", None) else user32.FindWindowW(None, title)
            if not hwnd:
                return
            style = user32.GetWindowLongW(hwnd, GWL_STYLE)
            style = (style & ~WS_POPUP) | WS_CHILD
            user32.SetWindowLongW(hwnd, GWL_STYLE, style)
            user32.SetParent(hwnd, parent_hwnd)
            user32.SetWindowPos(hwnd, 0, 0, 0, pw, ph, SWP_NOACTIVATE | SWP_SHOWWINDOW)

        # Execute SetParent on the WinForms UI thread so Windows does not reject cross-thread parenting
        try:
            import System  # type: ignore

            for _ in range(30):
                if getattr(window, "native", None) is not None and window.native.IsHandleCreated:
                    window.native.Invoke(System.Action(_do_attach))
                    return
                time.sleep(0.05)
        except Exception:
            _do_attach()

    window.events.loaded += _attach_to_desktop
    try:
        webview.start()
    finally:
        server.shutdown()


def run_preview_window(media_url: str, title_text: str = "ApexWall Live Preview") -> None:
    """Open a sleek 840x480 preview window for a live wallpaper MP4 or YouTube URL."""
    if "youtube.com/watch?v=" in media_url or "youtu.be/" in media_url:
        vid_id = media_url.split("v=")[-1].split("&")[0] if "v=" in media_url else media_url.rstrip("/").split("/")[-1]
        embed_url = f"https://www.youtube.com/embed/{vid_id}?autoplay=1&mute=1&loop=1&playlist={vid_id}"
        webview.create_window(title_text, embed_url, width=840, height=480)
        webview.start()
        return

    html = f"""<!DOCTYPE html>
<html>
<head><meta charset="utf-8">
<style>
  html, body {{ margin:0; padding:0; width:100%; height:100%; overflow:hidden; background:#07070D; }}
  video {{ width:100vw; height:100vh; object-fit:contain; display:block; }}
</style></head>
<body><video src="{media_url}" autoplay loop muted controls playsinline></video></body>
</html>"""
    webview.create_window(title_text, html=html, width=840, height=480)
    webview.start()


def run_preview_daemon() -> None:
    """Persistent frameless borderless hover-preview window controlled via stdin JSON lines."""
    import json

    html = """<!DOCTYPE html>
<html>
<head><meta charset="utf-8">
<style>
  html, body { margin:0; padding:0; width:100%; height:100%; overflow:hidden; background:#07070D; }
  video, iframe { width:100vw; height:100vh; object-fit:cover; display:block; border:none; }
</style>
<script>
  function setMedia(url) {
    const root = document.getElementById('root');
    if (url.includes('youtube.com/watch?v=') || url.includes('youtu.be/')) {
      const id = url.includes('v=') ? url.split('v=')[1].split('&')[0] : url.split('/').pop();
      root.innerHTML = `<iframe src="https://www.youtube.com/embed/${id}?autoplay=1&mute=1&controls=0&loop=1&playlist=${id}" allow="autoplay"></iframe>`;
    } else {
      root.innerHTML = `<video src="${url}" autoplay loop muted playsinline></video>`;
    }
  }
  function clearMedia() {
    document.getElementById('root').innerHTML = '';
  }
</script>
</head>
<body id="root"></body>
</html>"""

    win = webview.create_window(
        "ApexWall_HoverPreview",
        html=html,
        width=440,
        height=248,
        frameless=True,
        resizable=False,
        on_top=True,
        hidden=True,
    )

    def _stdin_loop() -> None:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                msg = json.loads(line)
                cmd = msg.get("cmd")
                if cmd == "show":
                    x, y = int(msg.get("x", 100)), int(msg.get("y", 100))
                    w, h = int(msg.get("w", 310)), int(msg.get("h", 175))
                    url = json.dumps(msg.get("url", ""))
                    win.resize(w, h)
                    win.move(x, y)
                    win.evaluate_js(f"setMedia({url})")
                    win.show()
                elif cmd == "hide":
                    win.hide()
                    win.evaluate_js("clearMedia()")
            except Exception:
                pass

    def _on_loaded() -> None:
        threading.Thread(target=_stdin_loop, daemon=True).start()

    win.events.loaded += _on_loaded
    webview.start()


if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "--preview-daemon":
        run_preview_daemon()
    elif len(sys.argv) >= 3 and sys.argv[1] == "--preview":
        run_preview_window(sys.argv[2])
    elif len(sys.argv) >= 2:
        run_desktop_video(sys.argv[1])
