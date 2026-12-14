"""Тексты Telegram-бота, которые можно поменять без правки кода.

Тексты по умолчанию лежат здесь, а свои — в файле bot_texts.toml в папке данных
(YOUTUBUM_HOME, обычно ~/.youtubum; в Windows — C:\\Users\\<имя>\\.youtubum).
Файл вне репозитория: обновления YouTubum его не трогают и в git он не попадает.

В файле достаточно оставить только те тексты, которые хочется поменять: всё, чего
там нет, берётся отсюда. Слова в фигурных скобках ({title}, {id}…) бот подставляет
сам; незнакомые слова в скобках он оставляет как есть, поэтому опечатка в имени
подстановки не ломает сообщение. Файл перечитывается, когда меняется, — бота
перезапускать не нужно (кроме меню команд: оно ставится при запуске).
"""

from __future__ import annotations

import json
import logging
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger("youtubum.bot")

FILE_NAME = "bot_texts.toml"


@dataclass(frozen=True)
class Text:
    key: str
    note: str  # где бот это показывает
    default: str


def _t(key: str, note: str, default: str) -> Text:
    return Text(key, note, default)


HELP = """YouTubum — делаю ролики по шагам.

Начать:
/niche Ниша — подобрать тему по данным YouTube, например /niche космос
/new Название ролика — новый ролик (спрошу промпт плана)
/projects — выбрать ролик из готовых
/project — карточка текущего ролика и кнопки этапов

Этапы для текущего ролика:
/all — всё сразу: сценарий → озвучка → кадры → монтаж
/script — план и главы
/voice — озвучка глав (Gemini TTS)
/media — раскадровка и кадры со стоков
/montage — собрать MP4 и файлы для ручного монтажа
/export — только файлы для ручного монтажа

Готовое вместо генерации:
• тема — /topic Новая тема (вместо анализа ниш)
• сценарий — пришлите файл .md, .txt, .docx или /paste, текст, /done.
  Части — по строкам «Часть 1», «Глава 2» или # в Markdown
• озвучка — аудиофайл (mp3, wav, m4a, ogg, opus, flac); в подписи номер части,
  например «3», или «весь» — для всего ролика
• кадр одной сцены — фото или видео с подписью «3.7» (часть.сцена); номера: /scenes

/tools — включить или выключить инструменты (без ключа Claude — выключите сценарий)
/text — прислать сценарий одним файлом
/jobs — что сейчас выполняется
/cancel — остановить задачу текущего ролика
/id — ваш Telegram id"""

# Меню команд (кнопка «/» в Telegram): имя команды → описание
COMMAND_MENU = {
    "niche": "Подобрать тему (анализ ниш)",
    "new": "Новый ролик",
    "projects": "Выбрать ролик",
    "project": "Текущий ролик и этапы",
    "all": "Всё сразу",
    "script": "Сценарий",
    "voice": "Озвучка",
    "media": "Кадры",
    "montage": "Монтаж",
    "export": "Файлы для ручного монтажа",
    "text": "Сценарий одним файлом",
    "topic": "Задать тему вручную",
    "paste": "Вставить свой сценарий текстом",
    "scenes": "Сцены и их номера",
    "tools": "Включить или выключить инструменты",
    "jobs": "Что выполняется",
    "cancel": "Остановить задачу",
    "help": "Помощь",
}

# Кнопки и названия этапов: (название в сообщениях, подпись кнопки)
ACTION_TEXTS = {
    "all": ("Весь ролик", "▶️ Всё сразу"),
    "script": ("Сценарий", "📝 Сценарий"),
    "voice": ("Озвучка", "🎙 Озвучка"),
    "media": ("Кадры", "🎞 Кадры"),
    "montage": ("Монтаж", "🎬 Монтаж"),
    "export": ("Файлы для монтажа", "✂️ Для монтажа"),
}

