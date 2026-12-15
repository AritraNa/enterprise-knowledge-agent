import json
import logging
import os
import secrets
from hashlib import sha256
from pathlib import Path
from threading import RLock
from time import perf_counter
from typing import Annotated, Callable, Generic, Literal, TypeVar
from uuid import uuid4
from zipfile import BadZipFile

from dotenv import load_dotenv
from fastapi import (
    FastAPI,
    File,
    Form,
    Header,
    HTTPException,
    Request,
    UploadFile,
    status,
)
from pydantic import BaseModel, Field, model_validator
from fastapi.staticfiles import StaticFiles
from fastapi.responses import (
    FileResponse,
    JSONResponse,
    RedirectResponse,
    StreamingResponse,
)
from openai import APIConnectionError, APITimeoutError
from docx.opc.exceptions import PackageNotFoundError
from starlette.concurrency import run_in_threadpool

from app.graph.neo4j_client import Neo4jStore
from app.graph.repository import EmployeeRepository, IngestionJobRepository
from app.agents.actions import AGENT_TOOL_SCHEMAS, AgentActionStore
from app.ingestion.document_importer import (
    SUPPORTED_DOCUMENT_EXTENSIONS,
    KnowledgeDocumentImporter,
)
from app.ingestion.employee_importer import EmployeeImporter
from app.ingestion.web_importer import download_public_web_page
from app.observability.metrics import MetricsStore
from app.retrieval.employee_vector_store import EmployeeVectorStore
from app.retrieval.policy_vector_store import PolicyVectorStore
from app.retrieval.feedback_vector_store import FeedbackVectorStore
from app.workflows.employee_rag import EmployeeRAGWorkflow
from app.workflows.compliance_review import (
    ComplianceReviewWorkflow,
    EmptyComplianceResponseError,
    IncompleteComplianceResponseError,
)
from app.workflows.policy_rag import PolicyRAGWorkflow
from app.workflows.chat_sessions import ChatSessionStore
from app.workflows.chat_model import build_chat_model
from app.workflows.policy_comparison import PolicyVersionComparator
from app.workflows.draft_store import DraftStore
from app.workflows.document_generation import DocumentGenerationWorkflow, template_fields
from app.workflows.feedback_workflow import FeedbackWorkflow
from app.workflows.response_drafting import ResponseDraftingWorkflow

load_dotenv()

logger = logging.getLogger(__name__)
T = TypeVar("T")

POLICY_UPLOAD_DIR = Path("data/uploads/policies")
EMPLOYEE_UPLOAD_DIR = Path("data/uploads/employees")
COMPLIANCE_UPLOAD_DIR = Path("data/uploads/compliance-reviews")
WEB_UPLOAD_DIR = Path("data/uploads/websites")
TEMPLATE_UPLOAD_DIR = Path("data/uploads/templates")
GENERATED_DOCUMENT_DIR = Path("data/uploads/generated")
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_BYTES", str(50 * 1024 * 1024)))

app = FastAPI(
    title="Enterprise Knowledge Agent API",
    version="0.1.0",
    description="Upload, search, and ask questions over enterprise policy and employee data.",
)

@app.get("/ui/", include_in_schema=False)
def knowledge_agent_home() -> RedirectResponse:
    """Open the main Knowledge Agent directly in policy chat."""
    return RedirectResponse(url="/ui/policies-ask.html", status_code=307)


app.mount("/ui", StaticFiles(directory="app/web/static", html=True), name="ui")

class _LazyResource(Generic[T]):
    """Create external resources on first use instead of during module import."""

    def __init__(self, factory: Callable[[], T]) -> None:
        self._factory = factory
        self._value: T | None = None
        self._lock = RLock()

    def get(self) -> T:
        if self._value is None:
            with self._lock:
                if self._value is None:
                    self._value = self._factory()
        return self._value

    def close(self) -> None:
        with self._lock:
            if self._value is None:
                return
            close = getattr(self._value, "close", None)
            if callable(close):
                close()
            else:
                driver = getattr(self._value, "driver", None)
                if driver is not None:
                    driver.close()
            self._value = None

    def __getattr__(self, name: str):
        return getattr(self.get(), name)


# Shared resources are lazy so /health, OpenAPI, and the static UI can start
# even when Neo4j or a model endpoint is temporarily unavailable.
_policy_vector_store = _LazyResource(PolicyVectorStore)
_employee_vector_store = _LazyResource(EmployeeVectorStore)
_policy_workflow = _LazyResource(
    lambda: PolicyRAGWorkflow(vector_store=_policy_vector_store.get())
)
_employee_workflow = _LazyResource(
    lambda: EmployeeRAGWorkflow(vector_store=_employee_vector_store.get())
)
_compliance_workflow = _LazyResource(
    lambda: ComplianceReviewWorkflow(vector_store=_policy_vector_store.get())
)
_chat_sessions = _LazyResource(ChatSessionStore)
_metrics = _LazyResource(MetricsStore)
_agent_actions = _LazyResource(AgentActionStore)
_draft_store = _LazyResource(DraftStore)
_feedback_vector_store = _LazyResource(FeedbackVectorStore)
_document_generation = _LazyResource(
    lambda: DocumentGenerationWorkflow(_draft_store.get(), GENERATED_DOCUMENT_DIR)
)
_feedback_workflow = _LazyResource(
    lambda: FeedbackWorkflow(_draft_store.get(), _feedback_vector_store.get())
)
_response_drafting = _LazyResource(
    lambda: ResponseDraftingWorkflow(
        _draft_store.get(), _policy_vector_store.get(), _feedback_vector_store.get()
    )
)
_policy_comparator = PolicyVersionComparator()


