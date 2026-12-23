"""Employees API routes."""
import logging
from typing import Annotated, Literal

from fastapi import APIRouter, File, Form, HTTPException, UploadFile, status
from starlette.concurrency import run_in_threadpool

from app.api import mappers, uploads as upload_config
from app.api.ingestion_service import ingestion
from app.api.models import (
    AskResponse,
    EmployeeAnalyticsResponse,
    EmployeeQueryRequest,
    IngestResponse,
    SearchResponse,
    UploadedFile,
)
from app.api.resources import services
from app.api.uploads import uploads
from app.security.access import principal, require, validate_visibility

logger = logging.getLogger(__name__)
router = APIRouter()


@router.post(
    "/v1/employees/upload",
    response_model=IngestResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_employees(
    file: Annotated[UploadFile, File(description="An employee .xlsx spreadsheet")],
    visibility: Annotated[
        Literal["personal", "department", "organization"], Form()
    ] = "personal",
    department_id: Annotated[str | None, Form()] = None,
) -> IngestResponse:
    validate_visibility(visibility, department_id)
    require("manage_employees")
    stored_path, original_name = await uploads.save(
        file, upload_config.EMPLOYEE_UPLOAD_DIR, {".xlsx"}
    )
    uploads.register(stored_path, "employees", visibility, department_id)
    try:
        records_indexed = await run_in_threadpool(ingestion.employees, stored_path)
    except Exception as error:
        uploads.remove(stored_path)
        logger.exception("Employee ingestion failed for %s", original_name)
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Unable to ingest the employee spreadsheet.",
        ) from error

    return IngestResponse(
        collection="employees",
        filename=original_name,
        display_name=stored_path.name,
        upload_id=uploads.upload_id(stored_path),
        stored_path=str(stored_path),
        records_indexed=records_indexed,
    )


@router.get("/v1/employees/uploads", response_model=list[UploadedFile])
def list_employee_uploads() -> list[UploadedFile]:
    return uploads.list(upload_config.EMPLOYEE_UPLOAD_DIR, {".xlsx"})


@router.post("/v1/employees/search", response_model=SearchResponse)
def search_employees(
    request: EmployeeQueryRequest,
) -> SearchResponse:
    include_sensitive = principal().can("view_compensation")
    results = services._employee_vector_store.search_with_scores(
        request.query,
        request.limit,
        filters=mappers._employee_filters(request),
        include_sensitive=include_sensitive,
    )
    return SearchResponse(
        collection="employees",
        results=[
            mappers._employee_search_result(document, score) for document, score in results
        ],
    )


@router.get("/v1/employees/analytics", response_model=EmployeeAnalyticsResponse)
def employee_analytics() -> EmployeeAnalyticsResponse:
    include_salary = principal().can("view_compensation")
    try:
        result = services._employee_vector_store.analytics(include_salary=include_salary)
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


@router.post("/v1/employees/ask", response_model=AskResponse)
def ask_employees(
    request: EmployeeQueryRequest,
) -> AskResponse:
    session_id = mappers._resolve_session_id(request.session_id)
    history = services._chat_sessions.history("employees", session_id)
    try:
        filters = mappers._employee_filters(request)
        filters["include_sensitive"] = principal().can("view_compensation")
        result = services._employee_workflow.ask(
            request.query, request.limit, filters=filters, history=history
        )
    except Exception as error:
        logger.exception("Employee answer generation failed")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Employee answer service is unavailable.",
        ) from error
    services._chat_sessions.add_turn(
        "employees",
        session_id,
        request.query,
        result["answer"],
        response=mappers._chat_turn_metadata(result),
    )
    return mappers._ask_response("employees", session_id, result)


