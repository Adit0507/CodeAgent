""" list directory and read file """

from __future__ import annotations
from app.errors import ToolError
from app.tools.workspace import LineRange, RepoView,ToolOutput, clip

# list directory
def _plural(n:int, word: str)-> str:
    return f"{n:,} {word}" + ("" if n == 1 else "s")

def _collapse(view: RepoView,d: str)-> str:
    while not view.dir_files(d) and len(subs:= view.subdirs(d))== 1:
        d=subs[0]
    return d

def _count_entries(view: RepoView, d: str,depth: int)-> int:
    n= len(view.dir_files(d))

    for sub in view.subdirs(d):
        n+= 1
        if depth >1:
            n+= _count_entries(view,_collapse(view, sub), depth -1)
    return n

def list_directory(view: RepoView, path: str="",depth: int=2,*, max_entries:int=200)-> ToolOutput:
    d= view.resolve_dir(path)
    requested= depth
    while depth >1 and _count_entries(view,d, depth)> max_entries:
        depth -=1

    stats= view.dir_stats[d]
    header =f"{d +'/' if d else 'Repository root'} ({_plural(stats.files, 'file')}, {_plural(stats.lines,'line')})"
    out= [header]
    if depth< requested:
        out.append(f"(showing depth {depth}; depth {requested} has more than {max_entries} entries)")

    shown = 0
    truncated= False
    def walk(cur: str,level: int, indent: str)-> None:
        nonlocal shown,truncated
        for sub in view.subdirs(cur):
            if shown>= max_entries:
                truncated= True
                return

            end =_collapse(view, sub)
            label =end[len(cur) +1:] if cur else end
            s = view.dir_stats[end]
            out.append(f"{indent}{label}/  ({_plural(s.files, 'file')}, {_plural(s.lines, 'line')})")
            shown += 1
            if level< depth:
                walk(end,level +1, indent + "  ")

        for f in view.dir_files(cur):
            if shown>= max_entries:
                truncated =True
                return
            e= view.files[f]
            tag ="" if e.kind== "code" else f", {e.kind}"
            out.append(f"{indent}{f.rsplit('/',1)[-1]}  ({_plural(e.lines, 'line')}{tag})")
            shown +=1 

    walk(d,1,"  ")
    if truncated:
        out.append(f"  … truncated at {max_entries} entries; list a subdirectory to see more")

    return ToolOutput("\n".join(out))

# reading file
def read_file(view: RepoView, path: str, start_line: int= 1,end_line: int| None =None, *, max_lines: int=300, max_line_chars:int= 400)-> ToolOutput:
    p= view.resolve_file(path)
    lines = view.lines(p)
    total =len(lines)
    if total ==0:
        return ToolOutput(f"{p} is empty")
    if start_line <1:
        raise ToolError("start line must be >=1")
    if start_line > total:
        raise ToolError(f"start_line {start_line} is past the end of {p} ({total} lines)")
    if end_line is not None and end_line<start_line:
        raise ToolError(f"end_line ({end_line}) is before start_line ({start_line})")

    want_end = min(end_line or total, total)
    end = min(want_end, start_line + max_lines - 1)
    width = len(str(end))
    body = [f"{n:>{width}} | {clip(lines[n - 1], max_line_chars)}" for n in range(start_line, end + 1)]
    header = f"{p} (lines {start_line}-{end} of {total})"
    footer = []

    if end_line is None and end< total:
        footer.append(f"[file continues: {total - end} more lines; next start_line={end + 1}]")
    elif end< want_end:
        footer.append(f"[{want_end - end} more requested lines not shown (max {max_lines} per call); "
                      f"continue with start_line={end + 1}]")

    text= "\n".join([header,*body ,*footer])
    return ToolOutput(text,[LineRange(p, start_line, end)])