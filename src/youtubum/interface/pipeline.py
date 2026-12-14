"""Что бот умеет запускать и как он показывает состояние папки видео.

Здесь нет ничего про Telegram: только шаги CLI для каждого действия, тексты
карточки проекта и файлы с результатами. Поэтому всё это легко проверить тестами.
"""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

from youtubum.core.config import Settings
from youtubum.core.project import Stage, VideoProject

from .jobs import Step


@dataclass(frozen=True)
class Action:
    key: str
    title: str  # «Сценарий»
    button: str  # подпись кнопки
    description: str


ACTIONS: dict[str, Action] = {
    a.key: a
    for a in (
        Action("all", "Весь ролик", "▶️ Всё сразу", "сценарий → озвучка → кадры → монтаж"),
        Action("script", "Сценарий", "📝 Сценарий", "план и главы (Claude)"),
        Action("voice", "Озвучка", "🎙 Озвучка", "озвучить главы (Gemini TTS)"),
        Action("media", "Кадры", "🎞 Кадры", "раскадровка и футажи со стоков"),
        Action("montage", "Монтаж", "🎬 Монтаж", "собрать MP4 и файлы для ручного монтажа"),
        Action("export", "Файлы для монтажа", "✂️ Для монтажа", "только дорожки и проекты, без MP4"),
    )
}


def _voice_skip(project_root: Path):
    def check() -> str | None:
        m = VideoProject.load(project_root).manifest
        if m.voiceover_file:
            return "загружена озвучка всего ролика"
        return None

    return check


def _script_skip(project_root: Path):
    def check() -> str | None:
        p = VideoProject.load(project_root)
        if p.stage(Stage.SCRIPT).status == "done" and p.manifest.chapters:
            return "сценарий уже готов"
        return None

    return check


def build_steps(action: str, project_root: Path) -> list[Step]:
    root = str(project_root)
    script = Step("Сценарий", ["script", "all", root], when=_script_skip(project_root))
    voice = Step("Озвучка", ["voice", "generate", root], when=_voice_skip(project_root))
    media = Step("Кадры", ["media", "all", root])
    montage = Step("Монтаж", ["montage", "render", root])
    steps = {
        "script": [script],
        "voice": [voice],
        "media": [media],
        "montage": [montage],
        "export": [Step("Файлы для монтажа", ["montage", "export", root])],
        "all": [script, voice, media, montage],
    }
    if action not in steps:
        raise KeyError(action)
    return steps[action]


def missing_requirements(action: str, settings: Settings, project: VideoProject) -> list[str]:
    """Чего не хватает для действия: ключи в .env и FFmpeg. Пусто — можно запускать."""
    script_ready = project.stage(Stage.SCRIPT).status == "done" and bool(project.manifest.chapters)
    # раскадровку делает Claude, поэтому ключ нужен и при готовом сценарии
    needs_claude = action in ("media", "all") or (action == "script" and not script_ready)
    needs_tts = action in ("voice", "all") and not project.manifest.voiceover_file
    needs_ffmpeg = action in ("montage", "export", "all")
    missing = []
    if needs_claude and not settings.anthropic_api_key:
        missing.append("ANTHROPIC_API_KEY (Claude) в .env")
    if needs_tts and not settings.gemini_api_key:
        missing.append(
            "GEMINI_API_KEY (озвучка) в .env — или пришлите боту готовую озвучку аудиофайлом"
        )
    if needs_ffmpeg and not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        missing.append("FFmpeg на компьютере (ffmpeg и ffprobe в PATH)")
    return missing


# --- карточка проекта ---------------------------------------------------------

STAGE_NAMES = {
    Stage.PLAN: "План",
    Stage.SCRIPT: "Главы",
    Stage.VOICE: "Озвучка",
    Stage.MEDIA: "Кадры",
    Stage.MONTAGE: "Монтаж",
}
STATUS_ICONS = {"pending": "⚪️", "running": "🔄", "done": "✅", "failed": "❌", "skipped": "⏭"}


def minutes(seconds: float | None) -> str:
    if not seconds:
        return "0 мин"
    m, s = divmod(round(seconds), 60)
    return f"{m} мин {s:02d} с" if m else f"{s} с"


def human_size(n: int) -> str:
    size = float(n)
    for unit in ("Б", "КБ", "МБ"):
        if size < 1024:
            return f"{size:.0f} {unit}"
        size /= 1024
    return f"{size:.1f} ГБ"


