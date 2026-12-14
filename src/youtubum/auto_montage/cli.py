"""`youtubum montage ...`: сборка ролика и материалы для ручного монтажа."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from youtubum.core.config import Settings, get_settings
from youtubum.core.project import ProjectError, VideoProject

from .ffmpeg import MontageError, require_ffmpeg
from .montage import MontageOptions, make_montage, plan_timeline
from .render import AudioSettings, VideoSettings, music_library
from .timeline import timecode

app = typer.Typer(
    help="Монтаж: озвучка + кадры + фоновая музыка → MP4 (FFmpeg) и проекты для ручной правки.",
    no_args_is_help=True,
)

ERRORS = (ProjectError, MontageError)

ProjectArg = Annotated[str, typer.Argument(help="Папка видео или её имя в ~/.youtubum/projects")]
MusicOpt = Annotated[
    list[Path] | None,
    typer.Option("--music", "-m", exists=True, dir_okay=False,
                 help="Этот трек вместо папки музыки (можно несколько раз)"),
]  # fmt: skip
NoMusicOpt = Annotated[bool, typer.Option("--no-music", help="Без фоновой музыки")]
ForceOpt = Annotated[bool, typer.Option("--force", help="Перерендерить все кадры заново")]
JobsOpt = Annotated[int | None, typer.Option("--jobs", "-j", help="Кадров параллельно")]


def _echo(msg: str) -> None:
    typer.echo(msg)


def _fail(exc: Exception) -> None:
    typer.secho(f"Ошибка: {exc}", fg=typer.colors.RED, err=True)
    raise typer.Exit(1)


def make_options(settings: Settings, jobs: int | None = None) -> MontageOptions:
    return MontageOptions(
        fps=settings.montage_fps,
        width=settings.montage_width,
        height=settings.montage_height,
        chapter_pause=settings.montage_chapter_pause,
        tail=settings.montage_tail,
        jobs=jobs or settings.montage_jobs,
        background=not settings.tool_media,
        video=VideoSettings(
            crf=settings.montage_crf,
            preset=settings.montage_preset,
            ken_burns=settings.montage_ken_burns,
        ),
        audio=AudioSettings(music_db=settings.montage_music_db),
    )


def _run(project: str, *, final: bool, export: bool, music, no_music, force, jobs) -> None:
    settings = get_settings()
    try:
        p = VideoProject.open(project, settings.projects_dir)
        result = make_montage(
            p,
            make_options(settings, jobs),
            music_dir=None if no_music else settings.music_dir,
            music_files=[] if no_music else music,
            final=final,
            export=export,
            force=force,
            on_progress=_echo,
        )
    except ERRORS as exc:
        _fail(exc)
    if result.final:
        typer.echo(f"Готово: {result.final}")
    if result.edit_dir:
        typer.echo(f"Монтажные проекты и дорожки: {result.edit_dir} (см. README.txt)")
    typer.echo("Таймкоды глав для описания: render/youtube-chapters.txt")


@app.command("render")
def cmd_render(
    project: ProjectArg,
    music: MusicOpt = None,
    no_music: NoMusicOpt = False,
    no_export: Annotated[
        bool, typer.Option("--no-export", help="Только MP4, без папки для ручного монтажа")
    ] = False,
    force: ForceOpt = False,
    jobs: JobsOpt = None,
) -> None:
    """Собрать ролик render/final.mp4 и папку render/edit/ для ручной правки."""
    _run(project, final=True, export=not no_export, music=music, no_music=no_music,
         force=force, jobs=jobs)  # fmt: skip


@app.command("export")
def cmd_export(
    project: ProjectArg,
    music: MusicOpt = None,
    no_music: NoMusicOpt = False,
    force: ForceOpt = False,
    jobs: JobsOpt = None,
) -> None:
    """Только материалы для ручного монтажа (CapCut, Premiere Pro, DaVinci Resolve), без MP4."""
    _run(project, final=False, export=True, music=music, no_music=no_music,
         force=force, jobs=jobs)  # fmt: skip


@app.command("plan")
def cmd_plan(
    project: ProjectArg,
    shots: Annotated[bool, typer.Option("--shots", help="Показать каждый кадр")] = False,
) -> None:
    """Показать монтажный лист без рендера: длительность, главы, кадры, проблемы."""
    settings = get_settings()
    try:
        require_ffmpeg()
        p = VideoProject.open(project, settings.projects_dir)
        tl = plan_timeline(p, make_options(settings))
    except ERRORS as exc:
        _fail(exc)
    voice = "одним файлом" if tl.whole_voiceover else f"по главам ({len(tl.voice)})"
    typer.echo(f"Длительность {timecode(tl.duration)}, озвучка {voice}, кадров {len(tl.shots)}")
    loops = sum(s.loops for s in tl.shots)
    images = sum(s.kind == "image" for s in tl.shots)
    typer.echo(f"Картинок {images}, футажей по кругу {loops}")
    for span in tl.chapters:
        n = sum(1 for s in tl.shots if s.chapter == span.index)
        typer.echo(f"  {timecode(span.start)}  {span.index:>2}. {span.title} — {n} кадров")
    if shots:
        for s in tl.shots:
            extra = " (по кругу)" if s.loops else ""
            typer.echo(
                f"  {s.n:>4}  {timecode(s.start / tl.fps, tl.fps)}  "
                f"{s.frames / tl.fps:5.1f} с  {s.file}{extra}"
            )
    for w in tl.warnings:
        typer.secho(f"Внимание: {w}", fg=typer.colors.YELLOW)
    tracks = music_library(settings.music_dir)
    typer.echo(f"Музыка: {len(tracks)} треков в {settings.music_dir}")
