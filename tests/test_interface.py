import asyncio
import sys

import pytest

from youtubum.core.config import Settings
from youtubum.core.project import VideoProject
from youtubum.interface.jobs import Job, JobError, JobManager, JobState, Step
from youtubum.interface.pipeline import (
    build_steps,
    parse_chapter_caption,
    project_card,
    result_files,
    script_bundle,
)
from youtubum.interface.state import AccessError, BotState, parse_allowed_users

# --- доступ и состояние -----------------------------------------------------------


def test_allowed_users():
    assert parse_allowed_users("") == frozenset()
    assert parse_allowed_users(" 123, 456;789 ") == {123, 456, 789}
    with pytest.raises(AccessError, match="числовой id"):
        parse_allowed_users("@friend")
    with pytest.raises(AccessError):
        parse_allowed_users("abc")


def test_bot_state_persists(tmp_path):
    path = tmp_path / "home" / "bot_state.json"
    s = BotState(path)
    assert s.current(1) is None
    s.set_current(1, "20261214-космос")
    assert BotState(path).current(1) == "20261214-космос"
    s.set_current(1, None)
    assert BotState(path).current(1) is None
    path.write_text("не json", encoding="utf-8")
    assert BotState(path).current(1) is None


@pytest.mark.parametrize(
    ("caption", "expected"),
    [
        (None, None),
        ("", None),
        ("3", 3),
        ("Часть 12", 12),
        ("гл. 2", 2),
        ("весь ролик", 0),
        ("Всё", 0),
        ("0", None),
        ("1 и 2", None),
        ("озвучка", None),
    ],
)
def test_parse_chapter_caption(caption, expected):
    assert parse_chapter_caption(caption) == expected


# --- шаги и карточка ---------------------------------------------------------------


def test_build_steps(setup):
    project, _ = setup
    root = str(project.root)
    steps = build_steps("all", project.root)
    assert [s.args[:2] for s in steps] == [
        ["script", "all"],
        ["voice", "generate"],
        ["media", "all"],
        ["montage", "render"],
    ]
    assert all(s.args[2] == root for s in steps)
    voice = steps[1]
    assert voice.when() is None
    project.manifest.voiceover_file = "audio/voiceover.mp3"
    project.save()
    assert "озвучка всего ролика" in voice.when()
    assert build_steps("export", project.root)[0].args[:2] == ["montage", "export"]
    with pytest.raises(KeyError):
        build_steps("nope", project.root)


def test_project_card_and_bundle(scripted):
    card = project_card(scripted)
    assert "Космос" in card and "plan-20" in card
    assert "✅ План" in card and "✅ Главы" in card and "⚪️ Монтаж" in card
    assert "Частей: 3, написано 3" in card
    bundle = script_bundle(scripted)
    assert bundle.startswith("Космос")
    assert "# План" in bundle and "# Часть 2. Ядро" in bundle
    assert bundle.index("Часть 1.") < bundle.index("Часть 3.")


def test_bundle_empty_and_results(setup):
    project, _ = setup
    assert script_bundle(project) is None
    assert result_files(project, "all") == []
    (project.root / "render" / "final.mp4").write_bytes(b"x")
    (project.root / "render" / "youtube-chapters.txt").write_text("0:00 Начало\n", encoding="utf-8")
    (project.root / "media" / "credits.md").write_text("авторы\n", encoding="utf-8")
    names = [f.path.name for f in result_files(project, "montage")]
    assert names == ["final.mp4", "youtube-chapters.txt", "credits.md"]
    assert [f.path.name for f in result_files(project, "export")] == ["youtube-chapters.txt"]
    assert result_files(project, "script") == []
    assert "Готовый ролик" in project_card(project)


# --- фоновые задачи ------------------------------------------------------------------

FAKE_CLI = """
import sys, time
args = sys.argv[1:]
if args[0] == "fail":
    print("работаю")
    print("Ошибка: нет ключа", file=sys.stderr)
    sys.exit(1)
if args[0] == "sleep":
    print("сплю", flush=True)
    time.sleep(float(args[1]))
for i in range(3):
    print(f"{args[0]} {i}")
"""


