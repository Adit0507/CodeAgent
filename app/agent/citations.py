""" checking whether every citation is backed by lines agent actually saw """

from __future__ import annotations
from pydantic import BaseModel
from typing import Literal
from dataclasses import dataclass,field
import re

from app.agent.answer import CitationIn
from app.errors import ToolError
from app.ingest.snapshot import Snapshot
from app.tools.workspace import LineRange, RepoView, clip

MIN_COVERAGE= 0.5
SNIPPET_LINES= 12

_MARKER = re.compile(r"([ \t]*)\[(\d+(?:\s*[,–-]\s*\d+)*)\](?!\()")
# Never touched by marker rewriting: fenced blocks, inline code, whole markdown links
_PROTECTED = re.compile(r"```[\s\S]*?(?:```|$)|`[^`\n]*`|\[[^\]\n]*\]\([^)\n]*\)")

class Citation(BaseModel):
    index: int
    path:str
    start_line: int
    end_line:int
    url: str  # github permalink at the snapshot commit
    snippet: str  #the cited lines, numbered
    status: Literal["verified", "trimmed"]

class DroppedCitation(BaseModel):
    original_index: int
    path: str
    start_line: int
    end_line: int
    reason: str

class CitationReport(BaseModel):
    grounding: Literal["verified", "partial", "none"]
    verified: int
    trimmed: int
    dropped: list[DroppedCitation]
    dangling_markers: list[int] 
    unreferenced: list[int]  # final citation indexes no marker points to
    repaired: bool = False  #agent fixed its citations after feedback

@dataclass
class CheckResult:
    answer: str
    citations: list[Citation]
    report: CitationReport
    problems: list[str]= field(default_factory=list)

    @property
    def needs_repair(self)-> bool:
        return bool(self.report.dropped or self.report.dangling_markers)

# takes every linerange tools recorded and merges them per file into non overlapping spnas
def _merged(seen: list[LineRange])-> dict[str,list[tuple[int, int]]]:
    by_path: dict[str,list[tuple[int, int]]]= {}
    for r in seen:
        by_path.setdefault(r.path,[]).append((r.start, r.end))
    for p, spans in by_path.items():
        spans.sort()
        out=[spans[0]]

        for s,e in spans[1:]:
            if s <= out[-1][1] + 1:
                out[-1] = (out[-1][0], max(out[-1][1], e))
            else:
                out.append((s, e))
        by_path[p]= out
    return by_path

# intersects cited range with each merged span
#returns how many of the cited lines fall inside seen spans & largest seen subrange
def _coverage(spans: list[tuple[int, int]], start: int, end: int) -> tuple[int, tuple[int, int] | None]:
    covered,best =0, None
    for s, e in spans:
        l, h= max(s,start), min(e, end)
        if l<=h:
            covered+= h- l+1
            if best is None or h -l> best[1] -best[0]:
                best=(l, h)
    return covered, best

def _expand(group: str) -> list[int]:
    out: list[int] = []
    for part in re.split(r"\s*,\s*", group):
        m = re.fullmatch(r"(\d+)\s*[–-]\s*(\d+)", part)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if 0 < b - a < 50:
                out.extend(range(a, b + 1))
                continue
        if part.isdigit():
            out.append(int(part))
    return out

def _map_outside_code(text: str, fn) -> str:
    """applying fn to the parts of text that arent code or links."""
    out, pos = [], 0
    for m in _PROTECTED.finditer(text):
        out.append(fn(text[pos : m.start()]))
        out.append(m.group(0))
        pos = m.end()
    out.append(fn(text[pos:]))
    return "".join(out)

def markers_in(text: str) -> list[int]:
    found: list[int] = []
    def collect(chunk: str) -> str:
        for m in _MARKER.finditer(chunk):
            found.extend(_expand(m.group(2)))
        return chunk

    _map_outside_code(text, collect)
    return found

