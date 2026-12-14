"""Монтажные проекты для Premiere Pro и DaVinci Resolve.

- `premiere.xml` — Final Cut Pro 7 XML (xmeml v4). Его Premiere Pro открывает
  через File → Import, DaVinci Resolve — через File → Import → Timeline.
- `resolve.fcpxml` — FCPXML 1.10, «родной» формат обмена для Resolve
  (Premiere его без конвертера не читает).

Оба ссылаются на исходные футажи и картинки из media/ с точками входа и выхода,
поэтому у каждой склейки есть запас исходника и её можно сдвинуть или
заменить кадр. Масштаб «заполнить кадр» и медленный наезд на картинки
передаются ключами масштаба. Озвучка и музыка — готовые дорожки
voice.wav и music.m4a из папки монтажа.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from .timeline import Shot, Timeline


@dataclass
class AudioRef:
    path: Path
    channels: int
    frames: int  # длина на шкале


def file_url(path: Path) -> str:
    """file://localhost/… — так пути пишет сам Premiere (и на Windows тоже)."""
    p = path.resolve().as_posix()
    if not p.startswith("/"):
        p = "/" + p  # C:/Users/… → /C:/Users/…
    return "file://localhost" + quote(p, safe="/:")


def cover_scale(shot: Shot, tl: Timeline) -> float | None:
    """Во сколько раз увеличить исходник, чтобы он закрыл кадр без полей."""
    if not shot.width or not shot.height:
        return None
    return max(tl.width / shot.width, tl.height / shot.height)


def _sub(parent: ET.Element, tag: str, text: object | None = None, **attrs: str) -> ET.Element:
    el = ET.SubElement(parent, tag, attrs)
    if text is not None:
        el.text = str(text)
    return el


def _write(root: ET.Element, path: Path, doctype: str) -> None:
    ET.indent(root, space="  ")
    body = ET.tostring(root, encoding="unicode")
    path.write_text(
        f'<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE {doctype}>\n{body}\n', encoding="utf-8"
    )


# --- Final Cut Pro 7 XML (Premiere Pro) ---------------------------------------------------


def _rate(parent: ET.Element, fps: int) -> None:
    r = _sub(parent, "rate")
    _sub(r, "timebase", fps)
    _sub(r, "ntsc", "FALSE")


def _motion(parent: ET.Element, scale: float, keys: list[tuple[int, float]] | None) -> None:
    flt = _sub(parent, "filter")
    eff = _sub(flt, "effect")
    _sub(eff, "name", "Basic Motion")
    _sub(eff, "effectid", "basic")
    _sub(eff, "effectcategory", "motion")
    _sub(eff, "effecttype", "motion")
    _sub(eff, "mediatype", "video")
    par = _sub(eff, "parameter", authoringApp="PremierePro")
    _sub(par, "parameterid", "scale")
    _sub(par, "name", "Scale")
    _sub(par, "valuemin", 0)
    _sub(par, "valuemax", 10000)
    _sub(par, "value", f"{scale * 100:.3f}")
    for when, value in keys or []:
        kf = _sub(par, "keyframe")
        _sub(kf, "when", when)
        _sub(kf, "value", f"{value * 100:.3f}")


