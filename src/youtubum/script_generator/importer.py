"""Готовый сценарий вместо генерации.

Текст (.md, .txt, .docx или вставленный) делится на части по заголовкам:

- строки «Часть 3», «Глава 3. Перевал», «Part 3», «Chapter III: …» — если они есть;
- иначе заголовки Markdown (`#`, `##`…): берётся самый крупный уровень, который
  встречается хотя бы дважды, а одиночный заголовок над ним (название ролика)
  отбрасывается;
- заголовков нет — весь текст становится одной частью.

Каждая часть пишется в script/chNN.md (без разметки, как у сгенерированных),
в script/plan.md — список частей. Этапы plan и script становятся done, а
озвучка по главам и раскадровка от прошлого текста сбрасываются: они ему больше
не соответствуют. Озвучка всего ролика (voiceover_file) остаётся.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from youtubum.core.importers import read_prompt_file
from youtubum.core.project import Chapter, Stage, VideoProject

from .script import PLAN_FILE, PLAN_JSON, ScriptError, _write, chapter_file, clean_for_voice

SCRIPT_EXTENSIONS = frozenset({".md", ".txt", ".docx"})
SCENES_FILE = "media/scenes.json"

_WORD_HEADING = re.compile(
    r"^\s*(?:#{1,6}\s*)?(?:\*\*)?\s*(часть|глава|part|chapter)\s+(\d+|[ivxlc]+)\b"
    r"[\s.:)\-—–]*(.*?)(?:\*\*)?\s*$",
    re.IGNORECASE,
)
_MD_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.+?)\s*#*\s*$")
_MAX_HEADING = 150  # длиннее — это уже абзац, а не заголовок


@dataclass
class ScriptPart:
    title: str
    text: str

    @property
    def words(self) -> int:
        return len(self.text.split())


def _heading(line: str) -> tuple[int, str] | None:
    """(уровень, название) для строки-заголовка; уровень 0 — «Часть N»."""
    if len(line) > _MAX_HEADING:
        return None
    m = _WORD_HEADING.match(line) if _short_title(line) else None
    if m:
        word, num, rest = m.groups()
        rest = rest.strip(' *«»"')
        return 0, rest or f"{word.capitalize()} {num}"
    m = _MD_HEADING.match(line)
    if m:
        return len(m.group(1)), m.group(2).strip(" *")
    return None


def _short_title(line: str) -> bool:
    """«Часть 2 экспедиции погибла…» — это предложение, а не заголовок."""
    stripped = line.strip().rstrip("*").strip()
    return len(stripped) <= 80 and not stripped.endswith((".", ",", ";", "…", "!", "?"))


def split_script(text: str, default_title: str = "Сценарий") -> list[ScriptPart]:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    marks = [(i, *h) for i, line in enumerate(lines) if (h := _heading(line))]

    levels = sorted({lvl for _, lvl, _ in marks})
    split_level = None
    if 0 in levels:
        split_level = 0
    else:
        for lvl in levels:
            if sum(1 for _, x, _ in marks if x == lvl) >= 2:
                split_level = lvl
                break
    if split_level is None:
        body = clean_for_voice(text)
        return [ScriptPart(default_title, body)] if body.split() else []

    cuts = [(i, title) for i, lvl, title in marks if lvl == split_level]
    parts: list[ScriptPart] = []
    intro = clean_for_voice("\n".join(lines[: cuts[0][0]]))
    if len(intro.split()) >= 15:  # короткое «название + подзаголовок» вступлением не считаем
        parts.append(ScriptPart("Вступление", intro))
    for n, (start, title) in enumerate(cuts):
        end = cuts[n + 1][0] if n + 1 < len(cuts) else len(lines)
        body = clean_for_voice("\n".join(lines[start + 1 : end]))
        if body.split():
            parts.append(ScriptPart(title, body))
    return parts


def read_script_file(path: Path) -> str:
    if path.suffix.lower() not in SCRIPT_EXTENSIONS:
        raise ScriptError(
            f"Формат {path.suffix} не подходит: нужен {', '.join(sorted(SCRIPT_EXTENSIONS))}"
        )
    try:
        return read_prompt_file(path)
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise ScriptError(f"Не удалось прочитать {path.name}: {exc}") from exc


def has_script(project: VideoProject) -> bool:
    return any(
        c.script_file and project.path(c.script_file).is_file() for c in project.manifest.chapters
    )


def import_script(
    project: VideoProject,
    text: str,
    *,
    words_per_minute: int = 130,
    force: bool = False,
) -> list[Chapter]:
    """Записать готовый сценарий в папку видео. Возвращает получившиеся части."""
    m = project.manifest
    if has_script(project) and not force:
        raise ScriptError("У ролика уже есть сценарий: чтобы заменить его, добавьте --force")
    parts = split_script(text, m.title)
    if not parts:
        raise ScriptError("В тексте нет слов")

    old = list(m.chapters)
    for ch in old:  # прошлые тексты и озвучка по главам к новому тексту не относятся
        for rel in (ch.script_file, ch.audio_file):
            if rel:
                project.path(rel).unlink(missing_ok=True)
    project.path(PLAN_JSON).unlink(missing_ok=True)
    project.path(SCENES_FILE).unlink(missing_ok=True)

    chapters = []
    for i, part in enumerate(parts, 1):
        rel = chapter_file(i)
        _write(project, rel, part.text)
        chapters.append(
            Chapter(
                index=i,
                title=part.title,
                target_words=part.words,
                target_minutes=round(part.words / words_per_minute, 1),
                script_file=rel,
            )
        )
    total = sum(p.words for p in parts)
    listing = "\n".join(f"{c.index}. {c.title} — {c.target_words} слов" for c in chapters)
    _write(
        project,
        PLAN_FILE,
        f"Сценарий загружен готовым — частей: {len(chapters)}, слов: {total} "
        f"(≈{total / words_per_minute:.0f} мин чтения).\n\n{listing}",
    )
    m.plan_file = PLAN_FILE
    m.chapters = chapters
    m.notes["script_source"] = "imported"
    if m.stages[Stage.NICHE].status == "pending":
        m.stages[Stage.NICHE].status = "skipped"
    project.set_stage(Stage.PLAN, "done")
    project.set_stage(Stage.SCRIPT, "done")
    voice_ready = bool(m.voiceover_file and project.path(m.voiceover_file).is_file())
    project.set_stage(Stage.VOICE, "done" if voice_ready else "pending")
    project.set_stage(Stage.MEDIA, "pending")
    project.set_stage(Stage.MONTAGE, "pending")
    return chapters
