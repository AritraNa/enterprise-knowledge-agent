import csv
import os
import re
import sqlite3
from itertools import islice
from email import policy
from email.parser import BytesParser
from pathlib import Path

from bs4 import BeautifulSoup
from docx import Document as WordDocument
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph
from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter
from openpyxl import load_workbook

from app.ingestion.policy_pdf_importer import PolicyPDFImporter
from app.ingestion.table_chunker import split_sections


SUPPORTED_DOCUMENT_EXTENSIONS = {
    ".pdf",
    ".docx",
    ".txt",
    ".md",
    ".html",
    ".htm",
    ".eml",
    ".csv",
    ".xlsx",
    ".db",
    ".sqlite",
    ".sqlite3",
}


def _table_row(values: list[object] | tuple[object, ...]) -> str:
    return " | ".join(
        " ".join(str(value).split()) if value is not None else ""
        for value in values
    )


class KnowledgeDocumentImporter:
    """Convert common enterprise files into source-preserving RAG chunks."""

    def __init__(self, chunk_size: int = 1_000, chunk_overlap: int = 150) -> None:
        self.chunk_size = chunk_size
        self.chunk_overlap = chunk_overlap
        self.splitter = RecursiveCharacterTextSplitter(
            chunk_size=chunk_size,
            chunk_overlap=chunk_overlap,
            add_start_index=True,
        )

    def load(self, path: str | Path, source_name: str | None = None) -> list[Document]:
        source_path = Path(path)
        suffix = source_path.suffix.casefold()
        if suffix not in SUPPORTED_DOCUMENT_EXTENSIONS:
            raise ValueError(f"Unsupported document type: {suffix}")
        if suffix == ".pdf":
            return PolicyPDFImporter(self.chunk_size, self.chunk_overlap).load(
                source_path, source_name=source_name
            )

        display_name = source_name or source_path.name
        if suffix == ".docx":
            sections = self._word_sections(source_path, display_name)
        elif suffix in {".html", ".htm"}:
            sections = self._html_sections(source_path, display_name)
        elif suffix == ".eml":
            sections = self._email_sections(source_path, display_name)
        elif suffix == ".csv":
            sections = self._csv_sections(source_path, display_name)
        elif suffix == ".xlsx":
            sections = self._workbook_sections(source_path, display_name)
        elif suffix in {".db", ".sqlite", ".sqlite3"}:
            sections = self._sqlite_sections(source_path, display_name)
        else:
            text = source_path.read_text(encoding="utf-8", errors="replace")
            sections = [self._document(text, source_path, display_name, "Document", 1)]

        chunks = split_sections(sections, self.splitter, self.chunk_size)
        for number, chunk in enumerate(chunks, start=1):
            if suffix == ".docx" and not chunk.page_content.startswith(
                chunk.metadata["section"]
            ):
                chunk.page_content = f"{chunk.metadata['section']}\n{chunk.page_content}"
            chunk.metadata["chunk_number"] = number
        return chunks

    def _word_sections(self, path: Path, source_name: str) -> list[Document]:
        document = WordDocument(path)
        sections: list[Document] = []
        blocks: list[tuple[int, str, list[str]]] = []
        heading = "Document"
        level = 0
        lines: list[str] = []

        def flush_block() -> None:
            if lines or level:
                blocks.append((level, heading, lines.copy()))

        for paragraph in document.paragraphs:
            text = paragraph.text.strip()
            if not text:
                continue
            style = paragraph.style.name if paragraph.style else ""
            if style.startswith("Heading"):
                flush_block()
                lines = []
                heading = text
                match = re.search(r"\d+", style)
                level = int(match.group()) if match else 1
            else:
                lines.append(text)
        flush_block()

        # Short child headings often form one list (for example, individual
        # privacy rights). Keep the list with its parent so a broad question
        # can retrieve the whole answer instead of one isolated right.
        parent = ""
        section_heading = ""
        section_lines: list[str] = []
        max_group_chars = max(self.chunk_size * 3, 2_400)

        def flush_section() -> None:
            if section_lines:
                sections.append(
                    self._document(
                        "\n".join(section_lines), path, source_name,
                        section_heading, 0,
                    )
                )

        for block_level, block_heading, body in blocks:
            block_lines = ([block_heading] if block_level else []) + body
            if block_level == 1:
                flush_section()
                parent = block_heading
                section_heading = block_heading
                section_lines = block_lines
            elif block_level > 1 and parent:
                proposed_size = len("\n".join(section_lines + block_lines))
                if section_lines and proposed_size > max_group_chars:
                    flush_section()
                    section_heading = block_heading
                    section_lines = [parent] + block_lines
                else:
                    section_lines.extend(block_lines)
            else:
                flush_section()
                section_heading = block_heading
                section_lines = block_lines
        flush_section()
        table_headings: list[str] = []
        nearby_heading = ""
        for element in document.element.body.iterchildren():
            if element.tag == qn("w:p"):
                paragraph = Paragraph(element, document)
                title = paragraph.text.strip()
                style = paragraph.style.name if paragraph.style else ""
                if title and (style.startswith("Heading") or (
                    len(title) <= 120 and not title.endswith((".", ";", ","))
                )):
                    nearby_heading = title
            elif element.tag == qn("w:tbl"):
                table_headings.append(nearby_heading)

        for table_number, table in enumerate(document.tables, start=1):
            rows = [_table_row([cell.text for cell in row.cells]) for row in table.rows]
            table_section = self._document(
                "\n".join(rows), path, source_name,
                table_headings[table_number - 1] or f"Table {table_number}", 0,
            )
            table_section.metadata["table"] = True
            sections.append(table_section)
        return sections

    def _html_sections(self, path: Path, source_name: str) -> list[Document]:
        soup = BeautifulSoup(path.read_text(encoding="utf-8", errors="replace"), "html.parser")
        for tag in soup(["script", "style", "noscript", "svg"]):
            tag.decompose()
        title = soup.title.get_text(" ", strip=True) if soup.title else "Web page"
        text = soup.get_text("\n", strip=True)
        return [self._document(text, path, source_name, title, 1)]

    def _email_sections(self, path: Path, source_name: str) -> list[Document]:
        message = BytesParser(policy=policy.default).parsebytes(path.read_bytes())
        body = message.get_body(preferencelist=("plain", "html"))
        content = body.get_content() if body else ""
        if body and body.get_content_type() == "text/html":
            content = BeautifulSoup(content, "html.parser").get_text("\n", strip=True)
        headers = (
            f"From: {message.get('from', '')}\nTo: {message.get('to', '')}\n"
            f"Date: {message.get('date', '')}\nSubject: {message.get('subject', '')}"
        )
        return [
            self._document(
                f"{headers}\n\n{content}",
                path,
                source_name,
                message.get("subject") or "Email",
                1,
            )
        ]

    def _csv_sections(self, path: Path, source_name: str) -> list[Document]:
        max_rows = int(os.getenv("DOCUMENT_MAX_TABULAR_ROWS", "5000"))
        with path.open(encoding="utf-8-sig", errors="replace", newline="") as stream:
            rows = list(islice(csv.reader(stream), max_rows))
        text = "\n".join(_table_row(row) for row in rows)
        section = self._document(text, path, source_name, "CSV data", 1)
        section.metadata["table"] = True
        return [section]

    def _workbook_sections(self, path: Path, source_name: str) -> list[Document]:
        max_rows = int(os.getenv("DOCUMENT_MAX_TABULAR_ROWS", "5000"))
        workbook = load_workbook(path, read_only=True, data_only=True)
        sections: list[Document] = []
        try:
            for sheet in workbook.worksheets:
                lines = [
                    _table_row(row)
                    for row in sheet.iter_rows(values_only=True, max_row=max_rows)
                ]
                section = self._document(
                    "\n".join(lines), path, source_name, f"Worksheet: {sheet.title}", 1
                )
                section.metadata["table"] = True
                sections.append(section)
        finally:
            workbook.close()
        return sections

    def _sqlite_sections(self, path: Path, source_name: str) -> list[Document]:
        max_rows = int(os.getenv("DOCUMENT_MAX_DATABASE_ROWS", "1000"))
        connection = sqlite3.connect(f"file:{path.resolve()}?mode=ro", uri=True)
        sections: list[Document] = []
        try:
            table_rows = connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name"
            ).fetchall()
            for (table_name,) in table_rows:
                quoted = '"' + str(table_name).replace('"', '""') + '"'
                cursor = connection.execute(f"SELECT * FROM {quoted} LIMIT ?", (max_rows,))
                columns = [description[0] for description in cursor.description or []]
                lines = [_table_row(columns)]
                lines.extend(
                    _table_row(row)
                    for row in cursor.fetchall()
                )
                section = self._document(
                    "\n".join(lines), path, source_name, f"Database table: {table_name}", 1
                )
                section.metadata["table"] = True
                sections.append(section)
        finally:
            connection.close()
        return sections

    @staticmethod
    def _document(
        content: str,
        path: Path,
        source_name: str,
        section: str,
        page: int,
    ) -> Document:
        return Document(
            page_content=content.strip(),
            metadata={
                "source_document": source_name,
                "source_id": source_name,
                "source_path": str(path.resolve()),
                "page": page,
                "section": section,
            },
        )