def fake_command(args):
    return [sys.executable, "-c", FAKE_CLI, *args]


def make_job(project_id="p1", steps=None, tmp_path=None):
    return Job(
        project_id=project_id,
        project_root=tmp_path,
        action="all",
        title="Тест",
        steps=steps or [Step("Раз", ["one"]), Step("Два", ["two"])],
        chat_id=1,
        user_id=1,
    )


def test_job_runs_steps(tmp_path):
    finished = []

    async def main():
        async def on_finish(job):
            finished.append(job.state)

        mgr = JobManager(command=fake_command, cwd=tmp_path, on_finish=on_finish)
        skip = Step("Пропуск", ["x"], when=lambda: "уже есть")
        job = mgr.submit(make_job(steps=[Step("Раз", ["one"]), skip, Step("Два", ["two"])]))
        assert job.id == 1 and job.active
        await mgr.wait(job)
        return job

    job = asyncio.run(main())
    assert job.state == JobState.DONE
    assert finished == [JobState.DONE]
    assert "one 2" in job.log and "two 0" in job.log
    assert job.skipped == ["Пропуск: уже есть"]
    assert job.elapsed > 0


def test_job_failure_stops(tmp_path):
    async def main():
        mgr = JobManager(command=fake_command, cwd=tmp_path)
        job = mgr.submit(make_job(steps=[Step("Сбой", ["fail"]), Step("Дальше", ["two"])]))
        await mgr.wait(job)
        return job

    job = asyncio.run(main())
    assert job.state == JobState.FAILED
    assert job.error == "Ошибка: нет ключа"
    assert job.step_index == 0
    assert "two 0" not in job.log


def test_job_cancel_and_queue(tmp_path):
    async def main():
        mgr = JobManager(command=fake_command, cwd=tmp_path, max_jobs=1)
        slow = mgr.submit(make_job("p1", [Step("Долго", ["sleep", "30"])], tmp_path))
        with pytest.raises(JobError, match="уже идёт"):
            mgr.submit(make_job("p1", tmp_path=tmp_path))
        queued = mgr.submit(make_job("p2", [Step("Раз", ["one"])], tmp_path))
        third = mgr.submit(make_job("p3", [Step("Раз", ["one"])], tmp_path))
        for _ in range(100):
            if "сплю" in slow.log:
                break
            await asyncio.sleep(0.05)
        assert slow.state == JobState.RUNNING
        assert queued.state == JobState.QUEUED
        assert mgr.queue_position(third) == 1
        assert mgr.cancel(third)
        assert mgr.cancel(slow)
        await asyncio.wait_for(mgr.wait(slow), 10)
        await asyncio.wait_for(mgr.wait(queued), 10)
        await mgr.wait(third)
        return slow, queued, third, mgr

    slow, queued, third, mgr = asyncio.run(main())
    assert slow.state == JobState.CANCELLED
    assert slow.elapsed < 10
    assert third.state == JobState.CANCELLED
    assert queued.state == JobState.DONE
    assert mgr.active() == []
    assert not mgr.cancel(slow)


def test_job_runs_real_cli(scripted, tmp_path, monkeypatch):
    """Шаг запускает настоящий `python -m youtubum.cli`."""
    monkeypatch.setenv("YOUTUBUM_HOME", str(tmp_path / "home"))

    async def main():
        mgr = JobManager(cwd=tmp_path)
        steps = [Step("Статус", ["voice", "status", str(scripted.root)])]
        job = mgr.submit(make_job(steps=steps, tmp_path=scripted.root))
        await asyncio.wait_for(mgr.wait(job), 60)
        return job

    job = asyncio.run(main())
    assert job.state == JobState.DONE, list(job.log)
    assert any("Ядро: нет озвучки" in line for line in job.log)


# --- сборка бота ---------------------------------------------------------------------


