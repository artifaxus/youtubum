"""Инструменты до монтажа, которые можно выключить по отдельности.

Выключенный инструмент не требует своего ключа: его шаг заменяет то, что человек
делает сам (тема вручную, свой сценарий, своя озвучка). Монтаж выключить нельзя.
Флаги хранятся в .env (YOUTUBUM_TOOL_NICHE=off и т. п.) и меняются в
`youtubum setup`, `youtubum tools` или командой /tools в боте.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from youtubum.core.config import Settings


@dataclass(frozen=True)
class Tool:
    key: str  # niche / script / voice / media
    title: str  # «Анализ ниш»
    needs: str  # что нужно, чтобы он работал
    manual: str  # что делать, когда он выключен

    @property
    def env(self) -> str:
        return f"YOUTUBUM_TOOL_{self.key.upper()}"


TOOLS: dict[str, Tool] = {
    t.key: t
    for t in (
        Tool(
            "niche",
            "Анализ ниш",
            "ключ YouTube Data API (YOUTUBE_API_KEY)",
            "тему задаёте сами: /new Название или /topic Тема",
        ),
        Tool(
            "script",
            "Сценарий (Claude)",
            "ключ Claude (ANTHROPIC_API_KEY) с пополненным балансом",
            "присылаете свой сценарий: файлом .md, .txt, .docx или /paste",
        ),
        Tool(
            "voice",
            "Озвучка (Gemini)",
            "ключ Gemini (GEMINI_API_KEY)",
            "присылаете свою озвучку аудиофайлом",
        ),
        Tool(
            "media",
            "Подбор кадров",
            "ключ Claude или Gemini для раскадровки; стоки Pexels, Pixabay, Wikimedia",
            "ролик собирается на тёмном фоне, кадры добавляете сами в монтажной программе",
        ),
    )
}

ON_WORDS = {"on", "1", "true", "yes", "вкл", "да", "включить"}
OFF_WORDS = {"off", "0", "false", "no", "выкл", "нет", "выключить"}


class ToolError(ValueError):
    pass


def tool_by_name(name: str) -> Tool:
    key = name.strip().lower()
    aliases = {"ниши": "niche", "сценарий": "script", "озвучка": "voice", "кадры": "media"}
    key = aliases.get(key, key)
    if key not in TOOLS:
        raise ToolError(
            f"Нет инструмента «{name}». Можно: " + ", ".join(TOOLS) + " (монтаж не выключается)"
        )
    return TOOLS[key]


def env_value(enabled: bool) -> str:
    return "on" if enabled else "off"


def set_tools(env_path: Path, changes: dict[str, bool]) -> None:
    """Записать флаги инструментов в .env."""
    from youtubum.core.envfile import ensure_env_file, update_env

    ensure_env_file(env_path)
    update_env(env_path, {TOOLS[k].env: env_value(v) for k, v in changes.items()})


def apply(settings: Settings, changes: dict[str, bool]) -> Settings:
    """Те же настройки с новыми флагами (чтобы боту не перечитывать .env)."""
    return settings.model_copy(update={f"tool_{k}": v for k, v in changes.items()})


def status_lines(settings: Settings) -> list[str]:
    lines = []
    for t in TOOLS.values():
        if settings.tool_enabled(t.key):
            lines.append(f"✅ {t.title} — включён")
        else:
            lines.append(f"⏸ {t.title} — выключен: {t.manual}")
    lines.append("🎬 Монтаж — всегда включён")
    return lines
