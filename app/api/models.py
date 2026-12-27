from typing import Literal

from pydantic import BaseModel, Field, model_validator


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
    content: str | None = None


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
    visibility: Literal["personal", "department", "organization"] = "personal"
    department_id: str | None = None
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


