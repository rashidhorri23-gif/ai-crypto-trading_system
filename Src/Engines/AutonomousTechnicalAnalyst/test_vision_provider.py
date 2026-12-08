"""Reliability tests for the OpenRouter vision fallback pipeline."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError

from . import vision_provider
from .config import Config


def _model(model_id, token_limit=None):
    return {
        "id": model_id,
        "supported_parameters": ["response_format"],
        "max_completion_tokens": token_limit,
    }


def _success_response(model_id):
    return {
        "model": model_id,
        "choices": [{
            "finish_reason": "stop",
            "message": {"content": '{"ok": true}'},
        }],
    }


class VisionProviderReliabilityTests(unittest.TestCase):
    def test_discovery_keeps_models_above_minimum_budget(self):
        model = {
            "id": "provider/vision-model:free",
            "name": "Vision Model",
            "architecture": {
                "input_modalities": ["text", "image"],
                "output_modalities": ["text"],
            },
            "pricing": {"prompt": "0", "completion": "0"},
            "supported_parameters": ["response_format"],
            "context_length": 24000,
            "top_provider": {"max_completion_tokens": 1800},
        }
        with patch.object(Config, "OPENROUTER_API_KEY", "test-key"), patch.object(
            Config, "MIN_VISION_COMPLETION_TOKENS", 1200, create=True
        ), patch.object(
            Config, "MAX_VISION_OUTPUT_TOKENS", 3200
        ), patch.object(
            vision_provider, "_request_json", return_value={"data": [model]}
        ):
            result = vision_provider.discover_free_vision_models()

        self.assertEqual(result["status"], "success")
        self.assertEqual(len(result["models"]), 1)
        self.assertEqual(result["models"][0]["max_completion_tokens"], 1800)

    def test_provider_specific_token_limit_is_respected_and_network_retried(self):
        with tempfile.TemporaryDirectory() as directory:
            image_path = Path(directory) / "chart.png"
            image_path.write_bytes(b"test-image")
            responses = [URLError("temporary network issue"), _success_response("provider/model")]
            with patch.object(Config, "OPENROUTER_API_KEY", "test-key"), patch.object(
                Config, "MAX_VISION_OUTPUT_TOKENS", 3200
            ), patch.object(Config, "MAX_RETRIES", 1), patch.object(
                Config, "RETRY_BASE_SECONDS", 0
            ), patch.object(
                vision_provider, "build_vision_model_priority",
                return_value={"status": "success", "models": [_model("provider/model", 1800)]},
            ), patch.object(
                vision_provider, "_request_json", side_effect=responses
            ) as request_mock, patch.object(vision_provider.time, "sleep"):
                result = vision_provider.ask_openrouter_vision(
                    image_path, "Return compact JSON."
                )

        self.assertEqual(result["status"], "success")
        self.assertEqual(request_mock.call_count, 2)
        payload = request_mock.call_args.kwargs["payload"]
        self.assertEqual(payload["max_tokens"], 1800)

    def test_truncated_model_falls_through_to_next_model(self):
        with tempfile.TemporaryDirectory() as directory:
            image_path = Path(directory) / "chart.png"
            image_path.write_bytes(b"test-image")
            truncated = {
                "model": "provider/first",
                "choices": [{
                    "finish_reason": "length",
                    "message": {"content": '{"decision":'},
                }],
            }
            with patch.object(Config, "OPENROUTER_API_KEY", "test-key"), patch.object(
                vision_provider, "build_vision_model_priority",
                return_value={
                    "status": "success",
                    "models": [_model("provider/first"), _model("provider/second")],
                },
            ), patch.object(
                vision_provider, "_request_json",
                side_effect=[truncated, _success_response("provider/second")],
            ):
                result = vision_provider.ask_openrouter_vision(
                    image_path, "Return compact JSON."
                )

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["model"], "provider/second")


if __name__ == "__main__":
    unittest.main()
