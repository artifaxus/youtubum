"""`youtubum setup`: пошаговый ввод ключей в .env и создание папок данных.

Ключи вводятся в терминале на своём компьютере и сразу записываются в .env —
пересылать их кому-либо не нужно.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import typer

from youtubum.core.envfile import read_env, strip_quotes


@dataclass(frozen=True)
class KeySpec:
    name: str
    title: str
    where: str
    secret: bool = True
    required: bool = False
    # для каких инструментов ключ нужен: если все они выключены, ключ не спрашивается
    tools: tuple[str, ...] = ()
    # с какими включёнными инструментами ключ обязателен
    required_for: tuple[str, ...] = ()
    # возвращает текст ошибки или None, если значение подходит
    validate: Callable[[str], str | None] | None = None


def _telegram_token(value: str) -> str | None:
    if re.fullmatch(r"\d{5,}:[A-Za-z0-9_-]{30,}", value):
        return None
    return "токен выглядит как 1234567890:AAH…, скопируйте его из @BotFather целиком"


def _user_ids(value: str) -> str | None:
    from youtubum.interface.state import AccessError, parse_allowed_users

    try:
        return None if parse_allowed_users(value) else "нужен хотя бы один id"
    except AccessError as exc:
        return str(exc)


def _anthropic(value: str) -> str | None:
    return None if value.startswith("sk-ant-") else "ключ Anthropic начинается с sk-ant-"


KEYS: tuple[KeySpec, ...] = (
    KeySpec(
        "TELEGRAM_BOT_TOKEN",
        "Токен Telegram-бота",
        "В Telegram: @BotFather → /newbot → придумайте имя и адрес, оканчивающийся на bot.",
        required=True,
        validate=_telegram_token,
    ),
    KeySpec(
        "TELEGRAM_ALLOWED_USERS",
        "Кому можно пользоваться ботом",
        "Числовые Telegram id через запятую. Свой id подскажет @userinfobot; "
        "друзья узнают свой так же.",
        secret=False,
        required=True,
        validate=_user_ids,
    ),
    KeySpec(
        "ANTHROPIC_API_KEY",
        "Ключ Claude (сценарий; раскадровка и идеи тем, если нет Gemini)",
        "https://console.anthropic.com/settings/keys → Create Key. Нужен пополненный баланс.",
        validate=_anthropic,
        tools=("script", "media", "niche"),
        required_for=("script",),
    ),
    KeySpec(
        "GEMINI_API_KEY",
        "Ключ Gemini (озвучка; без Claude — ещё раскадровка и идеи тем)",
        "https://aistudio.google.com/apikey → Create API key. Без него озвучку "
        "можно присылать готовым файлом.",
        tools=("voice", "media", "niche"),
    ),
    KeySpec(
        "PEXELS_API_KEY",
        "Ключ Pexels (видео и фото)",
        "https://www.pexels.com/api/ → Get Started.",
        tools=("media",),
    ),
    KeySpec(
        "PIXABAY_API_KEY",
        "Ключ Pixabay (видео и фото)",
        "Войдите на pixabay.com и откройте https://pixabay.com/api/docs/ — ключ на странице.",
        tools=("media",),
    ),
    KeySpec(
        "YOUTUBE_API_KEY",
        "Ключ YouTube Data API (анализ ниш)",
        "https://console.cloud.google.com → APIs & Services → включите YouTube Data API v3 "
        "→ Credentials → API key.",
        tools=("niche",),
    ),
)


def mask(value: str) -> str:
    if len(value) <= 10:
        return "•" * len(value)
    return f"{value[:6]}…{value[-4:]} ({len(value)} симв.)"


def _ask(spec: KeySpec, current: str, required: bool | None = None) -> str | None:
    """Спросить значение. None — оставить как есть."""
    need = (
        "обязательно" if (spec.required if required is None else required) else ("можно пропустить")
    )
    typer.secho(f"\n{spec.title} — {need}", bold=True)
    typer.echo(f"  Где взять: {spec.where}")
    if current:
        shown = mask(current) if spec.secret else current
        typer.echo(f"  Сейчас: {shown}")
    if spec.secret:
        typer.echo(
            "  Вставьте и нажмите Enter (вставленный текст не отображается — так и задумано)."
        )
    keep = "Enter — оставить как есть" if current else "Enter — пропустить"
    while True:
        raw = typer.prompt(
            f"  {spec.name} ({keep})", default="", show_default=False, hide_input=spec.secret
        )
        value = strip_quotes(raw).strip()
        if not value:
            return None
        error = spec.validate(value) if spec.validate else None
        if not error:
            if spec.secret:
                typer.echo(f"  Принято: {mask(value)}")
            return value
        typer.secho(f"  Похоже на ошибку: {error}", fg=typer.colors.YELLOW)
        if typer.confirm("  Всё равно сохранить?", default=False):
            return value


YES = {"y", "yes", "д", "да", "1", "on", "вкл"}
NO = {"n", "no", "н", "нет", "0", "off", "выкл"}


def _yes_no(question: str, default: bool) -> bool:
    hint = "Д/н" if default else "д/Н"
    while True:
        raw = typer.prompt(f"  {question} [{hint}]", default="", show_default=False)
        answer = raw.strip().lower()
        if not answer:
            return default
        if answer in YES:
            return True
        if answer in NO:
            return False
        typer.echo("  Ответьте «д» (да) или «н» (нет).")


ACCESS_LIST = "TELEGRAM_ALLOWED_USERS"
BOTFATHER_FLAG = "TELEGRAM_BOTFATHER_ACCESS"


def _truthy(value: str) -> bool:
    return strip_quotes(value).strip().lower() in YES | {"true"}


def ask_botfather(current: bool) -> bool:
    """Спросить, включено ли ограничение доступа в BotFather."""
    typer.secho("\nКто может пользоваться ботом", bold=True)
    typer.echo(
        "  Telegram умеет сам не пускать чужих: в @BotFather откройте своего бота →\n"
        "  Bot Settings → Access → включите Restrict bot usage и добавьте друзей в\n"
        "  Allowed users. Тогда бот отвечает только вам и им.\n"
        "  Проверить, что это включено, YouTubum не может: если ограничение потом\n"
        "  выключить, бот начнёт отвечать любому."
    )
    return _yes_no("Вы включили Restrict bot usage в BotFather?", current)


def current_tools(values: dict[str, str]) -> dict[str, bool]:
    """Флаги инструментов из .env; не заданный — включён."""
    from youtubum.core.tools import OFF_WORDS, TOOLS

    return {k: values.get(t.env, "").strip().lower() not in OFF_WORDS for k, t in TOOLS.items()}


def ask_tools(values: dict[str, str]) -> dict[str, bool]:
    """Спросить, какие инструменты до монтажа включить."""
    from youtubum.core.tools import TOOLS

    flags = current_tools(values)
    typer.secho("\nКакие инструменты включить?", bold=True)
    typer.echo(
        "  Выключенный инструмент не требует ключа: вместо него вы делаете этот шаг сами.\n"
        "  Монтаж работает всегда. Передумать можно потом: `youtubum tools` или /tools в боте."
    )
    for key, tool in TOOLS.items():
        typer.secho(f"\n  {tool.title}", bold=True)
        typer.echo(f"    Нужно: {tool.needs}")
        typer.echo(f"    Если выключить: {tool.manual}")
        flags[key] = _yes_no("Включить?", flags[key])
    return flags


def ask_keys(env_path: Path, only_missing: bool = False) -> dict[str, str]:
    """Ключи и (если ещё не выбраны или запрошены все) инструменты до монтажа."""
    from youtubum.core.tools import TOOLS, env_value

    current = read_env(env_path)
    updates: dict[str, str] = {}
    flags = current_tools(current)
    tools_asked = False
    for spec in KEYS:
        if spec.tools and not tools_asked:
            tools_asked = True
            chosen = all(t.env in current for t in TOOLS.values())
            if not (only_missing and chosen):
                flags = ask_tools(current)
                for key, tool in TOOLS.items():
                    if current.get(tool.env) != env_value(flags[key]):
                        updates[tool.env] = env_value(flags[key])
        if spec.tools and not any(flags[t] for t in spec.tools):
            continue  # все инструменты этого ключа выключены
        value = current.get(spec.name, "")
        required = spec.required or any(flags[t] for t in spec.required_for)
        if spec.name == ACCESS_LIST:
            botfather = _truthy(current.get(BOTFATHER_FLAG, ""))
            if only_missing and (value or botfather):
                continue
            answer = ask_botfather(botfather)
            if answer != botfather or BOTFATHER_FLAG not in current:
                updates[BOTFATHER_FLAG] = "true" if answer else "false"
            required = not answer
            if answer:
                typer.echo(
                    "  Список id ниже можно пропустить. Если заполнить, бот пустит только тех,\n"
                    "  кто есть и в BotFather, и в этом списке (второй замок)."
                )
        elif only_missing and value:
            continue
        new = _ask(spec, value, required)
        if new is not None and new != value:
            updates[spec.name] = new
    return updates


def make_dirs(home: Path) -> list[Path]:
    dirs = [home, home / "music", home / "prompts", home / "projects"]
    for d in dirs:
        d.mkdir(parents=True, exist_ok=True)
    return dirs
