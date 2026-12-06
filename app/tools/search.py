""" grep over snapshot """

from __future__ import annotations
import fnmatch
import re
from app.errors import ToolError
from app.tools.workspace import LineRange,RepoView, clip, ToolOutput

_KIND_ORDER ={"code":0, "tests": 1,"docs": 2}
_GLOB_CHARS = set("*?[")

def path_filter(view: RepoView,path: str| None):
    if not path or not path.strip():
        return lambda p: True

    raw =path.strip().replace("\\","/").lstrip("/")
    if raw.startswith("./"):
        raw =raw[2:]
    if _GLOB_CHARS & set(raw):
        pat = raw.casefold()
        if "/" in pat:
            return lambda p: fnmatch.fnmatchcase(p.casefold(), pat)
        return lambda p:fnmatch.fnmatchcase(p.rsplit("/", 1)[-1].casefold(), pat)

    norm =view.normalize(raw)
    if view.has_file(norm):
        target =view.resolve_file(norm)
        return lambda p:p== target

    d = view.resolve_dir(norm)  # raisin ToolError if it doesn't exist
    prefix = d + "/" if d else ""
    return lambda p: p.startswith(prefix) 

def search_code(
    view: RepoView, 
    query: str,*,
    is_regex:bool= False, 
    case_sensitive:bool= False,
    path: str| None=None,
    context_lines: int =0,
    max_matches: int=50,
    max_per_file: int = 15,
    max_line_chars: int = 400,
    )-> ToolOutput:
    if not query:
        raise ToolError("query is empty")

    flags =0 if case_sensitive else re.IGNORECASE
    try:
        rx= re.compile(query if is_regex else re.escape(query), flags)
    except re.error as e:
        raise ToolError(f"invalid regex {query!r}: {e}. Set is_regex=false to search literally.") from e

    keep= path_filter(view,path)
    candidates= sorted((p for p in view.files if keep(p)),
                key=lambda p: (_KIND_ORDER.get(view.files[p].kind,3), p.casefold()),          
            )

    total_matches= 0
    files_with_matches =0
    shown =0
    blocks: list[str]= []
    seen: list[LineRange] = []
    overflow: list[str] = []  # files with matches we had no budget to print

    for p in candidates:
        lines =view.line(p)
        hits= [i for i ,ln in enumerate(lines) if rx.search(ln)]
        if not hits:
            continue
        total_matches +=len(hits)
        files_with_matches+=1 
        budget= min(max_per_file,max_matches -shown)
        if budget <=0:
            overflow.append(f"{p} ({len(hits)})")
            continue
        show= hits[:budget]
        shown +=len(show)

        windows =list[list[int]]=[]
        for i in show:
            l,h =max(0, i-context_lines),min(len(lines) - 1, i + context_lines)
            if windows and l<= windows[-1][1]+ 1:
                windows[-1][-1]= max(windows[-1][1],h)
            else:
                windows.append([l,h])

        hit_set =set(show)
        tag = "" if view.files[p].kind == "code" else f"  [{view.files[p].kind}]"
        out = [p + tag]
        for w, (l,h) in enumerate(windows):
            if w and context_lines:
                out.append("  --")
            for i in range(l,h +1):
                sep = ":" if i in hit_set else "-"
                out.append(f"  {i + 1}{sep} {clip(lines[i].strip() if not context_lines else lines[i], max_line_chars)}")
            seen.append(LineRange(p,l +1, h +1))

        if len(hits)> len(show):
            out.append(f"  … {len(hits) - len(show)} more matches in this file")
        blocks.append("\n".join(out))

    scope= f" in {path}" if path else ""
    if total_matches== 0:
        hint = "" if is_regex else " (literal search; set is_regex=true for patterns)"
        return ToolOutput(f"No matches for {query!r}{scope}{hint}.")

    header = f"{total_matches} matches in {files_with_matches} files for {query!r}{scope}"
    if shown < total_matches:
        header += f" (showing {shown}; narrow with `path` or a more specific query)"
    text = header + "\n\n" + "\n\n".join(blocks)
    if overflow:
        more = ", ".join(overflow[:20]) + (f", … +{len(overflow) - 20} files" if len(overflow) > 20 else "")
        text += f"\n\nAlso matches (not shown): {more}"
    
    return ToolOutput(text, seen)
