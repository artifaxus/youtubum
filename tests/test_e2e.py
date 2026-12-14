"""Сквозная проверка всего конвейера без ключей и без интернета.

Сценарий → озвучка → кадры → монтаж идут через настоящий CLI (те же команды,
что запускает бот), настоящие SDK anthropic и google-genai, httpx2 и FFmpeg.
Вместо Claude, Gemini и стоков отвечает локальный сервер из fake_apis.py,
вместо музыки и готовой озвучки — файлы, сгенерированные ffmpeg.

На выходе проверяются настоящие render/final.mp4 и render/edit/
(premiere.xml, resolve.fcpxml, клипы для CapCut, timeline.csv).

Нужен FFmpeg; без него тесты пропускаются. Ролик в тесте маленький
(640×360, озвучка в разы быстрее живой), поэтому всё идёт за десятки секунд.
"""

from __future__ import annotations

import csv
import json
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import unquote, urlparse

import fake_apis
import pytest
from typer.testing import CliRunner

from youtubum.cli import app
from youtubum.core.config import get_settings
from youtubum.core.project import Stage, VideoProject
from youtubum.interface.pipeline import build_steps, missing_requirements
from youtubum.media_picker.sources import PexelsSource, PixabaySource, WikimediaSource

pytestmark = pytest.mark.skipif(
    not (shutil.which("ffmpeg") and shutil.which("ffprobe")), reason="нужен FFmpeg"
)

WIDTH, HEIGHT, FPS = 640, 360, 30

PLAN_PROMPT = "ПЛАН ролика.\nТема (название ролика): «»\nРаспиши части с хронометражем.\n"
CHAPTER_PROMPT = "Напиши одну часть сценария.\n"

READY_SCRIPT = """\
# Тайны глубин океана

## Часть 1. Погружение

Океан покрывает большую часть планеты. Мы знаем о нём меньше, чем о Луне.
Сегодня мы опустимся на самое дно.

## Часть 2. Обитатели

На глубине живут удивительные существа. Одни светятся в темноте! Другие
выдерживают огромное давление. Учёные открывают новые виды каждый год.

## Часть 3. Будущее

Исследования только начинаются. Что мы найдём дальше?
"""


# --- подготовка --------------------------------------------------------------------


def ffmpeg(*args: str) -> None:
    subprocess.run(
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args],
        check=True,
        capture_output=True,
    )


def ffprobe(path: Path) -> dict:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_format", "-show_streams", "-of", "json", str(path)],
        check=True,
        capture_output=True,
        text=True,
        # ffmpeg пишет UTF-8; без этого Windows читает вывод в cp1251/cp1252 и падает
        encoding="utf-8",
        errors="replace",
    ).stdout
    return json.loads(out)


def mean_volume(path: Path, start: float = 0.0, duration: float | None = None) -> float:
    """Средняя громкость, дБ (−91 — тишина)."""
    span = ["-ss", f"{start}"] + (["-t", f"{duration}"] if duration else [])
    r = subprocess.run(
        ["ffmpeg", "-hide_banner", "-nostdin", *span, "-i", str(path),
         "-af", "volumedetect", "-vn", "-f", "null", "-"],
        capture_output=True,
        text=True,
        # ffmpeg пишет UTF-8; без этого Windows читает вывод в cp1251/cp1252 и падает
        encoding="utf-8",
        errors="replace",
    )  # fmt: skip
    line = next(ln for ln in r.stderr.splitlines() if "mean_volume" in ln)
    return float(line.split("mean_volume:")[1].split("dB")[0])


