"""Чтение текста промпта из .docx, .md или .txt."""

from __future__ import annotations

from pathlib import Path


def read_prompt_file(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".docx":
        return _read_docx(path)
    if suffix in {".md", ".txt", ""}:
        return path.read_text(encoding="utf-8")
    raise ValueError(f"Неподдерживаемый формат {suffix}: нужен .docx, .md или .txt")


def _is_list_item(para) -> bool:
    ppr = para._p.pPr
    if ppr is not None and ppr.numPr is not None:
        return True
    style = para.style.name.lower() if para.style is not None and para.style.name else ""
    return "list" in style


def _read_docx(path: Path) -> str:
    """Абзацы разделяются пустой строкой, подряд идущие пункты списка — переводом строки."""
    from docx import Document

    blocks: list[str] = []
    prev_list = False
    for para in Document(str(path)).paragraphs:
        text = para.text.strip()
        if not text:
            prev_list = False
            continue
        is_list = _is_list_item(para)
        line = f"- {text}" if is_list else text
        if is_list and prev_list:
            blocks[-1] += "\n" + line
        else:
            blocks.append(line)
        prev_list = is_list
    return "\n\n".join(blocks) + "\n"
