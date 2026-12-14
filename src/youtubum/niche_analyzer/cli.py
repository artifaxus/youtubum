"""`youtubum niche ...`: поиск и оценка тем по YouTube Data API."""

from __future__ import annotations

from typing import Annotated

import typer

from youtubum.core.config import Settings, get_settings
from youtubum.core.project import ProjectError, VideoProject

from .analyzer import (
    NicheError,
    NicheReport,
    apply_topic,
    candidate_details,
    check_topic,
    estimate_cost,
    find_topics,
    list_reports,
    load_report,
    report_json,
    report_summary,
    save_report,
)
from .ideas import ClaudeIdeaWriter, GeminiIdeaWriter, IdeaWriter
from .youtube import (
    DAILY_QUOTA,
    QuotaTracker,
    ResponseCache,
    YouTubeAPI,
    YouTubeError,
    reset_time,
    suggest,
)

app = typer.Typer(
    help="Анализ ниш: темы для роликов по данным YouTube (просмотры, конкуренция).",
    no_args_is_help=True,
)

ERRORS = (NicheError, YouTubeError, ProjectError)

RegionOpt = Annotated[str | None, typer.Option("--region", help="Регион выдачи, например RU")]
LangOpt = Annotated[str | None, typer.Option("--lang", help="Язык выдачи, например ru")]
JsonOpt = Annotated[bool, typer.Option("--json", help="Вывести отчёт в JSON")]


def _fail(exc: Exception) -> None:
    typer.secho(f"Ошибка: {exc}", fg=typer.colors.RED, err=True)
    raise typer.Exit(1)


def quota_tracker(settings: Settings) -> QuotaTracker:
    return QuotaTracker(settings.niche_dir / "quota.json", settings.niche_daily_quota)


def make_client(settings: Settings):
    from youtubum.media_picker.sources import DEFAULT_USER_AGENT
    from youtubum.media_picker.sources import make_client as _make

    return _make(settings.http_user_agent or DEFAULT_USER_AGENT)


def make_api(settings: Settings, client=None) -> YouTubeAPI:
    if not settings.youtube_api_key:
        raise NicheError(
            "Не задан YOUTUBE_API_KEY в .env (ключ YouTube Data API v3 из Google Cloud Console)"
        )
    return YouTubeAPI(
        settings.youtube_api_key.get_secret_value(),
        client or make_client(settings),
        cache=ResponseCache(settings.niche_dir / "cache"),
        quota=quota_tracker(settings),
    )


def make_writer(settings: Settings) -> IdeaWriter | None:
    """Claude или Gemini для подбора тем; без ключей — None (темы из подсказок поиска)."""
    helper = settings.helper
    if helper is None:
        return None
    if helper == "gemini":
        assert settings.gemini_api_key
        return GeminiIdeaWriter(
            settings.gemini_text_model,
            api_key=settings.gemini_api_key.get_secret_value(),
            effort=settings.niche_effort,
        )
    assert settings.anthropic_api_key
    return ClaudeIdeaWriter(
        settings.llm_model,
        api_key=settings.anthropic_api_key.get_secret_value(),
        effort=settings.niche_effort,
    )


def run_find(
    settings: Settings,
    niche: str,
    *,
    count: int | None = None,
    region: str | None = None,
    language: str | None = None,
    exclude: list[str] | None = None,
    progress=None,
) -> NicheReport:
    """Весь `niche find` без вывода: его же вызывает бот."""
    api = make_api(settings)
    language = language or settings.niche_language
    hints = suggest(api.client, niche, language) if settings.niche_suggest else []
    report = find_topics(
        api,
        niche,
        writer=make_writer(settings),
        suggestions=hints,
        count=count or settings.niche_topics,
        region=region or settings.niche_region,
        language=language,
        exclude=exclude,
        progress=progress or (lambda _: None),
    )
    save_report(report, settings.home)
    return report


