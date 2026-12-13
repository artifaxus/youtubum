import io
import shutil
import subprocess
import wave

import pytest
from conftest import FakeSpeaker
from typer.testing import CliRunner

from youtubum.cli import app
from youtubum.core.config import get_settings
from youtubum.core.project import Stage, VideoProject
from youtubum.voiceover.importer import import_voiceover, remove_voiceover
from youtubum.voiceover.tts import SAMPLE_RATE, VoiceError, split_text, to_pcm, voice_chapters


def make_wav(path, seconds=1.0, rate=44100):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00\x00\x00" * int(rate * seconds))
    return path


def test_split_text():
    paras = [f"Предложение номер {i}. " * 12 for i in range(8)]
    text = "\n\n".join(p.strip() for p in paras)
    chunks = split_text(text, 500)
    assert all(len(c) <= 500 for c in chunks)
    assert " ".join(" ".join(chunks).split()) == " ".join(text.split())
    assert split_text("Коротко.\n\nЕщё.", 500) == ["Коротко.\n\nЕщё."]


def test_to_pcm_strips_wav_header():
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(b"\x02\x00" * 10)
    assert to_pcm(buf.getvalue()) == b"\x02\x00" * 10
    assert to_pcm(b"\x00\x00", "audio/L16;codec=pcm;rate=24000") == b"\x00\x00"


def test_voice(scripted):
    project = scripted
    speaker = FakeSpeaker()

    assert voice_chapters(project, speaker, chunk_chars=20) == [1, 2, 3]
    first_round = len(speaker.calls)
    assert first_round > 3  # главы порезаны на куски
    ch = project.manifest.chapters[0]
    assert ch.audio_file == "audio/ch01.wav" and ch.audio_duration > 0.1
    with wave.open(str(project.root / ch.audio_file)) as w:
        assert w.getframerate() == SAMPLE_RATE
    assert project.manifest.stages[Stage.VOICE].status == "done"

    # Переозвучка главы с тем же текстом берёт готовые куски из кэша
    assert voice_chapters(project, speaker, chunk_chars=20, only=[1]) == [1]
    assert len(speaker.calls) == first_round
    # Новый текст главы — новые куски, старые удаляются
    (project.root / "script/ch01.md").write_text("Совсем новый текст.\n", encoding="utf-8")
    voice_chapters(project, speaker, chunk_chars=20, only=[1])
    assert speaker.calls[-1] == "Совсем новый текст."
    assert len(list((project.root / "audio/.parts").glob("ch01_*.wav"))) == 1


def test_import_chapter_and_whole(scripted, tmp_path):
    project = scripted
    speaker = FakeSpeaker()
    voice_chapters(project, speaker, chunk_chars=500, only=[1, 2])
    assert project.manifest.stages[Stage.VOICE].status == "pending"  # третьей нет

    # Готовый файл на третью часть: копируется как есть, без перекодирования
    src = make_wav(tmp_path / "моя часть 3.wav", seconds=2.5)
    assert import_voiceover(project, src, chapter=3) == 2.5
    ch3 = project.manifest.chapters[2]
    assert ch3.audio_file == "audio/ch03.wav" and ch3.audio_source == "imported"
    assert (project.root / "audio/ch03.wav").read_bytes() == src.read_bytes()
    assert project.manifest.stages[Stage.VOICE].status == "done"

    # Генерация без --force не трогает загруженную главу
    voice_chapters(project, speaker, chunk_chars=500)
    assert project.manifest.chapters[2].audio_source == "imported"

    # Озвучка всего ролика одним файлом
    whole = make_wav(tmp_path / "full.wav", seconds=3)
    assert import_voiceover(project, whole) == 3
    assert project.manifest.voiceover_file == "audio/voiceover.wav"
    remove_voiceover(project)
    assert project.manifest.voiceover_file is None
    assert not (project.root / "audio/voiceover.wav").exists()
    assert project.manifest.stages[Stage.VOICE].status == "done"  # главы-то озвучены

    with pytest.raises(VoiceError):
        import_voiceover(project, src, chapter=9)
    bad = tmp_path / "notes.txt"
    bad.write_text("x")
    with pytest.raises(VoiceError):
        import_voiceover(project, bad)


def test_import_whole_without_script(tmp_path):
    project = VideoProject.create(tmp_path / "projects", "Своя озвучка")
    import_voiceover(project, make_wav(tmp_path / "v.wav"))
    m = VideoProject.load(project.root).manifest
    assert m.voiceover_file == "audio/voiceover.wav" and m.stages[Stage.VOICE].status == "done"


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="нужен FFmpeg")
def test_import_mp3_replaces_wav(scripted, tmp_path):
    project = scripted
    voice_chapters(project, FakeSpeaker(), chunk_chars=500, only=[1])
    mp3 = tmp_path / "ch1.mp3"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=44100:cl=mono",
            "-t",
            "2",
            str(mp3),
        ],
        check=True,
    )
    duration = import_voiceover(project, mp3, chapter=1)
    assert 1.9 < duration < 2.2
    assert project.manifest.chapters[0].audio_file == "audio/ch01.mp3"
    assert not (project.root / "audio/ch01.wav").exists()  # старая TTS-версия убрана


def test_cli_voice_import(tmp_path, monkeypatch):
    monkeypatch.setenv("YOUTUBUM_HOME", str(tmp_path / "home"))
    get_settings.cache_clear()
    project = VideoProject.create(get_settings().projects_dir, "Космос")
    r = CliRunner()
    res = r.invoke(app, ["voice", "import", project.root.name, str(make_wav(tmp_path / "a.wav"))])
    assert res.exit_code == 0, res.output
    assert "всего ролика" in res.output
    res = r.invoke(app, ["voice", "import", project.root.name, str(tmp_path / "a.wav"), "-n", "2"])
    assert res.exit_code == 1 and "script plan" in res.output
    assert "Весь ролик" in r.invoke(app, ["voice", "status", project.root.name]).output
    res = r.invoke(app, ["voice", "generate", project.root.name])
    assert res.exit_code == 1  # нет ни ключа, ни текстов
    get_settings.cache_clear()
