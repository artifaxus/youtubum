"""Раскадровка: глава сценария → сцены с поисковыми запросами.

Текст главы режется на предложения и нумеруется. Claude группирует идущие подряд
предложения в сцены (≈ YOUTUBUM_MEDIA_SCENE_SECONDS секунд чтения каждая) и для
каждой сцены пишет короткий англоязычный запрос для стоков: что показать в кадре.

Положение сцены внутри главы хранится долями от 0 до 1 (по числу слов), поэтому
раскадровку можно делать до озвучки: монтаж умножит доли на длительность аудио.

Результат — media/scenes.json. Его можно править руками (запросы, вид кадра)
и затем запускать `youtubum media fetch`.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Iterable
from typing import Literal, Protocol

from pydantic import BaseModel, Field

from youtubum.core.api_errors import claude_errors
from youtubum.core.project import Chapter, VideoProject

Progress = Callable[[str], None]

SCENES_FILE = "media/scenes.json"

_SENTENCE_RE = re.compile(r"(?<=[.!?…»])\s+(?=[«\"(\-–—A-ZА-ЯЁ0-9])")


class SceneError(Exception):
    pass


def _noop(_: str) -> None:
    pass


# --- данные --------------------------------------------------------------------


class SceneDraft(BaseModel):
    """Ответ Claude по одной сцене."""

    start: int = Field(description="Номер первого предложения сцены")
    kind: Literal["video", "image"] = Field(
        description="video — стоковый футаж; image — фото или картинка "
        "(для конкретных людей, мест, документов, исторических событий)"
    )
    query: str = Field(
        description="Запрос для стоков на английском, 2–5 слов: что видно в кадре "
        "(предмет, место, действие, атмосфера), без имён собственных"
    )
    alt_query: str = Field(description="Запасной, более общий запрос на английском, 1–3 слова")
    wiki_query: str | None = Field(
        default=None,
        description="Только если в сцене упоминается конкретный реальный человек, место, "
        "событие или объект: запрос для Wikimedia Commons на английском "
        "(имя/название), иначе null",
    )


class SceneDrafts(BaseModel):
    scenes: list[SceneDraft]


class Scene(BaseModel):
    n: int  # номер сцены в главе, с 1
    start: float  # доля главы, 0..1
    end: float
    text: str  # что звучит за кадром
    kind: Literal["video", "image"] = "video"
    query: str
    alt_query: str | None = None
    wiki_query: str | None = None
    # Кадры, которые не подошли («pexels:12345»): при повторном подборе их не брать
    exclude: list[str] = Field(default_factory=list)


class ChapterScenes(BaseModel):
    index: int
    title: str
    words: int
    est_seconds: float | None = None
    scenes: list[Scene]


class Storyboard(BaseModel):
    scene_seconds: float
    chapters: list[ChapterScenes] = Field(default_factory=list)

    def chapter(self, index: int) -> ChapterScenes | None:
        return next((c for c in self.chapters if c.index == index), None)


def load_storyboard(project: VideoProject) -> Storyboard | None:
    path = project.path(SCENES_FILE)
    if not path.is_file():
        return None
    return Storyboard.model_validate_json(path.read_text(encoding="utf-8"))


def save_storyboard(project: VideoProject, board: Storyboard) -> None:
    path = project.path(SCENES_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    board.chapters.sort(key=lambda c: c.index)
    data = board.model_dump(mode="json")
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


# --- разбиение текста --------------------------------------------------------------


def split_sentences(text: str) -> list[str]:
    out: list[str] = []
    for para in re.split(r"\n\s*\n", text):
        para = " ".join(para.split())
        if para:
            out.extend(s.strip() for s in _SENTENCE_RE.split(para) if s.strip())
    return out


def normalize_starts(starts: Iterable[int], count: int) -> list[int]:
    """Отсортировать, убрать дубли и выход за границы, начать с 1."""
    clean = sorted({s for s in starts if 1 <= s <= count})
    if not clean or clean[0] != 1:
        clean.insert(0, 1)
    return clean


def build_scenes(sentences: list[str], drafts: list[SceneDraft]) -> list[Scene]:
    """Перевести номера предложений в доли главы (по словам)."""
    by_start = {d.start: d for d in drafts}
    starts = normalize_starts(by_start, len(sentences))
    words = [len(s.split()) for s in sentences]
    total = sum(words) or 1
    scenes = []
    prev: SceneDraft | None = None
    for i, start in enumerate(starts):
        stop = starts[i + 1] if i + 1 < len(starts) else len(sentences) + 1
        draft = by_start.get(start) or prev  # начало главы без сцены — берём соседнюю
        if draft is None:
            draft = min(drafts, key=lambda d: d.start)
        prev = draft
        before = sum(words[: start - 1])
        inside = sum(words[start - 1 : stop - 1])
        scenes.append(
            Scene(
                n=i + 1,
                start=round(before / total, 4),
                end=round((before + inside) / total, 4) if stop <= len(sentences) else 1.0,
                text=" ".join(sentences[start - 1 : stop - 1]),
                kind=draft.kind,
                query=draft.query.strip(),
                alt_query=(draft.alt_query or "").strip() or None,
                wiki_query=(draft.wiki_query or "").strip() or None,
            )
        )
    return scenes


# --- Claude ------------------------------------------------------------------------


class ScenePlanner(Protocol):
    def plan(self, prompt: str) -> SceneDrafts: ...


SCENE_INSTRUCTIONS = """\
Ты — режиссёр монтажа YouTube-ролика на тему «{topic}». Ниже — текст одной части
закадрового текста («{title}»), разбитый на пронумерованные предложения.