SECTIONS: list[tuple[str, list[Text]]] = [
    (
        "Помощь и доступ",
        [
            _t("help", "ответ на /start и /help", HELP),
            _t(
                "no_access",
                "чужому человеку, которого нет в TELEGRAM_ALLOWED_USERS; {id} — его id",
                "Нет доступа. Ваш Telegram id: {id}\n"
                "Попросите владельца бота добавить его в TELEGRAM_ALLOWED_USERS.",
            ),
            _t("no_access_alert", "всплывашка чужому при нажатии кнопки", "Нет доступа"),
            _t("your_id", "ответ на /id", "Ваш Telegram id: {id}"),
            _t(
                "error", "непредвиденная ошибка; {error} — её текст", "Что-то пошло не так: {error}"
            ),
            _t(
                "not_understood",
                "непонятное сообщение",
                "Не понял. Новый ролик: /new Название. Все команды: /help",
            ),
            _t("cancelled", "после нажатия «Отмена»", "Отменено."),
        ],
    ),
    (
        "Меню команд (кнопка «/» в Telegram; меняется после перезапуска бота)",
        [_t(f"menu_{name}", f"/{name}", text) for name, text in COMMAND_MENU.items()],
    ),
    (
        "Названия этапов и их кнопки",
        [
            t
            for key, (title, button) in ACTION_TEXTS.items()
            for t in (
                _t(f"action_{key}", f"название этапа «{title}» в сообщениях", title),
                _t(f"button_{key}", f"кнопка этапа «{title}» в карточке ролика", button),
            )
        ],
    ),
    (
        "Ролики и карточка ролика",
        [
            _t(
                "no_project",
                "команда для ролика, а ролик не выбран",
                "Ролик не выбран. Создайте новый: /new Название — или выберите: /projects",
            ),
            _t("ask_title", "/new без названия", "Как называется ролик? Напишите название."),
            _t(
                "ask_plan",
                "выбор промпта плана; {title} — название, {question} — один из трёх текстов ниже",
                "«{title}»: {question}\nИли загрузите свой готовый сценарий.",
            ),
            _t("ask_plan_question", "", "по какому промпту плана писать сценарий?"),
            _t("ask_plan_script_off", "", "генерация сценария выключена (/tools)."),
            _t("ask_plan_no_prompts", "", "промптов плана нет."),
            _t("plan_button", "кнопка промпта плана", "{title} ({minutes} мин)"),
            _t("button_own_script", "", "📄 Свой готовый сценарий"),
            _t("button_cancel", "", "Отмена"),
            _t("title_lost", "", "Название потерялось — начните заново: /new Название"),
            _t("create_failed", "", "Не получилось создать ролик: {error}"),
            _t(
                "created",
                "{how} — промпт плана или «свой сценарий»",
                "Создан ролик «{title}» ({how}).",
            ),
            _t("created_own_script", "", "свой сценарий"),
            _t(
                "created_hint_own_script",
                "подсказка под карточкой нового ролика со своим сценарием",
                "Пришлите сценарий файлом (.md, .txt, .docx) или текстом: /paste, потом "
                "сообщения с текстом, потом /done. Части делятся по заголовкам «Часть 1», "
                "«Глава 2» или # в Markdown.",
            ),
            _t(
                "created_hint",
                "подсказка под карточкой нового ролика",
                "Дальше — «Всё сразу» или по одному этапу.",
            ),
            _t("no_projects", "", "Роликов пока нет. Создайте: /new Название"),
            _t("choose_project", "/projects", "Выберите ролик:"),
            _t("project_not_found", "всплывашка", "Ролик не найден"),
            _t("project_load_failed", "", "Ролик не найден: {error}"),
            _t("card_job", "строка в карточке, пока идёт задача", "🔄 Идёт: {job} ({time})"),
            _t("button_text", "кнопка в карточке", "📄 Текст"),
            _t("button_refresh", "кнопка в карточке", "🔄 Обновить"),
            _t("button_stop_job", "кнопка в карточке, пока идёт задача", "⏹ Остановить «{job}»"),
            _t("no_script_yet", "/text до сценария", "Сценария ещё нет: /script"),
            _t("script_caption", "подпись к файлу сценария", "Сценарий «{title}»"),
        ],
    ),
    (
        "Задачи (сценарий, озвучка, кадры, монтаж)",
        [
            _t(
                "cant_start",
                "{missing} — список того, чего не хватает",
                "Не могу запустить «{job}»: не хватает\n• {missing}\n\n"
                "После правки .env перезапустите бота. Инструменты: /tools",
            ),
            _t("job_started", "{what} — что делает этап", "🕓 {job} — «{title}»: {what}."),
            _t("job_queue", "", "В очереди, впереди задач: {ahead}"),
            _t("job_queued", "ход работы", "🕓 {job} — {project}: в очереди"),
            _t("job_progress", "ход работы, первая строка", "🔄 {job} — {project}"),
            _t("job_step", "ход работы: какой шаг", "шаг {step}/{steps}: {name}"),
            _t("job_done", "", "✅ {job} — готово за {time}"),
            _t("job_stopped", "", "⏹ {job} — остановлено"),
            _t("job_failed", "", "❌ {job} — ошибка"),
            _t("job_result", "{head} — одна из трёх строк выше", "{head}: «{title}»"),
            _t(
                "job_stopped_kept",
                "после остановки монтажа",
                "Готовые кадры сохранены: следующий запуск продолжит с места остановки.",
            ),
            _t("job_skipped", "", "Пропущено — {reason}"),
            _t("button_stop", "под сообщением о ходе работы", "⏹ Остановить"),
            _t("button_stop_n", "/jobs", "⏹ Остановить №{n}"),
            _t("jobs_none", "/jobs", "Сейчас ничего не выполняется."),
            _t(
                "jobs_line",
                "/jobs; {where} — одна из двух строк ниже",
                "№{n} {job} — {project}: {where}",
            ),
            _t("jobs_running", "", "идёт {time}"),
            _t("jobs_waiting", "", "в очереди, впереди {ahead}"),
            _t("stopping", "всплывашка", "Останавливаю…"),
            _t("stopping_job", "/cancel", "Останавливаю «{job}»…"),
            _t("already_finished", "всплывашка", "Задача уже завершена"),
            _t("nothing_running", "/cancel", "Для текущего ролика ничего не выполняется."),
            _t("wait_job", "", "Дождитесь окончания задачи этого ролика."),
            _t(
                "file_too_big_to_send",
                "",
                "{caption}: {size} — больше, чем бот может отправить ({limit}). "
                "Файл на компьютере:\n{path}",
            ),
            _t("file_send_failed", "", "{caption}: не удалось отправить ({error}).\n{path}"),
        ],
    ),
    (
        "Тема и анализ ниш",
        [
            _t(
                "topic_ask",
                "/topic без текста",
                "Сейчас тема: «{topic}».\nНапишите новую тему одним сообщением.",
            ),
            _t("topic_set", "", "Тема: «{topic}»."),
            _t(
                "plan_old_topic",
                "если план уже написан",
                "План уже написан по старой теме — он не меняется сам.",
            ),
            _t(
                "niche_off",
                "/niche, когда анализ ниш выключен",
                "Анализ ниш выключен. Задайте тему сами: /new Название или /topic Тема.\n"
                "Включить снова: /tools",
            ),
            _t(
                "niche_ask",
                "/niche без текста",
                "В какой нише искать темы? Напишите одним сообщением, например: «космос», "
                "«история России», «загадки природы».",
            ),
            _t(
                "niche_no_key",
                "",
                "Для анализа ниш нужен YOUTUBE_API_KEY в .env (ключ YouTube Data API v3 из "
                "Google Cloud Console). После правки .env перезапустите бота.\n"
                "Тему можно задать и вручную: /new Название или /topic.",
            ),
            _t("niche_busy", "", "Уже ищу темы — дождитесь результата."),
            _t(
                "niche_start",
                "{ideas} — «идеи Claude, », «идеи Gemini, » или «подсказки поиска, »",
                "🔎 Ищу темы в нише «{niche}»: популярные ролики, {ideas}проверка каждой темы "
                "на YouTube. Обычно 1–2 минуты.",
            ),
            _t("niche_progress", "", "🔎 Ниша «{niche}»\n{progress}"),
            _t("niche_failed", "", "Не получилось подобрать темы: {error}"),
            _t("niche_pick", "под списком тем", "Нажмите тему — покажу подробности."),
            _t("niche_report_lost", "всплывашка", "Отчёт не найден — запустите /niche заново"),
            _t("button_niche_new", "", "🆕 Новый ролик с этой темой"),
            _t("button_niche_set", "", "📌 Тема для «{title}»"),
            _t("button_hide", "", "Скрыть кнопки"),
            _t(
                "niche_no_project",
                "",
                "Ролик не выбран: /projects — или «Новый ролик с этой темой».",
            ),
            _t("niche_topic_set", "", "Тема «{title}»: {topic}."),
        ],
    ),
    (
        "Инструменты (/tools)",
        [
            _t(
                "tools_head",
                "над списком инструментов",
                "Инструменты до монтажа. Выключенный не требует ключа — этот шаг вы делаете сами.",
            ),
            _t("button_tool_off", "", "⏸ Выключить: {tool}"),
            _t("button_tool_on", "", "▶️ Включить: {tool}"),
            _t("tool_now_on", "всплывашка", "{tool}: включён"),
            _t("tool_now_off", "всплывашка", "{tool}: выключен"),
            _t("env_write_failed", "", "Не удалось записать .env: {error}"),
        ],
    ),
    (
        "Свой сценарий",
        [
            _t(
                "paste_start",
                "/paste",
                "Вставьте сценарий для «{title}» — можно несколькими сообщениями подряд. "
                "Части делятся по строкам «Часть 1», «Глава 2» или # в Markdown, без них "
                "весь текст будет одной частью. В конце — /done, передумали — /cancel.",
            ),
            _t(
                "paste_progress",
                "",
                "Принято {messages} сообщ., {words} слов. Ещё текст — или /done.",
            ),
            _t("paste_cancelled", "", "Вставка сценария отменена."),
            _t("paste_nothing", "/done без /paste", "Нечего сохранять: начните с /paste."),
            _t("script_too_big", "", "Файл больше {limit}."),
            _t("script_read_failed", "", "Не получилось прочитать сценарий: {error}"),
            _t(
                "script_replace",
                "",
                "У «{title}» уже есть сценарий. Заменить его? Озвучка по частям и "
                "раскадровка старого текста будут сброшены.",
            ),
            _t("button_replace", "", "Заменить"),
            _t("script_saving", "", "Сохраняю сценарий…"),
            _t("script_lost", "", "Текст потерялся — пришлите снова."),
            _t("script_busy", "", "Сейчас идёт «{job}» — пришлите сценарий позже."),
            _t("script_save_failed", "", "Не получилось сохранить сценарий: {error}"),
            _t(
                "script_saved",
                "{parts_list} — строки по образцу ниже",
                "📄 Сценарий сохранён — частей: {parts}, слов: {words}.\n\n{parts_list}",
            ),
            _t("script_saved_part", "", "{n}. {title} — {words} слов"),
        ],
    ),
    (
        "Своя озвучка",
        [
            _t(
                "unknown_file",
                "",
                "Не знаю, что делать с этим файлом. Подходят:\n"
                "• сценарий: {script_types}\n"
                "• озвучка: {audio_types}\n"
                "• кадр для сцены: фото или видео с подписью «часть.сцена», например 3.7",
            ),
            _t(
                "audio_too_big",
                "",
                "Файл {size}, а бот может скачать не больше {limit} (ограничение Telegram).\n"
                "Варианты: сжать (например, в .opus или .m4a 64–96 кбит/с — час речи займёт "
                "≈30–40 МБ, поэтому длинный ролик лучше присылать по частям), загрузить на "
                "компьютере командой `youtubum voice import`, или поднять свой сервер Bot API "
                "(TELEGRAM_API_URL) — тогда лимит 2 ГБ.",
            ),
            _t("audio_where", "", "Куда поставить «{name}» в ролике «{title}»?"),
            _t("button_whole_video", "", "🎧 На весь ролик"),
            _t("button_part", "", "Часть {n}"),
            _t("uploading", "", "Загружаю…"),
            _t("downloading", "", "Скачиваю файл…"),
            _t("audio_lost", "", "Файл потерялся — пришлите его снова."),
            _t("audio_busy", "", "Сейчас идёт «{job}» — пришлите файл, когда закончится."),
            _t("audio_failed", "", "Не получилось загрузить озвучку: {error}"),
            _t(
                "audio_loaded",
                "{what} — одна из двух строк ниже",
                "🎙 Загружена озвучка {what}: {time}.",
            ),
            _t("audio_loaded_part", "", "части {n}"),
            _t("audio_loaded_whole", "", "всего ролика"),
        ],
    ),
    (
        "Сцены и свои кадры",
        [
            _t("no_storyboard", "", "Раскадровки ещё нет: /media"),
            _t("scenes_part", "/scenes", "{n}. {title} — сцен: {scenes}"),
            _t(
                "scenes_hint",
                "под списком частей",
                "Сцены части: /scenes 3. Свой кадр — фото или видео с подписью «часть.сцена», "
                "например 3.7",
            ),
            _t("scenes_no_part", "", "Нет части {n} в раскадровке."),
            _t("scenes_head", "/scenes 3", "Часть {n}. {title}"),
            _t("scene_own", "", "свой"),
            _t("scene_missing", "", "нет кадра"),
            _t(
                "scene_how",
                "фото или видео без подписи",
                "Чтобы поставить свой кадр, пришлите фото или видео с подписью «часть.сцена», "
                "например 3.7. Номера сцен: /scenes",
            ),
            _t(
                "scene_too_big",
                "",
                "Файл больше {limit} — так бот не скачает. Поставьте его на компьютере: "
                "youtubum media scene … --file",
            ),
            _t("scene_failed", "", "Не получилось поставить кадр: {error}"),
            _t(
                "scene_set",
                "{kind} — «видео» или «картинка»",
                "🎞 Сцена {chapter}.{scene}: теперь своя {kind}. Пересоберите ролик: /montage "
                "(перерендерится только эта сцена).",
            ),
            _t("scene_video", "", "видео"),
            _t("scene_image", "", "картинка"),
        ],
    ),
]

