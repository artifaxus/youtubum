"""Реестр промптов: до 5 промптов плана и до 5 промптов главы.

Каждый промпт плана связан ровно с одним промптом главы: по нему пишутся
все главы сценария, построенного по этому плану. Один промпт главы может
обслуживать несколько промптов плана.

Хранение (вне репозитория, в YOUTUBUM_HOME/prompts):

    registry.json
    plan/<id>.md
    chapter/<id>.md

Плейсхолдеры в тексте промптов пишутся как {{имя}}:

    промпт плана:  {{topic}}
    промпт главы:  {{topic}}, {{plan}}, {{chapter_index}}, {{chapter_title}},
                   {{chapter_brief}}, {{target_words}}, {{previous_chapters}}

Если в промпте главы нет ни одного плейсхолдера контекста, контекст
(тема, план, номер части, предыдущие главы) добавляется к промпту отдельным
блоком в конце — так подходят промпты, написанные «для чата».
"""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

MAX_PLAN_PROMPTS = 5
MAX_CHAPTER_PROMPTS = 5
REGISTRY_NAME = "registry.json"

PromptKind = Literal["plan", "chapter"]

PLAN_VARS = frozenset({"topic"})
CHAPTER_VARS = frozenset(
    {
        "topic",
        "plan",
        "chapter_index",
        "chapter_title",
        "chapter_brief",
        "target_words",
        "previous_chapters",
    }
)

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,39}$")
_VAR_RE = re.compile(r"\{\{\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*\}\}")
# «Тема (название ролика): «»» в исходных промптах → плейсхолдер темы
_EMPTY_TOPIC_RE = re.compile(r"(Тема[^\n:]*:\s*)«\s*»")


class PromptError(Exception):
    pass


class ChapterPrompt(BaseModel):
    id: str
    title: str
    file: str  # относительно каталога промптов


class PlanPrompt(BaseModel):
    id: str
    title: str
    file: str
    chapter_prompt: str  # id промпта главы
    target_minutes: int | None = None


class RegistryData(BaseModel):
    schema_version: int = 1
    plan: list[PlanPrompt] = Field(default_factory=list)
    chapter: list[ChapterPrompt] = Field(default_factory=list)


def placeholders(text: str) -> set[str]:
    return {m.group(1) for m in _VAR_RE.finditer(text)}


def fill(text: str, values: dict[str, object]) -> str:
    """Подставить {{имя}}; неизвестный плейсхолдер — ошибка, а не пустота."""

    def repl(m: re.Match[str]) -> str:
        name = m.group(1)
        if name not in values:
            raise PromptError(f"В промпте есть {{{{{name}}}}}, но значение для него не передано")
        return str(values[name])

    return _VAR_RE.sub(repl, text)


def normalize_plan_text(text: str) -> str:
    """Превратить пустое «Тема …: «»» из исходного промпта в {{topic}}."""
    if "topic" in placeholders(text):
        return text
    return _EMPTY_TOPIC_RE.sub(r"\1«{{topic}}»", text, count=1)


