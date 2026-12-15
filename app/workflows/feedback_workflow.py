"""Workflow for registering and approving corrections to drafts."""

from app.retrieval.feedback_vector_store import FeedbackVectorStore
from app.workflows.draft_store import DraftStore


class FeedbackWorkflow:
    def __init__(self, store: DraftStore, vector_store: FeedbackVectorStore) -> None:
        self.store = store
        self.vector_store = vector_store

    def submit(self, draft_id: str, correction: str, reason: str) -> dict:
        if self.store.draft(draft_id) is None:
            raise KeyError("Draft not found")
        return self.store.add_feedback(draft_id, correction, reason)

    def approve(self, feedback_id: str) -> dict:
        feedback = self.store.feedback(feedback_id)
        if feedback is None:
            raise KeyError("Feedback not found")
        if feedback["status"] == "approved":
            return feedback
        draft = self.store.draft(feedback["draft_id"])
        if draft is None:
            raise KeyError("Draft not found")
        # Mark approval only after indexing succeeds. Retrying is idempotent.
        self.vector_store.approve(feedback, draft)
        return self.store.approve_feedback(feedback_id)
