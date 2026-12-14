"""Сборка целиком: шкала → отрезки → звук → final.mp4 и папка для ручного монтажа."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from youtubum.core.project import Stage, VideoProject

from .edit import export_edit
from .ffmpeg import MontageError, probe, require_ffmpeg
from .render import (
    CHAPTERS_FILE,
    FINAL_FILE,
    AudioSettings,
    VideoSettings,
    build_voice,
    concat_segments,
    music_library,
    mux_final,
    prepare_music,
    render_segments,
)
from .timeline import Probe, Timeline, build_timeline, youtube_chapters

Progress = Callable[[str], None]


def _noop(_: str) -> None:
    pass


@dataclass
class MontageOptions:
    fps: int = 30
    width: int = 1920
    height: int = 1080
    chapter_pause: float = 0.8
    tail: float = 2.0
    jobs: int = 2
    # нет кадров совсем → тёмный фон (подбор кадров выключен)
    background: bool = False
    video: VideoSettings = field(default_factory=VideoSettings)
    audio: AudioSettings = field(default_factory=AudioSettings)


@dataclass
class MontageResult:
    timeline: Timeline
    final: Path | None = None
    edit_dir: Path | None = None
    music: list[str] = field(default_factory=list)


def plan_timeline(project: VideoProject, opts: MontageOptions, probe_fn: Probe = probe) -> Timeline:
    return build_timeline(
        project,
        probe_fn,
        fps=opts.fps,
        width=opts.width,
        height=opts.height,
        chapter_pause=opts.chapter_pause,
        tail=opts.tail,
        background=opts.background,
    )


def make_montage(
    project: VideoProject,
    opts: MontageOptions,
    *,
    music_dir: Path | None,
    music_files: list[Path] | None = None,
    final: bool = True,
    export: bool = True,
    force: bool = False,
    on_progress: Progress = _noop,
) -> MontageResult:
    """Собрать ролик (final) и/или папку для ручного монтажа (export).

    music_files — конкретные треки вместо всей папки музыки; music_dir=None и
    пустой music_files — без музыки.
    """
    require_ffmpeg()
    if final:
        project.set_stage(Stage.MONTAGE, "running")
    try:
        tl = plan_timeline(project, opts)
        for w in tl.warnings:
            on_progress(f"Внимание: {w}")
        on_progress(
            f"Шкала: {len(tl.shots)} кадров, {tl.duration / 60:.1f} мин"
            + (" (озвучка одним файлом)" if tl.whole_voiceover else "")
        )
        segments = render_segments(
            project, tl, opts.video, jobs=opts.jobs, force=force, on_progress=on_progress
        )
        on_progress("Озвучка: склейка и выравнивание громкости")
        voice = build_voice(project, tl, opts.audio)
        library = music_files if music_files is not None else music_library(music_dir or Path())
        if not library and music_files is None:
            on_progress(f"Музыка: в {music_dir} нет треков, ролик будет без музыки")
        music = prepare_music(project, tl, library, opts.audio, on_progress)
        project.path(CHAPTERS_FILE).write_text(youtube_chapters(tl), encoding="utf-8")
        result = MontageResult(tl, music=[t.file for t in project.manifest.music])

        if export:
            channels = (probe(music).channels or 2) if music else 2
            result.edit_dir = export_edit(
                project, tl, segments, voice, music, channels, opts.video.ken_burns
            )
            on_progress(f"Для ручного монтажа: {project.relative(result.edit_dir)}/")
        if final:
            on_progress("Склейка и сведение звука")
            video = project.path("render/.video.mp4")
            try:
                concat_segments(segments, video)
                result.final = mux_final(project, video, voice, music, tl)
            finally:
                video.unlink(missing_ok=True)
            project.manifest.render_file = FINAL_FILE
            project.set_stage(Stage.MONTAGE, "done")
        else:
            project.save()
        return result
    except Exception as exc:
        if final:
            project.set_stage(Stage.MONTAGE, "failed", str(exc))
        raise


__all__ = ["MontageError", "MontageOptions", "MontageResult", "make_montage", "plan_timeline"]
