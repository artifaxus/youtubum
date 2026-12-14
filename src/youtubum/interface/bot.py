"""Telegram-бот YouTubum: управление конвейером с телефона.

Бот работает на том же компьютере, где лежат папки видео, музыка и FFmpeg,
и сам опрашивает Telegram (long polling): ни сервер, ни webhook не нужны.
Кто может им пользоваться, решает Telegram (BotFather → Bot Settings → Access →
Restrict bot usage, если TELEGRAM_BOTFATHER_ACCESS=true) и/или список id в
`TELEGRAM_ALLOWED_USERS`; остальным бот отвечает их id и больше ничего не делает.
Тексты сообщений можно поменять в bot_texts.toml в папке данных (см. texts.py).

Каждый этап (сценарий, озвучка, кадры, монтаж) запускается как команда CLI в
фоне (см. jobs.py); бот раз в несколько секунд обновляет сообщение о ходе
работы, а по окончании присылает итог и файлы.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import io
import logging
import os
import re
import shutil
from pathlib import Path

from telegram import (
    BotCommand,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
    Update,
)
from telegram.error import BadRequest, RetryAfter, TelegramError
from telegram.ext import (
    Application,
    ApplicationBuilder,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    TypeHandler,
    filters,
)

from youtubum.core.config import Settings
from youtubum.core.envfile import default_env_file
from youtubum.core.project import ProjectError, VideoProject, mark_user_topic
from youtubum.core.prompts import PromptError, PromptRegistry
from youtubum.core.tools import TOOLS, env_value, set_tools, status_lines
from youtubum.core.tools import apply as apply_tools
from youtubum.media_picker.picker import (
    IMAGE_EXTENSIONS,
    VIDEO_EXTENSIONS,
    MediaError,
    set_local_file,
)
from youtubum.media_picker.scenes import load_storyboard
from youtubum.niche_analyzer.analyzer import (
    NicheError,
    NicheReport,
    apply_topic,
    candidate_details,
    list_reports,
    load_report,
    report_key,
    report_summary,
)
from youtubum.niche_analyzer.youtube import YouTubeError
from youtubum.script_generator.importer import (
    SCRIPT_EXTENSIONS,
    has_script,
    import_script,
    read_script_file,
)
from youtubum.script_generator.script import ScriptError
from youtubum.voiceover.importer import AUDIO_EXTENSIONS, import_voiceover
from youtubum.voiceover.tts import VoiceError

from .jobs import Job, JobError, JobManager, JobState
from .pipeline import (
    ACTIONS,
    build_steps,
    describe,
    disabled_message,
    human_size,
    minutes,
    missing_requirements,
    parse_chapter_caption,
    project_card,
    result_files,
    script_bundle,
)
from .state import BotState, access_mode, parse_allowed_users
from .texts import COMMAND_MENU, FILE_NAME, BotTexts, TextsError, ensure_file

log = logging.getLogger("youtubum.bot")

# Лимиты обычного Bot API; со своим сервером (TELEGRAM_API_URL) — до 2000 МБ
MB = 1024 * 1024
CLOUD_DOWNLOAD_LIMIT = 20 * MB
CLOUD_UPLOAD_LIMIT = 50 * MB
LOCAL_LIMIT = 2000 * MB
PROGRESS_EVERY = 6.0  # секунд между обновлениями сообщения о ходе работы
MAX_TEXT = 3800
MIME_EXT = {
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/mp4": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/aac": ".aac",
    "audio/ogg": ".ogg",
    "audio/opus": ".opus",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/flac": ".flac",
}  # у Telegram предел 4096 символов на сообщение


def commands_menu(t: BotTexts) -> list[BotCommand]:
    return [BotCommand(name, t(f"menu_{name}")) for name in COMMAND_MENU]


def project_key(project_id: str) -> str:
    """Короткий ключ папки для кнопок (у callback_data предел 64 байта)."""
    return hashlib.sha1(project_id.encode("utf-8")).hexdigest()[:10]


def _cut(text: str, limit: int = MAX_TEXT) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


class YouTubumBot:
    def __init__(self, settings: Settings, *, cwd: Path | None = None):
        self.settings = settings
        self.allowed = parse_allowed_users(settings.telegram_allowed_users)
        self.botfather_access = settings.telegram_botfather_access
        texts_path = settings.home / FILE_NAME
        try:
            ensure_file(texts_path)  # файл со всеми текстами — чтобы было что править
        except (TextsError, OSError) as exc:
            log.warning("Файл текстов бота: %s", exc)
        self.t = BotTexts(texts_path)
        self.state = BotState(settings.home / "bot_state.json")
        self.local_api = bool(settings.telegram_api_url)
        self.download_limit = LOCAL_LIMIT if self.local_api else CLOUD_DOWNLOAD_LIMIT
        self.upload_limit = LOCAL_LIMIT if self.local_api else CLOUD_UPLOAD_LIMIT
        self.jobs = JobManager(
            max_jobs=settings.bot_max_jobs,
            cwd=cwd or Path.cwd(),
            on_update=self._on_job_update,
            on_finish=self._on_job_finish,
            # дочерние команды должны видеть ту же папку данных и те же инструменты, что и бот
            env={**os.environ, "YOUTUBUM_HOME": str(settings.home), **tool_env(settings)},
        )
        self._status_msgs: dict[int, Message] = {}
        self._status_text: dict[int, str] = {}
        self._ticker: asyncio.Task[None] | None = None
        self._niche_busy: set[int] = set()
        self.app = self._build_app()

    # --- сборка приложения -------------------------------------------------------

    def _build_app(self) -> Application:
        if not self.settings.telegram_bot_token:
            raise ValueError("Не задан TELEGRAM_BOT_TOKEN в .env (токен выдаёт @BotFather)")
        b = (
            ApplicationBuilder()
            .token(self.settings.telegram_bot_token.get_secret_value())
            .read_timeout(30)
            .write_timeout(60)
            .media_write_timeout(1800)  # большие файлы уходят долго
            .post_init(self._post_init)
            .post_shutdown(self._post_shutdown)
        )
        if self.settings.telegram_api_url:
            url = self.settings.telegram_api_url.rstrip("/")
            b = b.base_url(f"{url}/bot").base_file_url(f"{url}/file/bot").local_mode(True)
        if self.settings.telegram_proxy:
            b = b.proxy(self.settings.telegram_proxy).get_updates_proxy(
                self.settings.telegram_proxy
            )
        app = b.build()

        app.add_handler(TypeHandler(Update, self._gate), group=-1)
        commands = {
            "start": self.cmd_start,
            "help": self.cmd_start,
            "id": self.cmd_id,
            "new": self.cmd_new,
            "projects": self.cmd_projects,
            "project": self.cmd_project,
            "status": self.cmd_project,
            "text": self.cmd_text,
            "jobs": self.cmd_jobs,
            "cancel": self.cmd_cancel,
            "topic": self.cmd_topic,
            "paste": self.cmd_paste,
            "done": self.cmd_done,
            "scenes": self.cmd_scenes,
            "niche": self.cmd_niche,
            "tools": self.cmd_tools,
        }
        for name, handler in commands.items():
            app.add_handler(CommandHandler(name, handler))
        for action in ACTIONS:
            app.add_handler(CommandHandler(action, self._action_command(action)))
        app.add_handler(CallbackQueryHandler(self.on_button))
        files = filters.AUDIO | filters.VOICE | filters.Document.ALL
        app.add_handler(MessageHandler(filters.PHOTO | filters.VIDEO, self.on_scene_media))
        app.add_handler(MessageHandler(files, self.on_file))
        app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, self.on_text))
        app.add_error_handler(self._on_error)
        return app

    async def _post_init(self, app: Application) -> None:
        with contextlib.suppress(TelegramError):
            await app.bot.set_my_commands(commands_menu(self.t))
        self._ticker = asyncio.create_task(self._tick())
        me = await app.bot.get_me()
        log.info("Бот @%s запущен", me.username)
        mode = access_mode(self.allowed, self.botfather_access)
        if mode == "botfather":
            log.warning(
                "Доступ к боту ограничивает только Telegram (BotFather → Bot Settings → Access → "
                "Restrict bot usage). Проверить, что ограничение включено, бот не может: если его "
                "выключить, бот будет отвечать ЛЮБОМУ. Для второго замка впишите id в "
                "TELEGRAM_ALLOWED_USERS"
            )
        elif mode == "list":
            extra = " (и ограничение в BotFather)" if self.botfather_access else ""
            log.info("Разрешённые id%s: %s", extra, sorted(self.allowed))
        else:
            log.warning(
                "Не задано, кому можно пользоваться ботом: он никого не пустит. Включите "
                "ограничение в BotFather и TELEGRAM_BOTFATHER_ACCESS=true или впишите id в "
                "TELEGRAM_ALLOWED_USERS (`youtubum setup`), потом перезапустите бота"
            )
        log.info("Тексты сообщений бота: %s", self.t.path)

    async def _post_shutdown(self, app: Application) -> None:
        if self._ticker:
            self._ticker.cancel()
        await self.jobs.shutdown()

    def run(self) -> None:
        self.app.run_polling(allowed_updates=Update.ALL_TYPES, drop_pending_updates=False)

    # --- доступ ----------------------------------------------------------------

    async def _gate(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        user = update.effective_user
        if user and self._allowed(user.id):
            return
        who = f"{user.id} (@{user.username})" if user else "неизвестно"
        log.warning("Нет доступа: %s", who)
        if update.callback_query:
            with contextlib.suppress(TelegramError):
                await update.callback_query.answer(self.t("no_access_alert"))
        elif (
            update.effective_message
            and user
            and update.effective_chat
            and update.effective_chat.type == "private"
        ):
            await update.effective_message.reply_text(self.t("no_access", id=user.id))
        raise ApplicationHandlerStop

    def _allowed(self, user_id: int) -> bool:
        mode = access_mode(self.allowed, self.botfather_access)
        if mode == "list":
            return user_id in self.allowed
        # пускает всех, кого пропустил Telegram: ограничение включено в BotFather
        return mode == "botfather"

    async def _on_error(self, update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
        log.error("Ошибка при обработке сообщения", exc_info=context.error)
        if isinstance(update, Update) and update.effective_message:
            with contextlib.suppress(TelegramError):
                await update.effective_message.reply_text(self.t("error", error=context.error))

    # --- папки видео -----------------------------------------------------------

    def _projects(self) -> list[VideoProject]:
        out = []
        for root in VideoProject.list(self.settings.projects_dir):
            with contextlib.suppress(ProjectError, ValueError):
                out.append(VideoProject.load(root))
        out.sort(key=lambda p: p.manifest.updated_at, reverse=True)
        return out

    def _by_key(self, key: str) -> VideoProject | None:
        for root in VideoProject.list(self.settings.projects_dir):
            if project_key(root.name) == key:
                with contextlib.suppress(ProjectError, ValueError):
                    return VideoProject.load(root)
        return None

    def _current(self, user_id: int) -> VideoProject | None:
        pid = self.state.current(user_id)
        if not pid:
            return None
        try:
            return VideoProject.load(self.settings.projects_dir / pid)
        except (ProjectError, ValueError):
            self.state.set_current(user_id, None)
            return None

    def _card_keyboard(self, project: VideoProject) -> InlineKeyboardMarkup:
        key = project_key(project.manifest.id)
        btn = {a: InlineKeyboardButton(self.t(f"button_{a}"), callback_data=f"run:{a}:{key}")
               for a in ACTIONS}  # fmt: skip
        # кнопки выключенных инструментов не показываем
        stages = [btn[a] for a in ("script", "voice", "media") if self.settings.tool_enabled(a)]
        stages.append(btn["montage"])
        rows = [[btn["all"]]]
        rows += [stages[i : i + 2] for i in range(0, len(stages), 2)]
        rows += [
            [
                btn["export"],
                InlineKeyboardButton(self.t("button_text"), callback_data=f"text:{key}"),
            ],
            [InlineKeyboardButton(self.t("button_refresh"), callback_data=f"card:{key}")],
        ]
        job = self.jobs.for_project(project.manifest.id)
        if job:
            rows.insert(0, [InlineKeyboardButton(self.t("button_stop_job", job=job.title),
                                                 callback_data=f"stop:{job.id}")])  # fmt: skip
        return InlineKeyboardMarkup(rows)

    def _card_text(self, project: VideoProject) -> str:
        text = project_card(project)
        job = self.jobs.for_project(project.manifest.id)
        if job:
            text += "\n\n" + self.t("card_job", job=job.title, time=minutes(job.elapsed))
        return text

    async def _send_card(self, message: Message, project: VideoProject) -> None:
        await message.reply_text(
            _cut(self._card_text(project)), reply_markup=self._card_keyboard(project)
        )

    async def _need_project(self, update: Update) -> VideoProject | None:
        project = self._current(update.effective_user.id)
        if project is None:
            await update.effective_message.reply_text(self.t("no_project"))
        return project

    # --- команды ----------------------------------------------------------------

    async def cmd_start(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await update.effective_message.reply_text(self.t("help"))

    async def cmd_id(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        await update.effective_message.reply_text(self.t("your_id", id=update.effective_user.id))

    async def cmd_new(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        context.user_data.pop("niche_pick", None)
        title = " ".join(context.args or []).strip()
        if not title:
            context.user_data["await"] = "new_title"
            await update.effective_message.reply_text(self.t("ask_title"))
            return
        await self._ask_plan(update.effective_message, context, title)

    async def _ask_plan(
        self, message: Message, context: ContextTypes.DEFAULT_TYPE, title: str
    ) -> None:
        script_on = self.settings.tool_enabled("script")
        plans = PromptRegistry(self.settings.prompts_dir).plans if script_on else []
        context.user_data["new_title"] = title
        rows = []
        for p in plans:
            label = (
                self.t("plan_button", title=p.title, minutes=p.target_minutes)
                if p.target_minutes
                else p.title
            )
            rows.append([InlineKeyboardButton(label, callback_data=f"new:{p.id}")])
        rows.append([InlineKeyboardButton(self.t("button_own_script"), callback_data="new:+")])
        rows.append([InlineKeyboardButton(self.t("button_cancel"), callback_data="new:-")])
        if not script_on:
            question = self.t("ask_plan_script_off")
        elif plans:
            question = self.t("ask_plan_question")
        else:
            question = self.t("ask_plan_no_prompts")
        await message.reply_text(
            self.t("ask_plan", title=title, question=question),
            reply_markup=InlineKeyboardMarkup(rows),
        )

    async def _create_project(
        self, message: Message, context: ContextTypes.DEFAULT_TYPE, user_id: int, plan_id: str
    ) -> None:
        title = context.user_data.pop("new_title", None)
        niche_pick = context.user_data.pop("niche_pick", None)
        if not title:
            await message.edit_text(self.t("title_lost"))
            return
        s = self.settings
        fields: dict[str, object] = {
            "llm_model": s.llm_model,
            "tts_model": s.tts_model,
            "tts_voice": s.tts_voice,
        }
        try:
            if plan_id == "+":
                how = self.t("created_own_script")
            else:
                plan = PromptRegistry(s.prompts_dir).get_plan(plan_id)
                how = plan.title
                fields.update(
                    plan_prompt_id=plan.id,
                    chapter_prompt_id=plan.chapter_prompt,
                    target_minutes=plan.target_minutes,
                )
            project = VideoProject.create(s.projects_dir, title, **fields)
            if not self._apply_niche_pick(project, niche_pick):
                mark_user_topic(project)
        except (PromptError, ProjectError, OSError) as exc:
            await message.edit_text(self.t("create_failed", error=exc))
            return
        self.state.set_current(user_id, project.manifest.id)
        await message.edit_text(self.t("created", title=title, how=how))
        if plan_id == "+":
            hint = self.t("created_hint_own_script")
        else:
            hint = self.t("created_hint")
        await message.reply_text(
            _cut(self._card_text(project) + "\n\n" + hint),
            reply_markup=self._card_keyboard(project),
        )

    async def cmd_projects(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        projects = self._projects()[:15]
        if not projects:
            await update.effective_message.reply_text(self.t("no_projects"))
            return
        current = self.state.current(update.effective_user.id)
        rows = []
        for p in projects:
            mark = "• " if p.manifest.id == current else ""
            busy = " 🔄" if self.jobs.for_project(p.manifest.id) else ""
            label = _cut(f"{mark}{p.manifest.title}{busy}", 60)
            key = project_key(p.manifest.id)
            rows.append([InlineKeyboardButton(label, callback_data=f"sel:{key}")])
        await update.effective_message.reply_text(
            self.t("choose_project"), reply_markup=InlineKeyboardMarkup(rows)
        )

    async def cmd_project(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        project = await self._need_project(update)
        if project:
            await self._send_card(update.effective_message, project)

    async def cmd_text(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        project = await self._need_project(update)
        if project:
            await self._send_script(update.effective_chat.id, project)

    async def _send_script(self, chat_id: int, project: VideoProject) -> None:
        bundle = script_bundle(project)
        bot = self.app.bot
        if bundle is None:
            await bot.send_message(chat_id, self.t("no_script_yet"))
            return
        data = io.BytesIO(bundle.encode("utf-8"))
        await bot.send_document(
            chat_id,
            document=data,
            filename=f"{project.manifest.id}-сценарий.md",
            caption=_cut(self.t("script_caption", title=project.manifest.title), 1000),
        )

    async def cmd_jobs(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        active = sorted(self.jobs.active(), key=lambda j: j.id)
        if not active:
            await update.effective_message.reply_text(self.t("jobs_none"))
            return
        lines, rows = [], []
        for job in active:
            if job.state == JobState.RUNNING:
                where = self.t("jobs_running", time=minutes(job.elapsed))
            else:
                where = self.t("jobs_waiting", ahead=self.jobs.queue_position(job))
            lines.append(
                self.t("jobs_line", n=job.id, job=job.title, project=job.project_id, where=where)
            )
            rows.append([InlineKeyboardButton(self.t("button_stop_n", n=job.id),
                                              callback_data=f"stop:{job.id}")])  # fmt: skip
        await update.effective_message.reply_text(
            "\n".join(lines), reply_markup=InlineKeyboardMarkup(rows)
        )

    async def cmd_cancel(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        context.user_data.pop("await", None)
        context.user_data.pop("pending_audio", None)
        context.user_data.pop("pending_script", None)
        if context.user_data.pop("paste", None) is not None:
            await update.effective_message.reply_text(self.t("paste_cancelled"))
            return
        project = self._current(update.effective_user.id)
        job = self.jobs.for_project(project.manifest.id) if project else None
        if job and self.jobs.cancel(job):
            await update.effective_message.reply_text(self.t("stopping_job", job=job.title))
        else:
            await update.effective_message.reply_text(self.t("nothing_running"))

    def _action_command(self, action: str):
        async def handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
            project = await self._need_project(update)
            if project:
                await self._start_job(
                    update.effective_message, update.effective_user.id, project, action
                )

        return handler

    # --- задачи ----------------------------------------------------------------

    async def _start_job(
        self, message: Message, user_id: int, project: VideoProject, action: str
    ) -> None:
        title = self.t(f"action_{action}")
        off = disabled_message(action, self.settings)
        if off:
            await message.reply_text(off)
            return
        missing = missing_requirements(action, self.settings, project)
        if missing:
            await message.reply_text(self.t("cant_start", job=title, missing="\n• ".join(missing)))
            return
        job = Job(
            project_id=project.manifest.id,
            project_root=project.root,
            action=action,
            title=title,
            steps=build_steps(action, project.root, self.settings),
            chat_id=message.chat_id,
            user_id=user_id,
        )
        status = await message.reply_text(
            self.t(
                "job_started",
                job=title,
                title=project.manifest.title,
                what=describe(action, self.settings),
            )
        )
        try:
            self.jobs.submit(job)
        except JobError as exc:
            await status.edit_text(str(exc))
            return
        self._status_msgs[job.id] = status
        ahead = self.jobs.queue_position(job)
        if ahead:
            self._status_text[job.id] = status.text + "\n" + self.t("job_queue", ahead=ahead)
        else:
            self._status_text[job.id] = status.text
        if not job.active or job.state == JobState.RUNNING:
            return  # уже идёт или закончилась: сообщение обновят обработчики задачи
        with contextlib.suppress(TelegramError):
            await status.edit_text(
                self._status_text[job.id],
                reply_markup=InlineKeyboardMarkup(
                    [[InlineKeyboardButton(self.t("button_stop"), callback_data=f"stop:{job.id}")]]
                ),
            )

    def _progress_text(self, job: Job) -> str:
        if job.state == JobState.QUEUED:
            return self.t("job_queued", job=job.title, project=job.project_id)
        step = job.step
        n = len(job.steps)
        where = (
            self.t("job_step", step=job.step_index + 1, steps=n, name=step.title)
            if step and n > 1
            else ""
        )
        head = self.t("job_progress", job=job.title, project=job.project_id)
        head += f"\n{where}, {minutes(job.elapsed)}" if where else f"\n{minutes(job.elapsed)}"
        tail = "\n".join(_cut(line, 300) for line in job.tail(8))
        return _cut(f"{head}\n\n{tail}" if tail else head)

    async def _edit_status(self, job: Job, text: str, final: bool = False) -> None:
        msg = self._status_msgs.get(job.id)
        if msg is None or self._status_text.get(job.id) == text:
            return
        markup = None
        if not final:
            markup = InlineKeyboardMarkup(
                [[InlineKeyboardButton(self.t("button_stop"), callback_data=f"stop:{job.id}")]]
            )
        try:
            await msg.edit_text(text, reply_markup=markup)
            self._status_text[job.id] = text
        except RetryAfter as exc:
            await asyncio.sleep(float(getattr(exc, "retry_after", 5)))
        except BadRequest as exc:
            if "not modified" not in str(exc).lower():
                log.debug("Не удалось обновить сообщение: %s", exc)

    async def _on_job_update(self, job: Job) -> None:
        await self._edit_status(job, self._progress_text(job))

    async def _tick(self) -> None:
        while True:
            await asyncio.sleep(PROGRESS_EVERY)
            for job in self.jobs.active():
                if job.state == JobState.RUNNING:
                    with contextlib.suppress(TelegramError):
                        await self._edit_status(job, self._progress_text(job))

    async def _on_job_finish(self, job: Job) -> None:
        took = minutes(job.elapsed)
        tail = "\n".join(_cut(line, 300) for line in job.tail(10))
        if job.state == JobState.DONE:
            head = self.t("job_done", job=job.title, time=took)
        elif job.state == JobState.CANCELLED:
            head = self.t("job_stopped", job=job.title)
        else:
            head = self.t("job_failed", job=job.title)
        await self._edit_status(job, _cut(f"{head}\n\n{tail}" if tail else head), final=True)
        self._status_msgs.pop(job.id, None)
        self._status_text.pop(job.id, None)

        bot = self.app.bot
        try:
            project = VideoProject.load(job.project_root)
        except (ProjectError, ValueError):
            await bot.send_message(job.chat_id, head)
            return
        lines = [self.t("job_result", head=head, title=project.manifest.title)]
        if job.state == JobState.FAILED and job.error:
            lines.append(f"\n{job.error}")
        if job.state == JobState.CANCELLED and job.action in ("montage", "export", "all"):
            lines.append(self.t("job_stopped_kept"))
        for s in job.skipped:
            lines.append(self.t("job_skipped", reason=s))
        lines.append("")
        lines.append(self._card_text(project))
        await bot.send_message(
            job.chat_id, _cut("\n".join(lines)), reply_markup=self._card_keyboard(project)
        )
        if job.state != JobState.DONE:
            return
        if job.action in ("script", "all"):
            await self._send_script(job.chat_id, project)
        for f in result_files(project, job.action):
            await self._send_file(job.chat_id, f.path, f.caption)

    async def _send_file(self, chat_id: int, path: Path, caption: str) -> None:
        bot = self.app.bot
        size = path.stat().st_size
        if size > self.upload_limit:
            await bot.send_message(
                chat_id,
                self.t(
                    "file_too_big_to_send",
                    caption=caption,
                    size=human_size(size),
                    limit=human_size(self.upload_limit),
                    path=path,
                ),
            )
            return
        try:
            with path.open("rb") as fh:
                if path.suffix.lower() == ".mp4":
                    await bot.send_video(
                        chat_id, video=fh, caption=caption, supports_streaming=True,
                        filename=path.name,
                    )  # fmt: skip
                else:
                    await bot.send_document(chat_id, document=fh, caption=caption,
                                            filename=path.name)  # fmt: skip
        except TelegramError as exc:
            await bot.send_message(
                chat_id, self.t("file_send_failed", caption=caption, error=exc, path=path)
            )

    # --- кнопки -----------------------------------------------------------------

    async def on_button(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        q = update.callback_query
        data = q.data or ""
        kind, _, rest = data.partition(":")
        user_id = update.effective_user.id
        msg = q.message

        if kind == "new":
            await q.answer()
            if rest == "-":
                context.user_data.pop("new_title", None)
                context.user_data.pop("niche_pick", None)
                await msg.edit_text(self.t("cancelled"))
            else:
                await self._create_project(msg, context, user_id, rest)
            return

        if kind == "tool":
            await self._toggle_tool(q, rest)
            return

        if kind in ("nt", "nn", "ns", "nx"):
            await self._on_niche_button(q, context, kind, rest)
            return

        if kind == "stop":
            job = self.jobs.jobs.get(int(rest)) if rest.isdigit() else None
            if job and self.jobs.cancel(job):
                await q.answer(self.t("stopping"))
            else:
                await q.answer(self.t("already_finished"))
            return

        if kind == "scr":
            await q.answer()
            await self._import_pending_script(msg, context, user_id, rest == "yes")
            return

        if kind == "imp":
            await q.answer()
            await self._import_pending(msg, context, user_id, rest)
            return

        if kind in ("sel", "card", "text"):
            project = self._by_key(rest)
            if project is None:
                await q.answer(self.t("project_not_found"), show_alert=True)
                return
            await q.answer()
            self.state.set_current(user_id, project.manifest.id)
            if kind == "text":
                await self._send_script(msg.chat_id, project)
            elif kind == "card":
                with contextlib.suppress(BadRequest):
                    await msg.edit_text(
                        _cut(self._card_text(project)), reply_markup=self._card_keyboard(project)
                    )
            else:
                await self._send_card(msg, project)
            return

        if kind == "run":
            action, _, key = rest.partition(":")
            project = self._by_key(key)
            if project is None or action not in ACTIONS:
                await q.answer(self.t("project_not_found"), show_alert=True)
                return
            await q.answer(self.t(f"action_{action}"))
            self.state.set_current(user_id, project.manifest.id)
            await self._start_job(msg, user_id, project, action)
            return

        await q.answer()

    # --- текст -----------------------------------------------------------------

    async def on_text(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        text = update.effective_message.text
        paste = context.user_data.get("paste")
        if paste is not None:
            paste.append(text)
            words = sum(len(t.split()) for t in paste)
            await update.effective_message.reply_text(
                self.t("paste_progress", messages=len(paste), words=words)
            )
            return
        waiting = context.user_data.pop("await", None)
        if waiting == "new_title":
            await self._ask_plan(update.effective_message, context, text)
            return
        if waiting == "topic":
            await self._set_topic(update, text)
            return
        if waiting == "niche":
            await self._run_niche(update.effective_message, update.effective_user.id, text)
            return
        await update.effective_message.reply_text(self.t("not_understood"))

    # --- своя озвучка -------------------------------------------------------------

    async def on_file(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        """Документ: сценарий, кадр для сцены или аудио — по расширению."""
        m = update.effective_message
        if m.document and not (m.audio or m.voice):
            ext = Path(m.document.file_name or "").suffix.lower()
            if ext in SCRIPT_EXTENSIONS:
                await self.on_script_file(update, context)
                return
            if ext in VIDEO_EXTENSIONS | IMAGE_EXTENSIONS:
                await self.on_scene_media(update, context)
                return
        await self.on_audio(update, context)

    async def on_audio(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        m = update.effective_message
        media = m.audio or m.voice or m.document
        name = getattr(media, "file_name", None) or ""
        ext = Path(name).suffix.lower()
        if m.voice:
            ext, name = ".ogg", f"voice-{m.message_id}.ogg"
        elif not ext and media is not None:
            ext = MIME_EXT.get(getattr(media, "mime_type", None) or "", "")
            name = f"audio-{m.message_id}{ext}"
        if ext not in AUDIO_EXTENSIONS:
            await m.reply_text(
                self.t(
                    "unknown_file",
                    script_types=", ".join(sorted(SCRIPT_EXTENSIONS)),
                    audio_types=", ".join(sorted(AUDIO_EXTENSIONS)),
                )
            )
            return
        project = await self._need_project(update)
        if project is None:
            return
        size = media.file_size or 0
        if size > self.download_limit:
            await m.reply_text(
                self.t(
                    "audio_too_big", size=human_size(size), limit=human_size(self.download_limit)
                )
            )
            return
        context.user_data["pending_audio"] = {
            "file_id": media.file_id,
            "name": name or f"audio{ext}",
            "project": project.manifest.id,
        }
        target = parse_chapter_caption(m.caption)
        chapters = project.manifest.chapters
        if target is not None and (target == 0 or any(c.index == target for c in chapters)):
            note = await m.reply_text(self.t("uploading"))
            await self._import_pending(note, context, update.effective_user.id, str(target))
            return
        rows = [[InlineKeyboardButton(self.t("button_whole_video"), callback_data="imp:0")]]
        row: list[InlineKeyboardButton] = []
        for c in chapters:
            row.append(
                InlineKeyboardButton(
                    self.t("button_part", n=c.index), callback_data=f"imp:{c.index}"
                )
            )
            if len(row) == 4:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
        rows.append([InlineKeyboardButton(self.t("button_cancel"), callback_data="imp:-")])
        await m.reply_text(
            self.t("audio_where", name=name, title=project.manifest.title),
            reply_markup=InlineKeyboardMarkup(rows),
        )

    async def _import_pending(
        self, msg: Message, context: ContextTypes.DEFAULT_TYPE, user_id: int, choice: str
    ) -> None:
        pending = context.user_data.pop("pending_audio", None)
        if choice == "-" or not pending:
            await msg.edit_text(self.t("cancelled" if choice == "-" else "audio_lost"))
            return
        try:
            project = VideoProject.load(self.settings.projects_dir / pending["project"])
        except (ProjectError, ValueError) as exc:
            await msg.edit_text(self.t("project_load_failed", error=exc))
            return
        busy = self.jobs.for_project(project.manifest.id)
        if busy:
            await msg.edit_text(self.t("audio_busy", job=busy.title))
            return
        chapter = int(choice) or None
        incoming = project.root / "audio" / ".incoming"
        incoming.mkdir(parents=True, exist_ok=True)
        safe = Path(pending["name"]).name or "audio"
        dest = incoming / safe
        try:
            await msg.edit_text(self.t("downloading"))
            tg_file = await self.app.bot.get_file(pending["file_id"])
            await tg_file.download_to_drive(dest)
            duration = await asyncio.to_thread(import_voiceover, project, dest, chapter)
        except (TelegramError, VoiceError, ProjectError, OSError) as exc:
            await msg.edit_text(self.t("audio_failed", error=exc))
            return
        finally:
            shutil.rmtree(incoming, ignore_errors=True)
        what = self.t("audio_loaded_part", n=chapter) if chapter else self.t("audio_loaded_whole")
        project = VideoProject.load(project.root)
        await msg.edit_text(self.t("audio_loaded", what=what, time=minutes(duration)))
        await self._send_card(msg, project)

    # --- своя тема ------------------------------------------------------------------

    async def cmd_topic(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        project = await self._need_project(update)
        if project is None:
            return
        topic = " ".join(context.args or []).strip()
        if topic:
            await self._set_topic(update, topic)
            return
        context.user_data["await"] = "topic"
        await update.effective_message.reply_text(self.t("topic_ask", topic=project.manifest.topic))

    async def _set_topic(self, update: Update, topic: str) -> None:
        project = await self._need_project(update)
        if project is None:
            return
        if self.jobs.for_project(project.manifest.id):
            await update.effective_message.reply_text(self.t("wait_job"))
            return
        project.manifest.topic = topic.strip()
        mark_user_topic(project)
        note = ""
        imported = project.manifest.notes.get("script_source") == "imported"
        if project.manifest.plan_file and not imported:
            note = "\n" + self.t("plan_old_topic")
        await update.effective_message.reply_text(
            self.t("topic_set", topic=project.manifest.topic) + note
        )

    # --- анализ ниш ----------------------------------------------------------------

    async def cmd_niche(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        if not self.settings.tool_enabled("niche"):
            await update.effective_message.reply_text(self.t("niche_off"))
            return
        niche = " ".join(context.args or []).strip()
        if niche:
            await self._run_niche(update.effective_message, update.effective_user.id, niche)
            return
        context.user_data["await"] = "niche"
        await update.effective_message.reply_text(self.t("niche_ask"))

    async def _run_niche(self, message: Message, user_id: int, niche: str) -> None:
        from youtubum.niche_analyzer.cli import run_find

        if not self.settings.tool_enabled("niche"):
            await message.reply_text(self.t("niche_off"))
            return
        if not self.settings.youtube_api_key:
            await message.reply_text(self.t("niche_no_key"))
            return
        if user_id in self._niche_busy:
            await message.reply_text(self.t("niche_busy"))
            return
        self._niche_busy.add(user_id)
        status = await message.reply_text(
            self.t("niche_start", niche=niche, ideas=_ideas_by(self.settings))
        )
        last: list[str] = []
        loop = asyncio.get_running_loop()

        def progress(text: str) -> None:
            loop.call_soon_threadsafe(last.append, text)

        task = asyncio.create_task(asyncio.to_thread(run_find, self.settings, niche,
                                                     progress=progress))  # fmt: skip
        shown = ""
        try:
            while not task.done():
                await asyncio.wait({task}, timeout=PROGRESS_EVERY)
                if last and last[-1] != shown and not task.done():
                    shown = last[-1]
                    with contextlib.suppress(TelegramError):
                        await status.edit_text(
                            self.t("niche_progress", niche=niche, progress=shown)
                        )
            report = task.result()
        except (NicheError, YouTubeError, OSError) as exc:
            with contextlib.suppress(TelegramError):
                await status.edit_text(self.t("niche_failed", error=exc))
            return
        finally:
            self._niche_busy.discard(user_id)
        await status.edit_text(
            _cut(report_summary(report) + "\n\n" + self.t("niche_pick")),
            reply_markup=niche_keyboard(report),
        )

    def _report_by_key(self, key: str) -> NicheReport | None:
        for path in list_reports(self.settings.home):
            if report_key(path.stem) == key:
                with contextlib.suppress(NicheError):
                    return load_report(str(path), self.settings.home)
        return None

    def _apply_niche_pick(self, project: VideoProject, pick: dict | None) -> bool:
        """Тема нового ролика пришла из анализа ниш: отметить это в project.json."""
        if not pick:
            return False
        try:
            report = load_report(pick["report"], self.settings.home)
            apply_topic(project, report, int(pick["n"]))
        except (NicheError, KeyError, ValueError):
            return False
        return True

    async def _on_niche_button(self, q, context, kind: str, rest: str) -> None:
        msg = q.message
        user_id = q.from_user.id
        if kind == "nx":
            await q.answer()
            with contextlib.suppress(BadRequest):
                await msg.edit_reply_markup(None)
            return
        key, _, num = rest.partition(":")
        report = self._report_by_key(key)
        if report is None or not num.isdigit() or not 1 <= int(num) <= len(report.candidates):
            await q.answer(self.t("niche_report_lost"), show_alert=True)
            return
        n = int(num)
        cand = report.get(n)
        await q.answer()

        if kind == "nt":
            current = self._current(user_id)
            rows = [[InlineKeyboardButton(self.t("button_niche_new"),
                                          callback_data=f"nn:{key}:{n}")]]  # fmt: skip
            if current and not current.manifest.plan_file:
                label = _cut(self.t("button_niche_set", title=current.manifest.title), 60)
                rows.append([InlineKeyboardButton(label, callback_data=f"ns:{key}:{n}")])
            rows.append([InlineKeyboardButton(self.t("button_hide"), callback_data="nx:")])
            await msg.reply_text(
                _cut(candidate_details(cand, n)),
                reply_markup=InlineKeyboardMarkup(rows),
                disable_web_page_preview=True,
            )
            return

        if kind == "nn":
            context.user_data["niche_pick"] = {"report": report.id, "n": n}
            await self._ask_plan(msg, context, cand.topic)
            return

        # ns: тема для текущего ролика
        project = self._current(user_id)
        if project is None:
            await msg.reply_text(self.t("niche_no_project"))
            return
        if self.jobs.for_project(project.manifest.id):
            await msg.reply_text(self.t("wait_job"))
            return
        apply_topic(project, report, n)
        note = ""
        if project.manifest.plan_file and project.manifest.notes.get("script_source") != "imported":
            note = "\n" + self.t("plan_old_topic")
        await msg.reply_text(
            self.t("niche_topic_set", title=project.manifest.title, topic=cand.topic) + note
        )
        await self._send_card(msg, project)

    # --- свой сценарий -----------------------------------------------------------

    # --- инструменты ----------------------------------------------------------------

    def _tools_view(self) -> tuple[str, InlineKeyboardMarkup]:
        text = self.t("tools_head") + "\n\n" + "\n".join(status_lines(self.settings))
        rows = []
        for key, tool in TOOLS.items():
            on = self.settings.tool_enabled(key)
            label = self.t("button_tool_off" if on else "button_tool_on", tool=tool.title)
            rows.append([InlineKeyboardButton(label, callback_data=f"tool:{key}")])
        return text, InlineKeyboardMarkup(rows)

    async def cmd_tools(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        text, keyboard = self._tools_view()
        await update.effective_message.reply_text(text, reply_markup=keyboard)

    async def _toggle_tool(self, q, key: str) -> None:
        if key not in TOOLS:
            await q.answer()
            return
        changes = {key: not self.settings.tool_enabled(key)}
        try:
            set_tools(default_env_file(), changes)
        except OSError as exc:
            await q.answer(self.t("env_write_failed", error=exc), show_alert=True)
            return
        self.settings = apply_tools(self.settings, changes)
        self.jobs.set_env(tool_env(self.settings))
        await q.answer(
            self.t("tool_now_on" if changes[key] else "tool_now_off", tool=TOOLS[key].title)
        )
        text, keyboard = self._tools_view()
        with contextlib.suppress(BadRequest):
            await q.message.edit_text(text, reply_markup=keyboard)

    async def cmd_paste(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        project = await self._need_project(update)
        if project is None:
            return
        context.user_data["paste"] = []
        await update.effective_message.reply_text(
            self.t("paste_start", title=project.manifest.title)
        )

    async def cmd_done(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        paste = context.user_data.pop("paste", None)
        if not paste:
            await update.effective_message.reply_text(self.t("paste_nothing"))
            return
        project = await self._need_project(update)
        if project is None:
            return
        await self._offer_script(update.effective_message, context, project, "\n\n".join(paste))

    async def on_script_file(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        m = update.effective_message
        project = await self._need_project(update)
        if project is None:
            return
        doc = m.document
        if (doc.file_size or 0) > self.download_limit:
            await m.reply_text(self.t("script_too_big", limit=human_size(self.download_limit)))
            return
        tmp = project.root / "script" / ".incoming"
        tmp.mkdir(parents=True, exist_ok=True)
        dest = tmp / (Path(doc.file_name).name or "script.txt")
        try:
            tg_file = await self.app.bot.get_file(doc.file_id)
            await tg_file.download_to_drive(dest)
            text = await asyncio.to_thread(read_script_file, dest)
        except (TelegramError, ScriptError, OSError) as exc:
            await m.reply_text(self.t("script_read_failed", error=exc))
            return
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        await self._offer_script(m, context, project, text)

    async def _offer_script(
        self, message: Message, context: ContextTypes.DEFAULT_TYPE, project, text: str
    ) -> None:
        context.user_data["pending_script"] = {"project": project.manifest.id, "text": text}
        if has_script(project):
            await message.reply_text(
                self.t("script_replace", title=project.manifest.title),
                reply_markup=InlineKeyboardMarkup(
                    [
                        [
                            InlineKeyboardButton(self.t("button_replace"), callback_data="scr:yes"),
                            InlineKeyboardButton(self.t("button_cancel"), callback_data="scr:no"),
                        ]
                    ]
                ),  # fmt: skip
            )
            return
        note = await message.reply_text(self.t("script_saving"))
        await self._import_pending_script(note, context, message.from_user.id, True)

    async def _import_pending_script(
        self, msg: Message, context: ContextTypes.DEFAULT_TYPE, user_id: int, ok: bool
    ) -> None:
        pending = context.user_data.pop("pending_script", None)
        if not ok or not pending:
            await msg.edit_text(self.t("cancelled" if not ok else "script_lost"))
            return
        try:
            project = VideoProject.load(self.settings.projects_dir / pending["project"])
        except (ProjectError, ValueError) as exc:
            await msg.edit_text(self.t("project_load_failed", error=exc))
            return
        busy = self.jobs.for_project(project.manifest.id)
        if busy:
            await msg.edit_text(self.t("script_busy", job=busy.title))
            return
        try:
            chapters = await asyncio.to_thread(
                import_script,
                project,
                pending["text"],
                words_per_minute=self.settings.words_per_minute,
                force=True,
            )
        except (ScriptError, ProjectError, OSError) as exc:
            await msg.edit_text(self.t("script_save_failed", error=exc))
            return
        total = sum(c.target_words or 0 for c in chapters)
        listing = "\n".join(
            self.t("script_saved_part", n=c.index, title=c.title, words=c.target_words)
            for c in chapters
        )
        await msg.edit_text(
            _cut(self.t("script_saved", parts=len(chapters), words=total, parts_list=listing))
        )
        project = VideoProject.load(project.root)
        await self._send_card(msg, project)

    # --- свой кадр для сцены -------------------------------------------------------

    async def cmd_scenes(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        project = await self._need_project(update)
        if project is None:
            return
        board = load_storyboard(project)
        if board is None:
            await update.effective_message.reply_text(self.t("no_storyboard"))
            return
        args = context.args or []
        if not args or not args[0].isdigit():
            parts = "\n".join(
                self.t("scenes_part", n=c.index, title=c.title, scenes=len(c.scenes))
                for c in board.chapters
            )
            await update.effective_message.reply_text(parts + "\n\n" + self.t("scenes_hint"))
            return
        index = int(args[0])
        cs = board.chapter(index)
        ch = next((c for c in project.manifest.chapters if c.index == index), None)
        if cs is None or ch is None:
            await update.effective_message.reply_text(self.t("scenes_no_part", n=index))
            return
        media = {i.scene: i for i in ch.media}
        lines = [self.t("scenes_head", n=index, title=cs.title)]
        for sc in cs.scenes:
            item = media.get(sc.n)
            if item is None:
                got = self.t("scene_missing")
            else:
                got = self.t("scene_own") if item.source == "local" else item.source
            lines.append(f"{index}.{sc.n} [{got}] {_cut(sc.text.strip(), 90)}")
        await update.effective_message.reply_text(_cut("\n".join(lines)))

    async def on_scene_media(self, update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
        m = update.effective_message
        target = parse_scene_ref(m.caption)
        if target is None:
            await m.reply_text(self.t("scene_how"))
            return
        project = await self._need_project(update)
        if project is None:
            return
        if self.jobs.for_project(project.manifest.id):
            await m.reply_text(self.t("wait_job"))
            return
        if m.photo:
            media, ext = m.photo[-1], ".jpg"
        elif m.video:
            media = m.video
            ext = Path(m.video.file_name or "").suffix.lower() or ".mp4"
        else:
            media = m.document
            ext = Path(m.document.file_name or "").suffix.lower()
        if (media.file_size or 0) > self.download_limit:
            await m.reply_text(self.t("scene_too_big", limit=human_size(self.download_limit)))
            return
        chapter, scene = target
        tmp = project.root / "media" / ".incoming"
        tmp.mkdir(parents=True, exist_ok=True)
        dest = tmp / f"scene{ext}"
        try:
            tg_file = await self.app.bot.get_file(media.file_id)
            await tg_file.download_to_drive(dest)
            item = await asyncio.to_thread(set_local_file, project, chapter, scene, dest)
        except (TelegramError, MediaError, ProjectError, OSError) as exc:
            await m.reply_text(self.t("scene_failed", error=exc))
            return
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        kind = self.t("scene_video" if item.kind == "video" else "scene_image")
        await m.reply_text(self.t("scene_set", chapter=chapter, scene=scene, kind=kind))


def niche_keyboard(report: NicheReport) -> InlineKeyboardMarkup:
    """Кнопки с темами отчёта, лучшие сверху: «2 · 78 · Тема»."""
    key = report_key(report.id)
    rows = []
    for n, c in report.ranked():
        score = str(c.metrics.score) if c.metrics else "—"
        label = _cut(f"{n} · {score} · {c.topic}", 60)
        rows.append([InlineKeyboardButton(label, callback_data=f"nt:{key}:{n}")])
    return InlineKeyboardMarkup(rows)


def parse_scene_ref(caption: str | None) -> tuple[int, int] | None:
    """Подпись «3.7», «3 7», «сцена 3.7» → (3, 7)."""
    if not caption:
        return None
    nums = re.findall(r"\d+", caption)
    if len(nums) != 2:
        return None
    chapter, scene = int(nums[0]), int(nums[1])
    return (chapter, scene) if chapter > 0 and scene > 0 else None


def tool_env(settings: Settings) -> dict[str, str]:
    """Флаги инструментов для дочерних команд (перекрывают и .env, и окружение)."""
    return {t.env: env_value(settings.tool_enabled(k)) for k, t in TOOLS.items()}


def _ideas_by(settings: Settings) -> str:
    helper = settings.helper
    if helper is None:
        return "подсказки поиска, "
    return f"идеи {helper.title()}, "


def run_bot(settings: Settings) -> None:
    logging.basicConfig(
        format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO
    )
    # httpx пишет каждый запрос вместе с URL, а в URL — токен бота
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    YouTubumBot(settings).run()
