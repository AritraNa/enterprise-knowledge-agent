import os
import unittest
from unittest.mock import patch

from app.workflows.chat_model import build_chat_model


class ChatModelConfigurationTests(unittest.TestCase):
    def test_mlx_adapter_is_sent_without_ollama_options(self):
        environment = {
            "CHAT_MODEL_PROVIDER": "mlx",
            "CHAT_BASE_URL": "http://127.0.0.1:8080/v1",
            "CHAT_MODEL": "default_model",
            "CHAT_API_KEY": "local",
            "CHAT_ADAPTER_PATH": "/tmp/fine-tuned-adapter",
            "OLLAMA_KEEP_ALIVE": "30m",
        }
        with patch.dict(os.environ, environment, clear=True):
            model = build_chat_model(streaming=True)

        self.assertEqual(model.model_name, "default_model")
        self.assertEqual(str(model.root_client.base_url), "http://127.0.0.1:8080/v1/")
        self.assertEqual(
            model.extra_body,
            {"adapters": "/tmp/fine-tuned-adapter"},
        )
        self.assertTrue(model.streaming)

    def test_hugging_face_inference_provider_uses_hub_settings(self):
        environment = {
            "CHAT_MODEL_PROVIDER": "huggingface",
            "HF_MODEL_ID": "AritraNa/Llama-3.2-3B-Instruct-kn-ag-merged",
            "HF_TOKEN": "hf_test_token",
        }
        with patch.dict(os.environ, environment, clear=True):
            model = build_chat_model()

        self.assertEqual(
            model.model_name,
            "AritraNa/Llama-3.2-3B-Instruct-kn-ag-merged",
        )
        self.assertEqual(
            str(model.root_client.base_url),
            "https://router.huggingface.co/v1/",
        )
        self.assertEqual(model.openai_api_key.get_secret_value(), "hf_test_token")
        self.assertIsNone(model.extra_body)

    def test_hugging_face_inference_provider_requires_token(self):
        environment = {
            "CHAT_MODEL_PROVIDER": "hf",
            "HF_MODEL_ID": "AritraNa/Llama-3.2-3B-Instruct-kn-ag-merged",
        }
        with patch.dict(os.environ, environment, clear=True):
            with self.assertRaisesRegex(RuntimeError, "HF_TOKEN"):
                build_chat_model()

    def test_vllm_can_use_hugging_face_model_id(self):
        environment = {
            "CHAT_MODEL_PROVIDER": "vllm",
            "CHAT_BASE_URL": "http://model-server:8000/v1",
            "CHAT_API_KEY": "model-server-secret",
            "HF_MODEL_ID": "AritraNa/Llama-3.2-3B-Instruct-kn-ag-merged",
            "HF_TOKEN": "hf_download_token_must_not_be_sent_to_vllm",
        }
        with patch.dict(os.environ, environment, clear=True):
            model = build_chat_model(streaming=True)

        self.assertEqual(
            model.model_name,
            "AritraNa/Llama-3.2-3B-Instruct-kn-ag-merged",
        )
        self.assertEqual(
            str(model.root_client.base_url),
            "http://model-server:8000/v1/",
        )
        self.assertEqual(
            model.openai_api_key.get_secret_value(),
            "model-server-secret",
        )
        self.assertIsNone(model.extra_body)
        self.assertTrue(model.streaming)

    def test_request_can_override_timeout_and_output_limit(self):
        environment = {
            "CHAT_BASE_URL": "http://127.0.0.1:8080/v1",
            "CHAT_MODEL": "default_model",
            "RAG_MODEL_TIMEOUT_SECONDS": "120",
        }
        with patch.dict(os.environ, environment, clear=True):
            model = build_chat_model(
                timeout_seconds=300, max_tokens=768, max_retries=0
            )

        self.assertEqual(model.request_timeout, 300)
        self.assertEqual(model.max_tokens, 768)
        self.assertEqual(model.max_retries, 0)

    def test_openrouter_model_array_sets_ordered_fallbacks(self):
        environment = {
            "CHAT_BASE_URL": "https://openrouter.ai/api/v1",
            "CHAT_API_KEY": "test-key",
            "CHAT_MODEL": '["provider/first:free", "provider/second:free", "provider/third:free"]',
        }
        with patch.dict(os.environ, environment, clear=True):
            model = build_chat_model(streaming=True, extra_body={"reasoning": {"effort": "low"}})

        self.assertEqual(model.model_name, "provider/first:free")
        self.assertEqual(
            model.extra_body,
            {
                "reasoning": {"effort": "low"},
                "models": ["provider/second:free", "provider/third:free"],
            },
        )
        self.assertTrue(model.streaming)

    def test_model_array_requires_openrouter(self):
        environment = {
            "CHAT_BASE_URL": "http://model-server:8000/v1",
            "CHAT_MODEL": '["first", "second"]',
        }
        with patch.dict(os.environ, environment, clear=True):
            with self.assertRaisesRegex(ValueError, "OpenRouter"):
                build_chat_model()

    def test_model_array_rejects_empty_entries(self):
        environment = {
            "CHAT_BASE_URL": "https://openrouter.ai/api/v1",
            "CHAT_MODEL": '["first", ""]',
        }
        with patch.dict(os.environ, environment, clear=True):
            with self.assertRaisesRegex(ValueError, "nonempty JSON array"):
                build_chat_model()


if __name__ == "__main__":
    unittest.main()
