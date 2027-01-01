"""Multi-site parallel wallpaper search & discovery engine."""

from __future__ import annotations

import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from urllib.parse import quote_plus, urljoin

import certifi
import requests
from bs4 import BeautifulSoup

from .config import DEFAULT_HEADERS
from .extractor import strip_resize_params
from .http_client import http_get

_ANIME_KEYWORDS = (
    "anime", "manga", "otaku", "chibi", "kawaii", "genshin", "naruto",
    "one piece", "demon slayer", "jujutsu", "gojo", "vocaloid", "miku",
    "vtuber", "hololive", "cosplay", "fan art", "fanart", "waifu",
)
_NSFW_KEYWORDS = (
    "nsfw", "18+", "r18", "hentai", "ecchi", "bikini", "lingerie",
    "swimsuit", "nude", "naked", "lewd", "oppai", "boobs", "cleavage",
    "seductive", "sexy", "erotic", "ahegao", "pinup", "pin-up", "boudoir",
    "uncensored", "onlyfans", "femdom", "loli", "shota", "succubus",
)
_WATERMARK_KEYWORDS = (
    "shutterstock", "istockphoto", "gettyimages", "alamy", "dreamstime",
    "123rf", "depositphotos", "vecteezy", "freepik", "zedge", "watermark",
)

_PIN_LOCK = threading.Lock()
_PIN_SESSION: requests.Session | None = None
_PIN_BOOKMARKS: dict[str, str] = {}


def _is_anime_allowed(query: str) -> bool:
    low = (query or "").lower()
    return any(k in low for k in _ANIME_KEYWORDS)


def _is_nsfw_text(text: str) -> bool:
    low = (text or "").lower()
    return any(k in low for k in _NSFW_KEYWORDS)


def _is_blocked_item(item: "DiscoverItem", allow_anime: bool) -> bool:
    combined = f"{item.title} {item.full_url} {item.page_url}".lower()
    if any(k in combined for k in _NSFW_KEYWORDS):
        return True
    if any(k in combined for k in _WATERMARK_KEYWORDS):
        return True
    if not allow_anime and any(k in combined for k in _ANIME_KEYWORDS):
        return True
    return False


@dataclass
class DiscoverItem:
    """A wallpaper item returned from a web discovery source."""

    title: str
    thumb_url: str
    full_url: str
    page_url: str
    resolution: str
    source: str


def fetch_trending_themes() -> list[str]:
    """Detect today's trending landscape wallpaper themes (excluding anime/NSFW)."""
    base = ["TRENDING", "AMOLED", "CYBERPUNK", "SPACE", "MINIMAL", "NATURE", "ABSTRACT", "CARS"]
    try:
        headers = dict(DEFAULT_HEADERS)
        headers["Accept"] = "application/json"
        resp = http_get(
            "https://wallhaven.cc/api/v1/search",
            params={
                "purity": "100",
                "categories": "100",
                "ratios": "16x10,16x9",
                "atleast": "1920x1080",
                "sorting": "toplist",
                "topRange": "1w",
                "page": "1",
            },
            headers=headers,
            timeout=10,
        )
        if resp.ok:
            data = resp.json().get("data") or []
            live_tags: list[str] = []
            for row in data[:3]:
                wid = row.get("id")
                if not wid:
                    continue
                d_resp = http_get(f"https://wallhaven.cc/api/v1/w/{wid}", headers=headers, timeout=8)
                if not d_resp.ok:
                    continue
                tags = (d_resp.json().get("data") or {}).get("tags") or []
                for t in tags[:4]:
                    name = str(t.get("name") or "").strip()
                    low = name.lower()
                    if (
                        3 <= len(name) <= 14
                        and " " not in name
                        and low not in ("women", "woman", "men", "man", "girl", "girls", "watermarked", "watermark", "wallpaper", "4k", "hd")
                        and not any(b in low for b in _ANIME_KEYWORDS + _NSFW_KEYWORDS)
                        and name.upper() not in base
                    ):
                        live_tags.append(name.upper())
            if live_tags:
                dedup = list(dict.fromkeys(live_tags))[:2]
                base = base[:2] + dedup + base[2:]
    except Exception:
        pass
    return base[:9]