@app.on_event("shutdown")
def close_vector_store_drivers() -> None:
    _policy_vector_store.close()
    _employee_vector_store.close()
    _policy_workflow.close()
    _employee_workflow.close()
    _compliance_workflow.close()
    _chat_sessions.close()
    _metrics.close()
    _agent_actions.close()
    _draft_store.close()
    _feedback_vector_store.close()


@app.middleware("http")
async def record_request_metrics(request: Request, call_next):
    started = perf_counter()
    status_code = 500
    error_type = None
    try:
        if request.url.path.startswith("/v1/") and not _demo_access_allowed(
            request.headers.get("x-admin-key")
        ):
            status_code = status.HTTP_401_UNAUTHORIZED
            return JSONResponse(
                status_code=status_code,
                content={
                    "detail": (
                        "A valid X-Admin-Key header is required. Set "
                        "LOCAL_DEMO_MODE=true only for a trusted local demo."
                    )
                },
            )
        response = await call_next(request)
        status_code = response.status_code
        return response
    except Exception as error:
        error_type = type(error).__name__
        raise
    finally:
        if request.url.path.startswith("/v1/") and not request.url.path.startswith(
            "/v1/observability"
        ):
            try:
                _metrics.record(
                    route=request.url.path,
                    method=request.method,
                    status_code=status_code,
                    duration_ms=(perf_counter() - started) * 1000,
                    error_type=error_type,
                )
            except Exception:
                logger.exception("Unable to persist request metrics")


class QueryRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2_000)
    limit: int = Field(default=5, ge=1, le=100)


class PolicyQueryRequest(QueryRequest):
    session_id: str | None = Field(
        default=None, min_length=8, max_length=128, pattern=r"^[A-Za-z0-9_-]+$"
    )
    policy_type: str | None = None
    owner_department: str | None = None
    status: str | None = "active"
    effective_date: str | None = None


class EmployeeQueryRequest(QueryRequest):
    session_id: str | None = Field(
        default=None, min_length=8, max_length=128, pattern=r"^[A-Za-z0-9_-]+$"
    )
    department: str | None = None
    location: str | None = None
    job_title: str | None = None
    skills: list[str] = Field(default_factory=list)
    min_experience_years: float | None = Field(default=None, ge=0)


class SearchResult(BaseModel):
    content: str
    score: float
    source_document: str
    section: str
    page: int | None = None
    metadata: dict[str, str | int | float | list[str] | None]


class SearchResponse(BaseModel):
    collection: Literal["policies", "employees"]
    results: list[SearchResult]


class Citation(BaseModel):
    citation_id: int
    source_document: str
    section: str
    page: int | None = None


class ChartPoint(BaseModel):
    label: str
    value: float


class BarChartResponse(BaseModel):
    type: Literal["bar"] = "bar"
    title: str
    unit: str | None = None
    points: list[ChartPoint]
    citation_ids: list[int] = Field(default_factory=list)


class AskResponse(BaseModel):
    collection: Literal["policies", "employees"]
    session_id: str
    answer: str
    citations: list[Citation]
    chart: BarChartResponse | None = None


class EmployeeAnalyticsResponse(BaseModel):
    total_employees: int
    departments: list[ChartPoint]
    locations: list[ChartPoint]
    experience: list[ChartPoint]
    skills: list[ChartPoint]
    salary_by_department: list[ChartPoint] = Field(default_factory=list)
    salary_authorized: bool = False


class ChatTurnResponse(BaseModel):
    user: str
    assistant: str
    citations: list[Citation] = Field(default_factory=list)
    chart: BarChartResponse | None = None
    document_name: str | None = None


class ChatSessionResponse(BaseModel):
    collection: Literal["policies", "employees", "compliance"]
    session_id: str
    turns: list[ChatTurnResponse]
    document_name: str | None = None


class IngestResponse(BaseModel):
    collection: Literal["policies", "employees"]
    filename: str
    display_name: str
    upload_id: str
    stored_path: str
    records_indexed: int


class UploadedFile(BaseModel):
    display_name: str
    upload_id: str


class DeletePolicyResponse(BaseModel):
    filename: str
    records_removed: int


class ComplianceReviewResponse(BaseModel):
    session_id: str | None = None
    document_name: str
    assessment: str
    citations: list[Citation]


class WebsiteIngestRequest(BaseModel):
    url: str = Field(min_length=8, max_length=2_048)
    policy_type: str = Field(default="Web")
    owner_department: str | None = None
    effective_date: str | None = None
    version: str | None = None


