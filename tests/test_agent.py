import asyncio
import copy
import itertools
from datetime import UTC, datetime

import pytest
from anthropic.types import Message

from app.agent.answer import SUBMIT_ANSWER_TOOL
from app.agent.loop import run_agent
from app.agent.prompts import build_repo_brief
from app.config import Settings
from app.ingest.snapshot import Snapshot
from app.tools.workspace import LineRange
from tests.conftest import make_view

REPO = {
    "README.md": "# Kilo\nA tiny editor.\n",
    "kilo.c": "#include <stdio.h>\n\nvoid editorRefreshScreen(void) {\n    draw();\n}\n\nint main(void) {\n    editorRefreshScreen();\n    return 0;\n}\n",
}
_ids = itertools.count(1)

def msg(*blocks, stop="tool_use", usage=None):
    return Message.model_validate({
        "id": f"msg_{next(_ids)}", "type": "message", "role": "assistant", "model": "claude-sonnet-5-5",
        "content": list(blocks), "stop_reason": stop, "stop_sequence": None,
        "usage": usage or {"input_tokens": 100, "output_tokens": 20,"cache_read_input_tokens": 50, "cache_creation_input_tokens": 10},
    })

def tool(tool_name, /,**inp):
    return {"type":"tool_use", "id":f"toolu_{next(_ids)}", "name": tool_name, "input": inp}
def text(t):
    return {"type": "text", "text": t}
def submit(answer="Kilo is a tiny editor [1].", cites=(("README.md", 1, 2),), confidence="high"):
    return tool("submit_answer", answer=answer, confidence=confidence, citations=[{"path": p, "start_line": a, "end_line": b} for p, a, b in cites])

class ScriptedClient:
    def __init__(self, responses):
        self.responses =responses
        self.requests =[]
        self.messages=self

    async def create(self,**kwargs):
        self.requests.append(copy.deepcopy(kwargs))
        if not self.responses:
            raise AssertionError("agent made more requests than scripted")
        return self.responses.pop(0)

@pytest.fixture
def env(tmp_path):
    view = make_view(tmp_path, REPO, index=True)
    snap = Snapshot(
        owner="antirez", repo="kilo", ref="master", sha="c" * 40, created_at=datetime.now(UTC),
        total_lines=13, lines_by_kind={"code": 11, "test": 0, "docs": 2}, files=list(view.files.values()), skipped={}, case_collisions=[], root=view.root,
    )
    return snap, view

def run(env, responses, **settings_kw):
    snap, view = env
    client = ScriptedClient(responses)
    settings = Settings(**{"agent_max_tool_calls": 15, **settings_kw})
    result = asyncio.run(run_agent("How is the screen drawn?", snap, view, client, settings))
    return result, client

def test_tools_then_submit(env):
    result, client = run(env, [
        msg(text("Looking for the render function."), tool("get_function_definition", name="editorRefreshScreen")),
        msg(tool("search_code", query="editorRefreshScreen("), tool("read_file", path="kilo.c", start_line=7, end_line=10)),
        msg(submit("It renders in `editorRefreshScreen` [1].", [("kilo.c", 3, 5)])),
    ])
    assert result.status == "answered"
    assert result.answer.startswith("It renders")
    assert [(c.path, c.start_line, c.end_line, c.status) for c in result.citations] == [("kilo.c", 3, 5, "verified")]
    assert result.citations[0].url.endswith("/kilo.c#L3-L5")
    assert result.report.grounding == "verified" and not result.report.repaired
    assert result.confidence == "high"
    assert [s.tool for s in result.trace] == ["get_function_definition", "search_code", "read_file"]
    assert result.tool_calls == 3 and result.turns == 3
    assert result.usage.requests == 3 and result.usage.input_tokens == 300 and result.usage.cache_read_tokens == 150
    assert LineRange("README.md", 1, 2) in result.seen       # from the brief
    assert LineRange("kilo.c", 3, 5) in result.seen          # definition body
    assert LineRange("kilo.c", 7, 10) in result.seen         # read file

