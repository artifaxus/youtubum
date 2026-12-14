import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest
from typer.testing import CliRunner

from youtubum.auto_montage.ffmpeg import MediaInfo, MontageError
from youtubum.auto_montage.montage import MontageOptions, make_montage
from youtubum.auto_montage.nle import AudioRef, file_url, write_fcpxml, write_xmeml
from youtubum.auto_montage.render import (
    MUSIC_CROSSFADE,
    AudioSettings,
    VideoSettings,
    pick_music,
    segment_args,
)
from youtubum.auto_montage.timeline import build_timeline, timecode, youtube_chapters
from youtubum.cli import app
from youtubum.core.config import get_settings
from youtubum.core.project import Chapter, MediaItem, Stage, VideoProject

HAS_FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


class FakeProbe:
    """Длительности и размеры по имени файла, без ffprobe."""

    def __init__(self, info: dict[str, MediaInfo]):
        self.info = info

    def __call__(self, path: Path) -> MediaInfo:
        return self.info.get(path.name, MediaInfo(None, 1920, 1080, has_video=True))


def _touch(project: VideoProject, rel: str) -> str:
    project.path(rel).parent.mkdir(parents=True, exist_ok=True)
    project.path(rel).write_bytes(b"x")
    return rel


def _item(project, rel, kind="video", start=0.0, scene=1):
    return MediaItem(
        file=_touch(project, rel), kind=kind, source="pexels", scene=scene, start=start
    )


@pytest.fixture
def project(tmp_path):
    p = VideoProject.create(tmp_path / "projects", "Монтаж", slug="m")
    ch1 = Chapter(index=1, title="Раз", audio_file=_touch(p, "audio/ch01.wav"))
    ch2 = Chapter(index=2, title="Два", audio_file=_touch(p, "audio/ch02.wav"))
    ch1.media = [
        _item(p, "media/ch01_001.mp4", start=0.0, scene=1),
        _item(p, "media/ch01_002.jpg", kind="image", start=0.5, scene=2),
    ]
    ch2.media = [
        _item(p, "media/ch02_001.mp4", start=0.0, scene=1),
        # сцены 2 нет: кадр не нашёлся, соседний растягивается
        _item(p, "media/ch02_003.mp4", start=0.75, scene=3),
    ]
    p.manifest.chapters = [ch1, ch2]
    p.save()
    return p


PROBE = FakeProbe(
    {
        "ch01.wav": MediaInfo(10.0),
        "ch02.wav": MediaInfo(8.0),
        "voiceover.mp3": MediaInfo(30.0),
        "ch01_001.mp4": MediaInfo(20.0, 1280, 720, has_video=True),
        "ch01_002.jpg": MediaInfo(None, 800, 1200, has_video=True),
        "ch02_001.mp4": MediaInfo(2.0, 1920, 1080, has_video=True),  # короче места: по кругу
        "ch02_003.mp4": MediaInfo(30.0, 3840, 2160, has_video=True),
    }
)


# --- шкала ------------------------------------------------------------------------


def test_timeline_by_chapters(project):
    tl = build_timeline(project, PROBE, fps=10, chapter_pause=1.0, tail=2.0)
    assert not tl.whole_voiceover
    assert [(v.file, v.start, v.duration) for v in tl.voice] == [
        ("audio/ch01.wav", 0.0, 10.0),
        ("audio/ch02.wav", 11.0, 8.0),
    ]
    assert [(c.start, c.end) for c in tl.chapters] == [(0.0, 11.0), (11.0, 19.0)]
    assert tl.duration == 21.0
    # глава 1: 0..5.5 (доля 0.5 от 11 с с паузой), 5.5..11; глава 2: 11..17, 17..21
    assert [(s.start, s.frames) for s in tl.shots] == [(0, 55), (55, 55), (110, 60), (170, 40)]
    assert tl.frames == 210
    first, image, looped, last = tl.shots
    assert first.src_frames == 199 and first.src_in == (199 - 55) // 2  # середина футажа
    assert image.kind == "image" and not image.zoom_in
    assert looped.loops and looped.src_in == 0
    assert looped.pieces() == [(110, 0, 19), (129, 0, 19), (148, 0, 19), (167, 0, 3)]
    assert last.chapter == 2 and last.scene == 3


def test_timeline_whole_voiceover(project):
    project.manifest.voiceover_file = _touch(project, "audio/voiceover.mp3")
    project.manifest.chapters[0].audio_duration = 20
    project.manifest.chapters[1].audio_duration = 10
    tl = build_timeline(project, PROBE, fps=10, tail=0)
    assert tl.whole_voiceover
    assert [(v.file, v.start, v.duration) for v in tl.voice] == [("audio/voiceover.mp3", 0, 30)]
    # границы глав — пропорционально длине их озвучки, без пауз
    assert [(c.start, c.end) for c in tl.chapters] == [(0.0, 20.0), (20.0, 30.0)]
    assert [s.start for s in tl.shots] == [0, 100, 200, 275]


