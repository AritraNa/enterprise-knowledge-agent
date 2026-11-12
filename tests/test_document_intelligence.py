import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.ingestion.document_importer import KnowledgeDocumentImporter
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