Раздели часть на сцены: каждая сцена — несколько идущих подряд предложений, которые
закрываются одним кадром (футажом или картинкой). Сцена — примерно {words_per_scene}
слов (≈{seconds:g} с чтения), всего около {scenes} сцен; границы ставь там, где меняется
то, что логично показывать. Для каждой сцены укажи номер её первого предложения
(первая сцена начинается с 1) и что искать на стоках:

- query — на английском, 2–5 слов, конкретный визуальный образ (предмет, место,
  действие, атмосфера), который найдётся на Pexels/Pixabay; без имён собственных
  и абстракций; соседние сцены не должны повторять друг друга;
- alt_query — запасной более общий запрос на английском;
- kind — video по умолчанию (стоковое видео живее), image — когда нужен конкретный
  реальный человек, место, документ, карта или историческое событие;
- wiki_query — только для конкретных реальных людей, мест, событий и объектов:
  как их искать на Wikimedia Commons (на английском), иначе null.

Текст части:

{numbered}
"""


def scene_prompt(
    topic: str, title: str, sentences: list[str], scene_seconds: float, words_per_minute: int
) -> str:
    words = sum(len(s.split()) for s in sentences)
    per_scene = max(5, round(scene_seconds * words_per_minute / 60))
    numbered = "\n".join(f"{i}. {s}" for i, s in enumerate(sentences, 1))
    return SCENE_INSTRUCTIONS.format(
        topic=topic,
        title=title,
        words_per_scene=per_scene,
        seconds=scene_seconds,
        scenes=max(1, round(words / per_scene)),
        numbered=numbered,
    )


class ClaudeScenePlanner:
    """Раскадровка через Claude со структурированным ответом."""

    name = "Claude"

    def __init__(self, model: str, api_key: str | None = None, effort: str = "medium"):
        import anthropic

        from youtubum.script_generator.llm import Usage

        self.model = model
        self.effort = effort
        self.usage = Usage()
        self._client = anthropic.Anthropic(api_key=api_key, max_retries=4)

    def plan(self, prompt: str) -> SceneDrafts:
        with claude_errors(SceneError, self.model):
            return self._plan(prompt)

    def _plan(self, prompt: str) -> SceneDrafts:
        # Потоком: SDK отказывается слать без потока запрос с max_tokens > ~21 тыс.
        # («Streaming is required for operations that may take longer than 10 minutes»).
        with self._client.messages.stream(
            model=self.model,
            max_tokens=32000,
            output_config={"effort": self.effort},
            messages=[{"role": "user", "content": prompt}],
            output_format=SceneDrafts,
        ) as stream:
            response = stream.get_final_message()
        self.usage.add(response.usage.input_tokens, response.usage.output_tokens)
        if response.stop_reason == "refusal":
            raise SceneError("Claude отказался делать раскадровку (refusal)")
        if response.stop_reason == "max_tokens":
            raise SceneError("Раскадровка обрезана на лимите токенов")
        parsed = response.parsed_output
        if parsed is None or not parsed.scenes:
            raise SceneError("Claude не вернул ни одной сцены")
        return parsed


class GeminiScenePlanner:
    """Раскадровка через Gemini — когда ключа Claude нет (YOUTUBUM_HELPER_LLM)."""

    name = "Gemini"

    def __init__(self, model: str, api_key: str | None = None, effort: str = "medium"):
        from youtubum.core.gemini_text import GeminiJSON
        from youtubum.script_generator.llm import Usage

        self.model = model
        self.usage = Usage()
        self._llm = GeminiJSON(model, api_key=api_key, effort=effort)

    def plan(self, prompt: str) -> SceneDrafts:
        result = self._llm.parse(prompt, SceneDrafts, SceneError)
        u, llm = self.usage, self._llm
        u.calls, u.input_tokens, u.output_tokens = llm.calls, llm.input_tokens, llm.output_tokens
        if not result.scenes:
            raise SceneError("Gemini не вернул ни одной сцены")
        return result


# --- этап -----------------------------------------------------------------------


def _chapter_seconds(ch: Chapter, words: int, words_per_minute: int) -> float:
    if ch.audio_duration:
        return round(ch.audio_duration, 1)
    return round(words / words_per_minute * 60, 1)


def plan_chapter(
    project: VideoProject,
    ch: Chapter,
    planner: ScenePlanner,
    scene_seconds: float,
    words_per_minute: int,
) -> ChapterScenes:
    if not ch.script_file or not project.path(ch.script_file).is_file():
        raise SceneError(f"У части {ch.index} нет текста: сначала `youtubum script chapters`")
    text = project.path(ch.script_file).read_text(encoding="utf-8")
    sentences = split_sentences(text)
    if not sentences:
        raise SceneError(f"Часть {ch.index}: пустой текст")
    prompt = scene_prompt(
        project.manifest.topic, ch.title, sentences, scene_seconds, words_per_minute
    )
    drafts = planner.plan(prompt).scenes
    words = sum(len(s.split()) for s in sentences)
    return ChapterScenes(
        index=ch.index,
        title=ch.title,
        words=words,
        est_seconds=_chapter_seconds(ch, words, words_per_minute),
        scenes=build_scenes(sentences, drafts),
    )


def plan_storyboard(
    project: VideoProject,
    planner: ScenePlanner,
    scene_seconds: float = 8.0,
    words_per_minute: int = 130,
    only: Iterable[int] | None = None,
    force: bool = False,
    on_progress: Progress = _noop,
) -> list[int]:
    """Раскадровать главы; уже раскадрованные пропускаются (кроме only/force)."""
    m = project.manifest
    if not m.chapters:
        raise SceneError("В проекте нет частей: сначала `youtubum script plan`")
    wanted = set(only or [])
    unknown = wanted - {c.index for c in m.chapters}
    if unknown:
        raise SceneError(f"Нет частей с номерами {sorted(unknown)}")
    board = load_storyboard(project) or Storyboard(scene_seconds=scene_seconds)
    board.scene_seconds = scene_seconds
    done = []
    for ch in m.chapters:
        if wanted and ch.index not in wanted:
            continue
        if not wanted and not force and board.chapter(ch.index):
            continue
        on_progress(f"Раскадровка части {ch.index}/{len(m.chapters)}: {ch.title}…")
        result = plan_chapter(project, ch, planner, scene_seconds, words_per_minute)
        board.chapters = [c for c in board.chapters if c.index != ch.index] + [result]
        save_storyboard(project, board)  # после каждой главы: не терять сделанное
        done.append(ch.index)
        on_progress(f"Часть {ch.index}: {len(result.scenes)} сцен")
    return done