@pytest.fixture(scope="module")
def assets(tmp_path_factory) -> dict[str, Path]:
    """Тестовые футажи, картинки, музыка и готовая озвучка."""
    d = tmp_path_factory.mktemp("assets")
    files = {
        "clip.mp4": d / "clip.mp4",
        "clip_short.mp4": d / "clip_short.mp4",
        "photo.jpg": d / "photo.jpg",
        "wiki.png": d / "wiki.png",
        "own.jpg": d / "own.jpg",
        "music1.mp3": d / "music1.mp3",
        "music2.m4a": d / "music2.m4a",
        "voiceover.mp3": d / "voiceover.mp3",
        "chapter.m4a": d / "chapter.m4a",
    }
    # футаж 5 с со звуком (у стоков он бывает) и короткий 1,5 с — его придётся крутить
    ffmpeg("-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=5",
           "-f", "lavfi", "-i", "sine=frequency=1000:duration=5",
           "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-shortest", str(files["clip.mp4"]))  # fmt: skip
    ffmpeg("-f", "lavfi", "-i", "testsrc=size=480x270:rate=24:duration=1.5",
           "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
           str(files["clip_short.mp4"]))  # fmt: skip
    ffmpeg("-f", "lavfi", "-i", "testsrc=size=1600x900", "-frames:v", "1", str(files["photo.jpg"]))
    ffmpeg("-f", "lavfi", "-i", "smptebars=size=1200x800", "-frames:v", "1", str(files["wiki.png"]))
    # своя картинка пользователя — вертикальная, чтобы проверить заполнение кадра
    ffmpeg("-f", "lavfi", "-i", "mandelbrot=size=600x900", "-frames:v", "1", str(files["own.jpg"]))
    # музыка: два трека дольше 10 с (короче модуль не берёт)
    ffmpeg("-f", "lavfi", "-i", "sine=frequency=330:duration=12", "-ac", "2",
           "-c:a", "libmp3lame", "-q:a", "6", str(files["music1.mp3"]))  # fmt: skip
    ffmpeg("-f", "lavfi", "-i", "sine=frequency=440:duration=14", "-ac", "2",
           "-c:a", "aac", str(files["music2.m4a"]))  # fmt: skip
    # готовая озвучка всего ролика (стерео mp3 44,1 кГц — как из диктофона) и одной главы
    ffmpeg("-f", "lavfi", "-i", "sine=frequency=200:duration=9:sample_rate=44100", "-ac", "2",
           "-c:a", "libmp3lame", "-q:a", "6", str(files["voiceover.mp3"]))  # fmt: skip
    ffmpeg("-f", "lavfi", "-i", "sine=frequency=250:duration=3:sample_rate=44100",
           "-c:a", "aac", str(files["chapter.m4a"]))  # fmt: skip
    return files


@pytest.fixture(scope="module")
def server(assets):
    state, srv = fake_apis.start(assets)
    yield state
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def env(tmp_path, monkeypatch, server, assets):
    """YOUTUBUM_HOME во временной папке, поддельные ключи, все API → локальный сервер."""
    home = tmp_path / "home"
    monkeypatch.chdir(tmp_path)  # чтобы не подхватить .env разработчика
    for key, value in {
        "YOUTUBUM_HOME": str(home),
        "ANTHROPIC_API_KEY": "sk-ant-fake",
        "ANTHROPIC_BASE_URL": server.url,
        "GEMINI_API_KEY": "fake-gemini",
        "GOOGLE_GEMINI_BASE_URL": server.url,
        "PEXELS_API_KEY": "fake-pexels",
        "PIXABAY_API_KEY": "fake-pixabay",
        "YOUTUBUM_MONTAGE_WIDTH": str(WIDTH),
        "YOUTUBUM_MONTAGE_HEIGHT": str(HEIGHT),
        "YOUTUBUM_MONTAGE_FPS": str(FPS),
        "YOUTUBUM_MONTAGE_PRESET": "ultrafast",
        "YOUTUBUM_MEDIA_MAX_WIDTH": "1280",
    }.items():
        monkeypatch.setenv(key, value)
    for key in ("GOOGLE_API_KEY", "ANTHROPIC_AUTH_TOKEN", "HTTP_PROXY", "HTTPS_PROXY",
                "http_proxy", "https_proxy", "ALL_PROXY", "all_proxy"):  # fmt: skip
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(PexelsSource, "API", server.url + "/pexels")
    monkeypatch.setattr(PixabaySource, "API", server.url + "/pixabay/")
    monkeypatch.setattr(WikimediaSource, "API", server.url + "/wikimedia/w/api.php")
    music = home / "music"
    music.mkdir(parents=True)
    shutil.copy(assets["music1.mp3"], music)
    shutil.copy(assets["music2.m4a"], music)
    server.calls.clear()
    server.chapter_count = 0
    get_settings.cache_clear()
    yield home
    get_settings.cache_clear()


def cli(*args: str | Path) -> str:
    result = CliRunner().invoke(app, [str(a) for a in args])
    assert result.exit_code == 0, f"youtubum {' '.join(map(str, args))}:\n{result.output}"
    return result.output