def fetch_wallhaven(
    query: str = "",
    page: int = 1,
    min_res: str = "1920x1080",
    ratios: str = "16x10,16x9",
) -> list[DiscoverItem]:
    """Query Wallhaven's public search API (strictly landscape, daily trending rotation)."""
    q = query.strip()
    day_seed = int(time.time() // 86400)
    sorting = ("favorites" if page == 1 else "relevance") if q else ("toplist", "favorites", "views", "random")[(page - 1) % 4]
    wh_page = page if q else (((page - 1) // 4) + 1 + (day_seed % 3))
    cats = "110" if _is_anime_allowed(q) else "100"
    params = {
        "purity": "100",
        "categories": cats,
        "atleast": min_res,
        "sorting": sorting,
        "page": str(wh_page),
    }
    if not q and sorting == "toplist":
        params["topRange"] = "1w"
    if ratios:
        params["ratios"] = ratios
    if q:
        params["q"] = q

    headers = dict(DEFAULT_HEADERS)
    headers["Accept"] = "application/json"

    resp = http_get(
        "https://wallhaven.cc/api/v1/search",
        params=params,
        headers=headers,
        timeout=12,
    )
    resp.raise_for_status()
    payload = resp.json()

    items: list[DiscoverItem] = []
    for row in payload.get("data", []):
        full_url = row.get("path", "")
        thumb_url = (row.get("thumbs") or {}).get("large") or (row.get("thumbs") or {}).get("small") or ""
        if not full_url or not thumb_url:
            continue
        dim_x = int(row.get("dimension_x") or 0)
        dim_y = int(row.get("dimension_y") or 0)
        if dim_x and dim_y and dim_x < dim_y * 1.25:
            continue
        items.append(
            DiscoverItem(
                title=f"Wallhaven {row.get('id', '')}".strip(),
                thumb_url=thumb_url,
                full_url=full_url,
                page_url=row.get("url") or full_url,
                resolution=row.get("resolution") or "HD+",
                source="Wallhaven",
            )
        )
    if not items and q and (min_res != "1920x1080" or ratios):
        # Fallback to broader 1080p+ landscape search if strict 4K/ratio filter yielded 0
        fallback_params = dict(params)
        fallback_params["atleast"] = "1920x1080"
        fallback_params.pop("ratios", None)
        try:
            r2 = http_get(
                "https://wallhaven.cc/api/v1/search",
                params=fallback_params,
                headers=headers,
                timeout=12,
            )
            if r2.ok:
                for row in r2.json().get("data", []):
                    full_url = row.get("path", "")
                    thumb_url = (row.get("thumbs") or {}).get("large") or (row.get("thumbs") or {}).get("small") or ""
                    if not full_url or not thumb_url:
                        continue
                    dim_x = int(row.get("dimension_x") or 0)
                    dim_y = int(row.get("dimension_y") or 0)
                    if dim_x and dim_y and dim_x < dim_y * 1.25:
                        continue
                    items.append(
                        DiscoverItem(
                            title=f"Wallhaven {row.get('id', '')}".strip(),
                            thumb_url=thumb_url,
                            full_url=full_url,
                            page_url=row.get("url") or full_url,
                            resolution=row.get("resolution") or "HD+",
                            source="Wallhaven",
                        )
                    )
        except Exception:
            pass
    return items


def _get_pinterest_session(source_url: str) -> tuple[requests.Session, str]:
    global _PIN_SESSION
    with _PIN_LOCK:
        if _PIN_SESSION is None:
            sess = requests.Session()
            sess.verify = certifi.where()
            sess.headers.update({
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                )
            })
            sess.get(f"https://www.pinterest.com{source_url}", timeout=12)
            _PIN_SESSION = sess
        csrf = _PIN_SESSION.cookies.get("csrftoken", "")
        if not csrf:
            _PIN_SESSION.get(f"https://www.pinterest.com{source_url}", timeout=12)
            csrf = _PIN_SESSION.cookies.get("csrftoken", "")
        return _PIN_SESSION, csrf


def fetch_pinterest_wallpapers(query: str = "", page: int = 1) -> list[DiscoverItem]:
    """Direct Pinterest BaseSearchResource landscape search engine with multi-page fill."""
    q = query.strip()
    if _is_nsfw_text(q):
        return []
    daily_queries = (
        "4k amoled dark desktop wallpaper",
        "4k landscape nature mountain wallpaper",
        "4k cyberpunk neon city desktop wallpaper",
        "4k minimalist dark setup wallpaper",
        "4k space galaxy desktop wallpaper",
        "4k supercar dark desktop wallpaper",
    )
    if q:
        search_q = f"{q} 4k desktop wallpaper wide"
    else:
        day_seed = int(time.time() // 86400)
        search_q = daily_queries[(day_seed + ((page - 1) // 3)) % len(daily_queries)]

    source_url = f"/search/pins/?q={quote_plus(search_q)}"
    sess, csrf = _get_pinterest_session(source_url)
    headers = {
        "Accept": "application/json, text/javascript, */*; q=0.01",
        "X-Requested-With": "XMLHttpRequest",
        "X-CSRFToken": csrf,
        "X-Pinterest-AppState": "active",
        "X-Pinterest-Source-Url": source_url,
        "X-Pinterest-PWS-Handler": "www/search/[scope].js",
        "Referer": "https://www.pinterest.com/",
    }

    allow_anime = _is_anime_allowed(q)
    hi_res_items: list[DiscoverItem] = []
    hd_items: list[DiscoverItem] = []
    bm = _PIN_BOOKMARKS.get(f"{search_q}:{page - 1}", "") if page > 1 else ""

    for attempt in range(2):
        options: dict[str, object] = {"query": search_q, "scope": "pins", "page_size": 50}
        if bm:
            options["bookmarks"] = [bm]
        params = {
            "source_url": source_url,
            "data": json.dumps({"options": options, "context": {}}),
        }
        resp = sess.get(
            "https://www.pinterest.com/resource/BaseSearchResource/get/",
            params=params,
            headers=headers,
            timeout=12,
        )
        resp.raise_for_status()
        payload = resp.json().get("resource_response") or {}
        next_bm = payload.get("bookmark") or ""

        for row in (payload.get("data") or {}).get("results") or []:
            images = row.get("images") or {}
            orig = images.get("orig") or {}
            w = int(orig.get("width") or 0)
            h = int(orig.get("height") or 0)
            orig_url = orig.get("url") or ""
            if not orig_url or w < 1280 or w < h * 1.25:
                continue
            thumb_736 = (images.get("736x") or {}).get("url") or orig_url
            title = (row.get("grid_title") or row.get("title") or "Pinterest 4K").strip()[:48]
            res_tag = f"4K {w}×{h}" if w >= 3840 or h >= 2160 else f"{w}×{h}"
            item = DiscoverItem(
                title=title,
                thumb_url=thumb_736,
                full_url=orig_url,
                page_url=f"https://www.pinterest.com/pin/{row.get('id', '')}/" if row.get("id") else orig_url,
                resolution=res_tag,
                source="Pinterest",
            )
            if not _is_blocked_item(item, allow_anime):
                if w >= 1920:
                    hi_res_items.append(item)
                else:
                    hd_items.append(item)

        if next_bm and next_bm != "-end-":
            bm = next_bm
            _PIN_BOOKMARKS[f"{search_q}:{page}"] = next_bm
        else:
            break
        if len(hi_res_items) + len(hd_items) >= 12:
            break

    return hi_res_items + hd_items


_WATERMARK_DOMAINS = (
    "istockphoto", "shutterstock", "alamy", "gettyimages", "dreamstime",
    "123rf", "depositphotos", "vecteezy", "freepik", "stock.adobe",
)


def fetch_bing_web_wallpapers(query: str = "", page: int = 1, min_res: str = "1920x1080") -> list[DiscoverItem]:
    """Search across all wallpaper websites via Bing Image Search (strictly landscape/wallpaper)."""
    q = query.strip() or "cyberpunk neon aesthetic dark"
    res_hint = "4k uhd" if "3840" in min_res else ("ultrawide" if "3440" in min_res else "4k")
    search_q = q if "wallpaper" in q.lower() else f"{q} {res_hint} desktop wallpaper"
    first = (page - 1) * 24 + 1

    def _run_bing(qft: str) -> list[DiscoverItem]:
        url = (
            f"https://www.bing.com/images/async?q={quote_plus(search_q)}"
            f"&first={first}&count=28&qft={qft}"
        )
        resp = http_get(url, headers=DEFAULT_HEADERS, timeout=12)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "lxml")
        out: list[DiscoverItem] = []
        for tag in soup.find_all("a", class_="iusc"):
            raw_m = tag.get("m")
            if not raw_m:
                continue
            try:
                meta = json.loads(raw_m)
            except Exception:
                continue
            murl = meta.get("murl") or ""
            turl = meta.get("turl") or ""
            purl = meta.get("purl") or murl
            title = (meta.get("t") or "Web Wallpaper").strip()
            if not murl or not turl:
                continue
            low_m = murl.lower()
            if any(v in low_m for v in (".mp4", ".webm", "motionbgs", "moewalls", "lullpane", "mixkit", "youtube", "tiktok")):
                continue
            if any(wm in low_m for wm in _WATERMARK_DOMAINS):
                continue
            out.append(
                DiscoverItem(
                    title=title[:48],
                    thumb_url=turl,
                    full_url=strip_resize_params(murl),
                    page_url=purl,
                    resolution="Web 4K",
                    source="Web Search",
                )
            )
        return out

    items = _run_bing("+filterui:imagesize-wallpaper+filterui:aspect-wide")
    if not items:
        items = _run_bing("+filterui:imagesize-large+filterui:aspect-wide")
    return items


def fetch_4kwallpapers(query: str = "", page: int = 1) -> list[DiscoverItem]:
    """Fetch 4K / Uncompressed PNG wallpapers from 4kwallpapers.com."""
    if query.strip():
        # 4kwallpapers.com/search/ uses client-side Google Custom Search; query it via Bing site search
        items = fetch_bing_web_wallpapers(f"site:4kwallpapers.com {query.strip()}", page=page, min_res="3840x2160")
        for it in items:
            it.source = "4KWallpapers"
            it.resolution = "4K / PNG"
        return items

    url = f"https://4kwallpapers.com/best-wallpapers/?page={page}"
    resp = http_get(url, headers=DEFAULT_HEADERS, timeout=12)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "lxml")

    items: list[DiscoverItem] = []
    for img in soup.select("img"):
        src = img.get("data-src") or img.get("src") or ""
        if "/images/walls/thumbs" not in src:
            continue
        parent_a = img.find_parent("a", href=True)
        if not parent_a:
            continue
        page_url = urljoin("https://4kwallpapers.com", parent_a["href"])
        thumb_url = urljoin("https://4kwallpapers.com", src)
        title = (img.get("alt") or parent_a.get("title") or "4KWallpaper").strip()
        items.append(
            DiscoverItem(
                title=title[:48],
                thumb_url=thumb_url,
                full_url=page_url,  # Extractor resolves full 4K/PNG asset from detail page
                page_url=page_url,
                resolution="4K / PNG",
                source="4KWallpapers",
            )
        )
    return items


def fetch_hdqwalls(query: str = "", page: int = 1) -> list[DiscoverItem]:
    """Fetch 4K/5K/8K wallpapers from hdqwalls.com (direct full-res CDN upgrade)."""
    if query.strip():
        url = f"https://hdqwalls.com/search?q={quote_plus(query.strip())}&page={page}"
    else:
        url = f"https://hdqwalls.com/latest-wallpapers/page/{page}"

    resp = http_get(url, headers=DEFAULT_HEADERS, timeout=12)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "lxml")

    items: list[DiscoverItem] = []
    for img in soup.select("img"):
        src = img.get("data-src") or img.get("src") or ""
        if "/wallpapers/bthumb/" not in src and "/wallpapers/thumb/" not in src:
            continue
        parent_a = img.find_parent("a", href=True)
        page_url = urljoin("https://hdqwalls.com", parent_a["href"]) if parent_a else src
        full_url = src.replace("/wallpapers/bthumb/", "/wallpapers/").replace("/wallpapers/thumb/", "/wallpapers/")
        title = (img.get("alt") or "HDQWalls 4K").strip()
        items.append(
            DiscoverItem(
                title=title[:48],
                thumb_url=src,
                full_url=full_url,
                page_url=page_url,
                resolution="HDQWalls 4K",
                source="HDQWalls",
            )
        )
    return items


def fetch_uhdpaper(query: str = "", page: int = 1) -> list[DiscoverItem]:
    """Fetch 4K/8K gaming, anime, neon, and car wallpapers from uhdpaper.com."""
    q = query.strip() or "cyberpunk"
    url = f"https://www.uhdpaper.com/search?q={quote_plus(q)}"
    resp = http_get(url, headers=DEFAULT_HEADERS, timeout=12)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "lxml")

    items: list[DiscoverItem] = []
    for img in soup.select("img"):
        src = img.get("data-src") or img.get("src") or ""
        if "img.uhdpaper.com/wallpaper/" not in src:
            continue
        parent_a = img.find_parent("a", href=True)
        page_url = parent_a["href"] if parent_a else src
        title = (img.get("alt") or "UHDpaper 4K").strip()
        items.append(
            DiscoverItem(
                title=title[:48],
                thumb_url=src,
                full_url=src,
                page_url=page_url,
                resolution="UHDpaper 4K",
                source="UHDpaper",
            )
        )
    return items


def fetch_alphacoders(query: str = "", page: int = 1) -> list[DiscoverItem]:
    """Fetch HD/4K/8K wallpapers from Wallpaper Abyss (wall.alphacoders.com)."""
    if query.strip():
        url = f"https://wall.alphacoders.com/search.php?search={quote_plus(query.strip())}&page={page}"
    else:
        url = f"https://wall.alphacoders.com/popular.php?page={page}"

    resp = http_get(url, headers=DEFAULT_HEADERS, timeout=12)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "lxml")

    items: list[DiscoverItem] = []
    for a in soup.select("a[href]"):
        if "big.php" not in a["href"]:
            continue
        img = a.find("img")
        if not img:
            continue
        thumb = img.get("data-src") or img.get("src") or ""
        if not thumb:
            continue
        page_url = urljoin("https://wall.alphacoders.com", a["href"])
        full_url = re.sub(r"/(thumb-\d+-|thumbbig-)", "/", thumb)
        title = (img.get("alt") or a.get("title") or "Alpha Coders 4K").strip()
        items.append(
            DiscoverItem(
                title=title[:48],
                thumb_url=thumb,
                full_url=full_url,
                page_url=page_url,
                resolution="AlphaCoders 4K+",
                source="Alpha Coders",
            )
        )
    return items


def fetch_wallpapersden(query: str = "", page: int = 1) -> list[DiscoverItem]:
    """Fetch 4K/5K/8K gaming & digital art wallpapers from wallpapersden.com."""
    if query.strip():
        url = f"https://wallpapersden.com/search?q={quote_plus(query.strip())}&page={page}"
    else:
        url = f"https://wallpapersden.com/page/{page}/"

    resp = http_get(url, headers=DEFAULT_HEADERS, timeout=12)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "lxml")

    items: list[DiscoverItem] = []
    for a in soup.select("a[href]"):
        img = a.find("img")
        if not img:
            continue
        thumb = img.get("data-src") or img.get("src") or ""
        if "images.wallpapersden.com" not in thumb:
            continue
        page_url = urljoin("https://wallpapersden.com", a["href"])
        title = (img.get("alt") or a.get("title") or "WallpapersDen 4K").strip()
        items.append(
            DiscoverItem(
                title=title[:48],
                thumb_url=thumb,
                full_url=page_url,
                page_url=page_url,
                resolution="WallpapersDen 4K",
                source="WallpapersDen",
            )
        )
    return items


