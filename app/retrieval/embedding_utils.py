"""Embedding configuration kept independent from the chat-model endpoint."""

import os

from langchain_openai import OpenAIEmbeddings


def create_embeddings() -> OpenAIEmbeddings:
    """Create Ollama embeddings without inheriting the CHAT_* MLX settings."""
    base_url = os.getenv("OLLAMA_EMBED_BASE_URL")
    model = os.getenv("EMBEDDING_MODEL")
    if not base_url or not model:
        raise RuntimeError(
            "Set OLLAMA_EMBED_BASE_URL and EMBEDDING_MODEL before indexing or searching."
        )

    return OpenAIEmbeddings(
        model=model,
        base_url=base_url,
        api_key=os.getenv("OLLAMA_API_KEY", "ollama"),
        check_embedding_ctx_length=False,
    )
