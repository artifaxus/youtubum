"""Папка видео: единственный канал обмена данными между модулями.

Структура:

    <projects>/<slug>/
        project.json   — манифест (схема ниже), его пишет только этот модуль
        script/        — план и тексты глав (script-generator)
        media/         — футажи и картинки (media-picker)
        audio/         — озвучка (voiceover) и музыка (auto-montage)
        render/        — готовое видео (auto-montage)

Модули никогда не вызывают друг друга напрямую: каждый читает project.json,
делает свой этап, кладёт файлы в свою подпапку и отмечает этап в манифесте.
Пути внутри манифеста всегда относительные (от корня папки видео), чтобы
папку можно было переносить между компьютерами.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import unicodedata
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

SCHEMA_VERSION = 1
MANIFEST_NAME = "project.json"
SUBDIRS = ("script", "media", "audio", "render")


def _now() -> datetime:
    return datetime.now(UTC)


class Stage(StrEnum):
    """Этапы конвейера в порядке выполнения."""

    NICHE = "niche"  # niche-analyzer: выбор темы
    PLAN = "plan"  # script-generator: план по промпту плана
    SCRIPT = "script"  # script-generator: тексты глав
    VOICE = "voice"  # voiceover: озвучка глав (Gemini TTS) или готовый аудиофайл
    MEDIA = "media"  # media-picker: футажи под главы
    MONTAGE = "montage"  # auto-montage: сборка ролика


StageStatus = Literal["pending", "running", "done", "failed", "skipped"]


class StageState(BaseModel):
    status: StageStatus = "pending"
    updated_at: datetime | None = None
    error: str | None = None


ChapterWeight = Literal["core", "important", "service"]
"""Значимость части из плана: ядро / важный блок / короткий служебный блок."""


class MediaItem(BaseModel):
    """Один кадр главы: футаж или картинка на отрезок закадрового текста.

    start/end — доли главы от 0 до 1 (по словам текста), а не секунды: монтаж
    умножает их на длительность озвучки главы. Кадры идут по порядку сцен и
    покрывают главу без промежутков; сцена без найденного кадра в список не
    попадает, и монтаж растягивает соседний кадр.
    """

    file: str  # путь относительно папки видео, например media/ch01_003.mp4
    kind: Literal["video", "image"]
    source: Literal["pexels", "pixabay", "wikimedia", "local"]
    source_url: str | None = None  # страница файла на стоке
    source_id: str | None = None  # id на стоке: чтобы не брать один кадр дважды
    author: str | None = None
    license: str | None = None
    duration: float | None = None  # секунды, для видео
    width: int | None = None
    height: int | None = None
    query: str | None = None  # по какому запросу найдено
    scene: int | None = None  # номер сцены в media/scenes.json
    start: float | None = None  # доля главы, 0..1
    end: float | None = None


class Chapter(BaseModel):
    index: int  # с 1
    title: str
    weight: ChapterWeight | None = None
    target_minutes: float | None = None
    target_words: int | None = None
    brief: str | None = None  # описание части из плана (вопрос, вывод, функция)
    script_file: str | None = None  # script/ch01.md
    audio_file: str | None = None  # audio/ch01.wav
    audio_duration: float | None = None  # секунды
    audio_source: Literal["tts", "imported"] | None = None  # сгенерирована или загружена
    media: list[MediaItem] = Field(default_factory=list)


class MusicTrack(BaseModel):
    file: str
    source: str
    title: str | None = None
    author: str | None = None
    license: str | None = None


class ProjectManifest(BaseModel):
    schema_version: int = SCHEMA_VERSION
    id: str
    title: str
    topic: str
    created_at: datetime = Field(default_factory=_now)
    updated_at: datetime = Field(default_factory=_now)

    target_minutes: int | None = None
    plan_prompt_id: str | None = None
    chapter_prompt_id: str | None = None

    llm_model: str | None = None
    tts_model: str | None = None
    tts_voice: str | None = None

    stages: dict[Stage, StageState] = Field(
        default_factory=lambda: {s: StageState() for s in Stage}
    )
    plan_file: str | None = None  # script/plan.md
    # Готовая озвучка всего ролика одним файлом (загружена пользователем);
    # если задана, монтаж берёт её вместо озвучки по главам.
    voiceover_file: str | None = None  # audio/voiceover.mp3
    voiceover_duration: float | None = None  # секунды
    chapters: list[Chapter] = Field(default_factory=list)
    music: list[MusicTrack] = Field(default_factory=list)
    render_file: str | None = None  # render/final.mp4

    notes: dict[str, str] = Field(default_factory=dict)


class ProjectError(Exception):
    pass


_SLUG_RE = re.compile(r"[^a-z0-9а-яё]+")


def slugify(text: str, max_len: int = 48) -> str:
    text = unicodedata.normalize("NFKC", text).lower()
    slug = _SLUG_RE.sub("-", text).strip("-")
    return slug[:max_len].rstrip("-") or "video"


class VideoProject:
    """Обёртка над папкой видео. Создание, загрузка, атомарное сохранение."""

    def __init__(self, root: Path, manifest: ProjectManifest):
        self.root = root
        self.manifest = manifest

    # --- создание и загрузка -------------------------------------------------

    @classmethod
    def create(
        cls,
        projects_dir: Path,
        title: str,
        topic: str | None = None,
        slug: str | None = None,
        **fields: object,
    ) -> VideoProject:
        base = slug or f"{datetime.now():%Y%m%d}-{slugify(title)}"
        root = projects_dir / base
        n = 2
        while root.exists():
            root = projects_dir / f"{base}-{n}"
            n += 1
        root.mkdir(parents=True)
        for sub in SUBDIRS:
            (root / sub).mkdir()
        manifest = ProjectManifest(id=root.name, title=title, topic=topic or title, **fields)
        project = cls(root, manifest)
        project.save()
        return project

    @classmethod
    def load(cls, root: Path) -> VideoProject:
        path = root / MANIFEST_NAME
        if not path.is_file():
            raise ProjectError(f"Не найден {MANIFEST_NAME} в {root}")
        data = json.loads(path.read_text(encoding="utf-8"))
        version = data.get("schema_version")
        if version != SCHEMA_VERSION:
            raise ProjectError(
                f"{path}: версия схемы {version}, а этот YouTubum понимает {SCHEMA_VERSION}"
            )
        return cls(root, ProjectManifest.model_validate(data))

    @classmethod
    def open(cls, ref: str | Path, projects_dir: Path) -> VideoProject:
        """Открыть по пути к папке видео или по её имени в projects_dir."""
        path = Path(ref).expanduser()
        if not (path / MANIFEST_NAME).is_file():
            path = projects_dir / str(ref)
        return cls.load(path)

    @staticmethod
    def list(projects_dir: Path) -> list[Path]:
        if not projects_dir.is_dir():
            return []
        return sorted(p for p in projects_dir.iterdir() if (p / MANIFEST_NAME).is_file())

    # --- сохранение -----------------------------------------------------------

    def save(self) -> None:
        self.manifest.updated_at = _now()
        payload = self.manifest.model_dump_json(indent=2)
        fd, tmp = tempfile.mkstemp(dir=self.root, prefix=".project.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(payload)
                f.write("\n")
            os.replace(tmp, self.root / MANIFEST_NAME)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise

    # --- помощники для модулей -----------------------------------------------

    def path(self, relative: str) -> Path:
        """Абсолютный путь к файлу из манифеста; не даёт выйти за папку видео."""
        p = (self.root / relative).resolve()
        if not p.is_relative_to(self.root.resolve()):
            raise ProjectError(f"Путь {relative!r} выходит за папку видео")
        return p

    def relative(self, path: Path) -> str:
        return path.resolve().relative_to(self.root.resolve()).as_posix()

    def set_stage(self, stage: Stage, status: StageStatus, error: str | None = None) -> None:
        self.manifest.stages[stage] = StageState(status=status, updated_at=_now(), error=error)
        self.save()

    def stage(self, stage: Stage) -> StageState:
        return self.manifest.stages.setdefault(stage, StageState())


def mark_user_topic(project: VideoProject) -> None:
    """Тему задал человек, а не анализ ниш: этап niche пропускается."""
    project.manifest.notes["topic_source"] = "user"
    if project.stage(Stage.NICHE).status != "done":
        project.set_stage(Stage.NICHE, "skipped")
    else:
        project.save()
