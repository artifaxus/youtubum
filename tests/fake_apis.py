"""Поддельные Claude, Gemini TTS, Pexels, Pixabay и Wikimedia на локальном HTTP-сервере.

Сквозной тест гоняет настоящий код целиком — официальные SDK anthropic и
google-genai, httpx2 для стоков, скачивание файлов — но вместо интернета все
запросы уходят сюда. Так проверяется и склейка модулей, и то, что SDK принимает
наши параметры и разбирает ответы, а живой запуск упрётся разве что в ключи.

Сервер отвечает правдоподобно по форме, а по содержанию — детерминированно:
- Claude: план из трёх частей, текст главы, разбор плана и раскадровка
  (по JSON-схеме из запроса понимает, что от него хотят);
- Gemini: WAV 24 кГц с тоном, длина пропорциональна числу слов;
- стоки: по каждому запросу свои id, файлы отдаются из заранее сгенерированных
  ffmpeg тестовых видео и картинок.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import re
import struct
import threading
import wave
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

PLAN_TEXT = """\
Дуга: загадка → разгадка → вывод.

Часть 1. Крючок — короткий служебный блок, 1 мин. Зачем смотреть.
Часть 2. Ядро — ядро, 3 мин. Главная история.
Часть 3. Финал — важный блок, 1 мин. Что запомнить.

