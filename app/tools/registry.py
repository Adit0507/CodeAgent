""" tool definitions for agent, one pydantic model per tool is both input validattor and json schema sent to api"""

from __future__ import annotations
from dataclasses import dataclass,field
from typing import Any,Callable
from pydantic import BaseModel, ConfigDict,Field, ValidationError

from app.config import Settings
from app.errors import ToolError
from app.tools.definitions import get_function_definitions
from app.tools.fs import list_directory, read_file
from app.tools.search import search_code
from app.tools.workspace import LineRange,RepoView, ToolOutput

class _Args(BaseModel):
    model_config= ConfigDict(extra="forbid")

class ListDirectoryArgs(_Args):
    path:str =Field("",description="Directory relative to repo root. Empty string for root")
    depth: int= Field(2,ge=1, le=4, description="How many levels to expand(1-4)")

class ReadFileArgs(_Args):
    path: str = Field(description="File path relative to the repo root, e.g. 'src/server.py'.")
    start_line: int= Field(1,ge=1, description="First line to return")
    end_line:int |None = Field(None, ge=1, description="Last line to return (inclusive). Omit to read as far as the per-call limit.")

class SearchCode(_Args):
    query: str = Field(min_length=1, description="Text to find. Literal unless is_regex is true.")
    is_regex: bool = Field(False, description="Treat query as a Python regular expression.")
    case_sensitive: bool = Field(False, description="Match case exactly.")
    path: str = Field(
        "",
        description="Limit the search: a directory ('src/'), a file, or a glob ('*.py', 'src/**/*.cpp'). "
        "Empty searches the whole repo.",
    )
    context_lines: int = Field(0, ge=0, le=3, description="Lines of context around each match (0-3).")

class GetFunctionDefinitionArgs(_Args):
    name: str = Field(
        min_length=1,
        description="Name to look up: 'flush_on', or qualified like 'logger::flush_on' / 'Session.send'.",
    )
    path: str = Field("", description="Optional directory, file or glob to restrict the lookup to.")

@dataclass
class ToolSpec:
    name: str
    description: str
    args: type[_Args]
    run: Callable[[RepoView,Any, Settings], ToolOutput]

def _schema(model: type)-> dict:
    """ pydantic json schema removin the title """
    def strip(node):
        if isinstance(node, dict):
            return {k: strip(v) for k, v in node.items() if k != "title"}
        if isinstance(node, list):
            return [strip(v) for v in node]
        return node
    return strip(model.model_json_schema())
