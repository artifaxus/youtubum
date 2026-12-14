import asyncio
import sys

import pytest

from youtubum.core.config import Settings
from youtubum.core.project import VideoProject
from youtubum.interface.jobs import Job, JobError, JobManager, JobState, Step
from youtubum.interface.pipeline import (
    ACTIONS,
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
    # без Claude раскадровку делает Gemini
    assert missing_requirements("media", s, scripted) == []
    none = Settings(YOUTUBUM_HOME=str(scripted.root), ANTHROPIC_API_KEY=None, GEMINI_API_KEY=None)
    assert any("раскадровки" in m for m in missing_requirements("media", none, scripted))


# --- инструменты: можно выключить по отдельности -------------------------------------


def test_tool_flags_from_env_words(tmp_path):
    s = Settings(
        YOUTUBUM_HOME=str(tmp_path),
        _env_file=None,
        YOUTUBUM_TOOL_SCRIPT="off",
        YOUTUBUM_TOOL_VOICE="выкл",
        YOUTUBUM_TOOL_MEDIA="",
    )
    assert not s.tool_script and not s.tool_voice
    assert s.tool_media and s.tool_niche  # пусто или не задано — включён


def test_helper_llm_choice(tmp_path):
    def make(**kw):
        return Settings(YOUTUBUM_HOME=str(tmp_path), _env_file=None, **kw)

    assert make().helper is None
    assert make(GEMINI_API_KEY="g").helper == "gemini"
    assert make(ANTHROPIC_API_KEY="a", GEMINI_API_KEY="g").helper == "claude"
    assert make(ANTHROPIC_API_KEY="a", GEMINI_API_KEY="g", YOUTUBUM_HELPER_LLM="gemini").helper == (
        "gemini"
    )
    assert make(GEMINI_API_KEY="g", YOUTUBUM_HELPER_LLM="claude").helper is None


def test_disabled_tools_in_bot_steps(setup, tmp_path):
    from youtubum.interface.pipeline import describe, disabled_message

    project, _ = setup
    s = Settings(
        YOUTUBUM_HOME=str(tmp_path),
        _env_file=None,
        YOUTUBUM_TOOL_SCRIPT="off",
        YOUTUBUM_TOOL_MEDIA="off",
    )
    assert [st.title for st in build_steps("all", project.root, s)] == ["Озвучка", "Монтаж"]
    assert describe("all", s) == "озвучка → монтаж"
    assert "/paste" in disabled_message("script", s)
    assert "/tools" in disabled_message("media", s)
    assert disabled_message("voice", s) is None
    assert disabled_message("montage", s) is None


def test_bot_tools_toggle(setup, tmp_path, monkeypatch):
    from youtubum.core.envfile import read_env
    from youtubum.interface.bot import YouTubumBot

    project, _ = setup
    env = tmp_path / "bot.env"
    monkeypatch.setenv("YOUTUBUM_ENV_FILE", str(env))
    settings = Settings(
        YOUTUBUM_HOME=str(project.root.parent.parent),
        _env_file=None,
        TELEGRAM_BOT_TOKEN="123456:TEST",
        TELEGRAM_ALLOWED_USERS="42",
    )
    bot = YouTubumBot(settings, cwd=tmp_path)
    labels = [b.text for row in bot._card_keyboard(project).inline_keyboard for b in row]
    assert ACTIONS["script"].button in labels

    class Message:
        async def edit_text(self, text, reply_markup=None):
            self.text = text

    class Query:
        message = Message()
        answers: list[str] = []

        async def answer(self, text=None, show_alert=False):
            self.answers.append(text)

    q = Query()
    asyncio.run(bot._toggle_tool(q, "script"))
    assert q.answers == ["Сценарий (Claude): выключен"]
    assert read_env(env)["YOUTUBUM_TOOL_SCRIPT"] == "off"
    assert not bot.settings.tool_script
    assert bot.jobs._env["YOUTUBUM_TOOL_SCRIPT"] == "off"  # дочерние команды узнают сразу
    labels = [b.text for row in bot._card_keyboard(project).inline_keyboard for b in row]
    assert ACTIONS["script"].button not in labels
    text, keyboard = bot._tools_view()
    assert "Сценарий (Claude) — выключен" in text
    assert "▶️ Включить: Сценарий (Claude)" in [b.text for r in keyboard.inline_keyboard for b in r]


def test_gemini_schema_is_inlined():
    import json

    from youtubum.core.gemini_text import inline_schema
    from youtubum.media_picker.scenes import SceneDrafts

    schema = inline_schema(SceneDrafts.model_json_schema())
    text = json.dumps(schema)
    assert "$ref" not in text and "$defs" not in text
    wiki = schema["properties"]["scenes"]["items"]["properties"]["wiki_query"]
    assert wiki["type"] == ["string", "null"]


# --- доступ и свои тексты ----------------------------------------------------------


def test_access_mode():
    from youtubum.interface.state import access_mode

    assert access_mode(frozenset({1}), False) == "list"
    assert access_mode(frozenset({1}), True) == "list"  # оба замка: нужен и список
    assert access_mode(frozenset(), True) == "botfather"
    assert access_mode(frozenset(), False) == "none"


def test_bot_gate_botfather_access(tmp_path):
    from youtubum.interface.bot import YouTubumBot

    def make(**kw):
        s = Settings(YOUTUBUM_HOME=str(tmp_path), _env_file=None, TELEGRAM_BOT_TOKEN="1:x", **kw)
        return YouTubumBot(s, cwd=tmp_path)

    assert make(TELEGRAM_BOTFATHER_ACCESS="true")._allowed(999)
    assert not make()._allowed(999)
    both = make(TELEGRAM_BOTFATHER_ACCESS="true", TELEGRAM_ALLOWED_USERS="5")
    assert both._allowed(5) and not both._allowed(999)


def test_bot_texts_file(tmp_path):
    import os

    from youtubum.interface.texts import DEFAULTS, BotTexts, ensure_file, fill, load_overrides

    path = tmp_path / "bot_texts.toml"
    added = ensure_file(path)
    assert set(added) == set(DEFAULTS)
    assert load_overrides(path) == {}  # не правили — своих текстов нет
    t = BotTexts(path)
    assert t("your_id", id=7) == "Ваш Telegram id: 7"
    assert t("help") == DEFAULTS["help"]

    text = path.read_text(encoding="utf-8")
    old = "your_id = '''\nВаш Telegram id: {id}'''"
    assert old in text
    text = text.replace(old, "your_id = '''\nТвой номер — {id} {опечатка}\n'''")
    path.write_text(text, encoding="utf-8")
    os.utime(path, ns=(1, 2))  # другое время изменения — файл перечитается
    assert t("your_id", id=7) == "Твой номер — 7 {опечатка}"
    assert load_overrides(path) == {"your_id": "Твой номер — {id} {опечатка}"}

    # ошибка в файле: бот продолжает с прежними текстами
    path.write_text("your_id = '''\nсломано", encoding="utf-8")
    os.utime(path, ns=(3, 4))
    assert t("your_id", id=7) == "Твой номер — 7 {опечатка}"
    assert t.error

    # удалённый текст при `ensure_file` возвращается, исправленные не трогаются
    path.write_text("help = '''\nМоя помощь'''\n", encoding="utf-8")
    added = ensure_file(path)
    assert "help" not in added and "your_id" in added
    assert load_overrides(path) == {"help": "Моя помощь"}
    assert fill("{a}-{b}", {"a": 1}) == "1-{b}"


def test_bot_uses_custom_texts(setup, tmp_path):
    from youtubum.interface.bot import YouTubumBot, commands_menu

    project, _ = setup
    home = project.root.parent.parent
    (home / "bot_texts.toml").write_text(
        "button_script = '''\nНаписать текст'''\nmenu_new = '''\nСоздать'''\n", encoding="utf-8"
    )
    settings = Settings(
        YOUTUBUM_HOME=str(home), _env_file=None, TELEGRAM_BOT_TOKEN="1:x",
        TELEGRAM_ALLOWED_USERS="42",
    )  # fmt: skip
    bot = YouTubumBot(settings, cwd=tmp_path)
    labels = [b.text for row in bot._card_keyboard(project).inline_keyboard for b in row]
    assert "Написать текст" in labels
    assert {c.command: c.description for c in commands_menu(bot.t)}["new"] == "Создать"
    # бот дописал в файл остальные тексты — правки владельца на месте
    assert "Написать текст" in (home / "bot_texts.toml").read_text(encoding="utf-8")
    assert "help = '''" in (home / "bot_texts.toml").read_text(encoding="utf-8")


def test_bot_texts_saved_by_notepad(tmp_path):
    """Блокнот: BOM и CRLF — неизменённые тексты не становятся «своими»."""
    from youtubum.interface.texts import ensure_file, load_overrides

    path = tmp_path / "bot_texts.toml"
    ensure_file(path)
    text = path.read_text(encoding="utf-8").replace("\n", "\r\n")
    text = text.replace("'''\r\nВаш Telegram id: {id}'''", "'''\r\nId: {id}'''")
    path.write_bytes(b"\xef\xbb\xbf" + text.encode("utf-8"))
    assert load_overrides(path) == {"your_id": "Id: {id}"}
    assert ensure_file(path) == []
