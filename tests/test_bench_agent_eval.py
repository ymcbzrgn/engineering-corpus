"""Agent-level numbers: what an agent's reply cites, the design-explorer's table read as a map and scored
against the mechanism labels, and the tokens that reach the main conversation per cited finding."""

import json
from pathlib import Path
from typing import Any

import pytest

from engineering_corpus.bench.agent_eval import (
    Citation,
    TraceError,
    agent_page,
    citations,
    main,
    map_from_reply,
    messages_from_session,
    messages_from_trace,
    score_reply,
    session_stats,
    tokens_per_finding,
)
from engineering_corpus.bench.explore_eval import load_labels

A, B, C, D = "github.com/o1/a", "github.com/o2/b", "github.com/o3/c", "github.com/o4/d"

TABLE = """Here are the options.

| Approach | How it works | Repos | Dependencies | Trade-offs | Licence |
|---|---|---|---|---|---|
| Queue | a queue | o1/a@1111111 src/q.py:10-30, github.com/o2/b@2222222 lib/q.py:5 | none | simple | MIT |
| Polling | a loop polls | o3/c@3333333 poll.go:7 | none | slow | MIT |
| Event bus | publish and subscribe | o4/d@4444444 bus.ts:1-9 and o3/c@3333333 bus.ts:2 | redis | parts | MIT |

I would start from the queue.
"""


def labels_for(tmp_path: Path) -> Any:
    path = tmp_path / "labels.json"
    entry = {
        "mechanisms": {"queue": "a queue", "poll": "polling"},
        "repos": {A: "queue", B: "queue", C: "poll", D: "poll"},
    }
    path.write_text(json.dumps({"p1": entry}), encoding="utf-8")
    return load_labels(path, {"p1"})["p1"]


def test_citations_are_repo_at_sha_path_line_with_or_without_github_com_and_counted_once():
    text = "see o1/a@1111111 src/q.py:10-30 and github.com/o1/a@1111111 src/q.py:10 and o2/b@abcdef0 lib/x.py:5."
    got = citations(text)
    assert got == [Citation("o1/a", "1111111", "src/q.py", 10), Citation("o2/b", "abcdef0", "lib/x.py", 5)]
    assert citations("no citation here, only o1/a mentioned") == []


def test_the_table_with_the_most_cited_repos_becomes_options_and_a_single_owner_row_becomes_a_lead(tmp_path: Path):
    view = map_from_reply(TABLE)
    assert [sorted(o.repos) for o in view.options] == [[A, B], [C, D]]
    assert [o.backing for o in view.options] == [2, 2]
    assert view.status == "ok"
    # the one-owner row ("Polling", repo c only) is not an option, and c already sits in the event bus option
    assert view.leads == ()
    lone = map_from_reply("| Approach | Repos |\n|---|---|\n| Solo | o1/a@1111111 x.py:1 |\n")
    assert (lone.options, lone.leads, lone.status) == ((), (A,), "few_options")


def test_a_reply_with_no_table_is_an_empty_map_with_few_options():
    view = map_from_reply("I looked and found nothing to cite.")
    assert (view.status, view.options, view.leads) == ("few_options", (), ())


def test_a_reply_is_scored_against_the_labels_like_a_served_map(tmp_path: Path):
    labels = labels_for(tmp_path)
    row = score_reply("p1", TABLE, labels)
    assert row.problem == "p1"
    assert row.covered == ("poll", "queue"), "the c+d option leads with poll and the a+b option with queue"
    assert row.options == 2
    assert row.members == 4 and row.pure_members == 4


def test_repos_the_labels_do_not_know_count_against_the_reply_as_unlabelled(tmp_path: Path):
    labels = labels_for(tmp_path)
    reply = "| Approach | Repos |\n|---|---|\n| Mystery | x1/y@1111111 a.py:1, x2/z@2222222 b.py:2 |\n"
    row = score_reply("p1", reply, labels)
    assert row.unlabelled_members == 2 and row.pure_members == 0


def event(kind: str, text: str, **extra: Any) -> dict[str, Any]:
    return {"type": kind, "text": text, **extra}