def fetch_artstation(query: str = "", page: int = 1) -> list[DiscoverItem]:
    """Search ArtStation projects for 4K digital & concept art."""
    q = query.strip() or "cyberpunk environment"
    url = f"https://www.artstation.com/api/v2/search/projects.json?query={quote_plus(q)}&page={page}&per_page=16"
    headers = dict(DEFAULT_HEADERS)
    headers["Accept"] = "application/json"

    resp = http_get(url, headers=headers, timeout=12)
    resp.raise_for_status()
    data = resp.json().get("data") or []

    items: list[DiscoverItem] = []
    for proj in data:
        if proj.get("is_adult_content") or proj.get("hide_as_adult"):
            continue
        thumb = proj.get("smaller_square_cover_url") or ""
        page_url = proj.get("url") or ""
        if not thumb or not page_url:
            continue
        items.append(
            DiscoverItem(
                title=(proj.get("title") or "ArtStation Artwork")[:48],
                thumb_url=thumb,
                # Extractor resolves ArtStation artwork URLs via /projects/<hash>.json to 4K assets
                full_url=page_url,
                page_url=page_url,
                resolution="ArtStation 4K",
                source="ArtStation",
            )
        )
    return items


def fetch_wikimedia(query: str = "", page: int = 1) -> list[DiscoverItem]:
    """Search Wikimedia Commons for high-resolution photography & art."""
    q = query.strip() or "mountain aurora landscape"
    offset = (page - 1) * 16
    params = {
        "action": "query",
        "generator": "search",
        "gsrsearch": f"{q} filetype:bitmap",
        "gsrnamespace": "6",
        "gsrlimit": "16",
        "gsroffset": str(offset),
        "prop": "imageinfo",
        "iiprop": "url|size",
        "iiurlwidth": "420",
        "format": "json",
    }
    headers = {"User-Agent": "ApexWall/1.0 (https://github.com/apexwall; desktop-wallpaper-studio)"}
    resp = http_get("https://commons.wikimedia.org/w/api.php", params=params, headers=headers, timeout=12)
    resp.raise_for_status()
    pages = (resp.json().get("query") or {}).get("pages") or {}

    items: list[DiscoverItem] = []
    for info in pages.values():
        ii = (info.get("imageinfo") or [{}])[0]
        w, h = ii.get("width", 0), ii.get("height", 0)
        if w < 1280 or h < 720:
            continue
        full_url = ii.get("url") or ""
        thumb_url = ii.get("thumburl") or full_url
        if not full_url:
            continue
        title = (info.get("title") or "Wikimedia").replace("File:", "").rsplit(".", 1)[0]
        items.append(
            DiscoverItem(
                title=title[:48],
                thumb_url=thumb_url,
                full_url=full_url,
                page_url=ii.get("descriptionurl") or full_url,
                resolution=f"{w}×{h}",
                source="Wikimedia",
            )
        )
    return items


