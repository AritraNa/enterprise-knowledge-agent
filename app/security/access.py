"""Request-scoped identity. Never derive authorization from query filters."""
from contextvars import ContextVar
from dataclasses import dataclass, field
from hashlib import sha256
from typing import Any

from fastapi import HTTPException

CAPABILITIES = frozenset({
    "upload_shared", "delete_shared", "review_feedback",
    "view_compensation", "manage_employees", "view_observability", "approve_actions",
})


@dataclass(frozen=True)
class Principal:
    user_id: str
    org_id: str
    email: str
    department_id: str | None
    departments: tuple[str, ...]
    capabilities: frozenset[str]
    admin: bool = False
    epoch: int = 0

    def can(self, capability: str) -> bool:
        return self.admin or capability in self.capabilities


@dataclass(frozen=True)
class AccessContext:
    principal: Principal
    repository: Any
    sources: set[str] = field(default_factory=set)


current_access: ContextVar[AccessContext | None] = ContextVar("current_access", default=None)


def context() -> AccessContext:
    value = current_access.get()
    if value is None:
        raise HTTPException(401, "Sign in to continue")
    return value


def principal() -> Principal:
    return context().principal


def require(capability: str) -> None:
    if not principal().can(capability):
        raise HTTPException(403, "Your role does not permit this action")


def scope_key() -> str:
    """Stable organization/user namespace; source access is checked separately."""
    user = principal()
    return sha256(f"{user.org_id}:{user.user_id}:{user.epoch}".encode()).hexdigest()


def readable(resource: dict | None, user: Principal) -> bool:
    if not resource or resource.get("org_id") != user.org_id or not resource.get("active", False):
        return False
    visibility = resource.get("visibility")
    if visibility == "personal":
        return resource.get("owner_id") == user.user_id
    if visibility == "organization":
        return True
    return visibility == "department" and (user.admin or resource.get("department_id") in user.departments)


def can_read(resource_id: str) -> bool:
    access = context()
    allowed = readable(access.repository.resource(resource_id), access.principal)
    if allowed:
        access.sources.add(resource_id)
    return allowed


def require_resource(resource_id: str, *, delete: bool = False) -> dict:
    access = context()
    resource = access.repository.resource(resource_id)
    if not readable(resource, access.principal):
        raise HTTPException(404, "Document not found")
    if delete and resource["visibility"] != "personal":
        require("delete_shared")
    if not delete:
        access.sources.add(resource_id)
    return resource


def record_source(resource_id: str | None) -> None:
    access = current_access.get()
    if access and resource_id:
        access.sources.add(resource_id)


def record_capability(capability: str) -> None:
    context().sources.add("capability:" + capability)


def source_dependencies() -> list[str]:
    return sorted(context().sources)


def dependencies_readable(sources: list[str] | None) -> bool:
    if sources is None:
        return False  # Legacy derived content has no trustworthy provenance.
    access = context()
    for source in sources:
        if source.startswith("capability:"):
            if not access.principal.can(source.removeprefix("capability:")):
                return False
        elif not readable(access.repository.resource(source), access.principal):
            return False
    access.sources.update(sources)
    return True


def validate_visibility(visibility: str, department_id: str | None) -> None:
    access = context()
    if visibility not in {"personal", "department", "organization"}:
        raise HTTPException(422, "Choose personal, department, or organization visibility")
    if visibility != "personal":
        require("upload_shared")
    if visibility == "department":
        if not department_id or not access.repository.department_exists(access.principal.org_id, department_id):
            raise HTTPException(422, "Select a department in your organization")
        if not access.principal.admin and department_id not in access.principal.departments:
            raise HTTPException(403, "Your role cannot publish to this department")
    elif department_id:
        raise HTTPException(422, "Department is only valid for department visibility")


def query_parameters() -> dict:
    value = current_access.get()
    user = value.principal if value else None
    return {
        "access_org": user.org_id if user else "",
        "access_user": user.user_id if user else "",
        "access_departments": list(user.departments) if user else [],
        "access_admin": user.admin if user else False,
    }


def resource_predicate(resource_expression: str) -> str:
    """Expression is developer-owned Cypher, never user input."""
    return f"""EXISTS {{ MATCH (acl:AccessResource {{id: {resource_expression}}})
        WHERE acl.org_id = $access_org AND acl.active = true AND (
          (acl.visibility = 'personal' AND acl.owner_id = $access_user) OR
          acl.visibility = 'organization' OR
          (acl.visibility = 'department' AND ($access_admin OR acl.department_id IN $access_departments))
        ) }}"""


def employee_predicate() -> str:
    # Multiple uploads can contain the same employee with different ACLs. Select
    # the newest *authorized* record, preserving private sources and headcounts.
    newer_access = resource_predicate("newer.resource_id")
    return (
        "employee.org_id = $access_org AND "
        "($access_admin OR employee.department_id IN $access_departments) AND "
        + resource_predicate("employee.resource_id")
        + " AND NOT EXISTS { MATCH (newer:Employee {logical_id: employee.logical_id}) "
        "WHERE newer.org_id = $access_org AND "
        "($access_admin OR newer.department_id IN $access_departments) AND "
        + newer_access
        + " AND (newer.ingested_at > employee.ingested_at OR "
        "(newer.ingested_at = employee.ingested_at AND newer.id > employee.id)) }"
    )
