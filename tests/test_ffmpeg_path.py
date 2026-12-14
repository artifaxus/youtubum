"""Поиск FFmpeg вне PATH: своя папка установщика, C:\\ffmpeg, YOUTUBUM_FFMPEG_DIR."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from youtubum.core import ffmpeg_path
from youtubum.core.ffmpeg_path import candidate_dirs, ensure_ffmpeg_on_path, tools_home


@pytest.fixture(autouse=True)
def _no_system_dirs(monkeypatch):
    """Не смотреть в настоящие /opt/homebrew/bin и т. п.: на раннере там бывает FFmpeg."""
    monkeypatch.setattr(ffmpeg_path, "UNIX_DIRS", [])


def _make_tools(directory: Path, suffix: str = "") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    for tool in ("ffmpeg", "ffprobe"):
        (directory / f"{tool}{suffix}").write_text("")
    return directory


def _no_which(_: str) -> None:
    return None


def test_already_on_path_changes_nothing(tmp_path):
    env = {"PATH": "/usr/bin"}
    added = ensure_ffmpeg_on_path(None, which=lambda t: f"/usr/bin/{t}", env=env, windows=False)
    assert added is None
    assert env["PATH"] == "/usr/bin"


def test_installer_folder_is_found_on_linux(tmp_path):
    env = {"PATH": "/usr/bin", "XDG_DATA_HOME": str(tmp_path / "data")}
    bin_dir = _make_tools(tools_home(env, windows=False) / "bin")
    added = ensure_ffmpeg_on_path(None, which=_no_which, env=env, windows=False)
    assert added == bin_dir
    assert env["PATH"] == f"{bin_dir}{os.pathsep}/usr/bin"


def test_configured_folder_wins(tmp_path):
    env = {"PATH": "", "XDG_DATA_HOME": str(tmp_path / "data")}
    _make_tools(tools_home(env, windows=False) / "bin")
    mine = _make_tools(tmp_path / "my-ffmpeg" / "bin")
    # можно указать и саму папку bin, и папку сборки над ней
    assert (
        ensure_ffmpeg_on_path(tmp_path / "my-ffmpeg", which=_no_which, env=env, windows=False)
        == mine
    )


def test_windows_candidates_cover_manual_c_ffmpeg(tmp_path):
    drive = tmp_path / "C"
    env = {"SystemDrive": str(drive), "LOCALAPPDATA": str(tmp_path / "la")}
    # распаковано «как есть»: C:\ffmpeg\ffmpeg-9.1-essentials_build\bin
    nested = _make_tools(drive / "ffmpeg" / "ffmpeg-9.1-essentials_build" / "bin", ".exe")
    dirs = candidate_dirs(None, env, windows=True)
    assert dirs[0] == tmp_path / "la" / "YouTubum" / "ffmpeg" / "bin"
    assert drive / "ffmpeg" / "bin" in dirs
    assert nested in dirs
    env["PATH"] = ""
    assert ensure_ffmpeg_on_path(None, which=_no_which, env=env, windows=True) == nested


def test_windows_plain_c_ffmpeg_bin(tmp_path):
    drive = tmp_path / "C"
    env = {"SystemDrive": str(drive), "LOCALAPPDATA": str(tmp_path / "la"), "PATH": ""}
    plain = _make_tools(drive / "ffmpeg" / "bin", ".exe")
    _make_tools(drive / "ffmpeg" / "old-build" / "bin", ".exe")
    assert ensure_ffmpeg_on_path(None, which=_no_which, env=env, windows=True) == plain


def test_only_ffmpeg_without_ffprobe_is_not_enough(tmp_path):
    env = {"PATH": "", "XDG_DATA_HOME": str(tmp_path / "data")}
    bin_dir = tools_home(env, windows=False) / "bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "ffmpeg").write_text("")
    assert ensure_ffmpeg_on_path(None, which=_no_which, env=env, windows=False) is None
    assert env["PATH"] == ""


def test_installer_build_beats_system_ffmpeg(tmp_path):
    # системный ffmpeg без H.264 (ffmpeg-free) + своя сборка установщика → своя первой
    env = {"PATH": "/usr/bin", "XDG_DATA_HOME": str(tmp_path / "data")}
    bin_dir = _make_tools(tools_home(env, windows=False) / "bin")
    added = ensure_ffmpeg_on_path(None, which=lambda t: f"/usr/bin/{t}", env=env, windows=False)
    assert added == bin_dir
    assert env["PATH"].split(os.pathsep) == [str(bin_dir), "/usr/bin"]
    # повторный запуск (дочерний процесс бота) PATH не раздувает
    assert ensure_ffmpeg_on_path(None, which=_no_which, env=env, windows=False) is None
    assert env["PATH"].split(os.pathsep) == [str(bin_dir), "/usr/bin"]