def fetch_nasa(query: str = "", page: int = 1) -> list[DiscoverItem]:
    """Search NASA Image Library for high-res space & earth imagery."""
    q = query.strip() or "nebula galaxy"
    resp = http_get(
        "https://images-api.nasa.gov/search",
        params={"q": q, "media_type": "image", "page": str(page)},
        headers=DEFAULT_HEADERS,
        timeout=12,
    )
    resp.raise_for_status()
    raw_items = (resp.json().get("collection") or {}).get("items") or []

    items: list[DiscoverItem] = []
    for entry in raw_items[:14]:
        data = (entry.get("data") or [{}])[0]
        links = entry.get("links") or []
        thumb = links[0].get("href", "") if links else ""
        nasa_id = data.get("nasa_id", "")
        if not thumb or not nasa_id:
            continue
        # NASA original assets follow ~orig.jpg or can be resolved from asset manifest
        orig_guess = thumb.replace("~thumb.", "~orig.")
        items.append(
            DiscoverItem(
                title=(data.get("title") or nasa_id)[:48],
                thumb_url=thumb,
                full_url=orig_guess,
                page_url=f"https://images.nasa.gov/details/{nasa_id}",
                resolution="NASA Orig",
                source="NASA",
            )
        )
    return items


def _fetch_motionbgs(query: str = "", page: int = 1) -> list[DiscoverItem]:
    if query.strip():
        url = f"https://motionbgs.com/search?q={quote_plus(query.strip())}&page={page}"
    else:
        url = f"https://motionbgs.com/?page={page}"
    resp = http_get(url, headers=DEFAULT_HEADERS, timeout=10)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "lxml")
    items: list[DiscoverItem] = []
    for a in soup.select("a[href]"):
        img = a.find("img")
        if not img:
            continue
        src = img.get("data-src") or img.get("src") or ""
        if "/media/" not in src:
            continue
        page_url = urljoin("https://motionbgs.com", a["href"])
        thumb_url = urljoin("https://motionbgs.com", src)
        title = (img.get("alt") or a.get("title") or "MotionBGs 4K").strip()
        items.append(
            DiscoverItem(
                title=title[:48],
                thumb_url=thumb_url,
                full_url=page_url,
                page_url=page_url,
                resolution="MotionBGs 4K",
                source="MotionBGs",
            )
        )
    return items


