"""Подбор и скачивание кадров по раскадровке (media/scenes.json).

Для каждой сцены по очереди пробуются источники и запросы, пока не найдётся
кадр, который ещё не использован в ролике:

- сцена `video`:  стоковое видео по query, затем по alt_query (Pexels → Pixabay),
                  затем Wikimedia по wiki_query, затем стоковые фото;
- сцена `image`:  Wikimedia по wiki_query, стоковые фото, затем видео.

Файлы ложатся в media/chNN_SSS.<ext> (NN — часть, SSS — сцена), а описание —
в project.json → chapters[].media с долями start/end для монтажа. Повторный
запуск докачивает только недостающие сцены. Авторы и лицензии собираются
в media/credits.md — его удобно вставить в описание ролика.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

import httpx2 as httpx

from youtubum.core.project import Chapter, MediaItem, Stage, VideoProject

from .scenes import (
    ChapterScenes,
    Scene,
    Storyboard,
    load_storyboard,
    save_storyboard,
)
from .sources import Candidate, Kind, RateLimited, Source, SourceError

Progress = Callable[[str], None]

CREDITS_FILE = "media/credits.md"
VIDEO_EXTENSIONS = frozenset({".mp4", ".mov", ".webm", ".mkv", ".m4v"})
IMAGE_EXTENSIONS = frozenset({".jpg", ".jpeg", ".png", ".webp"})

VIDEO_SOURCES = ("pexels", "pixabay")
IMAGE_SOURCES = ("pexels", "pixabay", "wikimedia")


class MediaError(Exception):
    pass


def _noop(_: str) -> None:
    pass


def media_file(chapter: int, scene: int, ext: str) -> str:
    return f"media/ch{chapter:02d}_{scene:03d}{ext}"


def item_key(source: str, source_id: str | None) -> str:
    return f"{source}:{source_id}"


# --- поиск ---------------------------------------------------------------------


@dataclass
class Searcher:
    """Перебирает источники и запросы; выключает источник, упёршийся в лимит."""

    sources: dict[str, Source]
    on_progress: Progress = _noop
    disabled: set[str] = field(default_factory=set)
    searches: int = 0

    def _search(self, name: str, query: str, kind: Kind) -> list[Candidate]:
        source = self.sources.get(name)
        if source is None or name in self.disabled or not query:
            return []
        try:
            self.searches += 1
            return source.search(query, kind)
        except RateLimited as exc:
            self.disabled.add(name)
            self.on_progress(f"⚠ {exc}; до конца прогона {name} выключен")
        except SourceError as exc:
            self.disabled.add(name)
            self.on_progress(f"⚠ {exc}; до конца прогона {name} выключен")
        except httpx.HTTPError as exc:
            self.on_progress(f"⚠ {name}: {exc}")
        return []

    def attempts(self, scene: Scene) -> list[tuple[str, Kind, str]]:
        queries = [q for q in (scene.query, scene.alt_query) if q]
        # Порядок источников — как в настройках (YOUTUBUM_MEDIA_SOURCES)
        video_src = [s for s in self.sources if s in VIDEO_SOURCES]
        image_src = [s for s in self.sources if s in IMAGE_SOURCES]
        video = [(s, "video", q) for q in queries for s in video_src]
        image = [(s, "image", q) for q in queries for s in image_src]
        wiki = [("wikimedia", "image", scene.wiki_query)] if scene.wiki_query else []
        if scene.kind == "image":
            return wiki + image + video
        return video + wiki + image

    def find(self, scene: Scene, used: set[str]) -> tuple[Candidate, str] | None:
        skip = used | set(scene.exclude)
        for name, kind, query in self.attempts(scene):
            for c in self._search(name, query, kind):
                if item_key(c.source, c.source_id) not in skip:
                    return c, query
        return None


# --- скачивание -------------------------------------------------------------------


def download(client: httpx.Client, url: str, dest: Path) -> None:
    """Скачать во временный файл рядом и атомарно переименовать."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=".dl.", suffix=dest.suffix)
    try:
        with os.fdopen(fd, "wb") as f, client.stream("GET", url) as r:
            if r.status_code >= 400:
                raise MediaError(f"HTTP {r.status_code} при скачивании {url}")
            for chunk in r.iter_bytes():
                f.write(chunk)
        if Path(tmp).stat().st_size == 0:
            raise MediaError(f"Пустой файл: {url}")
        os.replace(tmp, dest)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