def new_project(tmp_path: Path, title: str, *, with_prompts: bool = True) -> Path:
    args: list[str | Path] = ["project", "new", title]
    if with_prompts:
        plan, chapter = tmp_path / "plan.md", tmp_path / "chapter.md"
        plan.write_text(PLAN_PROMPT, encoding="utf-8")
        chapter.write_text(CHAPTER_PROMPT, encoding="utf-8")
        cli("prompts", "add-chapter", "chapter-main", chapter)
        cli("prompts", "add-plan", "plan-20", plan, "--chapter", "chapter-main", "--minutes", 20)
        args += ["--plan", "plan-20"]
    return Path(cli(*args).strip().splitlines()[-1])


def run_bot_steps(action: str, root: Path, settings=None) -> list[str]:
    """Выполнить шаги действия бота так же, как бот, только в этом процессе."""
    skipped = []
    for step in build_steps(action, root, settings):
        reason = step.when() if step.when else None
        if reason:
            skipped.append(step.title)
            continue
        cli(*step.args)
    return skipped


# --- проверки результата -------------------------------------------------------------


def check_render(root: Path, *, music: bool) -> dict:
    """final.mp4 и render/edit/ на месте, согласованы друг с другом и с манифестом."""
    project = VideoProject.load(root)
    m = project.manifest
    assert m.stages[Stage.MONTAGE].status == "done"
    assert m.render_file == "render/final.mp4"
    final = root / "render" / "final.mp4"
    info = ffprobe(final)
    video = next(s for s in info["streams"] if s["codec_type"] == "video")
    audio = next(s for s in info["streams"] if s["codec_type"] == "audio")
    assert (video["codec_name"], video["width"], video["height"]) == ("h264", WIDTH, HEIGHT)
    assert video["pix_fmt"] == "yuv420p"
    assert eval(video["r_frame_rate"]) == FPS  # noqa: S307 — «30/1» от ffprobe
    assert (audio["codec_name"], audio["channels"], audio["sample_rate"]) == ("aac", 2, "48000")

    # длина ролика = озвучка (+ паузы между главами) + хвост, звук и картинка совпадают
    if m.voiceover_file:
        voice_total = m.voiceover_duration or 0
    else:
        voice_total = sum(c.audio_duration or 0 for c in m.chapters)
        voice_total += get_settings().montage_chapter_pause * (len(m.chapters) - 1)
    expected = voice_total + get_settings().montage_tail
    duration = float(info["format"]["duration"])
    assert abs(duration - expected) < 0.25, (duration, expected)
    assert abs(float(video["duration"]) - float(audio["duration"])) < 0.15

    # в ролике слышна озвучка; в хвосте после неё — только музыка (или тишина)
    assert mean_volume(final, 0, voice_total) > -35
    tail = mean_volume(final, voice_total + 0.3, 1.0)
    if music:
        assert -60 < tail < mean_volume(final, 0, voice_total)
        assert m.music and {t.file for t in m.music} <= {"music1.mp3", "music2.m4a"}
        assert (root / "render" / "music.m4a").is_file()
    else:
        assert tail < -60
        assert not m.music

    # главы для описания на YouTube: первая с 0:00, по строке на главу
    chapters = (root / "render" / "youtube-chapters.txt").read_text(encoding="utf-8").splitlines()
    assert len(chapters) == len(m.chapters) and chapters[0].startswith("0:00 ")

    edit = root / "render" / "edit"
    total_frames = round(duration * FPS)
    rows = list(csv.DictReader((edit / "timeline.csv").open(encoding="utf-8-sig")))
    clips = sorted((edit / "clips").glob("*.mp4"))
    assert len(rows) == len(clips) > 0
    assert [r["клип"] for r in rows] == [c.name for c in clips]
    # клипы для CapCut встык дают ровно длину ролика
    clip_frames = sum(int(ffprobe(c)["streams"][0]["nb_frames"]) for c in clips)
    assert abs(clip_frames - total_frames) <= 1, (clip_frames, total_frames)
    assert (edit / "voice.wav").is_file() and (edit / "README.txt").is_file()
    assert (edit / "music.m4a").is_file() == music

    check_xmeml(edit / "premiere.xml", total_frames, music)
    check_fcpxml(edit / "resolve.fcpxml", total_frames, music)
    return {"duration": duration, "shots": len(rows)}


def _local(url: str) -> Path:
    path = unquote(urlparse(url).path)
    if len(path) > 2 and path[2] == ":":  # /C:/… на Windows
        path = path[1:]
    return Path(path)


