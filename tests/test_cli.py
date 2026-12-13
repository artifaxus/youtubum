from typer.testing import CliRunner

from youtubum.cli import app
from youtubum.core.config import get_settings
from youtubum.core.project import VideoProject


def test_cli_flow(tmp_path, monkeypatch):
    monkeypatch.setenv("YOUTUBUM_HOME", str(tmp_path / "home"))
    get_settings.cache_clear()
    plan = tmp_path / "plan.md"
    plan.write_text("Тема (название ролика): «»\n", encoding="utf-8")
    chapter = tmp_path / "chapter.md"
    chapter.write_text("Пиши главу.\n", encoding="utf-8")
    r = CliRunner()

    assert r.invoke(app, ["prompts", "add-chapter", "chapter-main", str(chapter)]).exit_code == 0
    res = r.invoke(
        app,
        [
            "prompts",
            "add-plan",
            "plan-20",
            str(plan),
            "--chapter",
            "chapter-main",
            "--minutes",
            "20",
        ],
    )
    assert res.exit_code == 0, res.output
    assert "plan-20" in r.invoke(app, ["prompts", "list"]).output

    res = r.invoke(app, ["project", "new", "Космос", "--plan", "plan-20"])
    assert res.exit_code == 0, res.output
    m = VideoProject.load(__import__("pathlib").Path(res.output.strip())).manifest
    assert m.chapter_prompt_id == "chapter-main" and m.target_minutes == 20
    assert m.llm_model == "claude-sonnet-5-5" and m.tts_voice == "Iapetus"

    assert r.invoke(app, ["project", "new", "X", "--plan", "nope"]).exit_code == 1
    get_settings.cache_clear()