def write_xmeml(
    out: Path,
    tl: Timeline,
    media_root: Path,
    voice: AudioRef,
    music: AudioRef | None,
    name: str,
    ken_burns: float = 0.08,
) -> None:
    fps = tl.fps
    root = ET.Element("xmeml", version="4")
    seq = _sub(root, "sequence", id="sequence-1")
    _sub(seq, "name", name)
    _sub(seq, "duration", tl.frames)
    _rate(seq, fps)
    tc = _sub(seq, "timecode")
    _rate(tc, fps)
    _sub(tc, "string", "00:00:00:00")
    _sub(tc, "frame", 0)
    _sub(tc, "displayformat", "NDF")
    media = _sub(seq, "media")

    video = _sub(media, "video")
    fmt = _sub(_sub(video, "format"), "samplecharacteristics")
    _rate(fmt, fps)
    _sub(fmt, "width", tl.width)
    _sub(fmt, "height", tl.height)
    _sub(fmt, "anamorphic", "FALSE")
    _sub(fmt, "pixelaspectratio", "square")
    _sub(fmt, "fielddominance", "none")
    track = _sub(video, "track")

    files: dict[str, str] = {}
    clip_no = 0

    def file_el(parent: ET.Element, path: Path, kind: str, frames: int | None, shot: Shot | None,
                channels: int = 0) -> None:  # fmt: skip
        key = str(path)
        if key in files:
            _sub(parent, "file", id=files[key])
            return
        fid = files[key] = f"file-{len(files) + 1}"
        f = _sub(parent, "file", id=fid)
        _sub(f, "name", path.name)
        _sub(f, "pathurl", file_url(path))
        _rate(f, fps)
        if frames is not None:
            _sub(f, "duration", frames)
        m = _sub(f, "media")
        if kind in ("video", "image"):
            sc = _sub(_sub(m, "video"), "samplecharacteristics")
            _rate(sc, fps)
            if shot and shot.width and shot.height:
                _sub(sc, "width", shot.width)
                _sub(sc, "height", shot.height)
            _sub(sc, "pixelaspectratio", "square")
        else:
            a = _sub(m, "audio")
            sc = _sub(a, "samplecharacteristics")
            _sub(sc, "depth", 16)
            _sub(sc, "samplerate", 48000)
            _sub(a, "channelcount", channels)

    for shot in tl.shots:
        path = media_root / shot.file
        scale = cover_scale(shot, tl)
        for pos, src_in, length in shot.pieces():
            clip_no += 1
            ci = _sub(track, "clipitem", id=f"clipitem-{clip_no}")
            _sub(ci, "name", Path(shot.file).name)
            _sub(ci, "enabled", "TRUE")
            _sub(ci, "duration", shot.src_frames if shot.kind == "video" else length)
            _rate(ci, fps)
            _sub(ci, "start", pos)
            _sub(ci, "end", pos + length)
            _sub(ci, "in", src_in)
            _sub(ci, "out", src_in + length)
            file_el(ci, path, shot.kind, shot.src_frames if shot.kind == "video" else None, shot)
            if scale is not None:
                keys = None
                if shot.kind == "image" and ken_burns > 0:
                    a, b = (scale, scale * (1 + ken_burns))
                    keys = [(0, a), (length, b)] if shot.zoom_in else [(0, b), (length, a)]
                _motion(ci, scale, keys)

    audio = _sub(media, "audio")
    _sub(audio, "numOutputChannels", 2)
    afmt = _sub(_sub(audio, "format"), "samplecharacteristics")
    _sub(afmt, "depth", 16)
    _sub(afmt, "samplerate", 48000)

    def audio_track(ref: AudioRef, channel: int, total: int, explode: bool) -> ET.Element:
        nonlocal clip_no
        attrs = {"premiereTrackType": "Stereo" if ref.channels > 1 else "Mono"}
        if explode:
            attrs |= {"currentExplodedTrackIndex": str(channel - 1),
                      "totalExplodedTrackCount": str(total)}  # fmt: skip
        tr = _sub(audio, "track", **attrs)
        clip_no += 1
        ci_attrs = {"premiereChannelType": "stereo"} if ref.channels > 1 else {}
        ci = _sub(tr, "clipitem", id=f"clipitem-{clip_no}", **ci_attrs)
        _sub(ci, "name", ref.path.name)
        _sub(ci, "enabled", "TRUE")
        _sub(ci, "duration", ref.frames)
        _rate(ci, fps)
        _sub(ci, "start", 0)
        _sub(ci, "end", ref.frames)
        _sub(ci, "in", 0)
        _sub(ci, "out", ref.frames)
        file_el(ci, ref.path, "audio", ref.frames, None, ref.channels)
        st = _sub(ci, "sourcetrack")
        _sub(st, "mediatype", "audio")
        _sub(st, "trackindex", channel)
        return ci

    audio_track(voice, 1, 1, explode=False)
    if music:
        # стерео в xmeml — связанная пара дорожек (левый и правый канал), как это
        # экспортирует сам Premiere; при импорте он собирает её обратно в один клип
        pair = [audio_track(music, ch, 2, explode=True) for ch in (1, 2)]
        for ci in pair:
            for track_no, other in enumerate(pair, start=2):
                link = _sub(ci, "link")
                _sub(link, "linkclipref", other.get("id"))
                _sub(link, "mediatype", "audio")
                _sub(link, "trackindex", track_no)
                _sub(link, "clipindex", 1)
                _sub(link, "groupindex", 1)

    markers = seq  # маркеры глав на шкале последовательности
    for span in tl.chapters:
        mk = _sub(markers, "marker")
        _sub(mk, "name", f"{span.index}. {span.title}")
        _sub(mk, "comment", "")
        _sub(mk, "in", tl.frame(span.start))
        _sub(mk, "out", -1)

    _write(root, out, "xmeml")


# --- FCPXML 1.10 (DaVinci Resolve) ----------------------------------------------------------


