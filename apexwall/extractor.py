"""Smart URL Extractor for direct images, webpages, and video URLs."""

from __future__ import annotations

import io
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs, urlencode, urljoin, urlparse, urlunparse

import requests
from bs4 import BeautifulSoup
from PIL import Image

from .config import (
    DEFAULT_HEADERS,
    IMAGE_EXTENSIONS,
    IMAGE_HEADERS,
    VIDEO_EXTENSIONS,
    VIDEO_HOST_DOMAINS,
)
from .http_client import http_get

LogFn = Callable[[str, str], None]  # (level, message)

RESIZE_QUERY_KEYS = {
    "w",
    "width",
    "h",
    "height",
    "q",
    "quality",
    "fit",
    "auto",
    "dpr",
    "s",
    "size",
    "resize",
    "crop",
    "cs",
    "fm",
    "ixlib",
    "ixid",
}


@dataclass
class ExtractionResult:
    """Metadata and bytes for an extracted wallpaper or video."""

    source_url: str
    image_url: str
    title: str
    width: int = 0
    height: int = 0
    file_size: int = 0
    format_name: str = ""
    image_bytes: bytes = b""
    is_video: bool = False
    is_local: bool = False
    local_path: str = ""
    logs: list[str] = field(default_factory=list)


def _default_log(level: str, msg: str) -> None:
    pass


def is_direct_image_url(url: str) -> bool:
    path = urlparse(url).path.lower()
    return any(path.endswith(ext) for ext in IMAGE_EXTENSIONS)


def is_video_url(url: str) -> bool:
    parsed = urlparse(url)
    path = parsed.path.lower()
    host = parsed.netloc.lower()
    if any(path.endswith(ext) for ext in VIDEO_EXTENSIONS):
        return True
    return any(domain in host for domain in VIDEO_HOST_DOMAINS)


def strip_resize_params(url: str) -> str:
    """Remove common CDN resize/compression query params and thumbnail suffixes."""
    parsed = urlparse(url)
    host = parsed.netloc.lower()

    # ArtStation CDN: upgrade smaller_square / medium / large to 4k
    if "artstation.com" in host and "/images/images/" in parsed.path:
        new_path = re.sub(
            r"/(smaller_square|small|medium|large)/",
            "/4k/",
            parsed.path,
        )
        parsed = parsed._replace(path=new_path)

    # Alpha Coders CDN: strip thumb-1920- / thumb-440- / thumbbig- prefix to get full original
    if "alphacoders.com" in host:
        new_path = re.sub(r"/(thumb-\d+-|thumbbig-)", "/", parsed.path)
        parsed = parsed._replace(path=new_path)

    # Pinterest CDN: upgrade thumbnail sizes to /originals/
    if "pinimg.com" in host:
        new_path = re.sub(
            r"^/(236x|474x|564x|736x)/",
            "/originals/",
            parsed.path,
        )
        parsed = parsed._replace(path=new_path)

    # Reddit preview -> i.redd.it is often blocked without signature, so strip query on i.redd.it only
    if "images.pexels.com" in host or "images.unsplash.com" in host:
        # Removing all resize query params on Unsplash/Pexels yields full original resolution
        return urlunparse(parsed._replace(query="", fragment=""))

    query_dict = parse_qs(parsed.query, keep_blank_values=True)
    filtered = {
        k: v for k, v in query_dict.items() if k.lower() not in RESIZE_QUERY_KEYS
    }
    new_query = urlencode(filtered, doseq=True)

    # Strip _thumb / -thumb before extension
    new_path = re.sub(r"([_-]thumb)(?=\.[a-zA-Z0-9]+$)", "", parsed.path, flags=re.IGNORECASE)

    return urlunparse(parsed._replace(path=new_path, query=new_query, fragment=""))


def _parse_srcset(srcset_val: str, base_url: str) -> list[tuple[int, str]]:
    """Parse an HTML srcset attribute and return [(score, url), ...] sorted descending."""
    candidates: list[tuple[int, str]] = []
    for part in srcset_val.split(","):
        tokens = part.strip().split()
        if not tokens:
            continue
        raw_url = urljoin(base_url, tokens[0])
        score = 0
        if len(tokens) > 1:
            desc = tokens[1].lower()
            if desc.endswith("w") and desc[:-1].isdigit():
                score = int(desc[:-1])
            elif desc.endswith("x"):
                try:
                    score = int(float(desc[:-1]) * 1000)
                except ValueError:
                    score = 0
        candidates.append((score, raw_url))
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates


