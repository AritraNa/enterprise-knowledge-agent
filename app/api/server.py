"""FastAPI application composition."""

import logging
from contextlib import asynccontextmanager
from time import perf_counter

from dotenv import load_dotenv
from fastapi import FastAPI, Request

load_dotenv()

from app.api.access import SecurityMiddleware
from app.api.access import router as access_router
from app.api.resources import services
from app.api.routes import (
    agents,
    chat,
    compliance,
    drafting,
    employees,
    files,
    health,
    observability,
    policies,
)

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    try:
        yield
    finally:
        services.close()


app = FastAPI(
    title="Enterprise Knowledge Agent API",
    version="0.1.0",
    description="Upload, search, and ask questions over enterprise policy and employee data.",
    lifespan=lifespan,
)

for router in (
    access_router,
    drafting.router,
    health.router,
    policies.router,
    employees.router,
    files.router,
    compliance.router,
    chat.router,
    observability.router,
    agents.router,
):
    app.include_router(router)


@app.middleware("http")
async def record_request_metrics(request: Request, call_next):
    started = perf_counter()
    status_code = 500
    error_type = None
    try:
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
                services._metrics.record(
                    route=request.url.path,
                    method=request.method,
                    status_code=status_code,
                    duration_ms=(perf_counter() - started) * 1000,
                    error_type=error_type,
                )
            except Exception:
                logger.exception("Unable to persist request metrics")

app.add_middleware(SecurityMiddleware)
