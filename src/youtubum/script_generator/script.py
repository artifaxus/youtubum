"""План и главы сценария.

Этап plan:   промпт плана + тема → Claude → script/plan.md,
             затем разбор плана в части → script/plan.json и manifest.chapters.
Этап script: для каждой части промпт главы (связанный с промптом плана) +
             тема, план, описание части, тексты прошлых частей → script/chNN.md.

Обе функции можно перезапускать: уже написанные главы пропускаются,
если не попросить переписать.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable

from youtubum.core.project import Chapter, Stage, VideoProject
from youtubum.core.prompts import PromptRegistry

from .llm import PlanStructure, Writer

Progress = Callable[[str], None]

PLAN_FILE = "script/plan.md"
PLAN_JSON = "script/plan.json"


class ScriptError(Exception):
    pass


def _noop(_: str) -> None:
    pass


def chapter_file(index: int) -> str:
    return f"script/ch{index:02d}.md"


def _write(project: VideoProject, rel: str, text: str) -> None:
    path = project.path(rel)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text.strip() + "\n", encoding="utf-8")


# --- план --------------------------------------------------------------------


def resolve_prompts(
    project: VideoProject, registry: PromptRegistry, plan_prompt_id: str | None = None
) -> None:
    """Выбрать промпт плана (из аргумента или манифеста) и связанный с ним промпт главы."""
    m = project.manifest
    plan_id = plan_prompt_id or m.plan_prompt_id
    if not plan_id:
        raise ScriptError("Не выбран промпт плана: укажите --plan (см. `youtubum prompts list`)")
    plan = registry.get_plan(plan_id)
    if plan_prompt_id or not m.chapter_prompt_id:
        m.chapter_prompt_id = plan.chapter_prompt
    m.plan_prompt_id = plan.id
    if plan.target_minutes and not m.target_minutes:
        m.target_minutes = plan.target_minutes
    registry.get_chapter(m.chapter_prompt_id)  # промпт главы должен существовать
    project.save()


def apply_structure(
    project: VideoProject, structure: PlanStructure, words_per_minute: int
) -> list[Chapter]:
    """Записать части плана в манифест. Старые главы (тексты, озвучка, медиа) сбрасываются."""
    chapters = [
        Chapter(
            index=i,
            title=part.title.strip(),
            weight=part.weight,
            target_minutes=part.minutes,
            target_words=part.words or max(50, round(part.minutes * words_per_minute)),
            brief=part.brief.strip(),
        )
        for i, part in enumerate(structure.parts, start=1)
    ]
    _write(project, PLAN_JSON, structure.model_dump_json(indent=2))
    project.manifest.chapters = chapters
    project.manifest.notes["plan_arc"] = structure.arc.strip()
    for stage in (Stage.SCRIPT, Stage.VOICE, Stage.MEDIA, Stage.MONTAGE):
        project.manifest.stages[stage].status = "pending"
    return chapters


def generate_plan(
    project: VideoProject,
    registry: PromptRegistry,
    writer: Writer,
    *,
    words_per_minute: int,
    plan_prompt_id: str | None = None,
    reparse: bool = False,
    on_progress: Progress = _noop,
) -> list[Chapter]:
    """Сгенерировать план или (reparse=True) заново разобрать уже лежащий plan.md,
    например после ручной правки."""
    project.set_stage(Stage.PLAN, "running")
    try:
        if reparse:
            plan_path = project.path(PLAN_FILE)
            if not plan_path.is_file():
                raise ScriptError(f"Нет {PLAN_FILE}: сначала сгенерируйте план")
            plan_text = plan_path.read_text(encoding="utf-8")
        else:
            resolve_prompts(project, registry, plan_prompt_id)
            m = project.manifest
            on_progress(f"Пишу план по промпту {m.plan_prompt_id}…")
            plan_text = writer.write(registry.render_plan(m.plan_prompt_id, m.topic))
            _write(project, PLAN_FILE, plan_text)
            project.manifest.plan_file = PLAN_FILE
        on_progress("Разбираю план на части…")
        chapters = apply_structure(project, writer.extract_plan(plan_text), words_per_minute)
    except Exception as exc:
        project.set_stage(Stage.PLAN, "failed", str(exc))
        raise
    project.set_stage(Stage.PLAN, "done")
    total = sum(c.target_minutes or 0 for c in chapters)
    on_progress(f"План готов: {len(chapters)} частей, ≈{total:g} мин")
    return chapters


# --- главы -------------------------------------------------------------------

_MD_HEADING = re.compile(r"^\s{0,3}#{1,6}\s.*$", re.MULTILINE)
_MD_EMPHASIS = re.compile(r"(\*\*|__|\*)(?=\S)(.+?)(?<=\S)\1")
_MD_RULE = re.compile(r"^\s*([-*_])\s*(\1\s*){2,}$", re.MULTILINE)


def clean_for_voice(text: str) -> str:
    """Убрать разметку, которую диктор прочитал бы вслух: заголовки, звёздочки, линии."""
    text = _MD_HEADING.sub("", text)
    text = _MD_RULE.sub("", text)
    text = _MD_EMPHASIS.sub(r"\2", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _previous_text(project: VideoProject, upto: int) -> str:
    parts = []
    for ch in project.manifest.chapters:
        if ch.index >= upto:
            break
        if ch.script_file and project.path(ch.script_file).is_file():
            body = project.path(ch.script_file).read_text(encoding="utf-8").strip()
            parts.append(f"Часть {ch.index}. «{ch.title}»\n\n{body}")
    return "\n\n".join(parts)


def _plan_text(project: VideoProject) -> str:
    rel = project.manifest.plan_file or PLAN_FILE
    path = project.path(rel)
    if not path.is_file():
        raise ScriptError("Нет плана: сначала выполните `youtubum script plan`")
    return path.read_text(encoding="utf-8").strip()


def write_chapters(
    project: VideoProject,
    registry: PromptRegistry,
    writer: Writer,
    *,
    only: Iterable[int] | None = None,
    force: bool = False,
    on_progress: Progress = _noop,
) -> list[Chapter]:
    """Написать главы по связанному промпту главы. Возвращает написанные сейчас главы."""
    m = project.manifest
    if not m.chapters:
        raise ScriptError("В манифесте нет частей: сначала выполните `youtubum script plan`")
    if not m.chapter_prompt_id:
        resolve_prompts(project, registry)
    wanted = set(only) if only else None
    if wanted and (missing := wanted - {c.index for c in m.chapters}):
        raise ScriptError(f"Нет частей с номерами {sorted(missing)}")
    plan = _plan_text(project)

    project.set_stage(Stage.SCRIPT, "running")
    written: list[Chapter] = []
    try:
        for ch in m.chapters:
            if wanted is not None and ch.index not in wanted:
                continue
            exists = ch.script_file and project.path(ch.script_file).is_file()
            if exists and not force and wanted is None:
                continue
            on_progress(f"Пишу часть {ch.index}/{len(m.chapters)}: {ch.title}…")
            prompt = registry.render_chapter(
                m.chapter_prompt_id,
                topic=m.topic,
                plan=plan,
                chapter_index=ch.index,
                chapter_title=ch.title,
                chapter_brief=ch.brief or "",
                target_words=ch.target_words,
                previous_chapters=_previous_text(project, ch.index),
            )
            text = clean_for_voice(writer.write(prompt))
            rel = chapter_file(ch.index)
            _write(project, rel, text)
            ch.script_file = rel
            # Текст изменился — старая озвучка больше не подходит.
            ch.audio_file = None
            ch.audio_duration = None
            project.save()
            written.append(ch)
            on_progress(f"Часть {ch.index} готова: {len(text.split())} слов")
    except Exception as exc:
        project.set_stage(Stage.SCRIPT, "failed", str(exc))
        raise
    all_done = all(c.script_file and project.path(c.script_file).is_file() for c in m.chapters)
    project.set_stage(Stage.SCRIPT, "done" if all_done else "pending")
    if written and not project.manifest.voiceover_file:
        # Тексты изменились — озвучку по главам нужно доделать (этап voiceover).
        project.manifest.stages[Stage.VOICE].status = "pending"
        project.save()
    return written
