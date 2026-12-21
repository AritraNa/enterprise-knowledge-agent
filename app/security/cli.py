"""Explicit login context for command-line retrieval and migration tools."""
from contextlib import contextmanager
from getpass import getpass

from app.graph.access_repository import AccessRepository
from app.security.access import AccessContext, current_access


@contextmanager
def signed_in(email: str):
    repository = AccessRepository()
    session_token = None
    context_token = None
    try:
        session_token, _ = repository.login(email, getpass("Password: "))
        user, _ = repository.authenticate(session_token)
        context_token = current_access.set(AccessContext(user, repository))
        yield repository
    finally:
        if context_token is not None:
            current_access.reset(context_token)
        if session_token:
            repository.logout(session_token)
        repository.close()
