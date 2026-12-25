import json
import os
from typing import Any

from langchain_openai import ChatOpenAI

HUGGING_FACE_PROVIDERS = {
    "hf",
    "huggingface",
    "hugging-face",
    "huggingface-inference",
}
HUGGING_FACE_VLLM_PROVIDERS = {"vllm", "hf-vllm", "huggingface-vllm"}
DEFAULT_HF_INFERENCE_BASE_URL = "https://router.huggingface.co/v1"


def configured_chat_models(value: str) -> list[str]:
    """Accept a model name or an ordered JSON array of model names."""
    value = value.strip()
    if not value.startswith("["):
        return [value]
    try:
        models = json.loads(value)
    except json.JSONDecodeError as error:
        raise ValueError("CHAT_MODEL must be a model name or a JSON array") from error
    if (
        not isinstance(models, list)
        or not models
        or any(not isinstance(item, str) or not item.strip() for item in models)
    ):
        raise ValueError("CHAT_MODEL must be a nonempty JSON array of model names")
    return [item.strip() for item in models]


def build_chat_model(
    *,
    streaming: bool = False,
    timeout_seconds: float | None = None,
    max_tokens: int | None = None,
    max_retries: int = 1,
    extra_body: dict[str, Any] | None = None,
) -> ChatOpenAI:
    """Build the generation model independently from the embedding provider.

    The chat endpoint may be Ollama, MLX-LM, vLLM, Hugging Face Inference
    Providers, or any other OpenAI-compatible server. Embeddings remain
    independently configured through OLLAMA_EMBED_BASE_URL.

    Hugging Face Inference Providers use HF_MODEL_ID and HF_TOKEN. A
    self-hosted vLLM deployment can also use HF_MODEL_ID, while CHAT_BASE_URL
    and CHAT_API_KEY point at the vLLM server. CHAT_MODEL may override the Hub
    ID when the server exposes a custom served-model name.
    """
    provider = os.getenv("CHAT_MODEL_PROVIDER", "").strip().casefold()

    if provider in HUGGING_FACE_PROVIDERS:
        base_url = (
            os.getenv("HF_INFERENCE_BASE_URL")
            or os.getenv("CHAT_BASE_URL")
            or DEFAULT_HF_INFERENCE_BASE_URL
        )
        model = os.getenv("HF_MODEL_ID") or os.getenv("CHAT_MODEL")
        api_key = os.getenv("HF_TOKEN") or os.getenv("CHAT_API_KEY")
        if not api_key:
            raise RuntimeError(
                "Set HF_TOKEN (or CHAT_API_KEY) when using Hugging Face "
                "Inference Providers."
            )
    else:
        base_url = os.getenv("CHAT_BASE_URL") or os.getenv("OLLAMA_BASE_URL")
        model = os.getenv("CHAT_MODEL")
        if not model and provider in HUGGING_FACE_VLLM_PROVIDERS:
            model = os.getenv("HF_MODEL_ID")
        model = model or os.getenv("DOCUMENT_INGESTION_MODEL")
        api_key = os.getenv("CHAT_API_KEY") or os.getenv("OLLAMA_API_KEY", "local")

    if not base_url or not model:
        raise RuntimeError(
            "Set CHAT_BASE_URL and CHAT_MODEL/HF_MODEL_ID (or the legacy "
            "OLLAMA_BASE_URL and DOCUMENT_INGESTION_MODEL settings) before "
            "generating answers."
        )

    models = configured_chat_models(model)
    if len(models) > 1 and "openrouter.ai" not in base_url.casefold():
        raise ValueError(
            "CHAT_MODEL fallback arrays require an OpenRouter CHAT_BASE_URL"
        )
    model = models[0]
    request_extra_body: dict[str, Any] = dict(extra_body or {})
    if len(models) > 1:
        request_extra_body["models"] = models[1:]
    if adapter_path := os.getenv("CHAT_ADAPTER_PATH"):
        request_extra_body["adapters"] = adapter_path
    if "ollama" in provider:
        if keep_alive := os.getenv("OLLAMA_KEEP_ALIVE"):
            request_extra_body["keep_alive"] = keep_alive

    return ChatOpenAI(
        model=model,
        base_url=base_url,
        api_key=api_key,
        temperature=0.2,
        streaming=streaming,
        timeout=(
            timeout_seconds
            if timeout_seconds is not None
            else float(os.getenv("RAG_MODEL_TIMEOUT_SECONDS", "120"))
        ),
        max_tokens=max_tokens,
        max_retries=max_retries,
        extra_body=request_extra_body or None,
    )
