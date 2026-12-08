from __future__ import annotations
import difflib
import re
from pathlib import PurePosixPath

from app.errors import ToolError
from app.ingest.symbols import Symbol,language_for
from app.tools.search import path_filter
from app.tools.workspace import LineRange,clip, RepoView,ToolOutput

_SPLIT = re.compile(r"::|\.|#|->")
_KIND_ORDER = {"code": 0, "test": 1, "docs": 2}
_UNINDEXED_LANG_EXTS = {
    ".rb", ".php", ".kt", ".kts", ".swift", ".cs", ".scala", ".lua", ".sh", ".bash", ".pl", ".pm",
    ".ex", ".exs", ".hs", ".ml", ".clj", ".dart", ".m", ".mm", ".r", ".jl", ".zig", ".nim",
    ".vue", ".svelte", ".erl", ".fs", ".vb", ".ps1", ".asm", ".s",
}

def _segments(s: str)-> list[str]:  
    return [p for p in _SPLIT.split(s) if p]
def _clean_query(name: str)-> str:
    q= name.strip().strip("`")
    q = re.sub(r"^(def|func|function|fn|class|struct|interface|type)\s+", "", q)
    if "(" in q:
        q= q[:q.index("(")]

    return q.strip()

def _matches(symbols: list[Symbol], query: str)-> tuple[list[Symbol], dict[int, int]]:
    q= _segments(query)
    if not q:
        return [], {}
    n =len(q)

    def suffix(sym:Symbol, fold:bool)-> bool:
        segs= _segments(sym.qualname)
        if len(segs)< n:
            return False
        tail= segs[-n: ]
        return [x.casefold() for x in tail]== [x.casefold() for x in q] if fold else tail==q

    for fold in (False, True):
        hits= [s for s in symbols if suffix(s, fold)]
        if hits:
            return hits,{}

    # counting matching trailing segements, keepin best scorers
    qf = [x.casefold() for x in q]

    def score(sym:Symbol)-> int:
        segs= [x.casefold() for x in _segments(sym.qualname)]
        k =0

        while k< min(len(segs), n) and segs[-1-k] ==qf[-1-k]:
            k +=1
        return k

    scored =[(score(s),s) for s in symbols]
    best= max((k for k,_ in scored),default=0)
    if not best:
        return [],{}
    hits =[s for k, s in scored if k ==best]
    leftover = qf[: n - best]
    bonus= {}
    for s in hits:
        parts= {PurePosixPath(p).stem.casefold() for p in s.path.split("/")}
        bonus[id(s)] = sum(1 for seg in leftover if seg in parts)
    return hits, bonus

_EXAMPLE_DIRS = {"examples", "example", "samples", "sample", "demo", "demos", "benchmarks", "bench", "benches"}
_CONTAINER_KINDS = {"class", "struct", "union", "interface", "trait", "record", "enum"}
_OUTLINE_HEADER_LINES = 8
_OUTLINE_MAX_MEMBERS = 40

def _members(symbols: list[Symbol], container: Symbol) -> list[Symbol]:
    return [
        s for s in symbols
        if s.path== container.path and container.start < s.start <= container.end and s is not container
    ]

def _rank(view: RepoView, sym: Symbol, bonus: dict[int, int], bare:bool)-> tuple:
    entry= view.files.get(sym.path)
    return (
        not sym.is_definition,
        not (bare and sym.kind in _CONTAINER_KINDS),
        -bonus.get(id(sym), 0),
        _KIND_ORDER.get(entry.kind if entry else "code", 3),
        # library code before examples/demos: an override like `#define BUFFER_SIZE 64` in
        # an example shouldn't outrank the real default in include/config.h
        any(part.lower() in _EXAMPLE_DIRS for part in sym.path.split("/")[:-1]),
        # a bare 'Get' means top-level Get before Result.Get (same kind of file)
        not (bare and sym.qualname == sym.name),
        sym.path.count("/"),
        sym.path,
        sym.start,
    )

def _fallback_regex(name: str) -> re.Pattern:
    n = re.escape(name)
    return re.compile(
        rf"(?:\b(?:def|function|func|fn|class|struct|interface|trait|enum|type|sub|proc|module|macro_rules!)\s+{n}\b"
        rf"|#\s*define\s+{n}\b"
        rf"|^\s*{n}\s+(?:PROC|proc)\b)" 
    )

