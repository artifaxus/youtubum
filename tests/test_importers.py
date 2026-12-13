from docx import Document

from youtubum.core.importers import read_prompt_file


def test_docx(tmp_path):
    doc = Document()
    doc.add_paragraph("Заголовок")
    doc.add_paragraph("")
    doc.add_paragraph("Пункт", style="List Bullet")
    path = tmp_path / "p.docx"
    doc.save(str(path))
    assert read_prompt_file(path) == "Заголовок\n\n- Пункт\n"


def test_docx_list_grouping(tmp_path):
    doc = Document()
    doc.add_paragraph("Требования")
    doc.add_paragraph("один", style="List Bullet")
    doc.add_paragraph("два", style="List Bullet")
    doc.add_paragraph("Итог")
    path = tmp_path / "p.docx"
    doc.save(str(path))
    assert read_prompt_file(path) == "Требования\n\n- один\n- два\n\nИтог\n"
