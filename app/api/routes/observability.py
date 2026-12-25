"""Observability API routes."""
import logging

from fastapi import APIRouter

from app.api.resources import services
from app.security.access import require

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get("/v1/observability/summary")
def observability_summary(
    hours: int = 24,
) -> dict:
    require("view_observability")
    return services._metrics.summary(hours)


@router.get("/v1/observability/events")
def observability_events(
    limit: int = 100,
) -> list[dict]:
    require("view_observability")
    return services._metrics.recent(limit)