def _extract_site_specific(url: str, soup: BeautifulSoup, log: LogFn) -> list[str]:
    """Extract high-res image URLs for popular wallpaper & art sites."""
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    candidates: list[str] = []

    # 4KWallpapers.com (target /images/wallpapers/ full-res & PNG links instead of og:image)
    if "4kwallpapers.com" in host:
        wall_links = re.findall(r'["\'](/images/wallpapers/[^"\']+)["\']', str(soup))
        # Prioritize PNG, 8K/5K/4K, and 16:10 laptop resolutions
        wall_links.sort(
            key=lambda u: (
                ".png" in u.lower(),
                "7680x" in u or "5120x" in u or "3840x" in u,
                "2560x" in u or "1920x1200" in u,
            ),
            reverse=True,
        )
        for wl in wall_links:
            candidates.append(urljoin(url, wl))

    # HDQWalls.com (target full /wallpapers/ download asset instead of bthumb/og:image)
    elif "hdqwalls.com" in host:
        for a in soup.find_all("a", href=True):
            href = a["href"]
            if "images.hdqwalls.com/wallpapers/" in href:
                candidates.append(href.replace("/wallpapers/bthumb/", "/wallpapers/").split("?")[0])

    # UHDpaper.com
    elif "uhdpaper.com" in host:
        for a in soup.find_all("a", href=True):
            href = a["href"]
            if "img.uhdpaper.com/wallpaper/" in href:
                candidates.append(href)
        for img in soup.find_all("img", src=True):
            if "img.uhdpaper.com/wallpaper/" in img["src"]:
                candidates.append(img["src"])

    # Alpha Coders (wall.alphacoders.com)
    elif "alphacoders.com" in host:
        for img in soup.select("img.main-content"):
            src = img.get("src") or ""
            if src:
                candidates.append(re.sub(r"/(thumb-\d+-|thumbbig-)", "/", src))
                candidates.append(src)
        for a in soup.select("a[href*='alphacoders.com']"):
            if any(a["href"].lower().split("?")[0].endswith(ext) for ext in IMAGE_EXTENSIONS):
                candidates.append(a["href"])

    # WallpapersDen (wallpapersden.com)
    elif "wallpapersden.com" in host:
        for a in soup.select("a[href*='images.wallpapersden.com']"):
            candidates.append(a["href"])
        for img in soup.select("img[src*='images.wallpapersden.com']"):
            src = img["src"]
            candidates.append(src.replace("/image/ws-", "/image/download/"))

    # Unsplash photo page
    elif "unsplash.com" in host:
        for a in soup.find_all("a", href=True):
            href = a["href"]
            if "images.unsplash.com/photo-" in href or "/download?" in href:
                candidates.append(urljoin(url, href))
        for img in soup.find_all("img", src=True):
            if "images.unsplash.com/photo-" in img["src"]:
                candidates.append(img["src"])

    # Pexels photo page
    elif "pexels.com" in host:
        for a in soup.find_all("a", href=True):
            if "images.pexels.com/photos/" in a["href"]:
                candidates.append(a["href"])
        for img in soup.find_all("img", src=True):
            if "images.pexels.com/photos/" in img["src"]:
                candidates.append(img["src"])

    # WallpaperFlare
    elif "wallpaperflare.com" in host:
        show_img = soup.find("img", id="show_img") or soup.find("img", itemprop="contentUrl")
        if show_img:
            for attr in ("src", "data-src"):
                if show_img.get(attr):
                    candidates.append(urljoin(url, show_img[attr]))
        for a in soup.find_all("a", href=True):
            if "/download" in a["href"]:
                dl_url = urljoin(url, a["href"])
                log("INFO", f"WallpaperFlare download page detected: {dl_url}")
                candidates.append(dl_url)

    # WallpaperAccess
    elif "wallpaperaccess.com" in host:
        for img in soup.find_all("img"):
            for attr in ("data-src", "src"):
                val = img.get(attr, "")
                if "/full/" in val:
                    candidates.append(urljoin(url, val))

    # Reddit post
    elif "reddit.com" in host or "redd.it" in host:
        json_url = url.rstrip("/") + ".json"
        try:
            resp = http_get(json_url, headers=DEFAULT_HEADERS, timeout=12)
            if resp.ok:
                data = resp.json()
                post = data[0]["data"]["children"][0]["data"]
                dest = post.get("url_overridden_by_dest") or post.get("url", "")
                if dest:
                    candidates.append(dest)
                media_meta = post.get("media_metadata") or {}
                for item in media_meta.values():
                    src = item.get("s", {}).get("u") or item.get("s", {}).get("gif")
                    if src:
                        candidates.append(src.replace("&amp;", "&"))
        except Exception as exc:
            log("WARN", f"Reddit JSON lookup skipped: {exc}")

    # ArtStation artwork page
    elif "artstation.com" in host and "/artwork/" in parsed.path:
        slug = parsed.path.rstrip("/").split("/")[-1]
        api_url = f"https://www.artstation.com/projects/{slug}.json"
        try:
            resp = http_get(api_url, headers=DEFAULT_HEADERS, timeout=12)
            if resp.ok:
                data = resp.json()
                for asset in data.get("assets", []):
                    if asset.get("asset_type") == "image" and asset.get("image_url"):
                        candidates.append(asset["image_url"])
        except Exception as exc:
            log("WARN", f"ArtStation API lookup skipped: {exc}")

    return candidates


