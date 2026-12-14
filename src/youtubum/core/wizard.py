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
        "Ключ Claude (сценарий и раскадровка)",
        "https://console.anthropic.com/settings/keys → Create Key. Нужен пополненный баланс.",
        required=True,
        validate=_anthropic,
    ),
    KeySpec(
        "GEMINI_API_KEY",
        "Ключ Gemini (озвучка)",
        "https://aistudio.google.com/apikey → Create API key. Без него озвучку "
        "можно присылать готовым файлом.",
    ),
    KeySpec(
        "PEXELS_API_KEY", "Ключ Pexels (видео и фото)", "https://www.pexels.com/api/ → Get Started."
    ),
    KeySpec(
        "PIXABAY_API_KEY",
        "Ключ Pixabay (видео и фото)",
        "Войдите на pixabay.com и откройте https://pixabay.com/api/docs/ — ключ на странице.",
    ),
    KeySpec(
        "YOUTUBE_API_KEY",
        "Ключ YouTube Data API (анализ ниш)",
        "https://console.cloud.google.com → APIs & Services → включите YouTube Data API v3 "
        "→ Credentials → API key.",
    ),
)


def mask(value: str) -> str:
    if len(value) <= 10:
        return "•" * len(value)
    return f"{value[:6]}…{value[-4:]} ({len(value)} симв.)"


def _ask(spec: KeySpec, current: str) -> str | None:
    """Спросить значение. None — оставить как есть."""
    need = "обязательно" if spec.required else "можно пропустить"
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


def ask_keys(env_path: Path, only_missing: bool = False) -> dict[str, str]:
    current = read_env(env_path)
    updates: dict[str, str] = {}
    for spec in KEYS:
        value = current.get(spec.name, "")
        if only_missing and value:
            continue
        new = _ask(spec, value)
        if new is not None and new != value:
            updates[spec.name] = new
    return updates


def make_dirs(home: Path) -> list[Path]:
    dirs = [home, home / "music", home / "prompts", home / "projects"]
    for d in dirs:
        d.mkdir(parents=True, exist_ok=True)
    return dirs
