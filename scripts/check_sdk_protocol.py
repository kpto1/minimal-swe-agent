"""Exercise the installed OpenAI SDK through an offline HTTP transport.

Run from the repository: python scripts/check_sdk_protocol.py
No network connection, API key, model inference, or Docker is used.
"""

from importlib.metadata import version
import json
from pathlib import Path
import sys
import unittest

import openai
from openai import OpenAI

# Current SDK releases use httpx2; older supported releases use httpx.
# Follow the SDK's exported client capability, even when both are installed.
if hasattr(openai, "DefaultHttpx2Client"):
    import httpx2 as httpx
else:
    import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from swe_agent.models import OpenAIModel
from swe_agent.deepseek import DeepSeekModel


class SDKProtocolTests(unittest.TestCase):
    def test_deepseek_serializes_multiple_tool_results(self):
        requests = []
        def reply(request):
            self.assertEqual(request.url.host, "example.invalid")
            self.assertEqual(request.url.path, "/chat/completions")
            requests.append(json.loads(request.content))
            return httpx.Response(200, json={
                "id": "offline-deepseek", "object": "chat.completion", "created": 0, "model": "offline",
                "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
                    "role": "assistant", "content": None, "tool_calls": [
                        {"id": "call-a", "type": "function", "function": {"name": "list_files", "arguments": "{}"}},
                        {"id": "call-b", "type": "function", "function": {"name": "run_tests", "arguments": "{}"}}
                    ]}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
            })
        with OpenAI(api_key="offline-not-a-key", base_url="https://example.invalid",
                    max_retries=0, http_client=httpx.Client(transport=httpx.MockTransport(reply))) as client:
            model = DeepSeekModel("offline", client=client)
            first = model.next([{"role": "user", "content": "test"}], 10)
            second = model.next([{"type": "function_call_output", "call_id": "call-a", "output": "{}"}], 10)
            self.assertEqual(len(requests), 1)
            model.next([{"type": "function_call_output", "call_id": "call-b", "output": "{}"}], 10)
        self.assertEqual(first["usage"]["total_tokens"], 15)
        self.assertEqual(second["usage"]["total_tokens"], 0)
        self.assertEqual([m["tool_call_id"] for m in requests[1]["messages"] if m["role"] == "tool"], ["call-a", "call-b"])
        self.assertEqual(requests[0]["thinking"]["type"], "disabled")
        self.assertEqual(len(requests[0]["tools"]), 6)

    def test_two_turns_preserve_reasoning_tool_calls_and_results(self):
        requests = []

        def reply(request):
            self.assertEqual(request.url.host, "example.invalid")
            self.assertEqual(request.url.path, "/v1/responses")
            body = json.loads(request.content)
            requests.append(body)
            number = len(requests)
            return httpx.Response(200, json={
                "id": f"resp_offline_{number}", "object": "response",
                "created_at": 0, "status": "completed", "model": "offline-test",
                "error": None, "incomplete_details": None,
                "output": [
                    {"id": f"rs_{number}", "type": "reasoning", "summary": [],
                     "encrypted_content": f"opaque-state-{number}"},
                    {"id": f"fc_{number}", "type": "function_call", "status": "completed",
                     "name": "list_files", "call_id": f"call_{number}", "arguments": "{}"},
                ],
                "usage": {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15,
                          "input_tokens_details": {"cached_tokens": 0},
                          "output_tokens_details": {"reasoning_tokens": 2}},
                "parallel_tool_calls": False, "tool_choice": "required", "tools": [],
            })

        # This transport handles every HTTP request in memory; there is no socket.
        with OpenAI(api_key="offline-test-not-a-real-key", base_url="https://example.invalid/v1",
                    max_retries=0, http_client=httpx.Client(transport=httpx.MockTransport(reply))) as client:
            model = OpenAIModel("offline-test", client=client)
            first = model.next([{"role": "user", "content": "List the example files."}], 15)
            feedback = {"type": "function_call_output", "call_id": "call_1",
                        "output": json.dumps({"ok": True, "files": ["README.md"]})}
            second = model.next([feedback], 10)

        self.assertEqual(len(requests), 2)
        self.assertEqual(first["usage"]["total_tokens"], 15)
        self.assertEqual(second["items"][1]["call_id"], "call_2")
        history = requests[1]["input"]
        self.assertEqual(len(history), 4)
        self.assertEqual(history[1]["type"], "reasoning")
        self.assertEqual(history[1]["encrypted_content"], "opaque-state-1")
        self.assertEqual(history[2]["call_id"], "call_1")
        self.assertEqual(history[2]["arguments"], "{}")
        self.assertEqual(history[3], feedback)
        for request in requests:
            self.assertFalse(request["store"])
            self.assertFalse(request["parallel_tool_calls"])
            self.assertEqual(request["tool_choice"], "required")
            self.assertIn("reasoning.encrypted_content", request["include"])
            self.assertEqual(len(request["tools"]), 6)
            for tool in request["tools"]:
                self.assertEqual(tool["type"], "function")
                self.assertTrue(tool["strict"])
                self.assertFalse(tool["parameters"]["additionalProperties"])


if __name__ == "__main__":
    print(f"Offline SDK protocol check: openai {version('openai')}", flush=True)
    unittest.main(verbosity=2)

