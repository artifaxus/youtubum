"""Загрузка целой папки промптов одной командой: `youtubum prompts import <папка>`.

Папка описывается файлом `prompts.toml`:

    [[chapter]]
    id = "chapter-main"
    file = "chapter-main.md"
    title = "Одна часть сценария"

    [[plan]]
    id = "plan-20"
    file = "plan-20.md"
    chapter = "chapter-main"
    minutes = 20
    title = "20 минут"

Без `prompts.toml` файлы разбираются по именам: `chapter-*.md|txt|docx` — промпты главы,
`plan-*.…` — промпты плана; минуты берутся из числа в имени (`plan-45` → 45), а планы
связываются с промптом главы, если он один.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass
from pathlib import Path

from youtubum.core.importers import read_prompt_file
from youtubum.core.prompts import PromptError, PromptRegistry

MANIFEST = "prompts.toml"
PROMPT_EXTS = (".md", ".txt", ".docx")


@dataclass
class BundleEntry:
    kind: str  # "chapter" | "plan"
    id: str
    file: Path
    title: str
    chapter: str | None = None
    minutes: int | None = None


def _from_manifest(folder: Path) -> list[BundleEntry]:
    try:
        data = tomllib.loads((folder / MANIFEST).read_text(encoding="utf-8-sig"))
    except tomllib.TOMLDecodeError as exc:
        raise PromptError(f"{MANIFEST}: ошибка в файле — {exc}") from exc
    entries: list[BundleEntry] = []
    for kind in ("chapter", "plan"):
        for item in data.get(kind, []):
            try:
                pid, file = str(item["id"]), str(item["file"])
            except KeyError as exc:
                raise PromptError(f"{MANIFEST}: у [[{kind}]] нет поля {exc}") from None
            minutes = item.get("minutes")
            entries.append(
                BundleEntry(
                    kind=kind,
                    id=pid,
                    file=folder / file,
                    title=str(item.get("title") or pid),
                    chapter=item.get("chapter"),
                    minutes=int(minutes) if minutes is not None else None,
                )
            )
    return entries


def _from_names(folder: Path) -> list[BundleEntry]:
    files = sorted(p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in PROMPT_EXTS)
    chapters = [p for p in files if p.stem.lower().startswith("chapter")]
    plans = [p for p in files if p.stem.lower().startswith("plan")]
    entries = [BundleEntry("chapter", p.stem.lower(), p, p.stem) for p in chapters]
    if plans and len(chapters) != 1:
        raise PromptError(
            f"Не понять, с каким промптом главы связать планы (их {len(chapters)}): "
            f"опишите связи в {MANIFEST}"
        )
    for p in plans:
        m = re.search(r"\d+", p.stem)
        entries.append(
            BundleEntry(
                "plan",
                p.stem.lower(),
                p,
                p.stem,
                chapter=chapters[0].stem.lower(),
                minutes=int(m[0]) if m else None,
            )
        )
    return entries


def read_bundle(folder: Path) -> list[BundleEntry]:
    folder = folder.expanduser()
    if not folder.is_dir():
        raise PromptError(f"Папка {folder} не найдена")
    entries = _from_manifest(folder) if (folder / MANIFEST).is_file() else _from_names(folder)
    if not entries:
        raise PromptError(
            f"В {folder} нет промптов: ожидаются {MANIFEST} или файлы chapter-*.md / plan-*.md"
        )
    for e in entries:
        if not e.file.is_file():
            raise PromptError(f"Файл {e.file.name} из {MANIFEST} не найден")
        if e.kind == "plan" and not e.chapter:
            raise PromptError(f"{e.id}: не указан связанный промпт главы (chapter = …)")
    return entries


def import_bundle(registry: PromptRegistry, folder: Path) -> list[str]:
    """Добавить или обновить все промпты папки. Возвращает строки отчёта."""
    report: list[str] = []
    for e in read_bundle(folder):
        text = read_prompt_file(e.file)
        if e.kind == "chapter":
            registry.add_chapter(e.id, e.title, text, replace=True)
            report.append(f"глава {e.id}: {e.title}")
        else:
            assert e.chapter
            registry.add_plan(e.id, e.title, text, e.chapter, e.minutes, replace=True)
            minutes = f", {e.minutes} мин" if e.minutes else ""
            report.append(f"план {e.id}{minutes} → {e.chapter}: {e.title}")
    return report
