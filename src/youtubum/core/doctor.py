"""`youtubum doctor`: всё ли готово к работе — Python, FFmpeg, ключи в .env, папки.

Проверки только читают: ничего не создают и не меняют. С `online=True` ключи
дополнительно проверяются короткими бесплатными запросами к сервисам.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from youtubum.core.config import Settings
from youtubum.core.envfile import env_files

Status = Literal["ok", "warn", "fail"]

MIN_PYTHON = (3, 12)
MIN_FREE_GB = 5
AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".opus", ".flac"}
_TELEGRAM_TOKEN_RE = re.compile(r"^\d{5,}:[A-Za-z0-9_-]{30,}$")


@dataclass
class Check:
    status: Status
    title: str
    detail: str = ""
    hint: str = ""


def _secret(value: object) -> str:
    if value is None:
        return ""
    getter = getattr(value, "get_secret_value", None)
    return (getter() if getter else str(value)).strip()


# --- отдельные проверки ---------------------------------------------------------


def check_python(version: tuple[int, ...] = tuple(sys.version_info[:3])) -> Check:
    text = ".".join(map(str, version))
    if tuple(version[:2]) >= MIN_PYTHON:
        return Check("ok", "Python", text)
    return Check("fail", "Python", f"{text} — нужен 3.12 или новее", "Запустите установку заново")


def check_env_files(files: tuple[Path, ...]) -> Check:
    found = [p for p in files if p.is_file()]
    if found:
        return Check("ok", "Файл с ключами", ", ".join(str(p) for p in found))
    return Check(
        "fail",
        "Файл с ключами",
        "файл .env не найден",
        "Запустите установку или `youtubum setup` — он создаст .env и спросит ключи",
    )


def check_ffmpeg(
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run,
) -> Check:
    missing = [tool for tool in ("ffmpeg", "ffprobe") if not which(tool)]
    hint = (
        "Запустите установку заново — она найдёт или скачает FFmpeg. Вручную: распакуйте сборку "
        "в C:\\ffmpeg (Windows) или укажите папку с ffmpeg в YOUTUBUM_FFMPEG_DIR в .env"
    )
    if missing:
        return Check("fail", "FFmpeg", f"не найден {' и '.join(missing)}", hint)
    try:
        version = run(
            ["ffmpeg", "-hide_banner", "-version"], capture_output=True, text=True, timeout=20
        ).stdout.splitlines()
        encoders = run(
            ["ffmpeg", "-hide_banner", "-encoders"], capture_output=True, text=True, timeout=20
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        return Check("fail", "FFmpeg", f"не запускается: {exc}", hint)
    first = version[0] if version else "ffmpeg"
    m = re.search(r"version\s+(\S+)", first)
    detail = m[1] if m else first
    lacking = [enc for enc in ("libx264", "aac") if not re.search(rf"\s{enc}\s", encoders)]
    if lacking:
        return Check(
            "fail",
            "FFmpeg",
            f"{detail}, но без кодеков {', '.join(lacking)} — монтаж не соберётся",
            "Нужна полная сборка FFmpeg (в Fedora — пакет ffmpeg из RPM Fusion)",
        )
    return Check("ok", "FFmpeg", detail)


ACCESS_TITLE = "Кому можно пользоваться ботом"


def check_access(settings: Settings) -> Check:
    """Доступ к боту: список id в .env и/или ограничение в BotFather."""
    from youtubum.interface.state import AccessError, access_mode, parse_allowed_users

    try:
        users = parse_allowed_users(settings.telegram_allowed_users)
    except AccessError as exc:
        return Check(
            "fail", ACCESS_TITLE, str(exc), "Впишите в .env или запустите `youtubum setup`"
        )
    mode = access_mode(users, settings.telegram_botfather_access)
    if mode == "list":
        detail = f"{len(users)} чел.: " + ", ".join(str(u) for u in sorted(users))
        if settings.telegram_botfather_access:
            detail += " (и ограничение в BotFather)"
        return Check("ok", ACCESS_TITLE, detail)
    if mode == "botfather":
        return Check(
            "ok",
            ACCESS_TITLE,
            "решает Telegram: ограничение в @BotFather (Bot Settings → Access). "
            "Если его выключить, бот будет отвечать любому",
        )
    return Check(
        "fail",
        ACCESS_TITLE,
        "не задано — бот никому не ответит",
        "Включите в @BotFather: Bot Settings → Access → Restrict bot usage и запустите "
        "`youtubum setup` (ответьте «да» на вопрос про BotFather) — или впишите id в "
        "TELEGRAM_ALLOWED_USERS (свой id подскажет @userinfobot)",
    )


def check_texts(settings: Settings) -> Check | None:
    """Файл своих текстов бота: показать, только если в нём ошибка."""
    from youtubum.interface.texts import FILE_NAME, TextsError, load_overrides, unknown_keys

    path = settings.home / FILE_NAME
    try:
        load_overrides(path)
    except TextsError as exc:
        return Check(
            "warn",
            "Тексты бота",
            f"в файле ошибка, бот пишет прежние тексты: {exc}",
            "Откройте файл (`youtubum texts`) и исправьте эту строку: обычно не хватает "
            "трёх апострофов ''' в конце текста",
        )
    extra = unknown_keys(path)
    if extra:
        return Check(
            "warn",
            "Тексты бота",
            "незнакомые имена (бот их не использует): " + ", ".join(extra[:5]),
            "Имя слева от = менять нельзя — правьте только текст между '''",
        )
    return None


def check_keys(settings: Settings) -> list[Check]:
    checks: list[Check] = []
    setup_hint = "Впишите в .env или запустите `youtubum setup`"

    token = _secret(settings.telegram_bot_token)
    if not token:
        checks.append(
            Check(
                "fail",
                "Токен Telegram-бота",
                "не задан TELEGRAM_BOT_TOKEN",
                "Токен выдаёт @BotFather → /newbot. " + setup_hint,
            )
        )
    elif not _TELEGRAM_TOKEN_RE.match(token):
        checks.append(
            Check(
                "warn",
                "Токен Telegram-бота",
                "не похож на токен вида 1234567890:AA…",
                "Скопируйте его из @BotFather целиком, без пробелов и кавычек",
            )
        )
    else:
        checks.append(Check("ok", "Токен Telegram-бота", "задан"))

    checks.append(check_access(settings))

    from youtubum.core.tools import TOOLS

    on = {k: settings.tool_enabled(k) for k in TOOLS}
    enabled = [t.title for k, t in TOOLS.items() if on[k]]
    disabled = [t.title for k, t in TOOLS.items() if not on[k]]
    detail = "включены: " + (", ".join(enabled) or "ничего") + "; монтаж всегда"
    if disabled:
        detail += "; выключены: " + ", ".join(disabled)
    checks.append(Check("ok", "Инструменты", detail))

    claude_title = "Claude (сценарий)" if on["script"] else "Claude"
    claude = _secret(settings.anthropic_api_key)
    if not claude:
        if on["script"]:
            checks.append(
                Check(
                    "fail",
                    claude_title,
                    "не задан ANTHROPIC_API_KEY",
                    "Ключ: https://console.anthropic.com/settings/keys. "
                    + setup_hint
                    + ". Или выключите генерацию сценария и присылайте свой: "
                    "`youtubum tools off script`",
                )
            )
    elif not claude.startswith("sk-ant-"):
        checks.append(
            Check(
                "warn",
                claude_title,
                "ключ не начинается с sk-ant-",
                "Проверьте, что скопирован ключ Anthropic API целиком",
            )
        )
    else:
        checks.append(Check("ok", claude_title, "ключ задан"))

    if _secret(settings.gemini_api_key):
        checks.append(Check("ok", "Gemini", "ключ задан"))
    elif on["voice"]:
        checks.append(
            Check(
                "warn",
                "Gemini (озвучка)",
                "нет GEMINI_API_KEY — озвучку придётся присылать готовым файлом",
                "Ключ: https://aistudio.google.com/apikey. "
                "Или выключите озвучку: `youtubum tools off voice`",
            )
        )

    if on["media"]:
        helper = settings.helper
        if helper is None:
            checks.append(
                Check(
                    "fail",
                    "Раскадровка (подбор кадров)",
                    "нет ключа ни Claude, ни Gemini",
                    "Впишите GEMINI_API_KEY или ANTHROPIC_API_KEY. Или выключите подбор кадров "
                    "(ролик соберётся на тёмном фоне): `youtubum tools off media`",
                )
            )
        else:
            model = settings.llm_model if helper == "claude" else settings.gemini_text_model
            checks.append(
                Check("ok", "Раскадровка (подбор кадров)", f"{helper.title()}, модель {model}")
            )
        stocks = [
            name
            for name, key in (
                ("Pexels", settings.pexels_api_key),
                ("Pixabay", settings.pixabay_api_key),
            )
            if _secret(key)
        ]
        if stocks:
            checks.append(Check("ok", "Стоки (кадры)", " и ".join(stocks) + " + Wikimedia Commons"))
        else:
            checks.append(
                Check(
                    "warn",
                    "Стоки (кадры)",
                    "нет ключей Pexels и Pixabay — кадры только из Wikimedia Commons",
                    "Ключи: https://www.pexels.com/api/ и https://pixabay.com/api/docs/",
                )
            )

    if on["niche"]:
        if _secret(settings.youtube_api_key):
            checks.append(Check("ok", "YouTube Data API (анализ ниш)", "ключ задан"))
        else:
            checks.append(
                Check(
                    "warn",
                    "YouTube Data API (анализ ниш)",
                    "нет YOUTUBE_API_KEY — темы придётся задавать вручную",
                    "Ключ: https://console.cloud.google.com/apis/library/youtube.googleapis.com. "
                    "Или выключите анализ ниш: `youtubum tools off niche`",
                )
            )
    return checks


def _writable(folder: Path) -> bool:
    try:
        with tempfile.TemporaryFile(dir=folder):
            return True
    except OSError:
        return False


def check_home(settings: Settings) -> list[Check]:
    home = settings.home
    checks: list[Check] = []
    if not home.is_dir():
        checks.append(
            Check(
                "warn",
                "Папка данных",
                f"{home} ещё не создана",
                "`youtubum setup` создаст её вместе с папкой для музыки",
            )
        )
        return checks
    if _writable(home):
        checks.append(Check("ok", "Папка данных", str(home)))
    else:
        checks.append(
            Check(
                "fail",
                "Папка данных",
                f"нет прав на запись в {home}",
                "Укажите другую папку в YOUTUBUM_HOME в .env",
            )
        )

    music = settings.music_dir
    tracks = (
        [p for p in music.rglob("*") if p.suffix.lower() in AUDIO_EXTS and p.is_file()]
        if music.is_dir()
        else []
    )
    if tracks:
        checks.append(Check("ok", "Фоновая музыка", f"{len(tracks)} трек(ов) в {music}"))
    else:
        checks.append(
            Check(
                "warn",
                "Фоновая музыка",
                f"в {music} нет треков — ролики будут без музыки",
                "Положите туда инструментальные mp3/wav/m4a",
            )
        )

    from youtubum.core.prompts import PromptRegistry

    try:
        reg = PromptRegistry(settings.prompts_dir)
        plans, chapters = len(reg.plans), len(reg.chapters)
    except Exception as exc:  # повреждённый registry.json не должен ронять проверку
        checks.append(Check("fail", "Промпты", f"не читаются: {exc}"))
    else:
        if plans:
            checks.append(Check("ok", "Промпты", f"планов: {plans}, глав: {chapters}"))
        else:
            checks.append(
                Check(
                    "warn",
                    "Промпты",
                    "нет промптов плана — только свой готовый сценарий",
                    "Загрузить папку с промптами: `youtubum prompts import <папка>`",
                )
            )

    free_gb = shutil.disk_usage(home).free / 1024**3
    if free_gb < MIN_FREE_GB:
        checks.append(
            Check(
                "warn",
                "Место на диске",
                f"свободно {free_gb:.1f} ГБ",
                f"Для монтажа длинного ролика лучше от {MIN_FREE_GB} ГБ",
            )
        )
    else:
        checks.append(Check("ok", "Место на диске", f"свободно {free_gb:.0f} ГБ"))
    return checks


# --- проверка ключей по сети -------------------------------------------------------


def _http_check(
    title: str,
    request: Callable[[], object],
    ok_detail: Callable[[object], str] = lambda _r: "ключ работает",
) -> Check:
    import httpx2 as httpx

    try:
        resp = request()
    except httpx.HTTPError as exc:
        return Check(
            "warn",
            title,
            f"не удалось связаться: {exc.__class__.__name__}",
            "Проверьте интернет или прокси",
        )
    status = getattr(resp, "status_code", 0)
    if status == 200:
        return Check("ok", title, ok_detail(resp))
    if status == 429:
        return Check(
            "warn", title, "сервис просит подождать (лимит запросов), ключ похож на рабочий"
        )
    body = getattr(resp, "text", "")[:200]
    return Check(
        "fail",
        title,
        f"ключ не подошёл (HTTP {status}) {body}".strip(),
        "Скопируйте ключ заново и запустите `youtubum setup`",
    )


def online_checks(settings: Settings) -> list[Check]:
    import httpx2 as httpx

    checks: list[Check] = []
    timeout = httpx.Timeout(15.0)

    token = _secret(settings.telegram_bot_token)
    if token:
        base = (settings.telegram_api_url or "https://api.telegram.org").rstrip("/")
        proxy = settings.telegram_proxy or None

        def tg() -> object:
            with httpx.Client(timeout=timeout, proxy=proxy) as c:
                return c.get(f"{base}/bot{token}/getMe")

        def tg_name(resp: object) -> str:
            user = resp.json().get("result", {})  # type: ignore[attr-defined]
            return f"бот @{user.get('username', '?')} на связи"

        checks.append(_http_check("Telegram (по сети)", tg, tg_name))

    claude = _secret(settings.anthropic_api_key)
    if claude:
        checks.append(_anthropic_check(claude, settings.llm_model))

    gemini = _secret(settings.gemini_api_key)
    gemini_models = []
    if gemini and settings.tool_voice:
        gemini_models.append(("Gemini, озвучка (по сети)", settings.tts_model))
    if gemini and settings.helper == "gemini" and (settings.tool_media or settings.tool_niche):
        gemini_models.append(("Gemini, раскадровка (по сети)", settings.gemini_text_model))
    for title, model in gemini_models:
        checks.append(
            _http_check(
                title,
                lambda model=model: httpx.get(
                    f"https://generativelanguage.googleapis.com/v1beta/models/{model}",
                    headers={"x-goog-api-key": gemini},
                    timeout=timeout,
                ),
            )
        )
    pexels = _secret(settings.pexels_api_key)
    if pexels:
        checks.append(
            _http_check(
                "Pexels (по сети)",
                lambda: httpx.get(
                    "https://api.pexels.com/v1/search",
                    params={"query": "forest", "per_page": 1},
                    headers={"Authorization": pexels},
                    timeout=timeout,
                ),
            )
        )
    pixabay = _secret(settings.pixabay_api_key)
    if pixabay:
        checks.append(
            _http_check(
                "Pixabay (по сети)",
                lambda: httpx.get(
                    "https://pixabay.com/api/",
                    params={"key": pixabay, "q": "forest", "per_page": 3},
                    timeout=timeout,
                ),
            )
        )
    youtube = _secret(settings.youtube_api_key)
    if youtube:
        checks.append(
            _http_check(
                "YouTube Data API (по сети)",
                lambda: httpx.get(
                    "https://www.googleapis.com/youtube/v3/videoCategories",
                    params={"part": "snippet", "regionCode": "US", "key": youtube},
                    timeout=timeout,
                ),
            )
        )
    return checks


def _anthropic_check(key: str, model: str) -> Check:
    import anthropic

    title = "Claude (по сети)"
    try:
        anthropic.Anthropic(api_key=key, max_retries=1, timeout=20).models.retrieve(model)
    except anthropic.AuthenticationError:
        return Check(
            "fail", title, "ключ не подошёл", "Создайте новый ключ и запустите `youtubum setup`"
        )
    except anthropic.PermissionDeniedError:
        return Check("fail", title, "нет доступа к API — проверьте оплату в console.anthropic.com")
    except anthropic.NotFoundError:
        return Check(
            "warn",
            title,
            f"ключ работает, но модель {model} недоступна",
            "Проверьте YOUTUBUM_LLM_MODEL в .env",
        )
    except anthropic.APIConnectionError:
        return Check("warn", title, "не удалось связаться", "Проверьте интернет или прокси")
    except anthropic.APIError as exc:
        return Check("warn", title, f"ответ {exc.__class__.__name__}")
    return Check("ok", title, f"ключ работает, модель {model} доступна")


# --- всё вместе ---------------------------------------------------------------------


def run_checks(settings: Settings, *, online: bool = False) -> list[Check]:
    checks = [check_python(), check_env_files(env_files()), check_ffmpeg()]
    checks += check_keys(settings)
    checks += check_home(settings)
    texts = check_texts(settings)
    if texts:
        checks.append(texts)
    if online:
        checks += online_checks(settings)
    return checks


def has_failures(checks: list[Check]) -> bool:
    return any(c.status == "fail" for c in checks)


MARKS = {"ok": "[ OK ]", "warn": "[ !! ]", "fail": "[ XX ]"}


def console_safe(text: str) -> str:
    """Заменить символы, которые не выводятся в кодировке консоли (старые консоли Windows)."""
    enc = getattr(sys.stdout, "encoding", None) or "utf-8"
    try:
        text.encode(enc)
        return text
    except (UnicodeEncodeError, LookupError):
        return text.encode(enc, "replace").decode(enc, "replace")
