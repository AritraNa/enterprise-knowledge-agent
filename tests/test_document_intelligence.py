import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from docx import Document as WordDocument
from langchain_core.documents import Document

from app.ingestion.document_importer import KnowledgeDocumentImporter
from app.ingestion.policy_pdf_importer import PolicyPDFImporter
from app.workflows.policy_comparison import PolicyVersionComparator


class DocumentIntelligenceTests(unittest.TestCase):
    def test_text_document_preserves_source_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "policy.txt"
            path.write_text("Travel approval is required above INR 10,000.")

            chunks = KnowledgeDocumentImporter().load(path)

        self.assertEqual(chunks[0].metadata["source_document"], "policy.txt")
        self.assertEqual(chunks[0].metadata["section"], "Document")
        self.assertIn("Travel approval", chunks[0].page_content)

    def test_sqlite_database_is_ingested_read_only_by_table(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "knowledge.sqlite"
            connection = sqlite3.connect(path)
            connection.execute("CREATE TABLE faq(question TEXT, answer TEXT)")
            connection.execute("INSERT INTO faq VALUES ('Leave?', 'Twenty days')")
            connection.commit()
            connection.close()

            chunks = KnowledgeDocumentImporter().load(path)

        self.assertEqual(chunks[0].metadata["section"], "Database table: faq")
        self.assertIn("Twenty days", chunks[0].page_content)

    def test_short_csv_table_keeps_header_and_rows_together(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "benefits.csv"
            path.write_text("Plan,Limit\nBasic,100\nPlus,200\n")
            chunks = KnowledgeDocumentImporter(chunk_size=20, chunk_overlap=0).load(path)

        self.assertEqual(len(chunks), 1)
        self.assertEqual(
            chunks[0].page_content,
            "CSV data\nPlan | Limit\nBasic | 100\nPlus | 200",
        )

    def test_multiline_csv_cell_stays_in_its_row(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "benefits.csv"
            path.write_text('Plan,Notes\nBasic,"First line\nSecond line"\nPlus,Standard\n')
            chunks = KnowledgeDocumentImporter(chunk_size=20, chunk_overlap=0).load(path)

        self.assertEqual(len(chunks), 1)
        self.assertIn("Basic | First line Second line\nPlus | Standard", chunks[0].page_content)

    def test_long_csv_table_splits_at_rows_and_repeats_header(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "benefits.csv"
            path.write_text(
                "Plan,Limit\n" + "".join(f"Plan {number},{'x' * 80}\n" for number in range(20))
            )
            chunks = KnowledgeDocumentImporter(chunk_size=100, chunk_overlap=0).load(path)

        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(chunk.page_content.startswith("CSV data\nPlan | Limit\n") for chunk in chunks))
        self.assertTrue(all(len(chunk.page_content) <= 1_200 for chunk in chunks))
        for number in range(20):
            self.assertEqual(sum(f"Plan {number} | " in chunk.page_content for chunk in chunks), 1)

    def test_markdown_table_stays_with_its_local_heading(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "benefits.md"
            path.write_text(
                "Coverage levels\nPlan | Limit\nBasic | 100\nPlus | 200\n\n"
                "Ask HR for exceptions."
            )
            chunks = KnowledgeDocumentImporter(chunk_size=25, chunk_overlap=0).load(path)

        table_chunks = [chunk for chunk in chunks if "Basic | 100" in chunk.page_content]
        self.assertEqual(len(table_chunks), 1)
        self.assertEqual(
            table_chunks[0].page_content,
            "Coverage levels\nPlan | Limit\nBasic | 100\nPlus | 200",
        )
        self.assertTrue(any("Ask HR" in chunk.page_content for chunk in chunks))

    def test_pdf_layout_table_keeps_heading_and_rows(self):
        page = Document(
            page_content=(
                "Maintenance schedule\n"
                "Part       Interval\n"
                "Oil        6 months\n"
                "Filter     12 months\n"
                "\nContact service for details."
            ),
            metadata={"page": 0},
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "manual.pdf"
            path.write_bytes(b"pdf")
            with patch("app.ingestion.policy_pdf_importer.PyPDFLoader") as loader:
                loader.return_value.load.return_value = [page]
                chunks = PolicyPDFImporter(chunk_size=30, chunk_overlap=0).load(path)

        table_chunks = [chunk for chunk in chunks if "Oil" in chunk.page_content]
        self.assertEqual(len(table_chunks), 1)
        self.assertEqual(
            table_chunks[0].page_content,
            "Maintenance schedule\nPart       Interval\nOil        6 months\nFilter     12 months",
        )
        self.assertEqual(table_chunks[0].metadata["page"], 1)
        self.assertTrue(any("Contact service" in chunk.page_content for chunk in chunks))

    def test_pdf_uppercase_table_rows_are_not_section_headings(self):
        page = Document(
            page_content="SERVICE SCHEDULE\nPART       INTERVAL\nOIL        SIX MONTHS\nFILTER     ONE YEAR",
            metadata={"page": 0},
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "manual.pdf"
            path.write_bytes(b"pdf")
            with patch("app.ingestion.policy_pdf_importer.PyPDFLoader") as loader:
                loader.return_value.load.return_value = [page]
                chunks = PolicyPDFImporter(chunk_size=30, chunk_overlap=0).load(path)

        self.assertEqual(len(chunks), 1)
        self.assertEqual(
            chunks[0].page_content,
            "SERVICE SCHEDULE\nPART       INTERVAL\nOIL        SIX MONTHS\nFILTER     ONE YEAR",
        )

    def test_word_table_uses_nearby_heading(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "benefits.docx"
            document = WordDocument()
            document.add_heading("Coverage Levels", level=1)
            table = document.add_table(rows=1, cols=2)
            table.rows[0].cells[0].text = "Plan"
            table.rows[0].cells[1].text = "Limit"
            for plan, limit in (("Basic", "100"), ("Plus", "200")):
                cells = table.add_row().cells
                cells[0].text = plan
                cells[1].text = limit
            document.save(path)
            chunks = KnowledgeDocumentImporter(chunk_size=20, chunk_overlap=0).load(path)

        table_chunk = next(chunk for chunk in chunks if "Basic | 100" in chunk.page_content)
        self.assertEqual(table_chunk.metadata["section"], "Coverage Levels")
        self.assertEqual(
            table_chunk.page_content,
            "Coverage Levels\nPlan | Limit\nBasic | 100\nPlus | 200",
        )

    def test_word_rights_stay_under_one_section_without_invented_page(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "privacy.docx"
            document = WordDocument()
            document.add_heading("Customer Rights", level=1)
            for title, detail in (
                ("Right to Access", "Ask for a copy of personal data."),
                ("Right to Correction", "Ask to fix inaccurate data."),
                ("Right to Delete", "Ask to delete eligible data."),
            ):
                document.add_heading(title, level=2)
                document.add_paragraph(detail)
            document.add_paragraph("Send requests to privacy@example.com.")
            document.save(path)

            chunks = KnowledgeDocumentImporter(chunk_size=200).load(path)

        self.assertEqual({chunk.metadata["section"] for chunk in chunks}, {"Customer Rights"})
        self.assertEqual({chunk.metadata["page"] for chunk in chunks}, {0})
        self.assertTrue(all(chunk.page_content.startswith("Customer Rights") for chunk in chunks))
        combined = "\n".join(chunk.page_content for chunk in chunks)
        for title in ("Right to Access", "Right to Correction", "Right to Delete"):
            self.assertIn(title, combined)
        self.assertIn("privacy@example.com", combined)

    def test_policy_comparison_reports_modified_clauses(self):
        with tempfile.TemporaryDirectory() as directory:
            older = Path(directory) / "old.txt"
            newer = Path(directory) / "new.txt"
            older.write_text("Expenses above INR 10,000 require manager approval.")
            newer.write_text("Expenses above INR 15,000 require manager approval.")

            differences = PolicyVersionComparator().compare(older, newer)

        self.assertEqual(len(differences), 1)
        self.assertEqual(differences[0]["status"], "modified")
        self.assertTrue(differences[0]["diff"])


if __name__ == "__main__":
    unittest.main()
