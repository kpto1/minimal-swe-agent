from types import SimpleNamespace
import unittest

from swe_agent.models import OpenAIModel


class Item:
    def __init__(self, content):
        self.content = content

    def model_dump(self, **kwargs):
        return self.content


class ModelProtocolTests(unittest.TestCase):
    def test_preserves_reasoning_calls_results_and_request_settings(self):
        recorded = []
        reasoning = Item({"type": "reasoning", "encrypted_content": "opaque-test-value"})
        call = Item({"type": "function_call", "name": "list_files", "call_id": "call-1", "arguments": "{}"})

        def create(**kwargs):
            recorded.append({**kwargs, "input": list(kwargs["input"])})
            return SimpleNamespace(output=[reasoning, call], usage=Item({"total_tokens": 12}),
                                   id="response-test", status="completed")

        adapter = OpenAIModel("test-model", client=SimpleNamespace(responses=SimpleNamespace(create=create)))
        adapter.next([{"role": "user", "content": "task"}], 20)
        result = {"type": "function_call_output", "call_id": "call-1", "output": "{}"}
        adapter.next([result], 10)
        self.assertIs(recorded[1]["input"][1], reasoning)
        self.assertIs(recorded[1]["input"][2], call)
        self.assertEqual(recorded[1]["input"][3], result)
        self.assertFalse(recorded[0]["parallel_tool_calls"])
        self.assertFalse(recorded[0]["store"])
        self.assertEqual(recorded[1]["timeout"], 10)


if __name__ == "__main__":
    unittest.main()
