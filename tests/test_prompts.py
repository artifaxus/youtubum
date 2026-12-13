import pytest

from youtubum.core.prompts import (
    MAX_CHAPTER_PROMPTS,
    MAX_PLAN_PROMPTS,
    PromptError,
    PromptRegistry,
    normalize_plan_text,
)

PLAN = "Длительность 20 минут.\n\nТема (название ролика): «»\n\nРаздели тему на части."
CHAPTER = "Напиши одну часть сценария. Без списков."


@pytest.fixture
def reg(tmp_path):
    r = PromptRegistry(tmp_path / "prompts")
    r.add_chapter("chapter-main", "Основной", CHAPTER)
    return r


def test_normalize_topic_placeholder():
    assert "«{{topic}}»" in normalize_plan_text(PLAN)


def test_add_plan_links_and_persists(reg, tmp_path):
    reg.add_plan("plan-20", "20 минут", PLAN, "chapter-main", 20)
    again = PromptRegistry(tmp_path / "prompts")
    assert again.chapter_for_plan("plan-20").id == "chapter-main"
    assert again.get_plan("plan-20").target_minutes == 20
    assert "«Космос»" in again.render_plan("plan-20", "Космос")


def test_plan_requires_existing_chapter(reg):
    with pytest.raises(PromptError):
        reg.add_plan("plan-20", "x", PLAN, "nope")


def test_plan_requires_topic_slot(reg):
    with pytest.raises(PromptError):
        reg.add_plan("plan-x", "x", "Без темы", "chapter-main")


def test_limits(reg):
    for i in range(2, MAX_CHAPTER_PROMPTS + 1):
        reg.add_chapter(f"c{i}", "c", CHAPTER)
    with pytest.raises(PromptError):
        reg.add_chapter("c-extra", "c", CHAPTER)
    for i in range(MAX_PLAN_PROMPTS):
        reg.add_plan(f"p{i}", "p", PLAN, "chapter-main")
    with pytest.raises(PromptError):
        reg.add_plan("p-extra", "p", PLAN, "chapter-main")
    # замена существующего не упирается в лимит
    reg.add_plan("p0", "p", PLAN, "c2", replace=True)
    assert reg.get_plan("p0").chapter_prompt == "c2"


def test_duplicate_needs_replace(reg):
    with pytest.raises(PromptError):
        reg.add_chapter("chapter-main", "dup", CHAPTER)


def test_link_and_remove_protection(reg):
    reg.add_chapter("chapter-alt", "Альт", CHAPTER)
    reg.add_plan("plan-20", "20", PLAN, "chapter-main")
    with pytest.raises(PromptError):
        reg.remove("chapter", "chapter-main")
    reg.link("plan-20", "chapter-alt")
    reg.remove("chapter", "chapter-main")
    assert [c.id for c in reg.chapters] == ["chapter-alt"]
    reg.remove("plan", "plan-20")
    assert reg.plans == []


def test_bad_id(reg):
    with pytest.raises(PromptError):
        reg.add_chapter("Bad ID", "x", CHAPTER)


def test_render_chapter_appends_context(reg):
    out = reg.render_chapter(
        "chapter-main",
        topic="Космос",
        plan="1. Крючок\n2. Мифы",
        chapter_index=2,
        chapter_title="Мифы",
        target_words=400,
    )
    assert out.startswith(CHAPTER)
    assert "часть №2: «Мифы»" in out
    assert "400 слов" in out
    assert "первая часть" in out


def test_render_chapter_with_placeholders(reg):
    reg.add_chapter("chapter-tpl", "tpl", "Тема {{topic}}, часть {{chapter_index}}.")
    out = reg.render_chapter(
        "chapter-tpl", topic="Космос", plan="", chapter_index=3, chapter_title="X"
    )
    assert out == "Тема Космос, часть 3.\n"


def test_unknown_placeholder_rejected(reg):
    with pytest.raises(PromptError):
        reg.add_chapter("chapter-bad", "x", "{{oops}}")