def _extract_generic_candidates(url: str, soup: BeautifulSoup) -> list[str]:
    """Extract candidate image URLs from generic HTML metadata, srcset, and links."""
    candidates: list[str] = []

    # 1. Full-size download links
    for a in soup.find_all("a", href=True):
        href = a["href"]
        text = (a.get_text() or "").lower()
        is_download = a.has_attr("download") or any(
            kw in text or kw in href.lower()
            for kw in ("original", "full size", "full-size", "download", "4k", "uhd", "raw")
        )
        if is_download and any(ext in href.lower() for ext in IMAGE_EXTENSIONS):
            candidates.append(urljoin(url, href))

    # 2. srcset max-width images
    srcset_scored: list[tuple[int, str]] = []
    for tag in soup.find_all(["img", "source"]):
        if tag.get("srcset"):
            srcset_scored.extend(_parse_srcset(tag["srcset"], url))
        if tag.get("data-srcset"):
            srcset_scored.extend(_parse_srcset(tag["data-srcset"], url))
    srcset_scored.sort(key=lambda item: item[0], reverse=True)
    candidates.extend(u for _, u in srcset_scored[:6])

    # 3. JSON-LD contentUrl / image
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            payload = json.loads(script.string or "")
            items = payload if isinstance(payload, list) else [payload]
            for item in items:
                if not isinstance(item, dict):
                    continue
                for key in ("contentUrl", "image", "url"):
                    val = item.get(key)
                    if isinstance(val, str) and val.startswith("http"):
                        candidates.append(val)
                    elif isinstance(val, dict) and isinstance(val.get("url"), str):
                        candidates.append(val["url"])
        except Exception:
            pass

    # 4. OpenGraph / Twitter / link[rel=image_src]
    meta_selectors = [
        ("meta", {"property": "og:image:secure_url"}, "content"),
        ("meta", {"property": "og:image"}, "content"),
        ("meta", {"name": "twitter:image"}, "content"),
        ("meta", {"name": "twitter:image:src"}, "content"),
        ("link", {"rel": "image_src"}, "href"),
    ]
    for tag_name, attrs, attr_key in meta_selectors:
        for tag in soup.find_all(tag_name, attrs=attrs):
            val = tag.get(attr_key)
            if val:
                candidates.append(urljoin(url, val))

    # 5. Large <img> tags
    for img in soup.find_all("img"):
        for attr in ("data-full-src", "data-original", "data-src", "src"):
            val = img.get(attr)
            if val and not val.startswith("data:"):
                candidates.append(urljoin(url, val))

    return candidates