def _fetch_moewalls(query: str = "", page: int = 1) -> list[DiscoverItem]:
    if query.strip():
        url = f"https://moewalls.com/page/{page}/?s={quote_plus(query.strip())}"
    else:
        url = f"https://moewalls.com/page/{page}/"
    resp = http_get(url, headers=DEFAULT_HEADERS, timeout=10)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "lxml")
    items: list[DiscoverItem] = []
    for a in soup.select("a[href]"):
        img = a.find("img")
        if not img:
            continue
        src = img.get("data-src") or img.get("src") or ""
        if "wp-content/uploads" not in src or "logo" in src.lower():
            continue
        page_url = a["href"]
        title = (img.get("alt") or a.get("title") or "MoeWalls 4K").strip()
        items.append(
            DiscoverItem(
                title=title[:48],
                thumb_url=src,
                full_url=page_url,
                page_url=page_url,
                resolution="MoeWalls 4K",
                source="MoeWalls",
            )
        )
    return items


def _fetch_desktophut(query: str = "", page: int = 1) -> list[DiscoverItem]:
    if query.strip():
        url = f"https://www.desktophut.com/search?q={quote_plus(query.strip())}&page={page}"
    else:
        url = f"https://www.desktophut.com/?page={page}"
    resp = http_get(url, headers=DEFAULT_HEADERS, timeout=10)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "lxml")
    items: list[DiscoverItem] = []
    for a in soup.select("a[href]"):
        img = a.find("img")
        if not img:
            continue
        src = img.get("data-src") or img.get("src") or ""
        if not src or "logo" in src.lower() or src.startswith("data:"):
            continue
        page_url = urljoin("https://www.desktophut.com", a["href"])
        thumb_url = urljoin("https://www.desktophut.com", src)
        title = (img.get("alt") or a.get("title") or "DesktopHut 4K").strip()
        items.append(
            DiscoverItem(
                title=title[:48],
                thumb_url=thumb_url,
                full_url=page_url,
                page_url=page_url,
                resolution="DesktopHut",
                source="DesktopHut",
            )
        )
    return items


