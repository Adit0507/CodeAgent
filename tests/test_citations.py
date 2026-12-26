from datetime import UTC, datetime

import pytest

from app.agent.answer import CitationIn
from app.agent.citations import citation_check, markers_in, repair_prompt, rewrite_markers
from app.ingest.snapshot import Snapshot
from app.tools.workspace import LineRange
from tests.conftest import make_view

SHA = "d" * 40
FILE = "".join(f"line {i}\n" for i in range(1, 101)) #100lines


@pytest.fixture
def env(tmp_path):
    view = make_view(tmp_path, {"src/Engine.py": FILE, "README.md": "# x\n"})
    snap = Snapshot(owner="o", repo="r", ref="main", sha=SHA, created_at=datetime.now(UTC), total_lines=101,lines_by_kind={"code": 100, "test": 0, "docs": 1}, files=list(view.files.values()),
                    skipped={}, case_collisions=[], root=view.root)
    return view, snap


def c(path, a, b):
    return CitationIn(path=path, start_line=a, end_line=b)


SEEN = [LineRange("src/Engine.py", 10, 30), LineRange("src/Engine.py", 31, 40), LineRange("src/Engine.py", 70, 75)]


def check(env, answer, cites, seen=SEEN):
    view, snap = env
    return citation_check(answer, cites, seen, view, snap)


# ---- per-citation outcomes -----------------------------------------------------
def test_verified_with_permalink_and_snippet(env):
    r = check(env, "Init happens here [1].", [c("src/Engine.py", 12, 14)])
    (cit,) = r.citations
    assert (cit.index, cit.status, cit.start_line, cit.end_line) == (1, "verified", 12, 14)
    assert cit.url == f"https://github.com/o/r/blob/{SHA}/src/Engine.py#L12-L14"
    assert cit.snippet == "12 | line 12\n13 | line 13\n14 | line 14"
    assert r.report.grounding == "verified" and not r.needs_repair and r.answer == "Init happens here [1]."

def test_adjacent_seen_ranges_merge(env):
    assert check(env, "x [1]", [c("src/Engine.py", 25, 38)]).citations[0].status == "verified"

def test_mostly_seen_is_trimmed(env):
    cit = check(env, "x [1]", [c("src/Engine.py", 68, 75)]).citations[0]  # 6 of 8 lines seen
    assert (cit.status, cit.start_line, cit.end_line) == ("trimmed", 70, 75)
    assert cit.url.endswith("#L70-L75")

@pytest.mark.parametrize("cite, reason, to_model", [
    (c("src/Engine.py", 50, 60), "never viewed", "never shown to you"),     # unseen
    (c("src/Engine.py", 72, 90), "never viewed", "never shown to you"),     # only 4 of 19 seen
    (c("src/nope.py", 1, 2), "no such file", "no such file"),
    (c("src/Engine.py", 500, 510), "outside the file (100 lines)", "outside the file (100 lines)"),
])
def test_dropped(env, cite, reason, to_model):
    r = check(env, "claim [1].", [cite])
    assert r.citations == [] and r.report.grounding == "none" and r.needs_repair
    assert reason in r.report.dropped[0].reason and to_model in r.problems[0]
    assert r.answer == "claim."  # marker and its space removed


def test_unseen_reason_lists_what_was_seen(env):
    r = check(env, "x [1]", [c("src/Engine.py", 50, 60)])
    assert "lines you saw in src/Engine.py: 10-40, 70-75" in r.problems[0]

def test_path_and_range_normalization(env):
    cit = check(env, "x [1]", [c("./SRC/engine.PY", 14, 12)]).citations[0]
    assert (cit.path, cit.start_line, cit.end_line) == ("src/Engine.py", 12, 14)  # real casing, swapped
    cit = check(env, "x [1]", [c("src/Engine.py", 98, 120)], seen=[LineRange("src/Engine.py", 90, 100)]).citations[0]
    assert (cit.start_line, cit.end_line, cit.status) == (98, 100, "verified")  # clamped to EOF
def test_long_snippet_is_capped(env):
    cit = check(env, "x [1]", [c("src/Engine.py", 10, 40)]).citations[0]
    assert cit.snippet.count("\n") == 12 and cit.snippet.endswith("… 19 more lines")


def test_drop_middle_renumbers(env):
    r = check(env, "A [1]. B [2]. C [3]. Both [1, 3].", [
        c("src/Engine.py", 10, 12), c("src/Engine.py", 50, 52), c("src/Engine.py", 70, 71),
    ])
    assert r.answer == "A [1]. B. C [2]. Both [1, 2]."
    assert [x.index for x in r.citations] == [1, 2] and r.citations[1].start_line == 70
    assert r.report.grounding == "partial" and r.report.dropped[0].original_index == 2


def test_dangling_markers_reported_and_removed(env):
    r = check(env, "A [1] and B [4].", [c("src/Engine.py", 10, 12)])
    assert r.report.dangling_markers == [4] and r.needs_repair
    assert r.answer == "A [1] and B."
    assert "marker [4]" in r.problems[0]

def test_unreferenced_citations_reported(env):
    r = check(env, "Only the first [1].", [c("src/Engine.py", 10, 12), c("src/Engine.py", 20, 22)])
    assert r.report.unreferenced == [2] and not r.needs_repair

def test_markers_in_code_and_links_untouched():
    text = "See `buf[2]` and\n```c\nx = arr[1];\n```\n[docs](https://x.y/[1]) and [1](http://a) but cite [2]."
    assert markers_in(text) == [2]
    out = rewrite_markers(text, {1: None, 2: 1})
    assert "`buf[2]`" in out and "arr[1];" in out and "[docs](https://x.y/[1])" in out and "[1](http://a)" in out
    assert out.endswith("but cite [1].")
def test_marker_ranges_and_spacing():
    assert markers_in("x [1-3] y [4, 5] z [6–7]") == [1, 2, 3, 4, 5, 6, 7]
    assert rewrite_markers("a [1-3] b", {1: 1, 2: None, 3: 2}) == "a [1, 2] b"
    assert rewrite_markers("Line one [1]\nLine two [2]", {1: None, 2: 1}) == "Line one\nLine two [1]"

def test_repair_prompt(env):
    r = check(env, "A [1] B [3]", [c("src/Engine.py", 50, 60)])
    p = repair_prompt(r, 2)
    assert "[1] src/Engine.py:50-60: these lines were never shown" in p
    assert "marker [3]" in p and "up to 2 more tool calls" in p
