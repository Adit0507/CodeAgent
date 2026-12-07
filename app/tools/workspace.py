""" repo view 

    manifest is source of trutth for what exists 
"""

from __future__ import annotations
import difflib
from collections import defaultdict
from dataclasses import dataclass,field
from pathlib import Path, PurePosixPath
from typing  import Iterable
from app.errors import ToolError
from app.ingest.snapshot import FileEntry,Snapshot
from app.ingest.symbols import SymbolIndex,load_or_build_symbol_index

@dataclass(frozen=True)
class LineRange:
    path: str
    start: int
    end:int

@dataclass
class ToolOutput:
    text:str
    seen: list[LineRange] =field(default_factory=list)

def clip(line: str,max_chars: int)-> str:
    if len(line)<= max_chars:
        return line
    return line[:max_chars]+ f" …[+{len(line) - max_chars} chars]"

@dataclass
class DirStats:
    files: int= 0
    lines:int =0

class RepoView:
    def __init__(self,root:Path, files: Iterable[FileEntry], symbols:SymbolIndex|None =None):
        self.root= root.resolve()
        self.symbols= symbols
        self.files:dict[str,FileEntry] = {f.path:f for f in files}
        self._file_fold= {p.casefold(): p for p in self.files}
        self._subdirs: dict[str, set[str]]= defaultdict(set)
        self._dir_files: dict[str, list[str]]= defaultdict(list)
        self.dir_stats: dict[str, DirStats]= defaultdict(DirStats)
        for path, entry in self.files.items():
            parts= path.split("/")
            parent= ""
            self.dir_stats[""].files +=1 
            self.dir_stats[""].lines+= entry.lines

            for i in range(len(parts) -1):
                d= "/".join(parts[: i+1])
                self._subdirs[parent].add(d)
                self.dir_stats[d].files += 1
                self.dir_stats[d].lines += entry.lines
                parent = d
            self._dir_files[parent].append(path)
        self._dir_fold ={d.casefold(): d for d in self.dir_stats}
        self._lines_cache: dict[str, list[str]]= {}

    @classmethod
    def from_snapshot(cls, snap:Snapshot)-> RepoView:
        if snap.root is None:
            raise ValueError("snapshot has no root on disk")
        index =load_or_build_symbol_index(snap.root.parent,snap.root, [f.path for f in snap.files])
        return cls(snap.root,snap.files, index)

    # path handling
    @staticmethod
    def normalize(path: str| None)-> str:
        """ model supplied path-> repo relative posix path """
        p =(path or "").strip().replace("\\","/")
        if "\x00" in p:
            raise ToolError("path contains a NUL byte")
        parts = [seg for seg in p.split("/") if seg not in ("", ".")]
        if ".." in parts: 
            raise ToolError(f"invalid path {path!r}: '..' is not allowed; use paths relative to the repo root")
        return "/".join(parts)

    def has_file(self,path: str)-> bool:    
        return self.normalize(path).casefold() in self._file_fold
    def resolve_file(self,path: str)-> str:
        norm= self.normalize(path)
        hit =self._file_fold.get(norm.casefold())
        if hit:
            return hit
        if norm.casefold() in self._dir_fold:
            raise ToolError(f"{norm or '/'} is a directory; use list_directory to see its content")
        raise ToolError(f"file not found: {norm!r}."+ self._suggest(norm))

    def _suggest(self, norm: str,dirs: bool=False)-> str:
        pool= [d for d in self.dir_stats if d] if dirs else list(self.files)
        name= PurePosixPath(norm).name.casefold()
        same_name = [p for p in pool if PurePosixPath(p).name.casefold()== name]
        close = difflib.get_close_matches(norm, pool, n=3, cutoff=0.6)
        picks = list(dict.fromkeys(same_name[:3] + close))[:4]
        return f" Did you mean: {', '.join(picks)}?" if picks else " Use list_directory or search_code to find it."

    def resolve_dir(self,path: str)-> str:
        norm= self.normalize(path)
        hit =self._dir_fold.get(norm.casefold())
        if hit is not None:
            return hit
        if norm.casefold() in self._file_fold:
            raise ToolError(f"{norm} is a file,not a directory; use read_file")
        raise ToolError(f"directory not found: {norm!r}." + self._suggest(norm, dirs=True))

    def subdirs(self,d: str)-> list[str]:
        return sorted(self._subdirs.get(d,()),key=str.casefold)
    def dir_files(self,d: str)-> list[str]:
        return sorted(self._dir_files.get(d,()),key=str.casefold)
    
    def lines(self,path: str)-> str:
        """ decoded lines of canonical path """
        cached= self._lines_cache.get(path)
        if cached is not None:
            return cached

        disk=(self.root/ path).resolve()
        if not disk.is_relative_to(self.root):
            raise ToolError(f"invalid path {path!r}")

        text =disk.read_bytes().decode("utf-8", errors="replace")
        if text.startswith("﻿"):
            text= text[1:]

        out = text.split("\n") if text else []
        if out and out[-1] == "":
            out.pop()
        out = [ln[:-1] if ln.endswith("\r") else ln for ln in out]
        self._lines_cache[path] = out
        return out