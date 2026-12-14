"""Сборка ролика на FFmpeg.

Порядок работы:

1. Каждый кадр шкалы рендерится в отдельный отрезок `render/segments/NNNN.mp4`
   ровно нужной длины: 1920×1080, 30 к/с, H.264 без звука. Футаж подрезается
   по середине (или крутится по кругу, если он короче места), картинка
   получает медленный наезд или отъезд. Отрезки кэшируются: при повторной
   сборке пересчитываются только изменившиеся.
2. Отрезки склеиваются без перекодирования (concat).
3. Озвучка собирается в `render/voice.wav` (главы с паузами или файл на весь
   ролик) и выравнивается по громкости (−16 LUFS, как принято на YouTube).
4. Фоновая музыка из `YOUTUBUM_HOME/music` склеивается с перекрёстными
   переходами, приглушается и плавно затухает в конце → `render/music.m4a`.
5. Всё сводится в `render/final.mp4`.

Отрезки, озвучка и музыка заодно становятся материалом для ручного монтажа
(см. edit.py): их можно перетащить в CapCut, и они сразу встанут как в ролике.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

from youtubum.core.project import MusicTrack, VideoProject

from .ffmpeg import probe, run
from .timeline import Shot, Timeline

Progress = Callable[[str], None]

SEGMENTS_DIR = "render/segments"
VOICE_FILE = "render/voice.wav"
MUSIC_FILE = "render/music.m4a"
FINAL_FILE = "render/final.mp4"
CHAPTERS_FILE = "render/youtube-chapters.txt"

MUSIC_EXTENSIONS = frozenset({".mp3", ".wav", ".m4a", ".aac", ".ogg", ".opus", ".flac"})
SAMPLE_RATE = 48000
# выравнивание громкости до −16 LUFS, как принято на YouTube
# asetpts: после loudnorm метки времени сбиваются, и apad недодаёт тишину в конце
LOUDNORM = "loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000,asetpts=N/SR/TB,"
MUSIC_CROSSFADE = 3.0  # секунды перехода между треками
MUSIC_MIN_TRACK = 10.0  # треки короче не берём: на них не сделать переход
MUSIC_FADE_IN = 2.0
MUSIC_FADE_OUT = 4.0


def _noop(_: str) -> None:
    pass


@dataclass(frozen=True)
class VideoSettings:
    crf: int = 20
    preset: str = "veryfast"
    ken_burns: float = 0.08  # насколько увеличивается картинка за время кадра; 0 — без движения


@dataclass(frozen=True)
class AudioSettings:
    music_db: float = -15.0  # громкость музыки относительно озвучки
    normalize: bool = True


# --- отрезки -----------------------------------------------------------------------


def _segment_key(project: VideoProject, shot: Shot, tl: Timeline, vs: VideoSettings) -> str:
    st = project.path(shot.file).stat()
    raw = json.dumps(
        [
            shot.file, st.st_size, st.st_mtime_ns, shot.kind, shot.src_in, shot.frames,
            shot.zoom_in, tl.fps, tl.width, tl.height, vs.crf, vs.preset, vs.ken_burns, 2,
        ]
    )  # fmt: skip
    return hashlib.sha1(raw.encode()).hexdigest()[:16]


def segment_name(shot: Shot) -> str:
    return f"{shot.n:04d}.mp4"


def _encode_args(tl: Timeline, vs: VideoSettings) -> list[str]:
    return [
        "-an", "-sn", "-dn",
        "-c:v", "libx264", "-preset", vs.preset, "-crf", str(vs.crf),
        "-pix_fmt", "yuv420p", "-r", str(tl.fps), "-g", str(tl.fps * 2),
        "-video_track_timescale", str(tl.fps * 512), "-movflags", "+faststart",
    ]  # fmt: skip


def segment_args(src: Path, out: Path, shot: Shot, tl: Timeline, vs: VideoSettings) -> list[str]:
    """Аргументы ffmpeg для одного кадра шкалы."""
    w, h, fps, n = tl.width, tl.height, tl.fps, shot.frames
    cover = f"force_original_aspect_ratio=increase:flags=lanczos,crop={w}:{h}"
    if shot.kind == "video":
        vf = f"setpts=PTS-STARTPTS,fps={fps},scale={w}:{h}:{cover},setsar=1,format=yuv420p"
        inp = ["-stream_loop", "-1"] if shot.loops else []
        if shot.src_in:
            inp += ["-ss", f"{shot.src_in / fps:.3f}"]
        inp += ["-i", str(src)]
    else:
        if vs.ken_burns > 0:
            z, last = vs.ken_burns, max(n - 1, 1)
            zoom = f"1+{z}*on/{last}" if shot.zoom_in else f"{1 + z}-{z}*on/{last}"
            # увеличиваем вдвое перед zoompan, чтобы наезд шёл плавно, без дрожи
            vf = (
                f"scale={2 * w}:{2 * h}:force_original_aspect_ratio=increase:flags=lanczos,"
                f"crop={2 * w}:{2 * h},"
                f"zoompan=z='{zoom}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)'"
                f":d=1:s={w}x{h}:fps={fps},setsar=1,format=yuv420p"
            )
        else:
            vf = f"scale={w}:{h}:{cover},setsar=1,format=yuv420p"
        inp = ["-loop", "1", "-framerate", str(fps), "-i", str(src)]
    return [*inp, "-vf", vf, "-frames:v", str(n), *_encode_args(tl, vs), str(out)]


def render_segments(
    project: VideoProject,
    tl: Timeline,
    vs: VideoSettings,
    *,
    jobs: int = 2,
    force: bool = False,
    on_progress: Progress = _noop,
) -> list[Path]:
    seg_dir = project.path(SEGMENTS_DIR)
    seg_dir.mkdir(parents=True, exist_ok=True)
    index_path = seg_dir / "index.json"
    try:
        index: dict[str, str] = json.loads(index_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        index = {}

    todo: list[tuple[Shot, Path, str]] = []
    paths: list[Path] = []
    for shot in tl.shots:
        out = seg_dir / segment_name(shot)
        key = _segment_key(project, shot, tl, vs)
        paths.append(out)
        if force or index.get(out.name) != key or not out.is_file():
            todo.append((shot, out, key))
    # лишние отрезки от прошлой, более длинной шкалы
    wanted = {p.name for p in paths}
    for old in seg_dir.glob("*.mp4"):
        if old.name not in wanted:
            old.unlink()
            index.pop(old.name, None)

    if todo:
        on_progress(f"Рендер кадров: {len(todo)} из {len(tl.shots)} (остальные готовы)")
    done = 0

    def _one(job: tuple[Shot, Path, str]) -> tuple[str, str]:
        shot, out, key = job
        tmp = out.with_name(f".{out.stem}.tmp.mp4")
        run(segment_args(project.path(shot.file), tmp, shot, tl, vs), f"кадр {shot.file}")
        os.replace(tmp, out)
        return out.name, key

    try:
        with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
            for name, key in pool.map(_one, todo):
                index[name] = key
                done += 1
                if done % 25 == 0 or done == len(todo):
                    on_progress(f"  готово {done}/{len(todo)}")
    finally:
        index_path.write_text(json.dumps(index, indent=1), encoding="utf-8")
    return paths


def _quote(path: Path) -> str:
    """Путь для списка concat: одинарная кавычка внутри пишется как '\\''."""
    return path.resolve().as_posix().replace("'", "'\\''")


