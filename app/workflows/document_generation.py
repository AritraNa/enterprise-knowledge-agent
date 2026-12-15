"""Workflow for filling editable Word templates."""

import json
import re
from pathlib import Path
from uuid import uuid4

from docx import Document
from docx.text.paragraph import Paragraph

from app.workflows.draft_store import DraftStore


PLACEHOLDER = re.compile(r"\{\{\s*([A-Za-z][A-Za-z0-9_]*)\s*\}\}")


def _table_paragraphs(table):
    for row in table.rows:
        for cell in row.cells:
            yield from cell.paragraphs
            for nested in cell.tables:
                yield from _table_paragraphs(nested)


def _paragraphs(document: Document):
    for paragraph in document.paragraphs:
        yield paragraph
    for table in document.tables:
        yield from _table_paragraphs(table)
    for section in document.sections:
        yield from section.header.paragraphs
        yield from section.footer.paragraphs
        for table in section.header.tables:
            yield from _table_paragraphs(table)
        for table in section.footer.tables:
            yield from _table_paragraphs(table)


def template_fields(path: Path) -> list[str]:
    document = Document(path)
    return sorted({match.group(1) for paragraph in _paragraphs(document)
                   for match in PLACEHOLDER.finditer(paragraph.text)})


def _replace_in_paragraph(paragraph: Paragraph, values: dict[str, str]) -> None:
    """Replace even placeholders split over runs, preserving surrounding styles."""
    runs = paragraph.runs
    if not runs:
        return
    text = "".join(run.text for run in runs)
    offsets = []
    for run_index, run in enumerate(runs):
        offsets.extend((run_index, char_index) for char_index in range(len(run.text)))
    for match in reversed(list(PLACEHOLDER.finditer(text))):
        start_run, start_char = offsets[match.start()]
        end_run, end_char = offsets[match.end() - 1]
        prefix = runs[start_run].text[:start_char]
        suffix = runs[end_run].text[end_char + 1:]
        runs[start_run].text = prefix + values[match.group(1)] + suffix
        for index in range(start_run + 1, end_run + 1):
            runs[index].text = ""


class DocumentGenerationWorkflow:
    def __init__(self, store: DraftStore, output_dir: Path) -> None:
        self.store = store
        self.output_dir = output_dir

    def generate(self, template_id: str, fields: dict[str, str]) -> dict:
        template = self.store.template(template_id)
        if template is None:
            raise KeyError("Template not found")
        required = set(template["fields"])
        missing = sorted(key for key in required if not fields.get(key, "").strip())
        unknown = sorted(set(fields) - required)
        if missing or unknown:
            raise ValueError(f"Missing fields: {missing}; unknown fields: {unknown}")
        source = Path(template["stored_path"])
        if not source.is_file():
            raise FileNotFoundError("Template file is missing")
        document = Document(source)
        for paragraph in _paragraphs(document):
            _replace_in_paragraph(paragraph, fields)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        draft_id = uuid4().hex
        path = self.output_dir / f"{draft_id}.docx"
        document.save(path)
        try:
            body = "\n".join(p.text for p in _paragraphs(document) if p.text.strip())
            return self.store.add_draft(
                kind="document", template_id=template_id,
                query_text=json.dumps(fields, ensure_ascii=False, sort_keys=True),
                body=body, citations=[], needs_review=True,
                stored_path=path, draft_id=draft_id,
            )
        except Exception:
            path.unlink(missing_ok=True)
            raise