TEXTS: dict[str, Text] = {t.key: t for _, items in SECTIONS for t in items}
DEFAULTS: dict[str, str] = {k: t.default for k, t in TEXTS.items()}

_PLACEHOLDER = re.compile(r"\{(\w+)\}")


def fill(template: str, values: dict[str, object]) -> str:
    """Подставить {имя}. Незнакомые имена остаются как есть — так опечатка не ломает текст."""
    return _PLACEHOLDER.sub(
        lambda m: str(values[m.group(1)]) if m.group(1) in values else m.group(0), template
    )


class TextsError(ValueError):
    pass


def _read_toml(path: Path) -> dict:
    # Блокнот может сохранить файл с BOM и переводами строк Windows — это нормально
    return tomllib.loads(path.read_text(encoding="utf-8-sig"))


def _written_path(path: Path) -> Path:
    """Какие тексты по умолчанию мы сами вписали в файл (чтобы отличить их от правок)."""
    return path.with_name(f".{path.stem}.written.json")


def _load_written(path: Path) -> dict[str, str]:
    try:
        data = json.loads(_written_path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def _save_written(path: Path, written: dict[str, str]) -> None:
    _written_path(path).write_text(
        json.dumps(written, ensure_ascii=False, indent=1), encoding="utf-8"
    )


def load_overrides(path: Path) -> dict[str, str]:
    """Свои тексты из файла. Ошибка в файле — TextsError с номером строки.

    Текст, который в файле остался таким, каким его вписал YouTubum, своим не
    считается: если в обновлении текст по умолчанию поменяется, бот возьмёт новый.
    """
    try:
        data = _read_toml(path)
    except FileNotFoundError:
        return {}
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise TextsError(f"{path}: {exc}") from None
    written = _load_written(path)
    out: dict[str, str] = {}
    for key, value in data.items():
        if key not in TEXTS or not isinstance(value, str):
            continue
        value = value.replace("\r\n", "\n").strip("\n")
        if written.get(key) == value:
            continue  # не правили
        out[key] = value
    return out


def unknown_keys(path: Path) -> list[str]:
    try:
        data = _read_toml(path)
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return []
    return sorted(k for k in data if k not in TEXTS)


class BotTexts:
    """Тексты бота: свои из bot_texts.toml поверх стандартных; файл перечитывается при изменении."""

    def __init__(self, path: Path):
        self.path = path
        self._stamp: tuple[int, int] | None = None
        self._overrides: dict[str, str] = {}
        self.error: str | None = None
        self._reload()

    def _reload(self) -> None:
        try:
            st = self.path.stat()
            stamp = (st.st_mtime_ns, st.st_size)
        except OSError:
            stamp = None
        if stamp == self._stamp:
            return
        self._stamp = stamp
        try:
            self._overrides = load_overrides(self.path) if stamp else {}
            self.error = None
        except TextsError as exc:
            # ошибка в файле: остаются прежние тексты, бот работает дальше
            self.error = str(exc)
            log.warning("Тексты бота не прочитаны, работают прежние: %s", exc)
            return
        if stamp:
            log.info(
                "Тексты бота: своих %d из %d (%s)", len(self._overrides), len(TEXTS), self.path
            )

    def __call__(self, key: str, **values: object) -> str:
        self._reload()
        template = self._overrides.get(key, DEFAULTS[key])
        return fill(template, values)


# --- файл для правки ------------------------------------------------------------

HEADER = """\
# Тексты Telegram-бота YouTubum.
#
# Как поменять: исправьте текст между ''' и ''' и сохраните файл (в Блокноте — Ctrl+S).
# Бот подхватит изменения сам, перезапускать не нужно. Только меню команд
# (кнопка «/» в Telegram) обновляется после перезапуска бота.
#
# Слова в фигурных скобках, например {title} или {id}, бот заменяет сам (название
# ролика, ваш id…). Их можно переставить или убрать, но не переименовывать.
# Внутри текста нельзя писать три апострофа подряд.
#
# Чтобы вернуть текст по умолчанию — удалите его целиком (от имени до закрывающих ''').
# Новые тексты из обновлений YouTubum команда `youtubum texts` допишет в конец файла.
"""


def _entry(t: Text, value: str | None = None) -> str:
    text = t.default if value is None else value
    note = f"# {t.note}\n" if t.note else ""
    return f"{note}{t.key} = '''\n{text}'''\n"


def render_file() -> str:
    parts = [HEADER]
    for title, items in SECTIONS:
        parts.append(f"\n# ===== {title} =====\n")
        for t in items:
            parts.append("\n" + _entry(t))
    return "".join(parts)


def ensure_file(path: Path) -> list[str]:
    """Создать файл со всеми текстами или дописать недостающие. Возвращает добавленные ключи.

    Уже исправленные тексты не трогаются. Если файл с ошибкой — ничего не дописывается.
    """
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(render_file(), encoding="utf-8")
        _save_written(path, dict(DEFAULTS))
        return list(TEXTS)
    try:
        present = set(_read_toml(path))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        raise TextsError(f"{path}: {exc}") from None
    missing = [t for t in TEXTS.values() if t.key not in present]
    if missing:
        text = path.read_text(encoding="utf-8-sig")
        if not text.endswith("\n"):
            text += "\n"
        text += "\n# ===== Новые тексты (появились в обновлении) =====\n"
        text += "".join("\n" + _entry(t) for t in missing)
        path.write_text(text, encoding="utf-8")
        written = _load_written(path)
        written.update({t.key: t.default for t in missing})
        _save_written(path, written)
    return [t.key for t in missing]