def concat_segments(segments: list[Path], out: Path) -> None:
    listing = out.with_suffix(".txt")
    listing.write_text("".join(f"file '{_quote(p)}'\n" for p in segments), encoding="utf-8")
    try:
        run(
            ["-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy", str(out)],
            "склейка кадров",
        )
    finally:
        listing.unlink(missing_ok=True)


# --- звук --------------------------------------------------------------------------


def build_voice(project: VideoProject, tl: Timeline, settings: AudioSettings) -> Path:
    """Озвучка всего ролика одной дорожкой (моно, 48 кГц) длиной ровно в ролик."""
    out = project.path(VOICE_FILE)
    out.parent.mkdir(parents=True, exist_ok=True)
    inputs: list[str] = []
    chains: list[str] = []
    for i, part in enumerate(tl.voice):
        nxt = tl.voice[i + 1].start if i + 1 < len(tl.voice) else part.start + part.duration
        inputs += ["-i", str(project.path(part.file))]
        chains.append(
            f"[{i}:a]aresample={SAMPLE_RATE},aformat=sample_fmts=fltp:channel_layouts=mono,"
            f"atrim=end={part.duration:.4f},apad=whole_dur={nxt - part.start:.4f}[v{i}]"
        )
    labels = "".join(f"[v{i}]" for i in range(len(tl.voice)))
    post = LOUDNORM if settings.normalize else ""
    graph = ";".join(chains) + (
        f";{labels}concat=n={len(tl.voice)}:v=0:a=1,{post}"
        f"apad=whole_dur={tl.duration:.4f},atrim=end={tl.duration:.4f}[out]"
    )
    tmp = out.with_name(".voice.tmp.wav")
    run(
        [*inputs, "-filter_complex", graph, "-map", "[out]", "-c:a", "pcm_s16le",
         "-ar", str(SAMPLE_RATE), "-ac", "1", str(tmp)],
        "озвучка",
    )  # fmt: skip
    os.replace(tmp, out)
    return out