# --- этап --------------------------------------------------------------------------


@dataclass
class FetchReport:
    downloaded: int = 0
    kept: int = 0
    missing: list[tuple[int, int]] = field(default_factory=list)  # (часть, сцена)
    searches: int = 0


def _existing(project: VideoProject, item: MediaItem) -> bool:
    return project.path(item.file).is_file()


def _used_keys(project: VideoProject, skip_chapter: int | None = None) -> set[str]:
    return {
        item_key(i.source, i.source_id)
        for c in project.manifest.chapters
        if c.index != skip_chapter
        for i in c.media
        if i.source != "local"
    }


def _keep(project: VideoProject, item: MediaItem, scene: Scene | None, redo: bool) -> bool:
    """Оставить ли уже скачанный кадр сцены."""
    if scene is None or not _existing(project, item):
        return False
    if item.source == "local":
        return True  # файл пользователя не трогаем никогда
    if redo or item_key(item.source, item.source_id) in scene.exclude:
        return False
    # Запрос сцены поменяли руками — кадр надо подобрать заново
    return item.query in (scene.query, scene.alt_query, scene.wiki_query)


def fetch_chapter(
    project: VideoProject,
    ch: Chapter,
    cs: ChapterScenes,
    searcher: Searcher,
    client: httpx.Client,
    redo: bool = False,
    workers: int = 4,
    on_progress: Progress = _noop,
) -> FetchReport:
    report = FetchReport()
    scenes = {s.n: s for s in cs.scenes}
    kept: dict[int, MediaItem] = {}
    stale: list[MediaItem] = []
    for item in ch.media:
        scene = scenes.get(item.scene or 0)
        if _keep(project, item, scene, redo):
            item.start, item.end = scene.start, scene.end
            kept[scene.n] = item
        else:
            stale.append(item)
    report.kept = len(kept)

    used = _used_keys(project, skip_chapter=ch.index)
    used |= {item_key(i.source, i.source_id) for i in kept.values()}
    picks: list[tuple[Scene, Candidate, str]] = []
    for scene in cs.scenes:
        if scene.n in kept:
            continue
        found = searcher.find(scene, used)
        if found is None:
            report.missing.append((ch.index, scene.n))
            on_progress(f"  сцена {ch.index}.{scene.n}: ничего не нашлось по «{scene.query}»")
            continue
        cand, query = found
        used.add(item_key(cand.source, cand.source_id))
        picks.append((scene, cand, query))

    if picks:
        on_progress(f"Часть {ch.index}: качаю {len(picks)} файлов…")

    def _get(pick: tuple[Scene, Candidate, str]) -> MediaItem | None:
        scene, cand, query = pick
        rel = media_file(ch.index, scene.n, cand.ext)
        try:
            download(client, cand.download_url, project.path(rel))
        except (MediaError, httpx.HTTPError) as exc:
            on_progress(f"  сцена {ch.index}.{scene.n}: не скачалось ({exc})")
            return None
        return MediaItem(
            file=rel,
            kind=cand.kind,
            source=cand.source,
            source_url=cand.page_url,
            source_id=cand.source_id,
            author=cand.author,
            license=cand.license,
            duration=cand.duration,
            width=cand.width,
            height=cand.height,
            query=query,
            scene=scene.n,
            start=scene.start,
            end=scene.end,
        )

    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for (scene, _, _), item in zip(picks, pool.map(_get, picks), strict=True):
            if item is None:
                report.missing.append((ch.index, scene.n))
            else:
                kept[scene.n] = item
                report.downloaded += 1

    # Старые файлы, которые больше ни к чему не привязаны
    live = {i.file for i in kept.values()}
    for item in stale:
        if item.file not in live and item.source != "local":
            project.path(item.file).unlink(missing_ok=True)

    ch.media = [kept[n] for n in sorted(kept)]
    report.missing.sort()
    return report


