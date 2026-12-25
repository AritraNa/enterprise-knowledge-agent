"""Chat API routes."""
import logging
from typing import Literal

from fastapi import APIRouter

from app.api.models import ChatSessionResponse
from app.api.resources import services

logger = logging.getLogger(__name__)
router = APIRouter()


@router.get(
    "/v1/chat/sessions/{collection}/{session_id}",
    response_model=ChatSessionResponse,
)
def get_chat_session(
    collection: Literal["policies", "employees", "compliance"], session_id: str
) -> ChatSessionResponse:
    document = (
        services._chat_sessions.document("compliance", session_id)
        if collection == "compliance"
        else None
    )
    return ChatSessionResponse(
        collection=collection,
        session_id=session_id,
        turns=services._chat_sessions.turns(collection, session_id),
        document_name=document["original_name"] if document else None,
    )


@router.delete("/v1/chat/sessions/{collection}/{session_id}", status_code=204)
def clear_chat_session(
    collection: Literal["policies", "employees", "compliance"], session_id: str
) -> None:
    services._chat_sessions.clear(collection, session_id)


