"""Drafting API routes."""
import json
import logging
import re
from pathlib import Path
from typing import Annotated, Literal
from zipfile import BadZipFile

from docx.opc.exceptions import PackageNotFoundError
from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from openai import APIConnectionError, APIStatusError, APITimeoutError
from starlette.concurrency import run_in_threadpool

from app.api import mappers, uploads as upload_config
from app.api.models import (
    DocumentGenerateRequest,
    DraftResponse,
    FeedbackRequest,
    FeedbackResponse,
    ResponseDraftRequest,
    TemplateResponse,
)
from app.api.resources import services
from app.api.uploads import uploads
from app.ingestion.document_importer import (
    KnowledgeDocumentImporter,
    SUPPORTED_DOCUMENT_EXTENSIONS,
)
from app.security.access import require, validate_visibility
from app.workflows.document_generation import template_fields

logger = logging.getLogger(__name__)
router = APIRouter()


@router.post("/v1/templates/upload", response_model=TemplateResponse, status_code=201)
async def upload_draft_template(
    file: Annotated[
        UploadFile, File(description="DOCX template; placeholders are optional")
    ],
    visibility: Annotated[
        Literal["personal", "department", "organization"], Form()
    ] = "personal",
    department_id: Annotated[str | None, Form()] = None,
) -> TemplateResponse:
    validate_visibility(visibility, department_id)
    path, name = await uploads.save(file, upload_config.TEMPLATE_UPLOAD_DIR, {".docx"})
    uploads.register(path, "template", visibility, department_id)
    try:
        fields = template_fields(path)
        record = services._draft_store.add_template(name, path, fields)
        return TemplateResponse(**record)
    except (ValueError, OSError, KeyError, PackageNotFoundError, BadZipFile) as error:
        uploads.remove(path)
        raise HTTPException(status_code=422, detail=str(error)) from error
    except Exception:
        uploads.remove(path)
        raise


@router.get("/v1/templates", response_model=list[TemplateResponse])
def list_draft_templates() -> list[TemplateResponse]:
    return [TemplateResponse(**item) for item in services._draft_store.templates()]


