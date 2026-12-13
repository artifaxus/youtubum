"""Стоки: Pexels, Pixabay, Wikimedia Commons.

Каждый источник умеет одно: по англоязычному запросу вернуть список кандидатов
(`Candidate`) нужного вида — видео или картинки — уже с прямой ссылкой на файл
подходящего размера, автором и лицензией. Скачивание и выбор — в picker.py.

Ответы поиска кэшируются на диск на 24 часа: этого требует Pixabay, а у Pexels
лимит всего 200 запросов в час, так что повторные прогоны не должны тратить его.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Literal, Protocol

import httpx2 as httpx

Kind = Literal["video", "image"]
SourceName = Literal["pexels", "pixabay", "wikimedia"]

CACHE_TTL = 24 * 3600
DEFAULT_USER_AGENT = "YouTubum/0.1 (open-source video production tool; python-httpx2)"


class SourceError(Exception):
    pass


class RateLimited(SourceError):
    """Исчерпан лимит запросов источника: на этот прогон его лучше выключить."""


@dataclass
class Candidate:
    source: SourceName
    source_id: str
    kind: Kind
    download_url: str
    page_url: str | None = None
    author: str | None = None
    license: str | None = None
    width: int | None = None
    height: int | None = None
    duration: float | None = None
    ext: str = ".mp4"


class Source(Protocol):
    name: SourceName

    def search(self, query: str, kind: Kind, limit: int = 15) -> list[Candidate]: ...


# --- общие помощники -------------------------------------------------------------


class SearchCache:
    """Кэш ответов поиска на диске: media/.cache/search/<источник>-<вид>-<hash>.json."""

    def __init__(self, root: Path | None, ttl: float = CACHE_TTL):
        self.root = root
        self.ttl = ttl

    def _path(self, source: str, kind: str, query: str) -> Path | None:
        if self.root is None:
            return None
        digest = hashlib.sha1(query.strip().lower().encode()).hexdigest()[:16]
        return self.root / f"{source}-{kind}-{digest}.json"

    def get(self, source: str, kind: str, query: str) -> list[Candidate] | None:
        path = self._path(source, kind, query)
        if path is None or not path.is_file() or time.time() - path.stat().st_mtime > self.ttl:
            return None
        try:
            return [Candidate(**c) for c in json.loads(path.read_text(encoding="utf-8"))]
        except (ValueError, TypeError):
            return None

    def put(self, source: str, kind: str, query: str, items: list[Candidate]) -> None:
        path = self._path(source, kind, query)
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps([asdict(c) for c in items], ensure_ascii=False), "utf-8")


def make_client(user_agent: str = DEFAULT_USER_AGENT, timeout: float = 30.0) -> httpx.Client:
    return httpx.Client(headers={"User-Agent": user_agent}, timeout=timeout, follow_redirects=True)


def get_json(client: httpx.Client, source: str, url: str, **kwargs) -> dict:
    """GET с парой повторов на сетевые сбои и 5xx; 429 → RateLimited."""
    last: Exception | None = None
    for attempt in range(3):
        try:
            r = client.get(url, **kwargs)
        except httpx.TransportError as exc:
            last = exc
        else:
            if r.status_code == 429:
                raise RateLimited(f"{source}: исчерпан лимит запросов API (HTTP 429)")
            if r.status_code in (401, 403):
                raise SourceError(f"{source}: ключ API не принят (HTTP {r.status_code})")
            if r.status_code < 500:
                if r.status_code >= 400:
                    raise SourceError(f"{source}: HTTP {r.status_code} — {r.text[:200]}")
                return r.json()
            last = SourceError(f"{source}: HTTP {r.status_code}")
        time.sleep(1.5 * (attempt + 1))
    raise SourceError(f"{source}: запрос не удался: {last}")


def _ext(url: str, default: str) -> str:
    m = re.search(r"\.(mp4|webm|mov|jpe?g|png|webp)(?:$|\?)", url.lower())
    return f".{m.group(1)}".replace(".jpeg", ".jpg") if m else default


def pick_size(files: list[dict], max_width: int) -> dict | None:
    """Самый крупный вариант не шире max_width; если таких нет — самый узкий."""
    files = [f for f in files if f.get("url") and f.get("width")]
    if not files:
        return None
    fitting = [f for f in files if f["width"] <= max_width]
    if fitting:
        return max(fitting, key=lambda f: f["width"])
    return min(files, key=lambda f: f["width"])


class _CachedSource:
    name: SourceName

    def __init__(
        self,
        client: httpx.Client,
        cache: SearchCache | None = None,
        max_width: int = 1920,
        min_duration: float = 4.0,
    ):
        self.client = client
        self.cache = cache or SearchCache(None)
        self.max_width = max_width
        self.min_duration = min_duration

    def search(self, query: str, kind: Kind, limit: int = 15) -> list[Candidate]:
        cached = self.cache.get(self.name, kind, query)
        if cached is not None:
            return cached
        items = self._search(query, kind, limit)
        self.cache.put(self.name, kind, query, items)
        return items

    def _search(self, query: str, kind: Kind, limit: int) -> list[Candidate]:
        raise NotImplementedError


# --- Pexels ----------------------------------------------------------------------


class PexelsSource(_CachedSource):
    """https://www.pexels.com/api/documentation/ — лицензия Pexels, ключ в заголовке."""

    name: SourceName = "pexels"
    API = "https://api.pexels.com"

    def __init__(self, api_key: str, client: httpx.Client, **kwargs):
        super().__init__(client, **kwargs)
        self.api_key = api_key

    def _search(self, query: str, kind: Kind, limit: int) -> list[Candidate]:
        path = "/v1/videos/search" if kind == "video" else "/v1/search"
        data = get_json(
            self.client,
            self.name,
            self.API + path,
            params={"query": query, "orientation": "landscape", "per_page": min(limit, 80)},
            headers={"Authorization": self.api_key},
        )
        return self._videos(data) if kind == "video" else self._photos(data)

    def _videos(self, data: dict) -> list[Candidate]:
        out = []
        for v in data.get("videos", []):
            if (v.get("duration") or 0) < self.min_duration:
                continue
            files = [
                {"url": f.get("link"), "width": f.get("width"), "height": f.get("height")}
                for f in v.get("video_files", [])
                if f.get("file_type") == "video/mp4"
                and (f.get("width") or 0) >= (f.get("height") or 0)
            ]
            best = pick_size(files, self.max_width)
            if not best:
                continue
            user = v.get("user") or {}
            out.append(
                Candidate(
                    source=self.name,
                    source_id=str(v["id"]),
                    kind="video",
                    download_url=best["url"],
                    page_url=v.get("url"),
                    author=user.get("name"),
                    license="Pexels License",
                    width=best["width"],
                    height=best["height"],
                    duration=float(v["duration"]),
                    ext=".mp4",
                )
            )
        return out

    def _photos(self, data: dict) -> list[Candidate]:
        out = []
        for p in data.get("photos", []):
            original = (p.get("src") or {}).get("original")
            if not original:
                continue
            w, h = p.get("width") or 0, p.get("height") or 0
            if w and w > self.max_width:  # Pexels отдаёт картинку под нужную ширину сам
                h, w = round(h * self.max_width / w), self.max_width
                url = f"{original}?auto=compress&cs=tinysrgb&w={self.max_width}"
            else:
                url = original
            out.append(
                Candidate(
                    source=self.name,
                    source_id=str(p["id"]),
                    kind="image",
                    download_url=url,
                    page_url=p.get("url"),
                    author=p.get("photographer"),
                    license="Pexels License",
                    width=w or None,
                    height=h or None,
                    ext=_ext(original, ".jpg"),
                )
            )
        return out


