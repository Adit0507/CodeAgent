from __future__ import annotations
import argparse
import asyncio
import sys
import json
from collections import Counter
from pathlib import PurePosixPath

from app.config import get_settings,Settings
from app.ingest.snapshot import Snapshot, SnapshotStore
from app.errors import IngestError
from app.ingest.github import GithubClient
from app.tools.registry import tool_schemas, ToolRegistry
from app.tools.workspace import RepoView
from app.agent.loop import AgentResult,TraceStep, run_agent
from app.agent.pricing import estimate_cost
from app.ingest.symbols import SYMBOLS_NAME,SymbolIndex,LANGUAGES

async def _ingest(url: str,ref:str|None)-> Snapshot:
    s= get_settings()

    async with GithubClient(s.github_token, api_base=s.github_api_base, timeout_s=s.http_timeout_s, resolve_cache_ttl_s=s.resolve_cache_ttl_s) as gh:
        return await SnapshotStore(s, gh).get(url, ref)

def _print_summary(snap: Snapshot)-> None:
    s=get_settings()
    k =snap.lines_by_kind
    print(f"{snap.slug} @ {snap.sha[:12]}  (ref: {snap.ref})")
    print(
        f"  code: {snap.code_lines:,} / {s.max_code_lines:,} lines   "
        f"tests: {k.get('test', 0):,}   docs: {k.get('docs', 0):,}   "
        f"total: {snap.total_lines:,} / {s.max_total_lines:,}   files: {len(snap.files):,}"
    )
    print(f"  path:  {snap.root}")

    by_ext: Counter[str]= Counter()
    for f in snap.files:
        by_ext[PurePosixPath(f.path).suffix or "(none)"] += f.lines
    top= ", ".join(f"{ext} {n:,}" for ext, n in by_ext.most_common(8))
    print(f"  lines by extension: {top}")
    
    if snap.skipped:
        skipped = ", ".join(f"{k} {v}" for k, v in sorted(snap.skipped.items(), key=lambda kv: -kv[1]))
        print(f"  skipped: {skipped}")
    sym_file = snap.root.parent / SYMBOLS_NAME if snap.root else None
    if sym_file and sym_file.is_file() and (idx := SymbolIndex.from_json(sym_file.read_text())):
        kinds = Counter(sym.kind for sym in idx.symbols)
        top_kinds = ", ".join(f"{k} {n:,}" for k, n in kinds.most_common(5))
        print(f"  symbols: {len(idx.symbols):,} from {idx.files_indexed:,} files ({top_kinds})")
        if idx.unavailable_languages:
            print(f"  WARNING: no grammar for {', '.join(idx.unavailable_languages)} (offline?); "
                  f"run `cli.py grammars` when online")
    if snap.case_collisions:
        print(f"  WARNING: {len(snap.case_collisions)} path(s) dropped (case-insensitive clash):")
        for p in snap.case_collisions[:5]:
            print(f"    {p}")


def _cost(result: AgentResult)-> str:
    usd= estimate_cost(result.model, result.usage)
    return "" if usd is None else f", ~${usd:.3f}"

def _fmt_input(d: dict)-> str:
    return ", ".join(f"{k}={v!r}" for k, v in d.items() if v not in ("", None))

async def _ask(url: str, question: str, ref: str | None, settings: Settings, quiet: bool) -> tuple[Snapshot, AgentResult]:
    snap = await _ingest(url, ref)
    view = RepoView.from_snapshot(snap)
    if not quiet:
        print(f"{snap.slug} @ {snap.sha[:12]}  ·  {settings.provider}:{settings.model}", file=sys.stderr)

    def on_step(step: TraceStep) -> None:
        if not quiet:
            mark = "✗" if step.is_error else "→"
            print(f"  [{step.turn:>2}] {step.tool}({_fmt_input(step.input)})\n       {mark} {step.summary}",
                  file=sys.stderr)

    if settings.provider == "openai":
        from app.agent.openai_client import OpenAIClient
        client_cm = OpenAIClient(api_key=settings.openai_api_key)
    else:
        from anthropic import AsyncAnthropic
        client_cm = AsyncAnthropic(api_key=settings.anthropic_api_key, max_retries=3)

    async with client_cm as client:
        result = await run_agent(question, snap, view, client, settings, on_step=on_step)
    return snap, result


