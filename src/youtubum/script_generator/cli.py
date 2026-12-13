"""`youtubum script ...`: план, главы, озвучка."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from youtubum.core.config import Settings, get_settings
from youtubum.core.project import ProjectError, Stage, VideoProject
from youtubum.core.prompts import PromptError, PromptRegistry

from .llm import ClaudeWriter, LLMError, Usage
from .script import ScriptError, generate_plan, write_chapters
from .tts import GeminiSpeaker, TTSError, voice_chapters

app = typer.Typer(
    help="Сценарий: план → главы (Claude) → озвучка (Gemini TTS).", no_args_is_help=True
)

ERRORS = (ProjectError, PromptError, ScriptError, LLMError, TTSError)

ProjectArg = Annotated[str, typer.Argument(help="Папка видео или её имя в ~/.youtubum/projects")]
OnlyOpt = Annotated[
    list[int] | None,
    typer.Option("--only", "-n", help="Только эти части (можно несколько раз); переделывает их"),
]
ForceOpt = Annotated[bool, typer.Option("--force", help="Переделать всё, даже готовое")]


def _echo(msg: str) -> None:
    typer.echo(msg)


def _fail(exc: Exception) -> None:
    typer.secho(f"Ошибка: {exc}", fg=typer.colors.RED, err=True)
    raise typer.Exit(1)


def open_project(ref: str, settings: Settings) -> VideoProject:
    path = Path(ref).expanduser()
    if not (path / "project.json").is_file():
        path = settings.projects_dir / ref
    return VideoProject.load(path)


def make_writer(settings: Settings, model: str | None = None) -> ClaudeWriter:
    key = settings.anthropic_api_key.get_secret_value() if settings.anthropic_api_key else None
    return ClaudeWriter(model=model or settings.llm_model, api_key=key, effort=settings.llm_effort)


def make_speaker(settings: Settings, voice: str | None = None) -> GeminiSpeaker:
    if not settings.gemini_api_key:
        raise TTSError("Не задан GEMINI_API_KEY в .env")
    return GeminiSpeaker(
        model=settings.tts_model,
        voice=voice or settings.tts_voice,
        api_key=settings.gemini_api_key.get_secret_value(),
        style=settings.tts_style,
    )


def _usage(usage: Usage) -> None:
    if usage.calls:
        typer.echo(
            f"Claude: {usage.calls} запр., {usage.input_tokens} входных и "
            f"{usage.output_tokens} выходных токенов"
        )


@app.command("plan")
def cmd_plan(
    project: ProjectArg,
    plan_prompt: Annotated[
        str | None, typer.Option("--plan", help="id промпта плана, если не задан в проекте")
    ] = None,
    reparse: Annotated[
        bool, typer.Option("--reparse", help="Не генерировать, а заново разобрать script/plan.md")
    ] = False,
) -> None:
    """Сгенерировать план по промпту плана и разбить его на части."""
    settings = get_settings()
    try:
        p = open_project(project, settings)
        writer = make_writer(settings, p.manifest.llm_model)
        chapters = generate_plan(
            p,
            PromptRegistry(settings.prompts_dir),
            writer,
            words_per_minute=settings.words_per_minute,
            plan_prompt_id=plan_prompt,
            reparse=reparse,
            on_progress=_echo,
        )
    except ERRORS as exc:
        _fail(exc)
    for c in chapters:
        typer.echo(f"  {c.index:>2}. [{c.weight}] {c.title} — {c.target_minutes:g} мин")
    _usage(writer.usage)


@app.command("chapters")
def cmd_chapters(project: ProjectArg, only: OnlyOpt = None, force: ForceOpt = False) -> None:
    """Написать главы по промпту главы, связанному с промптом плана."""
    settings = get_settings()
    try:
        p = open_project(project, settings)
        writer = make_writer(settings, p.manifest.llm_model)
        write_chapters(
            p,
            PromptRegistry(settings.prompts_dir),
            writer,
            only=only,
            force=force,
            on_progress=_echo,
        )
    except ERRORS as exc:
        _fail(exc)
    _usage(writer.usage)


@app.command("voice")
def cmd_voice(
    project: ProjectArg,
    only: OnlyOpt = None,
    force: ForceOpt = False,
    voice: Annotated[str | None, typer.Option(help="Голос вместо заданного в настройках")] = None,
) -> None:
    """Озвучить главы через Gemini TTS."""
    settings = get_settings()
    try:
        p = open_project(project, settings)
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


@app.command("all")
def cmd_all(
    project: ProjectArg,
    plan_prompt: Annotated[str | None, typer.Option("--plan", help="id промпта плана")] = None,
    no_voice: Annotated[bool, typer.Option("--no-voice", help="Без озвучки")] = False,
) -> None:
    """План → главы → озвучка одной командой (готовые этапы пропускаются)."""
    settings = get_settings()
    try:
        p = open_project(project, settings)
        registry = PromptRegistry(settings.prompts_dir)
        writer = make_writer(settings, p.manifest.llm_model)
        if p.stage(Stage.PLAN).status == "done" and p.manifest.chapters and not plan_prompt:
            typer.echo("План уже есть — пропускаю")
        else:
            generate_plan(
                p,
                registry,
                writer,
                words_per_minute=settings.words_per_minute,
                plan_prompt_id=plan_prompt,
                on_progress=_echo,
            )
        write_chapters(p, registry, writer, on_progress=_echo)
        _usage(writer.usage)
        if not no_voice:
            speaker = make_speaker(settings, p.manifest.tts_voice)
            p.manifest.tts_model = speaker.model
            voice_chapters(
                p,
                speaker,
                chunk_chars=settings.tts_chunk_chars,
                style=settings.tts_style,
                on_progress=_echo,
            )
    except ERRORS as exc:
        _fail(exc)
    typer.echo(f"Готово: {p.root}")
