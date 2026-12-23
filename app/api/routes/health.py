"""Health API routes."""
import logging

from fastapi import APIRouter, HTTPException, status

from app.api.resources import services

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/ready")
def readiness() -> dict[str, str]:
    """Verify the required database without coupling it to module import."""
    try:
        services._policy_vector_store.driver.verify_connectivity()
        services._employee_vector_store.driver.verify_connectivity()
    except Exception as error:
        logger.warning("Readiness check failed: %s", error)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The knowledge database is not ready.",
        ) from error
    return {"status": "ready"}