def _fetch_lullpane(query: str = "") -> list[DiscoverItem]:
    url = "https://lullpane.com/"
    resp = http_get(url, headers=DEFAULT_HEADERS, timeout=10)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "lxml")
    items: list[DiscoverItem] = []
    q = query.strip().lower()
    for a in soup.select("a[href]"):
        img = a.find("img")
        if not img:
            continue
        src = img.get("data-src") or img.get("src") or ""
        if not src or "logo" in src.lower() or src.startswith("data:"):
            continue
        title = (img.get("alt") or a.get("title") or "Lullpane 4K").strip()
        if q and q not in title.lower() and q not in a["href"].lower():
            continue
        page_url = urljoin("https://lullpane.com", a["href"])
        thumb_url = urljoin("https://lullpane.com", src)
        items.append(
            DiscoverItem(
                title=title[:48],
                thumb_url=thumb_url,
                full_url=page_url,
                page_url=page_url,
                resolution="Lullpane 4K",
                source="Lullpane",
            )
        )
    return items


def _fetch_youtube_live(query: str = "", page: int = 1) -> list[DiscoverItem]:
    try:
        import yt_dlp  # type: ignore
    except ImportError:
        return []

    q = query.strip() or "cyberpunk neon aesthetic"
    search_term = f"{q} 4k live wallpaper loop"
    count = 14 * page
    ydl_opts = {"quiet": True, "no_warnings": True, "extract_flat": True}
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(f"ytsearch{count}:{search_term}", download=False)
    entries = (info or {}).get("entries") or []
    start = (page - 1) * 14

    items: list[DiscoverItem] = []
    for entry in entries[start:]:
        vid_id = entry.get("id") or ""
        vid_url = entry.get("url") or (f"https://www.youtube.com/watch?v={vid_id}" if vid_id else "")
        if not vid_url:
            continue
        thumb = f"https://i.ytimg.com/vi/{vid_id}/hqdefault.jpg" if vid_id else ""
        if not thumb:
            continue
        items.append(
            DiscoverItem(
                title=(entry.get("title") or "4K Live Loop")[:48],
                thumb_url=thumb,
                full_url=vid_url,
                page_url=vid_url,
                resolution="YouTube 4K",
                source="YouTube 4K",
            )
        )
    return items


def _fetch_backiee_live(query: str = "", page: int = 1) -> list[DiscoverItem]:
    url = f"https://backiee.com/live-wallpapers?page={page}"
    resp = http_get(url, headers=DEFAULT_HEADERS, timeout=10)
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "lxml")
    items: list[DiscoverItem] = []
    q = query.strip().lower()
    for a in soup.select("a[href]"):
        if "/live-wallpaper/" not in a["href"]:
            continue
        img = a.find("img")
        if not img:
            continue
        src = img.get("data-src") or img.get("src") or ""
        if not src:
            continue
        title = (img.get("alt") or a.get("title") or "Backiee Live").strip()
        if q and q not in title.lower() and q not in a["href"].lower():
            continue
        page_url = urljoin("https://backiee.com", a["href"])
        thumb_url = urljoin("https://backiee.com", src)
        items.append(
            DiscoverItem(
                title=title[:48],
                thumb_url=thumb_url,
                full_url=page_url,
                page_url=page_url,
                resolution="Backiee LIVE",
                source="Backiee Live",
            )
        )
    return items


