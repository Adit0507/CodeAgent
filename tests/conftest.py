import io
import tarfile
import pytest
from pathlib import Path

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

