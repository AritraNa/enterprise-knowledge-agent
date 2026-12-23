"""Files API routes."""
import logging
from typing import Literal

from fastapi import APIRouter, HTTPException, status
from fastapi.responses import FileResponse

from app.api import uploads as upload_config
from app.api.uploads import uploads
from app.security.access import context, principal, require

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/v1/{collection}/uploads/{upload_id}/download")
def download_upload(
    collection: Literal["policies", "employees"], upload_id: str
) -> FileResponse:
    if collection == "policies":
        stored_path = uploads.find_policy(upload_id)
    else:
        require("view_compensation")
        stored_path = uploads.find(upload_config.EMPLOYEE_UPLOAD_DIR, {".xlsx"}, upload_id)
    if stored_path is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Uploaded file not found."
        )
    if collection == "employees" and not principal().admin:
        departments = context().repository.employee_source_departments(
            principal().org_id, upload_id
        )
        if not departments.issubset(set(principal().departments)):
            raise HTTPException(
                403, "This spreadsheet contains departments outside your access"
            )
    return FileResponse(stored_path, filename=stored_path.name)


