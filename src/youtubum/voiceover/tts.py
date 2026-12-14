"""Озвучка глав через Gemini TTS (gemini-3.8-flash-tts, голос по умолчанию Iapetus).

У модели лимит ~8 тыс. входных токенов и ~16 тыс. аудиотокенов (≈10 минут)
на запрос, поэтому глава режется на куски по абзацам и предложениям, каждый
кусок озвучивается отдельно и сохраняется в audio/.parts/ (повторный запуск
не платит за уже готовые куски), затем куски склеиваются с короткой паузой
в audio/chNN.wav (24 кГц, моно, 16 бит).
"""

from __future__ import annotations

import hashlib
import io
import re
import time
import wave
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from youtubum.core.api_errors import gemini_errors
from youtubum.core.project import Stage, VideoProject

SAMPLE_RATE = 24000
SAMPLE_WIDTH = 2  # 16 бит
CHANNELS = 1
PAUSE_BETWEEN_CHUNKS = 0.45  # секунды тишины между кусками одной главы
PARTS_DIR = "audio/.parts"

Progress = Callable[[str], None]


class VoiceError(Exception):
    pass


class Speaker(Protocol):
    voice: str

    def synthesize(self, text: str) -> bytes:
        """PCM 16 бит, моно, 24 кГц, без заголовка."""
        ...


# --- нарезка текста ----------------------------------------------------------

_SENTENCE_END = re.compile(r"(?<=[.!?…])\s+")


def split_text(text: str, max_chars: int) -> list[str]:
    """Нарезать текст на куски не длиннее max_chars, не разрывая абзацы и предложения
    без необходимости. Абзацы внутри куска сохраняются."""
    chunks: list[str] = []
    current = ""

    def push(piece: str, sep: str) -> None:
        nonlocal current
        if not current:
            current = piece
        elif len(current) + len(sep) + len(piece) <= max_chars:
            current += sep + piece
        else:
            chunks.append(current)
            current = piece

    for para in (p.strip() for p in re.split(r"\n\s*\n", text)):
        if not para:
            continue
        if len(para) <= max_chars:
            push(para, "\n\n")
            continue
        sep = "\n\n"
        for sentence in _SENTENCE_END.split(para):
            while len(sentence) > max_chars:  # аварийный случай: гигантское предложение
                cut = sentence.rfind(" ", 0, max_chars)
                cut = cut if cut > 0 else max_chars
                push(sentence[:cut].strip(), sep)
                sentence = sentence[cut:].strip()
                sep = " "
            if sentence:
                push(sentence, sep)
                sep = " "
    if current:
        chunks.append(current)
    return chunks


# --- WAV ---------------------------------------------------------------------


def to_pcm(data: bytes, mime_type: str | None = None) -> bytes:
    """Ответ модели → сырой PCM. Обычный запрос отдаёт WAV с заголовком,
    потоковый или старые модели — сырой PCM (audio/L16)."""
    if data[:4] == b"RIFF":
        with wave.open(io.BytesIO(data)) as w:
            if (w.getframerate(), w.getsampwidth(), w.getnchannels()) != (
                SAMPLE_RATE,
                SAMPLE_WIDTH,
                CHANNELS,
            ):
                raise VoiceError(
                    f"Неожиданный формат аудио: {w.getframerate()} Гц, "
                    f"{w.getsampwidth() * 8} бит, {w.getnchannels()} кан."
                )
            return w.readframes(w.getnframes())
    if mime_type and "rate=" in mime_type:
        rate = int(re.search(r"rate=(\d+)", mime_type).group(1))  # type: ignore[union-attr]
        if rate != SAMPLE_RATE:
            raise VoiceError(f"Неожиданная частота {rate} Гц в {mime_type}")
    return data


def silence(seconds: float) -> bytes:
    return b"\x00" * (int(SAMPLE_RATE * seconds) * SAMPLE_WIDTH * CHANNELS)


def pcm_duration(pcm: bytes) -> float:
    return len(pcm) / (SAMPLE_RATE * SAMPLE_WIDTH * CHANNELS)


