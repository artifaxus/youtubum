"""Папка для ручного монтажа: render/edit/.

    render/edit/
        clips/0001_ch01_s001.mp4 …   кадры ролика уже нужной длины, по порядку
        voice.wav                     озвучка всего ролика одной дорожкой
        music.m4a                     фоновая музыка (уже приглушена)
        premiere.xml                  проект для Premiere Pro (и Resolve)
        resolve.fcpxml                проект для DaVinci Resolve
        timeline.csv                  монтажный лист: кадр → время → исходник
        README.txt                    как всё это открыть

CapCut закрытый формат проектов не принимает, поэтому для него — дорожки:
если выделить все клипы из clips/ (они уже по порядку) и перетащить на
шкалу, а под ними положить voice.wav и music.m4a, получится ровно ролик.

Файлы в edit/ — жёсткие ссылки на отрезки и звук из render/, место на диске
они не занимают (если файловая система не умеет ссылки — копии).
"""

from __future__ import annotations

import csv
import os
import shutil
from pathlib import Path

from youtubum.core.project import VideoProject

from .nle import AudioRef, write_fcpxml, write_xmeml
from .timeline import Shot, Timeline, timecode

EDIT_DIR = "render/edit"

README = """\
Материалы для ручного монтажа ролика «{title}»
Длительность {duration}, кадров на шкале {shots}, {fps} к/с, {width}×{height}.

CapCut
  1. Создайте проект, импортируйте папку clips/ и файлы voice.wav, music.m4a.
  2. Выделите все клипы из clips/ (имена начинаются с номера, они уже по порядку)
     и перетащите на шкалу одним движением, начиная с нуля.
  3. Под ними положите voice.wav и music.m4a, тоже с нуля.
  Клипы уже нужной длины, подрезаны и с наездом на картинки, поэтому всё
  совпадёт с озвучкой. Номер клипа → время и исходник: timeline.csv.

Premiere Pro
  File → Import → premiere.xml. Появится последовательность «{title}»:
  на V1 исходные футажи и картинки из папки media/ с точками входа и выхода
  (у каждой склейки есть запас исходника), на A1 озвучка, на A2 музыка,
  маркеры — начала глав. Если Premiere попросит найти файлы, укажите папку
  media/ проекта.

DaVinci Resolve
  File → Import → Timeline… → resolve.fcpxml (или premiere.xml — тоже откроется).
  В настройках импорта оставьте «Automatically import source clips into media pool».

Пути к исходникам в обоих проектах абсолютные: если переносите папку видео
на другой компьютер, после открытия переподключите файлы (Relink / Locate).
"""


def clip_name(shot: Shot) -> str:
    scene = f"_s{shot.scene:03d}" if shot.scene is not None else ""
    return f"{shot.n:04d}_ch{shot.chapter:02d}{scene}.mp4"


def _link(src: Path, dst: Path) -> None:
    dst.unlink(missing_ok=True)
    try:
        os.link(src, dst)
    except OSError:
        shutil.copyfile(src, dst)


def write_csv(path: Path, tl: Timeline) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as f:  # BOM: чтобы Excel понял кириллицу
        w = csv.writer(f)
        w.writerow(["№", "клип", "начало", "конец", "секунд", "часть", "сцена", "исходник",
                    "вход в исходнике, с", "по кругу", "источник", "автор"])  # fmt: skip
        for s in tl.shots:
            w.writerow([
                s.n, clip_name(s), timecode(s.start / tl.fps, tl.fps),
                timecode(s.end / tl.fps, tl.fps), f"{s.frames / tl.fps:.2f}", s.chapter,
                s.scene if s.scene is not None else "", s.file,
                f"{s.src_in / tl.fps:.2f}" if s.kind == "video" else "картинка",
                "да" if s.loops else "", s.source or "", s.author or "",
            ])  # fmt: skip


def export_edit(
    project: VideoProject,
    tl: Timeline,
    segments: list[Path],
    voice: Path,
    music: Path | None,
    music_channels: int = 2,
    ken_burns: float = 0.08,
) -> Path:
    out = project.path(EDIT_DIR)
    clips = out / "clips"
    clips.mkdir(parents=True, exist_ok=True)
    wanted = {clip_name(s) for s in tl.shots}
    for old in clips.glob("*.mp4"):
        if old.name not in wanted:
            old.unlink()
    for shot, seg in zip(tl.shots, segments, strict=True):
        _link(seg, clips / clip_name(shot))

    voice_dst = out / "voice.wav"
    _link(voice, voice_dst)
    music_dst: Path | None = None
    if music:
        music_dst = out / "music.m4a"
        _link(music, music_dst)
    else:
        (out / "music.m4a").unlink(missing_ok=True)

    name = project.manifest.title
    voice_ref = AudioRef(voice_dst, 1, tl.frames)
    music_ref = AudioRef(music_dst, music_channels, tl.frames) if music_dst else None
    write_xmeml(out / "premiere.xml", tl, project.root, voice_ref, music_ref, name, ken_burns)
    write_fcpxml(out / "resolve.fcpxml", tl, project.root, voice_ref, music_ref, name, ken_burns)
    write_csv(out / "timeline.csv", tl)
    (out / "README.txt").write_text(
        README.format(
            title=name,
            duration=timecode(tl.duration),
            shots=len(tl.shots),
            fps=tl.fps,
            width=tl.width,
            height=tl.height,
        ),
        encoding="utf-8",
    )
    return out
