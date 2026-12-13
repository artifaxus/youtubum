"""`youtubum voice ...`: генерация озвучки и загрузка готового аудио."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from youtubum.core.config import Settings, get_settings
from youtubum.core.project import ProjectError, VideoProject

from .importer import AUDIO_EXTENSIONS, import_voiceover, remove_voiceover
from .tts import GeminiSpeaker, VoiceError, voice_chapters

app = typer.Typer(
    help="Озвучка: Gemini TTS по текстам глав или готовый аудиофайл.", no_args_is_help=True
)

ERRORS = (ProjectError, VoiceError)

ProjectArg = Annotated[str, typer.Argument(help="Папка видео или её имя в ~/.youtubum/projects")]


def _echo(msg: str) -> None:
    typer.echo(msg)


def _fail(exc: Exception) -> None:
    typer.secho(f"Ошибка: {exc}", fg=typer.colors.RED, err=True)
    raise typer.Exit(1)


def make_speaker(settings: Settings, voice: str | None = None) -> GeminiSpeaker:
    if not settings.gemini_api_key:
        raise VoiceError("Не задан GEMINI_API_KEY в .env")
    return GeminiSpeaker(
        model=settings.tts_model,
        voice=voice or settings.tts_voice,
        api_key=settings.gemini_api_key.get_secret_value(),
        style=settings.tts_style,
    )


@app.command("generate")
def cmd_generate(
    project: ProjectArg,
    only: Annotated[
        list[int] | None,
        typer.Option("--only", "-n", help="Только эти части (можно повторять); переделывает их"),
    ] = None,
    force: Annotated[bool, typer.Option("--force", help="Переозвучить всё, даже готовое")] = False,
    voice: Annotated[str | None, typer.Option(help="Голос вместо заданного в настройках")] = None,
) -> None:
    """Озвучить главы сценария через Gemini TTS."""
    settings = get_settings()
    try:
        p = VideoProject.open(project, settings.projects_dir)
        speaker = make_speaker(settings, voice or p.manifest.tts_voice)
        p.manifest.tts_model = speaker.model
        voice_chapters(
            p,
            speaker,
            chunk_chars=settings.tts_chunk_chars,
            style=settings.tts_style,
            only=only,
            force=force,
            on_progress=_echo,
        )
    except ERRORS as exc:
        _fail(exc)
    total = sum(c.audio_duration or 0 for c in p.manifest.chapters)
    typer.echo(f"Озвучка: {total / 60:.1f} мин всего")


@app.command("import")
def cmd_import(
    project: ProjectArg,
    file: Annotated[
        Path,
        typer.Argument(
            exists=True, dir_okay=False, help=f"Аудио: {', '.join(sorted(AUDIO_EXTENSIONS))}"
        ),
    ],
    chapter: Annotated[
        int | None,
        typer.Option("--chapter", "-n", help="Номер части; без него — озвучка всего ролика"),
    ] = None,
) -> None:
    """Загрузить готовую озвучку: одной части (--chapter N) или всего ролика."""
    settings = get_settings()
    try:
        p = VideoProject.open(project, settings.projects_dir)
        duration = import_voiceover(p, file, chapter)
    except ERRORS as exc:
        _fail(exc)
    what = f"части {chapter}" if chapter else "всего ролика"
    typer.echo(f"Загружена озвучка {what}: {duration / 60:.1f} мин")


@app.command("unimport")
def cmd_unimport(project: ProjectArg) -> None:
    """Убрать загруженную озвучку всего ролика и вернуться к озвучке по главам."""
    settings = get_settings()
    try:
        remove_voiceover(VideoProject.open(project, settings.projects_dir))
    except ERRORS as exc:
        _fail(exc)
    typer.echo("Озвучка всего ролика убрана")


@app.command("status")
def cmd_status(project: ProjectArg) -> None:
    """Показать, что озвучено: по главам и целиком."""
    settings = get_settings()
    try:
        m = VideoProject.open(project, settings.projects_dir).manifest
    except ERRORS as exc:
        _fail(exc)
    if m.voiceover_file:
        typer.echo(f"Весь ролик: {m.voiceover_file} ({(m.voiceover_duration or 0) / 60:.1f} мин)")
    for c in m.chapters:
        if c.audio_file:
            src = "загружена" if c.audio_source == "imported" else "TTS"
            typer.echo(f"  {c.index:>2}. {c.title}: {c.audio_duration or 0:.0f} с ({src})")
        else:
            typer.echo(f"  {c.index:>2}. {c.title}: нет озвучки")
    typer.echo(f"Этап voice: {m.stages['voice'].status}")
