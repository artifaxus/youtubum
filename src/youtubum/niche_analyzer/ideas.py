"""Кандидаты в темы: Claude смотрит, что смотрят в нише, и предлагает темы роликов.

На вход — ниша (например «космос» или «история России»), самые просматриваемые
ролики по ней за год и подсказки поиска YouTube. На выход — темы для длинных
роликов (20–60 минут) и для каждой короткий запрос, каким зритель искал бы
такой ролик: по нему тема потом проверяется на YouTube.

Без ключа Claude кандидатами становятся сами подсказки поиска.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Protocol

from pydantic import BaseModel, Field


class Idea(BaseModel):
    topic: str = Field(
        description="Тема ролика на русском: конкретная и цепляющая, как рабочее название "
        "выпуска, 3–12 слов"
    )
    query: str = Field(
        description="Поисковый запрос на языке аудитории, 2–5 слов: как зритель искал бы "
        "ролик на эту тему в YouTube (без кавычек и операторов)"
    )
    angle: str = Field(description="Одно предложение: почему это может зайти зрителям")


class IdeaList(BaseModel):
    ideas: list[Idea]


class IdeaError(Exception):
    pass


@dataclass
class SeedVideo:
    title: str
    views: int
    channel: str
    minutes: int
    published: str | None = None


class IdeaWriter(Protocol):
    def ideas(
        self,
        niche: str,
        count: int,
        videos: list[SeedVideo],
        suggestions: list[str],
        exclude: list[str],
    ) -> list[Idea]: ...


INSTRUCTIONS = """\
Ты помогаешь автору YouTube-канала выбрать тему следующего ролика.
Формат канала: длинные закадровые ролики на 20–60 минут (документальный рассказ,
разбор, история) с озвучкой диктором и стоковыми кадрами, без лица в кадре.

Ниша: «{niche}»

Ниже — самые просматриваемые ролики этой ниши за последний год и подсказки поиска
YouTube (что зрители набирают сами). Предложи {count} разных тем для таких роликов.

Требования:
- тема конкретная, а не общая («Почему погиб "Курск"», а не «Подводные лодки»);
- темы заметно отличаются друг от друга, не пересказы одного ролика;
- тему можно раскрыть на 20+ минут по открытым источникам, без съёмок;
- опирайся на интерес, который виден по просмотрам и подсказкам, но не копируй
  названия чужих роликов;
- запрос — как зритель наберёт его в поиске, коротко и на языке аудитории.
{exclude}
Популярные ролики (просмотры · длительность · канал · название):
{videos}

Подсказки поиска:
{suggestions}
"""


def build_prompt(
    niche: str, count: int, videos: list[SeedVideo], suggestions: list[str], exclude: list[str]
) -> str:
    vids = "\n".join(
        f"- {v.views:,} · {v.minutes} мин · {v.channel} · {v.title}".replace(",", " ")
        for v in videos
    )
    sugg = "\n".join(f"- {s}" for s in suggestions)
    excl = ""
    if exclude:
        excl = "- не предлагай эти темы, они уже были:\n" + "\n".join(f"  · {e}" for e in exclude)
        excl += "\n"
    return INSTRUCTIONS.format(
        niche=niche,
        count=count,
        videos=vids or "(нет данных)",
        suggestions=sugg or "(нет данных)",
        exclude=excl,
    )


@dataclass
class ClaudeIdeaWriter:
    name = "Claude"

    model: str
    api_key: str | None = None
    effort: str = "medium"
    max_tokens: int = 16000
    calls: int = field(default=0)

    def __post_init__(self) -> None:
        import anthropic

        self._client = anthropic.Anthropic(api_key=self.api_key, max_retries=4)

    def ideas(
        self,
        niche: str,
        count: int,
        videos: list[SeedVideo],
        suggestions: list[str],
        exclude: list[str],
    ) -> list[Idea]:
        prompt = build_prompt(niche, count, videos, suggestions, exclude)
        response = self._client.messages.parse(
            model=self.model,
            max_tokens=self.max_tokens,
            output_config={"effort": self.effort},
            messages=[{"role": "user", "content": prompt}],
            output_format=IdeaList,
        )
        self.calls += 1
        if response.stop_reason == "refusal":
            raise IdeaError("Claude отказался предлагать темы (refusal)")
        parsed = response.parsed_output
        if parsed is None or not parsed.ideas:
            raise IdeaError("Claude не вернул ни одной темы")
        return parsed.ideas[:count]


class GeminiIdeaWriter:
    """Идеи тем через Gemini — когда ключа Claude нет."""

    name = "Gemini"

    def __init__(self, model: str, api_key: str | None = None, effort: str = "medium"):
        from youtubum.core.gemini_text import GeminiJSON

        self._llm = GeminiJSON(model, api_key=api_key, effort=effort)

    @property
    def calls(self) -> int:
        return self._llm.calls

    def ideas(
        self,
        niche: str,
        count: int,
        videos: list[SeedVideo],
        suggestions: list[str],
        exclude: list[str],
    ) -> list[Idea]:
        prompt = build_prompt(niche, count, videos, suggestions, exclude)
        parsed = self._llm.parse(prompt, IdeaList, IdeaError)
        if not parsed.ideas:
            raise IdeaError("Gemini не вернул ни одной темы")
        return parsed.ideas[:count]


def ideas_from_suggestions(suggestions: list[str], count: int, exclude: list[str]) -> list[Idea]:
    """Запасной путь без Claude: подсказки поиска как есть."""
    seen = {e.strip().lower() for e in exclude}
    out = []
    for s in suggestions:
        key = s.strip().lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(Idea(topic=s[:1].upper() + s[1:], query=s, angle="подсказка поиска YouTube"))
        if len(out) >= count:
            break
    return out