class PolicyCompareRequest(BaseModel):
    older_upload_id: str = Field(pattern=r"^[A-Za-z0-9]+$")
    newer_upload_id: str = Field(pattern=r"^[A-Za-z0-9]+$")
    include_unchanged: bool = False


class ClauseDifferenceResponse(BaseModel):
    status: Literal["added", "removed", "modified", "unchanged"]
    old_section: str | None
    new_section: str | None
    old_text: str | None
    new_text: str | None
    similarity: float
    diff: list[str]


class PolicyComparisonResponse(BaseModel):
    older_document: str
    newer_document: str
    summary: dict[str, int]
    clauses: list[ClauseDifferenceResponse]


class AgentActionRequest(BaseModel):
    tool: Literal[
        "search_policies",
        "search_employees",
        "list_policy_uploads",
        "compare_policy_versions",
        "delete_policy_upload",
    ]
    arguments: dict = Field(default_factory=dict)
    requested_by: str | None = Field(default=None, max_length=200)


class AgentApprovalRequest(BaseModel):
    approved_by: str = Field(min_length=1, max_length=200)


class AgentRunRequest(BaseModel):
    instruction: str = Field(min_length=1, max_length=2_000)
    requested_by: str | None = Field(default=None, max_length=200)


class TemplateResponse(BaseModel):
    id: str
    name: str
    fields: list[str]


class DocumentGenerateRequest(BaseModel):
    template_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    fields: dict[str, str] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def validate_field_size(self) -> "DocumentGenerateRequest":
        if sum(len(value) for value in self.fields.values()) > 100_000:
            raise ValueError("Template field values exceed the 100,000-character limit")
        return self


class ResponseDraftRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2_000)
    policy_type: str | None = None
    owner_department: str | None = None


class DraftResponse(BaseModel):
    id: str
    kind: Literal["document", "response"]
    body: str
    citations: list[Citation]
    needs_review: bool
    download_url: str | None = None


class FeedbackRequest(BaseModel):
    draft_id: str = Field(pattern=r"^[a-f0-9]{32}$")
    correction: str = Field(min_length=1, max_length=8_000)
    reason: str = Field(min_length=1, max_length=2_000)


class FeedbackResponse(BaseModel):
    id: str
    draft_id: str
    correction: str
    reason: str
    status: Literal["pending", "approved"]
    draft_body: str | None = None


def _draft_response(draft: dict) -> DraftResponse:
    return DraftResponse(
        id=draft["id"], kind=draft["kind"], body=draft["body"],
        citations=draft["citations"], needs_review=draft["needs_review"],
        download_url=(f"/v1/documents/{draft['id']}/download"
                      if draft["kind"] == "document" else None),
    )


def _feedback_response(feedback: dict) -> FeedbackResponse:
    draft = _draft_store.draft(feedback["draft_id"])
    return FeedbackResponse(**feedback, draft_body=draft["body"] if draft else None)


@app.post("/v1/templates/upload", response_model=TemplateResponse, status_code=201)
async def upload_draft_template(
    file: Annotated[UploadFile, File(description="DOCX template with {{field}} placeholders")],
    x_admin_key: Annotated[str | None, Header()] = None,
) -> TemplateResponse:
    _require_admin_if_configured(x_admin_key)
    path, name = await _save_upload(file, TEMPLATE_UPLOAD_DIR, {".docx"})
    try:
        fields = template_fields(path)
        if not fields:
            raise ValueError("Template must contain at least one {{field}} placeholder")
        record = _draft_store.add_template(name, path, fields)
        return TemplateResponse(**record)
    except (ValueError, OSError, KeyError, PackageNotFoundError, BadZipFile) as error:
        _remove_upload(path)
        raise HTTPException(status_code=422, detail=str(error)) from error
    except Exception:
        _remove_upload(path)
        raise


@app.get("/v1/templates", response_model=list[TemplateResponse])
def list_draft_templates() -> list[TemplateResponse]:
    return [TemplateResponse(**item) for item in _draft_store.templates()]


