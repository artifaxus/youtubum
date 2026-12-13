import pytest

from youtubum.core.project import VideoProject
from youtubum.core.prompts import PromptRegistry
from youtubum.script_generator.llm import PlanPart, PlanStructure, Usage
from youtubum.script_generator.script import generate_plan, write_chapters
from youtubum.voiceover.tts import SAMPLE_RATE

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


@pytest.fixture
def scripted(setup):
    """Проект с готовым планом и тремя главами."""
    project, reg = setup
    writer = FakeWriter()
    generate_plan(project, reg, writer, words_per_minute=130)
    write_chapters(project, reg, writer)
    return project