# --- Pixabay ---------------------------------------------------------------------


class PixabaySource(_CachedSource):
    """https://pixabay.com/api/docs/ — Pixabay Content License, ключ в параметре."""

    name: SourceName = "pixabay"
    API = "https://pixabay.com/api/"

    def __init__(self, api_key: str, client: httpx.Client, **kwargs):
        super().__init__(client, **kwargs)
        self.api_key = api_key

    def _search(self, query: str, kind: Kind, limit: int) -> list[Candidate]:
        params = {
            "key": self.api_key,
            "q": query[:100],
            "per_page": max(3, min(limit, 200)),
            "safesearch": "true",
        }
        if kind == "video":
            data = get_json(self.client, self.name, self.API + "videos/", params=params)
            return self._videos(data)
        params |= {"image_type": "photo", "orientation": "horizontal", "min_width": 1280}
        return self._photos(get_json(self.client, self.name, self.API, params=params))

    def _videos(self, data: dict) -> list[Candidate]:
        out = []
        for v in data.get("hits", []):
            if (v.get("duration") or 0) < self.min_duration:
                continue
            files = [f for f in (v.get("videos") or {}).values() if isinstance(f, dict)]
            files = [f for f in files if (f.get("width") or 0) >= (f.get("height") or 0)]
            best = pick_size(files, self.max_width)
            if not best:
                continue
            out.append(
                Candidate(
                    source=self.name,
                    source_id=str(v["id"]),
                    kind="video",
                    download_url=best["url"],
                    page_url=v.get("pageURL"),
                    author=v.get("user"),
                    license="Pixabay Content License",
                    width=best["width"],
                    height=best.get("height"),
                    duration=float(v["duration"]),
                    ext=_ext(best["url"], ".mp4"),
                )
            )
        return out

    def _photos(self, data: dict) -> list[Candidate]:
        out = []
        for p in data.get("hits", []):
            # largeImageURL — до 1280 px; полный размер API даёт только одобренным аккаунтам
            url = p.get("fullHDURL") or p.get("largeImageURL")
            if not url:
                continue
            out.append(
                Candidate(
                    source=self.name,
                    source_id=str(p["id"]),
                    kind="image",
                    download_url=url,
                    page_url=p.get("pageURL"),
                    author=p.get("user"),
                    license="Pixabay Content License",
                    width=p.get("imageWidth"),
                    height=p.get("imageHeight"),
                    ext=_ext(url, ".jpg"),
                )
            )
        return out