@router.post("/v1/documents/generate", response_model=DraftResponse)
def generate_document(request: DocumentGenerateRequest) -> DraftResponse:
    try:
        draft = services._document_generation.generate(request.template_id, request.fields)
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except (ValueError, FileNotFoundError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return mappers._draft_response(draft)


@router.post("/v1/documents/generate/stream")
def stream_generated_document(request: DocumentGenerateRequest) -> StreamingResponse:
    def events():
        yield json.dumps({"type": "status", "text": "Creating document"}) + "\n"
        try:
            draft = services._document_generation.generate(request.template_id, request.fields)
            for line in draft["body"].splitlines(keepends=True):
                yield json.dumps({"type": "token", "text": line}) + "\n"
            yield (
                json.dumps(
                    {"type": "done", "draft": mappers._draft_response(draft).model_dump()}
                )
                + "\n"
            )
        except (KeyError, ValueError, FileNotFoundError) as error:
            yield json.dumps({"type": "error", "detail": str(error)}) + "\n"
        except Exception:
            logger.exception("Document generation stream failed")
            yield (
                json.dumps(
                    {"type": "error", "detail": "Document generation is unavailable"}
                )
                + "\n"
            )

    return StreamingResponse(
        events(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/v1/documents/draft/stream")
async def stream_document_draft(
    prompt: Annotated[str, Form(min_length=1, max_length=5_000)],
    template_id: Annotated[str | None, Form()] = None,
    fields_json: Annotated[str | None, Form()] = None,
    file: Annotated[
        UploadFile | None,
        File(description="Optional one-time source document for this draft"),
    ] = None,
) -> StreamingResponse:
    """Create a context-grounded DOCX or apply prompt edits to a selected template."""
    try:
        fields = json.loads(fields_json or "{}")
    except json.JSONDecodeError as error:
        raise HTTPException(
            status_code=422, detail="Template field values are invalid."
        ) from error
    if not isinstance(fields, dict) or any(
        not isinstance(key, str) or not isinstance(value, str)
        for key, value in fields.items()
    ):
        raise HTTPException(
            status_code=422, detail="Template field values must be text."
        )
    if len(fields) > 100 or sum(len(value) for value in fields.values()) > 100_000:
        raise HTTPException(
            status_code=422, detail="Template field values exceed the allowed size."
        )
    if template_id and not re.fullmatch(r"[a-f0-9]{32}", template_id):
        raise HTTPException(status_code=422, detail="Template identifier is invalid.")

    attachment_chunks = []
    if file is not None:
        stored_path, original_name = await uploads.save(
            file, upload_config.COMPLIANCE_UPLOAD_DIR, SUPPORTED_DOCUMENT_EXTENSIONS
        )
        try:
            attachment_chunks = await run_in_threadpool(
                KnowledgeDocumentImporter().load, stored_path, original_name
            )
            if not attachment_chunks:
                raise HTTPException(
                    status_code=422,
                    detail="The attached document did not contain readable text.",
                )
        except HTTPException:
            raise
        except Exception as error:
            logger.exception(
                "Unable to extract one-time drafting context from %s", original_name
            )
            raise HTTPException(
                status_code=422,
                detail="Unable to extract text from the attached document.",
            ) from error
        finally:
            stored_path.unlink(missing_ok=True)

    def events():
        try:
            for event in services._document_drafting.get().stream(
                prompt.strip(),
                template_id=template_id,
                fields=fields,
                attachment_chunks=attachment_chunks,
            ):
                if event.get("type") == "done":
                    event = {
                        "type": "done",
                        "draft": mappers._draft_response(event["draft"]).model_dump(),
                    }
                yield event
        except APIStatusError as error:
            logger.warning("Document model returned HTTP %s", error.status_code)
            detail = (
                "The configured document model is temporarily degraded at its provider. Try again later or configure another model."
                if "DEGRADED" in str(error).upper()
                else "The document model is rate limited. Try again shortly."
                if error.status_code == 429
                else f"The document model rejected this request (HTTP {error.status_code})."
            )
            yield {"type": "error", "detail": detail}
        except APITimeoutError:
            logger.warning("Document model timed out")
            yield {
                "type": "error",
                "detail": "The document model timed out. Try again.",
            }
        except APIConnectionError:
            logger.warning("Document model connection failed")
            yield {
                "type": "error",
                "detail": "The document model is unreachable. Try again shortly.",
            }
        except Exception:
            logger.exception("Document drafting failed")
            yield {"type": "error", "detail": "Document drafting is unavailable."}

    return StreamingResponse(
        (
            json.dumps(event, ensure_ascii=False, separators=(",", ":")) + "\n"
            for event in events()
        ),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/v1/documents/{draft_id}/download")
def download_generated_document(draft_id: str) -> FileResponse:
    draft = services._draft_store.draft(draft_id)
    if not draft or draft["kind"] != "document" or not draft["stored_path"]:
        raise HTTPException(status_code=404, detail="Document draft not found")
    path = Path(draft["stored_path"])
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Generated file is missing")
    return FileResponse(path, filename=f"draft-{draft_id}.docx")


@router.post("/v1/responses/draft", response_model=DraftResponse)
def draft_policy_response(request: ResponseDraftRequest) -> DraftResponse:
    try:
        draft = services._response_drafting.draft(
            request.query,
            {
                "policy_type": request.policy_type,
                "owner_department": request.owner_department,
            },
        )
    except Exception as error:
        logger.exception("Response drafting failed")
        raise HTTPException(
            status_code=503, detail="Response drafting is unavailable"
        ) from error
    return mappers._draft_response(draft)


@router.post("/v1/responses/draft/stream")
def stream_policy_response_draft(request: ResponseDraftRequest) -> StreamingResponse:
    def events():
        try:
            for event in services._response_drafting.stream(
                request.query,
                {
                    "policy_type": request.policy_type,
                    "owner_department": request.owner_department,
                },
            ):
                if event["type"] == "done":
                    event = {
                        "type": "done",
                        "draft": mappers._draft_response(event["draft"]).model_dump(),
                    }
                yield json.dumps(event, separators=(",", ":")) + "\n"
        except Exception:
            logger.exception("Response draft stream failed")
            yield (
                json.dumps(
                    {"type": "error", "detail": "Response drafting is unavailable"}
                )
                + "\n"
            )

    return StreamingResponse(
        events(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/v1/feedback", response_model=FeedbackResponse, status_code=201)
def submit_draft_feedback(request: FeedbackRequest) -> FeedbackResponse:
    try:
        return mappers._feedback_response(
            services._feedback_workflow.submit(
                request.draft_id, request.correction, request.reason
            )
        )
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@router.get("/v1/feedback", response_model=list[FeedbackResponse])
def list_draft_feedback(
    status_filter: Literal["pending", "approved"] | None = None,
) -> list[FeedbackResponse]:
    return [
        mappers._feedback_response(item) for item in services._draft_store.feedback_list(status_filter)
    ]


@router.post("/v1/feedback/{feedback_id}/approve", response_model=FeedbackResponse)
def approve_draft_feedback(
    feedback_id: str,
) -> FeedbackResponse:
    require("review_feedback")
    try:
        return mappers._feedback_response(services._feedback_workflow.approve(feedback_id))
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except Exception as error:
        logger.exception("Unable to index approved feedback")
        raise HTTPException(
            status_code=503, detail="Feedback indexing is unavailable"
        ) from error


