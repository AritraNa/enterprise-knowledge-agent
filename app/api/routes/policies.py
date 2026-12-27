"""Policies API routes."""
import json
import logging
from pathlib import Path
from time import perf_counter
from typing import Annotated, Literal

from fastapi import APIRouter, File, Form, HTTPException, UploadFile, status
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from app.api import mappers, uploads as upload_config
from app.api.ingestion_service import ingestion
from app.api.models import (
    AskResponse,
    DeletePolicyResponse,
    IngestResponse,
    PolicyCompareRequest,
    PolicyComparisonResponse,
    PolicyQueryRequest,
    SearchResponse,
    UploadedFile,
    WebsiteIngestRequest,
)
from app.api.resources import services
from app.api.uploads import uploads
from app.ingestion.document_importer import SUPPORTED_DOCUMENT_EXTENSIONS
from app.ingestion.web_importer import download_public_web_page
from app.security.access import (
    context,
    principal,
    require_resource,
    validate_visibility,
)

logger = logging.getLogger(__name__)
router = APIRouter()


@router.post(
    "/v1/policies/upload",
    response_model=IngestResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_policy(
    file: Annotated[
        UploadFile,
        File(
            description="PDF, Word, email, HTML, text, spreadsheet, or SQLite knowledge source"
        ),
    ],
    policy_type: Annotated[str | None, Form()] = None,
    owner_department: Annotated[str | None, Form()] = None,
    effective_date: Annotated[str | None, Form()] = None,
    version: Annotated[str | None, Form()] = None,
    visibility: Annotated[
        Literal["personal", "department", "organization"], Form()
    ] = "personal",
    department_id: Annotated[str | None, Form()] = None,
) -> IngestResponse:
    validate_visibility(visibility, department_id)
    stored_path, original_name = await uploads.save(
        file, upload_config.POLICY_UPLOAD_DIR, SUPPORTED_DOCUMENT_EXTENSIONS
    )
    uploads.register(stored_path, "document", visibility, department_id)
    try:
        records_indexed = await run_in_threadpool(
            ingestion.policy,
            stored_path,
            original_name,
            policy_type,
            owner_department,
            effective_date,
            version,
        )
    except Exception as error:
        uploads.remove(stored_path)
        logger.exception("Policy ingestion failed for %s", original_name)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Unable to ingest the knowledge document.",
        ) from error

    return IngestResponse(
        collection="policies",
        filename=original_name,
        display_name=stored_path.name,
        upload_id=uploads.upload_id(stored_path),
        stored_path=str(stored_path),
        records_indexed=records_indexed,
    )


@router.post(
    "/v1/knowledge/websites",
    response_model=IngestResponse,
    status_code=status.HTTP_201_CREATED,
)
async def ingest_website(request: WebsiteIngestRequest) -> IngestResponse:
    validate_visibility(request.visibility, request.department_id)
    stored_path: Path | None = None
    try:
        stored_path, final_url = await run_in_threadpool(
            download_public_web_page,
            request.url,
            upload_config.WEB_UPLOAD_DIR,
            max_bytes=upload_config.MAX_UPLOAD_BYTES,
        )
        uploads.register(
            stored_path, "document", request.visibility, request.department_id
        )
        records_indexed = await run_in_threadpool(
            ingestion.policy,
            stored_path,
            final_url,
            request.policy_type,
            request.owner_department,
            request.effective_date,
            request.version,
        )
    except Exception as error:
        if stored_path is not None:
            uploads.remove(stored_path)
        logger.exception("Website ingestion failed for %s", request.url)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Unable to ingest the website.",
        ) from error
    return IngestResponse(
        collection="policies",
        filename=final_url,
        display_name=stored_path.name,
        upload_id=uploads.upload_id(stored_path),
        stored_path=str(stored_path),
        records_indexed=records_indexed,
    )


@router.get("/v1/policies/uploads", response_model=list[UploadedFile])
def list_policy_uploads() -> list[UploadedFile]:
    return uploads.list(
        upload_config.POLICY_UPLOAD_DIR, SUPPORTED_DOCUMENT_EXTENSIONS
    ) + uploads.list(upload_config.WEB_UPLOAD_DIR, {".html"})


@router.post("/v1/policies/uploads/{upload_id}/reindex", response_model=IngestResponse)
async def reindex_policy_upload(upload_id: str) -> IngestResponse:
    require_resource(upload_id, delete=True)
    stored_path = uploads.find_policy(upload_id)
    if stored_path is None:
        raise HTTPException(status_code=404, detail="Policy upload not found.")
    metadata = await run_in_threadpool(
        services._policy_vector_store.source_metadata,
        upload_id,
        principal().org_id,
        str(stored_path.resolve()),
    )
    metadata = metadata or {}
    source_name = metadata.get("source_document") or stored_path.stem.rsplit("--", 1)[0] + stored_path.suffix
    try:
        records_indexed = await run_in_threadpool(
            ingestion.policy,
            stored_path,
            source_name,
            metadata.get("policy_type"),
            metadata.get("owner_department"),
            metadata.get("effective_date"),
            metadata.get("version"),
        )
    except Exception as error:
        logger.exception("Policy reindex failed for upload %s", upload_id)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Unable to reindex the knowledge document.",
        ) from error
    return IngestResponse(
        collection="policies",
        filename=source_name,
        display_name=stored_path.name,
        upload_id=upload_id,
        stored_path=str(stored_path),
        records_indexed=records_indexed,
    )


