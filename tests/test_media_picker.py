import json

import httpx2 as httpx
import pytest
from typer.testing import CliRunner

from youtubum.cli import app
from youtubum.core.config import get_settings
from youtubum.core.project import Stage, VideoProject
from youtubum.media_picker.picker import (
    MediaError,
    Searcher,
    edit_scene,
    fetch_media,
    set_local_file,
)
from youtubum.media_picker.scenes import (
    SceneDraft,
    SceneDrafts,
    build_scenes,
    load_storyboard,
    normalize_starts,
    plan_storyboard,
    save_storyboard,
    split_sentences,
)
from youtubum.media_picker.sources import (
    Candidate,
    PexelsSource,
    PixabaySource,
    RateLimited,
    SearchCache,
    WikimediaSource,
    pick_size,
)

# --- раскадровка ----------------------------------------------------------------


def test_split_sentences():
    text = "Первое предложение. Второе — с тире! «Третье» в кавычках?\n\nНовый абзац… И ещё."
    assert split_sentences(text) == [
        "Первое предложение.",
        "Второе — с тире!",
        "«Третье» в кавычках?",
        "Новый абзац…",
        "И ещё.",
    ]


def test_normalize_starts():
    assert normalize_starts([3, 3, 0, 9, 5], 6) == [1, 3, 5]
    assert normalize_starts([], 4) == [1]


def test_build_scenes_fractions():
    sentences = ["раз два", "три четыре", "пять шесть семь восемь"]
    drafts = [
        SceneDraft(start=2, kind="video", query="forest", alt_query="nature"),
        SceneDraft(start=3, kind="image", query="map", alt_query="old map", wiki_query="X"),
    ]
    scenes = build_scenes(sentences, drafts)
    # первое предложение без сцены → добавлена сцена с 1, взят запрос ближайшей
    assert [s.n for s in scenes] == [1, 2, 3]
    assert [(s.start, s.end) for s in scenes] == [(0, 0.25), (0.25, 0.5), (0.5, 1.0)]
    assert scenes[0].query == "forest" and scenes[2].wiki_query == "X"
    assert scenes[2].text == "пять шесть семь восемь"


class FakePlanner:
    def __init__(self):
        self.prompts = []

    def plan(self, prompt: str) -> SceneDrafts:
        self.prompts.append(prompt)
        n = len(self.prompts)
        return SceneDrafts(
            scenes=[
                SceneDraft(start=1, kind="video", query=f"q{n}a", alt_query="common"),
                SceneDraft(start=2, kind="image", query=f"q{n}b", alt_query="common"),
            ]
        )


@pytest.fixture
def planned(scripted):
    planner = FakePlanner()
    assert plan_storyboard(scripted, planner, scene_seconds=5) == [1, 2, 3]
    assert "Космос" in planner.prompts[0] and "1. " in planner.prompts[0]
    return scripted


def test_plan_storyboard(planned):
    board = load_storyboard(planned)
    assert [c.index for c in board.chapters] == [1, 2, 3]
    assert len(board.chapter(1).scenes) == 2
    assert board.chapter(1).scenes[-1].end == 1.0
    # повторный запуск ничего не делает, --only переделывает одну часть
    planner = FakePlanner()
    assert plan_storyboard(planned, planner) == []
    assert plan_storyboard(planned, planner, only=[2]) == [2]


# --- источники --------------------------------------------------------------------


def _client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_pick_size():
    files = [{"url": "a", "width": 3840}, {"url": "b", "width": 1920}, {"url": "c", "width": 960}]
    assert pick_size(files, 1920)["url"] == "b"
    assert pick_size([{"url": "a", "width": 3840}], 1920)["url"] == "a"


def test_pexels_videos_and_cache(tmp_path):
    calls = []

    def handler(request):
        calls.append(request)
        assert request.headers["Authorization"] == "KEY"
        assert request.url.path == "/v1/videos/search"
        return httpx.Response(
            200,
            json={
                "videos": [
                    {"id": 1, "duration": 2, "video_files": []},  # слишком короткое
                    {
                        "id": 2,
                        "duration": 12,
                        "url": "https://www.pexels.com/video/2/",
                        "user": {"name": "Ann"},
                        "video_files": [
                            {"file_type": "video/mp4", "width": 3840, "height": 2160, "link": "4k"},
                            {"file_type": "video/mp4", "width": 1920, "height": 1080, "link": "hd"},
                            {"file_type": "video/mp4", "width": 1080, "height": 1920, "link": "v"},
                        ],
                    },
                ]
            },
        )

    src = PexelsSource("KEY", _client(handler), cache=SearchCache(tmp_path))
    found = src.search("misty forest", "video")
    assert [(c.source_id, c.download_url, c.author) for c in found] == [("2", "hd", "Ann")]
    assert src.search("misty forest", "video")[0].duration == 12  # из кэша
    assert len(calls) == 1


