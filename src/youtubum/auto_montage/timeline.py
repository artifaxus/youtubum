"""Монтажный лист: где на шкале времени стоит каждый кадр и каждый кусок озвучки.

Источник правды — project.json. Озвучка задаёт длину ролика:

- если загружен файл на весь ролик (`voiceover_file`), берётся он, а границы глав
  внутри него оцениваются пропорционально длине глав (длительность их озвучки,
  если она есть, иначе число слов в тексте, иначе объём из плана);
- иначе главы `audio/chNN.*` идут подряд с короткой паузой между ними.

Кадр главы стоит с `start × длительность главы` до начала следующего кадра.
Сцена без кадра в манифест не попадает, поэтому соседний кадр просто
растягивается; глава совсем без кадров закрывается последним кадром предыдущей.
Последний кадр держится до конца ролика (с «хвостом» после озвучки).

Все времена кадров считаются в кадрах (frames) при заданной частоте: так
шкала совпадает в MP4, в проекте Premiere/Resolve и в нарезке для CapCut.
"""

from __future__ import annotations

import math
import struct
import zlib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from youtubum.core.project import Chapter, MediaItem, VideoProject

from .ffmpeg import MediaInfo, MontageError

Probe = Callable[[Path], MediaInfo]


@dataclass
class Shot:
    """Один кадр на шкале: футаж или картинка."""

    n: int  # порядковый номер в ролике, с 1
    chapter: int
    scene: int | None
    file: str  # путь в папке видео: media/ch01_003.mp4
    kind: Literal["video", "image"]
    start: int  # кадр начала на шкале
    frames: int  # длина на шкале
    src_in: int = 0  # с какого кадра исходника начинать (видео)
    src_frames: int | None = None  # длина исходника в кадрах (видео)
    width: int | None = None
    height: int | None = None
    zoom_in: bool = True  # направление медленного наезда для картинок
    source: str | None = None
    author: str | None = None

    @property
    def end(self) -> int:
        return self.start + self.frames

    @property
    def loops(self) -> bool:
        """Футаж короче своего места на шкале и проигрывается по кругу."""
        return self.kind == "video" and (self.src_frames or self.frames) < self.frames

    def pieces(self) -> list[tuple[int, int, int]]:
        """Куски исходника по порядку: (кадр шкалы, вход в исходнике, длина).

        Видео короче места повторяется с начала; картинка — один кусок.
        """
        if self.kind != "video" or not self.src_frames:
            return [(self.start, 0, self.frames)]
        out: list[tuple[int, int, int]] = []
        pos, src_in, left = self.start, self.src_in, self.frames
        while left > 0:
            length = min(left, self.src_frames - src_in)
            out.append((pos, src_in, length))
            pos, left, src_in = pos + length, left - length, 0
        return out


@dataclass
class VoicePart:
    file: str  # путь в папке видео
    start: float  # секунды на шкале
    duration: float  # секунды (сколько брать из файла)
    chapter: int | None = None


@dataclass
class ChapterSpan:
    index: int
    title: str
    start: float  # секунды
    end: float


@dataclass
class Timeline:
    fps: int
    width: int
    height: int
    shots: list[Shot]
    voice: list[VoicePart]
    voice_end: float  # конец озвучки, секунды
    duration: float  # длина ролика с «хвостом», секунды
    chapters: list[ChapterSpan]
    whole_voiceover: bool  # озвучка одним файлом на весь ролик
    warnings: list[str] = field(default_factory=list)

    @property
    def frames(self) -> int:
        return self.shots[-1].end if self.shots else 0

    def frame(self, seconds: float) -> int:
        return round(seconds * self.fps)


def _words(project: VideoProject, ch: Chapter) -> int:
    if ch.script_file:
        path = project.path(ch.script_file)
        if path.is_file():
            return len(path.read_text(encoding="utf-8").split())
    return 0


