""" turning github url into a filtered,size check snapshot on disk, cached by commit sha"""

from __future__ import annotations
import asyncio
import shutil
import tarfile
import tempfile
from collections import Counter
from datetime import UTC,datetime
from dataclasses import dataclass,field
from pathlib import Path,PurePosixPath
from pydantic import BaseModel
from app.config import Settings
from app.errors import RepoTooLarge
from app.ingest.filters import KINDS,skip_reason_for_content, skip_reason_for_path,count_lines, classify_kind
from app.ingest.github import GithubClient,parse_github_url,ResolvedRepo
from app.ingest.symbols import build_symbol_index, save_symbol_index

MANIFEST_NAME = "manifest.json"
FILES_DIR = "files"

class FileEntry(BaseModel):
    path: str
    lines:int
    size: int
    kind: str # code, tests, docs
     
class Snapshot(BaseModel):
    owner: str
    repo:str
    ref: str
    sha: str
    created_at: datetime
    total_lines: int
    lines_by_kind: dict[str, int]  # code / test / docs
    files: list[FileEntry]
    skipped: dict[str, int]  # reason -> count
    case_collisions: list[str]  # paths dropped because they clash on a case-insensitive FS
    root: Path | None = None

    @property
    def slug(self)-> str:
        return f"{self.owner}/{self.repo}"

    @property
    def code_lines(self)-> int:
        return self.lines_by_kind.get("code",0)
    def permalink(self, path: str, start: int | None = None, end: int | None = None) -> str:
        url = f"https://github.com/{self.owner}/{self.repo}/blob/{self.sha}/{path}"
        if start:
            url += f"#L{start}" + (f"-L{end}" if end and end != start else "")
        return url

#extraction
@dataclass
class ExtractLimits:
    max_code_lines: int
    max_total_lines:int
    max_files: int
    max_file_bytes: int
    max_members: int

@dataclass
class ExtractResult:
    files: list[FileEntry]=field(default_factory=list)
    total_lines: int=0
    lines_by_kind: Counter = field(default_factory=Counter)
    skipped: Counter = field(default_factory=Counter)
    case_collisions: list[str] = field(default_factory=list)

def _repo_relative(member_name: str)-> PurePosixPath |None:
    p= PurePosixPath(member_name)
    if p.is_absolute():
        return None

    parts= p.parts[1:]
    if not parts or any(part in ("", ".", "..") for part in parts):
        return None
    return PurePosixPath(*parts)

def extract_tarball(tar_path: Path, dest:Path,limits: ExtractLimits)-> ExtractResult:
    """ extract only wanted files from tar path into dest """
    dest.mkdir(parents=True,exist_ok=True)
    res= ExtractResult()
    seen_files: set[str]= set()
    dir_casing: dict[str, str] = {} 
    top_all: Counter= Counter()
    top_code: Counter= Counter()
    n_files= 0
    over= False

    with tarfile.open(tar_path, mode="r:gz") as tf:
        for i, member in enumerate(tf):
            if i>= limits.max_members:
                raise RepoTooLarge(f"archive has more than {limits.max_members} entries")
            if member.isdir():
                continue
            rel=_repo_relative(member.name)
            if rel is None:
                res.skipped["unsafe_or_meta" if member.isreg() else "non_regular"] +=1
                continue
            if not member.isreg():
                res.skipped["symlink" if (member.issym() or member.islnk()) else "non_regular"] += 1
                continue

            reason = skip_reason_for_path(rel)
            if reason is None and member.size > limits.max_file_bytes:
                reason = "too_large"
            if reason:
                res.skipped[reason] += 1
                continue

            if _collides(rel, seen_files, dir_casing):
                res.skipped["case_collision"] += 1
                res.case_collisions.append(str(rel))
                continue

            fobj = tf.extractfile(member)
            data = fobj.read() if fobj else b""
            reason = skip_reason_for_content(data)
            if reason:
                res.skipped[reason] += 1
                continue

            lines= count_lines(data)
            kind = classify_kind(rel)
            res.total_lines += lines
            res.lines_by_kind[kind] += lines
            n_files += 1
            top = rel.parts[0] + "/" if len(rel.parts) > 1 else "(root files)"
            top_all[top] += lines
            if kind == "code":
                top_code[top] += lines
            _register(rel, seen_files, dir_casing)

            if res.lines_by_kind["code"] > limits.max_code_lines or res.total_lines > limits.max_total_lines or n_files> limits.max_files:
                over= True
            if over:
                continue
            out = dest.joinpath(*rel.parts)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(data)
            res.files.append(FileEntry(path=str(rel), lines=lines, size=len(data), kind=kind))

    if over:
        raise RepoTooLarge(_too_large_message(res, n_files, limits,top_all,top_code))

    res.files.sort(key=lambda f:f.path)
    return res