def media_complete(project: VideoProject, board: Storyboard | None) -> bool:
    if board is None or not project.manifest.chapters:
        return False
    for ch in project.manifest.chapters:
        cs = board.chapter(ch.index)
        if cs is None or not {s.n for s in cs.scenes} <= {i.scene for i in ch.media}:
            return False
    return True


def fetch_media(
    project: VideoProject,
    searcher: Searcher,
    client: httpx.Client,
    only: Iterable[int] | None = None,
    force: bool = False,
    workers: int = 4,
    on_progress: Progress = _noop,
) -> FetchReport:
    """Подобрать кадры по раскадровке. only — переподобрать эти части целиком."""
    board = load_storyboard(project)
    if board is None:
        raise MediaError("Нет раскадровки media/scenes.json: сначала `youtubum media plan`")
    m = project.manifest
    wanted = set(only or [])
    unknown = wanted - {c.index for c in m.chapters}
    if unknown:
        raise MediaError(f"Нет частей с номерами {sorted(unknown)}")
    total = FetchReport()
    project.set_stage(Stage.MEDIA, "running")
    try:
        for ch in m.chapters:
            if wanted and ch.index not in wanted:
                continue
            cs = board.chapter(ch.index)
            if cs is None:
                on_progress(f"Часть {ch.index}: нет раскадровки, пропускаю")
                continue
            redo = force or ch.index in wanted
            r = fetch_chapter(project, ch, cs, searcher, client, redo, workers, on_progress)
            project.save()  # после каждой главы: не терять скачанное
            total.downloaded += r.downloaded
            total.kept += r.kept
            total.missing += r.missing
            on_progress(
                f"Часть {ch.index}: {len(ch.media)}/{len(cs.scenes)} сцен с кадром"
                + (f", новых {r.downloaded}" if r.downloaded else "")
            )
        write_credits(project)
    except Exception as exc:
        project.set_stage(Stage.MEDIA, "failed", str(exc))
        raise
    total.searches = searcher.searches
    project.set_stage(Stage.MEDIA, "done" if media_complete(project, board) else "pending")
    return total


# --- ручная правка сцены -------------------------------------------------------------


def _probe(path: Path) -> tuple[float | None, int | None, int | None]:
    """Длительность и размер видео через ffprobe, если он установлен."""
    if not shutil.which("ffprobe"):
        return None, None, None
    result = subprocess.run(
        [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height:format=duration", "-of", "json", str(path),
        ],
        capture_output=True,
        text=True,
        # ffmpeg пишет UTF-8; без этого Windows читает вывод в cp1251/cp1252 и падает
        encoding="utf-8",
        errors="replace",
        check=False,
    )  # fmt: skip
    try:
        data = json.loads(result.stdout)
        stream = (data.get("streams") or [{}])[0]
        duration = data.get("format", {}).get("duration")
        return (float(duration) if duration else None), stream.get("width"), stream.get("height")
    except (ValueError, TypeError):
        return None, None, None


def _locate(project: VideoProject, chapter: int, scene: int) -> tuple[Storyboard, Chapter, Scene]:
    board = load_storyboard(project)
    if board is None:
        raise MediaError("Нет раскадровки media/scenes.json: сначала `youtubum media plan`")
    ch = next((c for c in project.manifest.chapters if c.index == chapter), None)
    cs = board.chapter(chapter)
    if ch is None or cs is None:
        raise MediaError(f"Нет части {chapter} в раскадровке")
    sc = next((s for s in cs.scenes if s.n == scene), None)
    if sc is None:
        raise MediaError(f"В части {chapter} нет сцены {scene} (всего {len(cs.scenes)})")
    return board, ch, sc


