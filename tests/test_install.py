"""Установка: .env, мастер `youtubum setup`, `youtubum doctor`, загрузка папки промптов."""

from __future__ import annotations

import subprocess

import pytest
from typer.testing import CliRunner

from youtubum.cli import app
from youtubum.core import doctor
from youtubum.core.config import Settings, get_settings
from youtubum.core.envfile import ensure_env_file, env_files, read_env, update_env
from youtubum.core.prompt_bundle import import_bundle, read_bundle
from youtubum.core.prompts import PromptError, PromptRegistry

TOKEN = "1234567890:AAH" + "x" * 32
KEYS = {
    "TELEGRAM_BOT_TOKEN": TOKEN,
    "TELEGRAM_ALLOWED_USERS": "111,222",
    "ANTHROPIC_API_KEY": "sk-ant-test",
}


@pytest.fixture
def env(tmp_path, monkeypatch):
    """Отдельные .env и папка данных; ключи из окружения теста не мешают."""
    path = tmp_path / "cfg" / ".env"
    monkeypatch.setenv("YOUTUBUM_ENV_FILE", str(path))
    monkeypatch.setenv("YOUTUBUM_HOME", str(tmp_path / "home"))
    for key in (*KEYS, "GEMINI_API_KEY", "PEXELS_API_KEY", "PIXABAY_API_KEY", "YOUTUBE_API_KEY"):
        monkeypatch.delenv(key, raising=False)
    get_settings.cache_clear()
    yield path
    get_settings.cache_clear()


# --- .env -------------------------------------------------------------------------


def test_update_env_keeps_comments_and_uncomments(tmp_path):
    path = tmp_path / ".env"
    path.write_text(
        "# заголовок\nANTHROPIC_API_KEY=\n# YOUTUBUM_LLM_EFFORT=high\nOTHER=1\n", encoding="utf-8"
    )
    update_env(
        path,
        {"ANTHROPIC_API_KEY": "sk-ant-1", "YOUTUBUM_LLM_EFFORT": "max", "NEW_KEY": "a b"},
    )
    text = path.read_text(encoding="utf-8")
    assert text.splitlines()[:4] == [
        "# заголовок",
        "ANTHROPIC_API_KEY=sk-ant-1",
        "YOUTUBUM_LLM_EFFORT=max",
        "OTHER=1",
    ]
    assert 'NEW_KEY="a b"' in text
    assert read_env(path) == {
        "ANTHROPIC_API_KEY": "sk-ant-1",
        "YOUTUBUM_LLM_EFFORT": "max",
        "OTHER": "1",
        "NEW_KEY": "a b",
    }


def test_ensure_env_file_copies_example(tmp_path):
    (tmp_path / ".env.example").write_text("# пример\nANTHROPIC_API_KEY=\n", encoding="utf-8")
    assert ensure_env_file(tmp_path / ".env") is True
    assert (tmp_path / ".env").read_text(encoding="utf-8").startswith("# пример")
    assert ensure_env_file(tmp_path / ".env") is False


def test_env_files_include_repo_and_cwd(tmp_path, monkeypatch):
    monkeypatch.delenv("YOUTUBUM_ENV_FILE", raising=False)
    monkeypatch.chdir(tmp_path)
    files = env_files()
    assert files[-1] == tmp_path / ".env"  # текущая папка — с наивысшим приоритетом
    assert any(p.parent.joinpath("pyproject.toml").is_file() for p in files[:-1])


def test_empty_home_means_default(monkeypatch):
    s = Settings(YOUTUBUM_HOME="")
    assert s.home.name == ".youtubum"


# --- setup ------------------------------------------------------------------------


def test_setup_writes_keys_and_creates_dirs(env, tmp_path):
    answers = "\n".join(
        [
            TOKEN,
            "",  # ограничение в BotFather — нет (по умолчанию)
            "111, 222",
            "",
            "",
            "",
            "",  # инструменты — все включены
            "sk-ant-abc",
            "",  # Gemini — пропустить
            "pexels-key",
            "",
            "",
        ]
    )
    res = CliRunner().invoke(app, ["setup"], input=answers + "\n")
    assert res.exit_code == 0, res.output
    values = read_env(env)
    assert values["TELEGRAM_BOT_TOKEN"] == TOKEN
    assert values["TELEGRAM_ALLOWED_USERS"] == "111, 222"
    assert values["ANTHROPIC_API_KEY"] == "sk-ant-abc"
    assert values["PEXELS_API_KEY"] == "pexels-key"
    assert "GEMINI_API_KEY" not in values or not values["GEMINI_API_KEY"]
    assert TOKEN not in res.output  # секреты не печатаются целиком
    assert (tmp_path / "home" / "music").is_dir()
    assert (tmp_path / "home" / "prompts").is_dir()


