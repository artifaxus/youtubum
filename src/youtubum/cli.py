"""Общий CLI: `youtubum project ...`, `youtubum prompts ...`, `youtubum bot`, `youtubum texts`,
`youtubum setup` и `youtubum doctor`.

Модули по мере появления добавляют сюда свои группы команд
(`youtubum script ...`, `youtubum media ...` и т. д.).
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from youtubum.auto_montage.cli import app as montage_app
from youtubum.core.config import get_settings
from youtubum.core.ffmpeg_path import ensure_ffmpeg_on_path
from youtubum.core.importers import read_prompt_file
from youtubum.core.project import ProjectError, VideoProject, mark_user_topic
from youtubum.core.prompts import (
    MAX_CHAPTER_PROMPTS,
    MAX_PLAN_PROMPTS,
    PromptError,
    PromptRegistry,
)
from youtubum.media_picker.cli import app as media_app
from youtubum.niche_analyzer.cli import app as niche_app
from youtubum.script_generator.cli import app as script_app
from youtubum.voiceover.cli import app as voice_app

app = typer.Typer(help="YouTubum — производство YouTube-видео.", no_args_is_help=True)
project_app = typer.Typer(help="Папки видео (project.json).", no_args_is_help=True)
prompts_app = typer.Typer(help="Реестр промптов плана и главы.", no_args_is_help=True)
app.add_typer(project_app, name="project")
app.add_typer(prompts_app, name="prompts")
app.add_typer(niche_app, name="niche")
app.add_typer(script_app, name="script")
app.add_typer(voice_app, name="voice")
app.add_typer(media_app, name="media")
app.add_typer(montage_app, name="montage")


@app.callback()
def _startup() -> None:
    # FFmpeg мог встать в папку, которой ещё нет в PATH этого окна (или лежит в C:\ffmpeg)
    try:
        configured = get_settings().ffmpeg_dir
    except Exception:  # noqa: BLE001 — кривой .env разберёт doctor, здесь он не мешает
        configured = None
    ensure_ffmpeg_on_path(configured)


def _registry() -> PromptRegistry:
    return PromptRegistry(get_settings().prompts_dir)


def _fail(exc: Exception) -> None:
    typer.secho(f"Ошибка: {exc}", fg=typer.colors.RED, err=True)
    raise typer.Exit(1)


# --- project ---------------------------------------------------------------


@project_app.command("new")
def project_new(
    title: Annotated[str, typer.Argument(help="Название ролика")],
    plan_prompt: Annotated[
        str | None, typer.Option("--plan", help="id промпта плана (см. `prompts list`)")
    ] = None,
    topic: Annotated[str | None, typer.Option(help="Тема, если отличается от названия")] = None,
) -> None:
    """Создать папку видео."""
    settings = get_settings()
    fields: dict[str, object] = {
        "llm_model": settings.llm_model,
        "tts_model": settings.tts_model,
        "tts_voice": settings.tts_voice,
    }
    try:
        if plan_prompt:
            reg = _registry()
            plan = reg.get_plan(plan_prompt)
            fields.update(
                plan_prompt_id=plan.id,
                chapter_prompt_id=plan.chapter_prompt,
                target_minutes=plan.target_minutes,
            )
        project = VideoProject.create(settings.projects_dir, title, topic, **fields)
        mark_user_topic(project)
    except (PromptError, ProjectError) as exc:
        _fail(exc)
    typer.echo(project.root)


@project_app.command("topic")
def project_topic(
    path: Annotated[str, typer.Argument(help="Папка видео или её имя")],
    topic: Annotated[str, typer.Argument(help="Тема ролика (по ней пишется план)")],
) -> None:
    """Задать тему вручную — вместо анализа ниш."""
    try:
        project = VideoProject.open(path, get_settings().projects_dir)
        project.manifest.topic = topic.strip()
        mark_user_topic(project)
    except ProjectError as exc:
        _fail(exc)
    typer.echo(f"Тема: {project.manifest.topic}")


@project_app.command("list")
def project_list() -> None:
    """Показать все папки видео."""
    for root in VideoProject.list(get_settings().projects_dir):
        m = VideoProject.load(root).manifest
        done = [s.value for s, st in m.stages.items() if st.status == "done"]
        typer.echo(f"{root.name}\t{m.title}\tготово: {', '.join(done) or '—'}")


@project_app.command("show")
def project_show(path: Annotated[Path, typer.Argument(help="Папка видео")]) -> None:
    """Вывести project.json."""
    try:
        typer.echo(VideoProject.load(path).manifest.model_dump_json(indent=2))
    except ProjectError as exc:
        _fail(exc)


# --- prompts ---------------------------------------------------------------


@prompts_app.command("list")
def prompts_list() -> None:
    """Показать промпты и их связи."""
    reg = _registry()
    typer.echo(f"Промпты главы ({len(reg.chapters)}/{MAX_CHAPTER_PROMPTS}):")
    for c in reg.chapters:
        typer.echo(f"  {c.id}\t{c.title}")
    typer.echo(f"Промпты плана ({len(reg.plans)}/{MAX_PLAN_PROMPTS}):")
    for p in reg.plans:
        minutes = f"{p.target_minutes} мин" if p.target_minutes else "—"
        typer.echo(f"  {p.id}\t{p.title}\t{minutes}\t→ глава: {p.chapter_prompt}")


@prompts_app.command("add-chapter")
def prompts_add_chapter(
    prompt_id: Annotated[str, typer.Argument(help="id, например chapter-main")],
    file: Annotated[Path, typer.Argument(exists=True, dir_okay=False, help=".docx/.md/.txt")],
    title: Annotated[str | None, typer.Option(help="Человекочитаемое название")] = None,
    replace: Annotated[bool, typer.Option("--replace", help="Заменить существующий")] = False,
) -> None:
    """Добавить промпт написания одной главы."""
    try:
        _registry().add_chapter(prompt_id, title or file.stem, read_prompt_file(file), replace)
    except (PromptError, ValueError) as exc:
        _fail(exc)
    typer.echo(f"Добавлен промпт главы {prompt_id}")


@prompts_app.command("add-plan")
def prompts_add_plan(
    prompt_id: Annotated[str, typer.Argument(help="id, например plan-20")],
    file: Annotated[Path, typer.Argument(exists=True, dir_okay=False, help=".docx/.md/.txt")],
    chapter: Annotated[str, typer.Option("--chapter", help="id связанного промпта главы")],
    minutes: Annotated[int | None, typer.Option(help="Длительность ролика, мин")] = None,
    title: Annotated[str | None, typer.Option(help="Человекочитаемое название")] = None,
    replace: Annotated[bool, typer.Option("--replace", help="Заменить существующий")] = False,
) -> None:
    """Добавить промпт генерации плана и связать его с промптом главы."""
    try:
        _registry().add_plan(
            prompt_id, title or file.stem, read_prompt_file(file), chapter, minutes, replace
        )
    except (PromptError, ValueError) as exc:
        _fail(exc)
    typer.echo(f"Добавлен промпт плана {prompt_id} → {chapter}")


@prompts_app.command("link")
def prompts_link(plan_id: str, chapter_id: str) -> None:
    """Связать промпт плана с другим промптом главы."""
    try:
        _registry().link(plan_id, chapter_id)
    except PromptError as exc:
        _fail(exc)
    typer.echo(f"{plan_id} → {chapter_id}")


@prompts_app.command("remove")
def prompts_remove(
    kind: Annotated[str, typer.Argument(help="plan или chapter")], prompt_id: str
) -> None:
    """Удалить промпт."""
    if kind not in ("plan", "chapter"):
        _fail(ValueError("kind должен быть plan или chapter"))
    try:
        _registry().remove(kind, prompt_id)  # type: ignore[arg-type]
    except PromptError as exc:
        _fail(exc)
    typer.echo(f"Удалён {kind} {prompt_id}")


@prompts_app.command("import")
def prompts_import(
    folder: Annotated[
        Path, typer.Argument(help="Папка с prompts.toml или chapter-*/plan-* файлами")
    ],
) -> None:
    """Загрузить или обновить все промпты из папки (см. prompts.toml в README)."""
    from youtubum.core.prompt_bundle import import_bundle

    try:
        report = import_bundle(_registry(), folder)
    except (PromptError, ValueError, OSError) as exc:
        _fail(exc)
    for line in report:
        typer.echo(f"  {line}")
    typer.echo(f"Загружено промптов: {len(report)}")


@prompts_app.command("render-plan")
def prompts_render_plan(plan_id: str, topic: str) -> None:
    """Показать промпт плана с подставленной темой (для проверки)."""
    try:
        typer.echo(_registry().render_plan(plan_id, topic))
    except PromptError as exc:
        _fail(exc)


# --- setup / doctor -------------------------------------------------------


@app.command("setup")
def setup(
    no_input: Annotated[
        bool, typer.Option("--no-input", help="Ничего не спрашивать: только .env и папки")
    ] = False,
    only_missing: Annotated[
        bool, typer.Option("--only-missing", help="Спросить только незаполненные ключи")
    ] = False,
) -> None:
    """Первая настройка: создать .env, по шагам вписать ключи, создать папки данных."""
    from youtubum.core.envfile import default_env_file, ensure_env_file, update_env
    from youtubum.core.wizard import ask_keys, make_dirs

    env_path = default_env_file()
    if ensure_env_file(env_path):
        typer.echo(f"Создан файл настроек: {env_path}")
    else:
        typer.echo(f"Файл настроек: {env_path}")
    if not no_input:
        typer.echo(
            "Ключи хранятся только в этом файле на вашем компьютере. Никому их не пересылайте."
        )
        updates = ask_keys(env_path, only_missing=only_missing)
        if updates:
            update_env(env_path, updates)
            typer.secho(f"\nСохранено настроек: {len(updates)}", fg=typer.colors.GREEN)
        else:
            typer.echo("\nКлючи не изменились.")
    get_settings.cache_clear()
    settings = get_settings()
    make_dirs(settings.home)
    typer.echo(f"Папка данных: {settings.home}")
    typer.echo(f"Фоновая музыка: положите инструментальные треки в {settings.music_dir}")
    typer.echo("Проверить всё: youtubum doctor")


@app.command("tools")
def tools(
    switch: Annotated[
        str | None, typer.Argument(help="on или off; без него — показать, что включено")
    ] = None,
    names: Annotated[
        list[str] | None,
        typer.Argument(help="Инструменты: niche, script, voice, media"),
    ] = None,
) -> None:
    """Включить или выключить инструменты до монтажа: `youtubum tools off script`.

    Выключенный инструмент не требует ключа: его шаг вы делаете сами
    (тема вручную, свой сценарий, своя озвучка, кадры в монтажной программе).
    """
    from youtubum.core.envfile import default_env_file
    from youtubum.core.tools import (
        OFF_WORDS,
        ON_WORDS,
        ToolError,
        set_tools,
        status_lines,
        tool_by_name,
    )

    if switch is not None:
        word = switch.strip().lower()
        if word not in ON_WORDS | OFF_WORDS:
            _fail(ValueError("первым словом нужно on или off, например: youtubum tools off script"))
        if not names:
            _fail(ValueError("какие инструменты? Например: youtubum tools off script voice"))
        try:
            keys = [tool_by_name(n).key for n in names or []]
        except ToolError as exc:
            _fail(exc)
            return
        env_path = default_env_file()
        set_tools(env_path, {k: word in ON_WORDS for k in keys})
        typer.echo(f"Записано в {env_path}")
        get_settings.cache_clear()
    for line in status_lines(get_settings()):
        typer.echo(line)


@app.command("doctor")
def doctor(
    online: Annotated[
        bool, typer.Option("--online", help="Проверить ключи запросами к сервисам")
    ] = False,
) -> None:
    """Проверить, всё ли готово: Python, FFmpeg, ключи, папки. Код выхода 1 — есть ошибки."""
    from youtubum.core.doctor import MARKS, console_safe, run_checks

    colors = {"ok": typer.colors.GREEN, "warn": typer.colors.YELLOW, "fail": typer.colors.RED}
    checks = run_checks(get_settings(), online=online)
    for c in checks:
        line = f"{MARKS[c.status]} {c.title}" + (f": {c.detail}" if c.detail else "")
        typer.secho(console_safe(line), fg=colors[c.status])
        if c.hint and c.status != "ok":
            typer.echo(console_safe(f"       → {c.hint}"))
    fails = sum(c.status == "fail" for c in checks)
    warns = sum(c.status == "warn" for c in checks)
    if fails:
        typer.secho(f"\nНужно исправить: {fails}. Предупреждений: {warns}.", fg=typer.colors.RED)
        raise typer.Exit(1)
    if warns:
        typer.secho(f"\nМожно работать. Предупреждений: {warns}.", fg=typer.colors.YELLOW)
    else:
        typer.secho("\nВсё готово.", fg=typer.colors.GREEN)


# --- bot -------------------------------------------------------------------


@app.command("texts")
def texts(
    no_open: Annotated[
        bool, typer.Option("--no-open", help="Не открывать файл, только показать, где он")
    ] = False,
) -> None:
    """Поменять тексты сообщений бота: создаёт (или дополняет) файл и открывает его."""
    import subprocess
    import sys

    from youtubum.interface.texts import FILE_NAME, TextsError, ensure_file, load_overrides

    path = get_settings().home / FILE_NAME
    existed = path.is_file()
    try:
        added = ensure_file(path)
        changed = load_overrides(path)
    except (TextsError, OSError) as exc:
        _fail(
            ValueError(
                f"в файле текстов ошибка — бот пока пишет прежние тексты.\n{exc}\n"
                "Обычно это пропущенные три апострофа ''' в конце текста."
            )
        )
        return
    typer.echo(f"Тексты бота: {path}")
    if not existed:
        typer.echo("Файл создан: в нём все тексты бота, правьте любые.")
    elif added:
        typer.echo(f"Дописаны новые тексты: {len(added)}")
    typer.echo(f"Своих текстов сейчас: {len(changed)}")
    typer.echo(
        "Сохраните файл — бот подхватит изменения сам (меню команд — после перезапуска бота)."
    )
    if no_open:
        return
    try:
        if sys.platform == "win32":
            subprocess.Popen(["notepad.exe", str(path)])
        else:
            typer.launch(str(path), locate=False)
    except OSError as exc:
        typer.echo(f"Не получилось открыть файл ({exc}) — откройте его вручную.")


@app.command("bot")
def bot() -> None:
    """Запустить Telegram-бота (работает, пока открыто это окно; Ctrl+C — остановить)."""
    from telegram.error import InvalidToken, NetworkError

    from youtubum.interface.bot import run_bot
    from youtubum.interface.state import AccessError

    settings = get_settings()
    try:
        run_bot(settings)
    except InvalidToken:
        _fail(
            ValueError(
                "Telegram не принял токен бота. Скопируйте его заново из @BotFather "
                "и запустите `youtubum setup`"
            )
        )
    except NetworkError as exc:
        _fail(
            ValueError(
                f"нет связи с Telegram ({exc}). Проверьте интернет; если api.telegram.org "
                "недоступен, укажите прокси в TELEGRAM_PROXY в .env"
            )
        )
    except (AccessError, ValueError) as exc:
        _fail(exc)


if __name__ == "__main__":
    app()