def _t(frames: int, fps: int) -> str:
    return f"{frames}/{fps}s" if frames else "0s"


def write_fcpxml(
    out: Path,
    tl: Timeline,
    media_root: Path,
    voice: AudioRef,
    music: AudioRef | None,
    name: str,
    ken_burns: float = 0.08,
) -> None:
    fps = tl.fps
    root = ET.Element("fcpxml", version="1.10")
    res = _sub(root, "resources")
    _sub(res, "format", id="r1", name=f"FFVideoFormat{tl.height}p{fps}",
         frameDuration=f"1/{fps}s", width=str(tl.width), height=str(tl.height),
         colorSpace="1-1-1 (Rec. 709)")  # fmt: skip
    assets: dict[str, str] = {}

    def next_id() -> str:
        return f"r{len(res) + 1}"

    def asset(path: Path, **attrs: str) -> str:
        key = str(path)
        if key not in assets:
            aid = next_id()
            a = _sub(res, "asset", id=aid, name=path.name, start="0s", **attrs)
            _sub(a, "media-rep", kind="original-media", src=file_url(path))
            assets[key] = aid
        return assets[key]

    lib = _sub(root, "library")
    event = _sub(lib, "event", name="YouTubum")
    project = _sub(event, "project", name=name)
    seq = _sub(project, "sequence", format="r1", duration=_t(tl.frames, fps), tcStart="0s",
               tcFormat="NDF", audioLayout="stereo", audioRate="48k")  # fmt: skip
    spine = _sub(seq, "spine")

    first: ET.Element | None = None
    first_start = 0
    for shot in tl.shots:
        path = media_root / shot.file
        for pos, src_in, length in shot.pieces():
            if shot.kind == "video":
                aid = asset(path, duration=_t(shot.src_frames or length, fps), hasVideo="1",
                            hasAudio="0", videoSources="1", format="r1")  # fmt: skip
                el = _sub(spine, "asset-clip", ref=aid, name=path.name, offset=_t(pos, fps),
                          start=_t(src_in, fps), duration=_t(length, fps), format="r1",
                          tcFormat="NDF")  # fmt: skip
            else:
                # формат картинки — формат шкалы: Resolve всё равно читает размер из файла
                aid = asset(path, duration="0s", hasVideo="1", videoSources="1", format="r1")
                el = _sub(spine, "asset-clip", ref=aid, name=path.name, offset=_t(pos, fps),
                          start="0s", duration=_t(length, fps))  # fmt: skip
            _sub(el, "adjust-conform", type="fill")
            if shot.kind == "image" and ken_burns > 0:
                a, b = "1 1", f"{1 + ken_burns:g} {1 + ken_burns:g}"
                if not shot.zoom_in:
                    a, b = b, a
                tr = _sub(el, "adjust-transform", position="0 0", scale=a)
                anim = _sub(_sub(tr, "param", name="scale"), "keyframeAnimation")
                _sub(anim, "keyframe", time="0s", value=a)
                _sub(anim, "keyframe", time=_t(length, fps), value=b)
            if first is None:
                first, first_start = el, (src_in if shot.kind == "video" else 0)

    # озвучка и музыка — присоединённые клипы к первому кадру, отсчёт от его начала
    assert first is not None
    for lane, ref, role in ((-1, voice, "dialogue"), (-2, music, "music")):
        if ref is None:
            continue
        aid = asset(ref.path, duration=_t(ref.frames, fps), hasAudio="1", audioSources="1",
                    audioChannels=str(ref.channels), audioRate="48000")  # fmt: skip
        _sub(first, "asset-clip", ref=aid, lane=str(lane), name=ref.path.name,
             offset=_t(first_start, fps), start="0s", duration=_t(ref.frames, fps),
             audioRole=role)  # fmt: skip

    for span in tl.chapters:
        f = tl.frame(span.start)
        target = next((e for e in spine if _end(e, fps) > f), None)
        if target is None:
            continue
        local = f - _frames(target.get("offset"), fps) + _frames(target.get("start"), fps)
        mk = ET.Element("marker", start=_t(local, fps), duration=f"1/{fps}s",
                        value=f"{span.index}. {span.title}")  # fmt: skip
        # маркеры идут после adjust-* и присоединённых клипов
        target.append(mk)

    _write(root, out, "fcpxml")


def _end(el: ET.Element, fps: int) -> int:
    return _frames(el.get("offset"), fps) + _frames(el.get("duration"), fps)


def _frames(value: str | None, fps: int) -> int:
    if not value or value == "0s":
        return 0
    num, _, den = value.removesuffix("s").partition("/")
    return round(int(num) * fps / int(den or 1))