def _fetch_pixabay_videos(query: str = "", page: int = 1) -> list[DiscoverItem]:
    """Fetch clean, watermark-free 4K/1080p MP4 loops from Pixabay Videos."""
    q = query.strip() or "neon"
    url = f"https://pixabay.com/videos/search/{quote_plus(q)}/?pagi={page}"
    resp = http_get(url, headers=DEFAULT_HEADERS, timeout=12)
    resp.raise_for_status()

    tiny_mp4s = re.findall(r"https://cdn\.pixabay\.com/video/[a-zA-Z0-9/_.-]+_tiny\.mp4", resp.text)
    seen: set[str] = set()
    items: list[DiscoverItem] = []
    for tiny in tiny_mp4s:
        large = tiny.replace("_tiny.mp4", "_large.mp4")
        if large in seen:
            continue
        seen.add(large)
        # Pixabay video thumbnails share the same path prefix with _640x360.jpg
        thumb = tiny.replace("_tiny.mp4", "_640x360.jpg")
        items.append(
            DiscoverItem(
                title=f"{q.title()} 4K Loop",
                thumb_url=thumb,
                full_url=large,
                page_url=large,
                resolution="4K MP4",
                source="Pixabay 4K",
            )
        )
    return items


def _fetch_pexels_videos(query: str = "", page: int = 1) -> list[DiscoverItem]:
    """Fetch watermark-free UHD/4K MP4 loops from Pexels Videos."""
    q = query.strip() or "neon"
    url = f"https://www.pexels.com/search/videos/{quote_plus(q)}/?page={page}&orientation=landscape"
    resp = http_get(url, headers=DEFAULT_HEADERS, timeout=12)
    resp.raise_for_status()

    uhd_matches = re.findall(
        r"https://videos\.pexels\.com/video-files/([0-9]+)/[a-zA-Z0-9_.-]+(?:uhd|hd)_[0-9_]+fps\.mp4",
        resp.text,
    )
    all_matches = re.findall(
        r"(https://videos\.pexels\.com/video-files/([0-9]+)/[a-zA-Z0-9_.-]+\.mp4)",
        resp.text,
    )
    best_by_id: dict[str, str] = {}
    for full_mp4, vid_id in all_matches:
        prev = best_by_id.get(vid_id)
        if prev is None or ("uhd_" in full_mp4 and "uhd_" not in prev) or ("hd_" in full_mp4 and "sd_" in prev):
            best_by_id[vid_id] = full_mp4

    items: list[DiscoverItem] = []
    for vid_id, mp4_url in best_by_id.items():
        thumb = f"https://images.pexels.com/videos/{vid_id}/pexels-photo-{vid_id}.jpeg?auto=compress&cs=tinysrgb&w=420"
        items.append(
            DiscoverItem(
                title=f"{q.title()} UHD Loop",
                thumb_url=thumb,
                full_url=mp4_url,
                page_url=mp4_url,
                resolution="Pexels 4K",
                source="Pexels 4K",
            )
        )
    return items


def _fetch_mixkit_videos(query: str = "", page: int = 1) -> list[DiscoverItem]:
    """Fetch watermark-free MP4 loops from Mixkit."""
    q = query.strip() or "neon"
    url = f"https://mixkit.co/free-stock-video/{quote_plus(q)}/?page={page}"
    resp = http_get(url, headers=DEFAULT_HEADERS, timeout=12)
    resp.raise_for_status()

    ids = re.findall(r"https://assets\.mixkit\.co/videos/([0-9]+)/\1-thumb-[0-9]+-0\.jpg", resp.text)
    seen: set[str] = set()
    items: list[DiscoverItem] = []
    for vid_id in ids:
        if vid_id in seen:
            continue
        seen.add(vid_id)
        thumb = f"https://assets.mixkit.co/videos/{vid_id}/{vid_id}-thumb-720-0.jpg"
        mp4 = f"https://assets.mixkit.co/videos/{vid_id}/{vid_id}-720.mp4"
        items.append(
            DiscoverItem(
                title=f"{q.title()} Mixkit Loop",
                thumb_url=thumb,
                full_url=mp4,
                page_url=mp4,
                resolution="Mixkit HD",
                source="Mixkit",
            )
        )
    return items


def _fetch_coverr_videos(query: str = "", page: int = 1) -> list[DiscoverItem]:
    """Fetch watermark-free MP4 loops from Coverr."""
    q = query.strip() or "neon"
    url = f"https://coverr.co/s?q={quote_plus(q)}&page={page}"
    resp = http_get(url, headers=DEFAULT_HEADERS, timeout=12)
    resp.raise_for_status()

    slugs = re.findall(r"https://cdn\.coverr\.co/videos/([a-zA-Z0-9_-]+)/(?:360p|720p|1080p)\.mp4", resp.text)
    seen: set[str] = set()
    items: list[DiscoverItem] = []
    for slug in slugs:
        if slug in seen:
            continue
        seen.add(slug)
        thumb = f"https://cdn.coverr.co/videos/{slug}/thumbnail.jpg"
        mp4 = f"https://cdn.coverr.co/videos/{slug}/1080p.mp4"
        items.append(
            DiscoverItem(
                title=f"{q.title()} Coverr Loop",
                thumb_url=thumb,
                full_url=mp4,
                page_url=mp4,
                resolution="Coverr 1080p",
                source="Coverr",
            )
        )
    return items


