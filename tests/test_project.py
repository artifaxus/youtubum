import json

import pytest

from youtubum.core.project import (
    SUBDIRS,
    Chapter,
    MediaItem,
    ProjectError,
    Stage,
    VideoProject,
    slugify,
)


def test_create_makes_folder_layout(tmp_path):
    p = VideoProject.create(tmp_path, "Тайна перевала Дятлова", slug="dyatlov")
    assert p.root == tmp_path / "dyatlov"
    for sub in SUBDIRS:
        assert (p.root / sub).is_dir()
    data = json.loads((p.root / "project.json").read_text(encoding="utf-8"))
    assert data["schema_version"] == 1
    assert data["topic"] == "Тайна перевала Дятлова"
    assert set(data["stages"]) == {s.value for s in Stage}


def test_create_does_not_overwrite(tmp_path):
    a = VideoProject.create(tmp_path, "x", slug="same")
    b = VideoProject.create(tmp_path, "x", slug="same")
    assert a.root != b.root and b.root.name == "same-2"


def test_roundtrip_and_stage(tmp_path):
    p = VideoProject.create(tmp_path, "Тема", slug="t")
    p.manifest.chapters.append(
        Chapter(index=1, title="Крючок", weight="service", target_minutes=1.5)
    )
    p.save()
    p.set_stage(Stage.PLAN, "done")

    q = VideoProject.load(p.root)
    assert q.stage(Stage.PLAN).status == "done"
    assert q.stage(Stage.SCRIPT).status == "pending"
    assert q.manifest.chapters[0].title == "Крючок"


def test_media_item_roundtrip(tmp_path):
    p = VideoProject.create(tmp_path, "Тема", slug="m")
    ch = Chapter(index=1, title="A")
    ch.media.append(MediaItem(file="media/a.mp4", kind="video", source="pexels"))
    p.manifest.chapters.append(ch)
    p.save()
    assert VideoProject.load(p.root).manifest.chapters[0].media[0].source == "pexels"


def test_path_guard(tmp_path):
    p = VideoProject.create(tmp_path, "x", slug="g")
    assert p.path("script/ch01.md") == (p.root / "script/ch01.md").resolve()
    with pytest.raises(ProjectError):
        p.path("../escape.txt")


def test_load_rejects_unknown_schema(tmp_path):
    p = VideoProject.create(tmp_path, "x", slug="v")
    data = json.loads((p.root / "project.json").read_text(encoding="utf-8"))
    data["schema_version"] = 99
    (p.root / "project.json").write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ProjectError):
        VideoProject.load(p.root)


def test_slugify():
    assert slugify("Тайна: перевала Дятлова!") == "тайна-перевала-дятлова"
    assert slugify("???") == "video"
