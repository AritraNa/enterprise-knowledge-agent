"""Workflow for policy grounded response drafts."""

import re
import os
from typing import Iterator

from app.retrieval.feedback_vector_store import FeedbackVectorStore
from app.retrieval.policy_vector_store import PolicyVectorStore
from app.workflows.chat_model import build_chat_model
from app.workflows.draft_store import DraftStore


class ResponseDraftingWorkflow:
    def __init__(
        self, store: DraftStore, policy_store: PolicyVectorStore,
        feedback_store: FeedbackVectorStore, chat_model=None,
    ) -> None:
        self.store = store
        self.policy_store = policy_store
        self.feedback_store = feedback_store
        self.chat_model = chat_model

    def draft(self, query: str, filters: dict | None = None) -> dict:
        for event in self.stream(query, filters):
            if event["type"] == "done":
                return event["draft"]
        raise RuntimeError("Draft stream ended without a result")

    def stream(self, query: str, filters: dict | None = None) -> Iterator[dict]:
        evidence = self.policy_store.search_with_scores(
            query, 5, {"status": "active", **(filters or {})}
        )
        minimum_score = float(os.getenv("RAG_MIN_SIMILARITY_SCORE", "0.4"))
        evidence = [(document, score) for document, score in evidence if score >= minimum_score]
        if not evidence:
            body = "No relevant active policy evidence was found. A reviewer must draft this response."
            yield {"type": "token", "text": body}
            draft = self.store.add_draft(
                kind="response", template_id=None, query_text=query,
                body=body,
                citations=[], needs_review=True,
            )
            yield {"type": "done", "draft": draft}
            return
        citations = [
            {"citation_id": number, "source_document": document.metadata.get("source_document", "Unknown"),
             "section": document.metadata.get("section", "Document"),
             "page": document.metadata.get("page")}
            for number, (document, _) in enumerate(evidence, start=1)
        ]
        evidence_text = "\n\n".join(
            f"[{number}] {document.metadata.get('source_document', 'Unknown')} | "
            f"{document.metadata.get('section', 'Document')}\n{document.page_content[:2500]}"
            for number, (document, _) in enumerate(evidence, start=1)
        )
        guidance = [
            item for item in self.feedback_store.search(query)
            if (record := self.store.feedback(item["id"])) and record["status"] == "approved"
        ]
        guidance_text = "\n".join(
            f"- {item['correction']} (reason: {item['reason']})" for item in guidance
        ) or "None"
        model = self.chat_model or build_chat_model(streaming=True, max_tokens=1000)
        messages = [
            ("system", "Draft a concise response to the user's query. Use only the active "
             "policy evidence for factual claims. Cite each policy claim with [number]. "
             "Approved feedback may guide wording or format, but is not policy evidence. "
             "If sources conflict or are insufficient, state the uncertainty and request "
             "human review. Never claim legal compliance or invent policy requirements."),
            ("human", f"Query: {query}\n\nActive policy evidence:\n{evidence_text}"
             f"\n\nApproved style feedback:\n{guidance_text}"),
        ]
        parts = []
        for chunk in model.stream(messages):
            content = getattr(chunk, "content", "") or ""
            if not isinstance(content, str):
                continue
            if content:
                parts.append(content)
                yield {"type": "token", "text": content}
        body = "".join(parts).strip()
        if not body:
            raise RuntimeError("The response model returned an empty draft")
        cited = {int(value) for value in re.findall(r"\[(\d+)\]", body)}
        used = [item for item in citations if item["citation_id"] in cited]
        if not used:
            body = "The draft did not cite active policy evidence. A reviewer must draft this response."
        # Every generated response requires human review; missing citations are
        # additionally visible because the returned citation list is empty.
        draft = self.store.add_draft(
            kind="response", template_id=None, query_text=query,
            body=body, citations=used, needs_review=True,
        )
        yield {"type": "done", "draft": draft}