def test_pexels_photo_resized():
    def handler(request):
        assert request.url.path == "/v1/search"
        return httpx.Response(
            200,
            json={
                "photos": [
                    {
                        "id": 7,
                        "width": 6000,
                        "height": 4000,
                        "photographer": "Bob",
                        "src": {"original": "https://images.pexels.com/p/7.jpeg"},
                    }
                ]
            },
        )

    (c,) = PexelsSource("K", _client(handler)).search("x", "image")
    assert c.download_url.endswith("w=1920") and (c.width, c.height) == (1920, 1280)
    assert c.ext == ".jpg"


def test_pexels_rate_limit():
    src = PexelsSource("K", _client(lambda r: httpx.Response(429)))
    with pytest.raises(RateLimited):
        src.search("x", "video")


def test_pixabay_video():
    def handler(request):
        assert request.url.path == "/api/videos/"
        assert request.url.params["key"] == "PK"
        return httpx.Response(
            200,
            json={
                "hits": [
                    {
                        "id": 5,
                        "duration": 20,
                        "pageURL": "https://pixabay.com/videos/5/",
                        "user": "cat",
                        "videos": {
                            "large": {"url": "", "width": 0, "height": 0},
                            "medium": {"url": "m.mp4", "width": 1920, "height": 1080},
                            "small": {"url": "s.mp4", "width": 1280, "height": 720},
                        },
                    }
                ]
            },
        )

    (c,) = PixabaySource("PK", _client(handler)).search("sea", "video")
    assert (c.download_url, c.license) == ("m.mp4", "Pixabay Content License")


def test_wikimedia_filters():
    def page(pid, mime="image/jpeg", w=3000, h=2000, lic="CC BY-SA 4.0"):
        return {
            "pageid": pid,
            "index": pid,
            "imageinfo": [
                {
                    "url": f"https://upload/{pid}.jpg",
                    "thumburl": f"https://upload/thumb/{pid}.jpg",
                    "descriptionurl": f"https://commons/{pid}",
                    "width": w,
                    "height": h,
                    "mime": mime,
                    "extmetadata": {
                        "LicenseShortName": {"value": lic},
                        "Artist": {"value": '<a href="x">Ivan &amp; Co</a>'},
                    },
                }
            ],
        }

    def handler(request):
        assert "filetype:bitmap" in request.url.params["gsrsearch"]
        pages = [
            page(3),
            page(1, mime="image/svg+xml"),
            page(2, lic="Fair use"),
            page(4, w=500, h=400),
            page(5, w=1000, h=3000),
        ]
        return httpx.Response(200, json={"query": {"pages": pages}})

    (c,) = WikimediaSource(_client(handler)).search("Dyatlov Pass", "image")
    assert c.source_id == "3" and c.download_url.endswith("thumb/3.jpg")
    assert c.author == "Ivan & Co" and c.width == 1920
    assert WikimediaSource(_client(handler)).search("x", "video") == []


# --- подбор и скачивание --------------------------------------------------------------


class FakeSource:
    def __init__(self, name, results=None, error=None):
        self.name = name
        self.results = results or {}
        self.error = error
        self.calls = []

    def search(self, query, kind, limit=15):
        self.calls.append((query, kind))
        if self.error:
            raise self.error
        return [
            Candidate(
                source=self.name,
                source_id=sid,
                kind=kind,
                download_url=f"https://dl/{self.name}/{sid}",
                author="A",
                license="L",
                duration=10.0 if kind == "video" else None,
                ext=".mp4" if kind == "video" else ".jpg",
            )
            for sid in self.results.get((query, kind), [])
        ]


def _downloads():
    return _client(lambda r: httpx.Response(200, content=b"DATA:" + r.url.path.encode()))


def _sources(**over):
    pexels = FakeSource(
        "pexels",
        {
            ("common", "video"): ["v1", "v2", "v3", "v4", "v5", "v6"],
            ("q1a", "video"): ["v1"],
            ("q3a", "video"): ["v1"],  # уже занят в части 1 → возьмёт следующий
        },
    )
    wiki = FakeSource("wikimedia", {("q1b", "image"): ["w1"], ("q2b", "image"): ["w2"]})
    sources = {"pexels": pexels, "pixabay": FakeSource("pixabay"), "wikimedia": wiki}
    sources.update(over)
    return sources


