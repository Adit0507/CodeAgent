import io
import tarfile
import pytest
from pathlib import Path, PurePosixPath
from app.tools.workspace import RepoView
from app.ingest.filters import classify_kind,count_lines
from app.ingest.snapshot import FileEntry
from app.ingest.symbols import build_symbol_index

WRAPPER = "octo-hello-abc1234"

def make_tarball(path: Path, files: dict[str,bytes| str],*, symlinks:dict[str,str] |None= None,raw_names:dict[str,str] |None= None, wrapper:str= WRAPPER,)-> Path:
    with tarfile.open(path, "w:gz") as tf:
        root= tarfile.TarInfo(wrapper)
        root.type =tarfile.DIRTYPE
        tf.addfile(root)
        for name, data in files.items():
            b = data.encode() if isinstance(data, str) else data
            info = tarfile.TarInfo(f"{wrapper}/{name}")
            info.size = len(b)
            tf.addfile(info, io.BytesIO(b))
        for name, target in (symlinks or {}).items():
            info = tarfile.TarInfo(f"{wrapper}/{name}")
            info.type = tarfile.SYMTYPE
            info.linkname = target
            tf.addfile(info)
        for name, b in (raw_names or {}).items():
            info = tarfile.TarInfo(name)
            info.size = len(b)
            tf.addfile(info, io.BytesIO(b))

        return path

@pytest.fixture
def tarball(tmp_path):
    def _make(files,**kw):
        return make_tarball(tmp_path/ "repo.tar.gz", files,**kw)
    return _make

def make_view(tmp_path: Path, files: dict[str,str], *,index: bool= False)-> RepoView:
    root = tmp_path / "files"
    entries= []

    for path,text in files.items():
        out = root / path
        out.parent.mkdir(parents=True, exist_ok=True)
        data = text.encode()
        out.write_bytes(data)
        entries.append(FileEntry(path=path, lines=count_lines(data), size=len(data),kind=classify_kind(PurePosixPath(path))))

    symbols= build_symbol_index(root, [e.path for e in entries]) if index else None
    return RepoView(root,entries,symbols)