def rewrite_markers(text: str, mapping: dict[int, int | None]) -> str:
    """Renumber [n] markers via mapping (old -> new, None = remove)."""

    def sub(chunk: str) -> str:
        def one(m: re.Match) -> str:
            new = sorted({mapping[i] for i in _expand(m.group(2)) if mapping.get(i) is not None})
            return m.group(1) + "[" + ", ".join(map(str, new)) + "]" if new else ""
        return _MARKER.sub(one, chunk)
    return _map_outside_code(text, sub)

def citation_check(answer: str,citations: list[CitationIn], seen:list[LineRange],view: RepoView,snap: Snapshot)-> CheckResult:
    spans= _merged(seen)
    kept:list[tuple[int, str, int, int,str]]= []
    dropped: list[DroppedCitation] =[]
    problems: list[str]= []

    for i, c in enumerate(citations, 1):
        label = f"[{i}] {c.path}:{c.start_line}-{c.end_line}"

        def drop(reason: str, to_model: str | None = None) -> None:
            dropped.append(DroppedCitation(original_index=i, path=c.path, start_line=c.start_line,end_line=c.end_line, reason=reason))
            problems.append(f"{label}: {to_model or reason}")

        try:
            path= view.resolve_file(c.path)
        except ToolError:
            drop("no such file in the repository")
            continue

        total=len(view.lines(path))
        start,end= sorted((c.start_line, c.end_line))
        if start< 1 or start> total:
            drop(f"line {start} is outside the file ({total} lines)")
            continue
        end = min(end, total)

        covered,best =_coverage(spans.get(path, []), start,end)
        width = end - start + 1
        if covered== width:
            kept.append((i,path, start, end,"verified"))
        elif best is not None and covered / width >= MIN_COVERAGE:
            kept.append((i, path, best[0], best[1], "trimmed"))
        else:
            seen_here = ", ".join(f"{s}-{e}" for s, e in spans.get(path, [])[:6]) or "none"
            drop("the agent never viewed these lines",
                 f"these lines were never shown to you (lines you saw in {path}: {seen_here})")

    mapping: dict[int, int | None] = {i: None for i in range(1, len(citations) + 1)}
    for new, (orig, *_rest) in enumerate(kept, 1):
        mapping[orig] = new

    used = markers_in(answer)
    dangling = sorted({n for n in used if n not in mapping})
    for n in dangling:
        problems.append(f"marker [{n}] in the answer has no matching citation")
        mapping[n] = None

    final_answer = rewrite_markers(answer, mapping)
    referenced = set(markers_in(final_answer))

    out: list[Citation] = []
    for new, (orig, path, start, end, status) in enumerate(kept, 1):
        lines = view.lines(path)
        stop = min(end, start + SNIPPET_LINES - 1)
        width = len(str(stop))
        snippet = "\n".join(f"{n:>{width}} | {clip(lines[n - 1], 200)}" for n in range(start, stop + 1))
        if stop < end:
            snippet += f"\n… {end - stop} more lines"
        out.append(Citation(index=new, path=path, start_line=start, end_line=end,url=snap.permalink(path, start, end), snippet=snippet, status=status))

    if not out:
        grounding = "none"
    elif dropped or dangling:
        grounding = "partial"
    else:
        grounding = "verified"
    report = CitationReport(grounding=grounding,verified=sum(c.status == "verified" for c in out),trimmed=sum(c.status == "trimmed" for c in out),dropped=dropped,
        dangling_markers=dangling,
        unreferenced=[c.index for c in out if c.index not in referenced],
    )
    return CheckResult(final_answer, out, report, problems)

def repair_prompt(check: CheckResult, extra_calls: int) -> str:
    lines = "\n".join(f"- {p}" for p in check.problems)
    return (
        "Your answer was not accepted: some citations aren't backed by lines you have seen.\n"
        f"{lines}\n\n"
        "Citations must point at lines a tool showed you, with the exact line numbers it showed. "
        f"You may use up to {extra_calls} more tool calls to read what you need, then call "
        "submit_answer again with corrected citations. If you can't support a claim, remove it "
        "(and its marker) instead of citing it."
    )