def test_setup_only_missing_and_bad_value_retry(env):
    env.parent.mkdir(parents=True)
    env.write_text(f"TELEGRAM_BOT_TOKEN={TOKEN}\nANTHROPIC_API_KEY=sk-ant-old\n", encoding="utf-8")
    # спрашивает только пустые: allowed users (сначала с ошибкой → «нет» → заново), потом Gemini…
    answers = "\n".join(["н", "@friend", "n", "333", "", "", "", "", "", "", "", ""]) + "\n"
    res = CliRunner().invoke(app, ["setup", "--only-missing"], input=answers)
    assert res.exit_code == 0, res.output
    assert "Токен Telegram-бота" not in res.output
    assert "числовой id" in res.output
    values = read_env(env)
    assert values["TELEGRAM_ALLOWED_USERS"] == "333"
    assert values["ANTHROPIC_API_KEY"] == "sk-ant-old"
    assert values["TELEGRAM_BOTFATHER_ACCESS"] == "false"


def test_setup_botfather_access_makes_list_optional(env):
    env.parent.mkdir(parents=True)
    env.write_text(f"TELEGRAM_BOT_TOKEN={TOKEN}\nANTHROPIC_API_KEY=sk-ant-old\n", encoding="utf-8")
    # «да» на вопрос про BotFather → список id можно пропустить (Enter), остальное — тоже
    answers = "д\n" + "\n" * 20
    res = CliRunner().invoke(app, ["setup", "--only-missing"], input=answers)
    assert res.exit_code == 0, res.output
    assert "Restrict bot usage" in res.output
    values = read_env(env)
    assert values["TELEGRAM_BOTFATHER_ACCESS"] == "true"
    assert not values.get("TELEGRAM_ALLOWED_USERS")
    get_settings.cache_clear()
    access = doctor.check_access(get_settings())
    assert access.status == "ok" and "любому" in access.detail

    # повторный --only-missing больше не спрашивает про доступ
    res = CliRunner().invoke(app, ["setup", "--only-missing"], input="\n" * 20)
    assert res.exit_code == 0, res.output
    assert "Restrict bot usage" not in res.output


def test_check_access_modes(tmp_path):
    def make(**kw):
        return Settings(YOUTUBUM_HOME=str(tmp_path), _env_file=None, **kw)

    none = doctor.check_access(make())
    assert none.status == "fail" and "BotFather" in none.hint
    both = doctor.check_access(make(TELEGRAM_ALLOWED_USERS="1", TELEGRAM_BOTFATHER_ACCESS="true"))
    assert both.status == "ok" and "BotFather" in both.detail
    assert doctor.check_access(make(TELEGRAM_ALLOWED_USERS="1,2")).detail.startswith("2 чел.")


def test_setup_no_input(env):
    res = CliRunner().invoke(app, ["setup", "--no-input"])
    assert res.exit_code == 0, res.output
    assert env.is_file()


# --- doctor -----------------------------------------------------------------------


def test_check_python():
    assert doctor.check_python((3, 12, 1)).status == "ok"
    assert doctor.check_python((3, 11, 9)).status == "fail"


def _fake_run(encoders: str):
    def run(cmd, **_kw):
        out = "ffmpeg version 7.1 Copyright" if "-version" in cmd else encoders
        return subprocess.CompletedProcess(cmd, 0, stdout=out, stderr="")

    return run


def test_check_ffmpeg():
    full = " V....D libx264  H.264\n A....D aac   AAC\n"
    which = lambda tool: f"/usr/bin/{tool}"  # noqa: E731
    ok = doctor.check_ffmpeg(which, _fake_run(full))
    assert ok.status == "ok" and ok.detail == "7.1"
    no_x264 = doctor.check_ffmpeg(which, _fake_run(" A....D aac   AAC\n"))
    assert no_x264.status == "fail" and "libx264" in no_x264.detail
    missing = doctor.check_ffmpeg(lambda t: None if t == "ffprobe" else "/x", _fake_run(full))
    assert missing.status == "fail" and "ffprobe" in missing.detail


def test_check_keys(tmp_path):
    bare = Settings(YOUTUBUM_HOME=str(tmp_path), _env_file=None)
    by_title = {c.title: c.status for c in doctor.check_keys(bare)}
    assert by_title["Токен Telegram-бота"] == "fail"
    assert by_title["Кому можно пользоваться ботом"] == "fail"
    assert by_title["Claude (сценарий)"] == "fail"
    assert by_title["Gemini (озвучка)"] == "warn"
    assert by_title["Раскадровка (подбор кадров)"] == "fail"
    assert by_title["Стоки (кадры)"] == "warn"

    full = Settings(
        YOUTUBUM_HOME=str(tmp_path),
        _env_file=None,
        **KEYS,
        GEMINI_API_KEY="g",
        PEXELS_API_KEY="p",
        YOUTUBE_API_KEY="y",
    )
    checks = doctor.check_keys(full)
    assert all(c.status == "ok" for c in checks), checks

    typo = Settings(
        YOUTUBUM_HOME=str(tmp_path),
        _env_file=None,
        TELEGRAM_BOT_TOKEN="123:abc",
        TELEGRAM_ALLOWED_USERS="@me",
        ANTHROPIC_API_KEY="abc",
    )
    by_title = {c.title: c.status for c in doctor.check_keys(typo)}
    assert by_title["Токен Telegram-бота"] == "warn"
    assert by_title["Кому можно пользоваться ботом"] == "fail"
    assert by_title["Claude (сценарий)"] == "warn"


