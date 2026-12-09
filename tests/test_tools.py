import pytest

from app.config import Settings
from app.errors import ToolError
from app.tools.fs import list_directory, read_file
from app.tools.registry import ToolRegistry
from app.tools.search import search_code
from app.tools.workspace import LineRange
from tests.conftest import make_view

SERVER = "\n".join([
    "import os",
    "",
    "def handle_request(req):",
    "    user = load_user(req)",
    "    return render(user)",
    "",
    "def load_user(req):",
    "    return req.user",
]) + "\n"

REPO = {
    "README.md": "# Demo\nRun `python -m app`.\n",
    "app/__init__.py": "",
    "app/server.py": SERVER,
    "app/render.py": "def render(user):\n    return f'<p>{user}</p>'\n",
    "app/util/strings.py": "def slug(s):\n    return s.lower()\n",
    "tests/test_server.py": "from app.server import handle_request\n\ndef test_handle_request():\n    assert handle_request\n",
    "docs/guide.md": "Call handle_request(req) to serve.\n",
}

@pytest.fixture
def view(tmp_path):
    return make_view(tmp_path, REPO)

# paths
@pytest.mark.parametrize("given", ["app/server.py", "./app/server.py", "/app/server.py","app\\server.py", "APP/Server.PY", " app//server.py "])
def test_resolve_file_lenient_forms_return_canonical(view, given):
    assert view.resolve_file(given) == "app/server.py"

@pytest.mark.parametrize("bad", ["../etc/passwd", "app/../../secret", "..", "a/\x00b"])
def test_escape_attempts_rejected(view, bad):
    with pytest.raises(ToolError):
        view.resolve_file(bad)

def test_missing_file_suggests(view):
    with pytest.raises(ToolError, match="Did you mean: app/server.py"):
        view.resolve_file("server.py")
    with pytest.raises(ToolError, match="Did you mean: app/server.py"):
        view.resolve_file("app/sever.py")

def test_dir_vs_file_errors(view):
    with pytest.raises(ToolError, match="is a directory"):
        view.resolve_file("app")
    with pytest.raises(ToolError, match="is a file"):
        view.resolve_dir("app/server.py")

def test_files_outside_manifest_unreachable(tmp_path, view):
    (view.root / "app" / "sneaky.py").write_text("secret\n")  # on disk, not in manifest
    with pytest.raises(ToolError, match="not found"):
        view.resolve_file("app/sneaky.py")

def test_line_splitting_matches_github(tmp_path):
    v = make_view(tmp_path, {"a.txt": "one\r\ntwo\x0cstill two\nthree", "b.txt": "x\n\n"})
    assert v.lines("a.txt") == ["one", "two\x0cstill two", "three"]
    assert v.lines("b.txt") == ["x", ""]
    assert len(v.lines("a.txt")) == v.files["a.txt"].lines

# list directory
def test_list_root(view):
    text = list_directory(view, "").text
    assert text.splitlines()[0] == "Repository root (7 files, 19 lines)"
    assert "  app/  (4 files, 12 lines)" in text
    assert "    util/  (1 file, 2 lines)" in text
    assert "    server.py  (8 lines)" in text
    assert "strings.py" not in text  # depth 2 stops above util/'s files
    assert "test_server.py  (4 lines, test)" in text
    assert "__init__.py  (0 lines)" in text
    assert "README.md  (2 lines, docs)" in text

def test_list_collapses_single_dir_chains(tmp_path):
    v = make_view(tmp_path, {
        "src/main/java/com/acme/App.java": "class App {}\n",
        "src/main/java/com/acme/Util.java": "class Util {}\n",
        "pom.xml": "<project/>\n",
    })
    text = list_directory(v, "", depth=2).text
    assert "  src/main/java/com/acme/  (2 files, 2 lines)" in text
    assert "    App.java  (1 line)" in text
    sub = list_directory(v, "src/main", depth=1).text
    assert "  java/com/acme/  (2 files" in sub

def test_list_subdir_and_depth(view):
    text = list_directory(view, "app/", depth=3).text
    assert text.startswith("app/ (4 files, 12 lines)")
    assert "strings.py" in text

def test_list_auto_reduces_depth(view):
    text = list_directory(view, "", depth=3, max_entries=8).text
    assert "(showing depth 1" in text
    assert "server.py" not in text

def test_list_truncates(view):
    text = list_directory(view, "", depth=1, max_entries=2).text
    assert "truncated at 2 entries" in text

# read file
def test_read_whole_small_file(view):
    out = read_file(view, "app/server.py")
    lines = out.text.splitlines()
    assert lines[0] == "app/server.py (lines 1-8 of 8)"
    assert lines[3] == "3 | def handle_request(req):"
    assert out.seen == [LineRange("app/server.py", 1, 8)]