def fetch_live_videos(query: str = "", page: int = 1) -> list[DiscoverItem]:
    """Aggregate clean, watermark-free, landscape 4K live video loops across 5 sources."""
    tasks = [
        lambda: _fetch_motionbgs(query=query, page=page),
        lambda: _fetch_pexels_videos(query=query, page=page),
        lambda: _fetch_mixkit_videos(query=query, page=page),
        lambda: _fetch_coverr_videos(query=query, page=page),
        lambda: _fetch_pixabay_videos(query=query, page=page),
    ]

    buckets: list[list[DiscoverItem]] = []
    with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
        futures = [pool.submit(fn) for fn in tasks]
        for fut in as_completed(futures):
            try:
                res = fut.result()
                if res:
                    buckets.append(res)
            except Exception:
                pass

    allow_anime = _is_anime_allowed(query)
    merged: list[DiscoverItem] = []
    seen: set[str] = set()
    max_len = max((len(b) for b in buckets), default=0)
    for i in range(max_len):
        for bucket in buckets:
            if i < len(bucket):
                it = bucket[i]
                if not _is_blocked_item(it, allow_anime) and it.full_url not in seen:
                    seen.add(it.full_url)
                    merged.append(it)
    if not merged and query.strip():
        # Retry with the primary keyword if a specific multi-word live query yielded 0
        broad_q = query.strip().split()[0]
        if broad_q.lower() != query.strip().lower():
            return fetch_live_videos(query=broad_q, page=page)
    return merged


def search_discover(
    source: str,
    query: str = "",
    page: int = 1,
    min_res: str = "1920x1080",
    ratios: str = "16x10,16x9",
) -> list[DiscoverItem]:
    """Search one source or aggregate all landscape wallpaper sources in parallel."""
    if _is_nsfw_text(query):
        return []
    allow_anime = _is_anime_allowed(query)

    def _filter(rows: list[DiscoverItem]) -> list[DiscoverItem]:
        return [it for it in rows if not _is_blocked_item(it, allow_anime)]

    if source == "Live Videos (4K)":
        return fetch_live_videos(query=query, page=page)

    single_map = {
        "Alpha Coders": lambda: fetch_alphacoders(query=query, page=page),
        "WallpapersDen": lambda: fetch_wallpapersden(query=query, page=page),
        "Wallhaven": lambda: fetch_wallhaven(query=query, page=page, min_res=min_res, ratios=ratios),
        "4KWallpapers": lambda: fetch_4kwallpapers(query=query, page=page),
        "HDQWalls": lambda: fetch_hdqwalls(query=query, page=page),
        "UHDpaper": lambda: fetch_uhdpaper(query=query, page=page),
        "Pinterest": lambda: fetch_pinterest_wallpapers(query=query, page=page),
        "Web Search (All Sites)": lambda: fetch_bing_web_wallpapers(query=query, page=page, min_res=min_res),
        "ArtStation": lambda: fetch_artstation(query=query, page=page),
        "Wikimedia 4K": lambda: fetch_wikimedia(query=query, page=page),
        "NASA Space": lambda: fetch_nasa(query=query, page=page),
    }
    if source in single_map:
        res = _filter(single_map[source]())
        if not res and query.strip() and source != "Web Search (All Sites)":
            # Seamless fallback to full-web image search if a niche query returns 0 on a single archive
            res = _filter(fetch_bing_web_wallpapers(query=query, page=page, min_res=min_res))
        return res

    # Default: "All Sources" parallel fan-out across 4K archives + full-web search engine
    tasks = [
        lambda: fetch_wallhaven(query=query, page=page, min_res=min_res, ratios=ratios),
        lambda: fetch_pinterest_wallpapers(query=query, page=page),
        lambda: fetch_bing_web_wallpapers(query=query, page=page, min_res=min_res),
        lambda: fetch_alphacoders(query=query, page=page),
        lambda: fetch_wallpapersden(query=query, page=page),
        lambda: fetch_4kwallpapers(query=query, page=page),
        lambda: fetch_hdqwalls(query=query, page=page),
        lambda: fetch_uhdpaper(query=query, page=page),
        lambda: fetch_artstation(query=query, page=page),
    ]
    if any(k in query.lower() for k in ("space", "nebula", "galaxy", "planet", "moon", "earth", "cosmos")):
        tasks.append(lambda: fetch_nasa(query=query, page=page))

    buckets: list[list[DiscoverItem]] = []
    with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
        futures = [pool.submit(fn) for fn in tasks]
        for fut in as_completed(futures):
            try:
                res = fut.result()
                if res:
                    buckets.append(res)
            except Exception:
                pass

    # Interleave results from different websites so the grid is diverse
    merged: list[DiscoverItem] = []
    seen_urls: set[str] = set()
    max_len = max((len(b) for b in buckets), default=0)
    for i in range(max_len):
        for bucket in buckets:
            if i < len(bucket):
                item = bucket[i]
                if not _is_blocked_item(item, allow_anime) and item.full_url not in seen_urls:
                    seen_urls.add(item.full_url)
                    merged.append(item)
    return merged
