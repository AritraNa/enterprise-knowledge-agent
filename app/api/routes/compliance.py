"""Compliance API routes."""
import json
import logging
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, File, Form, HTTPException, UploadFile, status
from fastapi.responses import StreamingResponse
from openai import APIConnectionError, APITimeoutError
from starlette.concurrency import run_in_threadpool

from app.api import uploads as upload_config
from app.api.models import Citation, ComplianceReviewResponse
from app.api.resources import services
from app.api.uploads import uploads
from app.ingestion.document_importer import (
    KnowledgeDocumentImporter,
    SUPPORTED_DOCUMENT_EXTENSIONS,
)
from app.workflows.compliance_review import (
    EmptyComplianceResponseError,
    IncompleteComplianceResponseError,
)

logger = logging.getLogger(__name__)
router = APIRouter()


@router.post("/v1/compliance/review", response_model=ComplianceReviewResponse)
async def review_compliance_document(
    file: Annotated[
        UploadFile | None,
        File(description="A supported document to compare with indexed policies"),
    ] = None,
    instructions: Annotated[str | None, Form()] = None,
    session_id: Annotated[
        str | None,
        Form(min_length=8, max_length=128, pattern=r"^[A-Za-z0-9_-]+$"),
    ] = None,
) -> ComplianceReviewResponse:
    new_upload = file is not None
    retained = False
    if file is not None:
        stored_path, original_name = await uploads.save(
            file, upload_config.COMPLIANCE_UPLOAD_DIR, SUPPORTED_DOCUMENT_EXTENSIONS
        )
    elif session_id is not None:
        document = services._chat_sessions.document("compliance", session_id)
        if document is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="This chat has no uploaded document. Attach a file first.",
            )
        stored_path = Path(document["stored_path"])
        original_name = document["original_name"]
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Attach a file to start a compliance chat.",
        )
    try:
        try:
            candidate_chunks = await run_in_threadpool(
                KnowledgeDocumentImporter().load, stored_path, original_name
            )
        except Exception as error:
            logger.exception("Unable to extract compliance document %s", original_name)
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Unable to extract text from the uploaded document.",
            ) from error

        if new_upload and session_id is not None:
            services._chat_sessions.set_document(
                "compliance", session_id, stored_path, original_name
            )
            retained = True

        result = await run_in_threadpool(
            services._compliance_workflow.review,
            original_name,
            candidate_chunks,
            instructions or "",
        )
    except APITimeoutError as error:
        logger.warning("Compliance model timed out for %s", original_name)
        raise HTTPException(
            status_code=status.HTTP_504_GATEWAY_TIMEOUT,
            detail="The compliance model timed out. Please try again.",
        ) from error
    except APIConnectionError as error:
        logger.warning("Compliance model is unavailable for %s", original_name)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The compliance model is unavailable. Please try again later.",
        ) from error
    except (EmptyComplianceResponseError, IncompleteComplianceResponseError) as error:
        logger.warning(
            "Compliance model returned no complete assessment for %s", original_name
        )
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(error) or "The compliance model returned no answer.",
        ) from error
    except HTTPException:
        raise
    except Exception as error:
        logger.exception("Compliance review failed for %s", original_name)
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Unable to complete the compliance review.",
        ) from error
    finally:
        if new_upload and not retained:
            uploads.remove(stored_path)

    response = ComplianceReviewResponse(
        session_id=session_id,
        document_name=original_name,
        assessment=result["assessment"],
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
    if session_id is not None:
        services._chat_sessions.add_turn(
            "compliance",
            session_id,
            instructions or "Review the attached document.",
            response.assessment,
            response={
                "citations": [citation.model_dump() for citation in response.citations],
                "document_name": original_name,
            },
        )
    return response


@router.post("/v1/compliance/review/stream")
async def stream_compliance_review(
    file: Annotated[
        UploadFile | None,
        File(description="A supported document to compare with indexed policies"),
    ] = None,
    instructions: Annotated[str | None, Form()] = None,
    session_id: Annotated[
        str | None,
        Form(min_length=8, max_length=128, pattern=r"^[A-Za-z0-9_-]+$"),
    ] = None,
) -> StreamingResponse:
    """Stream provisional review text, then the completed cited assessment."""
    new_upload = file is not None
    if file is not None:
        stored_path, original_name = await uploads.save(
            file, upload_config.COMPLIANCE_UPLOAD_DIR, SUPPORTED_DOCUMENT_EXTENSIONS
        )
    elif session_id is not None:
        document = services._chat_sessions.document("compliance", session_id)
        if document is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="This chat has no uploaded document. Attach a file first.",
            )
        stored_path = Path(document["stored_path"])
        original_name = document["original_name"]
    else:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Attach a file to start a compliance chat.",
        )

    retained = False
    try:
        try:
            candidate_chunks = await run_in_threadpool(
                KnowledgeDocumentImporter().load, stored_path, original_name
            )
        except Exception as error:
            logger.exception("Unable to extract compliance document %s", original_name)
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail="Unable to extract text from the uploaded document.",
            ) from error
        if new_upload and session_id is not None:
            services._chat_sessions.set_document(
                "compliance", session_id, stored_path, original_name
            )
            retained = True
    except Exception:
        if new_upload and not retained:
            uploads.remove(stored_path)
        raise

    def events():
        try:
            for event in services._compliance_workflow.stream(
                original_name, candidate_chunks, instructions or ""
            ):
                if event["type"] == "done":
                    response = ComplianceReviewResponse(
                        session_id=session_id,
                        document_name=original_name,
                        assessment=event["assessment"],
                        citations=[
                            Citation(
                                citation_id=item["citation_id"],
                                source_document=item["source_document"],
                                section=item["section"],
                                page=item["page"] or None,
                                content=item.get("content"),
                            )
                            for item in event["citations"]
                        ],
                    )
                    if session_id is not None:
                        services._chat_sessions.add_turn(
                            "compliance",
                            session_id,
                            instructions or "Review the attached document.",
                            response.assessment,
                            response={
                                "citations": [
                                    citation.model_dump()
                                    for citation in response.citations
                                ],
                                "document_name": original_name,
                            },
                        )
                    event = {"type": "done", **response.model_dump()}
                yield json.dumps(event, separators=(",", ":")) + "\n"
        except APITimeoutError:
            logger.warning("Compliance model timed out for %s", original_name)
            detail = "The compliance model timed out. Please try again."
            yield json.dumps({"type": "error", "detail": detail}) + "\n"
        except APIConnectionError:
            logger.warning("Compliance model is unavailable for %s", original_name)
            detail = "The compliance model is unavailable. Please try again later."
            yield json.dumps({"type": "error", "detail": detail}) + "\n"
        except (
            EmptyComplianceResponseError,
            IncompleteComplianceResponseError,
        ) as error:
            logger.warning(
                "Compliance model returned no complete assessment for %s", original_name
            )
            detail = str(error) or "The compliance model returned no answer."
            yield json.dumps({"type": "error", "detail": detail}) + "\n"
        except Exception:
            logger.exception("Compliance review stream failed for %s", original_name)
            yield (
                json.dumps(
                    {
                        "type": "error",
                        "detail": "Unable to complete the compliance review.",
                    }
                )
                + "\n"
            )
        finally:
            if new_upload and not retained:
                uploads.remove(stored_path)

    return StreamingResponse(
        events(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


