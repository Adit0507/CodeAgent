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

class SearchCodeArgs(_Args):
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

TOOLS: list[ToolSpec] = [
    ToolSpec(
        name="list_directory",
        description=(
            "List files and subdirectories with file counts and line counts. Use it to get oriented "
            "or to explore a directory before reading files. Test and docs files are tagged. Large "
            "trees are automatically shown at a shallower depth."
        ),
        args=ListDirectoryArgs,
        run=lambda v, a, s: list_directory(v, a.path, a.depth, max_entries=s.list_max_entries),
    ),
    ToolSpec(
        name="read_file",
        description=(
            "Read a file, or a range of it, with line numbers. Returns at most "
            "{read_max_lines} lines per call; the output says where to continue. Prefer reading the "
            "specific range you need (e.g. around a search hit) over whole large files. Line numbers "
            "shown here are the ones to cite."
        ),
        args=ReadFileArgs,
        run=lambda v, a, s: read_file(v, a.path, a.start_line, a.end_line, max_lines=s.read_max_lines, max_line_chars=s.max_line_chars),
    ),
    ToolSpec(
        name="search_code",
        description=(
            "Search file contents across the repo, like grep. Returns matching lines with line numbers, "
            "grouped by file, with source files listed before tests and docs. Use it to find where "
            "something is called, imported, configured or mentioned. Literal by default (safe for text like "
            "'foo(' or 'a.b'); set is_regex for patterns such as 'def \\w+_handler'. Case-insensitive by default."
        ),
        args=SearchCodeArgs,
        run=lambda v, a, s: search_code(
            v,
            a.query,
            is_regex=a.is_regex,
            case_sensitive=a.case_sensitive,
            path=a.path or None,
            context_lines=a.context_lines,
            max_matches=s.search_max_matches,
            max_per_file=s.search_max_per_file,
            max_line_chars=s.max_line_chars,
        ),
    ),
    ToolSpec(
        name="get_function_definition",
        description=(
            "Find where a function, method, class, struct, interface, type or macro is defined and "
            "return its source with line numbers. Uses a syntax-aware index (tree-sitter) for C, C++, "
            "Python, JavaScript/TypeScript, Go, Java and Rust, so comments, strings and call sites are "
            "ignored. Accepts short or qualified names. Shows up to {def_max_bodies} definitions in full "
            "and lists the rest, plus C/C++ declarations. Prefer this over search_code when you know the "
            "name of the thing you want to read; use search_code to find usages."
        ),
        args=GetFunctionDefinitionArgs,
        run=lambda v, a, s: get_function_definitions(
            v,
            a.name,
            a.path or None,
            max_bodies=s.def_max_bodies,
            max_body_lines=s.def_max_body_lines,
            max_line_chars=s.max_line_chars,
        ),
    ),
]

def tool_schemas(settings: Settings, tools: list[ToolSpec] |None=None)-> list[dict]:
    fmt = {"read_max_lines": settings.read_max_lines, "def_max_bodies": settings.def_max_bodies}
    return [
        {"name": t.name, "description": t.description.format(**fmt), "input_schema": _schema(t.args)}
        for t in (tools or TOOLS)
    ]

@dataclass
class ToolResult:
    name: str
    input: dict
    text: str
    is_error: bool = False
    seen: list[LineRange] = field(default_factory=list)

class ToolRegistry:
    def __init__(self, view: RepoView, settings: Settings, tools: list[ToolSpec] | None = None):
        self.view = view
        self.settings = settings
        self._tools = {t.name: t for t in (tools or TOOLS)}

    def schemas(self) -> list[dict]:
        """`tools=` parameter for the Anthropic Messages API."""
        return tool_schemas(self.settings, list(self._tools.values()))

    def call(self, name: str, tool_input: dict | None) -> ToolResult:
        tool_input = tool_input or {}
        spec = self._tools.get(name)
        if spec is None:
            return ToolResult(name, tool_input, f"unknown tool {name!r}; available: {', '.join(self._tools)}", True)
        try:
            args = spec.args.model_validate(tool_input)
        except ValidationError as e:
            problems = "; ".join(f"{'.'.join(map(str, err['loc'])) or 'input'}: {err['msg']}" for err in e.errors())
            return ToolResult(name, tool_input, f"invalid arguments for {name}: {problems}", True)
        try:
            out = spec.run(self.view, args, self.settings)
        except ToolError as e:
            return ToolResult(name, tool_input, e.message, True)
        return ToolResult(name, tool_input, out.text, False, out.seen)