def test_request_shape(env):
    _, client = run(env, [msg(tool("list_directory", path="")), msg(submit())], model="claude-opus-5-5", effort="high")
    first, second = client.requests
    assert first["model"] == "claude-opus-5-5"
    assert first["output_config"] == {"effort": "high"}
    assert first["cache_control"] == {"type": "ephemeral"}
    assert "tool_choice" not in first  
    names = [t["name"] for t in first["tools"]]
    assert names == ["list_directory", "read_file", "search_code", "get_function_definition", "submit_answer"]
    assert first["tools"][-1] == SUBMIT_ANSWER_TOOL and SUBMIT_ANSWER_TOOL["strict"] is True
    assert "budget of 15 tool calls" in first["system"]
    assert first["tools"] == second["tools"] and first["system"] == second["system"]

    brief = first["messages"][0]["content"]
    assert "antirez/kilo at commit cccccccccccc" in brief and "<question>\nHow is the screen drawn?" in brief
    assistant, user = second["messages"][1], second["messages"][2]
    tu = assistant["content"][0]
    assert tu["type"] == "tool_use" and user["content"][0]["tool_use_id"] == tu["id"]
    assert user["content"][0]["content"].startswith("Repository root")

def test_thinking_blocks_round_trip(env):
    thinking = {"type": "thinking", "thinking": "I should look at main.", "signature": "sig-abc"}
    _, client = run(env, [msg(thinking, tool("read_file", path="kilo.c")), msg(submit())])
    replayed = client.requests[1]["messages"][1]["content"]
    assert replayed[0] == thinking  # unchanged, signature included
    assert replayed[1]["type"] == "tool_use" and set(replayed[1]) == {"type", "id", "name", "input"}

def test_parallel_calls_answered_in_order(env):
    a, b = tool("search_code", query="draw"), tool("read_file", path="missing.c")
    _, client = run(env, [msg(a, b), msg(submit())])
    results = client.requests[1]["messages"][2]["content"]
    assert [r["tool_use_id"] for r in results] == [a["id"], b["id"]]
    assert results[0]["is_error"] is False and results[1]["is_error"] is True
    assert "Did you mean: kilo.c" in results[1]["content"] or "not found" in results[1]["content"]

# budgets
def test_budget_warning_and_refusal(env):
    result,client =run(env,[
        msg(tool("search_code", query="a")),
        msg(tool("search_code", query="b")),
        msg(tool("search_code", query="c")),
        msg(tool("search_code", query="d")),  #over budget: not run
        msg(submit()),
    ],agent_max_tool_calls=3)
    contents=[r["messages"][-1]["content"][0]["content"] for r in client.requests[1:]]
    assert "[2 tool calls left.]" in contents[0]
    assert "[1 tool call left.]" in contents[1]
    assert "[Tool budget used up (3 calls). Call submit_answer next.]" in contents[2]
    refused= client.requests[4]["messages"][-1]["content"][0]
    assert refused["is_error"] and "budget (3 calls) is used up" in refused["content"]
    assert result.status == "answered" and result.tool_calls == 3

def test_budget_exhausted_if_model_never_submits(env):
    result, _ = run(env, [msg(tool("search_code", query="x"))] + [msg(text("still looking"), tool("search_code", query="y"))] * 2, agent_max_tool_calls=1)
    assert result.status == "budget_exhausted"
    assert result.answer == "still looking" and result.tool_calls == 1

def test_plain_text_answer_gets_one_nudge(env):
    result, client = run(env, [msg(text("It's drawn in editorRefreshScreen."), stop="end_turn"), msg(submit())])
    assert result.status == "answered"
    assert "Please call submit_answer" in client.requests[1]["messages"][-1]["content"]

def test_plain_text_twice_returns_text(env):
    result, _ = run(env, [msg(text("Answer A"), stop="end_turn"), msg(text("Answer B"), stop="end_turn")])
    assert result.status == "no_answer" and result.answer == "Answer B" and result.citations == []

def test_truncated_response_asks_for_shorter_answer(env):
    result, client = run(env, [msg(text("A very long ans"), stop="max_tokens"), msg(submit())])
    assert result.status == "answered"
    assert "cut off" in client.requests[1]["messages"][-1]["content"]

