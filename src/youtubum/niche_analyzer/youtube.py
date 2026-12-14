"""YouTube Data API v3: поиск роликов, их статистика и статистика каналов.

Бесплатная квота — 10 000 единиц в сутки на проект Google Cloud, а сутки
считаются по тихоокеанскому времени (сброс в полночь по Калифорнии). Цены:

    search.list    100 единиц за запрос (сколько бы результатов ни вернул)
    videos.list      1 единица (до 50 роликов за раз)
    channels.list    1 единица (до 50 каналов за раз)

Поэтому поиск здесь — самое дорогое, и его надо беречь:

* все ответы кэшируются на диск на сутки, повторный запуск не тратит квоту;
* `QuotaTracker` считает потраченное за текущие сутки и не даёт выйти за лимит
  (он видит только запросы YouTubum: если тем же ключом пользуется что-то ещё,
  настоящий остаток меньше);
* статистика роликов и каналов берётся пачками по 50.

Ключ — обычный API key из Google Cloud Console (YOUTUBE_API_KEY), OAuth не нужен:
все запросы читают только публичные данные.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from datetime import time as dtime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx2 as httpx

API_URL = "https://www.googleapis.com/youtube/v3"
SUGGEST_URL = "https://suggestqueries.google.com/complete/search"
DAILY_QUOTA = 10_000
COSTS = {"search": 100, "videos": 1, "channels": 1}
CACHE_TTL = 24 * 3600
BATCH = 50
PACIFIC = ZoneInfo("America/Los_Angeles")


class YouTubeError(Exception):
    pass


class QuotaExceeded(YouTubeError):
    """Квоты на сегодня не хватает: дождаться сброса или уменьшить число тем."""


class KeyRejected(YouTubeError):
    pass


def quota_day(now: datetime | None = None) -> date:
    """Сутки квоты YouTube: дата по тихоокеанскому времени."""
    return (now or datetime.now(PACIFIC)).astimezone(PACIFIC).date()


def reset_time(now: datetime | None = None) -> str:
    """Когда обновится квота, по часам этого компьютера: «11:00»."""
    now = (now or datetime.now(PACIFIC)).astimezone(PACIFIC)
    midnight = datetime.combine(now.date() + timedelta(days=1), dtime(0), tzinfo=PACIFIC)
    return f"{midnight.astimezone():%H:%M}"


def _reset_note() -> str:
    return f"Квота обновится в {reset_time()} по времени этого компьютера (полночь в Калифорнии)."


class QuotaTracker:
    """Сколько единиц квоты YouTubum потратил за текущие сутки (quota.json)."""

    def __init__(self, path: Path | None, limit: int = DAILY_QUOTA):
        self.path = path
        self.limit = limit
        self._day = quota_day()
        self._used = 0
        self._load()

    def _load(self) -> None:
        if self.path is None or not self.path.is_file():
            return
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if data.get("day") == self._day.isoformat():
                self._used = int(data.get("used", 0))
        except (OSError, ValueError, TypeError):
            self._used = 0

    def _roll(self) -> None:
        today = quota_day()
        if today != self._day:
            self._day, self._used = today, 0

    @property
    def used(self) -> int:
        self._roll()
        return self._used

    @property
    def remaining(self) -> int:
        return max(0, self.limit - self.used)

    def check(self, cost: int, what: str = "запрос") -> None:
        if cost > self.remaining:
            raise QuotaExceeded(
                f"Квоты YouTube на сегодня не хватает: {what} стоит {cost} ед., "
                f"осталось {self.remaining} из {self.limit}. " + _reset_note()
            )

    def spend(self, cost: int) -> None:
        self._roll()
        self._used += cost
        self._save()

    def exhaust(self) -> None:
        """YouTube сам ответил «квота исчерпана»: считаем остаток нулевым до сброса."""
        self._roll()
        self._used = max(self._used, self.limit)
        self._save()

    def _save(self) -> None:
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({"day": self._day.isoformat(), "used": self._used})
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".quota.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(payload)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


class ResponseCache:
    """Ответы API на диске: <root>/<endpoint>-<hash>.json, живут сутки."""

    def __init__(self, root: Path | None, ttl: float = CACHE_TTL):
        self.root = root
        self.ttl = ttl

    def _path(self, endpoint: str, params: dict) -> Path | None:
        if self.root is None:
            return None
        clean = {k: v for k, v in sorted(params.items()) if k != "key"}
        raw = json.dumps(clean, ensure_ascii=False, sort_keys=True)
        return self.root / f"{endpoint}-{hashlib.sha1(raw.encode()).hexdigest()[:20]}.json"

    def get(self, endpoint: str, params: dict) -> dict | None:
        path = self._path(endpoint, params)
        if path is None or not path.is_file() or time.time() - path.stat().st_mtime > self.ttl:
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except ValueError:
            return None

    def put(self, endpoint: str, params: dict, data: dict) -> None:
        path = self._path(endpoint, params)
        if path is None:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _error_reason(r: httpx.Response) -> tuple[str, str]:
    try:
        err = r.json().get("error", {})
    except ValueError:
        return "", r.text[:200]
    reasons = [e.get("reason", "") for e in err.get("errors", []) if isinstance(e, dict)]
    return (reasons[0] if reasons else ""), str(err.get("message", ""))[:300]


class YouTubeAPI:
    """Тонкая обёртка над тремя методами API с кэшем, учётом квоты и повторами."""

    def __init__(
        self,
        api_key: str,
        client: httpx.Client,
        *,
        cache: ResponseCache | None = None,
        quota: QuotaTracker | None = None,
        retries: int = 3,
        backoff: float = 1.5,
    ):
        self.api_key = api_key
        self.client = client
        self.cache = cache or ResponseCache(None)
        self.quota = quota or QuotaTracker(None)
        self.retries = retries
        self.backoff = backoff
        self.spent = 0  # единиц за жизнь этого объекта (один прогон)
        self.cache_hits = 0

    # --- общий запрос ----------------------------------------------------------

    def _get(self, endpoint: str, params: dict) -> dict:
        cached = self.cache.get(endpoint, params)
        if cached is not None:
            self.cache_hits += 1
            return cached
        cost = COSTS[endpoint]
        self.quota.check(cost, f"{endpoint}.list")
        last: Exception | None = None
        for attempt in range(self.retries):
            try:
                r = self.client.get(f"{API_URL}/{endpoint}", params={**params, "key": self.api_key})
            except httpx.TransportError as exc:
                last = YouTubeError(f"YouTube недоступен: {exc}")
            else:
                if r.status_code == 200:
                    # квота списывается за каждый выполненный запрос
                    self.quota.spend(cost)
                    self.spent += cost
                    data = r.json()
                    self.cache.put(endpoint, params, data)
                    return data
                self._raise_for(r)
                last = YouTubeError(f"YouTube: HTTP {r.status_code}")
            if attempt + 1 < self.retries:
                time.sleep(self.backoff * (attempt + 1))
        raise last or YouTubeError("YouTube: запрос не удался")

    def _raise_for(self, r: httpx.Response) -> None:
        """Ошибки, которые повтором не исправить; 5xx и 429 возвращаются для повтора."""
        if r.status_code >= 500 or r.status_code == 429:
            return
        reason, message = _error_reason(r)
        if reason in ("quotaExceeded", "dailyLimitExceeded", "rateLimitExceeded"):
            if reason != "rateLimitExceeded":
                self.quota.exhaust()
                raise QuotaExceeded("YouTube: дневная квота ключа исчерпана. " + _reset_note())
            return
        if reason == "keyInvalid" or (r.status_code == 400 and "API key" in message):
            raise KeyRejected("YouTube: ключ YOUTUBE_API_KEY не принят — проверьте его в .env")
        if reason in ("accessNotConfigured", "SERVICE_DISABLED"):
            raise KeyRejected(
                "YouTube: в проекте Google Cloud не включён YouTube Data API v3 — "
                "включите его в Google Cloud Console (APIs & Services → Library)"
            )
        if r.status_code == 403:
            raise KeyRejected(f"YouTube: доступ запрещён ({reason or 'HTTP 403'}): {message}")
        raise YouTubeError(f"YouTube: HTTP {r.status_code} {reason}: {message}")

    # --- методы ------------------------------------------------------------------

    def search(
        self,
        query: str,
        *,
        max_results: int = 30,
        order: str = "relevance",
        region: str | None = None,
        language: str | None = None,
        published_after: datetime | None = None,
    ) -> tuple[list[str], int]:
        """Поиск роликов: (id роликов по порядку выдачи, примерное число результатов)."""
        params: dict[str, object] = {
            "part": "snippet",
            "q": query,
            "type": "video",
            "maxResults": max(1, min(BATCH, max_results)),
            "order": order,
        }
        if region:
            params["regionCode"] = region
        if language:
            params["relevanceLanguage"] = language
        if published_after:
            # RFC 3339 c точностью до дня: так ключ кэша не меняется каждую секунду
            params["publishedAfter"] = published_after.strftime("%Y-%m-%dT00:00:00Z")
        data = self._get("search", params)
        ids = []
        for item in data.get("items", []):
            vid = (item.get("id") or {}).get("videoId")
            if vid and vid not in ids:
                ids.append(vid)
        total = int((data.get("pageInfo") or {}).get("totalResults") or 0)
        return ids, total

    def videos(self, ids: Iterable[str]) -> list[dict]:
        """Ролики со snippet, statistics и contentDetails (порядок — как у ids)."""
        return self._batched("videos", list(ids), "snippet,statistics,contentDetails")

    def channels(self, ids: Iterable[str]) -> list[dict]:
        return self._batched("channels", list(dict.fromkeys(ids)), "statistics,snippet")

    def _batched(self, endpoint: str, ids: list[str], part: str) -> list[dict]:
        by_id: dict[str, dict] = {}
        for i in range(0, len(ids), BATCH):
            chunk = ids[i : i + BATCH]
            data = self._get(endpoint, {"part": part, "id": ",".join(chunk), "maxResults": BATCH})
            for item in data.get("items", []):
                if item.get("id"):
                    by_id[item["id"]] = item
        return [by_id[i] for i in ids if i in by_id]


def suggest(client: httpx.Client, query: str, language: str = "ru") -> list[str]:
    """Подсказки поиска YouTube (то, что зрители набирают в строке поиска).

    Это неофициальный бесплатный адрес автодополнения Google без ключа и квоты.
    Если он не ответил или поменял формат — просто пустой список.
    """
    try:
        r = client.get(
            SUGGEST_URL,
            params={"client": "firefox", "ds": "yt", "hl": language, "q": query},
            timeout=10.0,
        )
        if r.status_code != 200:
            return []
        data = json.loads(r.content.decode(r.encoding or "utf-8", errors="replace"))
    except (httpx.HTTPError, ValueError, LookupError):
        return []
    if not (isinstance(data, list) and len(data) > 1 and isinstance(data[1], list)):
        return []
    out = []
    for s in data[1]:
        if isinstance(s, str) and s.strip() and s.strip().lower() != query.strip().lower():
            out.append(s.strip())
    return out
