from pathlib import Path

import pytest
from typer.testing import CliRunner

from youtubum.cli import app
from youtubum.core.config import get_settings
from youtubum.core.project import Stage, VideoProject
from youtubum.script_generator.importer import import_script, split_script
from youtubum.script_generator.script import ScriptError

WORDS = " ".join(["слово"] * 20)


def test_split_by_word_headings():
    text = (
        f"Тайна перевала\n\nКороткая подводка.\n\nЧасть 1. Начало\n\n{WORDS}.\n\n"
        f"**Глава 2: Поход**\n\n{WORDS}.\n\nЧасть 2 экспедиции погибла.\n\nPart III\n\n{WORDS}."
    )
    parts = split_script(text)
    assert [p.title for p in parts] == ["Начало", "Поход", "Part III"]
    assert "экспедиции погибла" in parts[1].text  # предложение, а не заголовок
    assert parts[0].words == 20


def test_split_markdown_drops_title_and_keeps_intro():
    text = (
        f"# Название ролика\n\n{WORDS} вступление.\n\n## Первая\n\n**Жирный** {WORDS}\n\n"
        f"### Подзаголовок\n\nещё\n\n## Вторая\n\n{WORDS}\n"
    )
    parts = split_script(text)
    assert [p.title for p in parts] == ["Вступление", "Первая", "Вторая"]
    assert "**" not in parts[1].text and "Подзаголовок" not in parts[1].text
    assert "ещё" in parts[1].text


def test_split_without_headings_and_empty():
    parts = split_script("# Один заголовок\n\nПросто текст.\n\nВторой абзац.", "Космос")
    assert len(parts) == 1 and parts[0].title == "Космос"
    assert parts[0].text == "Просто текст.\n\nВторой абзац."
    assert split_script("  \n# \n") == []


def test_import_script_resets_dependent_stages(scripted):
    p = scripted
    old_audio = p.path("audio/ch01.wav")
    old_audio.write_bytes(b"x")
    p.manifest.chapters[0].audio_file = "audio/ch01.wav"
    p.path("media/scenes.json").write_text("{}")
    p.set_stage(Stage.MEDIA, "done")
    p.save()
    with pytest.raises(ScriptError, match="--force"):
        import_script(p, "текст")
    chapters = import_script(p, f"Часть 1\n\n{WORDS}\n\nЧасть 2\n\n{WORDS}", force=True)
    assert [c.script_file for c in chapters] == ["script/ch01.md", "script/ch02.md"]
    assert not p.path("script/ch03.md").exists()
    assert not old_audio.exists() and not p.path("media/scenes.json").exists()
    m = VideoProject.load(p.root).manifest
    assert m.notes["script_source"] == "imported"
    assert m.stages[Stage.SCRIPT].status == "done" and m.stages[Stage.PLAN].status == "done"
    assert m.stages[Stage.MEDIA].status == "pending" and m.stages[Stage.VOICE].status == "pending"
    assert m.chapters[1].target_words == 20 and m.chapters[1].audio_file is None
    assert "загружен готовым" in p.path("script/plan.md").read_text(encoding="utf-8")


def test_cli_import_and_topic(tmp_path, monkeypatch):
    monkeypatch.setenv("YOUTUBUM_HOME", str(tmp_path / "home"))
    get_settings.cache_clear()
    r = CliRunner()
    res = r.invoke(app, ["project", "new", "Космос"])
    root = Path(res.output.strip())
    m = VideoProject.load(root).manifest
    assert m.stages[Stage.NICHE].status == "skipped" and m.notes["topic_source"] == "user"

    res = r.invoke(app, ["project", "topic", root.name, "Чёрные дыры"])
    assert res.exit_code == 0, res.output
    assert VideoProject.load(root).manifest.topic == "Чёрные дыры"

    script = tmp_path / "сценарий.md"
    script.write_text(f"## Раз\n\n{WORDS}\n\n## Два\n\n{WORDS}\n", encoding="utf-8")
    res = r.invoke(app, ["script", "import", root.name, str(script)])
    assert res.exit_code == 0, res.output
    assert "частей: 2, слов: 40" in res.output
    assert r.invoke(app, ["script", "import", root.name, str(script)]).exit_code == 1
    res = r.invoke(app, ["script", "import", root.name, "-", "--force"], input=f"{WORDS}\n")
    assert res.exit_code == 0, res.output
    assert len(VideoProject.load(root).manifest.chapters) == 1
    bad = tmp_path / "x.pdf"
    bad.write_text("x")
    assert r.invoke(app, ["script", "import", root.name, str(bad), "--force"]).exit_code == 1
    get_settings.cache_clear()
