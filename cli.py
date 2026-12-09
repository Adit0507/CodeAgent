from __future__ import annotations
import argparse
import asyncio
import sys
import json
from collections import Counter
from pathlib import PurePosixPath

from app.config import get_settings
from app.ingest.snapshot import Snapshot, SnapshotStore
from app.errors import IngestError
from app.ingest.github import GithubClient
from app.tools.registry import tool_schemas, ToolRegistry
from app.tools.workspace import RepoView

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
    print("  lines by extension: " + ", ".join(f"{e} {n:,}" for e, n in by_ext.most_common(8)))

    if snap.skipped:
        skipped = sorted(snap.skipped.items(), key=lambda kv: -kv[1])
        print("  skipped: " + ", ".join(f"{reason} {n}" for reason, n in skipped))
    if snap.case_collisions:
        print(f"  WARNING: {len(snap.case_collisions)} path(s) dropped (case-insensitive clash):")
        for p in snap.case_collisions[:5]:
            print(f"    {p}")

def _cmd_ingest(args) -> int:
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

def _cmd_tool(args) -> int:
    try:
        tool_input = json.loads(args.input)
    except json.JSONDecodeError as e:
        print(f"input is not valid JSON: {e}", file=sys.stderr)
        return 2
    try:
        snap = asyncio.run(_ingest(args.repo_url, args.ref))
    except IngestError as e:
        print(f"error [{e.code}]: {e.message}", file=sys.stderr)
        return 1

    view = RepoView.from_snapshot(snap)
    result = ToolRegistry(view, get_settings()).call(args.name, tool_input)
    print(("ERROR: " if result.is_error else "") + result.text)
    if result.seen:
        spans = ", ".join(f"{r.path}:{r.start}-{r.end}" for r in result.seen)
        print(f"\n[seen: {spans}]", file=sys.stderr)
    return 1 if result.is_error else 0

def _cmd_schemas(args) -> int:
    print(json.dumps(tool_schemas(get_settings()), indent=2))
    return 0

def main()-> int:
    parser= argparse.ArgumentParser(prog="cli.py")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("ingest", help="download + filter + cache a repo snapshot")
    p.add_argument("repo_url")
    p.add_argument("--ref", help="branch, tag or SHA (default: the repo's default branch)")
    p.add_argument("--json", action="store_true", help="print the full manifest as JSON")
    p.set_defaults(func=_cmd_ingest)

    p_tool = sub.add_parser("tool", help="run one agent tool against a repo")
    p_tool.add_argument("repo_url")
    p_tool.add_argument("name", help="list_directory | read_file | search_code")
    p_tool.add_argument("input", nargs="?", default="{}", help="tool input as JSON")
    p_tool.add_argument("--ref")
    p_tool.set_defaults(func=_cmd_tool)

    p= sub.add_parser("schemas",help="print the tool schemas sent to the model")
    p.set_defaults(func=_cmd_schemas)

    args = parser.parse_args()
    return args.func(args)
   
if __name__== "__main__":
    sys.exit(main())