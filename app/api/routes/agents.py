"""Agents API routes."""
import json
import logging

from fastapi import APIRouter, HTTPException, status

from app.agents.actions import AGENT_TOOL_SCHEMAS
from app.api import mappers
from app.api.models import (
    AgentActionRequest,
    AgentApprovalRequest,
    AgentRunRequest,
    PolicyCompareRequest,
)
from app.api.resources import services
from app.api.routes import policies as policy_routes
from app.security.access import principal, require
from app.workflows.chat_model import build_chat_model

logger = logging.getLogger(__name__)
router = APIRouter()


@router.post("/v1/agent/actions")
def create_agent_action(request: AgentActionRequest) -> dict:
    try:
        action = services._agent_actions.create(
            request.tool, request.arguments, principal().user_id
        )
        if action["status"] == "approved":
            action = _execute_agent_action(action)
        return action
    except (KeyError, TypeError, ValueError) as error:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(error)
        ) from error


@router.post("/v1/agent/run")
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
            action = services._agent_actions.create(
                str(call["name"]), dict(call.get("args") or {}), principal().user_id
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


@router.get("/v1/agent/actions")
def list_agent_actions(
    limit: int = 100,
) -> list[dict]:
    require("approve_actions")
    return services._agent_actions.list(limit)


@router.post("/v1/agent/actions/{action_id}/approve")
def approve_agent_action(
    action_id: str,
    request: AgentApprovalRequest,
) -> dict:
    require("approve_actions")
    try:
        action = services._agent_actions.approve(action_id, principal().user_id)
        return _execute_agent_action(action)
    except KeyError as error:
        raise HTTPException(
            status_code=404, detail="Agent action not found."
        ) from error
    except ValueError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error


def _execute_agent_action(action: dict) -> dict:
    tool = action["tool"]
    arguments = action["arguments"]
    try:
        if tool == "search_policies":
            query = str(arguments["query"]).strip()
            limit = max(1, min(int(arguments.get("limit", 5)), 20))
            filters = arguments.get("filters") or {"status": "active"}
            result = [
                mappers._policy_search_result(document, score).model_dump()
                for document, score in services._policy_vector_store.search_with_scores(
                    query, limit, filters=filters
                )
            ]
        elif tool == "search_employees":
            query = str(arguments["query"]).strip()
            limit = max(1, min(int(arguments.get("limit", 5)), 20))
            result = [
                mappers._employee_search_result(document, score).model_dump()
                for document, score in services._employee_vector_store.search_with_scores(
                    query,
                    limit,
                    filters=arguments.get("filters") or {},
                    include_sensitive=False,
                )
            ]
        elif tool == "list_policy_uploads":
            result = [item.model_dump() for item in policy_routes.list_policy_uploads()]
        elif tool == "compare_policy_versions":
            comparison = policy_routes.compare_policy_versions(
                PolicyCompareRequest.model_validate(arguments)
            )
            result = comparison.model_dump()
        elif tool == "delete_policy_upload":
            upload_id = str(arguments["upload_id"])
            result = policy_routes.delete_policy_upload(upload_id).model_dump()
        else:
            raise ValueError(f"Unsupported agent tool: {tool}")
        return services._agent_actions.complete(action["id"], result)
    except Exception as error:
        services._agent_actions.fail(action["id"], str(error))
        raise


