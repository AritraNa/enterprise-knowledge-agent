"""Map workflow and retrieval results to API response models."""
from typing import Literal
from uuid import uuid4
from app.api.models import AskResponse, Citation, DraftResponse, EmployeeQueryRequest, FeedbackResponse, SearchResult
from app.api.resources import services

def _draft_response(draft: dict) -> DraftResponse:
    return DraftResponse(
        id=draft["id"],
        kind=draft["kind"],
        body=draft["body"],
        citations=draft["citations"],
        needs_review=draft["needs_review"],
        download_url=(
            f"/v1/documents/{draft['id']}/download"
            if draft["kind"] == "document"
            else None
        ),
    )


def _feedback_response(feedback: dict) -> FeedbackResponse:
    draft = services._draft_store.draft(feedback["draft_id"])
    return FeedbackResponse(**feedback, draft_body=draft["body"] if draft else None)


def _employee_filters(request: EmployeeQueryRequest) -> dict:
    return {
        "department": request.department,
        "location": request.location,
        "job_title": request.job_title,
        "skills": request.skills,
        "min_experience_years": request.min_experience_years,
    }


def _policy_search_result(document, score: float) -> SearchResult:
    metadata = document.metadata
    return SearchResult(
        content=document.page_content,
        score=float(score),
        source_document=metadata["source_document"],
        section=metadata["section"],
        page=metadata["page"],
        metadata=metadata,
    )


def _employee_search_result(document, score: float) -> SearchResult:
    metadata = document.metadata
    name = document.page_content.splitlines()[0].removeprefix("Employee: ")
    return SearchResult(
        content=document.page_content,
        score=float(score),
        source_document="Employee directory",
        section=f"Employee record: {name} ({metadata['employee_id']})",
        metadata=metadata,
    )


def _ask_response(
    collection: Literal["policies", "employees"], session_id: str, result: dict
) -> AskResponse:
    return AskResponse(
        collection=collection,
        session_id=session_id,
        answer=result["answer"],
        chart=result.get("chart"),
        citations=[
            Citation(
                citation_id=item["citation_id"],
                source_document=item["source_document"],
                section=item["section"],
                page=item["page"] or None,
                content=item.get("content"),
            )
            for item in result["citations"]
        ],
    )


def _chat_turn_metadata(result: dict) -> dict:
    """Persist only citation labels and chart data, never source excerpts."""
    return {
        "citations": [
            {
                "citation_id": item["citation_id"],
                "source_document": item["source_document"],
                "section": item["section"],
                "page": item["page"] or None,
            }
            for item in result.get("citations", [])
        ],
        "chart": result.get("chart"),
    }


def _resolve_session_id(session_id: str | None) -> str:
    return session_id or uuid4().hex


