"""niche-analyzer: YouTube API подменён httpx.MockTransport, Claude — фейком."""

import json
from datetime import UTC, datetime, timedelta

import httpx2 as httpx
import pytest
from typer.testing import CliRunner

from youtubum.core.project import Stage, VideoProject
from youtubum.niche_analyzer.analyzer import (
    NicheError,
    apply_topic,
    check_topic,
    estimate_cost,
    find_topics,
    load_report,
    report_key,
    report_markdown,
    report_summary,
    save_report,
)
from youtubum.niche_analyzer.ideas import Idea, build_prompt, ideas_from_suggestions
from youtubum.niche_analyzer.metrics import parse_duration, score_topic, video_stats
from youtubum.niche_analyzer.youtube import (
    KeyRejected,
    QuotaExceeded,
    QuotaTracker,
    ResponseCache,
    YouTubeAPI,
    quota_day,
    suggest,
)

NOW = datetime(2026, 12, 14, tzinfo=UTC)


def iso(days_ago: float) -> str:
    return (NOW - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeYouTube:
    """Мини-YouTube: запрос → ролики. Считает обращения к каждому методу."""

    def __init__(self, catalog: dict[str, list[dict]], channels: dict[str, dict]):
        self.catalog = catalog  # query → [{id, views, subs-channel, days, dur}]
        self.channels = channels  # channel id → {"subs": int | None}
        self.calls: list[tuple[str, dict]] = []
        self.fail: dict[str, httpx.Response] = {}

    def videos_by_id(self) -> dict[str, dict]:
        return {v["id"]: v for vs in self.catalog.values() for v in vs}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        endpoint = request.url.path.rsplit("/", 1)[-1]
        params = dict(request.url.params)
        self.calls.append((endpoint, params))
        assert params.get("key") == "yt-key"
        if endpoint in self.fail:
            return self.fail[endpoint]
        if endpoint == "search":
            items = self.catalog.get(params["q"], [])[: int(params["maxResults"])]
            return httpx.Response(
                200,
                json={
                    "pageInfo": {"totalResults": len(items) * 1000},
                    "items": [{"id": {"kind": "youtube#video", "videoId": v["id"]}} for v in items],
                },
            )
        if endpoint == "videos":
            by_id = self.videos_by_id()
            items = []
            for vid in params["id"].split(","):
                v = by_id[vid]
                items.append(
                    {
                        "id": vid,
                        "snippet": {
                            "title": v.get("title", f"Ролик {vid}"),
                            "channelId": v["ch"],
                            "channelTitle": f"Канал {v['ch']}",
                            "publishedAt": iso(v.get("days", 100)),
                        },
                        "statistics": {"viewCount": str(v["views"]), "likeCount": "10"},
                        "contentDetails": {"duration": v.get("dur", "PT25M")},
                    }
                )
            return httpx.Response(200, json={"items": items})
        if endpoint == "channels":
            items = []
            for cid in params["id"].split(","):
                subs = self.channels[cid]["subs"]
                stats = (
                    {"hiddenSubscriberCount": True}
                    if subs is None
                    else {"subscriberCount": str(subs), "hiddenSubscriberCount": False}
                )
                items.append({"id": cid, "statistics": stats})
            return httpx.Response(200, json={"items": items})
        return httpx.Response(404)

    def count(self, endpoint: str) -> int:
        return sum(1 for e, _ in self.calls if e == endpoint)


def videos(prefix: str, n: int, views: int, ch: str, **kw) -> list[dict]:
    return [{"id": f"{prefix}{i}", "views": views, "ch": ch, **kw} for i in range(n)]


@pytest.fixture
def yt():
    catalog = {
        # хорошая тема: небольшие каналы, длинные ролики, много просмотров
        "тайна курска": videos("k", 10, 300_000, "small", days=200, dur="PT40M"),
        # плохая тема: одни миллионники, мало просмотров, короткие ролики
        "чёрные дыры": videos("b", 10, 5_000, "big", days=900, dur="PT6M"),
        "космос": videos("s", 20, 1_000_000, "big", days=100, title="Популярное"),
    }
    channels = {"small": {"subs": 20_000}, "big": {"subs": 5_000_000}}
    return FakeYouTube(catalog, channels)


def make_api(fake, tmp_path=None, limit=10_000):
    client = httpx.Client(transport=httpx.MockTransport(fake))
    cache = ResponseCache(tmp_path / "cache" if tmp_path else None)
    quota = QuotaTracker(tmp_path / "quota.json" if tmp_path else None, limit)
    return YouTubeAPI("yt-key", client, cache=cache, quota=quota, backoff=0)


class FakeWriter:
    def __init__(self, ideas=None):
        self.calls = []
        self._ideas = ideas or [
            Idea(topic="Почему погиб «Курск»", query="тайна курска", angle="загадка"),
            Idea(topic="Чёрные дыры", query="чёрные дыры", angle="космос"),
            Idea(topic="Дубль", query="Тайна курска ", angle="повтор запроса"),
        ]

    def ideas(self, niche, count, videos, suggestions, exclude):
        self.calls.append((niche, count, videos, suggestions, exclude))
        return self._ideas


# --- метрики -------------------------------------------------------------------------


def test_parse_duration():
    assert parse_duration("PT1H2M3S") == 3723
    assert parse_duration("PT25M") == 1500
    assert parse_duration("P1DT1S") == 86401
    assert parse_duration("") == 0
    assert parse_duration("ерунда") == 0


def test_score_prefers_open_niche():
    def stats(views, subs, dur, days):
        vids = [
            {
                "id": f"v{i}",
                "snippet": {"channelId": "c", "publishedAt": iso(days), "title": "t"},
                "statistics": {"viewCount": str(views)},
                "contentDetails": {"duration": dur},
            }
            for i in range(10)
        ]
        chans = [{"id": "c", "statistics": {"subscriberCount": str(subs)}}]
        return video_stats(vids, chans)

    good = score_topic(stats(300_000, 20_000, "PT40M", 200), 5_000, now=NOW)
    bad = score_topic(stats(5_000, 5_000_000, "PT6M", 900), 1_000_000, now=NOW)
    assert good.outliers == 10 and bad.outliers == 0
    assert good.big_channel_share == 0 and bad.big_channel_share == 1
    assert good.long_share == 1 and bad.long_share == 0
    assert good.score > 60 > 25 > bad.score
    assert 0 <= bad.score <= good.score <= 100
    assert good.examples and good.examples[0].url.startswith("https://www.youtube.com/watch?v=")


def test_score_empty_and_few():
    empty = score_topic([], 0, now=NOW)
    assert empty.score == 0 and empty.videos == 0
    vids = [
        {
            "id": "x",
            "snippet": {"channelId": "c", "publishedAt": iso(30)},
            "statistics": {"viewCount": "900000"},
            "contentDetails": {"duration": "PT30M"},
        }
    ]
    few = score_topic(video_stats(vids, []), 10, now=NOW)
    assert few.few_data and few.median_subscribers is None


def test_hidden_subscribers():
    vids = [{"id": "x", "snippet": {"channelId": "c"}, "statistics": {}, "contentDetails": {}}]
    chans = [{"id": "c", "statistics": {"hiddenSubscriberCount": True}}]
    (s,) = video_stats(vids, chans)
    assert s.subscribers is None and s.views == 0 and not s.is_outlier


# --- клиент API: кэш и квота ---------------------------------------------------------------


def test_cache_saves_quota(yt, tmp_path):
    api = make_api(yt, tmp_path)
    ids, total = api.search("тайна курска", max_results=30)
    assert len(ids) == 10 and total == 10_000
    assert api.spent == 100 and api.quota.used == 100
    # второй раз — из кэша, квота не тратится, ключ в кэш не попал
    api2 = make_api(yt, tmp_path)
    assert api2.search("тайна курска", max_results=30)[0] == ids
    assert api2.spent == 0 and api2.cache_hits == 1 and yt.count("search") == 1
    for f in (tmp_path / "cache").iterdir():
        assert "yt-key" not in f.read_text(encoding="utf-8")


def test_videos_batched_by_50(tmp_path):
    fake = FakeYouTube({"q": videos("v", 120, 10, "c")}, {"c": {"subs": 1}})
    api = make_api(fake)
    out = api.videos([f"v{i}" for i in range(120)])
    assert len(out) == 120 and [v["id"] for v in out[:3]] == ["v0", "v1", "v2"]
    assert fake.count("videos") == 3 and api.spent == 3


def test_quota_tracker_blocks_and_rolls(tmp_path, monkeypatch):
    path = tmp_path / "quota.json"
    t = QuotaTracker(path, limit=150)
    t.spend(100)
    assert QuotaTracker(path, limit=150).used == 100
    with pytest.raises(QuotaExceeded):
        t.check(100)
    t.check(50)
    # новые сутки по Калифорнии — счётчик с нуля
    path.write_text(json.dumps({"day": "2000-01-01", "used": 999}), encoding="utf-8")
    assert QuotaTracker(path, limit=150).used == 0


def test_quota_day_is_pacific():
    # 07:00 UTC 14 декабря — в Калифорнии ещё 13-е
    assert quota_day(datetime(2026, 12, 14, 7, 0, tzinfo=UTC)).isoformat() == "2026-12-13"
    assert quota_day(datetime(2026, 12, 14, 9, 0, tzinfo=UTC)).isoformat() == "2026-12-14"


def test_local_quota_check_before_request(yt):
    api = make_api(yt, limit=50)
    with pytest.raises(QuotaExceeded):
        api.search("космос")
    assert yt.calls == []  # до YouTube запрос даже не дошёл


def _error(status, reason, message="msg"):
    body = {"error": {"code": status, "message": message, "errors": [{"reason": reason}]}}
    return httpx.Response(status, json=body)


def test_api_errors(yt, tmp_path):
    api = make_api(yt, tmp_path)
    yt.fail["search"] = _error(403, "quotaExceeded")
    with pytest.raises(QuotaExceeded):
        api.search("космос")
    assert api.quota.remaining == 0  # YouTube сказал «всё» — верим ему до сброса

    yt.fail["search"] = _error(400, "badRequest", "API key not valid. Please pass a valid API key.")
    with pytest.raises(KeyRejected, match="YOUTUBE_API_KEY"):
        make_api(yt).search("космос")
    yt.fail["search"] = _error(403, "accessNotConfigured")
    with pytest.raises(KeyRejected, match="не включён"):
        make_api(yt).search("космос")


def test_server_error_retried(yt):
    responses = iter([httpx.Response(503), None])
    orig = yt.__call__

    def flaky(request):
        r = next(responses)
        return r if r is not None else orig(request)

    api = YouTubeAPI("yt-key", httpx.Client(transport=httpx.MockTransport(flaky)), backoff=0)
    assert len(api.search("космос")[0]) == 20
    assert api.spent == 100  # неудачный запрос не считается


def test_suggest():
    def handler(request):
        assert request.url.params["ds"] == "yt"
        return httpx.Response(200, json=["космос", ["космос", "космос документальный", "Луна"]])

    client = httpx.Client(transport=httpx.MockTransport(handler))
    assert suggest(client, "космос") == ["космос документальный", "Луна"]

    def broken(request):
        return httpx.Response(200, content=b"<html>")

    assert suggest(httpx.Client(transport=httpx.MockTransport(broken)), "x") == []


# --- весь анализ ---------------------------------------------------------------------------------


def test_find_topics_ranks_and_spends_little(yt, tmp_path):
    api = make_api(yt, tmp_path)
    writer = FakeWriter()
    progress = []
    report = find_topics(
        api, "космос", writer=writer, suggestions=["космос документальный"], count=5,
        progress=progress.append, now=NOW,
    )  # fmt: skip
    # дубль запроса выкинут, кандидатов два
    assert [c.query for c in report.candidates] == ["тайна курска", "чёрные дыры"]
    niche, count, seeds, sugg, _ = writer.calls[0]
    assert niche == "космос" and count == 5 and sugg == ["космос документальный"]
    assert len(seeds) == 20 and seeds[0].views == 1_000_000
    ranked = report.ranked()
    assert ranked[0][1].topic == "Почему погиб «Курск»" and ranked[0][0] == 1
    assert ranked[0][1].score > ranked[1][1].score
    # разведка 100+1, каждая тема 100+1+1
    assert report.quota_spent == 101 + 2 * 102 <= estimate_cost(2)
    assert yt.count("search") == 3
    assert any("Проверяю тему 2/2" in p for p in progress)
    # discover смотрит год назад и по просмотрам
    discover = yt.calls[0][1]
    assert discover["order"] == "viewCount" and discover["publishedAfter"].startswith("2025-12-14")
    assert discover["regionCode"] == "RU" and discover["relevanceLanguage"] == "ru"


def test_find_without_claude_uses_suggestions(yt):
    report = find_topics(
        make_api(yt), "космос", writer=None,
        suggestions=["космос", "тайна курска", "чёрные дыры"], now=NOW,
    )  # fmt: skip
    assert [c.source for c in report.candidates] == ["suggest", "suggest"]
    assert report.candidates[0].topic == "Тайна курска"
    assert any("Claude или Gemini" in w for w in report.warnings)
    assert yt.count("search") == 2  # без Claude разведка не нужна


def test_find_claude_failure_falls_back(yt):
    class Broken:
        def ideas(self, *a):
            raise RuntimeError("overloaded")

    report = find_topics(make_api(yt), "космос", writer=Broken(), suggestions=["тайна курска"])
    assert report.candidates[0].source == "suggest"
    assert any("overloaded" in w for w in report.warnings)


def test_find_nothing_to_check(yt):
    with pytest.raises(NicheError):
        find_topics(make_api(yt), "космос", writer=None, suggestions=[])
    with pytest.raises(NicheError):
        find_topics(make_api(yt), "  ", writer=None, suggestions=["x"])


def test_find_stops_when_quota_ends(yt, tmp_path):
    api = make_api(yt, tmp_path, limit=101 + 102 + 50)
    report = find_topics(api, "космос", writer=FakeWriter(), now=NOW)
    first, second = report.candidates
    assert first.metrics is not None
    assert second.metrics is None and "квота" in second.error
    assert any("Квоты YouTube" in w for w in report.warnings)
    assert "[—]" in report_summary(report)


def test_check_topic(yt):
    report = check_topic(make_api(yt), "Тайна «Курска»", query="тайна курска", now=NOW)
    (cand,) = report.candidates
    assert cand.source == "user" and cand.metrics.videos == 10 and report.quota_spent == 102


# --- отчёты и выбор темы --------------------------------------------------------------------------


def test_report_roundtrip_and_apply(yt, tmp_path):
    report = find_topics(make_api(yt), "космос", writer=FakeWriter(), now=NOW)
    home = tmp_path / "home"
    path = save_report(report, home)
    assert path.with_suffix(".md").is_file()
    assert load_report("last", home).id == report.id
    assert load_report(report_key(report.id), home).id == report.id
    assert load_report(report.id, home).candidates[0].metrics.score == report.candidates[0].score
    with pytest.raises(NicheError):
        load_report("nope", home)
    md = report_markdown(report)
    assert "## 1. Почему погиб «Курск»" in md and "youtube.com/watch" in md

    project = VideoProject.create(tmp_path / "projects", "Черновик")
    cand = apply_topic(project, report, 1)
    m = VideoProject.load(project.root).manifest
    assert m.topic == cand.topic == "Почему погиб «Курск»"
    assert m.stages[Stage.NICHE].status == "done"
    assert m.notes["topic_source"] == "niche" and m.notes["niche_report"] == report.id
    assert int(m.notes["niche_score"]) == cand.score
    with pytest.raises(NicheError):
        apply_topic(project, report, 9)


def test_ideas_helpers():
    prompt = build_prompt("космос", 3, [], ["луна"], ["Старая тема"])
    assert "«космос»" in prompt and "Старая тема" in prompt and "- луна" in prompt
    ideas = ideas_from_suggestions(["луна", "Луна", "марс", "старая"], 5, ["старая"])
    assert [i.query for i in ideas] == ["луна", "марс"] and ideas[0].topic == "Луна"


# --- CLI ------------------------------------------------------------------------------------------


@pytest.fixture
def cli_env(tmp_path, monkeypatch, yt):
    from youtubum.core.config import get_settings
    from youtubum.niche_analyzer import cli as niche_cli

    monkeypatch.setenv("YOUTUBUM_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("YOUTUBE_API_KEY", "yt-key")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    monkeypatch.setenv("YOUTUBUM_NICHE_SUGGEST", "false")
    get_settings.cache_clear()
    monkeypatch.setattr(
        niche_cli, "make_client", lambda s: httpx.Client(transport=httpx.MockTransport(yt))
    )
    monkeypatch.setattr(niche_cli, "make_writer", lambda s: FakeWriter())
    yield tmp_path / "home"
    get_settings.cache_clear()


def test_cli_find_show_pick(cli_env):
    from youtubum.cli import app

    runner = CliRunner()
    r = runner.invoke(app, ["niche", "find", "космос", "-n", "3"])
    assert r.exit_code == 0, r.output
    assert "Почему погиб «Курск»" in r.output and "niche pick" in r.output

    r = runner.invoke(app, ["niche", "show", "last", "1"])
    assert r.exit_code == 0 and "Медиана просмотров" in r.output

    r = runner.invoke(app, ["niche", "pick", "last", "1", "--new"])
    assert r.exit_code == 0, r.output
    (root,) = VideoProject.list(cli_env / "projects")
    m = VideoProject.load(root).manifest
    assert m.title == m.topic == "Почему погиб «Курск»"
    assert m.stages[Stage.NICHE].status == "done"

    r = runner.invoke(app, ["niche", "pick", "last", "2", "--project", root.name])
    assert r.exit_code == 0 and VideoProject.load(root).manifest.topic == "Чёрные дыры"

    assert runner.invoke(app, ["niche", "pick", "last", "1"]).exit_code == 1
    r = runner.invoke(app, ["niche", "quota"])
    assert "Потрачено 305" in r.output
    r = runner.invoke(app, ["niche", "list"])
    assert "космос" in r.output


def test_cli_without_key(cli_env, monkeypatch):
    from youtubum.cli import app
    from youtubum.core.config import get_settings

    monkeypatch.setenv("YOUTUBE_API_KEY", "")
    get_settings.cache_clear()
    r = CliRunner().invoke(app, ["niche", "check", "тайна курска"])
    assert r.exit_code == 1 and "YOUTUBE_API_KEY" in r.output


# --- бот ------------------------------------------------------------------------------------------


def test_bot_niche_keyboard_and_command(yt, tmp_path):
    from telegram.ext import CommandHandler

    from youtubum.core.config import Settings
    from youtubum.interface.bot import YouTubumBot, niche_keyboard

    report = find_topics(make_api(yt), "космос", writer=FakeWriter(), now=NOW)
    kb = niche_keyboard(report)
    buttons = [row[0] for row in kb.inline_keyboard]
    assert buttons[0].text.startswith("1 · ") and "Курск" in buttons[0].text
    for b in buttons:
        assert len(b.callback_data.encode()) <= 64 and b.callback_data.startswith("nt:")

    settings = Settings(
        YOUTUBUM_HOME=str(tmp_path / "home"),
        TELEGRAM_BOT_TOKEN="123:abc",
        TELEGRAM_ALLOWED_USERS="1",
    )
    bot = YouTubumBot(settings, cwd=tmp_path)
    names = {c for h in bot.app.handlers[0] if isinstance(h, CommandHandler) for c in h.commands}
    assert "niche" in names

    save_report(report, settings.home)
    assert bot._report_by_key(report_key(report.id)).id == report.id
    project = VideoProject.create(settings.projects_dir, "Космос")
    assert bot._apply_niche_pick(project, {"report": report.id, "n": 2})
    assert VideoProject.load(project.root).manifest.topic == "Чёрные дыры"
    assert not bot._apply_niche_pick(project, {"report": "нет", "n": 1})
    assert not bot._apply_niche_pick(project, None)


def test_project_card_shows_niche(yt, tmp_path):
    from youtubum.interface.pipeline import project_card

    report = find_topics(make_api(yt), "космос", writer=FakeWriter(), now=NOW)
    project = VideoProject.create(tmp_path, "Ролик")
    apply_topic(project, report, 1)
    assert "Тема из анализа ниш, балл" in project_card(project)


class FakeMessage:
    def __init__(self):
        self.replies: list[FakeMessage] = []
        self.edits: list[tuple[str, object]] = []
        self.text = ""

    async def reply_text(self, text, **kw):
        m = FakeMessage()
        m.text = text
        self.replies.append(m)
        return m

    async def edit_text(self, text, reply_markup=None, **kw):
        self.text = text
        self.edits.append((text, reply_markup))


def test_bot_run_niche_flow(yt, tmp_path, monkeypatch):
    import asyncio
    import time

    from youtubum.core.config import Settings
    from youtubum.interface import bot as bot_mod
    from youtubum.niche_analyzer import cli as niche_cli

    settings = Settings(
        YOUTUBUM_HOME=str(tmp_path / "home"),
        TELEGRAM_BOT_TOKEN="123:abc",
        TELEGRAM_ALLOWED_USERS="1",
        YOUTUBE_API_KEY="yt-key",
    )
    report = find_topics(make_api(yt), "космос", writer=FakeWriter(), now=NOW)

    def fake_find(s, niche, progress=None, **kw):
        progress("Проверяю тему 1/2")
        time.sleep(0.2)
        return report

    monkeypatch.setattr(niche_cli, "run_find", fake_find)
    monkeypatch.setattr(bot_mod, "PROGRESS_EVERY", 0.05)
    bot = bot_mod.YouTubumBot(settings, cwd=tmp_path)
    msg = FakeMessage()
    asyncio.run(bot._run_niche(msg, 1, "космос"))
    (status,) = msg.replies
    final_text, kb = status.edits[-1]
    assert "Ниша «космос»" in final_text and kb.inline_keyboard
    assert any("Проверяю тему" in t for t, _ in status.edits[:-1])
    assert bot._niche_busy == set()

    def failing(s, niche, progress=None, **kw):
        raise NicheError("пусто")

    monkeypatch.setattr(niche_cli, "run_find", failing)
    msg = FakeMessage()
    asyncio.run(bot._run_niche(msg, 1, "космос"))
    assert "пусто" in msg.replies[0].edits[-1][0] and bot._niche_busy == set()

    # без ключа YouTube — подсказка про .env, без запуска
    bot.settings = Settings(YOUTUBUM_HOME=str(tmp_path / "home"), YOUTUBE_API_KEY="")
    msg = FakeMessage()
    asyncio.run(bot._run_niche(msg, 1, "космос"))
    assert "YOUTUBE_API_KEY" in msg.replies[0].text
