"""Lazy application resources with one owner for startup and shutdown."""
from collections.abc import Callable
from pathlib import Path
from threading import RLock
from typing import Generic, TypeVar

from app.agents.actions import AgentActionStore
from app.api.access import close_repository
from app.observability.metrics import MetricsStore
from app.retrieval.employee_vector_store import EmployeeVectorStore
from app.retrieval.feedback_vector_store import FeedbackVectorStore
from app.retrieval.policy_vector_store import PolicyVectorStore
from app.workflows.chat_sessions import ChatSessionStore
from app.workflows.compliance_review import ComplianceReviewWorkflow
from app.workflows.document_drafting import DocumentDraftingWorkflow
from app.workflows.document_generation import DocumentGenerationWorkflow
from app.workflows.draft_store import DraftStore
from app.workflows.employee_rag import EmployeeRAGWorkflow
from app.workflows.feedback_workflow import FeedbackWorkflow
from app.workflows.policy_comparison import PolicyVersionComparator
from app.workflows.policy_rag import PolicyRAGWorkflow
from app.workflows.response_drafting import ResponseDraftingWorkflow

T = TypeVar("T")
GENERATED_DOCUMENT_DIR = Path("data/uploads/generated")

class LazyResource(Generic[T]):
    """Create external resources on first use instead of during module import."""

    def __init__(self, factory: Callable[[], T]) -> None:
        self._factory = factory
        self._value: T | None = None
        self._lock = RLock()

    def get(self) -> T:
        if self._value is None:
            with self._lock:
                if self._value is None:
                    self._value = self._factory()
        return self._value

    def close(self) -> None:
        with self._lock:
            if self._value is None:
                return
            close = getattr(self._value, "close", None)
            if callable(close):
                close()
            else:
                driver = getattr(self._value, "driver", None)
                if driver is not None:
                    driver.close()
            self._value = None

    def __getattr__(self, name: str):
        return getattr(self.get(), name)


class ApiServices:
    """Own integrations; callers may replace an individual resource in tests."""

    def __init__(self) -> None:
        self._policy_vector_store = LazyResource(PolicyVectorStore)
        self._employee_vector_store = LazyResource(EmployeeVectorStore)
        self._policy_workflow = LazyResource(
            lambda: PolicyRAGWorkflow(vector_store=self._policy_vector_store.get())
        )
        self._employee_workflow = LazyResource(
            lambda: EmployeeRAGWorkflow(vector_store=self._employee_vector_store.get())
        )
        self._compliance_workflow = LazyResource(
            lambda: ComplianceReviewWorkflow(vector_store=self._policy_vector_store.get())
        )
        self._chat_sessions = LazyResource(ChatSessionStore)
        self._metrics = LazyResource(MetricsStore)
        self._agent_actions = LazyResource(AgentActionStore)
        self._draft_store = LazyResource(DraftStore)
        self._feedback_vector_store = LazyResource(FeedbackVectorStore)
        self._document_generation = LazyResource(
            lambda: DocumentGenerationWorkflow(self._draft_store.get(), GENERATED_DOCUMENT_DIR)
        )
        self._document_drafting = LazyResource(
            lambda: DocumentDraftingWorkflow(
                self._draft_store.get(),
                GENERATED_DOCUMENT_DIR,
                self._policy_vector_store.get(),
                self._employee_vector_store.get(),
            )
        )
        self._feedback_workflow = LazyResource(
            lambda: FeedbackWorkflow(self._draft_store.get(), self._feedback_vector_store.get())
        )
        self._response_drafting = LazyResource(
            lambda: ResponseDraftingWorkflow(
                self._draft_store.get(), self._policy_vector_store.get(), self._feedback_vector_store.get()
            )
        )
        self._policy_comparator = PolicyVersionComparator()


    def close(self) -> None:
        close_repository()
        for resource in (
            self._policy_vector_store, self._employee_vector_store,
            self._policy_workflow, self._employee_workflow,
            self._compliance_workflow, self._chat_sessions, self._metrics,
            self._agent_actions, self._draft_store, self._feedback_vector_store,
            self._document_generation, self._document_drafting,
            self._feedback_workflow, self._response_drafting,
        ):
            close = getattr(resource, "close", None)
            if callable(close):
                close()


services = ApiServices()