class PromptRegistry:
    def __init__(self, root: Path):
        self.root = root
        self.data = self._read()

    # --- чтение/запись --------------------------------------------------------

    def _read(self) -> RegistryData:
        path = self.root / REGISTRY_NAME
        if not path.is_file():
            return RegistryData()
        return RegistryData.model_validate_json(path.read_text(encoding="utf-8"))

    def _write(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        payload = self.data.model_dump_json(indent=2)
        fd, tmp = tempfile.mkstemp(dir=self.root, prefix=".registry.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(payload + "\n")
            os.replace(tmp, self.root / REGISTRY_NAME)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    def _write_text(self, kind: PromptKind, prompt_id: str, text: str) -> str:
        rel = f"{kind}/{prompt_id}.md"
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text.strip() + "\n", encoding="utf-8")
        return rel

    # --- запросы -------------------------------------------------------------

    @property
    def plans(self) -> list[PlanPrompt]:
        return list(self.data.plan)

    @property
    def chapters(self) -> list[ChapterPrompt]:
        return list(self.data.chapter)

    def get_plan(self, prompt_id: str) -> PlanPrompt:
        for p in self.data.plan:
            if p.id == prompt_id:
                return p
        raise PromptError(f"Промпт плана {prompt_id!r} не найден")

    def get_chapter(self, prompt_id: str) -> ChapterPrompt:
        for p in self.data.chapter:
            if p.id == prompt_id:
                return p
        raise PromptError(f"Промпт главы {prompt_id!r} не найден")

    def text(self, kind: PromptKind, prompt_id: str) -> str:
        entry = self.get_plan(prompt_id) if kind == "plan" else self.get_chapter(prompt_id)
        return (self.root / entry.file).read_text(encoding="utf-8")

    def chapter_for_plan(self, plan_id: str) -> ChapterPrompt:
        return self.get_chapter(self.get_plan(plan_id).chapter_prompt)

    # --- изменения -----------------------------------------------------------

    @staticmethod
    def _check_id(prompt_id: str) -> None:
        if not _ID_RE.match(prompt_id):
            raise PromptError(
                f"Неверный id {prompt_id!r}: латиница в нижнем регистре, цифры, '-' и '_', "
                "до 40 символов"
            )

    def add_chapter(self, prompt_id: str, title: str, text: str, replace: bool = False) -> None:
        self._check_id(prompt_id)
        bad = placeholders(text) - CHAPTER_VARS
        if bad:
            raise PromptError(f"Неизвестные плейсхолдеры в промпте главы: {sorted(bad)}")
        existing = next((p for p in self.data.chapter if p.id == prompt_id), None)
        if existing and not replace:
            raise PromptError(f"Промпт главы {prompt_id!r} уже есть (используйте замену)")
        if not existing and len(self.data.chapter) >= MAX_CHAPTER_PROMPTS:
            raise PromptError(f"Уже {MAX_CHAPTER_PROMPTS} промптов главы — удалите один")
        rel = self._write_text("chapter", prompt_id, text)
        entry = ChapterPrompt(id=prompt_id, title=title, file=rel)
        if existing:
            self.data.chapter[self.data.chapter.index(existing)] = entry
        else:
            self.data.chapter.append(entry)
        self._write()

    def add_plan(
        self,
        prompt_id: str,
        title: str,
        text: str,
        chapter_prompt: str,
        target_minutes: int | None = None,
        replace: bool = False,
    ) -> None:
        self._check_id(prompt_id)
        self.get_chapter(chapter_prompt)  # связь обязательна и должна существовать
        text = normalize_plan_text(text)
        found = placeholders(text)
        if bad := found - PLAN_VARS:
            raise PromptError(f"Неизвестные плейсхолдеры в промпте плана: {sorted(bad)}")
        if "topic" not in found:
            raise PromptError(
                "В промпте плана нет места для темы: добавьте {{topic}} "
                "или строку «Тема (название ролика): «»»"
            )
        existing = next((p for p in self.data.plan if p.id == prompt_id), None)
        if existing and not replace:
            raise PromptError(f"Промпт плана {prompt_id!r} уже есть (используйте замену)")
        if not existing and len(self.data.plan) >= MAX_PLAN_PROMPTS:
            raise PromptError(f"Уже {MAX_PLAN_PROMPTS} промптов плана — удалите один")
        rel = self._write_text("plan", prompt_id, text)
        entry = PlanPrompt(
            id=prompt_id,
            title=title,
            file=rel,
            chapter_prompt=chapter_prompt,
            target_minutes=target_minutes,
        )
        if existing:
            self.data.plan[self.data.plan.index(existing)] = entry
        else:
            self.data.plan.append(entry)
        self._write()

    def link(self, plan_id: str, chapter_id: str) -> None:
        plan = self.get_plan(plan_id)
        self.get_chapter(chapter_id)
        plan.chapter_prompt = chapter_id
        self._write()

    def remove(self, kind: PromptKind, prompt_id: str) -> None:
        if kind == "plan":
            entry = self.get_plan(prompt_id)
            self.data.plan.remove(entry)
        else:
            entry = self.get_chapter(prompt_id)
            users = [p.id for p in self.data.plan if p.chapter_prompt == prompt_id]
            if users:
                raise PromptError(
                    f"Промпт главы {prompt_id!r} привязан к планам {users}: "
                    "сначала перепривяжите их"
                )
            self.data.chapter.remove(entry)
        (self.root / entry.file).unlink(missing_ok=True)
        self._write()

    # --- сборка готовых текстов ---------------------------------------------

    def render_plan(self, plan_id: str, topic: str) -> str:
        return fill(self.text("plan", plan_id), {"topic": topic})

    def render_chapter(
        self,
        chapter_id: str,
        *,
        topic: str,
        plan: str,
        chapter_index: int,
        chapter_title: str,
        chapter_brief: str = "",
        target_words: int | None = None,
        previous_chapters: str = "",
    ) -> str:
        values: dict[str, object] = {
            "topic": topic,
            "plan": plan,
            "chapter_index": chapter_index,
            "chapter_title": chapter_title,
            "chapter_brief": chapter_brief or "—",
            "target_words": target_words if target_words is not None else "по плану",
            "previous_chapters": previous_chapters or "Это первая часть, до неё ничего не было.",
        }
        text = self.text("chapter", chapter_id)
        if placeholders(text):
            return fill(text, values)
        return text.rstrip() + "\n\n" + _CONTEXT_BLOCK.format(**values)


_CONTEXT_BLOCK = """\
---

Данные для этой части

Тема ролика: «{topic}»

Полный план сценария:
{plan}

Сейчас нужно написать часть №{chapter_index}: «{chapter_title}».
Что о ней сказано в плане: {chapter_brief}
Целевой объём: {target_words} слов.

Что уже сказано в предыдущих частях (не повторяй):
{previous_chapters}
"""
