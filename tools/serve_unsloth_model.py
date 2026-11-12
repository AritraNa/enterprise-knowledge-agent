"""Serve the local Unsloth Studio MLX adapter through an OpenAI-compatible API."""

import os
from pathlib import Path

from dotenv import load_dotenv
from huggingface_hub import snapshot_download


PROJECT_ROOT = Path(__file__).resolve().parents[1]


def required_path(name: str) -> Path:
    value = os.getenv(name)
    if not value:
        raise SystemExit(f"Missing {name} in {PROJECT_ROOT / '.env'}")
    path = Path(value).expanduser().resolve()
    if not path.exists():
        raise SystemExit(f"{name} does not exist: {path}")
    return path


def required_reference(name: str) -> str:
    """Accept either an existing local path or a Hugging Face repository ID."""
    value = os.getenv(name)
    if not value:
        raise SystemExit(f"Missing {name} in {PROJECT_ROOT / '.env'}")
    candidate = Path(value).expanduser()
    if candidate.exists():
        return str(candidate.resolve())
    if "/" not in value or value.startswith("/"):
        raise SystemExit(f"{name} is neither a local path nor a Hub repo ID: {value}")
    return value


def download_adapter() -> Path:
    repo_id = os.getenv("UNSLOTH_ADAPTER_REPO")
    if not repo_id:
        raise SystemExit(f"Missing UNSLOTH_ADAPTER_REPO in {PROJECT_ROOT / '.env'}")
    cache_value = os.getenv("UNSLOTH_ADAPTER_CACHE_PATH", "data/models/hf-adapter")
    cache_path = Path(cache_value).expanduser()
    if not cache_path.is_absolute():
        cache_path = PROJECT_ROOT / cache_path
    cache_path = cache_path.resolve()
    required_files = ("adapter_config.json", "adapters.safetensors")
    try:
        snapshot_download(
            repo_id=repo_id,
            local_dir=cache_path,
            token=os.getenv("HF_TOKEN") or None,
            allow_patterns=[
                "adapter_config.json",
                "adapters.safetensors",
                "chat_template.jinja",
                "tokenizer.json",
                "tokenizer_config.json",
            ],
        )
    except Exception as error:
        if not all((cache_path / name).is_file() for name in required_files):
            raise SystemExit(f"Unable to download adapter {repo_id}: {error}") from error
        print(f"Hub unavailable; using cached adapter from {cache_path}")
    if not all((cache_path / name).is_file() for name in required_files):
        raise SystemExit(f"Downloaded adapter is incomplete: {cache_path}")
    return cache_path


def main() -> None:
    load_dotenv(PROJECT_ROOT / ".env")
    server = required_path("UNSLOTH_MLX_SERVER")
    model = required_reference("UNSLOTH_BASE_MODEL")
    adapter = download_adapter()
    host = os.getenv("UNSLOTH_SERVER_HOST", "127.0.0.1")
    port = os.getenv("UNSLOTH_SERVER_PORT", "8080")

    arguments = [
        str(server),
        "--model",
        model,
        "--adapter-path",
        str(adapter),
        "--host",
        host,
        "--port",
        port,
        "--max-tokens",
        os.getenv("UNSLOTH_MAX_TOKENS", "384"),
        "--prompt-cache-size",
        os.getenv("UNSLOTH_PROMPT_CACHE_SIZE", "2"),
        "--prefill-step-size",
        os.getenv("UNSLOTH_PREFILL_STEP_SIZE", "2048"),
    ]
    os.execv(server, arguments)


if __name__ == "__main__":
    main()