def music_library(music_dir: Path) -> list[Path]:
    if not music_dir.is_dir():
        return []
    return sorted(
        p for p in music_dir.iterdir() if p.is_file() and p.suffix.lower() in MUSIC_EXTENSIONS
    )


def pick_music(
    tracks: Iterable[tuple[Path, float]], duration: float, seed: str
) -> list[tuple[Path, float]]:
    """Треки по кругу в перемешанном порядке, пока не закроют весь ролик.

    Порядок зависит от seed (id проекта): у разных роликов разная музыка, а
    повторная сборка одного ролика даёт ту же.
    """
    pool = [(p, d) for p, d in tracks if d >= MUSIC_MIN_TRACK]
    if not pool:
        return []
    random.Random(seed).shuffle(pool)
    chosen: list[tuple[Path, float]] = []
    covered = 0.0
    while covered < duration and len(chosen) < 200:
        p, d = pool[len(chosen) % len(pool)]
        covered += d - (MUSIC_CROSSFADE if chosen else 0.0)
        chosen.append((p, d))
    return chosen


def build_music(
    project: VideoProject,
    tl: Timeline,
    tracks: list[tuple[Path, float]],
    settings: AudioSettings,
) -> Path:
    """Фоновая дорожка (стерео, AAC) длиной в ролик: переходы, громкость, затухание."""
    out = project.path(MUSIC_FILE)
    out.parent.mkdir(parents=True, exist_ok=True)
    inputs: list[str] = []
    chains: list[str] = []
    for i, (path, _) in enumerate(tracks):
        inputs += ["-i", str(path)]
        chains.append(
            f"[{i}:a]aresample={SAMPLE_RATE},aformat=sample_fmts=fltp:channel_layouts=stereo[m{i}]"
        )
    last = "[m0]"
    for i in range(1, len(tracks)):
        chains.append(f"{last}[m{i}]acrossfade=d={MUSIC_CROSSFADE}:c1=tri:c2=tri[x{i}]")
        last = f"[x{i}]"
    d = tl.duration
    norm = LOUDNORM if settings.normalize else ""
    chains.append(
        f"{last}atrim=end={d:.4f},{norm}volume={settings.music_db}dB,"
        f"afade=t=in:d={MUSIC_FADE_IN},"
        f"afade=t=out:st={max(0.0, d - MUSIC_FADE_OUT):.4f}:d={MUSIC_FADE_OUT},"
        f"apad=whole_dur={d:.4f},atrim=end={d:.4f}[out]"
    )
    tmp = out.with_name(".music.tmp.m4a")
    run(
        [*inputs, "-filter_complex", ";".join(chains), "-map", "[out]",
         "-c:a", "aac", "-b:a", "256k", "-ar", str(SAMPLE_RATE), str(tmp)],
        "музыка",
    )  # fmt: skip
    os.replace(tmp, out)
    return out


def prepare_music(
    project: VideoProject,
    tl: Timeline,
    library: list[Path],
    settings: AudioSettings,
    on_progress: Progress = _noop,
) -> Path | None:
    if not library:
        project.manifest.music = []
        return None
    durations = [(p, probe(p).duration or 0.0) for p in library]
    chosen = pick_music(durations, tl.duration, project.manifest.id)
    if not chosen:
        on_progress(f"Музыка: все треки короче {MUSIC_MIN_TRACK:.0f} с, ролик будет без музыки")
        project.manifest.music = []
        return None
    names = list(dict.fromkeys(p.name for p, _ in chosen))
    on_progress(f"Музыка: {', '.join(names)}")
    project.manifest.music = [
        MusicTrack(file=name, source="local", title=Path(name).stem) for name in names
    ]
    return build_music(project, tl, chosen, settings)


def mux_final(
    project: VideoProject, video: Path, voice: Path, music: Path | None, tl: Timeline
) -> Path:
    out = project.path(FINAL_FILE)
    inputs = ["-i", str(video), "-i", str(voice)]
    if music:
        inputs += ["-i", str(music)]
        graph = (
            "[1:a]aformat=channel_layouts=stereo[v];"
            "[v][2:a]amix=inputs=2:duration=first:normalize=0,alimiter=limit=0.95[a]"
        )
    else:
        graph = "[1:a]aformat=channel_layouts=stereo,alimiter=limit=0.95[a]"
    tmp = out.with_name(".final.tmp.mp4")
    run(
        [*inputs, "-filter_complex", graph, "-map", "0:v", "-map", "[a]",
         "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ar", str(SAMPLE_RATE),
         "-t", f"{tl.duration:.4f}", "-movflags", "+faststart", str(tmp)],
        "сведение",
    )  # fmt: skip
    os.replace(tmp, out)
    return out
