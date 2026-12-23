"""Stored upload lifecycle and access metadata."""
import logging
import os
from pathlib import Path
from uuid import uuid4

from fastapi import HTTPException, UploadFile, status
from app.ingestion.document_importer import SUPPORTED_DOCUMENT_EXTENSIONS
from app.security.access import can_read, context, principal
from app.api.models import UploadedFile

logger = logging.getLogger(__name__)
POLICY_UPLOAD_DIR = Path("data/uploads/policies")
EMPLOYEE_UPLOAD_DIR = Path("data/uploads/employees")
COMPLIANCE_UPLOAD_DIR = Path("data/uploads/compliance-reviews")
WEB_UPLOAD_DIR = Path("data/uploads/websites")
TEMPLATE_UPLOAD_DIR = Path("data/uploads/templates")
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_BYTES", str(50 * 1024 * 1024)))


class UploadService:
    async def save(
        self,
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
        stored_path = destination_dir / f"{safe_stem}--{uuid4().hex}{suffix}"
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
            self.remove(stored_path)
            raise
        finally:
            await file.close()

        return stored_path, original_name


    def register(
        self,
        path: Path, kind: str, visibility: str, department_id: str | None
    ) -> None:
        try:
            context().repository.register_resource(
                principal(),
                self.upload_id(path),
                path=str(path.resolve()),
                kind=kind,
                visibility=visibility,
                department_id=department_id,
            )
        except Exception:
            path.unlink(missing_ok=True)
            raise


    def remove(self, path: Path) -> None:
        """Best-effort cleanup that never masks the primary request outcome."""
        try:
            context().repository.retire_resource(self.upload_id(path), principal().org_id)
        except Exception:
            logger.exception("Unable to retire upload access metadata")
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logger.exception("Unable to remove upload artifact %s", path)


    def upload_id(self, stored_path: Path) -> str:
        return stored_path.stem.rsplit("--", maxsplit=1)[-1]


    def list(
        self,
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
            UploadedFile(display_name=path.name, upload_id=self.upload_id(path))
            for path in uploads
            if can_read(self.upload_id(path))
        ]


    def find(
        self,
        destination_dir: Path, allowed_extensions: set[str], upload_id: str
    ) -> Path | None:
        if not destination_dir.exists() or not upload_id.isalnum():
            return None
        for path in destination_dir.iterdir():
            if (
                path.is_file()
                and path.suffix.lower() in allowed_extensions
                and self.upload_id(path) == upload_id
                and can_read(upload_id)
            ):
                return path
        return None


    def find_policy(self, upload_id: str) -> Path | None:
        return self.find(
            POLICY_UPLOAD_DIR, SUPPORTED_DOCUMENT_EXTENSIONS, upload_id
        ) or self.find(WEB_UPLOAD_DIR, {".html"}, upload_id)


uploads = UploadService()