def test_tokens_reaching_the_main_conversation_are_counted_per_distinct_cited_finding():
    # The main conversation received the subagent's report (one tool result) and wrote an answer citing two findings.
    trace = [
        {"role": "user", "content": "how do I retry?"},
        {"role": "assistant", "content": [{"type": "tool_use", "id": "t1", "name": "Agent", "input": {}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "word " * 100}]},
        {"role": "assistant", "content": "Use o1/a@1111111 src/q.py:10 or o2/b@2222222 lib/q.py:5."},
    ]
    got = tokens_per_finding(trace)
    assert got["findings"] == 2
    assert got["main_tokens"] >= 100
    assert got["tokens_per_finding"] == pytest.approx(got["main_tokens"] / 2)


def test_a_trace_with_no_citation_has_no_per_finding_figure_and_an_unreadable_trace_is_named():
    trace = [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "nothing to cite"}]
    assert tokens_per_finding(trace)["tokens_per_finding"] is None
    with pytest.raises(TraceError, match="message"):
        tokens_per_finding([{"unexpected": 1}])


def test_main_scores_the_reply_files_and_writes_the_report(tmp_path: Path):
    labels = tmp_path / "labels.json"
    labels.write_text(
        json.dumps(
            {"p1": {"mechanisms": {"queue": "q", "poll": "p"}, "repos": {A: "queue", B: "queue", C: "poll", D: "poll"}}}
        ),
        encoding="utf-8",
    )
    (tmp_path / "p1.md").write_text(TABLE, encoding="utf-8")
    out = tmp_path / "out.json"
    assert main(["--labels", str(labels), "--replies", str(tmp_path), "--out", str(out)]) == 0
    report = json.loads(out.read_text(encoding="utf-8"))
    assert report["explore"]["all"]["coverage"] == 1.0
    assert report["problems"]["p1"]["findings"] == 5


def row(kind: str, message: dict[str, Any] | None = None, **extra: Any) -> dict[str, Any]:
    return {
        "type": kind,
        "isSidechain": False,
        "timestamp": "2026-11-12T19:00:00.000Z",
        **extra,
        **({"message": message} if message else {}),
    }


def write_session(path: Path, rows: list[dict[str, Any]]) -> Path:
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return path


USAGE = {"input_tokens": 2, "cache_creation_input_tokens": 100, "cache_read_input_tokens": 1000, "output_tokens": 50}


def session_rows() -> list[dict[str, Any]]:
    """A session as Claude Code writes it: one record per content block, all of a model message sharing its id."""
    think = {"type": "thinking", "thinking": ""}
    use = {"type": "tool_use", "id": "t1", "name": "Agent", "input": {}}
    answer = {"type": "text", "text": "Use o1/a@1111111 src/q.py:10."}
    return [
        row("queue-operation", operation="enqueue"),
        row("user", {"role": "user", "content": "how do I retry?"}),
        row(
            "assistant",
            {
                "id": "m1",
                "role": "assistant",
                "content": [think],
                "usage": {**USAGE, "output_tokens_details": {"thinking_tokens": 40}},
            },
        ),
        row(
            "assistant",
            {
                "id": "m1",
                "role": "assistant",
                "content": [use],
                "usage": {**USAGE, "output_tokens_details": {"thinking_tokens": 40}},
            },
        ),
        row(
            "user", {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "word " * 50}]}
        ),
        row("assistant", {"id": "m2", "role": "assistant", "content": [answer], "usage": USAGE}),
        row(
            "assistant",
            {"id": "s1", "role": "assistant", "content": [{"type": "text", "text": "subagent"}], "usage": USAGE},
            isSidechain=True,
        ),
    ]


def test_a_session_file_becomes_the_main_conversations_messages_with_streamed_blocks_merged(tmp_path: Path):
    messages = messages_from_session(write_session(tmp_path / "s.jsonl", session_rows()))
    assert [m["role"] for m in messages] == ["user", "assistant", "user", "assistant"]
    assert [b["type"] for b in messages[1]["content"]] == ["thinking", "tool_use"], "one message, both its blocks"
    got = tokens_per_finding(messages)
    assert got["findings"] == 1 and got["main_tokens"] >= 50, "the final answer is the last whole message"


