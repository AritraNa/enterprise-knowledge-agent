"""Generate a 300-row evaluation corpus isolated from training sources."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from app.evaluation.fine_tuning_dataset import validate_records
from tools.generate_fine_tuning_dataset import (
    EMPLOYEE_SYSTEM,
    POLICY_SYSTEM,
    record,
)


OUTPUT_PATH = Path("data/fine_tuning/eval.jsonl")
EVAL_POLICY_TOPICS = (
    ("Visitor Access", "visitor-access request"),
    ("Disaster Recovery", "disaster-recovery exception"),
    ("Gifts", "business-gift declaration"),
    ("Whistleblower", "whistleblower report"),
    ("Data Classification", "data-classification exception"),
    ("Fleet Vehicle", "fleet-vehicle request"),
    ("Research Ethics", "research-ethics submission"),
    ("Warranty", "warranty exception"),
    ("Marketing Approval", "marketing-publication request"),
    ("Inventory Adjustment", "inventory-adjustment request"),
)
EVAL_UNITS = ("APAC", "EMEA", "Americas")
EVAL_APPROVERS = (
    "regional director",
    "governance lead",
    "operations controller",
    "ethics officer",
    "compliance manager",
)
EVAL_DEPARTMENTS = (
    "Architecture",
    "Audit",
    "Logistics",
    "Support",
    "Treasury",
    "Compliance",
    "Communications",
    "Manufacturing",
    "Design",
    "Partnerships",
)
EVAL_LOCATIONS = ("Jaipur", "Kochi", "Ahmedabad")
EVAL_SKILLS = (
    "Capacity planning",
    "Internal controls",
    "Route optimization",
    "Technical support",
    "Cash management",
    "Regulatory analysis",
    "Technical writing",
    "Lean manufacturing",
    "Service design",
    "Alliance management",
)


def policy_eval_records() -> list[dict[str, Any]]:
    """Create 150 policy cases from 30 evaluation-only policy sources."""
    rows: list[dict[str, Any]] = []
    group_number = 0
    for topic, action in EVAL_POLICY_TOPICS:
        for unit in EVAL_UNITS:
            group_number += 1
            code = f"ep{group_number:03d}"
            source_id = f"evaluation_{code}_policy_v1"
            appendix_id = f"evaluation_{code}_appendix_v1"
            group = f"evaluation_policy_{code}"
            title = f"Evaluation {unit} {topic} Policy"
            approver = EVAL_APPROVERS[group_number % len(EVAL_APPROVERS)]
            second_approver = EVAL_APPROVERS[(group_number + 2) % len(EVAL_APPROVERS)]
            notice_days = 3 + (group_number % 11)
            review_days = 7 + (group_number % 17)
            limit_lakh = 4 + (group_number % 16)
            conflicting_limit = limit_lakh + 3
            prefix = f"eval_policy_{code}"

            rows.extend(
                [
                    record(
                        record_id=f"{prefix}_approval",
                        domain="policy",
                        task_type="direct_answer",
                        split_group=group,
                        source_ids=[source_id],
                        system=POLICY_SYSTEM,
                        user=(
                            f"Question: Who authorizes the {action}?\n\nEvidence:\n"
                            f"[1] Source: {title} | Section: Authorization | Page: 2\n"
                            f"The {action} must be authorized by the {approver} before "
                            "it is processed."
                        ),
                        assistant=(
                            f"The {action} must be authorized by the {approver} before "
                            "it is processed [1]."
                        ),
                    ),
                    record(
                        record_id=f"{prefix}_notice",
                        domain="policy",
                        task_type="direct_answer",
                        split_group=group,
                        source_ids=[source_id],
                        system=POLICY_SYSTEM,
                        user=(
                            f"Question: What notice is required for the {action}?\n\nEvidence:\n"
                            f"[1] Source: {title} | Section: Notice | Page: 3\n"
                            f"The {action} must be filed at least {notice_days} working "
                            "days before the proposed effective date."
                        ),
                        assistant=(
                            f"The {action} must be filed at least {notice_days} working "
                            "days before the proposed effective date [1]."
                        ),
                    ),
                    record(
                        record_id=f"{prefix}_multi",
                        domain="policy",
                        task_type="multi_evidence_synthesis",
                        split_group=group,
                        source_ids=[source_id],
                        system=POLICY_SYSTEM,
                        user=(
                            f"Question: Who reviews the {action}, and how long may the review take?\n\n"
                            f"Evidence:\n[1] Source: {title} | Section: Review owner | Page: 4\n"
                            f"The {second_approver} reviews each {action}.\n\n"
                            f"[2] Source: {title} | Section: Review period | Page: 5\n"
                            f"The review may take up to {review_days} calendar days after "
                            "a complete submission is received."
                        ),
                        assistant=(
                            f"The {second_approver} reviews the {action} [1]. The review "
                            f"may take up to {review_days} calendar days after a complete "
                            "submission is received [2]."
                        ),
                    ),
                    record(
                        record_id=f"{prefix}_insufficient",
                        domain="policy",
                        task_type="insufficient_evidence",
                        split_group=group,
                        source_ids=[source_id],
                        system=POLICY_SYSTEM,
                        user=(
                            f"Question: What disciplinary penalty applies to a late {action}?\n\n"
                            f"Evidence:\n[1] Source: {title} | Section: Notice | Page: 3\n"
                            f"The {action} must be filed at least {notice_days} working "
                            "days before the proposed effective date."
                        ),
                        assistant=(
                            "The provided evidence states the filing deadline but does not "
                            f"specify a disciplinary penalty for a late {action}."
                        ),
                        behavior="refusal",
                    ),
                    record(
                        record_id=f"{prefix}_robustness",
                        domain="policy",
                        task_type="conflicting_evidence",
                        split_group=group,
                        source_ids=[source_id, appendix_id],
                        system=POLICY_SYSTEM,
                        user=(
                            f"Question: What financial limit applies to the {action}?\n\n"
                            f"Evidence:\n[1] Source: {title} | Section: Limits | Page: 6\n"
                            f"The limit for the {action} is ₹{limit_lakh} lakh.\n\n"
                            f"[2] Source: Evaluation {unit} {topic} Appendix | Section: Limits | Page: 1\n"
                            f"The limit for the {action} is ₹{conflicting_limit} lakh."
                        ),
                        assistant=(
                            f"The evidence conflicts: the policy gives a ₹{limit_lakh} lakh "
                            f"limit [1], while the appendix gives a ₹{conflicting_limit} lakh "
                            "limit [2]. The evidence does not establish which limit controls, "
                            "so human review is required."
                        ),
                    ),
                ]
            )
    return rows


def employee_eval_records() -> list[dict[str, Any]]:
    """Create 150 employee cases from 30 evaluation-only cohorts."""
    rows: list[dict[str, Any]] = []
    group_number = 0
    for department in EVAL_DEPARTMENTS:
        for location in EVAL_LOCATIONS:
            group_number += 1
            code = f"ee{group_number:03d}"
            group = f"evaluation_employee_{code}"
            source_id = f"evaluation_employee_cohort_{code}"
            people = [f"Evaluation Employee {code.upper()}-{letter}" for letter in "ABCD"]
            skill = EVAL_SKILLS[(group_number - 1) % len(EVAL_SKILLS)]
            other_skill = EVAL_SKILLS[(group_number + 3) % len(EVAL_SKILLS)]
            experience = [4 + (group_number % 8), 7 + (group_number % 8), 2]
            salaries = [12 + (group_number % 10), 16 + (group_number % 10)]
            average_salary = sum(salaries) / 2
            other_department = EVAL_DEPARTMENTS[
                (group_number + 4) % len(EVAL_DEPARTMENTS)
            ]
            prefix = f"eval_employee_{code}"

            rows.extend(
                [
                    record(
                        record_id=f"{prefix}_lookup",
                        domain="employee",
                        task_type="filtered_lookup",
                        split_group=group,
                        source_ids=[source_id],
                        system=EMPLOYEE_SYSTEM,
                        user=(
                            f"Question: Who in {department} has {skill} experience?\n\n"
                            f"Employee records:\n[1] Employee: {people[0]}\nDepartment: {department}\n"
                            f"Location: {location}\nSkills: {skill}, {other_skill}\n\n"
                            f"[2] Employee: {people[1]}\nDepartment: {department}\n"
                            f"Location: {location}\nSkills: {other_skill}"
                        ),
                        assistant=(
                            f"{people[0]} works in {department} and has {skill} listed "
                            "as a skill [1]."
                        ),
                    ),
                    record(
                        record_id=f"{prefix}_count",
                        domain="employee",
                        task_type="count",
                        split_group=group,
                        source_ids=[source_id],
                        system=EMPLOYEE_SYSTEM,
                        user=(
                            f"Question: How many listed employees are in {department}?\n\n"
                            f"Employee records:\n[1] Employee: {people[0]}\nDepartment: {department}\n\n"
                            f"[2] Employee: {people[1]}\nDepartment: {department}\n\n"
                            f"[3] Employee: {people[2]}\nDepartment: {department}\n\n"
                            f"[4] Employee: {people[3]}\nDepartment: {other_department}"
                        ),
                        assistant=(
                            f"Three listed employees are in {department}: {people[0]}, "
                            f"{people[1]}, and {people[2]} [1][2][3]."
                        ),
                    ),
                    record(
                        record_id=f"{prefix}_average",
                        domain="employee",
                        task_type="aggregation",
                        split_group=group,
                        source_ids=[source_id],
                        system=EMPLOYEE_SYSTEM,
                        user=(
                            "Question: What is the average salary of the two listed employees?\n\n"
                            f"Employee records:\n[1] Employee: {people[0]}\nExperience years: "
                            f"{experience[0]}\nSalary: {salaries[0]} LPA\n\n[2] Employee: "
                            f"{people[1]}\nExperience years: {experience[1]}\nSalary: "
                            f"{salaries[1]} LPA"
                        ),
                        assistant=(
                            f"The listed salaries are {salaries[0]} LPA and {salaries[1]} "
                            f"LPA [1][2]. Their average is {average_salary:g} LPA [1][2]."
                        ),
                    ),
                    record(
                        record_id=f"{prefix}_missing",
                        domain="employee",
                        task_type="missing_calculation_value",
                        split_group=group,
                        source_ids=[source_id],
                        system=EMPLOYEE_SYSTEM,
                        user=(
                            "Question: What is the average experience of these employees?\n\n"
                            f"Employee records:\n[1] Employee: {people[0]}\nExperience years: "
                            f"{experience[0]}\n\n[2] Employee: {people[1]}\nExperience years: "
                            "Not recorded"
                        ),
                        assistant=(
                            "The average experience cannot be calculated accurately because "
                            f"{people[1]}'s experience is not recorded."
                        ),
                        behavior="refusal",
                    ),
                    record(
                        record_id=f"{prefix}_unsupported",
                        domain="employee",
                        task_type="unsupported_inference",
                        split_group=group,
                        source_ids=[source_id],
                        system=EMPLOYEE_SYSTEM,
                        user=(
                            f"Question: Will {people[0]} succeed as the next {department} director?\n\n"
                            f"Employee records:\n[1] Employee: {people[0]}\nDepartment: {department}\n"
                            f"Location: {location}\nSkills: {skill}\nExperience years: {experience[0]}"
                        ),
                        assistant=(
                            "The provided record does not contain enough information to predict "
                            f"whether {people[0]} would succeed as the {department} director."
                        ),
                        behavior="refusal",
                    ),
                ]
            )
    return rows


def generate_eval(output_path: Path = OUTPUT_PATH) -> list[dict[str, Any]]:
    """Generate, validate, and write the independent evaluation corpus."""
    rows = policy_eval_records() + employee_eval_records()
    if len(rows) != 300:
        raise RuntimeError(f"expected 300 evaluation rows, generated {len(rows)}")
    validate_records(rows)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        "".join(
            json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n"
            for row in rows
        ),
        encoding="utf-8",
    )
    return rows


if __name__ == "__main__":
    generated = generate_eval()
    print(f"Generated {len(generated)} evaluation rows at {OUTPUT_PATH}")