@app.post("/v1/documents/generate", response_model=DraftResponse)
def generate_document(request: DocumentGenerateRequest) -> DraftResponse:
    try:
        draft = _document_generation.generate(request.template_id, request.fields)
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except (ValueError, FileNotFoundError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error
    return _draft_response(draft)


@app.post("/v1/documents/generate/stream")
def stream_generated_document(request: DocumentGenerateRequest) -> StreamingResponse:
    def events():
        yield json.dumps({"type": "status", "text": "Creating document"}) + "\n"
        try:
            draft = _document_generation.generate(request.template_id, request.fields)
            for line in draft["body"].splitlines(keepends=True):
                yield json.dumps({"type": "token", "text": line}) + "\n"
            yield json.dumps({"type": "done", "draft": _draft_response(draft).model_dump()}) + "\n"
        except (KeyError, ValueError, FileNotFoundError) as error:
            yield json.dumps({"type": "error", "detail": str(error)}) + "\n"
        except Exception:
            logger.exception("Document generation stream failed")
            yield json.dumps({"type": "error", "detail": "Document generation is unavailable"}) + "\n"

    return StreamingResponse(
        events(), media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.get("/v1/documents/{draft_id}/download")
def download_generated_document(draft_id: str) -> FileResponse:
    draft = _draft_store.draft(draft_id)
    if not draft or draft["kind"] != "document" or not draft["stored_path"]:
        raise HTTPException(status_code=404, detail="Document draft not found")
    path = Path(draft["stored_path"])
    if not path.is_file():
        raise HTTPException(status_code=404, detail="Generated file is missing")
    return FileResponse(path, filename=f"draft-{draft_id}.docx")


@app.post("/v1/responses/draft", response_model=DraftResponse)
def draft_policy_response(request: ResponseDraftRequest) -> DraftResponse:
    try:
        draft = _response_drafting.draft(
            request.query,
            {"policy_type": request.policy_type, "owner_department": request.owner_department},
        )
    except Exception as error:
        logger.exception("Response drafting failed")
        raise HTTPException(status_code=503, detail="Response drafting is unavailable") from error
    return _draft_response(draft)


@app.post("/v1/responses/draft/stream")
def stream_policy_response_draft(request: ResponseDraftRequest) -> StreamingResponse:
    def events():
        try:
            for event in _response_drafting.stream(
                request.query,
                {"policy_type": request.policy_type, "owner_department": request.owner_department},
            ):
                if event["type"] == "done":
                    event = {"type": "done", "draft": _draft_response(event["draft"]).model_dump()}
                yield json.dumps(event, separators=(",", ":")) + "\n"
        except Exception:
            logger.exception("Response draft stream failed")
            yield json.dumps({"type": "error", "detail": "Response drafting is unavailable"}) + "\n"

    return StreamingResponse(
        events(), media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/v1/feedback", response_model=FeedbackResponse, status_code=201)
def submit_draft_feedback(request: FeedbackRequest) -> FeedbackResponse:
    try:
        return _feedback_response(_feedback_workflow.submit(
            request.draft_id, request.correction, request.reason
        ))
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error


@app.get("/v1/feedback", response_model=list[FeedbackResponse])
def list_draft_feedback(status_filter: Literal["pending", "approved"] | None = None) -> list[FeedbackResponse]:
    return [_feedback_response(item) for item in _draft_store.feedback_list(status_filter)]


@app.post("/v1/feedback/{feedback_id}/approve", response_model=FeedbackResponse)
def approve_draft_feedback(
    feedback_id: str, x_admin_key: Annotated[str | None, Header()] = None,
) -> FeedbackResponse:
    _require_admin_if_configured(x_admin_key)
    try:
        return _feedback_response(_feedback_workflow.approve(feedback_id))
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except Exception as error:
        logger.exception("Unable to index approved feedback")
        raise HTTPException(status_code=503, detail="Feedback indexing is unavailable") from error


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/ready")
def readiness() -> dict[str, str]:
    """Verify the required database without coupling it to module import."""
    try:
        _policy_vector_store.driver.verify_connectivity()
        _employee_vector_store.driver.verify_connectivity()
    except Exception as error:
        logger.warning("Readiness check failed: %s", error)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The knowledge database is not ready.",
        ) from error
    return {"status": "ready"}


@app.post(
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
) -> IngestResponse:
    stored_path, original_name = await _save_upload(
        file, POLICY_UPLOAD_DIR, SUPPORTED_DOCUMENT_EXTENSIONS
    )
    try:
        records_indexed = await run_in_threadpool(
            _ingest_policy,
            stored_path,
            original_name,
            policy_type,
            owner_department,
            effective_date,
            version,
        )
    except Exception as error:
        _remove_upload(stored_path)
        logger.exception("Policy ingestion failed for %s", original_name)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Unable to ingest the knowledge document.",
        ) from error

    return IngestResponse(
        collection="policies",
        filename=original_name,
        display_name=stored_path.name,
        upload_id=_upload_id(stored_path),
        stored_path=str(stored_path),
        records_indexed=records_indexed,
    )


@app.post(
    "/v1/knowledge/websites",
    response_model=IngestResponse,
    status_code=status.HTTP_201_CREATED,
)
async def ingest_website(request: WebsiteIngestRequest) -> IngestResponse:
    stored_path: Path | None = None
    try:
        stored_path, final_url = await run_in_threadpool(
            download_public_web_page,
            request.url,
            WEB_UPLOAD_DIR,
            max_bytes=MAX_UPLOAD_BYTES,
        )
        records_indexed = await run_in_threadpool(
            _ingest_policy,
            stored_path,
            final_url,
            request.policy_type,
            request.owner_department,
            request.effective_date,
            request.version,
        )
    except Exception as error:
        if stored_path is not None:
            _remove_upload(stored_path)
        logger.exception("Website ingestion failed for %s", request.url)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Unable to ingest the website.",
        ) from error
    return IngestResponse(
        collection="policies",
        filename=final_url,
        display_name=stored_path.name,
        upload_id=_upload_id(stored_path),
        stored_path=str(stored_path),
        records_indexed=records_indexed,
    )


