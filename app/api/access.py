"""Login and organization settings HTTP interfaces."""

import os
import secrets
from threading import RLock
from typing import Literal

from fastapi import APIRouter, HTTPException, Request, Response
from neo4j.exceptions import ConstraintError, Neo4jError, ServiceUnavailable
from pydantic import BaseModel, ConfigDict, EmailStr, Field
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request as StarletteRequest
from starlette.responses import JSONResponse

from app.graph.access_repository import AccessRepository
from app.security.access import (
    AccessContext,
    context,
    current_access,
    principal,
    require,
    require_resource,
    validate_visibility,
)

router = APIRouter(prefix="/v1")
_repository: AccessRepository | None = None
_repository_lock = RLock()


def repository() -> AccessRepository:
    global _repository
    with _repository_lock:
        if _repository is None:
            _repository = AccessRepository()
    return _repository


def close_repository() -> None:
    global _repository
    with _repository_lock:
        if _repository is not None:
            _repository.close()
            _repository = None


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=1024)


class DepartmentInput(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    id: str | None = None
    name: str = Field(min_length=1, max_length=100)


class RoleInput(DepartmentInput):
    department_ids: list[str] = Field(default_factory=list, max_length=200)
    capabilities: list[str] = Field(default_factory=list, max_length=50)


class UserInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str | None = None
    email: EmailStr
    password: str | None = Field(default=None, min_length=12, max_length=1024)
    department_id: str | None = None
    role_ids: list[str] = Field(default_factory=list, max_length=100)
    admin: bool = False
    active: bool = True


@router.post("/auth/login")
def login(body: LoginRequest, response: Response) -> dict:
    try:
        token, csrf = repository().login(str(body.email), body.password)
    except (KeyError, Neo4jError, ServiceUnavailable) as error:
        raise HTTPException(503, "Authentication service unavailable") from error
    response.set_cookie(
        "knowledge_session",
        token,
        httponly=True,
        secure=os.getenv("AUTH_COOKIE_SECURE", "true").lower() != "false",
        samesite="strict",
        max_age=28800,
        path="/",
    )
    response.headers["Cache-Control"] = "no-store"
    return {"csrf_token": csrf}


@router.post("/auth/logout", status_code=204)
def logout(request: Request, response: Response) -> None:
    repository().logout(request.cookies.get("knowledge_session", ""))
    response.delete_cookie("knowledge_session", path="/")


@router.get("/auth/me")
def me(request: Request) -> dict:
    user = principal()
    return {
        "id": user.user_id,
        "email": user.email,
        "org_id": user.org_id,
        "department_id": user.department_id,
        "department_ids": list(user.departments),
        "admin": user.admin,
        "capabilities": sorted(user.capabilities),
        "csrf_token": request.state.csrf_token,
    }


@router.get("/departments")
def departments() -> list[dict]:
    user = principal()
    return [
        item
        for item in context().repository.departments(user.org_id)
        if user.admin or item["id"] in user.departments
    ]


@router.get("/settings")
def settings() -> dict:
    require("manage_settings")
    return context().repository.settings(principal().org_id)


def save(kind: str, body: BaseModel) -> dict:
    require("manage_settings")
    user = principal()
    # Only an organization administrator can grant admin or settings authority.
    data = body.model_dump()
    if not user.admin:
        raise HTTPException(
            403,
            "Organization administrator access is required to change identity settings",
        )
    try:
        item_id = context().repository.save_setting(
            kind, user.org_id, data, user.user_id
        )
    except ConstraintError as error:
        raise HTTPException(409, "That email or name is already in use") from error
    return {"id": item_id}


@router.put("/settings/departments")
def save_department(body: DepartmentInput) -> dict:
    return save("departments", body)


@router.put("/settings/roles")
def save_role(body: RoleInput) -> dict:
    return save("roles", body)


@router.put("/settings/users")
def save_user(body: UserInput) -> dict:
    return save("users", body)


class SecurityMiddleware:
    """Keep context alive through the complete ASGI response, including streams."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or not scope["path"].startswith("/v1/"):
            await self.app(scope, receive, send)
            return
        request = StarletteRequest(scope, receive)
        token = None
        try:
            if request.method not in {"GET", "HEAD", "OPTIONS"}:
                origin = request.headers.get("origin")
                local_demo_mode = os.getenv(
                    "LOCAL_DEMO_MODE", "false"
                ).strip().casefold() in {
                    "1",
                    "true",
                    "yes",
                    "on",
                }
                if not local_demo_mode and (
                    request.headers.get("sec-fetch-site") == "cross-site"
                    or (
                        origin
                        and origin.rstrip("/") != str(request.base_url).rstrip("/")
                    )
                ):
                    raise HTTPException(403, "Cross-origin writes are not allowed")
            if scope["path"] != "/v1/auth/login":
                session_token = request.cookies.get("knowledge_session")
                if not session_token:
                    raise HTTPException(401, "Sign in to continue")
                access_repository = await run_in_threadpool(repository)
                result = await run_in_threadpool(
                    access_repository.authenticate, session_token
                )
                if result is None:
                    raise HTTPException(401, "Sign in to continue")
                user, csrf = result
                if request.method not in {
                    "GET",
                    "HEAD",
                    "OPTIONS",
                } and not secrets.compare_digest(
                    request.headers.get("x-csrf-token", ""), csrf
                ):
                    raise HTTPException(
                        403, "Invalid CSRF token. Refresh the page and try again"
                    )
                request.state.csrf_token = csrf
                token = current_access.set(AccessContext(user, access_repository))
        except HTTPException as error:
            await JSONResponse(
                {"detail": error.detail},
                status_code=error.status_code,
                headers={"Cache-Control": "no-store"},
            )(scope, receive, send)
            return
        except Exception:
            await JSONResponse(
                {"detail": "Authentication service unavailable"},
                status_code=503,
                headers={"Cache-Control": "no-store"},
            )(scope, receive, send)
            return

        async def no_cache(message):
            if message["type"] == "http.response.start":
                message["headers"] = [
                    (k, v)
                    for k, v in message.get("headers", [])
                    if k.lower() != b"cache-control"
                ] + [(b"cache-control", b"no-store")]
            await send(message)

        try:
            await self.app(scope, receive, no_cache)
        finally:
            if token is not None:
                current_access.reset(token)


class DocumentAccessInput(BaseModel):
    visibility: Literal["personal", "department", "organization"]
    department_id: str | None = None


@router.get("/settings/documents")
def document_settings() -> list[dict]:
    require("manage_settings")
    user = principal()
    return context().repository.rows(
        "MATCH (r:AccessResource {org_id:$org,active:true}) "
        "WHERE r.visibility <> 'personal' OR r.owner_id=$owner "
        "RETURN r.id AS id,r.path AS path,r.visibility AS visibility,r.department_id AS department_id ORDER BY path",
        org=user.org_id,
        owner=user.user_id,
    )


@router.put("/settings/documents/{resource_id}")
def save_document_access(resource_id: str, body: DocumentAccessInput) -> dict:
    require("manage_settings")
    require_resource(resource_id)
    validate_visibility(body.visibility, body.department_id)
    context().repository.update_resource_access(
        principal(), resource_id, body.visibility, body.department_id
    )
    return {"id": resource_id}