def edit_scene(
    project: VideoProject,
    chapter: int,
    scene: int,
    query: str | None = None,
    kind: Kind | None = None,
    wiki_query: str | None = None,
) -> Scene:
    """Поменять сцену в раскадровке, чтобы следующий `fetch` подобрал ей новый кадр.

    Без query/kind/wiki_query текущий кадр просто помечается как неподходящий.
    """
    board, ch, sc = _locate(project, chapter, scene)
    current = next((i for i in ch.media if i.scene == scene), None)
    if query or kind or wiki_query:
        sc.query = query or sc.query
        sc.kind = kind or sc.kind
        sc.wiki_query = wiki_query or sc.wiki_query
    if current is not None and current.source != "local":
        key = item_key(current.source, current.source_id)
        if key not in sc.exclude:
            sc.exclude.append(key)
    if current is not None:  # кадр пользователя тоже снимаем: он просил другой
        ch.media = [i for i in ch.media if i.scene != scene]
        project.path(current.file).unlink(missing_ok=True)
    save_storyboard(project, board)
    project.manifest.stages[Stage.MEDIA].status = "pending"
    project.save()
    return sc


def set_local_file(project: VideoProject, chapter: int, scene: int, src: Path) -> MediaItem:
    """Поставить на сцену свой файл (видео или картинку) — копируется в media/."""
    ext = src.suffix.lower()
    if ext not in VIDEO_EXTENSIONS | IMAGE_EXTENSIONS:
        raise MediaError(
            f"Формат {ext} не поддерживается: "
            f"{', '.join(sorted(VIDEO_EXTENSIONS | IMAGE_EXTENSIONS))}"
        )
    board, ch, sc = _locate(project, chapter, scene)
    for old in [i for i in ch.media if i.scene == scene]:
        project.path(old.file).unlink(missing_ok=True)
    rel = media_file(chapter, scene, ext.replace(".jpeg", ".jpg"))
    shutil.copyfile(src, project.path(rel))
    kind: Kind = "video" if ext in VIDEO_EXTENSIONS else "image"
    duration, width, height = _probe(project.path(rel)) if kind == "video" else (None,) * 3
    item = MediaItem(
        file=rel,
        kind=kind,
        source="local",
        source_id=src.name,
        duration=duration,
        width=width,
        height=height,
        scene=scene,
        start=sc.start,
        end=sc.end,
    )
    ch.media = sorted([i for i in ch.media if i.scene != scene] + [item], key=lambda i: i.scene)
    project.manifest.stages[Stage.MEDIA].status = (
        "done" if media_complete(project, board) else "pending"
    )
    project.save()
    write_credits(project)
    return item


# --- титры -------------------------------------------------------------------------

_SOURCE_TITLES = {
    "pexels": "Pexels (pexels.com)",
    "pixabay": "Pixabay (pixabay.com)",
    "wikimedia": "Wikimedia Commons (commons.wikimedia.org)",
}


def write_credits(project: VideoProject) -> str:
    """media/credits.md: источники, авторы и лицензии — для описания ролика."""
    seen: set[str] = set()
    by_source: dict[str, list[str]] = {}
    for ch in project.manifest.chapters:
        for i in ch.media:
            if i.source == "local" or item_key(i.source, i.source_id) in seen:
                continue
            seen.add(item_key(i.source, i.source_id))
            what = "видео" if i.kind == "video" else "фото"
            parts = [f"{what}: {i.author or 'автор не указан'}"]
            if i.license:
                parts.append(i.license)
            if i.source_url:
                parts.append(i.source_url)
            by_source.setdefault(i.source, []).append(" — ".join(parts))
    lines = ["# Источники видео и изображений", ""]
    for source in ("pexels", "pixabay", "wikimedia"):
        if source in by_source:
            lines += [f"## {_SOURCE_TITLES[source]}", ""]
            lines += [f"- {row}" for row in by_source[source]] + [""]
    if not by_source:
        lines.append("Пока ничего не скачано.")
    text = "\n".join(lines).rstrip() + "\n"
    path = project.path(CREDITS_FILE)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return text
