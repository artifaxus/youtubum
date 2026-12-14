"""`youtubum media ...`: раскадровка глав и подбор футажей/картинок со стоков."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import httpx2 as httpx
import typer

from youtubum.core.config import Settings, get_settings
from youtubum.core.project import ProjectError, VideoProject

from .picker import MediaError, Searcher, edit_scene, fetch_media, set_local_file
from .scenes import (
    ClaudeScenePlanner,
    GeminiScenePlanner,
    SceneError,
    load_storyboard,
    plan_storyboard,
)
from .sources import (
    DEFAULT_USER_AGENT,
    PexelsSource,
    PixabaySource,
    SearchCache,
    Source,
    SourceError,
    WikimediaSource,
    make_client,
)

app = typer.Typer(
    help="Медиа: раскадровка глав (Claude) и кадры из Pexels, Pixabay, Wikimedia Commons.",
    no_args_is_help=True,
)

ERRORS = (ProjectError, SceneError, MediaError, SourceError)
KNOWN_SOURCES = ("pexels", "pixabay", "wikimedia")

ProjectArg = Annotated[str, typer.Argument(help="Папка видео или её имя в ~/.youtubum/projects")]
OnlyOpt = Annotated[
    list[int] | None,
    typer.Option("--only", "-n", help="Только эти части (можно несколько раз); переделывает их"),
]
ForceOpt = Annotated[bool, typer.Option("--force", help="Переделать всё, даже готовое")]
SourcesOpt = Annotated[
    str | None,
    typer.Option("--sources", help="Источники через запятую, например pexels,wikimedia"),
]


def _echo(msg: str) -> None:
    typer.echo(msg)


def _fail(exc: Exception) -> None:
    typer.secho(f"Ошибка: {exc}", fg=typer.colors.RED, err=True)
    raise typer.Exit(1)


def make_planner(settings: Settings) -> ClaudeScenePlanner | GeminiScenePlanner:
    """Claude, если есть его ключ, иначе Gemini (см. YOUTUBUM_HELPER_LLM)."""
    helper = settings.helper
    if helper == "gemini":
        assert settings.gemini_api_key
        return GeminiScenePlanner(
            settings.gemini_text_model,
            api_key=settings.gemini_api_key.get_secret_value(),
            effort=settings.media_effort,
        )
    if helper is None:
        raise SceneError(
            "Для раскадровки нужен ключ Claude (ANTHROPIC_API_KEY) или Gemini (GEMINI_API_KEY) "
            "в .env. Или выключите подбор кадров: `youtubum tools off media`"
        )
    assert settings.anthropic_api_key
    key = settings.anthropic_api_key.get_secret_value()
    return ClaudeScenePlanner(settings.llm_model, api_key=key, effort=settings.media_effort)


def make_sources(
    settings: Settings, project: VideoProject, names: str | None = None
) -> tuple[dict[str, Source], httpx.Client]:
    """Источники в порядке приоритета; без ключа Pexels/Pixabay пропускаются."""
    wanted = [s.strip().lower() for s in (names or settings.media_sources).split(",") if s.strip()]
    unknown = set(wanted) - set(KNOWN_SOURCES)
    if unknown:
        raise MediaError(f"Неизвестные источники: {', '.join(sorted(unknown))}")
    client = make_client(settings.http_user_agent or DEFAULT_USER_AGENT)
    common = {
        "cache": SearchCache(project.path("media/.cache/search")),
        "max_width": settings.media_max_width,
    }
    sources: dict[str, Source] = {}
    for name in wanted:
        if name == "pexels":
            if settings.pexels_api_key:
                key = settings.pexels_api_key.get_secret_value()
                sources[name] = PexelsSource(key, client, **common)
            else:
                typer.echo("Pexels пропущен: нет PEXELS_API_KEY в .env")
        elif name == "pixabay":
            if settings.pixabay_api_key:
                key = settings.pixabay_api_key.get_secret_value()
                sources[name] = PixabaySource(key, client, **common)
            else:
                typer.echo("Pixabay пропущен: нет PIXABAY_API_KEY в .env")
        else:
            sources[name] = WikimediaSource(client, **common)
    if not sources:
        raise MediaError("Не осталось ни одного источника")
    return sources, client


def _plan(project: VideoProject, settings: Settings, only, force) -> None:
    planner = make_planner(settings)
    done = plan_storyboard(
        project,
        planner,
        scene_seconds=settings.media_scene_seconds,
        words_per_minute=settings.words_per_minute,
        only=only,
        force=force,
        on_progress=_echo,
    )
    if not done:
        typer.echo("Раскадровка уже есть (--force или --only N, чтобы переделать)")
    u = planner.usage
    if u.calls:
        typer.echo(
            f"{planner.name}: {u.calls} запр., {u.input_tokens} вх. / {u.output_tokens} вых. ток."
        )


def _fetch(project: VideoProject, settings: Settings, only, force, sources: str | None) -> None:
    srcs, client = make_sources(settings, project, sources)
    searcher = Searcher(srcs, on_progress=_echo)
    try:
        report = fetch_media(
            project,
            searcher,
            client,
            only=only,
            force=force,
            on_progress=_echo,
        )
    finally:
        client.close()
    typer.echo(
        f"Скачано {report.downloaded}, оставлено {report.kept}, поисковых запросов "
        f"{report.searches}. Авторы и лицензии: media/credits.md"
    )
    if report.missing and set(srcs) <= searcher.disabled:
        # Иначе этап «успешен», а монтаж потом падает с непонятным «нет кадров»
        raise MediaError(
            "Все источники кадров выключены из-за ошибок (см. ⚠ выше): "
            "проверьте PEXELS_API_KEY и PIXABAY_API_KEY в .env и интернет"
        )
    if report.missing:
        miss = ", ".join(f"{c}.{s}" for c, s in report.missing[:20])
        more = "…" if len(report.missing) > 20 else ""
        typer.echo(
            f"Без кадра {len(report.missing)} сцен ({miss}{more}). Поменяйте запрос: "
            "`youtubum media scene <проект> ЧАСТЬ СЦЕНА --query ...` и запустите fetch ещё раз"
        )


@app.command("plan")
def cmd_plan(project: ProjectArg, only: OnlyOpt = None, force: ForceOpt = False) -> None:
    """Раскадровать главы: сцены и запросы для стоков → media/scenes.json."""
    settings = get_settings()
    try:
        _plan(VideoProject.open(project, settings.projects_dir), settings, only, force)
    except ERRORS as exc:
        _fail(exc)


@app.command("fetch")
def cmd_fetch(
    project: ProjectArg, only: OnlyOpt = None, force: ForceOpt = False, sources: SourcesOpt = None
) -> None:
    """Найти и скачать кадры для сцен; без флагов докачивает только недостающие."""
    settings = get_settings()
    try:
        _fetch(VideoProject.open(project, settings.projects_dir), settings, only, force, sources)
    except ERRORS as exc:
        _fail(exc)


@app.command("all")
def cmd_all(
    project: ProjectArg, only: OnlyOpt = None, force: ForceOpt = False, sources: SourcesOpt = None
) -> None:
    """Раскадровка и подбор кадров подряд; готовое пропускается."""
    settings = get_settings()
    try:
        p = VideoProject.open(project, settings.projects_dir)
        _plan(p, settings, only, force)
        _fetch(p, settings, only, force, sources)
    except ERRORS as exc:
        _fail(exc)


@app.command("scene")
def cmd_scene(
    project: ProjectArg,
    chapter: Annotated[int, typer.Argument(help="Номер части")],
    scene: Annotated[int, typer.Argument(help="Номер сцены (см. `media status --scenes`)")],
    query: Annotated[str | None, typer.Option("--query", "-q", help="Новый запрос (англ.)")] = None,
    kind: Annotated[str | None, typer.Option("--kind", help="video или image")] = None,
    wiki: Annotated[str | None, typer.Option("--wiki", help="Запрос для Wikimedia")] = None,
    file: Annotated[
        Path | None,
        typer.Option("--file", "-f", exists=True, dir_okay=False, help="Свой видео/фото файл"),
    ] = None,
) -> None:
    """Заменить кадр сцены: свой файл (--file), новый запрос или просто «другой»."""
    settings = get_settings()
    try:
        p = VideoProject.open(project, settings.projects_dir)
        if kind not in (None, "video", "image"):
            raise MediaError("--kind должен быть video или image")
        if file:
            item = set_local_file(p, chapter, scene, file)
            typer.echo(f"Сцена {chapter}.{scene}: {item.file}")
            return
        sc = edit_scene(p, chapter, scene, query=query, kind=kind, wiki_query=wiki)  # type: ignore[arg-type]
    except ERRORS as exc:
        _fail(exc)
    typer.echo(
        f"Сцена {chapter}.{scene}: {sc.kind}, «{sc.query}». "
        "Запустите `youtubum media fetch`, чтобы подобрать новый кадр"
    )


@app.command("status")
def cmd_status(
    project: ProjectArg,
    scenes: Annotated[bool, typer.Option("--scenes", help="Показать каждую сцену")] = False,
) -> None:
    """Сколько сцен раскадровано и сколько из них с кадром."""
    settings = get_settings()
    try:
        p = VideoProject.open(project, settings.projects_dir)
        board = load_storyboard(p)
    except ERRORS as exc:
        _fail(exc)
    m = p.manifest
    for ch in m.chapters:
        cs = board.chapter(ch.index) if board else None
        if cs is None:
            typer.echo(f"  {ch.index:>2}. {ch.title}: нет раскадровки")
            continue
        media = {i.scene: i for i in ch.media}
        videos = sum(1 for i in media.values() if i.kind == "video")
        typer.echo(
            f"  {ch.index:>2}. {ch.title}: {len(media)}/{len(cs.scenes)} сцен с кадром "
            f"(видео {videos}, фото {len(media) - videos})"
        )
        if scenes:
            for s in cs.scenes:
                item = media.get(s.n)
                got = f"{item.source} {item.file}" if item else "— нет кадра"
                typer.echo(f"      {s.n:>3} [{s.kind}] «{s.query}» → {got}")
    typer.echo(f"Этап media: {m.stages['media'].status}")