def test_check_keys_without_claude_when_script_off(tmp_path):
    """Нет денег на Claude: сценарий выключен, раскадровку делает Gemini — ошибок нет."""
    s = Settings(
        YOUTUBUM_HOME=str(tmp_path),
        _env_file=None,
        TELEGRAM_BOT_TOKEN=TOKEN,
        TELEGRAM_ALLOWED_USERS="111",
        GEMINI_API_KEY="g",
        YOUTUBUM_TOOL_SCRIPT="off",
    )
    checks = doctor.check_keys(s)
    assert not doctor.has_failures(checks), checks
    by_title = {c.title: c for c in checks}
    assert "Claude" not in by_title and "Claude (сценарий)" not in by_title
    assert by_title["Раскадровка (подбор кадров)"].detail.startswith("Gemini")
    assert "выключены: Сценарий (Claude)" in by_title["Инструменты"].detail

    # всё выключено, ключей нет вообще — тоже можно работать (только монтаж)
    off = Settings(
        YOUTUBUM_HOME=str(tmp_path),
        _env_file=None,
        TELEGRAM_BOT_TOKEN=TOKEN,
        TELEGRAM_ALLOWED_USERS="111",
        YOUTUBUM_TOOL_NICHE="off",
        YOUTUBUM_TOOL_SCRIPT="off",
        YOUTUBUM_TOOL_VOICE="off",
        YOUTUBUM_TOOL_MEDIA="off",
    )
    checks = doctor.check_keys(off)
    assert all(c.status == "ok" for c in checks), checks


def test_tools_command_writes_env(env):
    res = CliRunner().invoke(app, ["tools", "off", "script", "озвучка"])
    assert res.exit_code == 0, res.output
    values = read_env(env)
    assert values["YOUTUBUM_TOOL_SCRIPT"] == "off"
    assert values["YOUTUBUM_TOOL_VOICE"] == "off"
    assert "Сценарий (Claude) — выключен" in res.output
    s = get_settings()
    assert not s.tool_script and not s.tool_voice and s.tool_media and s.tool_niche

    res = CliRunner().invoke(app, ["tools", "on", "script"])
    assert res.exit_code == 0 and read_env(env)["YOUTUBUM_TOOL_SCRIPT"] == "on"
    bad = CliRunner().invoke(app, ["tools", "off", "montage"])
    assert bad.exit_code == 1 and "монтаж не выключается" in bad.output


def test_setup_asks_tools_and_skips_their_keys(env):
    env.parent.mkdir(parents=True)
    env.write_text(f"TELEGRAM_BOT_TOKEN={TOKEN}\nTELEGRAM_ALLOWED_USERS=111\n", encoding="utf-8")
    # инструменты: ниши — нет, сценарий — нет, озвучка — да, кадры — да;
    # ключ Claude теперь не обязателен (пропуск), Gemini, Pexels, Pixabay; YouTube не спросит
    answers = ["н", "нет", "", "д", "", "gemini-key", "", ""]
    res = CliRunner().invoke(app, ["setup", "--only-missing"], input="\n".join(answers) + "\n")
    assert res.exit_code == 0, res.output
    values = read_env(env)
    assert values["YOUTUBUM_TOOL_NICHE"] == "off"
    assert values["YOUTUBUM_TOOL_SCRIPT"] == "off"
    assert values["YOUTUBUM_TOOL_VOICE"] == "on"
    assert values["GEMINI_API_KEY"] == "gemini-key"
    assert "YOUTUBE_API_KEY (Enter" not in res.output
    assert "Ключ Claude (сценарий; раскадровка и идеи тем, если нет Gemini) — можно пропустить" in (
        res.output
    )
    # второй раз инструменты уже выбраны: --only-missing их не спрашивает
    again = CliRunner().invoke(app, ["setup", "--only-missing"], input="\n" * 5)
    assert again.exit_code == 0, again.output
    assert "Какие инструменты включить?" not in again.output