def test_timeline_chapter_without_media_and_missing_file(project):
    project.manifest.chapters[1].media = []
    project.path("media/ch01_002.jpg").unlink()
    tl = build_timeline(project, PROBE, fps=10, chapter_pause=0, tail=0)
    assert len(tl.shots) == 1 and tl.shots[0].frames == 180  # один кадр на весь ролик
    assert any("не найдено" in w for w in tl.warnings)
    assert any("нет кадров" in w for w in tl.warnings)


def test_timeline_errors(project):
    project.path("audio/ch02.wav").unlink()
    with pytest.raises(MontageError, match="Нет озвучки частей 2"):
        build_timeline(project, PROBE)
    project.manifest.voiceover_file = _touch(project, "audio/voiceover.mp3")
    for ch in project.manifest.chapters:
        ch.media = []
    with pytest.raises(MontageError, match="Нет ни одного кадра"):
        build_timeline(project, PROBE)


def test_timecodes(project):
    assert timecode(3725.5) == "01:02:05"
    assert timecode(1.5, 30) == "00:00:01:15"
    tl = build_timeline(project, PROBE, fps=10, chapter_pause=1.0)
    assert youtube_chapters(tl) == "0:00 Раз\n0:11 Два\n"


# --- ffmpeg-команды и музыка ------------------------------------------------------------


def test_segment_args(project):
    tl = build_timeline(project, PROBE, fps=10, chapter_pause=1.0)
    vs = VideoSettings()
    first, image, looped, _ = tl.shots
    args = segment_args(Path("in.mp4"), Path("out.mp4"), first, tl, vs)
    assert args[args.index("-ss") + 1] == f"{first.src_in / 10:.3f}"
    assert args[args.index("-frames:v") + 1] == "55"
    assert "-stream_loop" in segment_args(Path("a"), Path("b"), looped, tl, vs)
    img = segment_args(Path("a.jpg"), Path("b"), image, tl, vs)
    assert "-loop" in img and "zoompan" in img[img.index("-vf") + 1]
    still = segment_args(Path("a.jpg"), Path("b"), image, tl, VideoSettings(ken_burns=0))
    assert "zoompan" not in still[still.index("-vf") + 1]


def test_pick_music():
    tracks = [(Path("a.mp3"), 60.0), (Path("b.mp3"), 100.0), (Path("tiny.mp3"), 5.0)]
    chosen = pick_music(tracks, 400, seed="x")
    assert Path("tiny.mp3") not in [p for p, _ in chosen]
    covered = sum(d for _, d in chosen) - MUSIC_CROSSFADE * (len(chosen) - 1)
    assert covered >= 400
    assert chosen == pick_music(tracks, 400, seed="x")  # тот же проект — та же музыка
    assert pick_music([(Path("tiny.mp3"), 5.0)], 100, "x") == []


# --- монтажные проекты -------------------------------------------------------------------


def test_file_url(tmp_path):
    url = file_url(tmp_path / "папка" / "a b.mp4")
    # на Windows путь с буквой диска: file://localhost/C:/… — так пишет сам Premiere
    root = tmp_path.resolve().as_posix()
    assert url.startswith("file://localhost/" + root.lstrip("/").split("/")[0])
    assert url.endswith("/%D0%BF%D0%B0%D0%BF%D0%BA%D0%B0/a%20b.mp4")
    assert "\\" not in url


def test_nle_projects(project, tmp_path):
    tl = build_timeline(project, PROBE, fps=10, chapter_pause=1.0)
    voice = AudioRef(tmp_path / "voice.wav", 1, tl.frames)
    music = AudioRef(tmp_path / "music.m4a", 2, tl.frames)

    write_xmeml(tmp_path / "p.xml", tl, project.root, voice, music, "Монтаж")
    root = ET.parse(tmp_path / "p.xml").getroot()
    seq = root.find("sequence")
    assert seq.findtext("duration") == str(tl.frames)
    video = seq.findall("media/video/track/clipitem")
    assert len(video) == 3 + 4  # футаж по кругу — четыре куска
    assert [int(c.findtext("start")) for c in video][:3] == [0, 55, 110]
    assert video[0].findtext("in") == str(tl.shots[0].src_in)
    scale = video[0].find("filter/effect/parameter")
    assert scale.findtext("value") == "150.000"  # 1280×720 → 1920×1080
    keys = video[1].findall("filter/effect/parameter/keyframe")  # наезд на картинку
    assert [k.findtext("when") for k in keys] == ["0", "55"]
    audio = seq.findall("media/audio/track")
    assert len(audio) == 3  # озвучка + музыка (левый и правый канал)
    assert len(audio[1].findall("clipitem/link")) == 2
    assert [m.findtext("in") for m in seq.findall("marker")] == ["0", "110"]
    # один файл описан один раз, дальше — ссылка по id
    assert len(root.findall(".//file/pathurl")) == len({s.file for s in tl.shots}) + 2

    write_fcpxml(tmp_path / "p.fcpxml", tl, project.root, voice, music, "Монтаж")
    root = ET.parse(tmp_path / "p.fcpxml").getroot()
    spine = root.find("library/event/project/sequence/spine")
    clips = list(spine)
    assert len(clips) == 7
    assert clips[0].get("start") == f"{tl.shots[0].src_in}/10s"
    lanes = {c.get("lane"): c for c in clips[0].findall("asset-clip")}
    assert set(lanes) == {"-1", "-2"}
    assert lanes["-1"].get("offset") == clips[0].get("start")  # озвучка с нуля шкалы
    assert clips[1].find("adjust-transform/param/keyframeAnimation") is not None
    markers = [m.get("value") for m in root.iter("marker")]
    assert markers == ["1. Раз", "2. Два"]