def check_xmeml(path: Path, total_frames: int, music: bool) -> None:
    root = ET.parse(path).getroot()
    seq = root.find("sequence")
    assert seq is not None and int(seq.findtext("duration")) == total_frames
    for url in root.iter("pathurl"):
        assert _local(url.text).is_file(), url.text
    v1 = seq.find("media/video/track")
    items = v1.findall("clipitem")
    assert int(items[0].findtext("start")) == 0
    for a, b in zip(items, items[1:], strict=False):  # встык, без дыр и наложений
        assert int(a.findtext("end")) == int(b.findtext("start"))
    assert int(items[-1].findtext("end")) == total_frames
    for ci in items:
        assert int(ci.findtext("out")) - int(ci.findtext("in")) == int(ci.findtext("end")) - int(
            ci.findtext("start")
        )
    names = {t.findtext("clipitem/name") for t in seq.findall("media/audio/track")}
    assert "voice.wav" in names
    assert ("music.m4a" in names) == music


def check_fcpxml(path: Path, total_frames: int, music: bool) -> None:
    root = ET.parse(path).getroot()
    assert root.get("version") == "1.10"
    for rep in root.iter("media-rep"):
        assert _local(rep.get("src")).is_file(), rep.get("src")

    def frames(value: str) -> int:
        num, _, den = value.removesuffix("s").partition("/")
        return round(int(num) * FPS / int(den or 1))

    seq = root.find("library/event/project/sequence")
    assert frames(seq.get("duration")) == total_frames
    spine = seq.find("spine")
    pos = 0
    for clip in spine:
        assert frames(clip.get("offset")) == pos
        pos += frames(clip.get("duration"))
    assert pos == total_frames
    lanes = {c.get("name"): c.get("lane") for c in spine[0].findall("asset-clip")}
    assert lanes.get("voice.wav") == "-1"
    assert ("music.m4a" in lanes) == music


# --- тесты -------------------------------------------------------------------------


def test_full_pipeline_from_topic(env, server, tmp_path, assets):
    """Тема → бот «Всё сразу»: сценарий, озвучка, кадры, монтаж — до final.mp4."""
    root = new_project(tmp_path, "Тайны космоса")
    assert run_bot_steps("all", root) == []

    m = VideoProject.load(root).manifest
    for stage in (Stage.PLAN, Stage.SCRIPT, Stage.VOICE, Stage.MEDIA, Stage.MONTAGE):
        assert m.stages[stage].status == "done", (stage, m.stages[stage])
    assert [c.title for c in m.chapters] == ["Крючок", "Ядро", "Финал"]

    # сценарий: тексты без разметки Markdown, по связанному промпту главы
    for ch in m.chapters:
        text = (root / ch.script_file).read_text(encoding="utf-8")
        assert "**" not in text and "##" not in text and "космос" in text
    claude = server.paths("/v1/messages")
    for c in claude:  # SDK шлёт ключ в x-api-key или Authorization: Bearer
        assert "sk-ant-fake" in (c.headers.get("x-api-key"), c.headers.get("authorization", "")[7:])
    assert {c.body["model"] for c in claude} == {"claude-sonnet-5-5"}

    def schema(c) -> bool:
        return "format" in (c.body.get("output_config") or {})

    chapter_calls = [c for c in claude if not schema(c)]
    assert len(chapter_calls) == 4  # план + три главы
    assert all(c.body.get("stream") for c in chapter_calls)
    assert "Тайны космоса" in chapter_calls[0].body["messages"][0]["content"]
    assert CHAPTER_PROMPT.strip() in chapter_calls[1].body["messages"][0]["content"]

    # озвучка: Gemini с нужной моделью и голосом, WAV 24 кГц по главам
    tts = server.paths("/v1beta/models/")
    assert tts and all("gemini-3.8-flash-tts:generateContent" in c.path for c in tts)
    assert all(c.headers.get("x-goog-api-key") == "fake-gemini" for c in tts)
    speech = tts[0].body["generationConfig"]["speechConfig"]
    assert json.dumps(speech).find("Iapetus") > 0, speech
    for ch in m.chapters:
        assert ch.audio_source == "tts" and ch.audio_file == f"audio/ch{ch.index:02d}.wav"
        wav = ffprobe(root / ch.audio_file)["streams"][0]
        assert (wav["sample_rate"], wav["channels"]) == ("24000", 1)

    # кадры: раскадровка, файлы со всех трёх источников, титры
    board = json.loads((root / "media" / "scenes.json").read_text(encoding="utf-8"))
    scenes = sum(len(c["scenes"]) for c in board["chapters"])
    items = [i for c in m.chapters for i in c.media]
    assert len(items) == scenes
    assert {i.source for i in items} == {"pexels", "wikimedia"}  # Pixabay — запасной
    assert len({(i.source, i.source_id) for i in items}) == len(items)  # без повторов
    for i in items:
        assert (root / i.file).is_file() and 0 <= i.start < i.end <= 1
    assert all(c.headers.get("authorization") == "fake-pexels" for c in server.paths("/pexels/"))
    credits = (root / "media" / "credits.md").read_text(encoding="utf-8")
    assert "Pexels Author" in credits and "Wiki & Author" in credits

    first = check_render(root, music=True)
    assert first["shots"] == len(items)

    # повторная сборка берёт готовые отрезки из кэша
    out = cli("montage", "render", root)
    assert "Рендер кадров" not in out

    # своя картинка на одну сцену (как фото с подписью «2.1» в боте) → перерендер одного кадра
    cli("media", "scene", root, 2, 1, "--file", assets["own.jpg"])
    out = cli("montage", "render", root)
    assert "Рендер кадров: 1 из" in out
    m = VideoProject.load(root).manifest
    own = next(i for i in m.chapters[1].media if i.scene == 1)
    assert own.source == "local" and own.kind == "image"
    assert m.stages[Stage.MEDIA].status == "done"
    check_render(root, music=True)


