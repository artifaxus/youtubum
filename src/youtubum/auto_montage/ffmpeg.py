"""Тонкая обёртка над ffmpeg/ffprobe: запуск и чтение параметров файлов."""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path


class MontageError(Exception):
    pass


@dataclass(frozen=True)
class MediaInfo:
    duration: float | None  # секунды; у картинок None
    width: int | None = None
    height: int | None = None
    has_video: bool = False
    has_audio: bool = False
    channels: int | None = None


def require_ffmpeg() -> None:
    missing = [tool for tool in ("ffmpeg", "ffprobe") if not shutil.which(tool)]
    if missing:
        raise MontageError(
            f"Не найден {' и '.join(missing)}: установите FFmpeg (https://ffmpeg.org/download.html)"
        )


def probe(path: Path) -> MediaInfo:
    """Длительность, размер кадра и наличие дорожек через ffprobe."""
    result = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration:stream=codec_type,width,height,channels,duration",
            "-of", "json", str(path),
        ],
        capture_output=True,
        text=True,
        # ffmpeg пишет UTF-8; без этого Windows читает вывод в cp1251/cp1252 и падает
        encoding="utf-8",
        errors="replace",
        check=False,
    )  # fmt: skip
    if result.returncode != 0:
        raise MontageError(f"ffprobe не смог прочитать {path.name}: {result.stderr.strip()}")
    try:
        data = json.loads(result.stdout)
    except ValueError as exc:
        raise MontageError(f"ffprobe вернул непонятный ответ для {path.name}") from exc
    streams = data.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    raw = (data.get("format") or {}).get("duration") or (video or audio or {}).get("duration")
    try:
        duration = float(raw) if raw not in (None, "N/A") else None
    except ValueError:
        duration = None
    return MediaInfo(
        duration=duration,
        width=video.get("width") if video else None,
        height=video.get("height") if video else None,
        has_video=video is not None,
        has_audio=audio is not None,
        channels=audio.get("channels") if audio else None,
    )


def run(args: list[str], what: str) -> None:
    """Запустить ffmpeg; при ошибке — исключение с хвостом его вывода."""
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-loglevel", "error", "-y", *args]
    result = subprocess.run(
        cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False
    )
    if result.returncode != 0:
        tail = "\n".join(result.stderr.strip().splitlines()[-8:])
        raise MontageError(f"FFmpeg не справился ({what}):\n{tail}")
