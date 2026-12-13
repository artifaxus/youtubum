"""Настройки из переменных окружения и файла .env."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_LLM_MODEL = "claude-sonnet-5-5"
DEFAULT_TTS_MODEL = "gemini-3.8-flash-tts"
DEFAULT_TTS_VOICE = "Iapetus"
DEFAULT_WORDS_PER_MINUTE = 130  # темп спокойного русского дикторского чтения


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    home: Path = Field(default=Path("~/.youtubum"), alias="YOUTUBUM_HOME")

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

    anthropic_api_key: SecretStr | None = Field(default=None, alias="ANTHROPIC_API_KEY")
    gemini_api_key: SecretStr | None = Field(default=None, alias="GEMINI_API_KEY")
    pexels_api_key: SecretStr | None = Field(default=None, alias="PEXELS_API_KEY")
    pixabay_api_key: SecretStr | None = Field(default=None, alias="PIXABAY_API_KEY")
    youtube_api_key: SecretStr | None = Field(default=None, alias="YOUTUBE_API_KEY")
    telegram_bot_token: SecretStr | None = Field(default=None, alias="TELEGRAM_BOT_TOKEN")
    telegram_allowed_users: str = Field(default="", alias="TELEGRAM_ALLOWED_USERS")

    @field_validator("home")
    @classmethod
    def _expand(cls, v: Path) -> Path:
        return v.expanduser()

    @property
    def prompts_dir(self) -> Path:
        return self.home / "prompts"

    @property
    def projects_dir(self) -> Path:
        return self.home / "projects"

    @property
    def music_dir(self) -> Path:
        return self.home / "music"


@lru_cache
def get_settings() -> Settings:
    return Settings()
