import argparse
import os
from pathlib import Path

from dotenv import load_dotenv
from app.security.cli import signed_in
from app.security.access import require, validate_visibility

from .retrieval.employee_vector_store import EmployeeVectorStore
from .retrieval.policy_vector_store import PolicyVectorStore
from .workflows.policy_rag import PolicyRAGWorkflow


def ingest(source_file: str, visibility: str = "personal", department_id: str | None = None) -> None:
    """Import an employee file with an explicit authenticated owner and visibility."""
    require("manage_employees")
    _ingest_authorized_file(source_file, "employees", visibility, department_id)


def _ingest_authorized_file(source_file: str, collection: str, visibility: str, department_id: str | None) -> None:
    import shutil
    from uuid import uuid4
    from app.api.server import _register_upload, _ingest_employees, _ingest_policy, _remove_upload
    validate_visibility(visibility, department_id)
    source = Path(source_file).resolve(strict=True)
    directory = Path("data/uploads") / collection
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{source.stem}--{uuid4().hex}{source.suffix}"
    shutil.copyfile(source, path)
    _register_upload(path, "employees" if collection == "employees" else "document", visibility, department_id)
    try:
        count = _ingest_employees(path) if collection == "employees" else _ingest_policy(path, source.name)
    except Exception:
        _remove_upload(path)
        raise
    print(f"Indexed {count} records from {source.name} ({visibility}).")


def search(query: str, limit: int) -> None:
    """Print employee matches from Neo4j's vector index."""
    store = EmployeeVectorStore()
    try:
        results = store.search_with_scores(query, limit)
    finally:
        store.driver.close()

    if not results:
        print("No matching employee documents found. Run ingest first.")
        return

    for position, (document, score) in enumerate(results, start=1):
        employee_id = document.metadata["employee_id"]
        print(f"\n{position}. {employee_id} (similarity: {score:.4f})")


def ingest_policy(source_file: str, visibility: str = "personal", department_id: str | None = None) -> None:
    """Index a policy source under the signed-in user's document permissions."""
    _ingest_authorized_file(source_file, "policies", visibility, department_id)


def search_policy(query: str, limit: int) -> None:
    """Print source-backed policy evidence from Neo4j's vector index."""
    store = PolicyVectorStore()
    try:
        results = store.search_with_scores(query, limit)
    finally:
        store.driver.close()

    if not results:
        print("No policy index or matching evidence found. Run ingest-policy first.")
        return

    for position, (document, score) in enumerate(results, start=1):
        metadata = document.metadata
        print(f"\nEvidence {position} (similarity: {score:.4f})")
        print(f"Source document: {metadata['source_document']}")
        print(f"Section: {metadata['section']}")
        if metadata["page"]:
            print(f"Page: {metadata['page']}")
        print("Evidence:")
        print(document.page_content)


def ask_policy(question: str, limit: int) -> None:
    """Run the LangGraph grounded-answer workflow for a policy question."""
    store = PolicyVectorStore()
    try:
        result = PolicyRAGWorkflow(vector_store=store).ask(question, limit)
    finally:
        store.driver.close()

    print(result["answer"])

    citations = result["citations"]
    if citations:
        print("\nSources:")
        for citation in citations:
            location = f"{citation['source_document']} | {citation['section']}"
            if citation["page"]:
                location += f" | page {citation['page']}"
            print(f"[{citation['citation_id']}] {location}")


def main() -> None:
    load_dotenv()

    parser = argparse.ArgumentParser(
        description="Ingest and semantically search enterprise employee data."
    )
    parser.add_argument("--email", required=True, help="Account email; password is prompted")
    commands = parser.add_subparsers(dest="command", required=True)

    ingest_command = commands.add_parser("ingest", help="Import Excel into Neo4j")
    ingest_command.add_argument(
        "--source",
        default="data/raw/employees.xlsx",
        help="Path to the employee Excel file",
    )

    search_command = commands.add_parser("search", help="Search Neo4j employee vectors")
    search_command.add_argument("query", help="Natural-language employee search query")
    search_command.add_argument(
        "--limit",
        type=int,
        default=int(os.getenv("RETRIEVAL_TOP_K", "5")),
        help="Maximum number of employees to return",
    )

    policy_ingest_command = commands.add_parser(
        "ingest-policy", help="Extract and index a policy PDF into Neo4j"
    )
    policy_ingest_command.add_argument(
        "source_file", help="Path to a policy PDF, for example data/raw/policies/hr.pdf"
    )

    policy_search_command = commands.add_parser(
        "search-policy", help="Search policy evidence in Neo4j with citations"
    )
    policy_search_command.add_argument("query", help="Natural-language policy question")
    policy_search_command.add_argument(
        "--limit",
        type=int,
        default=int(os.getenv("RETRIEVAL_TOP_K", "5")),
        help="Maximum number of evidence chunks to return",
    )

    policy_answer_command = commands.add_parser(
        "ask-policy", help="Answer a policy question with LangGraph and citations"
    )
    policy_answer_command.add_argument(
        "question", help="Natural-language policy question"
    )
    policy_answer_command.add_argument(
        "--limit",
        type=int,
        default=int(os.getenv("RETRIEVAL_TOP_K", "5")),
        help="Maximum number of evidence chunks to provide to the model",
    )

    for command in (ingest_command, policy_ingest_command):
        command.add_argument("--visibility", choices=["personal", "department", "organization"], default="personal")
        command.add_argument("--department-id")

    args = parser.parse_args()
    with signed_in(args.email):
        if args.command == "ingest":
            ingest(args.source, args.visibility, args.department_id)
        elif args.command == "search":
            search(args.query, args.limit)
        elif args.command == "ingest-policy":
            ingest_policy(args.source_file, args.visibility, args.department_id)
        elif args.command == "search-policy":
            search_policy(args.query, args.limit)
        else:
            ask_policy(args.question, args.limit)


if __name__ == "__main__":
    main()