@app.command("find")
def find(
    niche: Annotated[str, typer.Argument(help="Ниша или направление: «космос», «история России»")],
    count: Annotated[
        int | None, typer.Option("--count", "-n", help="Сколько тем предложить и проверить")
    ] = None,
    region: RegionOpt = None,
    lang: LangOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Предложить темы в нише и оценить каждую по YouTube."""
    settings = get_settings()
    n = count or settings.niche_topics
    tracker = quota_tracker(settings)
    typer.echo(
        f"Квота YouTube: осталось {tracker.remaining} из {tracker.limit}; "
        f"этот поиск — до {estimate_cost(n)} ед. (кэш за сутки бесплатен)",
        err=True,
    )
    try:
        report = run_find(
            settings, niche, count=n, region=region, language=lang,
            progress=lambda msg: typer.echo(msg, err=True),
        )  # fmt: skip
    except ERRORS as exc:
        _fail(exc)
    typer.echo(report_json(report) if as_json else report_summary(report))
    if not as_json:
        typer.echo(
            f"\nПодробно: youtubum niche show {report.id}\n"
            f"Взять тему: youtubum niche pick {report.id} <номер> --new [--plan plan-45]"
        )


@app.command("check")
def check(
    topic: Annotated[str, typer.Argument(help="Своя тема ролика")],
    query: Annotated[
        str | None, typer.Option("--query", "-q", help="Поисковый запрос, если не равен теме")
    ] = None,
    region: RegionOpt = None,
    lang: LangOpt = None,
    as_json: JsonOpt = False,
) -> None:
    """Оценить одну свою тему (≈102 единицы квоты)."""
    settings = get_settings()
    try:
        report = check_topic(
            make_api(settings), topic, query=query,
            region=region or settings.niche_region, language=lang or settings.niche_language,
        )  # fmt: skip
        save_report(report, settings.home)
    except ERRORS as exc:
        _fail(exc)
    typer.echo(report_json(report) if as_json else candidate_details(report.candidates[0]))
    if not as_json:
        typer.echo(f"\nОтчёт: {report.id}")


@app.command("list")
def list_cmd() -> None:
    """Сохранённые отчёты, новые сверху."""
    files = list_reports(get_settings().home)
    if not files:
        typer.echo("Отчётов пока нет: youtubum niche find <ниша>")
    for path in files[:30]:
        try:
            r = NicheReport.model_validate_json(path.read_text(encoding="utf-8"))
        except ValueError:
            continue
        best = max((c.score for c in r.candidates), default=-1)
        typer.echo(f"{r.id}\t{r.niche}\tтем: {len(r.candidates)}\tлучший балл: {max(best, 0)}")


@app.command("show")
def show(
    report: Annotated[str, typer.Argument(help="id отчёта или last")] = "last",
    number: Annotated[int | None, typer.Argument(help="Номер темы для подробностей")] = None,
    as_json: JsonOpt = False,
) -> None:
    """Показать отчёт целиком или одну тему подробно."""
    try:
        r = load_report(report, get_settings().home)
        if as_json:
            typer.echo(report_json(r))
        elif number is not None:
            typer.echo(candidate_details(r.get(number), number))
        else:
            typer.echo(report_summary(r))
    except ERRORS as exc:
        _fail(exc)


@app.command("pick")
def pick(
    report: Annotated[str, typer.Argument(help="id отчёта или last")],
    number: Annotated[int, typer.Argument(help="Номер темы в отчёте")],
    project: Annotated[
        str | None, typer.Option("--project", "-p", help="Папка видео, которой задать тему")
    ] = None,
    new: Annotated[bool, typer.Option("--new", help="Создать новую папку видео")] = False,
    plan_prompt: Annotated[
        str | None, typer.Option("--plan", help="Промпт плана для нового ролика")
    ] = None,
) -> None:
    """Сделать тему из отчёта темой ролика (новой или существующей папки видео)."""
    if bool(project) == new:
        _fail(NicheError("Укажите либо --project <папка>, либо --new"))
    settings = get_settings()
    try:
        r = load_report(report, settings.home)
        cand = r.get(number)
        if new:
            from youtubum.core.prompts import PromptError, PromptRegistry

            fields: dict[str, object] = {
                "llm_model": settings.llm_model,
                "tts_model": settings.tts_model,
                "tts_voice": settings.tts_voice,
            }
            if plan_prompt:
                try:
                    plan = PromptRegistry(settings.prompts_dir).get_plan(plan_prompt)
                except PromptError as exc:
                    raise NicheError(str(exc)) from exc
                fields.update(
                    plan_prompt_id=plan.id,
                    chapter_prompt_id=plan.chapter_prompt,
                    target_minutes=plan.target_minutes,
                )
            vp = VideoProject.create(settings.projects_dir, cand.topic, **fields)
        else:
            vp = VideoProject.open(project, settings.projects_dir)
        apply_topic(vp, r, number)
    except ERRORS as exc:
        _fail(exc)
    typer.echo(f"Тема: {vp.manifest.topic}")
    if vp.manifest.plan_file and vp.manifest.notes.get("script_source") != "imported":
        typer.echo("План уже написан по старой теме — перепишите: youtubum script plan <папка>")
    typer.echo(vp.root)


@app.command("quota")
def quota() -> None:
    """Сколько квоты YouTube потрачено сегодня (по учёту YouTubum)."""
    t = quota_tracker(get_settings())
    typer.echo(f"Потрачено {t.used} из {t.limit} ед., осталось {t.remaining}.")
    typer.echo(
        f"Один `niche find` на 8 тем — до {estimate_cost(8)} ед.; `niche check` — 102 ед. "
        f"Сброс в {reset_time()} по времени этого компьютера."
    )
    if t.limit != DAILY_QUOTA:
        typer.echo(f"(лимит изменён через YOUTUBUM_NICHE_DAILY_QUOTA, по умолчанию {DAILY_QUOTA})")
