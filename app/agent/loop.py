"""" agent loop 

    brief +que-> model -> tool calls-> results-> model-> submit answer

"""
from __future__ import annotations
import time
from dataclasses import dataclass
from typing import Any,Callable, Awaitable, Literal
from pydantic import ValidationError

from app.agent.answer import SUBMIT_ANSWER_TOOL, SUBMIT_ANSWER,SubmittedAnswer
from app.agent.citations import CitationReport, Citation, repair_prompt
from app.tools.workspace import LineRange,RepoView
from app.tools.registry import ToolRegistry
from app.agent.prompts import system_prompt,build_repo_brief
from app.agent.citations import citation_check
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

async def run_agent(question: str,snap: Snapshot, view: RepoView,client: Any, settings: Settings,*, on_step: OnStep| None= None)-> AgentResult:
    started=time.perf_counter()
    registry =ToolRegistry(view, settings)
    max_calls =settings.agent_max_tool_calls
    max_turns=max_calls +4
    tools= registry.schemas()+ [SUBMIT_ANSWER_TOOL]
    system= system_prompt(max_calls)
    brief,seen= build_repo_brief(snap,view, question)
    messages: list[dict]=[{"role":"user", "content":brief}]
    trace: list[TraceStep]= []
    usage= Usage()
    calls =0
    nudged= False
    over_budget_turns= 0
    last_text= ""
    repairs_left = settings.agent_citation_repairs
    repair_requested = False

    def result(status:Status, answer: str,citations=(),confidence=None, turns= 0,check= None)-> AgentResult:
        check= check or citation_check(answer,list(citations), seen,view, snap)
        check.report.repaired= repair_requested and not check.needs_repair

        return AgentResult(status=status, answer=check.answer, citations=check.citations, report=check.report, confidence=confidence, 
            trace=trace,seen=seen,usage=usage, model=settings.model, turns=turns,tool_calls=calls,duration_s=time.perf_counter()- started
        )

    for turn in range(1,max_turns +1):
        resp= await client.messages.create(model=settings.model,max_tokens=settings.agent_max_tokens, system=system,tools=tools,messages=messages, 
                                           cache_control={"type":"ephemeral"},output_config={"effort": settings.effort},)
        usage.add(getattr(resp, "usage", None))
        content =list(resp.content)
        messages.append({"role":"assistant","content":[_block_to_param(b) for b in content]})
        last_text =_text_of(content) or last_text

        if resp.stop_reason== "refusal":
            return result("refused", last_text or "Model declined to answer",turns=turn)

        tool_uses=[b for b in content if b.type== "tool_use"]
        if not tool_uses:
            if resp.stop_reason=="max_tokens":
                messages.append({"role": "user", "content": NUDGE_TRUNCATED})
                continue
            if not nudged:
                nudged = True
                messages.append({"role": "user", "content": NUDGE_SUBMIT})
                continue
            return result("no_answer", last_text,turns=turn)

        results: list[dict]= []
        accepted=None
        refused_for_budget= False
        for tu in tool_uses:
            if tu.name== SUBMIT_ANSWER:
                try:
                    sub= SubmittedAnswer.model_validate(tu.input)
                except ValidationError as e:
                    results.append({"type": "tool_result","tool_use_id":tu.id, "is_error": True, "content":f"Invalid submit_answer input: {e.errors()[0]['msg']}"})
                    continue

                check =citation_check(sub.answer,sub.citations, seen,view,snap)
                if check.needs_repair and repairs_left >0:
                    repairs_left -=1
                    repair_requested =True
                    extra =settings.agent_repair_extra_calls
                    max_calls= max(max_calls, calls +extra)
                    results.append({"type":"tool_result", "tool_use_id":tu.id, "is_error": True,"content":repair_prompt(check, extra)})
                else:
                    accepted= (sub,check)
                    results.append({"type": "tool_result", "tool_use_id": tu.id, "content":"Answer received"})
                continue

            if calls >=max_calls:
                refused_for_budget =True
                results.append({
                    "type":"tool_result", "tool_use_id": tu.id, "is_error": True, 
                    "content":f"Not run: tool budget ({max_calls} calls) is used up."
                                "Call submit answer now with what you have"
                })
                continue

            t0 =time.perf_counter()
            r= registry.call(tu.name, tu.input)
            calls +=1
            seen.extend(r.seen)
            step= TraceStep(turn=turn,tool=tu.name, input=dict(tu.input or {}),is_error=r.is_error, summary=r.text.split("\n", 1)[0][:160], result_chars=len(r.text),
                            ms=(time.perf_counter()- t0)*1000,
                        )
            trace.append(step)
            if on_step is not None:
                maybe= on_step(step)
                if maybe is not None:
                    await maybe

            results.append({
                "type": "tool_result", "tool_use_id": tu.id, "is_error": r.is_error,"content": r.text + _budget_note(calls, max_calls),
            })

        if accepted is not None:
            sub, check = accepted
            return result("answered", sub.answer, sub.citations, sub.confidence, turn, check)

        messages.append({"role": "user","content": results})
        if refused_for_budget:
            over_budget_turns +=1
            if over_budget_turns>=2:
                return result("budget_exhausted",last_text,turns=turn)

    return result("budget_exhausted",last_text,turns=max_turns)
