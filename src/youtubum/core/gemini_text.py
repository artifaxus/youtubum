"""Gemini для вспомогательных шагов (раскадровка, идеи тем), когда Claude недоступен.

Ответ — JSON по схеме pydantic-модели, как структурированный ответ у Claude.
Модель — YOUTUBUM_GEMINI_TEXT_MODEL, ключ — тот же GEMINI_API_KEY, что и для озвучки.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TypeVar

from pydantic import BaseModel, ValidationError

from youtubum.core.api_errors import gemini_errors

M = TypeVar("M", bound=BaseModel)

# effort из настроек Claude → уровень размышлений Gemini
_LEVELS = {"low": "LOW", "medium": "MEDIUM", "high": "HIGH", "xhigh": "HIGH", "max": "HIGH"}


def inline_schema(schema: dict) -> dict:
    """Схема pydantic без $defs/$ref: Gemini понимает не все ключевые слова JSON Schema."""
    defs = schema.get("$defs", {})

    def walk(node: object) -> object:
        if isinstance(node, dict):
            ref = node.get("$ref")
            if isinstance(ref, str) and ref.startswith("#/$defs/"):
                target = dict(defs[ref.removeprefix("#/$defs/")])
                extra = {k: v for k, v in node.items() if k != "$ref"}
                return walk({**target, **extra})
            out = {k: walk(v) for k, v in node.items() if k != "$defs"}
            variants = out.get("anyOf")
            # str | None → {"type": ["string", "null"]}
            if isinstance(variants, list) and all(
                isinstance(v, dict) and set(v) == {"type"} for v in variants
            ):
                out.pop("anyOf")
                out["type"] = [v["type"] for v in variants]
            return out
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    return walk(schema)  # type: ignore[return-value]


@dataclass
class GeminiJSON:
    model: str
    api_key: str | None = None
    effort: str = "medium"
    attempts: int = 4
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    _client: object = field(default=None, repr=False)

    def __post_init__(self) -> None:
        from google import genai
        from google.genai import types

        self._types = types
        self._client = genai.Client(
            api_key=self.api_key,
            http_options=types.HttpOptions(
                api_version="v1beta",  # схема ответа и уровень размышлений — в v1beta
                timeout=300_000,
                retry_options=types.HttpRetryOptions(attempts=self.attempts),
            ),
        )

    def parse(self, prompt: str, schema: type[M], error: type[Exception]) -> M:
        types = self._types
        level = _LEVELS.get(self.effort.strip().lower(), "MEDIUM")
        config = types.GenerateContentConfig(
            response_mime_type="application/json",
            response_json_schema=inline_schema(schema.model_json_schema()),
            thinking_config=types.ThinkingConfig(thinking_level=level),
        )
        with gemini_errors(error, self.model, setting="YOUTUBUM_GEMINI_TEXT_MODEL"):
            response = self._client.models.generate_content(  # type: ignore[attr-defined]
                model=self.model, contents=prompt, config=config
            )
        self.calls += 1
        meta = response.usage_metadata
        if meta:
            self.input_tokens += meta.prompt_token_count or 0
            self.output_tokens += meta.candidates_token_count or 0
        text = (response.text or "").strip()
        if not text:
            reason = response.candidates[0].finish_reason if response.candidates else None
            raise error(f"Gemini вернул пустой ответ (finish_reason={reason})")
        try:
            return schema.model_validate_json(text)
        except ValidationError as exc:
            raise error(f"Gemini ответил не по схеме: {exc.errors()[0].get('msg')}") from exc
