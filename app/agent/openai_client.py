"""OpenAI behind an Anthropic-shaped interface.

run_agent calls `client.messages.create(**kwargs)` with Anthropic Messages API arguments
and expects an anthropic Message back. This adapter translates both directions so the
loop, its tests and citation checking don't change:

    request:  system + tools + messages (tool_use / tool_result blocks)-> Chat Completions messages (assistant tool_calls / role="tool")
    response: choice.message (content + tool_calls) + finish_reason + usage -> anthropic Message (text / tool_use blocks, stop_reason, usage)
"""

from __future__ import annotations

import json
import uuid
from typing import Any

from anthropic.types import Message

_STOP = {"tool_calls": "tool_use", "length": "max_tokens", "content_filter": "refusal"}


def _tools(tools: list[dict]) -> list[dict]:
    return [
        {"type": "function", "function": {
            "name": t["name"],
            "description": t.get("description", ""),
            "parameters": t["input_schema"],
        }}
        for t in tools
    ]


def _messages(system: str, messages: list[dict]) -> list[dict]:
    out: list[dict] = [{"role": "system", "content": system}]
    for m in messages:
        content = m["content"]
        if isinstance(content, str):
            out.append({"role": m["role"], "content": content})
            continue

        if m["role"] == "assistant":
            text = "\n".join(b["text"] for b in content if b["type"] == "text")
            calls = [
                {"id": b["id"], "type": "function",
                 "function": {"name": b["name"], "arguments": json.dumps(b["input"])}}
                for b in content if b["type"] == "tool_use"
            ]
            if calls:
                msg: dict[str, Any] = {"role": "assistant", "content": text or None, "tool_calls":calls}
            else:
                msg={"role":"assistant", "content": text or "(empty response)"}
            out.append(msg)
            continue

        for b in content:
            if b["type"] == "tool_result":
                body = b["content"] if isinstance(b["content"], str) else json.dumps(b["content"])
                if b.get("is_error"):
                    body = "ERROR: " + body
                out.append({"role": "tool", "tool_call_id": b["tool_use_id"], "content": body})
            elif b["type"] == "text":
                out.append({"role": "user", "content": b["text"]})
    return out


def _to_message(resp: Any, model: str) -> Message:
    choice = resp.choices[0]
    m = choice.message
    blocks: list[dict] = []
    if m.content:
        blocks.append({"type": "text", "text": m.content})
    for tc in m.tool_calls or []:
        try:
            args = json.loads(tc.function.arguments or "{}")
        except json.JSONDecodeError:
            args = {} 
        blocks.append({"type": "tool_use", "id": tc.id, "name": tc.function.name, "input": args})

    stop = _STOP.get(choice.finish_reason, "end_turn")
    if blocks and blocks[-1]["type"] == "tool_use":
        stop = "tool_use"
    if getattr(m, "refusal", None):
        stop, blocks = "refusal", [{"type": "text", "text": m.refusal}]

    u = resp.usage
    prompt = getattr(u, "prompt_tokens", 0) or 0
    details = getattr(u, "prompt_tokens_details", None)
    cached = (getattr(details, "cached_tokens", 0) or 0) if details else 0
    return Message.model_validate({
        "id": getattr(resp, "id", None) or f"msg_{uuid.uuid4().hex}",
        "type": "message", "role": "assistant", "model": model,
        "content": blocks, "stop_reason": stop, "stop_sequence": None,
        "usage": {
            "input_tokens": prompt - cached,          
            "output_tokens": getattr(u, "completion_tokens", 0) or 0,
            "cache_read_input_tokens": cached,
            "cache_creation_input_tokens": 0,
        },
    })


class OpenAIClient:
    """Drop-in for AsyncAnthropic """

    def __init__(self, api_key: str, reasoning_effort: str | None = "none", **kwargs: Any):
        from openai import AsyncOpenAI

        self._client = AsyncOpenAI(api_key=api_key, **kwargs)
        self._reasoning_effort = reasoning_effort
        self.messages = self  # run_agent calls client.messages.create(...)

    async def create(self, *, model: str, max_tokens: int, system: str, tools: list[dict],messages: list[dict], **_ignored: Any) -> Message:
        extra: dict[str, Any] = {}
        if self._reasoning_effort is not None:
            extra["reasoning_effort"] = self._reasoning_effort
        resp = await self._client.chat.completions.create(
            model=model,
            max_completion_tokens=max_tokens,
            messages=_messages(system, messages),
            tools=_tools(tools),
            **extra,
        )
        return _to_message(resp, model)

    async def __aenter__(self) -> OpenAIClient:
        return self

    async def __aexit__(self, *exc: Any) -> None:
        await self._client.close()