def _print_answer(snap:Snapshot,r: AgentResult)-> None:
    print()
    if r.status != "answered":
        print(f"[status: {r.status}]")
    print(r.answer or "(no answer)")
    if r.citations:
        print("\nCitations:")
        for c in r.citations:
            flag = "" if c.status == "verified" else f"  ({c.status})"
            print(f"  [{c.index}] {c.path}:{c.start_line}-{c.end_line}{flag}\n      {c.url}")
    rep = r.report
    notes = []
    if rep.repaired:
        notes.append("citations repaired after feedback")
    for d in rep.dropped:
        notes.append(f"dropped [{d.original_index}] {d.path}:{d.start_line}-{d.end_line}: {d.reason}")
    if rep.dangling_markers:
        notes.append(f"removed markers with no citation: {rep.dangling_markers}")
    for n in notes:
        print(f"  ! {n}", file=sys.stderr)
    u = r.usage
    print(
        f"\n[{r.status} · grounding {rep.grounding} · confidence {r.confidence or '-'} · "
        f"{r.tool_calls} tool calls · {r.turns} turns · "
        f"{r.duration_s:.1f}s · tokens in {u.input_tokens:,} + cached {u.cache_read_tokens:,} "
        f"(+{u.cache_write_tokens:,} written) / out {u.output_tokens:,}{_cost(r)}]",
        file=sys.stderr,
    )
   
def main()-> int:
    parser = argparse.ArgumentParser(prog="cli.py")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p_ingest = sub.add_parser("ingest", help="download + filter + cache a repo snapshot")
    p_ingest.add_argument("repo_url")
    p_ingest.add_argument("--ref", help="branch, tag or SHA (default: repo's default branch)")
    p_ingest.add_argument("--json", action="store_true", help="print the full manifest as JSON")
    p_tool = sub.add_parser("tool", help="run one agent tool against a repo")
    p_tool.add_argument("repo_url")
    p_tool.add_argument("name", help="list_directory | read_file | search_code")
    p_tool.add_argument("input", nargs="?", default="{}", help="tool input as JSON")
    p_tool.add_argument("--ref")
    p_ask = sub.add_parser("ask", help="ask the agent a question about a repo")
    p_ask.add_argument("repo_url")
    p_ask.add_argument("question")
    p_ask.add_argument("--ref")
    p_ask.add_argument("--model", help="override MODEL (e.g. claude-opus-5-5)")
    p_ask.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"])
    p_ask.add_argument("--max-tool-calls", type=int)
    p_ask.add_argument("--json", action="store_true", help="print the full result as JSON")
    sub.add_parser("schemas", help="print the tool schemas sent to the model")
    sub.add_parser("grammars", help="download tree-sitter grammars for all indexed languages")
    args = parser.parse_args()

    if args.cmd== "grammars":
        from tree_sitter_language_pack import cache_dir,prefetch
        prefetch(LANGUAGES)
        print(f"grammars ready for {', '.join(LANGUAGES)} in {cache_dir()}")
        return 0

    if args.cmd== "ask":
        overrides= {k: v for k, v in {
            "model":args.model,"effort": args.effort,"agent_max_tool_calls": args.max_tool_calls,
        }.items() if v is not None}
        settings = get_settings().model_copy(update=overrides)

        key_name, key = (
            ("OPENAI_API_KEY", settings.openai_api_key) if settings.provider == "openai"
            else ("ANTHROPIC_API_KEY", settings.anthropic_api_key)
        )   
        if not key:
            print(f"{key_name} is not set (add it to .env)", file=sys.stderr)
            return 2

        try:
            snap, result = asyncio.run(_ask(args.repo_url, args.question, args.ref, settings, args.json))
        except IngestError as e:
            print(f"error [{e.code}]: {e.message}", file=sys.stderr)
            return 1
        if args.json:
            from app.schemas import to_response

            print(to_response(snap, args.question, result).model_dump_json(indent=2))
        else:
            _print_answer(snap, result)
        return 0 if result.status == "answered" else 1

    if args.cmd == "schemas":
        print(json.dumps(tool_schemas(get_settings()), indent=2))
        return 0

    if args.cmd== "tool":
        try:
            tool_input=json.loads(args.input)
        except json.JSONDecodeError as e:
            print(f"input is not valid JSON: {e}", file=sys.stderr)
            return 2
        try:
            snap = asyncio.run(_ingest(args.repo_url, args.ref))
        except IngestError as e:
            print(f"error [{e.code}]: {e.message}", file=sys.stderr)
            return 1
        result = ToolRegistry(RepoView.from_snapshot(snap), get_settings()).call(args.name, tool_input)
        print(("ERROR: " if result.is_error else "") + result.text)
        if result.seen:
            spans = ", ".join(f"{r.path}:{r.start}-{r.end}" for r in result.seen)
            print(f"\n[seen: {spans}]", file=sys.stderr)
        return 1 if result.is_error else 0
    if args.cmd == "ingest":
        try:
            snap = asyncio.run(_ingest(args.repo_url, args.ref))
        except IngestError as e:
            print(f"error [{e.code}]: {e.message}", file=sys.stderr)
            return 1
        if args.json:
            print(snap.model_dump_json(indent=2))
        else:
            _print_summary(snap)
    return 0

        
if __name__== "__main__":
    sys.exit(main())