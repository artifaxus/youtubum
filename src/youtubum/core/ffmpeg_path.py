"""Найти FFmpeg, даже если его папки нет в PATH этого процесса.

Установщик кладёт FFmpeg в свою папку (`%LOCALAPPDATA%\\YouTubum\\ffmpeg` в Windows,
`~/.local/share/youtubum/ffmpeg` в macOS и Linux) и дописывает её в PATH пользователя,
но окно, открытое раньше, нового PATH не видит. FFmpeg, распакованный вручную
в `C:\\ffmpeg`, тоже часто не добавлен в PATH. Поэтому при запуске CLI проверяем
известные места и, если находим там ffmpeg и ffprobe, дописываем папку в PATH
процесса — её унаследуют и задачи, которые запускает бот.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable, Mapping
from pathlib import Path

TOOLS = ("ffmpeg", "ffprobe")
# Обычные места в macOS и Linux, которых может не быть в PATH окна (Homebrew, ~/.local/bin)
UNIX_DIRS = [Path("/opt/homebrew/bin"), Path("/usr/local/bin"), Path.home() / ".local" / "bin"]


def tools_home(env: Mapping[str, str] | None = None, windows: bool | None = None) -> Path:
    """Папка, куда установщики YouTubum ставят FFmpeg."""
    env = os.environ if env is None else env
    windows = os.name == "nt" if windows is None else windows
    if windows:
        base = env.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "YouTubum" / "ffmpeg"
    base = env.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / "youtubum" / "ffmpeg"


def _glob(root: Path, pattern: str) -> list[Path]:
    try:
        return sorted(root.glob(pattern))
    except OSError:
        return []


def candidate_dirs(
    configured: Path | None = None,
    env: Mapping[str, str] | None = None,
    windows: bool | None = None,
) -> list[Path]:
    """Папки, где стоит искать ffmpeg и ffprobe, по порядку."""
    env = os.environ if env is None else env
    windows = os.name == "nt" if windows is None else windows
    dirs: list[Path] = []
    if configured:
        configured = configured.expanduser()
        dirs += [configured, configured / "bin"]
    dirs.append(tools_home(env, windows) / "bin")
    if windows:
        # «C:» без разделителя — это «текущая папка диска C», поэтому дописываем его
        root = Path((env.get("SystemDrive") or "C:") + os.sep) / "ffmpeg"
        dirs += [root / "bin", root, *_glob(root, "*/bin")]
        if program_files := env.get("ProgramFiles"):
            pf = Path(program_files) / "ffmpeg"
            dirs += [pf / "bin", *_glob(pf, "*/bin")]
        if local := env.get("LOCALAPPDATA"):
            dirs += _glob(Path(local) / "Microsoft" / "WinGet" / "Packages", "Gyan.FFmpeg*/*/bin")
        if profile := env.get("USERPROFILE"):
            dirs.append(Path(profile) / "scoop" / "apps" / "ffmpeg" / "current" / "bin")
    else:
        dirs += UNIX_DIRS
    return dirs


def has_tools(directory: Path, windows: bool | None = None) -> bool:
    windows = os.name == "nt" if windows is None else windows
    suffix = ".exe" if windows else ""
    return all((directory / f"{tool}{suffix}").is_file() for tool in TOOLS)


def ensure_ffmpeg_on_path(
    configured: Path | None = None,
    which: Callable[[str], str | None] = shutil.which,
    env: dict[str, str] | None = None,
    windows: bool | None = None,
) -> Path | None:
    """Если ffmpeg/ffprobe нет в PATH, но они есть в известной папке, — дописать её в PATH.

    Своя сборка установщика и папка из YOUTUBUM_FFMPEG_DIR ставятся первыми в PATH даже
    при системном FFmpeg. Возвращает добавленную папку или None (ничего не поменялось).
    """
    env = os.environ if env is None else env
    # Папка из настроек и сборка, которую поставил установщик, важнее системной: установщик
    # ставит свою, только если системной нет или она без нужных кодеков (ffmpeg-free в Fedora)
    preferred = []
    if configured:
        configured = configured.expanduser()
        preferred += [configured, configured / "bin"]
    preferred.append(tools_home(env, windows) / "bin")
    for directory in preferred:
        if has_tools(directory, windows):
            return _prepend(env, directory)
    if all(which(tool) for tool in TOOLS):
        return None
    for directory in candidate_dirs(None, env, windows):
        if has_tools(directory, windows):
            return _prepend(env, directory)
    return None


def _prepend(env: dict[str, str], directory: Path) -> Path | None:
    parts = env.get("PATH", "").split(os.pathsep)
    if parts and parts[0] == str(directory):
        return None
    env["PATH"] = os.pathsep.join([str(directory), *[p for p in parts if p]])
    return directory