def test_bot_builds_without_network(setup, tmp_path):
    from telegram.ext import CommandHandler

    from youtubum.interface.bot import YouTubumBot, project_key

    project, _ = setup
    settings = Settings(
        YOUTUBUM_HOME=str(project.root.parent.parent),
        TELEGRAM_BOT_TOKEN="123456:TEST",
        TELEGRAM_ALLOWED_USERS="42, 43",
    )
    bot = YouTubumBot(settings, cwd=tmp_path)
    assert bot.allowed == {42, 43}
    assert bot.upload_limit == 50 * 1024 * 1024
    commands = {c for h in bot.app.handlers[0] if isinstance(h, CommandHandler) for c in h.commands}
    assert {"new", "projects", "all", "script", "voice", "media", "montage", "cancel"} <= commands
    key = project_key(project.manifest.id)
    assert len(f"run:export:{key}".encode()) <= 64
    assert bot._by_key(key).manifest.id == project.manifest.id
    markup = bot._card_keyboard(project)
    assert all(len(b.callback_data.encode()) <= 64 for row in markup.inline_keyboard for b in row)

    job = make_job(project.manifest.id, tmp_path=project.root)
    job.state = JobState.RUNNING
    job.started = 0.0
    job.log.extend(["▶ Раз", "строка"])
    text = bot._progress_text(job)
    assert "шаг 1/2: Раз" in text and "строка" in text


def test_bot_requires_token(tmp_path):
    from youtubum.interface.bot import YouTubumBot

    with pytest.raises(ValueError, match="TELEGRAM_BOT_TOKEN"):
        YouTubumBot(Settings(YOUTUBUM_HOME=str(tmp_path), TELEGRAM_BOT_TOKEN=None))


def test_bot_local_api(tmp_path):
    from youtubum.interface.bot import YouTubumBot

    s = Settings(
        YOUTUBUM_HOME=str(tmp_path),
        TELEGRAM_BOT_TOKEN="1:x",
        TELEGRAM_API_URL="http://localhost:8081/",
    )
    bot = YouTubumBot(s, cwd=tmp_path)
    assert bot.download_limit == bot.upload_limit == 2000 * 1024 * 1024
    assert bot.app.bot.base_url.startswith("http://localhost:8081/bot")


def test_project_new_in_state(setup):
    project, _ = setup
    assert VideoProject.load(project.root).manifest.title == "Космос"


def test_missing_requirements(setup, tmp_path, monkeypatch):
    from youtubum.interface.pipeline import missing_requirements

    project, _ = setup
    bare = Settings(YOUTUBUM_HOME=str(tmp_path), ANTHROPIC_API_KEY=None, GEMINI_API_KEY=None)
    assert any("ANTHROPIC_API_KEY" in m for m in missing_requirements("script", bare, project))
    assert any("GEMINI_API_KEY" in m for m in missing_requirements("voice", bare, project))
    project.manifest.voiceover_file = "audio/voiceover.mp3"
    assert missing_requirements("voice", bare, project) == []
    keys = Settings(YOUTUBUM_HOME=str(tmp_path), ANTHROPIC_API_KEY="a", GEMINI_API_KEY="g")
    assert missing_requirements("script", keys, project) == []
    monkeypatch.setattr("shutil.which", lambda name: None)
    assert any("FFmpeg" in m for m in missing_requirements("montage", keys, project))


def test_parse_scene_ref():
    from youtubum.interface.bot import parse_scene_ref

    assert parse_scene_ref("3.7") == (3, 7)
    assert parse_scene_ref("сцена 12 4") == (12, 4)
    assert parse_scene_ref("3") is None
    assert parse_scene_ref(None) is None
    assert parse_scene_ref("0.1") is None


def test_script_step_skipped_when_ready(scripted):
    step = build_steps("all", scripted.root)[0]
    assert step.when() == "сценарий уже готов"
    s = Settings(YOUTUBUM_HOME=str(scripted.root), ANTHROPIC_API_KEY=None, GEMINI_API_KEY="g")
    from youtubum.interface.pipeline import missing_requirements

    assert missing_requirements("script", s, scripted) == []
    assert missing_requirements("media", s, scripted)