def test_check_home(tmp_path):
    s = Settings(YOUTUBUM_HOME=str(tmp_path / "home"), _env_file=None)
    assert doctor.check_home(s)[0].status == "warn"  # ещё не создана
    (tmp_path / "home" / "music").mkdir(parents=True)
    (tmp_path / "home" / "music" / "track.mp3").write_bytes(b"x")
    by_title = {c.title: c for c in doctor.check_home(s)}
    assert by_title["Папка данных"].status == "ok"
    assert by_title["Фоновая музыка"].status == "ok"
    assert by_title["Промпты"].status == "warn"


def test_doctor_cli_exit_codes(env, monkeypatch):
    monkeypatch.setattr(doctor, "check_ffmpeg", lambda: doctor.Check("ok", "FFmpeg", "7.1"))
    r = CliRunner()
    res = r.invoke(app, ["doctor"])
    assert res.exit_code == 1
    assert "[ XX ] Токен Telegram-бота" in res.output

    env.parent.mkdir(parents=True, exist_ok=True)
    update_env(env, KEYS)
    get_settings.cache_clear()
    assert r.invoke(app, ["setup", "--no-input"]).exit_code == 0
    res = r.invoke(app, ["doctor"])
    assert res.exit_code == 0, res.output
    assert "Можно работать" in res.output


# --- промпты папкой -------------------------------------------------------------


PLAN = "Сделай план. Тема (название ролика): «»\n"


def test_import_bundle_by_names(tmp_path):
    folder = tmp_path / "prompts"
    folder.mkdir()
    (folder / "chapter-main.md").write_text("Пиши главу.", encoding="utf-8")
    (folder / "plan-20.md").write_text(PLAN, encoding="utf-8")
    (folder / "plan-45.txt").write_text(PLAN, encoding="utf-8")
    (folder / "notes.md").write_text("не промпт", encoding="utf-8")
    reg = PromptRegistry(tmp_path / "reg")
    report = import_bundle(reg, folder)
    assert len(report) == 3
    reg = PromptRegistry(tmp_path / "reg")
    assert {p.id: p.target_minutes for p in reg.plans} == {"plan-20": 20, "plan-45": 45}
    assert all(p.chapter_prompt == "chapter-main" for p in reg.plans)
    # повторный импорт обновляет, а не падает
    assert len(import_bundle(reg, folder)) == 3


def test_import_bundle_manifest(tmp_path):
    folder = tmp_path / "p"
    folder.mkdir()
    (folder / "a.md").write_text("Глава А", encoding="utf-8")
    (folder / "b.md").write_text("Глава Б", encoding="utf-8")
    (folder / "long.md").write_text(PLAN, encoding="utf-8")
    (folder / "prompts.toml").write_text(
        '[[chapter]]\nid = "ch-a"\nfile = "a.md"\ntitle = "А"\n'
        '[[chapter]]\nid = "ch-b"\nfile = "b.md"\n'
        '[[plan]]\nid = "plan-long"\nfile = "long.md"\nchapter = "ch-b"\nminutes = 60\n'
        'title = "Длинный"\n',
        encoding="utf-8",
    )
    reg = PromptRegistry(tmp_path / "reg")
    import_bundle(reg, folder)
    plan = reg.get_plan("plan-long")
    assert plan.chapter_prompt == "ch-b" and plan.target_minutes == 60 and plan.title == "Длинный"


def test_import_bundle_errors(tmp_path):
    with pytest.raises(PromptError):
        read_bundle(tmp_path / "missing")
    folder = tmp_path / "two"
    folder.mkdir()
    for name in ("chapter-a.md", "chapter-b.md", "plan-20.md"):
        (folder / name).write_text(PLAN, encoding="utf-8")
    with pytest.raises(PromptError, match="prompts.toml"):
        read_bundle(folder)


def test_prompts_import_cli(env, tmp_path):
    folder = tmp_path / "bundle"
    folder.mkdir()
    (folder / "chapter-main.md").write_text("Пиши главу.", encoding="utf-8")
    (folder / "plan-30.md").write_text(PLAN, encoding="utf-8")
    res = CliRunner().invoke(app, ["prompts", "import", str(folder)])
    assert res.exit_code == 0, res.output
    assert "Загружено промптов: 2" in res.output


def test_texts_command(env, tmp_path):
    res = CliRunner().invoke(app, ["texts", "--no-open"])
    assert res.exit_code == 0, res.output
    path = tmp_path / "home" / "bot_texts.toml"
    assert path.is_file() and str(path) in res.output.replace("\n", "")
    path.write_text("help = '''\nсломано", encoding="utf-8")
    bad = CliRunner().invoke(app, ["texts", "--no-open"])
    assert bad.exit_code == 1 and "ошибка" in bad.output
    get_settings.cache_clear()
    titles = {c.title: c for c in doctor.run_checks(get_settings())}
    assert titles["Тексты бота"].status == "warn"
