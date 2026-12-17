"""" agent loop 

    brief +que-> model -> tool calls-> results-> model-> submit answer

"""
from __future__ import annotations
import time
from dataclasses import dataclass
from typing import Any,Callable, Awaitable, Literal
from pydantic import ValidationError

from app.agent.answer import SUBMIT_ANSWER_TOOL, SUBMIT_ANSWER,SubmittedAnswer
from app.agent.citations import CitationReport, Citation
from app.tools.workspace import LineRange,RepoView
from app.ingest.snapshot import Snapshot
from app.config import Settings

Status= Literal["answered", "budget_exhausted", "no_answer", "refused"]

@dataclass
# every tool call the agent makes get recorded as one of these
class TraceStep:
    turn: int
    tool: str
    input:dict
    is_error: bool
    summary: str
    result_chars: int
    ms: float

@dataclass
class Usage:
    input_tokens: int = 0  
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    requests: int = 0

    def add(self, u: Any) -> None:
        self.requests += 1
        if u is None:
            return
        self.input_tokens += getattr(u, "input_tokens", 0) or 0
        self.output_tokens += getattr(u, "output_tokens", 0) or 0
        self.cache_read_tokens += getattr(u, "cache_read_input_tokens", 0) or 0
        self.cache_write_tokens += getattr(u, "cache_creation_input_tokens", 0) or 0

@dataclass
class AgentResult:
    status: Status
    answer: str
    citations:list[Citation]
    report: CitationReport
    confidence: str|None
    trace:list[TraceStep]
    seen: list[LineRange]
    usage: Usage
    model: str
    turns:int
    tool_calls: int
    duration_s:float

OnStep=Callable[[TraceStep],Awaitable[None]| None]
NUDGE_SUBMIT = (
    "Please call submit_answer with your final answer and citations; plain-text answers aren't "
    "recorded."
)
NUDGE_TRUNCATED = (
    "Your last response was cut off by the output limit. Call submit_answer now with a more "
    "concise answer."
)

def _block_to_param(b: Any) -> dict:
    """response content block:request parameters keeping only fields api accepts back"""
    t= b.type
    if t=="text":
        return {"type":"text","text":b.text}
    if t == "tool_use":
        return {"type":"tool_use", "id":b.id,"name": b.name, "input":b.input}
    if t == "thinking":
        return {"type": "thinking", "thinking": b.thinking, "signature": b.signature}
    if t == "redacted_thinking":
        return {"type": "redacted_thinking", "data": b.data}

    return b.model_dump(mode="json",exclude_none=True)

def _text_of(content: list[Any])-> str:
    return "\n".join(b.text for b in content if b.type=="text").strip()

def _budget_note(used:int,limit: int)-> str:
    left=limit -used
    if left == 0:
        return f"\n\n[Tool budget used up ({limit} calls). Call submit_answer next.]"
    if left <= 2:
        return f"\n\n[{left} tool call{'s' if left > 1 else ''} left.]"
    return ""
