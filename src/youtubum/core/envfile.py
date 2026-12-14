"""Файл .env: где он лежит, чтение и правка отдельных ключей с сохранением комментариев."""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

ENV_NAME = ".env"
EXAMPLE_NAME = ".env.example"

# Строка вида `KEY=value` или закомментированная `# KEY=value` (так ключи лежат в .env.example)
_LINE_RE = re.compile(r"^(?P<comment>#\s*)?(?P<key>[A-Z][A-Z0-9_]*)\s*=(?P<value>.*)$")


def repo_root() -> Path | None:
    """Папка репозитория, если пакет установлен из исходников (`pip install -e .`)."""
    root = Path(__file__).resolve().parents[3]
    return (
        root
        if (root / "pyproject.toml").is_file() and (root / "src" / "youtubum").is_dir()
        else None
    )


def env_files() -> tuple[Path, ...]:
    """Откуда настройки читают .env, по возрастанию приоритета.

    Сначала .env в папке репозитория — тогда `youtubum` работает из любой папки,
    потом .env в текущей папке (как раньше). `YOUTUBUM_ENV_FILE` задаёт файл явно.
    """
    explicit = os.environ.get("YOUTUBUM_ENV_FILE")
    if explicit:
        return (Path(explicit).expanduser(),)
    files: list[Path] = []
    root = repo_root()
    if root:
        files.append(root / ENV_NAME)
    cwd_env = Path.cwd() / ENV_NAME
    if not files or cwd_env.resolve() != files[0].resolve():
        files.append(cwd_env)
    return tuple(files)


def default_env_file() -> Path:
    """Куда записывать ключи: явный файл, иначе уже существующий .env, иначе .env репозитория."""
    files = env_files()
    for path in reversed(files):
        if path.is_file():
            return path
    return files[0]


def strip_quotes(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    # комментарий после значения: KEY=abc  # пояснение
    if " #" in value:
        value = value.split(" #", 1)[0].rstrip()
    return value


def read_env(path: Path) -> dict[str, str]:
    """Незакомментированные ключи файла (без кавычек)."""
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        m = _LINE_RE.match(line.strip())
        if m and not m["comment"]:
            values[m["key"]] = strip_quotes(m["value"])
    return values


def ensure_env_file(path: Path) -> bool:
    """Создать .env из .env.example рядом с ним (или пустой). True — файл создан сейчас."""
    if path.is_file():
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    example = path.parent / EXAMPLE_NAME
    if not example.is_file() and (root := repo_root()):
        example = root / EXAMPLE_NAME
    if example.is_file():
        shutil.copyfile(example, path)
    else:
        path.write_text("# Настройки YouTubum\n", encoding="utf-8")
    return True


def _format_value(value: str) -> str:
    if value == "" or re.fullmatch(r"[A-Za-z0-9_\-.:,/@+=~]+", value):
        return value
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def update_env(path: Path, updates: dict[str, str]) -> None:
    """Записать ключи в .env: заменить строку `KEY=` (или раскомментировать `# KEY=`),
    иначе дописать в конец. Остальные строки и комментарии не трогаются."""
    lines = path.read_text(encoding="utf-8-sig").splitlines() if path.is_file() else []
    pending = dict(updates)
    # сначала ищем действующую строку, и только если её нет — закомментированную
    for want_comment in (False, True):
        for i, line in enumerate(lines):
            m = _LINE_RE.match(line.strip())
            if not m or m["key"] not in pending or bool(m["comment"]) != want_comment:
                continue
            key = m["key"]
            lines[i] = f"{key}={_format_value(pending.pop(key))}"
    if pending:
        if lines and lines[-1].strip():
            lines.append("")
        lines += [f"{k}={_format_value(v)}" for k, v in pending.items()]
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(tmp, path)
