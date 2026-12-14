"""Оценка темы по выдаче YouTube: спрос, конкуренция, шанс пробиться.

Для темы берётся первая страница поиска (то, что видит зритель), к роликам —
статистика, к каналам — число подписчиков. Из этого считаются метрики:

* **спрос** — медиана просмотров и медиана просмотров в день (с поправкой на
  возраст ролика: старый ролик с миллионом просмотров и свежий с тем же
  миллионом — разный спрос);
* **шанс пробиться** — доля «выстреливших» роликов небольших каналов: просмотров
  в 2+ раза больше, чем подписчиков у канала. Если такие есть, алгоритм
  показывает тему не только крупным авторам;
* **конкуренция** — доля каналов-миллионников в выдаче, медиана подписчиков и
  общее число роликов по запросу;
* **формат** — есть ли в выдаче длинные ролики (20+ минут) и смотрят ли их:
  YouTubum делает ролики на 20–60 минут.

Итоговый балл 0–100 — взвешенная сумма. Пороги и веса — эвристика, их стоит
подстроить по опыту живых запусков (константы ниже).
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import UTC, datetime
from statistics import median

from pydantic import BaseModel

LONG_SECONDS = 20 * 60
RECENT_DAYS = 180
MIN_AGE_DAYS = 7  # свежий ролик не считаем моложе недели, иначе просмотры в день взлетают
BIG_CHANNEL = 1_000_000
SMALL_CHANNEL = 100_000
OUTLIER_RATIO = 2.0
OUTLIER_MIN_VIEWS = 20_000
FEW_VIDEOS = 5

# Нормировка: при этих значениях соответствующая часть балла равна 1
VPD_FULL = 3_000  # медиана просмотров в день
VIEWS_FULL = 1_000_000  # медиана просмотров
OUTLIERS_FULL = 0.3  # доля «выстреливших» роликов небольших каналов
LONG_FULL = 0.3  # доля длинных роликов

WEIGHTS = {"demand": 0.40, "opportunity": 0.25, "competition": 0.25, "format": 0.10}

_DURATION_RE = re.compile(
    r"^P(?:(?P<d>\d+)D)?(?:T(?:(?P<h>\d+)H)?(?:(?P<m>\d+)M)?(?:(?P<s>\d+(?:\.\d+)?)S)?)?$"
)


def parse_duration(value: str | None) -> int:
    """ISO 8601 «PT1H2M3S» → секунды; непонятное или пустое → 0."""
    m = _DURATION_RE.match(value or "")
    if not m:
        return 0
    d, h, mi, s = (float(m.group(k) or 0) for k in ("d", "h", "m", "s"))
    return int(d * 86400 + h * 3600 + mi * 60 + s)


def _int(value: object) -> int | None:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


@dataclass
class VideoStat:
    id: str
    title: str
    channel_id: str
    channel_title: str
    published_at: datetime | None
    views: int
    likes: int | None
    comments: int | None
    duration: int  # секунды
    subscribers: int | None = None  # None — канал скрывает число подписчиков

    @property
    def url(self) -> str:
        return f"https://www.youtube.com/watch?v={self.id}"

    def age_days(self, now: datetime) -> float:
        if not self.published_at:
            return 365.0
        return max(MIN_AGE_DAYS, (now - self.published_at).total_seconds() / 86400)

    def views_per_day(self, now: datetime) -> float:
        return self.views / self.age_days(now)

    @property
    def is_outlier(self) -> bool:
        """Ролик небольшого канала, набравший заметно больше просмотров, чем подписчиков."""
        subs = self.subscribers
        return (
            subs is not None
            and subs < SMALL_CHANNEL
            and self.views >= OUTLIER_MIN_VIEWS
            and self.views >= OUTLIER_RATIO * max(subs, 1)
        )


def video_stats(videos: list[dict], channels: list[dict]) -> list[VideoStat]:
    """Ответы videos.list и channels.list → список VideoStat (порядок как у videos)."""
    subs: dict[str, int | None] = {}
    for ch in channels:
        st = ch.get("statistics") or {}
        subs[ch.get("id", "")] = (
            None if st.get("hiddenSubscriberCount") else _int(st.get("subscriberCount"))
        )
    out = []
    for v in videos:
        sn = v.get("snippet") or {}
        st = v.get("statistics") or {}
        cid = sn.get("channelId", "")
        out.append(
            VideoStat(
                id=v.get("id", ""),
                title=sn.get("title", ""),
                channel_id=cid,
                channel_title=sn.get("channelTitle", ""),
                published_at=_date(sn.get("publishedAt")),
                views=_int(st.get("viewCount")) or 0,
                likes=_int(st.get("likeCount")),
                comments=_int(st.get("commentCount")),
                duration=parse_duration((v.get("contentDetails") or {}).get("duration")),
                subscribers=subs.get(cid),
            )
        )
    return out


class ExampleVideo(BaseModel):
    title: str
    channel: str
    views: int
    subscribers: int | None = None
    minutes: int
    published: str | None = None  # YYYY-MM-DD
    url: str


class TopicMetrics(BaseModel):
    videos: int  # сколько роликов разобрано
    total_results: int  # сколько всего находит YouTube (грубая оценка, до 1 млн)
    median_views: int
    median_views_per_day: float
    recent_share: float  # доля роликов моложе RECENT_DAYS
    long_share: float  # доля роликов 20+ минут
    long_median_views: int | None  # медиана просмотров длинных роликов
    big_channel_share: float  # доля роликов каналов-миллионников
    median_subscribers: int | None
    outliers: int  # «выстрелившие» ролики небольших каналов
    # части балла, 0..1
    demand: float
    opportunity: float
    competition: float
    format_fit: float
    score: int  # 0..100
    examples: list[ExampleVideo] = []

    @property
    def few_data(self) -> bool:
        return self.videos < FEW_VIDEOS


def _clamp(x: float) -> float:
    return max(0.0, min(1.0, x))


def _log_share(value: float, full: float) -> float:
    """log10-шкала: 1 → 0, full → 1."""
    if value <= 1:
        return 0.0
    return _clamp(math.log10(value) / math.log10(full))


def score_topic(
    stats: list[VideoStat], total_results: int, now: datetime | None = None, examples: int = 3
) -> TopicMetrics:
    now = now or datetime.now(UTC)
    n = len(stats)
    if n == 0:
        return TopicMetrics(
            videos=0, total_results=total_results, median_views=0, median_views_per_day=0,
            recent_share=0, long_share=0, long_median_views=None, big_channel_share=0,
            median_subscribers=None, outliers=0, demand=0, opportunity=0, competition=0,
            format_fit=0, score=0,
        )  # fmt: skip

    views = [s.views for s in stats]
    vpd = [s.views_per_day(now) for s in stats]
    long = [s for s in stats if s.duration >= LONG_SECONDS]
    known_subs = [s.subscribers for s in stats if s.subscribers is not None]
    recent = [s for s in stats if s.published_at and (now - s.published_at).days < RECENT_DAYS]
    big = [s for s in stats if (s.subscribers or 0) >= BIG_CHANNEL]
    outliers = [s for s in stats if s.is_outlier]

    med_views = int(median(views))
    med_vpd = float(median(vpd))
    long_share = len(long) / n
    big_share = len(big) / n
    med_subs = int(median(known_subs)) if known_subs else None

    demand = 0.6 * _log_share(med_vpd, VPD_FULL) + 0.4 * _log_share(med_views, VIEWS_FULL)
    opportunity = _clamp(len(outliers) / n / OUTLIERS_FULL)
    # число результатов: 1 тыс. и меньше — пусто, 1 млн — предел
    saturation = _clamp((math.log10(max(total_results, 1)) - 3) / 3)
    competition = 0.5 * big_share + 0.25 * _log_share(med_subs or 0, 3_000_000) + 0.25 * saturation
    format_fit = _clamp(long_share / LONG_FULL)
    if long and med_views:
        # длинные ролики есть, но их смотрят заметно хуже коротких — формат подходит хуже
        long_med = median(s.views for s in long)
        format_fit *= 0.5 + 0.5 * _clamp(long_med / med_views)

    total = (
        WEIGHTS["demand"] * demand
        + WEIGHTS["opportunity"] * opportunity
        + WEIGHTS["competition"] * (1 - competition)
        + WEIGHTS["format"] * format_fit
    )
    if n < FEW_VIDEOS:
        total *= n / FEW_VIDEOS  # по паре роликов выводы ненадёжны

    top = sorted(stats, key=lambda s: s.views_per_day(now), reverse=True)[:examples]
    return TopicMetrics(
        videos=n,
        total_results=total_results,
        median_views=med_views,
        median_views_per_day=round(med_vpd, 1),
        recent_share=round(len(recent) / n, 3),
        long_share=round(long_share, 3),
        long_median_views=int(median(s.views for s in long)) if long else None,
        big_channel_share=round(big_share, 3),
        median_subscribers=med_subs,
        outliers=len(outliers),
        demand=round(demand, 3),
        opportunity=round(opportunity, 3),
        competition=round(competition, 3),
        format_fit=round(format_fit, 3),
        score=round(100 * _clamp(total)),
        examples=[
            ExampleVideo(
                title=s.title,
                channel=s.channel_title,
                views=s.views,
                subscribers=s.subscribers,
                minutes=round(s.duration / 60),
                published=s.published_at.date().isoformat() if s.published_at else None,
                url=s.url,
            )
            for s in top
        ],
    )


def level(value: float, low: float = 0.35, high: float = 0.65) -> str:
    return "высокий" if value >= high else "средний" if value >= low else "низкий"


def level_f(value: float, low: float = 0.35, high: float = 0.65) -> str:
    return "высокая" if value >= high else "средняя" if value >= low else "низкая"