def _chapter_weights(project: VideoProject, chapters: list[Chapter]) -> list[float]:
    """Относительная длина глав внутри общей озвучки."""
    for getter in (
        lambda c: c.audio_duration or 0,
        lambda c: _words(project, c),
        lambda c: c.target_words or 0,
        lambda c: c.target_minutes or 0,
    ):
        values = [float(getter(c)) for c in chapters]
        if all(v > 0 for v in values):
            return values
    return [1.0] * len(chapters)


def _voice_parts(
    project: VideoProject, probe: Probe, pause: float
) -> tuple[list[VoicePart], list[ChapterSpan], bool]:
    m = project.manifest
    chapters = sorted(m.chapters, key=lambda c: c.index)
    if m.voiceover_file:
        path = project.path(m.voiceover_file)
        if not path.is_file():
            raise MontageError(f"Нет файла озвучки {m.voiceover_file}: загрузите его заново")
        total = probe(path).duration or m.voiceover_duration
        if not total:
            raise MontageError(f"Не удалось узнать длительность {m.voiceover_file}")
        weights = _chapter_weights(project, chapters)
        spans, t = [], 0.0
        for ch, w in zip(chapters, weights, strict=True):
            d = total * w / sum(weights)
            spans.append(ChapterSpan(ch.index, ch.title, t, t + d))
            t += d
        return [VoicePart(m.voiceover_file, 0.0, total)], spans, True

    if not chapters:
        raise MontageError("В проекте нет ни глав, ни озвучки: сначала сценарий и `youtubum voice`")
    missing = [
        str(c.index)
        for c in chapters
        if not (c.audio_file and project.path(c.audio_file).is_file())
    ]
    if missing:
        raise MontageError(
            f"Нет озвучки частей {', '.join(missing)}: `youtubum voice generate` "
            "или `youtubum voice import`"
        )
    parts, spans, t = [], [], 0.0
    for i, ch in enumerate(chapters):
        assert ch.audio_file
        d = probe(project.path(ch.audio_file)).duration or ch.audio_duration
        if not d:
            raise MontageError(f"Не удалось узнать длительность {ch.audio_file}")
        parts.append(VoicePart(ch.audio_file, t, d, ch.index))
        gap = pause if i < len(chapters) - 1 else 0.0
        spans.append(ChapterSpan(ch.index, ch.title, t, t + d + gap))
        t += d + gap
    return parts, spans, False


BACKGROUND_FILE = "media/background.png"
BACKGROUND_RGB = (17, 17, 20)  # почти чёрный


def _png(width: int, height: int, rgb: tuple[int, int, int]) -> bytes:
    """Однотонная картинка PNG без сторонних библиотек."""

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    row = b"\x00" + bytes(rgb) * width
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(row * height, 9))
        + chunk(b"IEND", b"")
    )


def background_item(project: VideoProject, width: int, height: int) -> MediaItem:
    """Тёмный фон вместо кадров: когда подбор кадров выключен (YOUTUBUM_TOOL_MEDIA=off)."""
    path = project.path(BACKGROUND_FILE)
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(_png(width, height, BACKGROUND_RGB))
    return MediaItem(file=BACKGROUND_FILE, kind="image", source="local")