def get_function_definitions(view: RepoView,name: str, path:str| None= None, *, max_bodies:int=3,max_body_lines: int = 80,max_listed: int = 15,max_line_chars: int = 400,)-> ToolOutput:
    query =_clean_query(name)
    if not query:
        raise ToolError("name is empty")
    keep =path_filter(view, path)
    symbols =[s for s in (view.symbols.symbols if view.symbols else []) if keep(s.path)]
    matched, bonus = _matches(symbols, query)
    bare = len(_segments(query)) == 1
    hits = sorted(matched, key=lambda s: _rank(view, s, bonus, bare))

    if not hits:
        return _no_hits(view, query, symbols, keep, max_line_chars)

    defs = [s for s in hits if s.is_definition]
    decls = [s for s in hits if not s.is_definition]
    to_show = (defs or decls)[:max_bodies]
    rest_defs = defs[len(to_show):] if defs else []
    counts = f"{len(defs)} definition{'s' * (len(defs) != 1)}"
    if decls:
        counts += f", {len(decls)} declaration{'s' * (len(decls) != 1)}"
    out = [f"{counts} matching {query!r}" + (f" in {path}" if path else "")]
    seen: list[LineRange] = []
    all_symbols = view.symbols.symbols if view.symbols else []

    for i, s in enumerate(to_show, 1):
        lines=view.lines(s.path)
        out.append("")
        out.append(f"[{i}] {s.kind} {s.qualname} — {s.path}:{s.start}-{s.end}")
        members = _members(all_symbols, s) if s.kind in _CONTAINER_KINDS else []
        long = s.end - s.start + 1 > max_body_lines
        if members and long:
            # Big class: header lines + an outline of members beats 80 lines of it.
            end = min(s.start + _OUTLINE_HEADER_LINES - 1, members[0].start - 1, s.end)
            end = max(end, s.start)
            width = len(str(end))
            out.extend(f"{n:>{width}} | {clip(lines[n - 1], max_line_chars)}" for n in range(s.start, end + 1))
            groups: dict[tuple[str, str], list[int]] = {}
            for m in members:  # overloads (C++ `log` x10) collapse into one line
                groups.setdefault((m.kind, m.name), []).append(m.start)
            out.append(f"  members ({len(members)}):")
            for (kind, mname), starts in list(groups.items())[:_OUTLINE_MAX_MEMBERS]:
                extra = f"  (+{len(starts) - 1} more at {', '.join(map(str, starts[1:6]))}"                         f"{', …' if len(starts) > 6 else ''})" if len(starts) > 1 else ""
                out.append(f"    {starts[0]:>5}  {kind} {mname}{extra}")
            if len(groups) > _OUTLINE_MAX_MEMBERS:
                out.append(f"    … {len(groups) - _OUTLINE_MAX_MEMBERS} more names")
            out.append(f"  (read_file {s.path!r} with a line range, or look up a member by name)")
        
        else:
            end = min(s.end, s.start + max_body_lines - 1, len(lines))
            width = len(str(end))
            out.extend(f"{n:>{width}} | {clip(lines[n - 1], max_line_chars)}" for n in range(s.start, end + 1))
            if end < s.end:
                out.append(f"… {s.end - end} more lines; read_file {s.path!r} start_line={end + 1}")
        seen.append(LineRange(s.path, s.start, end))

    def listing(title:str, syms: list[Symbol])-> None:
        if not syms:
            return
        out.append("")
        out.append(title)
        out.extend(f"  {s.path}:{s.start}  {s.kind} {s.qualname}" for s in syms[:max_listed])
        if len(syms) > max_listed:
            out.append(f"  … {len(syms) - max_listed} more (narrow with `path` or a qualified name)")

    listing("Other definitions: ",rest_defs)
    if defs:
        listing("Declarations", decls)
    return ToolOutput("\n".join(out), seen)

def _no_hits(view: RepoView, query: str,symbols: list[Symbol], keep,max_line_chars: int)-> ToolOutput:
    last = _segments(query)[-1] if _segments(query) else query
    out = [f"No definition of {query!r} in the symbol index."]
    names= sorted({s.name for s in symbols})
    by_fold ={n.casefold(): n for n in names}
    close = difflib.get_close_matches(last.casefold(), list(by_fold), n=5, cutoff=0.75)
    if close:
        out.append("Similar names: " + ", ".join(by_fold[c] for c in close))

    rx =_fallback_regex(last)
    candidates= sorted(
        (p for p in view.files if keep(p)),
        key=lambda p: (_KIND_ORDER.get(view.files[p].kind, 3), p),
    )
    found: list[str]= []
    seen: list[LineRange]= []
    for p in candidates:
        for i, line in enumerate(view.lines(p), 1):
            if rx.search(line):
                found.append(f"  {p}:{i}: {clip(line.strip(), max_line_chars)}")
                seen.append(LineRange(p, i, i))
                if len(found) >= 10:
                    break
        if len(found) >= 10:
            break
    if found:
        out.append("Text matches that look like definitions:")
        out.extend(found)

    unindexed= sorted({
        PurePosixPath(p).suffix for p in view.files
        if PurePosixPath(p).suffix.lower() in _UNINDEXED_LANG_EXTS and language_for(p) is None
    })
    if view.symbols and view.symbols.unavailable_languages:
        out.append(f"(Index unavailable for: {', '.join(view.symbols.unavailable_languages)}.)")
    if not found:
        out.append("Try search_code to find where it appears" + (f"; {', '.join(unindexed[:6])} files aren't in the symbol index." if unindexed else "."))
    return ToolOutput("\n".join(out), seen)


