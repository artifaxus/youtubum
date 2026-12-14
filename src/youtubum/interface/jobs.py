"""Фоновые задачи бота: шаги конвейера запускаются как отдельные процессы CLI.

Бот не вызывает модули напрямую, а запускает `youtubum ...` в дочернем процессе:
так долгий рендер не блокирует бота, его можно отменить, а вывод команды
(то же, что видно в терминале) становится сообщениями о ходе работы.

Одна папка видео — не больше одной задачи сразу. Всего одновременно выполняется
`max_jobs` задач (по умолчанию одна: рендер и так занимает весь процессор),
остальные ждут в очереди.
"""

from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import time
from collections import deque
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from itertools import count
from pathlib import Path


class JobState(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass
class Step:
    """Один запуск CLI: `youtubum <args>`.

    `when` — проверка прямо перед запуском (например «озвучка уже загружена»):
    вернула строку — шаг пропускается с этим пояснением.
    """

    title: str
    args: list[str]
    when: Callable[[], str | None] | None = None


def cli_command(args: Sequence[str]) -> list[str]:
    """Команда для запуска CLI тем же Python, что и бот."""
    return [sys.executable, "-m", "youtubum.cli", *args]


@dataclass
class Job:
    project_id: str
    project_root: Path
    action: str  # ключ действия, например "script" или "all"
    title: str  # для людей, например «Сценарий»
    steps: list[Step]
    chat_id: int
    user_id: int
    id: int = 0
    state: JobState = JobState.QUEUED
    step_index: int = 0
    log: deque[str] = field(default_factory=lambda: deque(maxlen=200))
    skipped: list[str] = field(default_factory=list)
    error: str | None = None
    created: float = field(default_factory=time.monotonic)
    started: float | None = None
    finished: float | None = None
    _process: asyncio.subprocess.Process | None = field(default=None, repr=False)
    _cancel: bool = field(default=False, repr=False)

    @property
    def step(self) -> Step | None:
        return self.steps[self.step_index] if self.step_index < len(self.steps) else None

    @property
    def elapsed(self) -> float:
        if self.started is None:
            return 0.0
        return (self.finished or time.monotonic()) - self.started

    @property
    def active(self) -> bool:
        return self.state in (JobState.QUEUED, JobState.RUNNING)

    def tail(self, n: int = 6) -> list[str]:
        return list(self.log)[-n:]


Listener = Callable[[Job], Awaitable[None]]


class JobError(Exception):
    pass


class JobManager:
    """Очередь задач с ограничением одновременных запусков."""

    def __init__(
        self,
        *,
        max_jobs: int = 1,
        cwd: Path | None = None,
        command: Callable[[Sequence[str]], list[str]] = cli_command,
        on_update: Listener | None = None,
        on_finish: Listener | None = None,
        env: dict[str, str] | None = None,
    ):
        self._sem = asyncio.Semaphore(max(1, max_jobs))
        self._cwd = cwd
        self._command = command
        self._on_update = on_update
        self._on_finish = on_finish
        self._env = env
        self._ids = count(1)
        self.jobs: dict[int, Job] = {}
        self._tasks: dict[int, asyncio.Task[None]] = {}

    def set_env(self, updates: dict[str, str]) -> None:
        """Поменять переменные окружения для следующих запусков (например, /tools)."""
        self._env = {**(self._env if self._env is not None else os.environ), **updates}

    # --- запросы ---------------------------------------------------------------

    def active(self) -> list[Job]:
        return [j for j in self.jobs.values() if j.active]

    def for_project(self, project_id: str) -> Job | None:
        for job in self.active():
            if job.project_id == project_id:
                return job
        return None

    def queue_position(self, job: Job) -> int:
        """Сколько задач впереди в очереди (0 — уже выполняется или следующая)."""
        queued = sorted(
            (j for j in self.jobs.values() if j.state == JobState.QUEUED), key=lambda j: j.id
        )
        return next((i for i, j in enumerate(queued) if j.id == job.id), 0)

    # --- управление ------------------------------------------------------------

    def submit(self, job: Job) -> Job:
        busy = self.for_project(job.project_id)
        if busy:
            raise JobError(f"С этим роликом уже идёт задача «{busy.title}» (№{busy.id})")
        job.id = next(self._ids)
        self.jobs[job.id] = job
        self._tasks[job.id] = asyncio.create_task(self._run(job), name=f"job-{job.id}")
        self._forget_old()
        return job

    def cancel(self, job: Job) -> bool:
        if not job.active:
            return False
        job._cancel = True
        if job._process and job._process.returncode is None:
            _kill_tree(job._process)
        task = self._tasks.get(job.id)
        if job.state == JobState.QUEUED and task:
            task.cancel()
        return True

    async def wait(self, job: Job) -> None:
        task = self._tasks.get(job.id)
        if task:
            await asyncio.gather(task, return_exceptions=True)

    async def shutdown(self) -> None:
        for job in self.active():
            self.cancel(job)
        await asyncio.gather(*self._tasks.values(), return_exceptions=True)

    # --- выполнение ------------------------------------------------------------

    async def _run(self, job: Job) -> None:
        try:
            async with self._sem:
                if job._cancel:
                    raise asyncio.CancelledError
                job.state = JobState.RUNNING
                job.started = time.monotonic()
                await self._notify(self._on_update, job)
                for i, step in enumerate(job.steps):
                    job.step_index = i
                    if job._cancel:
                        break
                    reason = step.when() if step.when else None
                    if reason:
                        job.skipped.append(f"{step.title}: {reason}")
                        job.log.append(f"— {step.title}: пропуск ({reason})")
                        continue
                    job.log.append(f"▶ {step.title}")
                    await self._notify(self._on_update, job)
                    code = await self._exec(job, step)
                    if job._cancel:
                        break
                    if code != 0:
                        job.state = JobState.FAILED
                        job.error = _last_error(job) or f"команда завершилась с кодом {code}"
                        break
                if job._cancel:
                    job.state = JobState.CANCELLED
                elif job.state == JobState.RUNNING:
                    job.state = JobState.DONE
                    job.step_index = len(job.steps)
        except asyncio.CancelledError:
            job.state = JobState.CANCELLED
        except Exception as exc:  # noqa: BLE001 — задача не должна ронять бота
            job.state = JobState.FAILED
            job.error = f"{type(exc).__name__}: {exc}"
        finally:
            job.finished = time.monotonic()
            job._process = None
            await self._notify(self._on_finish, job)

    async def _exec(self, job: Job, step: Step) -> int:
        env = dict(self._env if self._env is not None else os.environ)
        env.setdefault("PYTHONUNBUFFERED", "1")
        env["PYTHONIOENCODING"] = "utf-8"
        env["NO_COLOR"] = "1"
        env["_TYPER_STANDARD_TRACEBACK"] = "1"  # обычный traceback вместо рамок rich
        kwargs: dict[str, object] = {}
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        else:
            kwargs["start_new_session"] = True  # чтобы отмена убила и ffmpeg
        proc = await asyncio.create_subprocess_exec(
            *self._command(step.args),
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            cwd=self._cwd,
            env=env,
            **kwargs,
        )
        job._process = proc
        assert proc.stdout is not None
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                break
            line = raw.decode("utf-8", errors="replace").rstrip()
            if line:
                job.log.append(line)
        return await proc.wait()

    def _forget_old(self, keep: int = 50) -> None:
        done = sorted((j for j in self.jobs.values() if not j.active), key=lambda j: j.id)
        for job in done[:-keep] if len(done) > keep else []:
            self.jobs.pop(job.id, None)
            self._tasks.pop(job.id, None)

    @staticmethod
    async def _notify(listener: Listener | None, job: Job) -> None:
        if listener is None:
            return
        try:
            await listener(job)
        except Exception:  # noqa: BLE001 — ошибка отправки сообщения не должна рвать задачу
            pass


def _last_error(job: Job) -> str | None:
    for line in reversed(job.log):
        if line.startswith("Ошибка") or "Error" in line or "Traceback" in line:
            return line
    return job.log[-1] if job.log else None


def _kill_tree(proc: asyncio.subprocess.Process) -> None:
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                capture_output=True,
                check=False,
            )
        else:
            os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError, OSError):
        try:
            proc.kill()
        except ProcessLookupError:
            pass