def _fetch_html_with_playwright(url: str, log: LogFn) -> str | None:
    """Optional Playwright fallback when requests is blocked or JS rendering is required."""
    try:
        from playwright.sync_api import sync_playwright  # type: ignore
    except ImportError:
        log("WARN", "Playwright is not installed; skipping headless browser fallback.")
        return None

    log("INFO", "Launching Playwright headless browser fallback...")
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            context = browser.new_context(user_agent=DEFAULT_HEADERS["User-Agent"])
            page = context.new_page()
            page.goto(url, wait_until="networkidle", timeout=25000)
            html = page.content()
            browser.close()
            return html
    except Exception as exc:
        log("ERROR", f"Playwright fallback failed: {exc}")
        return None


def _probe_image(url: str, referer: str, log: LogFn) -> tuple[bytes, int, int, str] | None:
    """Download candidate image and verify it with Pillow."""
    headers = dict(IMAGE_HEADERS)
    if "pinimg.com" in url.lower():
        headers["Referer"] = "https://www.pinterest.com/"
    elif referer:
        headers["Referer"] = referer

    try:
        resp = http_get(url, headers=headers, timeout=20, allow_redirects=True)
        if not resp.ok:
            log("WARN", f"HTTP {resp.status_code} for {url}")
            return None

        content_type = resp.headers.get("Content-Type", "").lower()
        if "text/html" in content_type:
            return None

        raw = resp.content
        if len(raw) < 1024:
            return None

        with Image.open(io.BytesIO(raw)) as img:
            width, height = img.size
            fmt = (img.format or "PNG").upper()
            return raw, width, height, fmt
    except Exception as exc:
        log("WARN", f"Failed to probe {url}: {exc}")
        return None


def extract_from_local_file(file_path: str, log: LogFn | None = None) -> ExtractionResult:
    """Inspect a local image or video file."""
    log = log or _default_log
    path = Path(file_path.strip().strip('"'))
    if not path.exists() or not path.is_file():
        raise FileNotFoundError(f"Local file not found: {path}")

    ext = path.suffix.lower()
    if ext in VIDEO_EXTENSIONS:
        return ExtractionResult(
            source_url=str(path),
            image_url=str(path),
            title=path.stem,
            file_size=path.stat().st_size,
            format_name=ext.lstrip(".").upper(),
            is_video=True,
            is_local=True,
            local_path=str(path),
        )

    raw = path.read_bytes()
    with Image.open(io.BytesIO(raw)) as img:
        width, height = img.size
        fmt = (img.format or ext.lstrip(".") or "PNG").upper()

    log("INFO", f"Loaded local image: {path.name} ({width}x{height}, {fmt})")
    return ExtractionResult(
        source_url=str(path),
        image_url=str(path),
        title=path.stem,
        width=width,
        height=height,
        file_size=len(raw),
        format_name=fmt,
        image_bytes=raw,
        is_local=True,
        local_path=str(path),
    )


