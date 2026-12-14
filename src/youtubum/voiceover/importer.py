"""Загрузка готовой озвучки вместо генерации.

Два варианта:
- файл на одну главу  → audio/chNN.<расширение>, chapters[N].audio_file;
- файл на весь ролик  → audio/voiceover.<расширение>, manifest.voiceover_file
  (работает и без сценария: план и главы для этого не нужны).

Файл копируется как есть, без перекодирования, чтобы не терять качество:
монтаж на FFmpeg читает любой из поддерживаемых форматов. Длительность
берётся из WAV напрямую, для остальных форматов — через ffprobe.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import wave
from pathlib import Path

from youtubum.core.project import Stage, VideoProject

from .tts import VoiceError, voice_complete

AUDIO_EXTENSIONS = frozenset({".wav", ".mp3", ".m4a", ".aac", ".ogg", ".opus", ".flac"})
VOICEOVER_STEM = "voiceover"


def audio_duration(path: Path) -> float:
    """Длительность аудио в секундах."""
    if path.suffix.lower() == ".wav":
        try:
            with wave.open(str(path)) as w:
                return w.getnframes() / w.getframerate()
        except (wave.Error, EOFError):
            pass  # например, WAV с float-сэмплами — пусть разбирается ffprobe
    if not shutil.which("ffprobe"):
        raise VoiceError(
            f"Чтобы прочитать {path.suffix}, нужен ffprobe (входит в FFmpeg): установите FFmpeg"
        )
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
        capture_output=True,
        text=True,
        # ffmpeg пишет UTF-8; без этого Windows читает вывод в cp1251/cp1252 и падает
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    try:
        duration = float(json.loads(result.stdout)["format"]["duration"])
    except (ValueError, KeyError, TypeError) as exc:
        raise VoiceError(
            f"Не удалось прочитать аудиофайл {path.name}: {result.stderr.strip()}"
        ) from exc
    if duration <= 0:
        raise VoiceError(f"Аудиофайл {path.name} пустой")
    return duration


def _copy_into(project: VideoProject, src: Path, stem: str) -> tuple[str, float]:
    ext = src.suffix.lower()
    if ext not in AUDIO_EXTENSIONS:
        raise VoiceError(
            f"Формат {ext or 'без расширения'} не поддерживается: "
            f"нужен один из {', '.join(sorted(AUDIO_EXTENSIONS))}"
        )
    duration = audio_duration(src)  # заодно проверяем, что файл читается
    audio_dir = project.path("audio")
    audio_dir.mkdir(exist_ok=True)
    for old in audio_dir.glob(f"{stem}.*"):  # прежняя версия в другом формате
        old.unlink()
    rel = f"audio/{stem}{ext}"
    shutil.copyfile(src, project.path(rel))
    return rel, round(duration, 2)


def import_voiceover(project: VideoProject, src: Path, chapter: int | None = None) -> float:
    """Загрузить готовую озвучку главы (chapter=N) или всего ролика. Возвращает длительность."""
    if not src.is_file():
        raise VoiceError(f"Файл {src} не найден")
    m = project.manifest
    if chapter is None:
        rel, duration = _copy_into(project, src, VOICEOVER_STEM)
        m.voiceover_file = rel
        m.voiceover_duration = duration
    else:
        ch = next((c for c in m.chapters if c.index == chapter), None)
        if ch is None:
            raise VoiceError(
                f"В проекте нет части №{chapter}"
                + ("" if m.chapters else ": сначала сделайте план (`youtubum script plan`)")
            )
        rel, duration = _copy_into(project, src, f"ch{chapter:02d}")
        ch.audio_file = rel
        ch.audio_duration = duration
        ch.audio_source = "imported"
    project.set_stage(Stage.VOICE, "done" if voice_complete(project) else "pending")
    return duration


def remove_voiceover(project: VideoProject) -> None:
    """Убрать загруженную озвучку всего ролика (вернуться к озвучке по главам)."""
    m = project.manifest
    if m.voiceover_file:
        project.path(m.voiceover_file).unlink(missing_ok=True)
    m.voiceover_file = None
    m.voiceover_duration = None
    project.set_stage(Stage.VOICE, "done" if voice_complete(project) else "pending")