def test_session_stats_count_model_calls_tool_calls_and_tokens_once_per_message(tmp_path: Path):
    stats = session_stats(write_session(tmp_path / "s.jsonl", session_rows()))
    # m1 has two records but is one model call; the sidechain record is a different conversation
    assert stats["model_calls"] == 2
    assert stats["tool_calls"] == {"Agent": 1}
    assert stats["output_tokens"] == 100 and stats["thinking_tokens"] == 40
    assert stats["cache_read_tokens"] == 2000 and stats["cache_write_tokens"] == 200
    assert stats["seconds"] == 0.0


def test_session_stats_of_a_sidechain_file_count_that_conversation(tmp_path: Path):
    rows = [{**r, "isSidechain": True} for r in session_rows()]
    assert session_stats(write_session(tmp_path / "agent.jsonl", rows), sidechain=True)["model_calls"] == 3


def test_a_subagents_file_is_read_as_a_conversation_when_asked_and_the_main_reader_skips_it(tmp_path: Path):
    rows = [{**r, "isSidechain": True} for r in session_rows()]
    path = write_session(tmp_path / "agent.jsonl", rows)
    assert messages_from_session(path) == [], "the main conversation has none of a subagent's records"
    messages = messages_from_session(path, sidechain=True)
    assert [m["role"] for m in messages] == ["user", "assistant", "user", "assistant", "assistant"]


# The harness appends the agent's id and usage to the page it hands back (seen on a real run, 2026-11-13).
FOOTED = (
    "the page\nagentId: ad65315cb9c30f14e\n<usage>subagent_tokens: 280237\ntool_uses: 52\nduration_ms: 733278</usage>"
)


def test_the_harness_trace_gives_the_subagents_messages_by_the_tool_call_that_spawned_it(tmp_path: Path):
    """`claude plugin eval` writes one trace.jsonl per run: the main conversation's events have no parent, the spawned
    agent's carry the id of the Agent call (checked on a finished run of the prior-art researcher, 2026-11-13)."""

    def event(kind: str, content: list[dict[str, Any]], parent: str | None = None, **extra: Any) -> dict[str, Any]:
        message = {"role": kind, "content": content, **extra}
        return {"type": kind, "message": message, "parent_tool_use_id": parent}

    def use(identifier: str, name: str) -> dict[str, Any]:
        return {"type": "tool_use", "id": identifier, "name": name, "input": {}}

    rows = [
        {"type": "system", "subtype": "init"},
        event("assistant", [use("g1", "Agent")], None, id="m1"),
        event("user", [{"type": "text", "text": "the task"}], "g1"),
        event("assistant", [use("c1", "corpus_search")], "g1", id="s1"),
        event("user", [{"type": "tool_result", "tool_use_id": "c1", "content": "a"}], "g1"),
        event("assistant", [use("c2", "corpus_read")], "g1", id="s1"),
        event("user", [{"type": "tool_result", "tool_use_id": "c2", "content": "b"}], "g1"),
        {"type": "system", "subtype": "task_progress"},
        event("user", [{"type": "tool_result", "tool_use_id": "g1", "content": [{"type": "text", "text": FOOTED}]}]),
        event("assistant", [{"type": "text", "text": "relayed"}], None, id="m2"),
        {"type": "result", "subtype": "success"},
    ]
    path = write_session(tmp_path / "trace.jsonl", rows)
    sub = messages_from_trace(path, subagent=True)
    assert [m["role"] for m in sub] == ["user", "assistant", "user", "user"]
    assert [b["name"] for b in sub[1]["content"]] == ["corpus_search", "corpus_read"], "one model message, both calls"
    assert agent_page(path) == "the page", "the agent's page is the result of the Agent call in the main conversation"
    main_conversation = messages_from_trace(path, subagent=False)
    assert [m["role"] for m in main_conversation] == ["assistant", "user", "assistant"]
    assert agent_page(write_session(tmp_path / "none.jsonl", [{"type": "result"}])) == "", "no Agent call, no page"
    assert messages_from_trace(path, subagent=True)[1]["id"] == "s1"


def test_a_session_file_that_is_not_json_lines_is_named(tmp_path: Path):
    path = tmp_path / "bad.jsonl"
    path.write_text("{not json}\n", encoding="utf-8")
    with pytest.raises(TraceError, match=r"bad\.jsonl:1"):
        messages_from_session(path)