def test_fetch_media(planned):
    project = planned
    sources = _sources()
    report = fetch_media(project, Searcher(sources), _downloads())
    assert report.missing == [] and report.downloaded == 6

    ch1 = project.manifest.chapters[0]
    assert [(i.scene, i.source, i.source_id, i.kind) for i in ch1.media] == [
        (1, "pexels", "v1", "video"),
        (2, "wikimedia", "w1", "image"),
    ]
    assert ch1.media[0].file == "media/ch01_001.mp4" and ch1.media[0].start == 0
    assert ch1.media[-1].end == 1.0
    assert (project.root / "media/ch01_002.jpg").read_bytes() == b"DATA:/wikimedia/w1"
    # ни один кадр не повторяется
    keys = [(i.source, i.source_id) for c in project.manifest.chapters for i in c.media]
    assert len(keys) == len(set(keys))
    assert project.manifest.stages[Stage.MEDIA].status == "done"
    credits = (project.root / "media/credits.md").read_text(encoding="utf-8")
    assert "Pexels" in credits and "Wikimedia" in credits

    # Повторный прогон ничего не качает
    again = fetch_media(project, Searcher(sources), _downloads())
    assert (again.downloaded, again.kept) == (0, 6)


def test_fetch_missing_and_rate_limit(planned):
    project = planned
    progress = []
    broken = FakeSource("pexels", error=RateLimited("pexels: 429"))
    report = fetch_media(
        project,
        Searcher(_sources(pexels=broken), on_progress=progress.append),
        _downloads(),
        on_progress=progress.append,
    )
    assert len(broken.calls) == 1  # после 429 источник больше не дёргаем
    assert any("выключен" in m for m in progress)
    assert (1, 1) in report.missing and (1, 2) not in report.missing
    assert project.manifest.stages[Stage.MEDIA].status == "pending"


def test_edit_scene_and_local_file(planned, tmp_path):
    project = planned
    fetch_media(project, Searcher(_sources()), _downloads())

    # «Другой кадр»: текущий в исключения, файл удалён, fetch берёт следующий
    sc = edit_scene(project, 1, 1)
    assert sc.exclude == ["pexels:v1"]
    assert not (project.root / "media/ch01_001.mp4").exists()
    fetch_media(project, Searcher(_sources()), _downloads())
    first = project.manifest.chapters[0].media[0]
    assert first.source_id == "v5" and first.scene == 1

    # Новый запрос — кадр подбирается заново
    edit_scene(project, 2, 2, query="common", kind="video")
    fetch_media(project, Searcher(_sources()), _downloads())
    ch2 = project.manifest.chapters[1]
    assert ch2.media[1].kind == "video" and ch2.media[1].query == "common"

    # Свой файл и его не трогает даже --force
    own = tmp_path / "my.png"
    own.write_bytes(b"PNG")
    item = set_local_file(project, 3, 2, own)
    assert item.file == "media/ch03_002.png" and item.source == "local"
    fetch_media(project, Searcher(_sources()), _downloads(), force=True)
    assert project.manifest.chapters[2].media[1].source == "local"
    with pytest.raises(MediaError):
        set_local_file(project, 3, 9, own)


def test_fetch_requires_storyboard(scripted):
    with pytest.raises(MediaError, match="media plan"):
        fetch_media(scripted, Searcher({}), _downloads())


def test_storyboard_roundtrip_is_editable(planned):
    board = load_storyboard(planned)
    board.chapters[0].scenes[0].query = "руками"
    save_storyboard(planned, board)
    raw = json.loads((planned.root / "media/scenes.json").read_text(encoding="utf-8"))
    assert raw["chapters"][0]["scenes"][0]["query"] == "руками"


def test_cli_media_status(planned, monkeypatch):
    monkeypatch.setenv("YOUTUBUM_HOME", str(planned.root.parent.parent / "home"))
    get_settings.cache_clear()
    try:
        result = CliRunner().invoke(app, ["media", "status", str(planned.root), "--scenes"])
    finally:
        get_settings.cache_clear()
    assert result.exit_code == 0, result.output
    assert "0/2 сцен с кадром" in result.output and "«q1a»" in result.output
    assert isinstance(VideoProject.load(planned.root), VideoProject)
