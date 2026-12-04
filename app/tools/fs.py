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
