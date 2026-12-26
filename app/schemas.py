"""public request/resposne shapes """
from __future__ import annotations
from pydantic import BaseModel, Field

from app.agent.citations import Citation,CitationReport
from app.agent.loop import AgentResult
from app.ingest.snapshot import Snapshot

class AskRequest(BaseModel):
    repo_url:str = Field(examples=["https://github.com/antirez/kilo"])    
    question: str = Field(min_length=3, max_length=2000, examples=["How does syntax highlighting work?"])
    ref: str | None = Field(None, description="Branch, tag or commit SHA. Default: the repo's default branch.")

class RepoInfo(BaseModel):
    owner: str
    repo:str
    ref: str
    sha:str
    url: str

class RepoRequest(BaseModel):
    repo_url: str = Field(examples=["https://github.com/antirez/kilo"])
    ref: str | None = None

class RepoSummary(BaseModel):
    repo: RepoInfo
    files:int
    total_lines: int
    lines_by_kind: dict[str,int]
    symbols: int

class ErrorBody(BaseModel):
    code: str
    message:str

class ErrorResponse(BaseModel):
    error: ErrorBody

class TraceStepOut(BaseModel):
    turn: int
    tool: str
    input: dict
    is_error: bool
    summary: str
    ms: float

class UsageOut(BaseModel):
    input_tokens: int
    output_tokens: int
    cache_read_tokens:int
    cache_write_tokens: int
    requests: int

class AskResponse(BaseModel):
    repo: RepoInfo
    question: str
    status: str  # answered | budget_exhausted | no_answer | refused
    answer: str
    confidence: str | None
    grounding: str  # verified | partial | none
    citations: list[Citation]
    citation_report: CitationReport
    trace: list[TraceStepOut]
    usage: UsageOut
    model: str
    tool_calls: int
    turns: int
    duration_s: float

def repo_info(snap: Snapshot)-> RepoInfo:
    return RepoInfo(owner=snap.owner,repo=snap.repo, ref=snap.ref, sha=snap.sha, url=f"https://github.com/{snap.owner}/{snap.repo}/tree/{snap.sha}")

def to_response(snap:Snapshot, question: str, r:AgentResult)-> AskResponse:
    return AskResponse(repo=repo_info(snap),
                       question=question,
                       status=r.status,
                       answer=r.answer, 
                       confidence=r.confidence, 
                       grounding=r.report.grounding,
                       citations=r.citations, 
                       citation_report=r.report, 
                       trace=[TraceStepOut(turn=s.turn, tool=s.tool, input=s.input, is_error=s.is_error,summary=s.summary, ms=round(s.ms, 1)) for s in r.trace],
                       usage=UsageOut(**vars(r.usage)),
                       model=r.model,
                       tool_calls=r.tool_calls,
                       turns=r.turns,
                       duration_s=round(r.duration_s, 2)
                    )