Риски: нет.
"""

# Секунд «речи» на слово у поддельного TTS: в 4–5 раз быстрее живого диктора,
# чтобы ролик в тесте был коротким.
SECONDS_PER_WORD = 0.1
TTS_RATE = 24000
# Ключ, который все поддельные API отвергают, как настоящие отвергают неверный
BAD_KEY = "bad-key"

_NUMBERED = re.compile(r"^(\d+)\. ", re.MULTILINE)


def chapter_text(n: int) -> str:
    """Текст главы n: несколько абзацев, Markdown-разметка (её должна снять очистка)."""
    return (
        f"## Часть {n}\n\n"
        f"Это **первое** предложение главы {n} про далёкий космос. "
        f"Звёзды рождаются в облаках газа и пыли. Мы посмотрим, как это происходит.\n\n"
        f"Второй абзац главы {n} рассказывает о телескопе «Хаббл». "
        f"Он сделал тысячи снимков туманностей! Что же он увидел?\n\n"
        f"Наконец, третий абзац главы {n} подводит итог. Вселенная огромна и красива."
    )


def tone_wav(seconds: float, rate: int = TTS_RATE, freq: float = 220.0) -> bytes:
    """WAV 16 бит моно с тихим тоном: у loudnorm должен быть сигнал, а не тишина."""
    n = max(1, int(seconds * rate))
    frames = b"".join(
        struct.pack("<h", int(6000 * math.sin(2 * math.pi * freq * i / rate))) for i in range(n)
    )
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(frames)
    return buf.getvalue()


@dataclass
class Call:
    method: str
    path: str
    query: dict[str, list[str]]
    headers: dict[str, str]
    body: dict | None


@dataclass
class FakeApis:
    """Состояние сервера: файлы для скачивания и журнал запросов."""

    files: dict[str, Path]  # имя → файл, отдаётся по /files/<имя>
    calls: list[Call] = field(default_factory=list)
    url: str = ""
    chapter_count: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)

    def paths(self, prefix: str) -> list[Call]:
        return [c for c in self.calls if c.path.startswith(prefix)]

    # --- Claude ------------------------------------------------------------------

    def claude(self, body: dict) -> tuple[str, str]:
        """(режим, текст ответа). Режим: stream — потоковый текст, json — разбор."""
        prompt = body["messages"][0]["content"]
        if isinstance(prompt, list):
            prompt = "".join(b.get("text", "") for b in prompt)
        schema = ((body.get("output_config") or {}).get("format") or {}).get("schema")
        if schema:
            props = schema.get("properties", {})
            if "parts" in props:
                return "json", json.dumps(self._plan_structure())
            if "scenes" in props:
                return "json", json.dumps(self._scenes(prompt))
            raise AssertionError(f"Неизвестная схема: {list(props)}")
        if prompt.startswith("ПЛАН"):
            return "text", PLAN_TEXT
        with self.lock:
            self.chapter_count += 1
            n = self.chapter_count
        return "text", chapter_text(n)

    @staticmethod
    def _plan_structure() -> dict:
        return {
            "arc": "загадка → разгадка → вывод",
            "parts": [
                {"title": "Крючок", "weight": "service", "minutes": 1, "brief": "зачем смотреть"},
                {"title": "Ядро", "weight": "core", "minutes": 3, "brief": "главная история"},
                {"title": "Финал", "weight": "important", "minutes": 1, "brief": "что запомнить"},
            ],
        }

    @staticmethod
    def _scenes(prompt: str) -> dict:
        text = prompt.split("Текст части:", 1)[-1]
        count = len(_NUMBERED.findall(text)) or 1
        scenes = []
        for k, start in enumerate(range(1, count + 1, 2)):
            image = k % 3 == 2  # каждая третья сцена — картинка с запросом в Wikimedia
            scenes.append(
                {
                    "start": start,
                    "kind": "image" if image else "video",
                    "query": f"space scene {start}",
                    "alt_query": "night sky",
                    "wiki_query": "Hubble Space Telescope" if image else None,
                }
            )
        return {"scenes": scenes}

    # --- Gemini ------------------------------------------------------------------

    @staticmethod
    def gemini(body: dict) -> dict:
        text = " ".join(
            p.get("text", "") for c in body.get("contents", []) for p in c.get("parts", [])
        )
        gen = body.get("generationConfig") or {}
        if gen.get("responseMimeType") == "application/json":  # раскадровка без Claude
            props = (gen.get("responseJsonSchema") or {}).get("properties", {})
            if "scenes" not in props:
                raise AssertionError(f"Неизвестная схема Gemini: {list(props)}")
            answer = json.dumps(FakeApis._scenes(text))
            return {
                "candidates": [
                    {
                        "content": {"role": "model", "parts": [{"text": answer}]},
                        "finishReason": "STOP",
                    }
                ],
                "usageMetadata": {"promptTokenCount": 50, "candidatesTokenCount": 20},
            }
        audio = tone_wav(max(0.3, len(text.split()) * SECONDS_PER_WORD))
        return {
            "candidates": [
                {
                    "content": {
                        "role": "model",
                        "parts": [{"inlineData": {"mimeType": "audio/wav", "data": _b64(audio)}}],
                    },
                    "finishReason": "STOP",
                }
            ],
            "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 100},
        }

    # --- стоки -------------------------------------------------------------------

    def _file_url(self, name: str) -> str:
        return f"{self.url}/files/{name}"

    @staticmethod
    def _id(*parts: object) -> int:
        return int(hashlib.sha1(repr(parts).encode()).hexdigest()[:8], 16)

    def pexels(self, path: str, q: dict[str, list[str]]) -> dict:
        query = q["query"][0]
        if path.endswith("/videos/search"):
            return {
                "videos": [
                    {
                        "id": self._id("pexels-v", query, i),
                        "url": f"https://www.pexels.com/video/{i}/",
                        "duration": 5,
                        "user": {"name": "Pexels Author"},
                        "video_files": [
                            {
                                "file_type": "video/mp4",
                                "width": 640,
                                "height": 360,
                                "link": self._file_url("clip.mp4"),
                            },
                            {
                                "file_type": "video/mp4",
                                "width": 3840,
                                "height": 2160,
                                "link": self._file_url("clip.mp4") + "?uhd",
                            },
                        ],
                    }  # fmt: skip
                    for i in range(3)
                ]
            }
        return {
            "photos": [
                {
                    "id": self._id("pexels-p", query, i),
                    "url": f"https://www.pexels.com/photo/{i}/",
                    "width": 1600,
                    "height": 900,
                    "photographer": "Pexels Photographer",
                    "src": {"original": self._file_url("photo.jpg")},
                }
                for i in range(3)
            ]
        }

    def pixabay(self, path: str, q: dict[str, list[str]]) -> dict:
        query = q["q"][0]
        if path.endswith("/videos/"):
            return {
                "hits": [
                    {
                        "id": self._id("pixabay-v", query, i),
                        "pageURL": f"https://pixabay.com/videos/{i}/",
                        "duration": 5,
                        "user": "pixabay_user",
                        "videos": {
                            "medium": {
                                "url": self._file_url("clip_short.mp4"),
                                "width": 640,
                                "height": 360,
                            },
                        },
                    }  # fmt: skip
                    for i in range(3)
                ]
            }
        return {
            "hits": [
                {
                    "id": self._id("pixabay-p", query, i),
                    "pageURL": f"https://pixabay.com/photos/{i}/",
                    "user": "pixabay_user",
                    "largeImageURL": self._file_url("photo.jpg"),
                    "imageWidth": 1600,
                    "imageHeight": 900,
                }
                for i in range(3)
            ]
        }

    def wikimedia(self, q: dict[str, list[str]]) -> dict:
        query = q["gsrsearch"][0]
        pages = [
            {
                "pageid": self._id("wiki", query, i),
                "index": i,
                "title": f"File:Test {i}.png",
                "imageinfo": [
                    {
                        "url": self._file_url("wiki.png"),
                        "thumburl": self._file_url("wiki.png"),
                        "descriptionurl": f"https://commons.wikimedia.org/wiki/File:Test_{i}.png",
                        "width": 1200,
                        "height": 800,
                        "mime": "image/png",
                        "extmetadata": {
                            "LicenseShortName": {"value": "CC BY-SA 4.0"},
                            "Artist": {"value": '<a href="//x">Wiki &amp; Author</a>'},
                        },
                    }
                ],
            }
            for i in range(2)
        ]
        return {"query": {"pages": pages}}


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _sse(event: str, data: dict) -> bytes:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode()


def _message(model: str, text: str) -> dict:
    return {
        "id": "msg_fake",
        "type": "message",
        "role": "assistant",
        "model": model,
        "content": [{"type": "text", "text": text}],
        "stop_reason": "end_turn",
        "stop_sequence": None,
        "usage": {"input_tokens": 100, "output_tokens": 50},
    }


def _stream(model: str, text: str) -> bytes:
    head = _message(model, "")
    head["content"] = []
    head["stop_reason"] = None
    head["usage"] = {"input_tokens": 100, "output_tokens": 1}
    half = len(text) // 2
    return b"".join(
        [
            _sse("message_start", {"type": "message_start", "message": head}),
            _sse(
                "content_block_start",
                {
                    "type": "content_block_start",
                    "index": 0,
                    "content_block": {"type": "text", "text": ""},
                },
            ),  # fmt: skip
            *(
                _sse(
                    "content_block_delta",
                    {
                        "type": "content_block_delta",
                        "index": 0,
                        "delta": {"type": "text_delta", "text": piece},
                    },
                )  # fmt: skip
                for piece in (text[:half], text[half:])
            ),
            _sse("content_block_stop", {"type": "content_block_stop", "index": 0}),
            _sse(
                "message_delta",
                {
                    "type": "message_delta",
                    "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                    "usage": {"output_tokens": 50},
                },
            ),  # fmt: skip
            _sse("message_stop", {"type": "message_stop"}),
        ]
    )


def make_handler(state: FakeApis) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args) -> None:  # не засорять вывод pytest
            pass

        def _send(self, status: int, body: bytes, ctype: str = "application/json") -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _json(self, data: dict, status: int = 200) -> None:
            self._send(status, json.dumps(data, ensure_ascii=False).encode())

        def _record(self, body: dict | None) -> tuple[str, dict[str, list[str]]]:
            url = urlparse(self.path)
            q = parse_qs(url.query)
            with state.lock:
                state.calls.append(
                    Call(self.command, url.path, q, {k.lower(): v for k, v in self.headers.items()},
                         body)
                )  # fmt: skip
            return url.path, q

        def do_GET(self) -> None:
            path, q = self._record(None)
            if path.startswith("/files/"):
                f = state.files.get(path.removeprefix("/files/"))
                if f is None:
                    self._send(404, b"not found", "text/plain")
                else:
                    self._send(200, f.read_bytes(), "application/octet-stream")
            elif path.startswith("/pexels/"):
                if self.headers.get("Authorization") in (None, BAD_KEY):
                    self._json({"error": "no key"}, 401)
                else:
                    self._json(state.pexels(path, q))
            elif path.startswith("/pixabay/"):
                if q.get("key") == [BAD_KEY]:
                    self._send(400, b"[ERROR 400] Invalid or missing API key", "text/plain")
                else:
                    self._json(state.pixabay(path, q))
            elif path.startswith("/wikimedia/"):
                self._json(state.wikimedia(q))
            else:
                self._send(404, b"unknown", "text/plain")

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            path, _ = self._record(body)
            if path == "/v1/messages":
                key = self.headers.get("x-api-key") or self.headers.get("Authorization", "")[7:]
                if not key or key == BAD_KEY:
                    self._json({"type": "error", "error": {"type": "authentication_error",
                                "message": "no key"}}, 401)  # fmt: skip
                    return
                mode, text = state.claude(body)
                if body.get("stream"):
                    self._send(200, _stream(body["model"], text), "text/event-stream")
                else:
                    self._json(_message(body["model"], text))
            elif ":generateContent" in path:
                if self.headers.get("x-goog-api-key") == BAD_KEY:
                    self._json({"error": {"code": 400, "message": "API key not valid.",
                                "status": "INVALID_ARGUMENT"}}, 400)  # fmt: skip
                else:
                    self._json(state.gemini(body))
            else:
                self._send(404, b"unknown", "text/plain")

    return Handler


def start(files: dict[str, Path]) -> tuple[FakeApis, ThreadingHTTPServer]:
    state = FakeApis(files=files)
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
    state.url = f"http://127.0.0.1:{server.server_address[1]}"
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return state, server