@app.post(
    "/v1/employees/upload",
    response_model=IngestResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_employees(
    file: Annotated[UploadFile, File(description="An employee .xlsx spreadsheet")],
) -> IngestResponse:
    stored_path, original_name = await _save_upload(
        file, EMPLOYEE_UPLOAD_DIR, {".xlsx"}
    )
    try:
        records_indexed = await run_in_threadpool(_ingest_employees, stored_path)
    except Exception as error:
        _remove_upload(stored_path)
        logger.exception("Employee ingestion failed for %s", original_name)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Unable to ingest the employee spreadsheet.",
        ) from error

    return IngestResponse(
        collection="employees",
        filename=original_name,
        display_name=stored_path.name,
        upload_id=_upload_id(stored_path),
        stored_path=str(stored_path),
        records_indexed=records_indexed,
    )


@app.get("/v1/policies/uploads", response_model=list[UploadedFile])
def list_policy_uploads() -> list[UploadedFile]:
    return _list_uploads(
        POLICY_UPLOAD_DIR, SUPPORTED_DOCUMENT_EXTENSIONS
    ) + _list_uploads(WEB_UPLOAD_DIR, {".html"})


@app.get("/v1/employees/uploads", response_model=list[UploadedFile])
def list_employee_uploads() -> list[UploadedFile]:
    return _list_uploads(EMPLOYEE_UPLOAD_DIR, {".xlsx"})


@app.get("/v1/{collection}/uploads/{upload_id}/download")
def download_upload(
    collection: Literal["policies", "employees"], upload_id: str
) -> FileResponse:
    if collection == "policies":
        stored_path = _find_policy_upload(upload_id)
    else:
        stored_path = _find_upload(EMPLOYEE_UPLOAD_DIR, {".xlsx"}, upload_id)
    if stored_path is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Uploaded file not found."
        )
    return FileResponse(stored_path, filename=stored_path.name)


@app.delete("/v1/policies/uploads/{upload_id}", response_model=DeletePolicyResponse)
def delete_policy_upload(upload_id: str) -> DeletePolicyResponse:
    """Delete the stored PDF and its PolicyDocument graph, sections, and chunks."""
    stored_path = _find_policy_upload(upload_id)
    if stored_path is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Policy upload not found."
        )

    try:
        records_removed = _policy_vector_store.delete_source(str(stored_path.resolve()))
        stored_path.unlink()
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


@app.post("/v1/policies/search", response_model=SearchResponse)
def search_policies(request: PolicyQueryRequest) -> SearchResponse:
    results = _policy_vector_store.search_with_scores(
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
        results=[_policy_search_result(document, score) for document, score in results],
    )


@app.post("/v1/employees/search", response_model=SearchResponse)
def search_employees(
    request: EmployeeQueryRequest,
    x_api_key: Annotated[str | None, Header()] = None,
) -> SearchResponse:
    include_sensitive = _can_view_sensitive_employee_data(x_api_key)
    results = _employee_vector_store.search_with_scores(
        request.query,
        request.limit,
        filters=_employee_filters(request),
        include_sensitive=include_sensitive,
    )
    return SearchResponse(
        collection="employees",
        results=[
            _employee_search_result(document, score) for document, score in results
        ],
    )


@app.get("/v1/employees/analytics", response_model=EmployeeAnalyticsResponse)
def employee_analytics(
    x_api_key: Annotated[str | None, Header()] = None,
) -> EmployeeAnalyticsResponse:
    include_salary = _can_view_sensitive_employee_data(x_api_key)
    try:
        result = _employee_vector_store.analytics(include_salary=include_salary)
    except Exception as error:
        logger.exception("Employee analytics failed")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Employee analytics service is unavailable.",
        ) from error
    return EmployeeAnalyticsResponse(
        **result,
        salary_authorized=include_salary,
    )


