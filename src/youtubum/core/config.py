"""Настройки из переменных окружения и файла .env."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from youtubum.core.envfile import env_files

DEFAULT_LLM_MODEL = "claude-sonnet-5-5"
DEFAULT_TTS_MODEL = "gemini-3.8-flash-tts"
# Текстовая модель Gemini для вспомогательных шагов (раскадровка, идеи тем), если нет Claude
DEFAULT_GEMINI_TEXT_MODEL = "gemini-3.8-flash"
DEFAULT_TTS_VOICE = "Iapetus"
DEFAULT_WORDS_PER_MINUTE = 130  # темп спокойного русского дикторского чтения


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    home: Path = Field(default=Path("~/.youtubum"), alias="YOUTUBUM_HOME")

    # Инструменты до монтажа: on — работает сам, off — вместо него свой вариант
    # (тема через /topic, свой сценарий, своя озвучка, ролик без подбора кадров).
    # Ключ выключенного инструмента не нужен. Монтаж выключить нельзя.
    tool_niche: bool = Field(default=True, alias="YOUTUBUM_TOOL_NICHE")
    tool_script: bool = Field(default=True, alias="YOUTUBUM_TOOL_SCRIPT")
    tool_voice: bool = Field(default=True, alias="YOUTUBUM_TOOL_VOICE")
    tool_media: bool = Field(default=True, alias="YOUTUBUM_TOOL_MEDIA")
    # Кто делает вспомогательные шаги (раскадровка, идеи тем): auto — Claude, если есть
    # ключ, иначе Gemini; claude или gemini — только он
    helper_llm: str = Field(default="auto", alias="YOUTUBUM_HELPER_LLM")
    gemini_text_model: str = Field(
        default=DEFAULT_GEMINI_TEXT_MODEL, alias="YOUTUBUM_GEMINI_TEXT_MODEL"
    )

    llm_model: str = Field(default=DEFAULT_LLM_MODEL, alias="YOUTUBUM_LLM_MODEL")
    tts_model: str = Field(default=DEFAULT_TTS_MODEL, alias="YOUTUBUM_TTS_MODEL")
    tts_voice: str = Field(default=DEFAULT_TTS_VOICE, alias="YOUTUBUM_TTS_VOICE")

    # Глубина размышлений Claude при написании: low / medium / high / xhigh / max
    llm_effort: str = Field(default="high", alias="YOUTUBUM_LLM_EFFORT")
    # Сколько слов диктор произносит за минуту: минуты из плана → объём главы в словах
    words_per_minute: int = Field(
        default=DEFAULT_WORDS_PER_MINUTE, alias="YOUTUBUM_WORDS_PER_MINUTE"
    )
    # Необязательная манера чтения для TTS, например «спокойно, уверенно, с лёгкой иронией»
    tts_style: str = Field(default="", alias="YOUTUBUM_TTS_STYLE")
    # Длина одного запроса к TTS в символах (у модели лимит ~10 минут аудио на запрос)
    tts_chunk_chars: int = Field(default=2500, alias="YOUTUBUM_TTS_CHUNK_CHARS")

    # media-picker: длина сцены (сек чтения на один кадр), ширина кадра, источники
    media_scene_seconds: float = Field(default=8.0, alias="YOUTUBUM_MEDIA_SCENE_SECONDS")
    media_max_width: int = Field(default=1920, alias="YOUTUBUM_MEDIA_MAX_WIDTH")
    media_sources: str = Field(default="pexels,pixabay,wikimedia", alias="YOUTUBUM_MEDIA_SOURCES")
    # Глубина размышлений Claude при раскадровке
    media_effort: str = Field(default="medium", alias="YOUTUBUM_MEDIA_EFFORT")
    # User-Agent для запросов к стокам (Wikimedia просит указывать контакт)
    http_user_agent: str | None = Field(default=None, alias="YOUTUBUM_HTTP_USER_AGENT")

    # auto-montage: формат ролика, паузы, качество, громкость музыки
    montage_width: int = Field(default=1920, alias="YOUTUBUM_MONTAGE_WIDTH")
    montage_height: int = Field(default=1080, alias="YOUTUBUM_MONTAGE_HEIGHT")
    montage_fps: int = Field(default=30, alias="YOUTUBUM_MONTAGE_FPS")
    # пауза между главами и «хвост» после озвучки, секунды
    montage_chapter_pause: float = Field(default=0.8, alias="YOUTUBUM_MONTAGE_CHAPTER_PAUSE")
    montage_tail: float = Field(default=2.0, alias="YOUTUBUM_MONTAGE_TAIL")
    # качество H.264: меньше crf — лучше и тяжелее; preset — скорость кодирования
    montage_crf: int = Field(default=20, alias="YOUTUBUM_MONTAGE_CRF")
    montage_preset: str = Field(default="veryfast", alias="YOUTUBUM_MONTAGE_PRESET")
    # медленный наезд на картинки: на сколько они увеличиваются за кадр (0 — без движения)
    montage_ken_burns: float = Field(default=0.08, alias="YOUTUBUM_MONTAGE_KEN_BURNS")
    # громкость фоновой музыки относительно озвучки, дБ
    montage_music_db: float = Field(default=-15.0, alias="YOUTUBUM_MONTAGE_MUSIC_DB")
    # сколько кадров рендерить параллельно
    montage_jobs: int = Field(default=2, alias="YOUTUBUM_MONTAGE_JOBS")

    # Папка с ffmpeg и ffprobe, если они не в PATH и не в обычных местах (C:\ffmpeg\bin и т. п.)
    ffmpeg_dir: Path | None = Field(default=None, alias="YOUTUBUM_FFMPEG_DIR")

    # niche-analyzer: регион и язык выдачи YouTube, сколько тем проверять за раз
    niche_region: str = Field(default="RU", alias="YOUTUBUM_NICHE_REGION")
    niche_language: str = Field(default="ru", alias="YOUTUBUM_NICHE_LANGUAGE")
    niche_topics: int = Field(default=8, alias="YOUTUBUM_NICHE_TOPICS")
    # Глубина размышлений Claude при подборе тем
    niche_effort: str = Field(default="medium", alias="YOUTUBUM_NICHE_EFFORT")
    # Дневная квота ключа YouTube (бесплатно 10 000 единиц; поиск стоит 100)
    niche_daily_quota: int = Field(default=10_000, alias="YOUTUBUM_NICHE_DAILY_QUOTA")
    # Брать подсказки поиска YouTube (неофициальный бесплатный адрес Google)
    niche_suggest: bool = Field(default=True, alias="YOUTUBUM_NICHE_SUGGEST")

    anthropic_api_key: SecretStr | None = Field(default=None, alias="ANTHROPIC_API_KEY")
    gemini_api_key: SecretStr | None = Field(default=None, alias="GEMINI_API_KEY")
    pexels_api_key: SecretStr | None = Field(default=None, alias="PEXELS_API_KEY")
    pixabay_api_key: SecretStr | None = Field(default=None, alias="PIXABAY_API_KEY")
    youtube_api_key: SecretStr | None = Field(default=None, alias="YOUTUBE_API_KEY")
    telegram_bot_token: SecretStr | None = Field(default=None, alias="TELEGRAM_BOT_TOKEN")
    telegram_allowed_users: str = Field(default="", alias="TELEGRAM_ALLOWED_USERS")
    # Владелец включил в @BotFather: Bot Settings → Access → Restrict bot usage. Тогда
    # чужих не пускает сам Telegram и TELEGRAM_ALLOWED_USERS можно не заполнять.
    # Проверить, что ограничение действительно включено, бот не может.
    telegram_botfather_access: bool = Field(default=False, alias="TELEGRAM_BOTFATHER_ACCESS")
    # Свой сервер Bot API (telegram-bot-api) вместо api.telegram.org: снимает лимиты
    # на файлы (20 МБ скачать / 50 МБ отправить → 2000 МБ). Например http://localhost:8081
    telegram_api_url: str | None = Field(default=None, alias="TELEGRAM_API_URL")
    # Прокси для связи с Telegram, например http://127.0.0.1:8080
    telegram_proxy: str | None = Field(default=None, alias="TELEGRAM_PROXY")
    # Сколько задач бота (сценарий, рендер…) выполнять одновременно; остальные ждут в очереди
    bot_max_jobs: int = Field(default=1, alias="YOUTUBUM_BOT_MAX_JOBS")

    @field_validator("home", mode="before")
    @classmethod
    def _expand(cls, v: object) -> Path:
        # пустое YOUTUBUM_HOME= в .env — значит «по умолчанию», а не текущая папка
        if v is None or not str(v).strip():
            v = "~/.youtubum"
        return Path(str(v).strip()).expanduser()

    @field_validator("tool_niche", "tool_script", "tool_voice", "tool_media", mode="before")
    @classmethod
    def _tool_flag(cls, v: object) -> object:
        # пустое значение в .env — «по умолчанию включён»; «вкл/выкл» тоже понимаем
        if v is None:
            return True
        text = str(v).strip().lower()
        return {"": True, "вкл": True, "да": True, "выкл": False, "нет": False}.get(text, v)

    def tool_enabled(self, tool: str) -> bool:
        return bool(getattr(self, f"tool_{tool}"))

    @property
    def helper(self) -> str | None:
        """Кто делает раскадровку и идеи тем: "claude", "gemini" или None (нет ключей)."""
        claude = bool(self.anthropic_api_key and self.anthropic_api_key.get_secret_value())
        gemini = bool(self.gemini_api_key and self.gemini_api_key.get_secret_value())
        choice = self.helper_llm.strip().lower()
        if choice == "claude":
            return "claude" if claude else None
        if choice == "gemini":
            return "gemini" if gemini else None
        return "claude" if claude else "gemini" if gemini else None

    @property
    def prompts_dir(self) -> Path:
        return self.home / "prompts"

    @property
    def projects_dir(self) -> Path:
        return self.home / "projects"

    @property
    def niche_dir(self) -> Path:
        return self.home / "niche"

    @property
    def music_dir(self) -> Path:
        return self.home / "music"


@lru_cache
def get_settings() -> Settings:
    # .env репозитория и .env текущей папки (см. envfile.env_files)
    return Settings(_env_file=env_files())  # type: ignore[call-arg]
