"""Validate and compile grounded-RAG fine-tuning conversations.

The canonical JSONL format keeps review metadata next to each chat example. The
compiler groups records by ``split_group`` so examples derived from the same
source cannot leak between training and evaluation splits.

Usage:
    uv run python -m app.evaluation.fine_tuning_dataset
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any


DATASET_PATH = Path("data/fine_tuning/grounded_rag.jsonl")
OUTPUT_DIRECTORY = Path("data/fine_tuning/compiled")
ALLOWED_DOMAINS = {"policy", "employee"}
ALLOWED_BEHAVIORS = {"answer", "refusal"}
ALLOWED_CLASSIFICATIONS = {"synthetic", "deidentified", "internal_approved"}
CITATION_PATTERN = re.compile(r"\[(\d+)]")
EVIDENCE_PATTERN = re.compile(r"(?m)^\[(\d+)](?:\s|$)")


class DatasetValidationError(ValueError):
    """Raised when one or more canonical dataset records are invalid."""


def load_records(dataset_path: Path = DATASET_PATH) -> list[dict[str, Any]]:
    """Load newline-delimited JSON records and report malformed line numbers."""
    records: list[dict[str, Any]] = []
    for line_number, line in enumerate(
        dataset_path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as error:
            raise DatasetValidationError(
                f"line {line_number}: invalid JSON: {error.msg}"
            ) from error
        if not isinstance(record, dict):
            raise DatasetValidationError(
                f"line {line_number}: each record must be a JSON object"
            )
        records.append(record)
    if not records:
        raise DatasetValidationError("dataset contains no records")
    return records


def validate_records(records: list[dict[str, Any]]) -> None:
    """Validate schema, citation integrity, and source-group isolation."""
    errors: list[str] = []
    seen_ids: set[str] = set()
    source_groups: dict[str, str] = {}

    for index, record in enumerate(records, start=1):
        record_id = record.get("id")
        label = str(record_id or f"record {index}")
        if not isinstance(record_id, str) or not record_id.strip():
            errors.append(f"record {index}: id must be a non-empty string")
        elif record_id in seen_ids:
            errors.append(f"{label}: duplicate id")
        else:
            seen_ids.add(record_id)

        conversation_fields = ("system", "user", "assistant")
        if any(
            not isinstance(record.get(field), str) or not record[field].strip()
            for field in conversation_fields
        ):
            errors.append(
                f"{label}: system, user, and assistant must be non-empty strings"
            )
            continue

        metadata = record.get("metadata")
        if not isinstance(metadata, dict):
            errors.append(f"{label}: metadata must be an object")
            continue
        domain = metadata.get("domain")
        if domain not in ALLOWED_DOMAINS:
            errors.append(f"{label}: unsupported domain {domain!r}")
        behavior = metadata.get("expected_behavior")
        if behavior not in ALLOWED_BEHAVIORS:
            errors.append(f"{label}: unsupported expected_behavior {behavior!r}")
        classification = metadata.get("data_classification")
        if classification not in ALLOWED_CLASSIFICATIONS:
            errors.append(f"{label}: unsupported data_classification {classification!r}")
        task_type = metadata.get("task_type")
        if not isinstance(task_type, str) or not task_type.strip():
            errors.append(f"{label}: task_type must be a non-empty string")
        split_group = metadata.get("split_group")
        if not isinstance(split_group, str) or not split_group.strip():
            errors.append(f"{label}: split_group must be a non-empty string")

        source_ids = metadata.get("source_document_ids")
        if (
            not isinstance(source_ids, list)
            or not source_ids
            or any(not isinstance(value, str) or not value.strip() for value in source_ids)
        ):
            errors.append(
                f"{label}: source_document_ids must contain non-empty strings"
            )
        elif isinstance(split_group, str) and split_group.strip():
            for source_id in source_ids:
                existing_group = source_groups.setdefault(source_id, split_group)
                if existing_group != split_group:
                    errors.append(
                        f"{label}: source {source_id!r} is assigned to both "
                        f"{existing_group!r} and {split_group!r}"
                    )

        user_content = record["user"]
        assistant_content = record["assistant"]
        evidence_ids = {int(value) for value in EVIDENCE_PATTERN.findall(user_content)}
        cited_ids = {int(value) for value in CITATION_PATTERN.findall(assistant_content)}
        unknown_citations = cited_ids - evidence_ids
        if unknown_citations:
            errors.append(
                f"{label}: assistant cites missing evidence ids "
                f"{sorted(unknown_citations)}"
            )
        if behavior == "answer" and not cited_ids:
            errors.append(f"{label}: answer examples must contain a citation")

    split_groups = {
        record.get("metadata", {}).get("split_group")
        for record in records
        if isinstance(record.get("metadata"), dict)
    }
    split_groups.discard(None)
    if len(split_groups) < 3:
        errors.append("dataset needs at least three split_group values")

    if errors:
        raise DatasetValidationError("\n".join(f"- {error}" for error in errors))


def assign_splits(
    records: list[dict[str, Any]], seed: str = "enterprise-knowledge-agent-v1"
) -> dict[str, list[dict[str, Any]]]:
    """Assign whole source groups to deterministic 80/10/10-style splits."""
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        groups[record["metadata"]["split_group"]].append(record)

    ordered_groups = sorted(
        groups,
        key=lambda group: hashlib.sha256(f"{seed}:{group}".encode()).hexdigest(),
    )
    group_count = len(ordered_groups)
    holdout_count = max(1, round(group_count * 0.1))
    if group_count - (2 * holdout_count) < 1:
        raise DatasetValidationError("dataset needs enough split groups for three splits")

    test_groups = set(ordered_groups[:holdout_count])
    validation_groups = set(ordered_groups[holdout_count : 2 * holdout_count])
    splits: dict[str, list[dict[str, Any]]] = {
        "train": [],
        "validation": [],
        "test": [],
    }
    for group in ordered_groups:
        split = (
            "test"
            if group in test_groups
            else "validation"
            if group in validation_groups
            else "train"
        )
        splits[split].extend(sorted(groups[group], key=lambda item: item["id"]))
    return splits


def compile_dataset(
    dataset_path: Path = DATASET_PATH,
    output_directory: Path = OUTPUT_DIRECTORY,
    seed: str = "enterprise-knowledge-agent-v1",
) -> dict[str, int]:
    """Validate the canonical dataset and write deterministic JSONL splits."""
    records = load_records(dataset_path)
    validate_records(records)
    splits = assign_splits(records, seed)
    output_directory.mkdir(parents=True, exist_ok=True)

    counts: dict[str, int] = {}
    for split, split_records in splits.items():
        output_path = output_directory / f"{split}.jsonl"
        content = "".join(
            json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
            for record in split_records
        )
        output_path.write_text(content, encoding="utf-8")
        counts[split] = len(split_records)
    return counts


def main() -> int:
    """Run the command-line validator/compiler."""
    parser = argparse.ArgumentParser(
        description="Validate and compile grounded-RAG fine-tuning data."
    )
    parser.add_argument("--dataset", type=Path, default=DATASET_PATH)
    parser.add_argument("--output-directory", type=Path, default=OUTPUT_DIRECTORY)
    parser.add_argument("--seed", default="enterprise-knowledge-agent-v1")
    parser.add_argument("--validate-only", action="store_true")
    args = parser.parse_args()

    try:
        records = load_records(args.dataset)
        validate_records(records)
        if args.validate_only:
            print(f"Validated {len(records)} fine-tuning examples")
            return 0
        counts = compile_dataset(args.dataset, args.output_directory, args.seed)
    except (OSError, DatasetValidationError) as error:
        print(f"Dataset validation failed:\n{error}")
        return 1

    print(
        "Compiled fine-tuning dataset: "
        + ", ".join(f"{split}={count}" for split, count in counts.items())
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