# --- Wikimedia Commons -----------------------------------------------------------

_TAG_RE = re.compile(r"<[^>]+>")
_WIKI_MIME = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
# Лицензии, при которых файл можно взять в ролик (с указанием автора)
_FREE_LICENSE_RE = re.compile(r"^(cc0|cc[ -]by|public domain|pd|attribution|no restrictions)", re.I)


def _plain(value: str | None) -> str | None:
    if not value:
        return None
    text = " ".join(html.unescape(_TAG_RE.sub(" ", value)).split())
    return text or None


class WikimediaSource(_CachedSource):
    """Wikimedia Commons через MediaWiki API. Ключ не нужен, но нужен User-Agent.

    Даёт в основном картинки: фотографии реальных людей, мест, событий, документов —
    то, чего нет на стоках. Лицензия у каждого файла своя (CC BY, CC BY-SA, PD…).
    """

    name: SourceName = "wikimedia"
    API = "https://commons.wikimedia.org/w/api.php"

    def _search(self, query: str, kind: Kind, limit: int) -> list[Candidate]:
        if kind == "video":
            return []  # видео на Commons мало и они в webm/ogv; берём только картинки
        data = get_json(
            self.client,
            self.name,
            self.API,
            params={
                "action": "query",
                "format": "json",
                "formatversion": "2",
                "generator": "search",
                "gsrsearch": f"{query} filetype:bitmap",
                "gsrnamespace": "6",
                "gsrlimit": min(limit, 50),
                "prop": "imageinfo",
                "iiprop": "url|size|mime|extmetadata",
                "iiurlwidth": self.max_width,
            },
        )
        pages = (data.get("query") or {}).get("pages") or []
        if isinstance(pages, dict):
            pages = list(pages.values())
        out = []
        for page in sorted(pages, key=lambda p: p.get("index", 0)):
            info = (page.get("imageinfo") or [{}])[0]
            ext = _WIKI_MIME.get(info.get("mime", ""))
            width, height = info.get("width") or 0, info.get("height") or 0
            if not ext or width < 800 or height > width * 1.2:  # мелкие и вертикальные — мимо
                continue
            meta = info.get("extmetadata") or {}
            license_name = _plain((meta.get("LicenseShortName") or {}).get("value"))
            if not license_name or not _FREE_LICENSE_RE.match(license_name):
                continue
            url = info.get("thumburl") if width > self.max_width else info.get("url")
            if not url:
                continue
            if width > self.max_width:
                height, width = round(height * self.max_width / width), self.max_width
            out.append(
                Candidate(
                    source=self.name,
                    source_id=str(page.get("pageid") or page.get("title")),
                    kind="image",
                    download_url=url,
                    page_url=info.get("descriptionurl"),
                    author=_plain((meta.get("Artist") or {}).get("value")),
                    license=license_name,
                    width=width,
                    height=height,
                    ext=ext,
                )
            )
        return out