def test_read_range_and_continuation(tmp_path):
    v = make_view(tmp_path, {"big.py": "".join(f"line{i}\n" for i in range(1, 1001))})
    out = read_file(v, "big.py", 10, 12)
    assert out.text.splitlines() == ["big.py (lines 10-12 of 1000)", "10 | line10", "11 | line11", "12 | line12"]

    out = read_file(v, "big.py", max_lines=300)
    assert "(lines 1-300 of 1000)" in out.text
    assert "next start_line=301" in out.text
    assert out.seen == [LineRange("big.py", 1, 300)]

    out = read_file(v, "big.py", 1, 900, max_lines=300)
    assert "600 more requested lines not shown" in out.text and "start_line=301" in out.text

    out = read_file(v, "big.py", 990, 5000)  # end clamped, no continuation note
    assert out.text.splitlines()[0] == "big.py (lines 990-1000 of 1000)"
    assert "more" not in out.text

def test_read_errors(view):
    with pytest.raises(ToolError, match="past the end"):
        read_file(view, "app/server.py", 50)
    with pytest.raises(ToolError, match="before start_line"):
        read_file(view, "app/server.py", 5, 2)

def test_read_empty_and_long_lines(tmp_path):
    v = make_view(tmp_path, {"e.py": "", "l.py": "x" * 1000 + "\n"})
    assert read_file(v, "e.py").text == "e.py is empty"
    assert "…[+600 chars]" in read_file(v, "l.py", max_line_chars=400).text

#search_code
def test_search_literal_orders_code_first(view):
    out = search_code(view, "handle_request(")
    text = out.text
    assert text.startswith("3 matches in 3 files for 'handle_request('")
    assert text.index("app/server.py") < text.index("tests/test_server.py  [test]")
    assert text.index("app/server.py") < text.index("docs/guide.md  [docs]")
    assert "  3: def handle_request(req):" in text
    assert LineRange("app/server.py", 3, 3) in out.seen


def test_search_case_and_regex(view):
    assert "No matches" in search_code(view, "HANDLE_REQUEST", case_sensitive=True).text
    out = search_code(view, r"def \w+_user", is_regex=True)
    assert "7: def load_user(req):" in out.text
    with pytest.raises(ToolError, match="invalid regex"):
        search_code(view, "foo(", is_regex=True)

def test_search_path_filters(view):
    assert "tests/" not in search_code(view, "handle_request", path="app/").text
    only_tests = search_code(view, "handle_request", path="tests")
    assert only_tests.text.startswith("3 matches in 1 files")
    assert "1 matches in 1 files" in search_code(view, "return", path="*render.py").text
    assert "app/util/strings.py" in search_code(view, "lower", path="app/**/*.py").text
    assert "1 matches" in search_code(view, "import", path="app/server.py").text
    with pytest.raises(ToolError, match="not found"):
        search_code(view, "x", path="nope/")


def test_search_context_merges_windows(view):
    out = search_code(view, "user", path="app/server.py", context_lines=1)
    # matches on 4,5,7,8 -> windows [3-6] and [6-8] merge into one block 3-8
    assert out.seen == [LineRange("app/server.py", 3, 8)]
    assert "  3- def handle_request(req):" in out.text
    assert "  4:     user = load_user(req)" in out.text
    assert "--" not in out.text


def test_search_caps_and_overflow(tmp_path):
    files = {f"m{i}.py": "hit\n" * 10 for i in range(10)}
    v = make_view(tmp_path, files)
    out = search_code(v, "hit", max_matches=25, max_per_file=10)
    assert out.text.startswith("100 matches in 10 files for 'hit' (showing 25;")
    assert "… 5 more matches in this file" in out.text
    assert "Also matches (not shown): m3.py (10)" in out.text
#registry
@pytest.fixture
def registry(view):
    return ToolRegistry(view, Settings(read_max_lines=300))


def test_schemas_shape(registry):
    schemas = {s["name"]: s for s in registry.schemas()}
    assert set(schemas) == {"list_directory", "read_file", "search_code", "get_function_definition"}
    rf = schemas["read_file"]
    assert "300 lines per call" in rf["description"]
    assert rf["input_schema"]["required"] == ["path"]
    assert "title" not in str(rf["input_schema"])
    assert rf["input_schema"]["additionalProperties"] is False

def test_call_ok(registry):
    r = registry.call("read_file", {"path": "app/render.py"})
    assert not r.is_error and "def render" in r.text
    assert r.seen == [LineRange("app/render.py", 1, 2)]

@pytest.mark.parametrize(
    "name, args, expect",
    [
        ("read_file", {}, "path: Field required"),
        ("read_file", {"path": "a", "start_line": 0}, "start_line"),
        ("read_file", {"path": "a.py", "bogus": 1}, "bogus: Extra inputs"),
        ("read_file", {"path": "../x"}, "not allowed"),
        ("list_directory", {"depth": 9}, "depth"),
        ("search_code", {"query": ""}, "query"),
        ("nope", {}, "unknown tool"),
    ],
)
def test_call_errors_become_results(registry, name, args, expect):
    r = registry.call(name, args)
    assert r.is_error and expect in r.text
