from __future__ import annotations
import argparse
import asyncio
import sys
from collections import Counter
from pathlib import PurePosixPath

from app.config import get_settings
from app.ingest.snapshot import Snapshot, SnapshotStore
from app.errors import IngestError
from app.ingest.github import GithubClient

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

def main()-> int:
    parser= argparse.ArgumentParser(prog="cli.py")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("ingest", help="download + filter + cache a repo snapshot")
    p.add_argument("repo_url")
    p.add_argument("--ref", help="branch, tag or SHA (default: the repo's default branch)")
    p.add_argument("--json", action="store_true", help="print the full manifest as JSON")
    args = parser.parse_args()

    if args.cmd== "ingest":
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