import difflib
import re
from pathlib import Path
from typing import Literal, TypedDict

from app.ingestion.document_importer import KnowledgeDocumentImporter


class ClauseDifference(TypedDict):
    status: Literal["added", "removed", "modified", "unchanged"]
    old_section: str | None
    new_section: str | None
    old_text: str | None
    new_text: str | None
    similarity: float
    diff: list[str]


class PolicyVersionComparator:
    """Create a deterministic, clause-level diff between two documents."""

    def __init__(self, importer: KnowledgeDocumentImporter | None = None) -> None:
        self.importer = importer or KnowledgeDocumentImporter(
            chunk_size=1_600, chunk_overlap=0
        )

    def compare(
        self,
        older_path: Path,
        newer_path: Path,
        *,
        include_unchanged: bool = False,
    ) -> list[ClauseDifference]:
        old_clauses = self._clauses(older_path)
        new_clauses = self._clauses(newer_path)
        available = set(range(len(new_clauses)))
        differences: list[ClauseDifference] = []
        for old_section, old_text in old_clauses:
            best_index = None
            best_score = 0.0
            for index in available:
                new_section, new_text = new_clauses[index]
                score = self._similarity(old_section, old_text, new_section, new_text)
                if score > best_score:
                    best_index, best_score = index, score
            if best_index is None or best_score < 0.55:
                differences.append(
                    self._difference("removed", old_section, None, old_text, None, 0.0)
                )
                continue
            available.remove(best_index)
            new_section, new_text = new_clauses[best_index]
            status: Literal["modified", "unchanged"] = (
                "unchanged"
                if self._normalized(old_text) == self._normalized(new_text)
                else "modified"
            )
            if include_unchanged or status != "unchanged":
                differences.append(
                    self._difference(
                        status, old_section, new_section, old_text, new_text, best_score
                    )
                )
        for index in sorted(available):
            section, text = new_clauses[index]
            differences.append(
                self._difference("added", None, section, None, text, 0.0)
            )
        return differences

    def _clauses(self, path: Path) -> list[tuple[str, str]]:
        documents = self.importer.load(path, source_name=path.name)
        seen: set[str] = set()
        clauses: list[tuple[str, str]] = []
        for document in documents:
            text = document.page_content.strip()
            fingerprint = self._normalized(text)
            if fingerprint and fingerprint not in seen:
                seen.add(fingerprint)
                clauses.append(
                    (str(document.metadata.get("section", "Document")), text)
                )
        return clauses

    @classmethod
    def _similarity(
        cls, old_section: str, old_text: str, new_section: str, new_text: str
    ) -> float:
        heading = difflib.SequenceMatcher(
            None, cls._normalized(old_section), cls._normalized(new_section)
        ).ratio()
        content = difflib.SequenceMatcher(
            None, cls._normalized(old_text), cls._normalized(new_text)
        ).ratio()
        return round((heading * 0.25) + (content * 0.75), 4)

    @staticmethod
    def _normalized(value: str) -> str:
        return re.sub(r"\s+", " ", value).strip().casefold()

    @staticmethod
    def _difference(status, old_section, new_section, old_text, new_text, similarity):
        diff: list[str] = []
        if old_text is not None and new_text is not None and status == "modified":
            diff = list(
                difflib.unified_diff(
                    old_text.splitlines(),
                    new_text.splitlines(),
                    fromfile=old_section or "old",
                    tofile=new_section or "new",
                    lineterm="",
                    n=2,
                )
            )[:200]
        return {
            "status": status,
            "old_section": old_section,
            "new_section": new_section,
            "old_text": old_text,
            "new_text": new_text,
            "similarity": similarity,
            "diff": diff,
        }