@router.delete("/v1/policies/uploads/{upload_id}", response_model=DeletePolicyResponse)
def delete_policy_upload(upload_id: str) -> DeletePolicyResponse:
    """Delete the stored PDF and its PolicyDocument graph, sections, and chunks."""
    require_resource(upload_id, delete=True)
    stored_path = uploads.find_policy(upload_id)
    if stored_path is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Policy upload not found."
        )

    try:
        records_removed = services._policy_vector_store.delete_source(str(stored_path.resolve()))
        stored_path.unlink()
        context().repository.retire_resource(upload_id, principal().org_id)
    except Exception as error:
        logger.exception("Policy deletion failed for upload %s", upload_id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Unable to delete the policy.",
        ) from error

    return DeletePolicyResponse(
        filename=stored_path.name,
        records_removed=records_removed,
    )


@router.post("/v1/policies/search", response_model=SearchResponse)
def search_policies(request: PolicyQueryRequest) -> SearchResponse:
    results = services._policy_vector_store.search_with_scores(
        request.query,
        request.limit,
        filters={
            "policy_type": request.policy_type,
            "owner_department": request.owner_department,
            "effective_date": request.effective_date,
            "status": request.status,
        },
    )
    return SearchResponse(
        collection="policies",
        results=[mappers._policy_search_result(document, score) for document, score in results],
    )


@router.post("/v1/policies/ask", response_model=AskResponse)
def ask_policies(request: PolicyQueryRequest) -> AskResponse:
    session_id = mappers._resolve_session_id(request.session_id)
    history = services._chat_sessions.turns("policies", session_id)
    try:
        result = services._policy_workflow.ask(
            request.query,
            request.limit,
            filters={
                "policy_type": request.policy_type,
                "owner_department": request.owner_department,
                "effective_date": request.effective_date,
                "status": request.status,
            },
            history=history,
        )
    except Exception as error:
        logger.exception("Policy answer generation failed")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Policy answer service is unavailable.",
        ) from error
    services._chat_sessions.add_turn(
        "policies",
        session_id,
        request.query,
        result["answer"],
        response=mappers._chat_turn_metadata(result),
    )
    return mappers._ask_response("policies", session_id, result)


@router.post("/v1/policies/ask/stream")
def stream_policy_answer(request: PolicyQueryRequest) -> StreamingResponse:
    """Stream answer tokens as NDJSON and finish with citations and TTFT metrics."""
    filters = {
        "policy_type": request.policy_type,
        "owner_department": request.owner_department,
        "effective_date": request.effective_date,
        "status": request.status,
    }
    session_id = mappers._resolve_session_id(request.session_id)
    history = services._chat_sessions.turns("policies", session_id)

    def events():
        started = perf_counter()
        try:
            for event in services._policy_workflow.stream(
                request.query, request.limit, filters=filters, history=history
            ):
                if event.get("type") == "done":
                    event["session_id"] = session_id
                    services._chat_sessions.add_turn(
                        "policies",
                        session_id,
                        request.query,
                        event["answer"],
                        response=mappers._chat_turn_metadata(event),
                    )
                    metrics = event.get("metrics", {})
                    services._metrics.record(
                        route="rag.policy.stream",
                        method="WORKFLOW",
                        status_code=200,
                        duration_ms=(perf_counter() - started) * 1000,
                        ttft_ms=metrics.get("ttft_ms"),
                        evidence_count=metrics.get("evidence_count"),
                    )
                yield json.dumps(event, separators=(",", ":")) + "\n"
        except Exception as error:
            logger.exception("Policy answer stream failed")
            services._metrics.record(
                route="rag.policy.stream",
                method="WORKFLOW",
                status_code=500,
                duration_ms=(perf_counter() - started) * 1000,
                error_type=type(error).__name__,
            )
            yield (
                json.dumps(
                    {
                        "type": "error",
                        "detail": "Policy answer service is unavailable.",
                    },
                    separators=(",", ":"),
                )
                + "\n"
            )

    return StreamingResponse(
        events(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/v1/policies/compare", response_model=PolicyComparisonResponse)
def compare_policy_versions(request: PolicyCompareRequest) -> PolicyComparisonResponse:
    older = uploads.find_policy(request.older_upload_id)
    newer = uploads.find_policy(request.newer_upload_id)
    if older is None or newer is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="One or both policy uploads were not found.",
        )
    all_clauses = services._policy_comparator.compare(older, newer, include_unchanged=True)
    summary = {name: 0 for name in ("added", "removed", "modified", "unchanged")}
    for clause in all_clauses:
        summary[clause["status"]] += 1
    clauses = (
        all_clauses
        if request.include_unchanged
        else [clause for clause in all_clauses if clause["status"] != "unchanged"]
    )
    return PolicyComparisonResponse(
        older_document=older.name,
        newer_document=newer.name,
        summary=summary,
        clauses=clauses,
    )


