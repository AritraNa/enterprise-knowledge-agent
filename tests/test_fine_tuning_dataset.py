import copy
import json
import tempfile
import unittest
from pathlib import Path

from app.evaluation.fine_tuning_dataset import (
    DATASET_PATH,
    DatasetValidationError,
    assign_splits,
    compile_dataset,
    load_records,
    validate_records,
)
from tools.generate_eval_dataset import OUTPUT_PATH as EVAL_DATASET_PATH
from tools.generate_eval_dataset import generate_eval
from tools.generate_fine_tuning_dataset import generate


class FineTuningDatasetTest(unittest.TestCase):
    def setUp(self) -> None:
        self.records = load_records(DATASET_PATH)

    def test_corpus_is_valid_and_has_expected_distribution(self) -> None:
        validate_records(self.records)
        self.assertEqual(len(self.records), 3_000)
        self.assertEqual(len({record["id"] for record in self.records}), 3_000)
        self.assertEqual(
            len({record["user"] for record in self.records}),
            3_000,
        )
        self.assertTrue(all("messages" not in record for record in self.records))
        domains = [record["metadata"]["domain"] for record in self.records]
        behaviors = [
            record["metadata"]["expected_behavior"] for record in self.records
        ]
        self.assertEqual(domains.count("policy"), 1_650)
        self.assertEqual(domains.count("employee"), 1_350)
        self.assertEqual(behaviors.count("answer"), 2_265)
        self.assertEqual(behaviors.count("refusal"), 735)

    def test_checked_in_corpus_is_reproducible(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            generated_path = Path(temporary_directory) / "grounded_rag.jsonl"
            generate(generated_path)
            self.assertEqual(
                generated_path.read_bytes(),
                DATASET_PATH.read_bytes(),
            )

    def test_eval_corpus_is_valid_and_isolated_from_training(self) -> None:
        eval_records = load_records(EVAL_DATASET_PATH)
        validate_records(eval_records)
        self.assertEqual(len(eval_records), 300)
        self.assertTrue(all("messages" not in record for record in eval_records))

        eval_domains = [record["metadata"]["domain"] for record in eval_records]
        eval_behaviors = [
            record["metadata"]["expected_behavior"] for record in eval_records
        ]
        self.assertEqual(eval_domains.count("policy"), 150)
        self.assertEqual(eval_domains.count("employee"), 150)
        self.assertEqual(eval_behaviors.count("answer"), 210)
        self.assertEqual(eval_behaviors.count("refusal"), 90)

        training_ids = {record["id"] for record in self.records}
        eval_ids = {record["id"] for record in eval_records}
        training_users = {record["user"] for record in self.records}
        eval_users = {record["user"] for record in eval_records}
        training_sources = {
            source_id
            for record in self.records
            for source_id in record["metadata"]["source_document_ids"]
        }
        eval_sources = {
            source_id
            for record in eval_records
            for source_id in record["metadata"]["source_document_ids"]
        }
        self.assertTrue(training_ids.isdisjoint(eval_ids))
        self.assertTrue(training_users.isdisjoint(eval_users))
        self.assertTrue(training_sources.isdisjoint(eval_sources))

    def test_checked_in_eval_corpus_is_reproducible(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            generated_path = Path(temporary_directory) / "eval.jsonl"
            generate_eval(generated_path)
            self.assertEqual(
                generated_path.read_bytes(),
                EVAL_DATASET_PATH.read_bytes(),
            )

    def test_split_is_deterministic_and_has_no_source_leakage(self) -> None:
        first = assign_splits(self.records, seed="test-seed")
        second = assign_splits(self.records, seed="test-seed")
        self.assertEqual(first, second)
        self.assertTrue(all(first.values()))

        source_splits: dict[str, str] = {}
        for split, records in first.items():
            for record in records:
                for source_id in record["metadata"]["source_document_ids"]:
                    previous = source_splits.setdefault(source_id, split)
                    self.assertEqual(previous, split)

    def test_rejects_citation_that_is_not_in_evidence(self) -> None:
        records = copy.deepcopy(self.records)
        records[0]["assistant"] = "Unsupported answer [99]."
        with self.assertRaisesRegex(
            DatasetValidationError, "assistant cites missing evidence ids"
        ):
            validate_records(records)

    def test_rejects_source_assigned_to_multiple_groups(self) -> None:
        records = copy.deepcopy(self.records)
        records[-1]["metadata"]["source_document_ids"] = records[0]["metadata"][
            "source_document_ids"
        ]
        with self.assertRaisesRegex(
            DatasetValidationError, "is assigned to both"
        ):
            validate_records(records)

    def test_compile_writes_valid_jsonl_splits(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            output_directory = Path(temporary_directory)
            counts = compile_dataset(DATASET_PATH, output_directory, seed="test-seed")
            self.assertEqual(sum(counts.values()), len(self.records))
            for split, count in counts.items():
                output_path = output_directory / f"{split}.jsonl"
                compiled = [
                    json.loads(line)
                    for line in output_path.read_text(encoding="utf-8").splitlines()
                ]
                self.assertEqual(len(compiled), count)


if __name__ == "__main__":
    unittest.main()
