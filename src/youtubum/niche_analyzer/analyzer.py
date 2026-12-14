"""Анализ ниши целиком: кандидаты → проверка каждой темы на YouTube → отчёт.

    youtubum niche find "космос"

1. **Разведка** (100 ед. квоты): самые просматриваемые ролики ниши за год плюс
   бесплатные подсказки поиска YouTube.
2. **Кандидаты**: Claude предлагает темы под длинный формат (без ключа Claude —
   подсказки поиска как есть).
3. **Проверка** (≈102 ед. на тему): первая страница поиска по запросу темы,
   статистика роликов и каналов → метрики и балл (metrics.py).

Отчёт сохраняется в YOUTUBUM_HOME/niche/reports/<id>.json (и .md для чтения).
Выбранная тема становится темой папки видео: `apply_topic`.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from youtubum.core.project import Stage, VideoProject, slugify

from .ideas import Idea, IdeaWriter, SeedVideo, ideas_from_suggestions
from .metrics import TopicMetrics, level, level_f, score_topic, video_stats
from .youtube import COSTS, KeyRejected, QuotaExceeded, YouTubeAPI, YouTubeError

Progress = Callable[[str], None]

DISCOVER_RESULTS = 50
CHECK_RESULTS = 30
DISCOVER_DAYS = 365
CHECK_COST = COSTS["search"] + COSTS["videos"] + COSTS["channels"]
DISCOVER_COST = COSTS["search"] + COSTS["videos"]


class NicheError(Exception):
    pass


def _noop(_: str) -> None:
    pass


class Candidate(BaseModel):
    topic: str
    query: str
    angle: str | None = None
    source: Literal["claude", "suggest", "user"] = "claude"
    metrics: TopicMetrics | None = None
    error: str | None = None

    @property
    def score(self) -> int:
        return self.metrics.score if self.metrics else -1


class NicheReport(BaseModel):
    id: str
    niche: str
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    region: str | None = None
    language: str | None = None
    quota_spent: int = 0
    candidates: list[Candidate] = Field(default_factory=list)
    suggestions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

    def ranked(self) -> list[tuple[int, Candidate]]:
        """(номер с 1 в порядке отчёта, кандидат) — от лучшего балла к худшему."""
        pairs = list(enumerate(self.candidates, 1))
        return sorted(pairs, key=lambda p: p[1].score, reverse=True)

    def get(self, n: int) -> Candidate:
        if not 1 <= n <= len(self.candidates):
            raise NicheError(f"В отчёте {self.id} нет темы №{n} (всего {len(self.candidates)})")
        return self.candidates[n - 1]


# --- хранение отчётов ----------------------------------------------------------------


def reports_dir(home: Path) -> Path:
    return home / "niche" / "reports"


def report_key(report_id: str) -> str:
    """Короткий ключ отчёта для кнопок Telegram (у callback_data предел 64 байта)."""
    return hashlib.sha1(report_id.encode("utf-8")).hexdigest()[:8]


def new_report_id(niche: str, now: datetime | None = None) -> str:
    return f"{(now or datetime.now()):%Y%m%d-%H%M%S}-{slugify(niche, 32)}"


def save_report(report: NicheReport, home: Path) -> Path:
    root = reports_dir(home)
    root.mkdir(parents=True, exist_ok=True)
    path = root / f"{report.id}.json"
    path.write_text(report.model_dump_json(indent=2), encoding="utf-8")
    (root / f"{report.id}.md").write_text(report_markdown(report), encoding="utf-8")
    return path


def list_reports(home: Path) -> list[Path]:
    root = reports_dir(home)
    if not root.is_dir():
        return []
    return sorted(root.glob("*.json"), reverse=True)


def load_report(ref: str, home: Path) -> NicheReport:
    """По id, пути к .json, короткому ключу или «last» — последний отчёт."""
    path = Path(ref).expanduser()
    if not path.is_file():
        files = list_reports(home)
        if ref in ("last", "latest", "последний"):
            path = files[0] if files else path
        else:
            path = reports_dir(home) / f"{ref}.json"
            if not path.is_file():
                match = [p for p in files if report_key(p.stem) == ref or p.stem.startswith(ref)]
                path = match[0] if len(match) == 1 else path
    if not path.is_file():
        raise NicheError(f"Отчёт {ref!r} не найден (см. `youtubum niche list`)")
    try:
        return NicheReport.model_validate_json(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise NicheError(f"{path}: повреждённый отчёт: {exc}") from exc


# --- анализ ----------------------------------------------------------------------------


def evaluate(
    api: YouTubeAPI,
    query: str,
    *,
    region: str | None,
    language: str | None,
    results: int = CHECK_RESULTS,
    now: datetime | None = None,
) -> TopicMetrics:
    """Метрики одной темы: поиск (100 ед.) + статистика роликов и каналов (по 1 ед.)."""
    ids, total = api.search(
        query, max_results=results, order="relevance", region=region, language=language
    )
    videos = api.videos(ids) if ids else []
    channels = api.channels(v["snippet"]["channelId"] for v in videos if v.get("snippet"))
    return score_topic(video_stats(videos, channels), total, now=now)


def discover(
    api: YouTubeAPI, niche: str, *, region: str | None, language: str | None, now: datetime
) -> list[SeedVideo]:
    """Самые просматриваемые ролики ниши за год — контекст для Claude."""
    ids, _ = api.search(
        niche,
        max_results=DISCOVER_RESULTS,
        order="viewCount",
        region=region,
        language=language,
        published_after=now - timedelta(days=DISCOVER_DAYS),
    )
    stats = video_stats(api.videos(ids), []) if ids else []
    return [
        SeedVideo(
            title=s.title,
            views=s.views,
            channel=s.channel_title,
            minutes=round(s.duration / 60),
            published=s.published_at.date().isoformat() if s.published_at else None,
        )
        for s in stats
    ]


def estimate_cost(count: int) -> int:
    """Квота на `find` без учёта кэша (худший случай)."""
    return DISCOVER_COST + count * CHECK_COST


def find_topics(
    api: YouTubeAPI,
    niche: str,
    *,
    writer: IdeaWriter | None,
    suggestions: list[str] | None = None,
    count: int = 8,
    region: str | None = "RU",
    language: str | None = "ru",
    exclude: list[str] | None = None,
    progress: Progress = _noop,
    now: datetime | None = None,
) -> NicheReport:
    niche = niche.strip()
    if not niche:
        raise NicheError("Укажите нишу, например «космос» или «история России»")
    now = now or datetime.now(UTC)
    report = NicheReport(
        id=new_report_id(niche), niche=niche, region=region, language=language,
        suggestions=list(suggestions or []),
    )  # fmt: skip
    exclude = list(exclude or [])
    start_spent = api.spent

    # 1. разведка: без неё Claude предлагает темы вслепую, но это не повод падать
    seeds: list[SeedVideo] = []
    if writer is not None:
        progress(f"Смотрю популярные ролики по нише «{niche}»…")
        try:
            seeds = discover(api, niche, region=region, language=language, now=now)
        except (QuotaExceeded, KeyRejected):
            raise
        except YouTubeError as exc:
            report.warnings.append(f"Не удалось посмотреть популярные ролики: {exc}")

    # 2. кандидаты
    ideas: list[Idea] = []
    source: Literal["claude", "suggest"] = "claude"
    if writer is not None:
        who = getattr(writer, "name", "Claude")
        progress(f"{who} подбирает темы…")
        try:
            ideas = writer.ideas(niche, count, seeds[:40], report.suggestions[:20], exclude)
        except Exception as exc:  # noqa: BLE001 — любой сбой модели → запасной путь
            report.warnings.append(f"{who} не смог предложить темы ({exc}); беру подсказки поиска")
            ideas = []
    if not ideas:
        source = "suggest"
        ideas = ideas_from_suggestions(report.suggestions, count, exclude + [niche])
        if writer is None:
            report.warnings.append(
                "Без ключа Claude или Gemini темы взяты из подсказок поиска YouTube как есть"
            )
    if not ideas:
        raise NicheError(
            "Не из чего выбирать: подсказки поиска пусты, а Claude и Gemini недоступны. "
            "Проверьте ключ ANTHROPIC_API_KEY или GEMINI_API_KEY или уточните нишу."
        )

    seen: set[str] = set()
    for idea in ideas:
        key = idea.query.strip().lower()
        if key and key not in seen:
            seen.add(key)
            report.candidates.append(
                Candidate(topic=idea.topic.strip(), query=idea.query.strip(),
                          angle=idea.angle, source=source)
            )  # fmt: skip

    # 3. проверка каждой темы
    total = len(report.candidates)
    for i, cand in enumerate(report.candidates, 1):
        progress(f"Проверяю тему {i}/{total}: {cand.topic}")
        try:
            cand.metrics = evaluate(api, cand.query, region=region, language=language, now=now)
        except QuotaExceeded as exc:
            cand.error = "не проверена: кончилась квота"
            report.warnings.append(str(exc))
            for rest in report.candidates[i:]:
                rest.error = "не проверена: кончилась квота"
            break
        except KeyRejected:
            raise
        except YouTubeError as exc:
            cand.error = str(exc)
    report.quota_spent = api.spent - start_spent
    if not any(c.metrics for c in report.candidates):
        report.warnings.append("Ни одну тему не удалось проверить на YouTube")
    return report


def check_topic(
    api: YouTubeAPI,
    topic: str,
    *,
    query: str | None = None,
    region: str | None = "RU",
    language: str | None = "ru",
    now: datetime | None = None,
) -> NicheReport:
    """Проверить одну свою тему (≈102 ед. квоты)."""
    topic = topic.strip()
    if not topic:
        raise NicheError("Пустая тема")
    start = api.spent
    cand = Candidate(topic=topic, query=(query or topic).strip(), source="user")
    cand.metrics = evaluate(api, cand.query, region=region, language=language, now=now)
    return NicheReport(
        id=new_report_id(topic), niche=topic, region=region, language=language,
        candidates=[cand], quota_spent=api.spent - start,
    )  # fmt: skip


# --- выбранная тема → папка видео ----------------------------------------------------


def apply_topic(project: VideoProject, report: NicheReport, n: int) -> Candidate:
    """Тема №n из отчёта становится темой ролика; этап niche отмечается выполненным."""
    cand = report.get(n)
    m = project.manifest
    m.topic = cand.topic
    m.notes["topic_source"] = "niche"
    m.notes["niche_report"] = report.id
    m.notes["niche_query"] = cand.query
    if cand.metrics:
        m.notes["niche_score"] = str(cand.metrics.score)
    else:
        m.notes.pop("niche_score", None)
    project.set_stage(Stage.NICHE, "done")
    return cand


# --- тексты для людей -----------------------------------------------------------------


def _num(n: int | float | None) -> str:
    if n is None:
        return "—"
    n = float(n)
    for div, unit in ((1e9, " млрд"), (1e6, " млн"), (1e3, " тыс.")):
        if abs(n) >= div:
            v = n / div
            return f"{v:.1f}".rstrip("0").rstrip(".").replace(".", ",") + unit
    return f"{n:.0f}"


def _pct(x: float) -> str:
    return f"{round(x * 100)}%"


def verdict(m: TopicMetrics) -> str:
    parts = [f"спрос {level(m.demand)}", f"конкуренция {level_f(m.competition)}"]
    if m.outliers:
        parts.append(f"небольшие каналы пробиваются ({m.outliers})")
    if m.few_data:
        parts.append("мало данных")
    return ", ".join(parts)


def candidate_details(cand: Candidate, n: int | None = None) -> str:
    """Подробно об одной теме: для бота и `niche show`."""
    head = f"{n}. {cand.topic}" if n else cand.topic
    lines = [head, f"Запрос: «{cand.query}»"]
    if cand.angle and cand.source == "claude":
        lines.append(f"Почему: {cand.angle}")
    m = cand.metrics
    if m is None:
        lines.append(f"Не проверена: {cand.error or 'нет данных'}")
        return "\n".join(lines)
    lines += [
        f"Балл: {m.score}/100 — {verdict(m)}",
        f"Медиана просмотров: {_num(m.median_views)}, в день: {_num(m.median_views_per_day)}",
        f"Роликов по запросу: ~{_num(m.total_results)}; каналов-миллионников в топе: "
        f"{_pct(m.big_channel_share)}; медиана подписчиков: {_num(m.median_subscribers)}",
        f"Длинных (20+ мин): {_pct(m.long_share)}"
        + (f", их медиана {_num(m.long_median_views)}" if m.long_median_views else "")
        + f"; свежих (до полугода): {_pct(m.recent_share)}",
    ]
    if m.examples:
        lines.append("Сильнейшие ролики:")
        for e in m.examples:
            subs = f", {_num(e.subscribers)} подп." if e.subscribers is not None else ""
            stat = f"{_num(e.views)} просм., {e.minutes} мин"
            lines.append(f"• {e.title} — {stat} ({e.channel}{subs})")
            lines.append(f"  {e.url}")
    return "\n".join(lines)


def report_summary(report: NicheReport, limit: int | None = None) -> str:
    """Короткий список тем по убыванию балла: для бота и терминала."""
    lines = [f"Ниша «{report.niche}» — темы по убыванию балла:"]
    for n, c in report.ranked()[:limit]:
        if c.metrics:
            lines.append(f"{n}. [{c.metrics.score}] {c.topic} — {verdict(c.metrics)}")
        else:
            lines.append(f"{n}. [—] {c.topic} — {c.error or 'не проверена'}")
    if report.warnings:
        lines.append("")
        lines += [f"⚠️ {w}" for w in dict.fromkeys(report.warnings)]
    lines.append("")
    lines.append(f"Потрачено квоты YouTube: {report.quota_spent} ед. Отчёт: {report.id}")
    return "\n".join(lines)


def report_markdown(report: NicheReport) -> str:
    out = [
        f"# Ниша «{report.niche}»",
        "",
        f"{report.created_at:%Y-%m-%d %H:%M} UTC · регион {report.region or '—'} · "
        f"язык {report.language or '—'} · квота {report.quota_spent} ед.",
        "",
    ]
    for w in dict.fromkeys(report.warnings):
        out.append(f"> ⚠️ {w}")
    if report.warnings:
        out.append("")
    for n, c in report.ranked():
        out.append(f"## {candidate_details(c, n).splitlines()[0]}")
        out.append("")
        out += candidate_details(c).splitlines()[1:]
        out.append("")
    if report.suggestions:
        out.append("## Подсказки поиска YouTube")
        out.append("")
        out += [f"- {s}" for s in report.suggestions]
        out.append("")
    return "\n".join(out)


def report_json(report: NicheReport) -> str:
    return json.dumps(json.loads(report.model_dump_json()), ensure_ascii=False, indent=2)