def extract_from_url(
    url: str,
    live_mode: bool = False,
    log: LogFn | None = None,
) -> ExtractionResult:
    """Smartly extract highest-resolution image or detect video from any URL."""
    log = log or _default_log
    url = url.strip()

    # Check if user pasted/dropped a local file path
    if Path(url.strip('"')).exists():
        return extract_from_local_file(url, log=log)

    if not url.startswith(("http://", "https://")):
        url = "https://" + url

    # Video detection
    if live_mode or is_video_url(url):
        if is_video_url(url):
            log("INFO", f"Video/stream URL detected: {url}")
            return ExtractionResult(
                source_url=url,
                image_url=url,
                title=Path(urlparse(url).path).stem or "Live Wallpaper",
                format_name="VIDEO",
                is_video=True,
            )

    # Direct image URL
    if is_direct_image_url(url):
        stripped = strip_resize_params(url)
        urls_to_try = [stripped, url] if stripped != url else [url]
        # Alpha Coders / CDN thumbnails are often .webp while originals are .png or .jpg
        if "alphacoders.com" in stripped.lower() or "hdqwalls.com" in stripped.lower() or "pinimg.com" in stripped.lower():
            base_no_ext = re.sub(r"\.(webp|jpg|jpeg|png)(\?.*)?$", "", stripped, flags=re.IGNORECASE)
            for ext in (".png", ".jpg", ".jpeg", ".webp"):
                alt = base_no_ext + ext
                if alt not in urls_to_try:
                    urls_to_try.append(alt)
        for candidate in urls_to_try:
            log("INFO", f"Probing direct image: {candidate}")
            probed = _probe_image(candidate, referer=url, log=log)
            if probed:
                raw, w, h, fmt = probed
                title = Path(urlparse(candidate).path).stem or "Wallpaper"
                log("SUCCESS", f"Direct image ready: {w}x{h} {fmt} ({len(raw) / 1024:.1f} KB)")
                return ExtractionResult(
                    source_url=url,
                    image_url=candidate,
                    title=title,
                    width=w,
                    height=h,
                    file_size=len(raw),
                    format_name=fmt,
                    image_bytes=raw,
                )
        raise RuntimeError(f"Could not download direct image from {url}")

    # Webpage scraping
    log("INFO", f"Fetching webpage: {url}")
    html: str | None = None
    try:
        resp = http_get(url, headers=DEFAULT_HEADERS, timeout=15, allow_redirects=True)
        if resp.status_code in (403, 429, 503):
            log("WARN", f"Site returned HTTP {resp.status_code} (possible bot protection). Trying Playwright...")
            html = _fetch_html_with_playwright(url, log)
        elif not resp.ok:
            log("ERROR", f"HTTP {resp.status_code} when fetching {url}")
        else:
            # Check if response itself turned out to be an image
            ctype = resp.headers.get("Content-Type", "").lower()
            if ctype.startswith("image/"):
                raw = resp.content
                with Image.open(io.BytesIO(raw)) as img:
                    w, h = img.size
                    fmt = (img.format or "PNG").upper()
                return ExtractionResult(
                    source_url=url,
                    image_url=resp.url,
                    title=Path(urlparse(resp.url).path).stem or "Wallpaper",
                    width=w,
                    height=h,
                    file_size=len(raw),
                    format_name=fmt,
                    image_bytes=raw,
                )
            html = resp.text
    except requests.RequestException as exc:
        log("ERROR", f"Request failed: {exc}")
        html = _fetch_html_with_playwright(url, log)

    if not html:
        raise RuntimeError(
            "Unable to fetch webpage content (blocked or unreachable). Check the Error Log for details."
        )

    soup = BeautifulSoup(html, "lxml")
    page_title = (soup.title.string.strip() if soup.title and soup.title.string else "") or "Wallpaper"

    raw_candidates = _extract_site_specific(url, soup, log) + _extract_generic_candidates(url, soup)

    # Deduplicate while preserving order, and prepend stripped-param variants
    seen: set[str] = set()
    ordered_candidates: list[str] = []
    for cand in raw_candidates:
        if not cand or cand.startswith("data:"):
            continue
        stripped = strip_resize_params(cand)
        for variant in (stripped, cand):
            if variant not in seen:
                seen.add(variant)
                ordered_candidates.append(variant)

    if not ordered_candidates:
        raise RuntimeError("No candidate image URLs found on the page.")

    log("INFO", f"Found {len(ordered_candidates)} candidate URLs. Probing top matches...")

    best: tuple[int, str, bytes, int, int, str] | None = None
    for cand in ordered_candidates[:16]:
        probed = _probe_image(cand, referer=url, log=log)
        if not probed:
            continue
        raw, w, h, fmt = probed
        is_landscape = w >= h * 1.2
        pixels = w * h
        score = pixels * (2 if is_landscape else 1)
        log("INFO", f"Candidate {w}x{h} ({fmt}, {len(raw)/1024:.0f} KB): {cand[:90]}")
        if best is None or score > best[0]:
            best = (score, cand, raw, w, h, fmt)
        # Early exit if we already found a >= 4K landscape image
        if is_landscape and w >= 3840 and h >= 2160:
            break

    if best is None:
        raise RuntimeError("All candidate image URLs failed to download or were not valid images.")

    _, best_url, raw, w, h, fmt = best
    log("SUCCESS", f"Selected highest-res image: {w}x{h} {fmt} ({len(raw) / (1024*1024):.2f} MB)")
    return ExtractionResult(
        source_url=url,
        image_url=best_url,
        title=page_title[:80],
        width=w,
        height=h,
        file_size=len(raw),
        format_name=fmt,
        image_bytes=raw,
    )
