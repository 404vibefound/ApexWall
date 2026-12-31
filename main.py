"""Entry point for ApexWall (supports frozen PyInstaller sub-modes)."""

import multiprocessing
import sys


def main() -> None:
    multiprocessing.freeze_support()

    if len(sys.argv) >= 3 and sys.argv[1] == "--video-player":
        from apexwall.video_player import run_desktop_video

        run_desktop_video(sys.argv[2])
        return

    if len(sys.argv) >= 2 and sys.argv[1] == "--web-browser":
        from apexwall.web_browser import launch_browser

        target = sys.argv[2] if len(sys.argv) > 2 else "https://wallhaven.cc/toplist"
        launch_browser(target)
        return

    from apexwall.ui import run_app

    run_app()


if __name__ == "__main__":
    main()