def test_ready_script_and_whole_voiceover(env, server, tmp_path, assets):
    """Готовый сценарий и готовая озвучка всего ролика: Claude нужен только для раскадровки,
    Gemini не нужен вовсе."""
    root = new_project(tmp_path, "Глубины океана", with_prompts=False)
    script = tmp_path / "script.md"
    script.write_text(READY_SCRIPT, encoding="utf-8")
    cli("script", "import", root, script)
    cli("voice", "import", root, assets["voiceover.mp3"])
    skipped = run_bot_steps("all", root)
    assert skipped == ["Сценарий", "Озвучка"]

    m = VideoProject.load(root).manifest
    assert [c.title for c in m.chapters] == ["Погружение", "Обитатели", "Будущее"]
    assert m.voiceover_file == "audio/voiceover.mp3"
    assert not server.paths("/v1beta/")  # TTS не вызывался
    claude = server.paths("/v1/messages")
    assert claude and all("format" in c.body["output_config"] for c in claude)  # раскадровка
    result = check_render(root, music=True)
    assert abs(result["duration"] - (9 + get_settings().montage_tail)) < 0.25


def test_ready_script_with_one_imported_chapter(env, server, tmp_path, assets, monkeypatch):
    """Готовый сценарий, одна глава озвучена своим файлом, остальные — TTS; без музыки.
    Кадры только с Pixabay и Wikimedia: короткие футажи Pixabay крутятся по кругу."""
    monkeypatch.setenv("YOUTUBUM_MEDIA_SOURCES", "pixabay,wikimedia")
    get_settings.cache_clear()
    root = new_project(tmp_path, "Глубины океана 2", with_prompts=False)
    script = tmp_path / "script.md"
    script.write_text(READY_SCRIPT, encoding="utf-8")
    cli("script", "import", root, script)
    cli("voice", "import", root, assets["chapter.m4a"], "--chapter", 2)
    cli("voice", "generate", root)

    m = VideoProject.load(root).manifest
    assert m.stages[Stage.VOICE].status == "done"
    assert [c.audio_source for c in m.chapters] == ["tts", "imported", "tts"]
    assert m.chapters[1].audio_file == "audio/ch02.m4a"
    assert len(server.paths("/v1beta/")) == 2  # только главы 1 и 3

    cli("media", "all", root)
    m = VideoProject.load(root).manifest
    assert {i.source for c in m.chapters for i in c.media} == {"pixabay"}
    assert not server.paths("/pexels/")
    out = cli("montage", "plan", root, "--shots")
    assert "(по кругу)" in out
    cli("montage", "render", root, "--no-music")
    check_render(root, music=False)

    # «Для монтажа» без MP4 работает и после сборки
    cli("montage", "export", root)
    assert (root / "render" / "edit" / "premiere.xml").is_file()


