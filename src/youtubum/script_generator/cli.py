"""`youtubum script ...`: план и главы сценария. Озвучка — отдельный модуль voiceover."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Annotated

import typer

from youtubum.core.config import Settings, get_settings
from youtubum.core.project import ProjectError, Stage, VideoProject
from youtubum.core.prompts import PromptError, PromptRegistry

from .importer import SCRIPT_EXTENSIONS, import_script, read_script_file
from .llm import ClaudeWriter, LLMError, Usage
from .script import ScriptError, generate_plan, write_chapters

app = typer.Typer(help="Сценарий: план → главы (Claude).", no_args_is_help=True)

ERRORS = (ProjectError, PromptError, ScriptError, LLMError)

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
    return VideoProject.open(ref, settings.projects_dir)


def make_writer(settings: Settings, model: str | None = None) -> ClaudeWriter:
    key = settings.anthropic_api_key.get_secret_value() if settings.anthropic_api_key else None
    return ClaudeWriter(model=model or settings.llm_model, api_key=key, effort=settings.llm_effort)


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


@app.command("all")
def cmd_all(
    project: ProjectArg,
    plan_prompt: Annotated[str | None, typer.Option("--plan", help="id промпта плана")] = None,
) -> None:
    """План → главы одной командой (готовый план и главы пропускаются)."""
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
    except ERRORS as exc:
        _fail(exc)
    _usage(writer.usage)
    typer.echo(f"Сценарий готов: {p.root / 'script'}")


@app.command("import")
def cmd_import(
    project: ProjectArg,
    file: Annotated[
        str,
        typer.Argument(
            help=f"Готовый сценарий: {', '.join(sorted(SCRIPT_EXTENSIONS))}; «-» — со stdin"
        ),
    ],
    force: Annotated[
        bool, typer.Option("--force", help="Заменить уже существующий сценарий")
    ] = False,
) -> None:
    """Загрузить готовый сценарий вместо генерации; части — по заголовкам «Часть N» или #."""
    settings = get_settings()
    try:
        p = open_project(project, settings)
        if file == "-":
            text = sys.stdin.read()
        else:
            path = Path(file).expanduser()
            if not path.is_file():
                raise ScriptError(f"Нет файла {path}")
            text = read_script_file(path)
        chapters = import_script(p, text, words_per_minute=settings.words_per_minute, force=force)
    except ERRORS as exc:
        _fail(exc)
    for c in chapters:
        typer.echo(f"  {c.index:>2}. {c.title} — {c.target_words} слов")
    total = sum(c.target_words or 0 for c in chapters)
    typer.echo(f"Сценарий загружен — частей: {len(chapters)}, слов: {total}")
