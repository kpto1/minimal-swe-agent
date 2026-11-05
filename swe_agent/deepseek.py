"""DeepSeek Chat Completions adapter with the same controller contract."""
import os
from .prompts import SYSTEM_PROMPT
from .tools import TOOL_SCHEMAS


class DeepSeekModel:
    kind = "real_model"

    def __init__(self, model="deepseek-flash", client=None):
        if client is None:
            from openai import OpenAI
            client = OpenAI(api_key=os.environ.get("DEEPSEEK_API_KEY"),
                            base_url="https://api.deepseek.com", max_retries=0, timeout=60)
        self.client = client
        self.model = model
        self.pending_calls = []
        self.response_id = None
        self.history = [{"role": "system", "content": SYSTEM_PROMPT +
                         "\nCall exactly one tool per response. Use finish to complete the task."}]

    def next(self, pending, remaining_seconds):
        for item in pending:
            if item.get("type") == "function_call_output":
                self.history.append({"role": "tool", "tool_call_id": item["call_id"], "content": item["output"]})
            else:
                self.history.append(item)
        if self.pending_calls:
            # Preserve the provider's complete assistant message, but execute
            # each requested action through the controller's single-tool boundary.
            return {"status": "completed", "items": [self.pending_calls.pop(0)],
                    "usage": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0},
                    "response_id": self.response_id, "source": "queued_tool_call"}
        tools = [{"type": "function", "function": {k: v for k, v in t.items()
                                                  if k not in {"type", "strict"}}} for t in TOOL_SCHEMAS]
        response = self.client.chat.completions.create(
            model=self.model, messages=self.history, tools=tools,
            tool_choice="required", max_tokens=4096,
            extra_body={"thinking": {"type": "disabled"}},
            timeout=max(0.1, min(60.0, remaining_seconds)),
        )
        choice = response.choices[0]
        message = choice.message
        self.history.append(message.model_dump(exclude_none=True))
        calls = message.tool_calls or []
        usage = response.usage
        self.response_id = response.id
        self.pending_calls = [{"type": "function_call", "call_id": c.id, "name": c.function.name,
                               "arguments": c.function.arguments} for c in calls]
        items = [self.pending_calls.pop(0)] if self.pending_calls else []
        return {"status": "completed" if choice.finish_reason in {"stop", "tool_calls"} else "incomplete",
                "items": items,
                "usage": {"input_tokens": usage.prompt_tokens if usage else 0,
                          "output_tokens": usage.completion_tokens if usage else 0,
                          "total_tokens": usage.total_tokens if usage else 0},
                "response_id": response.id}