def test_without_claude_script_off(env, server, tmp_path, assets, monkeypatch):
    """Нет ключа Claude: генерация сценария выключена, свой сценарий, озвучка и
    раскадровка — через Gemini. Claude не вызывается ни разу."""
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    monkeypatch.setenv("YOUTUBUM_TOOL_SCRIPT", "off")
    get_settings.cache_clear()
    settings = get_settings()
    assert settings.helper == "gemini"

    root = new_project(tmp_path, "Без Claude", with_prompts=False)
    script = tmp_path / "script.md"
    script.write_text(READY_SCRIPT, encoding="utf-8")
    cli("script", "import", root, script)
    project = VideoProject.load(root)
    assert missing_requirements("all", settings, project) == []
    assert [s.title for s in build_steps("all", root, settings)] == ["Озвучка", "Кадры", "Монтаж"]
    run_bot_steps("all", root, settings)

    assert not server.paths("/v1/messages")
    plans = [c for c in server.paths("/v1beta/") if f"/{settings.gemini_text_model}:" in c.path]
    assert plans and all(
        c.body["generationConfig"]["responseMimeType"] == "application/json" for c in plans
    )
    m = VideoProject.load(root).manifest
    assert all(c.media for c in m.chapters)
    check_render(root, music=True)


def test_only_montage_on_dark_background(env, server, tmp_path, assets, monkeypatch):
    """Все инструменты выключены и ключей нет: свой сценарий + своя озвучка → ролик
    на тёмном фоне, ни одного обращения к API."""
    for key in ("ANTHROPIC_API_KEY", "GEMINI_API_KEY", "PEXELS_API_KEY", "PIXABAY_API_KEY"):
        monkeypatch.delenv(key)
    for tool in ("NICHE", "SCRIPT", "VOICE", "MEDIA"):
        monkeypatch.setenv(f"YOUTUBUM_TOOL_{tool}", "off")
    get_settings.cache_clear()
    settings = get_settings()

    root = new_project(tmp_path, "Только монтаж", with_prompts=False)
    project = VideoProject.load(root)
    missing = missing_requirements("all", settings, project)
    assert any("свой сценарий" in m for m in missing)
    script = tmp_path / "script.md"
    script.write_text(READY_SCRIPT, encoding="utf-8")
    cli("script", "import", root, script)
    assert any("своя озвучка" in m for m in missing_requirements("all", settings, project))
    cli("voice", "import", root, assets["voiceover.mp3"])
    project = VideoProject.load(root)
    assert missing_requirements("all", settings, project) == []
    assert [s.title for s in build_steps("all", root, settings)] == ["Монтаж"]
    run_bot_steps("all", root, settings)

    assert not server.calls
    assert (root / "media" / "background.png").is_file()
    result = check_render(root, music=True)
    assert result["shots"] == 3  # по фону на часть


def test_api_errors_are_readable(env, server, tmp_path, monkeypatch):
    """Неверный ключ или нет связи — одна понятная строка и код 1, а не трассировка SDK
    (бот показывает этот вывод в Telegram)."""

    def fails(*args: str | Path) -> str:
        result = CliRunner().invoke(app, [str(a) for a in args])
        assert result.exit_code == 1, result.output
        assert isinstance(result.exception, SystemExit), repr(result.exception)
        return result.output

    def set_env(**values: str) -> None:
        for key, value in values.items():
            monkeypatch.setenv(key, value)
        get_settings.cache_clear()

    root = new_project(tmp_path, "Ошибки")
    set_env(ANTHROPIC_API_KEY=fake_apis.BAD_KEY)
    assert "проверьте ANTHROPIC_API_KEY" in fails("script", "all", root)
    assert VideoProject.load(root).manifest.stages[Stage.PLAN].status == "failed"

    set_env(ANTHROPIC_API_KEY="sk-ant-fake")
    cli("script", "all", root)
    set_env(GEMINI_API_KEY=fake_apis.BAD_KEY)
    assert "проверьте GEMINI_API_KEY" in fails("voice", "generate", root)
    assert VideoProject.load(root).manifest.stages[Stage.VOICE].status == "failed"

    set_env(ANTHROPIC_API_KEY=fake_apis.BAD_KEY)
    assert "проверьте ANTHROPIC_API_KEY" in fails("media", "plan", root)

    set_env(ANTHROPIC_API_KEY="sk-ant-fake", PEXELS_API_KEY=fake_apis.BAD_KEY,
            PIXABAY_API_KEY=fake_apis.BAD_KEY)  # fmt: skip
    cli("media", "plan", root)
    out = fails("media", "fetch", root, "--sources", "pexels,pixabay")
    assert "ключ API не принят" in out and "проверьте PEXELS_API_KEY" in out

    set_env(ANTHROPIC_BASE_URL="http://127.0.0.1:9")  # там никто не слушает
    assert "Нет связи с Claude" in fails("script", "chapters", root, "--only", 1)
