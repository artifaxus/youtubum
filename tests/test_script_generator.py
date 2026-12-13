import pytest
from conftest import PLAN_TEXT, FakeWriter
from typer.testing import CliRunner

from youtubum.cli import app
from youtubum.core.config import get_settings
from youtubum.core.project import Stage, VideoProject
from youtubum.core.prompts import PromptRegistry
from youtubum.script_generator import cli as script_cli
from youtubum.script_generator.script import (
    ScriptError,
    clean_for_voice,
    generate_plan,
    write_chapters,
)


def test_plan_and_chapters(setup):
    project, reg = setup
    writer = FakeWriter()
    chapters = generate_plan(project, reg, writer, words_per_minute=130)

    assert "«Космос»" in writer.prompts[0]
    assert [c.title for c in chapters] == ["Крючок", "Ядро", "Финал"]
    assert [c.target_words for c in chapters] == [195, 900, 325]
    m = VideoProject.load(project.root).manifest
    assert m.chapter_prompt_id == "chapter-main" and m.plan_file == "script/plan.md"
    assert m.stages[Stage.PLAN].status == "done"
    assert (project.root / "script/plan.json").is_file()

    written = write_chapters(project, reg, writer)
    assert [c.index for c in written] == [1, 2, 3]
    ch1 = (project.root / "script/ch01.md").read_text(encoding="utf-8")
    assert "##" not in ch1 and "**" not in ch1 and "главы номер" in ch1
    # Во второй части промпт главы получает план, описание части и текст первой части
    second = writer.prompts[2]
    assert second.startswith("Пиши одну часть.")
    assert "часть №2: «Ядро»" in second and "главное" in second and "900 слов" in second
    assert ch1.strip() in second and PLAN_TEXT.splitlines()[0] in second
    assert project.manifest.stages[Stage.SCRIPT].status == "done"

    # Повторный запуск ничего не переписывает, --only переписывает выбранную
    assert write_chapters(project, reg, writer) == []
    project.manifest.chapters[1].audio_file = "audio/ch02.wav"
    assert [c.index for c in write_chapters(project, reg, writer, only=[2])] == [2]
    assert project.manifest.chapters[1].audio_file is None
    with pytest.raises(ScriptError):
        write_chapters(project, reg, writer, only=[7])


def test_chapters_need_plan(setup):
    project, reg = setup
    with pytest.raises(ScriptError):
        write_chapters(project, reg, FakeWriter())


def test_reparse_after_manual_edit(setup):
    project, reg = setup
    writer = FakeWriter()
    generate_plan(project, reg, writer, words_per_minute=130)
    calls = len(writer.prompts)
    generate_plan(project, reg, writer, words_per_minute=130, reparse=True)
    assert len(writer.prompts) == calls  # план не генерировался заново


def test_clean_for_voice():
    text = "# Часть 1\n\nЭто **важно** и *очень*.\n\n---\n\nДальше 2*3."
    assert clean_for_voice(text) == "Это важно и очень.\n\nДальше 2*3."


def test_cli_script_plan(tmp_path, monkeypatch):
    monkeypatch.setenv("YOUTUBUM_HOME", str(tmp_path / "home"))
    get_settings.cache_clear()
    settings = get_settings()
    reg = PromptRegistry(settings.prompts_dir)
    reg.add_chapter("chapter-main", "Глава", "Пиши.")
    reg.add_plan("plan-20", "20", "ПЛАН {{topic}}", "chapter-main", 20)
    project = VideoProject.create(settings.projects_dir, "Космос")
    writer = FakeWriter()
    monkeypatch.setattr(script_cli, "make_writer", lambda *a, **k: writer)

    r = CliRunner()
    res = r.invoke(app, ["script", "plan", project.root.name])
    assert res.exit_code == 1 and "--plan" in res.output
    res = r.invoke(app, ["script", "plan", project.root.name, "--plan", "plan-20"])
    assert res.exit_code == 0, res.output
    assert "[core] Ядро" in res.output
    res = r.invoke(app, ["script", "chapters", str(project.root)])
    assert res.exit_code == 0, res.output
    assert (project.root / "script/ch03.md").is_file()
    get_settings.cache_clear()