def _too_large_message(res: ExtractResult, n_files: int, limits: ExtractLimits, top_all: Counter, top_code: Counter)-> str:
    code= res.lines_by_kind["code"]
    if code > limits.max_code_lines:
        what = f"{code:,} lines of code (limit {limits.max_code_lines:,}; tests and docs don't count)"
        top = top_code
    elif res.total_lines > limits.max_total_lines:
        what = f"{res.total_lines:,} lines in total (limit {limits.max_total_lines:,})"
        top = top_all
    else:
        what, top = f"{n_files:,} files (limit {limits.max_files:,})", top_all
    split = ", ".join(f"{k} {res.lines_by_kind[k]:,}" for k in KINDS)
    biggest = ", ".join(f"{d} {n:,}" for d, n in top.most_common(4))
    return f"repo has {what} after filtering. Split: {split}. Largest dirs: {biggest}"



def _register(rel:PurePosixPath, seen_files: set[str],dir_casing: dict[str, str])-> None:
    seen_files.add(str(rel).casefold())
    parents= rel.parts[:-1]
    for depth in range(1, len(parents) + 1):
        actual = "/".join(parents[:depth])
        dir_casing.setdefault(actual.casefold(), actual)


def _collides(rel: PurePosixPath, seen_files: set[str], dir_casing: dict[str, str]) -> bool:
    if str(rel).casefold() in seen_files:
        return True
    parents = rel.parts[:-1]
    for depth in range(1, len(parents) + 1):
        actual = "/".join(parents[:depth])
        first = dir_casing.get(actual.casefold())
        if first is not None and first != actual:
            return True
    return False

# store
class SnapshotStore:
    def __init__(self,settings: Settings, github: GithubClient):
        self._settings=settings
        self._github= github
        self._locks: dict[str,asyncio.Lock] ={}

    @property
    def limits(self)-> ExtractLimits:
        s =self._settings
        return ExtractLimits(max_code_lines=s.max_code_lines,
        max_total_lines=s.max_total_lines,
        max_files=s.max_repo_files,
        max_file_bytes=s.max_file_bytes,
        max_members=s.max_tar_members,)

    async def get(self, repo_url: str, ref: str | None = None) -> Snapshot:
        """URL -> resolved SHA -> cached snapshot (building it if needed)."""
        resolved = await self._github.resolve(parse_github_url(repo_url, ref))
        final = self._dir_for(resolved)
        lock = self._locks.setdefault(str(final), asyncio.Lock())
        async with lock:
            cached = load_snapshot(final)
            if cached is not None:
                return cached
            return await self._build(resolved, final)

    def _dir_for(self, r: ResolvedRepo) -> Path:
        return self._settings.cache_dir / r.owner.lower() / r.repo.lower() / r.sha
    async def _build(self, resolved: ResolvedRepo, final: Path) -> Snapshot:
        final.parent.mkdir(parents=True, exist_ok=True)
        tmp = Path(tempfile.mkdtemp(prefix=f".tmp-{resolved.sha[:7]}-", dir=final.parent))
        try:
            tar_path = tmp / "repo.tar.gz"
            await self._github.download_tarball(
                resolved, tar_path, max_bytes=self._settings.max_tarball_bytes
            )
            result = await asyncio.to_thread(extract_tarball, tar_path, tmp / FILES_DIR, self.limits)
            tar_path.unlink()
            index = await asyncio.to_thread(
                build_symbol_index, tmp / FILES_DIR, [f.path for f in result.files]
            )
            save_symbol_index(index, tmp)

            snap = Snapshot(
                owner=resolved.owner,
                repo=resolved.repo,
                ref=resolved.ref,
                sha=resolved.sha,
                created_at=datetime.now(UTC),
                total_lines=result.total_lines,
                lines_by_kind={k: result.lines_by_kind[k] for k in KINDS},
                files=result.files,
                skipped=dict(result.skipped),
                case_collisions=result.case_collisions,
            )
            (tmp / MANIFEST_NAME).write_text(snap.model_dump_json(exclude={"root"}, indent=2))
            try:
                tmp.rename(final)
            except OSError:
                shutil.rmtree(tmp, ignore_errors=True)
                existing = load_snapshot(final)
                if existing is None:
                    raise
                return existing
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            raise

        snap.root = final / FILES_DIR
        return snap


def load_snapshot(snapshot_dir: Path) -> Snapshot | None:
    manifest = snapshot_dir / MANIFEST_NAME
    if not manifest.is_file():
        return None
    snap = Snapshot.model_validate_json(manifest.read_text())
    snap.root = snapshot_dir / FILES_DIR
    return snap
