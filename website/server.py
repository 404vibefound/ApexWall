"""Lightweight HTTP server for the ApexWall landing & download website."""

from __future__ import annotations

import http.server
import socket
import socketserver
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
DIST_EXE = ROOT_DIR.parent / "dist" / "ApexWall.exe"
PORT = 8080


class ApexSiteHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT_DIR), **kwargs)

    def do_GET(self) -> None:
        if self.path.split("?")[0] == "/download/ApexWall.exe":
            if not DIST_EXE.exists():
                self.send_error(404, "ApexWall.exe not found in dist/")
                return
            size = DIST_EXE.stat().st_size
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Disposition", 'attachment; filename="ApexWall.exe"')
            self.send_header("Content-Length", str(size))
            self.end_headers()
            with DIST_EXE.open("rb") as f:
                while chunk := f.read(1024 * 256):
                    self.wfile.write(chunk)
            return
        super().do_GET()


def _get_lan_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


if __name__ == "__main__":
    lan_ip = _get_lan_ip()
    print(f"ApexWall Website live at: http://127.0.0.1:{PORT} (LAN: http://{lan_ip}:{PORT})", flush=True)
    with ThreadingHTTPServer(("0.0.0.0", PORT), ApexSiteHandler) as httpd:
        httpd.serve_forever()