def build_timeline(
    project: VideoProject,
    probe: Probe,
    *,
    fps: int = 30,
    width: int = 1920,
    height: int = 1080,
    chapter_pause: float = 0.8,
    tail: float = 2.0,
    background: bool = False,
) -> Timeline:
    """background=True: если кадров нет совсем, каждая часть идёт на тёмном фоне."""
    voice, spans, whole = _voice_parts(project, probe, chapter_pause)
    voice_end = max(p.start + p.duration for p in voice)
    duration = voice_end + tail
    warnings: list[str] = []

    # (время начала, глава, кадр) по всем главам подряд
    starts: list[tuple[float, Chapter, MediaItem]] = []
    by_index = {c.index: c for c in project.manifest.chapters}
    for span in spans:
        ch = by_index[span.index]
        items = [i for i in ch.media if project.path(i.file).is_file()]
        lost = len(ch.media) - len(items)
        if lost:
            warnings.append(f"Часть {ch.index}: {lost} файл(ов) кадров не найдено, пропущены")
        if not items:
            warnings.append(f"Часть {ch.index}: нет кадров, её закроет соседний кадр")
            continue
        if all(i.start is not None for i in items):
            items.sort(key=lambda i: (i.start, i.scene or 0))
            fractions = [min(max(i.start or 0.0, 0.0), 1.0) for i in items]
        else:  # кадры без долей: делим главу поровну
            fractions = [k / len(items) for k in range(len(items))]
        length = span.end - span.start
        for frac, item in zip(fractions, items, strict=True):
            starts.append((span.start + frac * length, ch, item))
    if not starts and background:
        item = background_item(project, width, height)
        warnings.append("Кадров нет: ролик собран на тёмном фоне (подбор кадров выключен)")
        if spans:
            starts = [(span.start, by_index[span.index], item) for span in spans]
        else:
            starts = [(0.0, Chapter(index=1, title=project.manifest.title), item)]
    if not starts:
        raise MontageError("Нет ни одного кадра: сначала `youtubum media all`")

    total_frames = round(duration * fps)
    marks = [0] + [round(t * fps) for t, _, _ in starts[1:]] + [total_frames]
    shots: list[Shot] = []
    for k, (_, ch, item) in enumerate(starts):
        begin, end = max(marks[k], shots[-1].end if shots else 0), marks[k + 1]
        if end <= begin:  # кадр съеден соседями (сцена короче кадра)
            continue
        path = project.path(item.file)
        info = probe(path)
        kind = item.kind
        if kind == "video" and not info.duration:
            warnings.append(f"{item.file}: не удалось прочитать длительность, кадр пропущен")
            continue
        shot = Shot(
            n=len(shots) + 1,
            chapter=ch.index,
            scene=item.scene,
            file=item.file,
            kind=kind,
            start=begin,
            frames=end - begin,
            width=info.width or item.width,
            height=info.height or item.height,
            source=item.source,
            author=item.author,
        )
        if kind == "video":
            assert info.duration
            # последний кадр файла не трогаем: у стоков он бывает битым
            shot.src_frames = max(1, math.floor(info.duration * fps) - 1)
            if shot.src_frames > shot.frames:  # берём середину футажа: там обычно самое живое
                shot.src_in = (shot.src_frames - shot.frames) // 2
        else:
            shot.zoom_in = len(shots) % 2 == 0
        shots.append(shot)
    if not shots:
        raise MontageError("Не удалось поставить ни одного кадра")
    # пропущенный кадр отдаёт своё место предыдущему; первый всегда с нуля
    shots[0].frames += shots[0].start
    shots[0].start = 0
    for prev, cur in zip(shots, shots[1:], strict=False):
        prev.frames = cur.start - prev.start
    shots[-1].frames = total_frames - shots[-1].start
    for s in shots:
        if s.kind == "video" and s.src_frames and s.src_in + s.frames > s.src_frames:
            s.src_in = max(0, s.src_frames - s.frames)

    return Timeline(
        fps=fps,
        width=width,
        height=height,
        shots=shots,
        voice=voice,
        voice_end=voice_end,
        duration=total_frames / fps,
        chapters=spans,
        whole_voiceover=whole,
        warnings=warnings,
    )


def timecode(seconds: float, fps: int | None = None) -> str:
    """00:01:02 (или 00:01:02:15 с кадрами, если задан fps)."""
    if fps:
        total = round(seconds * fps)
        s, f = divmod(total, fps)
        h, rest = divmod(s, 3600)
        return f"{h:02d}:{rest // 60:02d}:{rest % 60:02d}:{f:02d}"
    s = int(seconds)
    h, rest = divmod(s, 3600)
    return f"{h:02d}:{rest // 60:02d}:{rest % 60:02d}"


def youtube_chapters(timeline: Timeline) -> str:
    """Таймкоды глав для описания ролика на YouTube."""
    lines = []
    for span in timeline.chapters:
        s = int(span.start)
        h, rest = divmod(s, 3600)
        stamp = f"{h}:{rest // 60:02d}:{rest % 60:02d}" if h else f"{rest // 60}:{rest % 60:02d}"
        lines.append(f"{stamp} {span.title}")
    return "\n".join(lines) + "\n"
