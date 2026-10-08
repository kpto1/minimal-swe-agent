"""Model adapters. ScriptedModel is a fixed demonstration, NOT an AI."""

from __future__ import annotations

import json

from .prompts import SYSTEM_PROMPT
from .tools import TOOL_SCHEMAS


class OpenAIModel:
    kind = "real_model"

    def __init__(self, model: str, max_output_tokens: int = 4096, client=None):
        if client is None:
            try:
                from openai import OpenAI
            except ImportError as exc:
                raise RuntimeError("Install dependencies with: python -m pip install -r requirements.txt") from exc
            client = OpenAI(max_retries=0, timeout=60)
        self.client = client
        self.model = model
        self.max_output_tokens = max_output_tokens
        self.history = []

    def next(self, pending: list[dict], remaining_seconds: float) -> dict:
        self.history.extend(pending)
        response = self.client.responses.create(
            model=self.model,
            instructions=SYSTEM_PROMPT,
            input=self.history,
            tools=TOOL_SCHEMAS,
            tool_choice="required",
            parallel_tool_calls=False,
            max_output_tokens=self.max_output_tokens,
            store=False,
            include=["reasoning.encrypted_content"],
            timeout=max(0.1, min(60.0, remaining_seconds)),
        )
        # Preserve EVERY output item, including reasoning items and call IDs.
        self.history.extend(response.output)
        return {
            "items": [item.model_dump(mode="json") for item in response.output],
            "usage": response.usage.model_dump(mode="json") if response.usage else {},
            "response_id": response.id,
            "status": response.status,
        }


class ScriptedModel:
    """Predetermined requests, useful for checking tools and Docker without API cost."""

    kind = "scripted_demo"
    model = "fixed-script-not-an-ai"

    def __init__(self):
        self.index = 0
        self.actions = [
            ("list_files", {}),
            ("read_file", {"path": "README.md", "start_line": 1, "end_line": 100}),
            ("read_file", {"path": "src/slugify.py", "start_line": 1, "end_line": 100}),
            ("run_tests", {}),
            ("replace_text", {
                "path": "src/slugify.py",
                "old": '    return text.lower().replace(" ", "-")',
                "new": '    import re\n\n    return re.sub(r"[\\s_-]+", "-", text.lower()).strip("-")',
            }),
            ("run_tests", {}),
            ("finish", {"summary": "Scripted demonstration: normalize separator runs and trim boundaries."}),
        ]

    def next(self, pending: list[dict], remaining_seconds: float) -> dict:
        if self.index >= len(self.actions):
            raise RuntimeError("Script ended; inspect the failed validation report")
        name, args = self.actions[self.index]
        self.index += 1
        return {
            "items": [{"type": "function_call", "name": name,
                       "call_id": f"script-{self.index}", "arguments": json.dumps(args)}],
            "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
            "response_id": f"script-{self.index}", "status": "completed",
        }