@app.post("/v1/policies/ask", response_model=AskResponse)
def ask_policies(request: PolicyQueryRequest) -> AskResponse:
    session_id = _resolve_session_id(request.session_id)
    history = _chat_sessions.turns("policies", session_id)
    try:
        result = _policy_workflow.ask(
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
    _chat_sessions.add_turn(
        "policies", session_id, request.query, result["answer"],
        response=_chat_turn_metadata(result),
    )
    return _ask_response("policies", session_id, result)


@app.post("/v1/policies/ask/stream")
def stream_policy_answer(request: PolicyQueryRequest) -> StreamingResponse:
    """Stream answer tokens as NDJSON and finish with citations and TTFT metrics."""
    filters = {
        "policy_type": request.policy_type,
        "owner_department": request.owner_department,
        "effective_date": request.effective_date,
        "status": request.status,
    }
    session_id = _resolve_session_id(request.session_id)
    history = _chat_sessions.turns("policies", session_id)

    def events():
        started = perf_counter()
        try:
            for event in _policy_workflow.stream(
                request.query, request.limit, filters=filters, history=history
            ):
                if event.get("type") == "done":
                    event["session_id"] = session_id
                    _chat_sessions.add_turn(
                        "policies", session_id, request.query, event["answer"],
                        response=_chat_turn_metadata(event),
                    )
                    metrics = event.get("metrics", {})
                    _metrics.record(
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
            _metrics.record(
                route="rag.policy.stream",
                method="WORKFLOW",
                status_code=500,
                duration_ms=(perf_counter() - started) * 1000,
                error_type=type(error).__name__,
            )
            yield json.dumps(
                {
                    "type": "error",
                    "detail": "Policy answer service is unavailable.",
                },
                separators=(",", ":"),
            ) + "\n"

    return StreamingResponse(
        events(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/v1/compliance/review", response_model=ComplianceReviewResponse)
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
        stored_path, original_name = await _save_upload(
            file, COMPLIANCE_UPLOAD_DIR, SUPPORTED_DOCUMENT_EXTENSIONS
        )
    elif session_id is not None:
        document = _chat_sessions.document("compliance", session_id)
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
            _chat_sessions.set_document(
                "compliance", session_id, stored_path, original_name
            )
            retained = True

        result = await run_in_threadpool(
            _compliance_workflow.review,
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
        logger.warning("Compliance model returned no complete assessment for %s", original_name)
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
            _remove_upload(stored_path)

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
            )
            for item in result["citations"]
        ],
    )
    if session_id is not None:
        _chat_sessions.add_turn(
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


@app.post("/v1/compliance/review/stream")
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
        stored_path, original_name = await _save_upload(
            file, COMPLIANCE_UPLOAD_DIR, SUPPORTED_DOCUMENT_EXTENSIONS
        )
    elif session_id is not None:
        document = _chat_sessions.document("compliance", session_id)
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
            _chat_sessions.set_document(
                "compliance", session_id, stored_path, original_name
            )
            retained = True
    except Exception:
        if new_upload and not retained:
            _remove_upload(stored_path)
        raise

    def events():
        try:
            for event in _compliance_workflow.stream(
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
                            )
                            for item in event["citations"]
                        ],
                    )
                    if session_id is not None:
                        _chat_sessions.add_turn(
                            "compliance",
                            session_id,
                            instructions or "Review the attached document.",
                            response.assessment,
                            response={
                                "citations": [
                                    citation.model_dump() for citation in response.citations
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
        except (EmptyComplianceResponseError, IncompleteComplianceResponseError) as error:
            logger.warning("Compliance model returned no complete assessment for %s", original_name)
            detail = str(error) or "The compliance model returned no answer."
            yield json.dumps({"type": "error", "detail": detail}) + "\n"
        except Exception:
            logger.exception("Compliance review stream failed for %s", original_name)
            yield json.dumps({
                "type": "error", "detail": "Unable to complete the compliance review."
            }) + "\n"
        finally:
            if new_upload and not retained:
                _remove_upload(stored_path)

    return StreamingResponse(
        events(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/v1/employees/ask", response_model=AskResponse)
def ask_employees(
    request: EmployeeQueryRequest,
    x_api_key: Annotated[str | None, Header()] = None,
) -> AskResponse:
    session_id = _resolve_session_id(request.session_id)
    history = _chat_sessions.history("employees", session_id)
    try:
        filters = _employee_filters(request)
        filters["include_sensitive"] = _can_view_sensitive_employee_data(x_api_key)
        result = _employee_workflow.ask(
            request.query, request.limit, filters=filters, history=history
        )
    except Exception as error:
        logger.exception("Employee answer generation failed")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Employee answer service is unavailable.",
        ) from error
    _chat_sessions.add_turn(
        "employees", session_id, request.query, result["answer"],
        response=_chat_turn_metadata(result),
    )
    return _ask_response("employees", session_id, result)


@app.get(
    "/v1/chat/sessions/{collection}/{session_id}",
    response_model=ChatSessionResponse,
)
def get_chat_session(
    collection: Literal["policies", "employees", "compliance"], session_id: str
) -> ChatSessionResponse:
    document = (
        _chat_sessions.document("compliance", session_id)
        if collection == "compliance" else None
    )
    return ChatSessionResponse(
        collection=collection,
        session_id=session_id,
        turns=_chat_sessions.turns(collection, session_id),
        document_name=document["original_name"] if document else None,
    )


@app.delete("/v1/chat/sessions/{collection}/{session_id}", status_code=204)
def clear_chat_session(
    collection: Literal["policies", "employees", "compliance"], session_id: str
) -> None:
    _chat_sessions.clear(collection, session_id)


@app.post("/v1/policies/compare", response_model=PolicyComparisonResponse)
def compare_policy_versions(request: PolicyCompareRequest) -> PolicyComparisonResponse:
    older = _find_policy_upload(request.older_upload_id)
    newer = _find_policy_upload(request.newer_upload_id)
    if older is None or newer is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="One or both policy uploads were not found.",
        )
    all_clauses = _policy_comparator.compare(older, newer, include_unchanged=True)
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


@app.get("/v1/observability/summary")
def observability_summary(
    hours: int = 24,
    x_admin_key: Annotated[str | None, Header()] = None,
) -> dict:
    _require_admin_if_configured(x_admin_key)
    return _metrics.summary(hours)


@app.get("/v1/observability/events")
def observability_events(
    limit: int = 100,
    x_admin_key: Annotated[str | None, Header()] = None,
) -> list[dict]:
    _require_admin_if_configured(x_admin_key)
    return _metrics.recent(limit)


@app.post("/v1/agent/actions")
def create_agent_action(request: AgentActionRequest) -> dict:
    try:
        action = _agent_actions.create(
            request.tool, request.arguments, request.requested_by
        )
        if action["status"] == "approved":
            action = _execute_agent_action(action)
        return action
    except (KeyError, TypeError, ValueError) as error:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(error)
        ) from error


@app.post("/v1/agent/run")
def run_agent(request: AgentRunRequest) -> dict:
    """Let the configured model select allowlisted tools for one bounded task."""
    try:
        planner = build_chat_model().bind_tools(AGENT_TOOL_SCHEMAS)
        plan = planner.invoke(
            [
                (
                    "system",
                    "You are an enterprise knowledge action planner. Use only the "
                    "provided tools. Prefer read-only tools. Never claim a tool ran "
                    "unless you call it. Deletion requires human approval.",
                ),
                ("human", request.instruction),
            ]
        )
        tool_calls = list(getattr(plan, "tool_calls", []) or [])[:3]
        if not tool_calls:
            return {"message": str(plan.content), "actions": []}

        actions = []
        for call in tool_calls:
            action = _agent_actions.create(
                str(call["name"]), dict(call.get("args") or {}), request.requested_by
            )
            if action["status"] == "approved":
                action = _execute_agent_action(action)
            actions.append(action)

        pending = [
            action for action in actions if action["status"] == "pending_approval"
        ]
        if pending:
            message = (
                "The requested sensitive action is waiting for human approval. "
                "No destructive tool has been executed."
            )
        else:
            evidence = json.dumps(
                [{"tool": item["tool"], "result": item["result"]} for item in actions],
                default=str,
            )[:12_000]
            synthesis = build_chat_model().invoke(
                [
                    (
                        "system",
                        "Summarize the completed enterprise tool results. Use only the "
                        "provided result data and do not invent facts.",
                    ),
                    (
                        "human",
                        f"Request: {request.instruction}\nTool results: {evidence}",
                    ),
                ]
            )
            message = str(synthesis.content)
        return {"message": message, "actions": actions}
    except Exception as error:
        logger.exception("Agent planning failed")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Agent tool planning is unavailable.",
        ) from error


@app.get("/v1/agent/actions")
def list_agent_actions(
    limit: int = 100,
    x_admin_key: Annotated[str | None, Header()] = None,
) -> list[dict]:
    _require_admin_if_configured(x_admin_key)
    return _agent_actions.list(limit)


@app.post("/v1/agent/actions/{action_id}/approve")
def approve_agent_action(
    action_id: str,
    request: AgentApprovalRequest,
    x_admin_key: Annotated[str | None, Header()] = None,
) -> dict:
    _require_admin(x_admin_key)
    try:
        action = _agent_actions.approve(action_id, request.approved_by)
        return _execute_agent_action(action)
    except KeyError as error:
        raise HTTPException(
            status_code=404, detail="Agent action not found."
        ) from error
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


async def _save_upload(
    file: UploadFile, destination_dir: Path, allowed_extensions: set[str]
) -> tuple[Path, str]:
    original_name = Path(file.filename or "upload").name
    suffix = Path(original_name).suffix.lower()
    if suffix not in allowed_extensions:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=f"Supported file types: {', '.join(sorted(allowed_extensions))}",
        )

    destination_dir.mkdir(parents=True, exist_ok=True)
    safe_stem = (
        "".join(
            character if character.isalnum() or character in {"-", "_"} else "-"
            for character in Path(original_name).stem
        ).strip("-_")
        or "upload"
    )
    stored_path = destination_dir / f"{safe_stem}--{uuid4().hex[:8]}{suffix}"
    bytes_written = 0

    try:
        with stored_path.open("wb") as output:
            while chunk := await file.read(1_024 * 1_024):
                bytes_written += len(chunk)
                if bytes_written > MAX_UPLOAD_BYTES:
                    raise HTTPException(
                        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        detail=f"Upload exceeds the {MAX_UPLOAD_BYTES} byte limit.",
                    )
                output.write(chunk)
    except Exception:
        _remove_upload(stored_path)
        raise
    finally:
        await file.close()

    return stored_path, original_name


def _remove_upload(path: Path) -> None:
    """Best-effort cleanup that never masks the primary request outcome."""
    try:
        path.unlink(missing_ok=True)
    except OSError:
        logger.exception("Unable to remove upload artifact %s", path)


def _upload_id(stored_path: Path) -> str:
    return stored_path.stem.rsplit("--", maxsplit=1)[-1]


def _list_uploads(
    destination_dir: Path, allowed_extensions: set[str]
) -> list[UploadedFile]:
    if not destination_dir.exists():
        return []
    uploads = [
        path
        for path in destination_dir.iterdir()
        if path.is_file() and path.suffix.lower() in allowed_extensions
    ]
    uploads.sort(key=lambda path: path.stat().st_mtime, reverse=True)
    return [
        UploadedFile(display_name=path.name, upload_id=_upload_id(path))
        for path in uploads
    ]


def _find_upload(
    destination_dir: Path, allowed_extensions: set[str], upload_id: str
) -> Path | None:
    if not destination_dir.exists() or not upload_id.isalnum():
        return None
    for path in destination_dir.iterdir():
        if (
            path.is_file()
            and path.suffix.lower() in allowed_extensions
            and _upload_id(path) == upload_id
        ):
            return path
    return None


def _find_policy_upload(upload_id: str) -> Path | None:
    return _find_upload(
        POLICY_UPLOAD_DIR, SUPPORTED_DOCUMENT_EXTENSIONS, upload_id
    ) or _find_upload(WEB_UPLOAD_DIR, {".html"}, upload_id)


def _ingest_policy(
    path: Path,
    source_name: str,
    policy_type: str | None = None,
    owner_department: str | None = None,
    effective_date: str | None = None,
    version: str | None = None,
) -> int:
    chunks = KnowledgeDocumentImporter().load(path, source_name=source_name)
    source_hash = sha256(path.read_bytes()).hexdigest()
    _policy_vector_store.replace_source(
        chunks,
        source_hash=source_hash,
        policy_type=policy_type or _infer_policy_type(source_name),
        owner_department=owner_department,
        effective_date=effective_date,
        version=version,
    )
    return len(chunks)


def _require_admin_if_configured(api_key: str | None) -> None:
    if _local_demo_mode():
        return
    if os.getenv("ADMIN_API_KEY"):
        _require_admin(api_key)


def _local_demo_mode() -> bool:
    return os.getenv("LOCAL_DEMO_MODE", "false").strip().casefold() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _demo_access_allowed(api_key: str | None) -> bool:
    if _local_demo_mode():
        return True
    expected = os.getenv("ADMIN_API_KEY")
    return bool(expected and api_key and secrets.compare_digest(api_key, expected))


def _require_admin(api_key: str | None) -> None:
    expected = os.getenv("ADMIN_API_KEY")
    if not expected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Set ADMIN_API_KEY before approving sensitive agent actions.",
        )
    if not api_key or not secrets.compare_digest(api_key, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="A valid X-Admin-Key header is required.",
        )


