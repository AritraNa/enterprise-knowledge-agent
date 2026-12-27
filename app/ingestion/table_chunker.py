"""Split prose normally while preserving table headers and complete rows."""

import re

from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter


_COLUMN_GAP = re.compile(r"\s{2,}")


def _columns(line: str) -> tuple[str, int] | None:
    if "|" in line:
        cells = line.split("|")
        kind = "pipe"
    elif "\t" in line:
        cells = line.split("\t")
        kind = "tab"
    elif _COLUMN_GAP.search(line):
        cells = _COLUMN_GAP.split(line.strip())
        kind = "space"
    else:
        return None
    if len(cells) < 2 or not any(cell.strip() for cell in cells):
        return None
    return kind, len(cells)


def _table_parts(content: str) -> list[tuple[bool, str, int]]:
    """Return prose and contiguous table blocks with source offsets."""
    lines = content.splitlines(keepends=True)
    offsets: list[int] = []
    offset = 0
    for line in lines:
        offsets.append(offset)
        offset += len(line)

    parts: list[tuple[bool, str, int]] = []
    prose_start = 0
    index = 0
    while index < len(lines):
        signature = _columns(lines[index].rstrip("\r\n"))
        end = index + 1
        if signature:
            while end < len(lines) and (
                (next_signature := _columns(lines[end].rstrip("\r\n"))) is not None
                and next_signature[0] == signature[0]
            ):
                end += 1
        if not signature or end - index < 2:
            index += 1
            continue

        table_start = index
        if index > prose_start:
            preceding = lines[index - 1].strip()
            if preceding and len(preceding) <= 120 and not preceding.endswith((".", ";", ",")):
                table_start = index - 1
        if table_start > prose_start:
            parts.append((False, "".join(lines[prose_start:table_start]), offsets[prose_start]))
        parts.append((True, "".join(lines[table_start:end]), offsets[table_start]))
        prose_start = end
        index = end
    if prose_start < len(lines):
        parts.append((False, "".join(lines[prose_start:]), offsets[prose_start]))
    return parts


def _split_table(
    section: Document, content: str, start: int, max_chars: int, explicit: bool
) -> list[Document]:
    lines = content.strip().splitlines()
    if not lines:
        return []
    heading = section.metadata.get("section", "")
    if not explicit and _columns(lines[0]) is None:
        heading = lines.pop(0).strip()
    elif not heading or heading == "Document":
        heading = ""
    header = lines.pop(0) if lines else ""
    if not header:
        return []

    prefix = f"{heading}\n{header}" if heading and heading != header else header
    chunks: list[Document] = []
    current = prefix
    current_start = start
    row_offset = content.find(header) + len(header)
    for row in lines:
        if not row.strip():
            row_offset += len(row) + 1
            continue
        row_start = content.find(row, row_offset)
        row_offset = row_start + len(row) if row_start >= 0 else row_offset
        if current != prefix and len(current) + 1 + len(row) > max_chars:
            chunks.append(Document(page_content=current, metadata={
                **section.metadata, "start_index": current_start,
            }))
            current = prefix
            current_start = start + max(row_start, 0)
        current = f"{current}\n{row}"
    chunks.append(Document(page_content=current, metadata={
        **section.metadata, "start_index": current_start,
    }))
    return chunks


def split_sections(
    sections: list[Document],
    splitter: RecursiveCharacterTextSplitter,
    chunk_size: int,
) -> list[Document]:
    """Keep short tables intact and split long ones only between rows."""
    max_table_chars = max(chunk_size * 2, 1_200)
    chunks: list[Document] = []
    for section in sections:
        if not section.page_content.strip():
            continue
        if section.metadata.get("table"):
            chunks.extend(_split_table(section, section.page_content, 0, max_table_chars, True))
            continue
        for is_table, content, offset in _table_parts(section.page_content):
            if not content.strip():
                continue
            if is_table:
                chunks.extend(_split_table(section, content, offset, max_table_chars, False))
            else:
                for chunk in splitter.split_documents([Document(
                    page_content=content, metadata=section.metadata.copy(),
                )]):
                    chunk.metadata["start_index"] = offset + chunk.metadata.get("start_index", 0)
                    chunks.append(chunk)
    return chunks