def test_invalid_submit_is_reported_back(env):
    bad = tool("submit_answer", answer="", citations=[], confidence="high")
    result, client = run(env, [msg(bad), msg(submit())])
    err = client.requests[1]["messages"][-1]["content"][0]
    assert err["is_error"] and "Invalid submit_answer input" in err["content"]
    assert result.status == "answered"

def test_refusal(env):
    result, _ = run(env, [msg(text("I can't help with that."), stop="refusal")])
    assert result.status == "refused" and result.answer == "I can't help with that."

def test_max_turns_hard_stop(env):
    responses = [msg(tool("no_such_tool")) for _ in range(10)]
    result, client = run(env, responses, agent_max_tool_calls=3)
    assert result.status == "budget_exhausted"
    assert len(client.requests) <= 3 + 4

# brief
def test_brief_content(env):
    snap,view= env
    brief, seen =build_repo_brief(snap, view,"  Where is main?  ")
    assert "2 files: 11 lines of code, 0 test, 2 docs" in brief
    assert "Symbol index: " in brief and " definitions (c)" in brief
    assert "Tree:\nRepository root" in brief
    assert "README.md (lines 1-2 of 2):" in brief and "  1 | # Kilo" in brief
    assert brief.endswith("<question>\nWhere is main?\n</question>")
    assert seen == [LineRange("README.md", 1, 2)]

# citation repair
def test_bad_citation_gets_repair_round(env):
    unseen = submit("main calls it [1].", [("kilo.c", 7, 10)])
    result, client = run(env, [
        msg(unseen),
        msg(tool("read_file", path="kilo.c", start_line=7, end_line=10)),
        msg(submit("main calls it [1].", [("kilo.c", 7, 10)])),
    ])
    feedback = client.requests[1]["messages"][-1]["content"][0]
    assert feedback["is_error"] and "never shown to you" in feedback["content"]
    assert result.status == "answered" and result.report.repaired
    assert result.report.grounding == "verified" and result.citations[0].start_line == 7

def test_repair_grants_extra_calls_past_budget(env):
    result, client = run(env, [
        msg(tool("search_code", query="x")),                      
        msg(submit("main calls it [1].", [("kilo.c", 7, 10)])),  
        msg(tool("read_file", path="kilo.c", start_line=7, end_line=10)),
        msg(submit("main calls it [1].", [("kilo.c", 7, 10)])),
    ], agent_max_tool_calls=1)
    read_result = client.requests[3]["messages"][-1]["content"][0]
    assert not read_result["is_error"] and "kilo.c (lines 7-10" in read_result["content"]
    assert result.status == "answered" and result.tool_calls == 2 and result.report.repaired

def test_second_bad_submit_is_cleaned_not_rejected(env):
    bad = lambda: submit("Kilo is tiny [1]. main draws [2].", [("README.md", 1, 2), ("kilo.c", 7, 10)])
    result, client = run(env, [msg(bad()), msg(bad())])
    assert len(client.requests) == 2  
    assert result.status == "answered" and not result.report.repaired
    assert result.answer == "Kilo is tiny [1]. main draws."
    assert [c.path for c in result.citations] == ["README.md"]
    assert result.report.grounding == "partial" and result.report.dropped[0].path == "kilo.c"

def test_no_repair_when_disabled(env):
    result, client = run(env, [msg(submit("x [1]", [("kilo.c", 7, 10)]))], agent_citation_repairs=0)
    assert len(client.requests) == 1 and result.report.grounding == "none" and result.answer == "x"

def test_json_response_shape(env):
    from app.schemas import AskResponse, to_response
    snap, _ = env
    result, _ = run(env, [msg(tool("read_file", path="kilo.c")), msg(submit("main [1].", [("kilo.c", 7, 10)]))])
    resp = to_response(snap, "How is the screen drawn?", result)
    again = AskResponse.model_validate_json(resp.model_dump_json())
    assert again.status == "answered" and again.grounding == "verified"
    assert again.repo.url == f"https://github.com/antirez/kilo/tree/{'c' * 40}"
    assert again.citations[0].url.endswith("kilo.c#L7-L10") and "7 | int main(void) {" in again.citations[0].snippet
    assert again.trace[0].tool == "read_file" and again.usage.requests == 2
