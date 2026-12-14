"""Обращения к Claude: свободный текст (план, главы) и разбор плана в структуру.

Модуль спрятан за маленьким протоколом `Writer`, чтобы остальной код и тесты
не зависели от SDK: в тестах подставляется фейк.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Protocol

from pydantic import BaseModel, Field

from youtubum.core.api_errors import claude_errors

Weight = Literal["core", "important", "service"]


class PlanPart(BaseModel):
    """Одна часть сценария, извлечённая из текста плана."""

    title: str = Field(description="Рабочее название части, как в плане")
    weight: Weight = Field(
        description="Значимость: core = «Ядро», important = «Важный блок», "
        "service = «Короткий служебный блок»"
    )
    minutes: float = Field(description="Хронометраж части в минутах, как указан в плане")
    words: int | None = Field(
        default=None,
        description="Объём в словах, только если он явно указан именно для этой части",
    )
    brief: str = Field(
        description="Всё, что план говорит об этой части (ключевой вопрос, вывод для зрителя, "
        "тип фактуры, функция, обоснование объёма), почти дословно, без сокращения смысла"
    )


class PlanStructure(BaseModel):
    arc: str = Field(description="Общая драматургическая дуга выпуска из плана")
    parts: list[PlanPart] = Field(description="Части в порядке следования")


class LLMError(Exception):
    pass


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    calls: int = 0

    def add(self, input_tokens: int, output_tokens: int) -> None:
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens
        self.calls += 1


class Writer(Protocol):
    usage: Usage

    def write(self, prompt: str) -> str:
        """Ответ модели на промпт: готовый текст."""
        ...

    def extract_plan(self, plan_text: str) -> PlanStructure:
        """Разобрать текст плана в список частей."""
        ...


EXTRACT_INSTRUCTIONS = """\
Ниже — план (структура) сценария YouTube-ролика. Разбери его в данные:
общая дуга и список частей строго в том порядке, в каком они идут в плане.
Ничего не придумывай и не объединяй: одна часть плана — один элемент списка.
Блок «Риски» частью сценария не является. Если хронометраж дан диапазоном,
возьми середину. Значимость переведи так: «Ядро» → core, «Важный блок» → important,
«Короткий служебный блок» → service.

План:

"""


@dataclass
class ClaudeWriter:
    """Claude через официальный SDK: потоковый ответ, адаптивное мышление,
    серверный запасной вариант модели на случай отказа по политике."""

    model: str
    api_key: str | None = None
    effort: str = "high"
    max_tokens: int = 32000
    usage: Usage = field(default_factory=Usage)

    def __post_init__(self) -> None:
        import anthropic

        # Без ключа SDK возьмёт ANTHROPIC_API_KEY или профиль `ant auth login`.
        self._client = anthropic.Anthropic(api_key=self.api_key, max_retries=4)

    def write(self, prompt: str) -> str:
        with claude_errors(LLMError, self.model):
            return self._write(prompt)

    def _write(self, prompt: str) -> str:
        with self._client.beta.messages.stream(
            model=self.model,
            max_tokens=self.max_tokens,
            thinking={"type": "adaptive"},
            output_config={"effort": self.effort},
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
            messages=[{"role": "user", "content": prompt}],
        ) as stream:
            message = stream.get_final_message()
        self.usage.add(message.usage.input_tokens, message.usage.output_tokens)
        if message.stop_reason == "refusal":
            raise LLMError("Claude отказался отвечать на этот запрос (refusal)")
        if message.stop_reason == "max_tokens":
            raise LLMError(f"Ответ обрезан на лимите {self.max_tokens} токенов")
        text = "".join(b.text for b in message.content if b.type == "text").strip()
        if not text:
            raise LLMError("Claude вернул пустой ответ")
        return text

    def extract_plan(self, plan_text: str) -> PlanStructure:
        with claude_errors(LLMError, self.model):
            return self._extract_plan(plan_text)

    def _extract_plan(self, plan_text: str) -> PlanStructure:
        response = self._client.messages.parse(
            model=self.model,
            max_tokens=16000,
            output_config={"effort": "low"},
            messages=[{"role": "user", "content": EXTRACT_INSTRUCTIONS + plan_text}],
            output_format=PlanStructure,
        )
        self.usage.add(response.usage.input_tokens, response.usage.output_tokens)
        if response.stop_reason == "refusal":
            raise LLMError("Claude отказался разбирать план (refusal)")
        parsed = response.parsed_output
        if parsed is None or not parsed.parts:
            raise LLMError("Не удалось извлечь части из плана")
        return parsed
