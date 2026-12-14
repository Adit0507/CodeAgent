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

Status= Literal["answered", "budget_exhausted", "no_answer", "refused"]

@dataclass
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