def write_wav(path: Path, pcm: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(CHANNELS)
        w.setsampwidth(SAMPLE_WIDTH)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(pcm)
    tmp.replace(path)


def read_wav(path: Path) -> bytes:
    with wave.open(str(path)) as w:
        return w.readframes(w.getnframes())


# --- Gemini ------------------------------------------------------------------


@dataclass
class GeminiSpeaker:
    model: str
    voice: str
    api_key: str | None = None
    style: str = ""
    attempts: int = 4

    def __post_init__(self) -> None:
        from google import genai
        from google.genai import types

        self._types = types
        self._client = genai.Client(
            api_key=self.api_key,
            http_options=types.HttpOptions(
                api_version="v1beta",  # TTS-модели 3.8 документированы на v1beta
                timeout=600_000,  # мс: длинный кусок озвучивается до пары минут
                retry_options=types.HttpRetryOptions(attempts=self.attempts),
            ),
        )

    def synthesize(self, text: str) -> bytes:
        types = self._types
        part = types.Part(
            text=text,
            speech_metadata=types.SpeechMetadata(style=self.style) if self.style else None,
        )
        config = types.GenerateContentConfig(
            response_modalities=["AUDIO"],
            speech_config=types.SpeechConfig(voice_config=types.VoiceConfig(voice=self.voice)),
        )
        last_error: Exception | None = None
        # Сетевые ошибки и 5xx повторяет SDK; здесь — повтор, если пришёл ответ без аудио.
        for attempt in range(self.attempts):
            with gemini_errors(VoiceError, self.model):
                response = self._client.models.generate_content(
                    model=self.model,
                    contents=[types.Content(role="user", parts=[part])],
                    config=config,
                )
            for cand in response.candidates or []:
                for p in (cand.content.parts if cand.content else None) or []:
                    if p.inline_data and p.inline_data.data:
                        return to_pcm(p.inline_data.data, p.inline_data.mime_type)
            reason = response.candidates[0].finish_reason if response.candidates else None
            last_error = VoiceError(f"TTS вернул ответ без аудио (finish_reason={reason})")
            time.sleep(2**attempt)
        raise last_error or VoiceError("TTS не вернул аудио")


# --- озвучка проекта ---------------------------------------------------------


def _noop(_: str) -> None:
    pass


def voice_complete(project: VideoProject) -> bool:
    """Озвучка готова: есть файл на весь ролик или у каждой главы своё аудио."""
    m = project.manifest
    if m.voiceover_file and project.path(m.voiceover_file).is_file():
        return True
    return bool(m.chapters) and all(
        c.audio_file and project.path(c.audio_file).is_file() for c in m.chapters
    )


def audio_file(index: int) -> str:
    return f"audio/ch{index:02d}.wav"


def _part_name(index: int, n: int, voice: str, style: str, text: str) -> str:
    key = hashlib.sha1(f"{voice}\n{style}\n{text}".encode()).hexdigest()[:10]
    return f"{PARTS_DIR}/ch{index:02d}_{n:03d}_{key}.wav"


def voice_chapters(
    project: VideoProject,
    speaker: Speaker,
    *,
    chunk_chars: int,
    style: str = "",
    only: Iterable[int] | None = None,
    force: bool = False,
    on_progress: Progress = _noop,
) -> list[int]:
    """Озвучить главы, у которых есть текст. Возвращает номера озвученных сейчас глав."""
    m = project.manifest
    ready = [c for c in m.chapters if c.script_file and project.path(c.script_file).is_file()]
    if not ready:
        raise VoiceError(
            "Нет текстов глав: сначала выполните `youtubum script chapters` "
            "или загрузите готовую озвучку (`youtubum voice import`)"
        )
    wanted = set(only) if only else None
    if wanted and (missing := wanted - {c.index for c in ready}):
        raise VoiceError(f"У частей {sorted(missing)} нет текста")

    project.set_stage(Stage.VOICE, "running")
    voiced: list[int] = []
    try:
        for ch in ready:
            if wanted is not None and ch.index not in wanted:
                continue
            has_audio = ch.audio_file and project.path(ch.audio_file).is_file()
            if has_audio and not force and wanted is None:
                continue
            text = project.path(ch.script_file).read_text(encoding="utf-8")  # type: ignore[arg-type]
            chunks = split_text(text, chunk_chars)
            pcm = bytearray()
            used: set[Path] = set()
            for n, chunk in enumerate(chunks, start=1):
                part = project.path(_part_name(ch.index, n, speaker.voice, style, chunk))
                used.add(part)
                if part.is_file() and not force:
                    piece = read_wav(part)
                else:
                    on_progress(f"Озвучиваю часть {ch.index}, кусок {n}/{len(chunks)}…")
                    piece = speaker.synthesize(chunk)
                    write_wav(part, piece)
                if pcm:
                    pcm += silence(PAUSE_BETWEEN_CHUNKS)
                pcm += piece
            rel = audio_file(ch.index)
            for old in project.path("audio").glob(f"ch{ch.index:02d}.*"):
                old.unlink()  # прежняя версия, например загруженный mp3
            write_wav(project.path(rel), bytes(pcm))
            for stale in project.path(PARTS_DIR).glob(f"ch{ch.index:02d}_*.wav"):
                if stale not in used:
                    stale.unlink()
            ch.audio_file = rel
            ch.audio_duration = round(pcm_duration(bytes(pcm)), 2)
            ch.audio_source = "tts"
            project.save()
            voiced.append(ch.index)
            on_progress(f"Часть {ch.index} озвучена: {ch.audio_duration / 60:.1f} мин")
    except Exception as exc:
        project.set_stage(Stage.VOICE, "failed", str(exc))
        raise
    m.tts_voice = speaker.voice
    project.set_stage(Stage.VOICE, "done" if voice_complete(project) else "pending")
    return voiced