def project_card(project: VideoProject) -> str:
    """Короткое описание папки видео: этапы, главы, озвучка, кадры, результат."""
    m = project.manifest
    lines = [f"🎬 {m.title}"]
    if m.topic != m.title:
        lines.append(f"Тема: {m.topic}")
    if m.notes.get("topic_source") == "niche":
        score = m.notes.get("niche_score")
        lines.append("Тема из анализа ниш" + (f", балл {score}/100" if score else ""))
    plan = m.plan_prompt_id or "не выбран"
    length = f", {m.target_minutes} мин" if m.target_minutes else ""
    if m.notes.get("script_source") == "imported":
        lines.append("Сценарий: загружен готовым")
    else:
        lines.append(f"Промпт плана: {plan}{length}")
    lines.append(f"Папка: {m.id}")
    lines.append("")
    for stage, name in STAGE_NAMES.items():
        st = m.stages.get(stage)
        status = st.status if st else "pending"
        line = f"{STATUS_ICONS.get(status, '•')} {name}"
        if status == "failed" and st and st.error:
            line += f": {st.error[:150]}"
        lines.append(line)

    if m.chapters:
        words = sum(_word_count(project, c.script_file) for c in m.chapters)
        written = sum(1 for c in m.chapters if c.script_file)
        lines.append("")
        lines.append(f"Частей: {len(m.chapters)}, написано {written}, ≈{words} слов")
    if m.voiceover_file:
        lines.append(f"Озвучка всего ролика: {minutes(m.voiceover_duration)} (загружена)")
    else:
        voiced = [c for c in m.chapters if c.audio_file]
        if voiced:
            total = sum(c.audio_duration or 0 for c in voiced)
            imported = sum(1 for c in voiced if c.audio_source == "imported")
            extra = f", своих файлов {imported}" if imported else ""
            lines.append(
                f"Озвучено частей: {len(voiced)}/{len(m.chapters)}, {minutes(total)}{extra}"
            )
    shots = sum(len(c.media) for c in m.chapters)
    if shots:
        lines.append(f"Кадров подобрано: {shots}")
    final = project.root / "render" / "final.mp4"
    if final.is_file():
        lines.append(f"Готовый ролик: {human_size(final.stat().st_size)}")
    return "\n".join(lines)


def _word_count(project: VideoProject, rel: str | None) -> int:
    if not rel:
        return 0
    try:
        return len(project.path(rel).read_text(encoding="utf-8").split())
    except OSError:
        return 0


def script_bundle(project: VideoProject) -> str | None:
    """План и все написанные главы одним текстом — удобно читать с телефона."""
    m = project.manifest
    parts: list[str] = []
    if m.plan_file and project.path(m.plan_file).is_file():
        parts.append("# План\n\n" + project.path(m.plan_file).read_text(encoding="utf-8").strip())
    for c in m.chapters:
        if c.script_file and project.path(c.script_file).is_file():
            text = project.path(c.script_file).read_text(encoding="utf-8").strip()
            parts.append(f"# Часть {c.index}. {c.title}\n\n{text}")
    if not parts:
        return None
    return f"{m.title}\n\n" + "\n\n\n".join(parts) + "\n"


@dataclass
class ResultFile:
    path: Path
    caption: str


def result_files(project: VideoProject, action: str) -> list[ResultFile]:
    """Файлы, которые стоит прислать после действия (если они есть)."""
    root = project.root
    files: list[ResultFile] = []
    if action in ("montage", "all"):
        files.append(ResultFile(root / "render" / "final.mp4", "Готовый ролик"))
    if action in ("montage", "export", "all"):
        files.append(ResultFile(root / "render" / "youtube-chapters.txt", "Таймкоды для описания"))
    if action in ("media", "montage", "all"):
        files.append(ResultFile(root / "media" / "credits.md", "Авторы и лицензии кадров"))
    return [f for f in files if f.path.is_file()]


# --- загрузка готовой озвучки ---------------------------------------------------


def parse_chapter_caption(caption: str | None) -> int | None:
    """Подпись к аудиофайлу: «3», «часть 3», «гл. 3» → 3; «весь», «всё», «ролик» → 0.

    Возвращает номер части, 0 для озвучки всего ролика, None — если подписи нет
    или она непонятна (тогда бот спросит кнопками).
    """
    if not caption:
        return None
    text = caption.strip().lower()
    if any(w in text for w in ("весь", "всё", "все", "целиком", "ролик", "whole", "all")):
        return 0
    digits = "".join(ch if ch.isdigit() else " " for ch in text).split()
    if len(digits) == 1:
        n = int(digits[0])
        return n if n > 0 else None
    return None