def _execute_agent_action(action: dict) -> dict:
    tool = action["tool"]
    arguments = action["arguments"]
    try:
        if tool == "search_policies":
            query = str(arguments["query"]).strip()
            limit = max(1, min(int(arguments.get("limit", 5)), 20))
            filters = arguments.get("filters") or {"status": "active"}
            result = [
                _policy_search_result(document, score).model_dump()
                for document, score in _policy_vector_store.search_with_scores(
                    query, limit, filters=filters
                )
            ]
        elif tool == "search_employees":
            query = str(arguments["query"]).strip()
            limit = max(1, min(int(arguments.get("limit", 5)), 20))
            result = [
                _employee_search_result(document, score).model_dump()
                for document, score in _employee_vector_store.search_with_scores(
                    query,
                    limit,
                    filters=arguments.get("filters") or {},
                    include_sensitive=False,
                )
            ]
        elif tool == "list_policy_uploads":
            result = [item.model_dump() for item in list_policy_uploads()]
        elif tool == "compare_policy_versions":
            comparison = compare_policy_versions(
                PolicyCompareRequest.model_validate(arguments)
            )
            result = comparison.model_dump()
        elif tool == "delete_policy_upload":
            upload_id = str(arguments["upload_id"])
            result = delete_policy_upload(upload_id).model_dump()
        else:
            raise ValueError(f"Unsupported agent tool: {tool}")
        return _agent_actions.complete(action["id"], result)
    except Exception as error:
        _agent_actions.fail(action["id"], str(error))
        raise


def _infer_policy_type(filename: str) -> str:
    name = filename.casefold()
    for keyword, policy_type in {
        "travel": "Finance",
        "expense": "Finance",
        "hr": "HR",
        "leave": "HR",
        "cyber": "IT",
        "security": "IT",
        "procurement": "Procurement",
    }.items():
        if keyword in name:
            return policy_type
    return "General"


def _employee_filters(request: EmployeeQueryRequest) -> dict:
    return {
        "department": request.department,
        "location": request.location,
        "job_title": request.job_title,
        "skills": request.skills,
        "min_experience_years": request.min_experience_years,
    }


def _can_view_sensitive_employee_data(api_key: str | None) -> bool:
    """Keep compensation private unless a configured HR API key is supplied."""
    expected_key = os.getenv("HR_API_KEY")
    return bool(
        expected_key and api_key and secrets.compare_digest(api_key, expected_key)
    )


def _ingest_employees(path: Path) -> int:
    store = Neo4jStore()
    try:
        store.verify()
        store.init_schema()
        importer = EmployeeImporter(
            EmployeeRepository(store.driver),
            IngestionJobRepository(store.driver),
            _employee_vector_store,
        )
        return importer.import_file(str(path))
    finally:
        store.close()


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