# --- сборка целиком (нужен FFmpeg) ------------------------------------------------------


def _ff(*args: str) -> None:
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", *args], check=True)


@pytest.fixture
def real_project(tmp_path):
    p = VideoProject.create(tmp_path / "projects", "Реальный", slug="real")
    _ff("-f", "lavfi", "-i", "testsrc=s=320x240:r=25:d=1.5", p.path("media") / "ch01_001.mp4")
    _ff(
        "-f",
        "lavfi",
        "-i",
        "smptebars=s=200x300",
        "-frames:v",
        "1",
        p.path("media") / "ch01_002.png",
    )
    _ff("-f", "lavfi", "-i", "sine=f=300:d=2", "-ar", "24000", p.path("audio") / "ch01.wav")
    _ff("-f", "lavfi", "-i", "sine=f=400:d=1", p.path("audio") / "ch02.mp3")
    music = tmp_path / "music"
    music.mkdir()
    _ff("-f", "lavfi", "-i", "sine=f=200:d=12", music / "track.mp3")
    p.manifest.chapters = [
        Chapter(
            index=1,
            title="Один",
            audio_file="audio/ch01.wav",
            media=[
                MediaItem(
                    file="media/ch01_001.mp4", kind="video", source="pexels", scene=1, start=0
                ),
                MediaItem(
                    file="media/ch01_002.png", kind="image", source="local", scene=2, start=0.5
                ),
            ],
        ),
        Chapter(index=2, title="Два", audio_file="audio/ch02.mp3"),
    ]
    p.save()
    return p, music


@pytest.mark.skipif(not HAS_FFMPEG, reason="нужен FFmpeg")
def test_make_montage_end_to_end(real_project):
    from youtubum.auto_montage.ffmpeg import probe

    p, music = real_project
    opts = MontageOptions(
        fps=10, width=160, height=90, chapter_pause=0.5, tail=0.5, jobs=2,
        video=VideoSettings(preset="ultrafast"), audio=AudioSettings(),
    )  # fmt: skip
    result = make_montage(p, opts, music_dir=music)
    final = probe(result.final)
    expected = result.timeline.duration
    assert final.width == 160 and final.height == 90 and final.has_audio
    assert abs(final.duration - expected) < 0.15
    assert p.manifest.render_file == "render/final.mp4"
    assert p.stage(Stage.MONTAGE).status == "done"
    assert [t.file for t in p.manifest.music] == ["track.mp3"]

    edit = result.edit_dir
    clips = sorted(f.name for f in (edit / "clips").iterdir())
    assert clips == ["0001_ch01_s001.mp4", "0002_ch01_s002.mp4"]
    for name in ("voice.wav", "music.m4a", "premiere.xml", "resolve.fcpxml", "timeline.csv"):
        assert (edit / name).is_file(), name
    assert abs(probe(edit / "voice.wav").duration - expected) < 0.05
    total = sum(probe(edit / "clips" / c).duration for c in clips)
    assert abs(total - expected) < 0.15
    chapters = p.path("render/youtube-chapters.txt").read_text(encoding="utf-8")
    assert chapters.startswith("0:00 Один")

    # повторная сборка берёт готовые отрезки из кэша
    seg = p.path("render/segments/0001.mp4")
    before = seg.stat().st_mtime_ns
    make_montage(p, opts, music_dir=None, music_files=[], export=False)
    assert seg.stat().st_mtime_ns == before
    assert p.manifest.music == []


@pytest.mark.skipif(not HAS_FFMPEG, reason="нужен FFmpeg")
def test_cli_plan(real_project, tmp_path, monkeypatch):
    p, music = real_project
    monkeypatch.setenv("YOUTUBUM_HOME", str(tmp_path))
    get_settings.cache_clear()
    try:
        res = CliRunner().invoke(app, ["montage", "plan", str(p.root), "--shots"])
    finally:
        get_settings.cache_clear()
    assert res.exit_code == 0, res.output
    assert "кадров 2" in res.output
    assert "media/ch01_002.png" in res.output
    assert "Музыка: 1 треков" in res.output
