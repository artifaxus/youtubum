import io
import wave

import pytest
from typer.testing import CliRunner

from youtubum.cli import app
from youtubum.core.config import get_settings
from youtubum.core.project import Stage, VideoProject
from youtubum.core.prompts import PromptRegistry
from youtubum.script_generator import cli as script_cli
from youtubum.script_generator.llm import PlanPart, PlanStructure, Usage
from youtubum.script_generator.script import (
    ScriptError,
    clean_for_voice,
    generate_plan,
    write_chapters,
)
from youtubum.script_generator.tts import (
    SAMPLE_RATE,
    split_text,
    to_pcm,
    voice_chapters,
)

PLAN_TEXT = "Дуга: крючок, ядро, финал.\n\n1. Крючок\n2. Ядро\n3. Финал\n\nРиски: нет."


class FakeWriter:
    def __init__(self):
        self.usage = Usage()
        self.prompts: list[str] = []

    def write(self, prompt: str) -> str:
        self.prompts.append(prompt)
        self.usage.add(10, 20)
        if prompt.startswith("ПЛАН"):
            return PLAN_TEXT
        n = len(self.prompts) - 1
        return f"## Заголовок\n\nТекст **главы** номер {n}.\n\nВторой абзац {n}."

    def extract_plan(self, plan_text: str) -> PlanStructure:
        assert "Крючок" in plan_text
        return PlanStructure(
            arc="крючок → ядро → финал",
            parts=[
                PlanPart(title="Крючок", weight="service", minutes=1.5, brief="зацепить"),
                PlanPart(title="Ядро", weight="core", minutes=6, brief="главное", words=900),
                PlanPart(title="Финал", weight="important", minutes=2.5, brief="собрать"),
            ],
        )


class FakeSpeaker:
    voice = "Iapetus"

    def __init__(self):
        self.calls: list[str] = []

    def synthesize(self, text: str) -> bytes:
        self.calls.append(text)
        return b"\x01\x00" * (SAMPLE_RATE // 10)  # 0,1 секунды


@pytest.fixture
def setup(tmp_path):
    reg = PromptRegistry(tmp_path / "prompts")
    reg.add_chapter("chapter-main", "Глава", "Пиши одну часть.")
    reg.add_plan("plan-20", "20 мин", "ПЛАН\nТема (название ролика): «»", "chapter-main", 20)
    project = VideoProject.create(tmp_path / "projects", "Космос", plan_prompt_id="plan-20")
    return project, reg


def test_plan_and_chapters(setup):
    project, reg = setup
    writer = FakeWriter()
    chapters = generate_plan(project, reg, writer, words_per_minute=130)

    assert "«Космос»" in writer.prompts[0]
    assert [c.title for c in chapters] == ["Крючок", "Ядро", "Финал"]
    assert [c.target_words for c in chapters] == [195, 900, 325]
    m = VideoProject.load(project.root).manifest
    assert m.chapter_prompt_id == "chapter-main" and m.plan_file == "script/plan.md"
    assert m.stages[Stage.PLAN].status == "done"
    assert (project.root / "script/plan.json").is_file()

    written = write_chapters(project, reg, writer)
    assert [c.index for c in written] == [1, 2, 3]
    ch1 = (project.root / "script/ch01.md").read_text(encoding="utf-8")
    assert "##" not in ch1 and "**" not in ch1 and "главы номер" in ch1
    # Во второй части промпт главы получает план, описание части и текст первой части
    second = writer.prompts[2]
    assert second.startswith("Пиши одну часть.")
    assert "часть №2: «Ядро»" in second and "главное" in second and "900 слов" in second
    assert ch1.strip() in second and PLAN_TEXT.splitlines()[0] in second
    assert project.manifest.stages[Stage.SCRIPT].status == "done"

    # Повторный запуск ничего не переписывает, --only переписывает выбранную
    assert write_chapters(project, reg, writer) == []
    project.manifest.chapters[1].audio_file = "audio/ch02.wav"
    assert [c.index for c in write_chapters(project, reg, writer, only=[2])] == [2]
    assert project.manifest.chapters[1].audio_file is None
    with pytest.raises(ScriptError):
        write_chapters(project, reg, writer, only=[7])


def test_chapters_need_plan(setup):
    project, reg = setup
    with pytest.raises(ScriptError):
        write_chapters(project, reg, FakeWriter())


def test_reparse_after_manual_edit(setup):
    project, reg = setup
    writer = FakeWriter()
    generate_plan(project, reg, writer, words_per_minute=130)
    calls = len(writer.prompts)
    generate_plan(project, reg, writer, words_per_minute=130, reparse=True)
    assert len(writer.prompts) == calls  # план не генерировался заново


def test_clean_for_voice():
    text = "# Часть 1\n\nЭто **важно** и *очень*.\n\n---\n\nДальше 2*3."
    assert clean_for_voice(text) == "Это важно и очень.\n\nДальше 2*3."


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


def test_voice(setup):
    project, reg = setup
    writer = FakeWriter()
    generate_plan(project, reg, writer, words_per_minute=130)
    write_chapters(project, reg, writer)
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


def test_cli_script_plan(tmp_path, monkeypatch):
    monkeypatch.setenv("YOUTUBUM_HOME", str(tmp_path / "home"))
    get_settings.cache_clear()
    settings = get_settings()
    reg = PromptRegistry(settings.prompts_dir)
    reg.add_chapter("chapter-main", "Глава", "Пиши.")
    reg.add_plan("plan-20", "20", "ПЛАН {{topic}}", "chapter-main", 20)
    project = VideoProject.create(settings.projects_dir, "Космос")
    writer = FakeWriter()
    monkeypatch.setattr(script_cli, "make_writer", lambda *a, **k: writer)

    r = CliRunner()
    res = r.invoke(app, ["script", "plan", project.root.name])
    assert res.exit_code == 1 and "--plan" in res.output
    res = r.invoke(app, ["script", "plan", project.root.name, "--plan", "plan-20"])
    assert res.exit_code == 0, res.output
    assert "[core] Ядро" in res.output
    res = r.invoke(app, ["script", "chapters", str(project.root)])
    assert res.exit_code == 0, res.output
    assert (project.root / "script/ch03.md").is_file()
    get_settings.cache_clear()
