"""Built-in Edge WebView2 browser window with click-to-select image picker."""

from __future__ import annotations

import json
import sys

import webview

PICKER_JS = r"""
(() => {
    if (window.__apexwallInjected) return;
    window.__apexwallInjected = true;
    window.__apexPickMode = false;

    const bar = document.createElement('div');
    bar.id = 'apexwall-floating-bar';
    bar.style.cssText = [
        'position: fixed',
        'top: 12px',
        'right: 14px',
        'z-index: 2147483647',
        'display: flex',
        'gap: 8px',
        'align-items: center',
        'padding: 8px 12px',
        'border-radius: 12px',
        'background: rgba(10, 15, 28, 0.92)',
        'backdrop-filter: blur(10px)',
        'border: 1px solid #00E5FF',
        'box-shadow: 0 8px 28px rgba(0, 0, 0, 0.55)',
        'font-family: "Segoe UI", sans-serif',
        'font-size: 12px',
        'color: #F1F5F9'
    ].join(';');

    const mkBtn = (label, bg, color) => {
        const b = document.createElement('button');
        b.textContent = label;
        b.style.cssText = [
            `background: ${bg}`,
            `color: ${color}`,
            'border: none',
            'border-radius: 8px',
            'padding: 6px 10px',
            'font-weight: 700',
            'cursor: pointer',
            'font-size: 12px'
        ].join(';');
        return b;
    };

    const pickBtn = mkBtn('Pick Image: OFF', '#1E293B', '#00E5FF');
    const pageBtn = mkBtn('Grab Current Page', '#A855F7', '#FFFFFF');

    const navSelect = document.createElement('select');
    navSelect.style.cssText = 'background:#0F172A;color:#E2E8F0;border:1px solid #334155;border-radius:8px;padding:5px 8px;font-size:12px;';
    [
        ['Jump to site...', ''],
        ['Wallhaven Toplist', 'https://wallhaven.cc/toplist'],
        ['Unsplash Wallpapers', 'https://unsplash.com/t/wallpapers'],
        ['Pexels Wallpapers', 'https://www.pexels.com/search/4k%20wallpaper/'],
        ['WallpaperFlare', 'https://www.wallpaperflare.com/'],
        ['ArtStation', 'https://www.artstation.com/']
    ].forEach(([txt, url]) => {
        const opt = document.createElement('option');
        opt.textContent = txt;
        opt.value = url;
        navSelect.appendChild(opt);
    });
    navSelect.addEventListener('change', () => {
        if (navSelect.value) window.location.href = navSelect.value;
    });

    let lastHighlighted = null;
    const clearHighlight = () => {
        if (lastHighlighted) {
            lastHighlighted.style.outline = '';
            lastHighlighted.style.cursor = '';
            lastHighlighted = null;
        }
    };

    pickBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        window.__apexPickMode = !window.__apexPickMode;
        pickBtn.textContent = window.__apexPickMode ? 'Pick Image: ON (Click any image)' : 'Pick Image: OFF';
        pickBtn.style.background = window.__apexPickMode ? '#00E5FF' : '#1E293B';
        pickBtn.style.color = window.__apexPickMode ? '#04101A' : '#00E5FF';
        if (!window.__apexPickMode) clearHighlight();
    });

    pageBtn.addEventListener('click', (e) => {
        e.stopPropagation();
        if (window.pywebview && window.pywebview.api) {
            window.pywebview.api.select_page(window.location.href);
        }
    });

    document.addEventListener('mouseover', (e) => {
        if (!window.__apexPickMode) return;
        const img = e.target && e.target.closest ? e.target.closest('img') : null;
        if (img && !bar.contains(img)) {
            if (lastHighlighted !== img) {
                clearHighlight();
                lastHighlighted = img;
                img.style.outline = '3px solid #00E5FF';
                img.style.cursor = 'crosshair';
            }
        }
    }, true);

    document.addEventListener('click', (e) => {
        if (!window.__apexPickMode || bar.contains(e.target)) return;
        const img = e.target && e.target.closest ? e.target.closest('img') : null;
        if (img) {
            e.preventDefault();
            e.stopPropagation();
            const src = img.currentSrc || img.src || '';
            if (src && window.pywebview && window.pywebview.api) {
                window.pywebview.api.select_image(src, window.location.href);
            }
        }
    }, true);

    bar.appendChild(navSelect);
    bar.appendChild(pickBtn);
    bar.appendChild(pageBtn);
    document.documentElement.appendChild(bar);
})();
"""


class _BridgeApi:
    """JS-to-Python bridge emitting selected URLs to stdout for ApexWall."""

    def select_image(self, image_url: str, page_url: str) -> None:
        payload = {"image_url": image_url, "page_url": page_url}
        print(f"APEXWALL_SELECT:{json.dumps(payload)}", flush=True)

    def select_page(self, page_url: str) -> None:
        payload = {"image_url": page_url, "page_url": page_url}
        print(f"APEXWALL_SELECT:{json.dumps(payload)}", flush=True)


def launch_browser(start_url: str = "https://wallhaven.cc/toplist") -> None:
    api = _BridgeApi()
    window = webview.create_window(
        "ApexWall Built-in Browser — Click 'Pick Image' to Select Wallpaper",
        start_url,
        width=1200,
        height=800,
        js_api=api,
    )

    def on_loaded() -> None:
        try:
            window.evaluate_js(PICKER_JS)
        except Exception:
            pass

    window.events.loaded += on_loaded
    webview.start()


if __name__ == "__main__":
    target = sys.argv[1] if len(sys.argv) > 1 else "https://wallhaven.cc/toplist"
    launch_browser(target)
