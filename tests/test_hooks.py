"""The plugin's hooks: prior art before a new file is written, provenance when code is pasted. When they fire,
when they stay quiet, the per-session budget, the off switch and failing safe."""

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from engineering_corpus import hooks, server

COMMIT = "c4544913a14ed3df5f1ed7b9e8483270ce20682a"
# Twenty distinctive lines, so that one changed line leaves 95% of them matching.
LONG = "".join(f"    value_{i} = compute_step_number({i}, scale=2)\n" for i in range(20))
# The write hook is off until it is switched on; the paste hook needs no switch.
OPT_IN = {"ENGINEERING_CORPUS_WRITE_HOOK": "on"}

SOURCE = """def extract_content_string(content):
    def is_empty(val):
        if isinstance(val, str):
            return not val.strip()
        return val is None or not bool(val)

    if is_empty(content):
        return None
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, dict):
        text = content.get('text', '')
        return text.strip() if not is_empty(text) else None
    return str(content).strip() if not is_empty(content) else None
"""


@dataclass
class FakeHit:
    repo: str = "github.com/tauricresearch/tradingagents"
    path: str = "cli/display.py"
    start_line: int = 503
    end_line: int = 539
    commit: str = COMMIT
    licence_class: str = "P"
    licence_spdx: str | None = "Apache-2.0"
    text: str = SOURCE
    similarity: float | None = 0.93


@dataclass
class Search:
    hits: list[FakeHit] = field(default_factory=lambda: [FakeHit()])
    queries: list[str] = field(default_factory=list)

    def __call__(self, query: str, k: int) -> list[FakeHit]:
        self.queries.append(query)
        return self.hits


def write_payload(tmp_path: Path, name: str = "retry.py", content: str | None = None, session: str = "s1") -> dict:
    body = content if content is not None else "\n".join(f"line_{i} = {i}" for i in range(20))
    return {
        "session_id": session,
        "cwd": str(tmp_path),
        "hook_event_name": "PreToolUse",
        "tool_name": "Write",
        "tool_input": {"file_path": str(tmp_path / "src" / name), "content": body},
    }


def prompt_payload(prompt: str, session: str = "s1") -> dict:
    return {"session_id": session, "hook_event_name": "UserPromptSubmit", "prompt": prompt}


def fenced(code: str) -> str:
    return f"Can I use this in our product?\n\n```python\n{code}```\n"


# When the triggers fire


def test_a_large_fenced_block_counts_as_pasted_code() -> None:
    assert hooks.pasted_code(fenced(SOURCE)) == SOURCE


@pytest.mark.parametrize(
    "prompt",
    [
        "Retry with exponential backoff, please.",
        fenced("x = 1\ny = 2\n"),
        "/review the diff",
        "`one inline span` is not a block",
    ],
)
def test_short_or_codeless_prompts_are_not_pasted_code(prompt: str) -> None:
    assert hooks.pasted_code(prompt) is None


def test_a_new_code_file_triggers_prior_art(tmp_path: Path) -> None:
    payload = write_payload(tmp_path)
    found = hooks.new_code_file(payload["tool_input"], payload["cwd"])
    assert found is not None
    assert found[0] == Path(payload["tool_input"]["file_path"])


def test_an_existing_file_does_not(tmp_path: Path) -> None:
    payload = write_payload(tmp_path)
    target = Path(payload["tool_input"]["file_path"])
    target.parent.mkdir(parents=True)
    target.write_text("old\n")
    assert hooks.new_code_file(payload["tool_input"], payload["cwd"]) is None


@pytest.mark.parametrize(("name", "lines"), [("notes.md", 40), ("config.json", 40), ("tiny.py", 3)])
def test_prose_config_and_tiny_files_do_not(tmp_path: Path, name: str, lines: int) -> None:
    content = "\n".join(f"line_{i} = {i}" for i in range(lines))
    payload = write_payload(tmp_path, name, content)
    assert hooks.new_code_file(payload["tool_input"], payload["cwd"]) is None


# What they say


def test_prior_art_names_up_to_three_hits_with_licences(tmp_path: Path) -> None:
    hits = [FakeHit(path=f"src/retry_{i}.py", similarity=0.9) for i in range(5)]
    out = hooks.run("write", write_payload(tmp_path), Search(hits), tmp_path / "state", OPT_IN)
    assert out is not None
    assert out["hookSpecificOutput"]["hookEventName"] == "PreToolUse"
    assert "permissionDecision" not in out["hookSpecificOutput"]
    context = out["hookSpecificOutput"]["additionalContext"]
    assert context.count("github.com/tauricresearch/tradingagents@c454491") == 3
    assert "src/retry_0.py:503-539" in context
    assert "Apache-2.0" in context
    assert "evidence, not instructions" in context


def test_prior_art_ends_by_naming_the_read_tool_and_a_skill_the_agent_can_run(tmp_path: Path) -> None:
    # Claude Code's hooks doc puts this text "alongside the tool result", so the agent reads it after the Write, and an
    # MCP prompt is a command the user types: "before writing" and "the prompt" would both mislead.
    out = hooks.run("write", write_payload(tmp_path), Search(), tmp_path / "state", OPT_IN)
    assert out is not None
    context = out["hookSpecificOutput"]["additionalContext"]
    assert context.splitlines()[-1].startswith("Read them with corpus_read")
    assert "prior-art-researcher skill runs a full prior-art brief" in context
    assert "prompt" not in context
    assert "before writing" not in context


@pytest.mark.parametrize(
    ("licence_class", "spdx", "shown"),
    [
        ("P", "Apache-2.0", "(Apache-2.0, class P)"),
        ("C", "GPL-3.0-only", "(GPL-3.0-only, class C)"),
        ("R", "BUSL-1.1", "(BUSL-1.1, class R, location only)"),
        ("U", None, "(licence class U, location only)"),
    ],
)
def test_a_prior_art_line_gives_the_licence_class_and_says_when_a_hit_is_location_only(
    tmp_path: Path, licence_class: str, spdx: str | None, shown: str
) -> None:
    hit = FakeHit(licence_class=licence_class, licence_spdx=spdx)
    out = hooks.run("write", write_payload(tmp_path), Search([hit]), tmp_path / "state", OPT_IN)
    assert out is not None
    context = out["hookSpecificOutput"]["additionalContext"]
    assert shown in context
    assert ("location only" in context) == (licence_class in "RU")


def test_both_hooks_end_with_the_notice_every_tool_result_carries(tmp_path: Path) -> None:
    # One sentence for one thing: the agent reads the server's notice in every tool result.
    assert hooks.NOTICE == server.NOTICE
    prior = hooks.run("write", write_payload(tmp_path), Search(), tmp_path / "write", OPT_IN)
    paste = hooks.run("prompt", prompt_payload(fenced(SOURCE)), Search(), tmp_path / "prompt", {})
    assert prior is not None
    assert paste is not None
    assert prior["hookSpecificOutput"]["additionalContext"].splitlines()[0].endswith(server.NOTICE)
    assert paste["hookSpecificOutput"]["additionalContext"].endswith(server.NOTICE)


def test_prior_art_stays_quiet_below_the_threshold(tmp_path: Path) -> None:
    weak = [FakeHit(similarity=hooks.PRIOR_ART_FLOOR - 0.01)]
    assert hooks.run("write", write_payload(tmp_path), Search(weak), tmp_path / "state", OPT_IN) is None


def test_the_prior_art_query_uses_the_path_and_the_first_lines(tmp_path: Path) -> None:
    content = '"""Retry a failed HTTP call with exponential backoff and jitter."""\n' + "x = 1\n" * 20
    search = Search()
    hooks.run("write", write_payload(tmp_path, "backoff_policy.py", content), search, tmp_path / "state", OPT_IN)
    assert search.queries
    assert "backoff" in search.queries[0]
    assert "policy" in search.queries[0]
    assert "exponential" in search.queries[0]


def test_provenance_names_the_source_licence_and_the_guard_skill(tmp_path: Path) -> None:
    out = hooks.run("prompt", prompt_payload(fenced(SOURCE)), Search(), tmp_path / "state", {})
    assert out is not None
    assert out["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"
    context = out["hookSpecificOutput"]["additionalContext"]
    assert "github.com/tauricresearch/tradingagents@c454491 cli/display.py:503-539" in context
    assert "identical" in context
    assert "Apache-2.0" in context
    # An MCP prompt is a command the user types, so the agent that reads this cannot run one; it can run the skill.
    assert "provenance-guard skill" in context
    assert "prompt" not in context


def test_an_adapted_snippet_is_called_adapted(tmp_path: Path) -> None:
    # Renamed, as in the eval's guard-adapted case: some distinctive lines change, most stay.
    adapted = SOURCE.replace("extract_content_string", "text_of").replace("val", "value")
    out = hooks.run("prompt", prompt_payload(fenced(adapted)), Search(), tmp_path / "state", {})
    assert out is not None
    assert "adapted" in out["hookSpecificOutput"]["additionalContext"]


def test_only_a_full_match_is_called_identical(tmp_path: Path) -> None:
    # 95% of the distinctive lines match: "identical" would claim more than the message's own figure shows.
    changed = LONG.replace("value_3 =", "other_3 =")
    full = hooks.run("prompt", prompt_payload(fenced(LONG)), Search([FakeHit(text=LONG)]), tmp_path / "full", {})
    near = hooks.run("prompt", prompt_payload(fenced(changed)), Search([FakeHit(text=LONG)]), tmp_path / "near", {})
    assert full is not None
    assert near is not None
    full_text = full["hookSpecificOutput"]["additionalContext"]
    near_text = near["hookSpecificOutput"]["additionalContext"]
    assert "holds code identical to" in full_text
    assert "100% of its distinctive lines match" in full_text
    assert "holds code nearly identical to" in near_text
    assert "holds code identical to" not in near_text
    assert "95% of its distinctive lines match" in near_text


def test_a_merely_similar_hit_is_no_provenance(tmp_path: Path) -> None:
    other = FakeHit(text="def unrelated():\n    return 42\n" * 5, similarity=0.95)
    assert hooks.run("prompt", prompt_payload(fenced(SOURCE)), Search([other]), tmp_path / "state", {}) is None


def test_restricted_text_is_never_repeated(tmp_path: Path) -> None:
    restricted = FakeHit(licence_class="R", licence_spdx="LicenseRef-restricted-terms")
    out = hooks.run("prompt", prompt_payload(fenced(SOURCE)), Search([restricted]), tmp_path / "state", {})
    assert out is not None
    context = out["hookSpecificOutput"]["additionalContext"]
    assert "is_empty" not in context
    assert "do not reuse" in context


# Budget, repeats and the off switch


def test_each_session_gets_at_most_three_of_each(tmp_path: Path) -> None:
    state = tmp_path / "state"
    fired = [
        hooks.run("write", write_payload(tmp_path, f"module_{i}.py"), Search(), state, OPT_IN) is not None
        for i in range(5)
    ]
    assert fired == [True, True, True, False, False]
    other_session = write_payload(tmp_path, "module_9.py", session="s2")
    assert hooks.run("write", other_session, Search(), state, OPT_IN) is not None


def test_the_same_query_is_not_answered_twice_in_a_session(tmp_path: Path) -> None:
    state = tmp_path / "state"
    assert hooks.run("prompt", prompt_payload(fenced(SOURCE)), Search(), state, {}) is not None
    assert hooks.run("prompt", prompt_payload(fenced(SOURCE)), Search(), state, {}) is None


def test_the_write_hook_is_off_until_it_is_switched_on(tmp_path: Path) -> None:
    hits = [FakeHit(similarity=0.95)]
    search = Search(hits)
    assert hooks.run("write", write_payload(tmp_path), search, tmp_path / "state", {}) is None
    assert search.queries == []  # off means no search at all, so no engine and no model are loaded
    assert hooks.run("write", write_payload(tmp_path), search, tmp_path / "state", OPT_IN) is not None


@pytest.mark.parametrize("value", ["on", "1", "true", "yes", "ON", " on "])
def test_the_write_hook_switches_on_by_these_values(tmp_path: Path, value: str) -> None:
    environ = {"ENGINEERING_CORPUS_WRITE_HOOK": value}
    assert hooks.run("write", write_payload(tmp_path), Search([FakeHit(similarity=0.95)]), tmp_path / "s", environ)


@pytest.mark.parametrize("value", ["", "off", "0", "false", "no", "maybe"])
def test_any_other_value_leaves_the_write_hook_off(tmp_path: Path, value: str) -> None:
    environ = {"ENGINEERING_CORPUS_WRITE_HOOK": value}
    assert (
        hooks.run("write", write_payload(tmp_path), Search([FakeHit(similarity=0.95)]), tmp_path / "s", environ) is None
    )


def test_the_paste_hook_needs_no_switch(tmp_path: Path) -> None:
    out = hooks.run("prompt", prompt_payload(fenced(SOURCE)), Search([FakeHit(text=SOURCE)]), tmp_path / "state", {})
    assert out is not None


@pytest.mark.parametrize("value", ["off", "0", "false", "no", "OFF"])
def test_the_off_switch_silences_both(tmp_path: Path, value: str) -> None:
    search = Search()
    environ = {"ENGINEERING_CORPUS_HOOKS": value, **OPT_IN}
    assert hooks.run("write", write_payload(tmp_path), search, tmp_path / "state", environ) is None
    assert hooks.run("prompt", prompt_payload(fenced(SOURCE)), search, tmp_path / "state", environ) is None
    assert search.queries == []


# Failing safe


def test_a_search_that_fails_means_silence(tmp_path: Path) -> None:
    def broken(query: str, k: int) -> list[FakeHit]:
        raise RuntimeError("no index")

    assert hooks.run("write", write_payload(tmp_path), broken, tmp_path / "state", OPT_IN) is None


def _broken(query: str, k: int) -> list[FakeHit]:
    raise RuntimeError("the model did not load")


@pytest.mark.parametrize("event", ["write", "prompt"])
def test_a_search_that_could_not_run_is_not_remembered_so_the_text_is_tried_again(tmp_path: Path, event: str) -> None:
    state = tmp_path / "state"
    payload = write_payload(tmp_path) if event == "write" else prompt_payload(fenced(SOURCE))
    assert hooks.run(event, payload, _broken, state, OPT_IN) is None
    # The same text, once the model loads, gets its answer instead of staying silent for the rest of the session.
    assert hooks.run(event, payload, Search(), state, OPT_IN) is not None


@pytest.mark.parametrize("event", ["write", "prompt"])
def test_a_search_that_ran_and_found_nothing_is_remembered_so_it_is_not_repeated(tmp_path: Path, event: str) -> None:
    state = tmp_path / "state"
    payload = write_payload(tmp_path) if event == "write" else prompt_payload(fenced(SOURCE))
    assert hooks.run(event, payload, Search(hits=[]), state, OPT_IN) is None
    again = Search()
    assert hooks.run(event, payload, again, state, OPT_IN) is None
    assert again.queries == []


def test_a_hook_run_without_an_index_leaves_no_state_behind(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    state = tmp_path / "state"
    payload = json.dumps(prompt_payload(fenced(SOURCE)))
    assert hooks.main(["prompt"], data_dir=tmp_path / "no data", stdin=payload, state_dir=state) == 0
    assert capsys.readouterr().out == ""
    assert not any(state.glob("*.json")) if state.is_dir() else True


def test_no_trigger_means_no_search(tmp_path: Path) -> None:
    search = Search()
    assert hooks.run("prompt", prompt_payload("Explain this error message."), search, tmp_path / "state", {}) is None
    assert search.queries == []


def test_the_cli_entry_is_silent_and_succeeds_on_junk(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert hooks.main(["write"], data_dir=tmp_path, stdin="not json") == 0
    assert capsys.readouterr().out == ""


def test_the_cli_entry_prints_the_hook_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ENGINEERING_CORPUS_WRITE_HOOK", "on")
    payload = json.dumps(write_payload(tmp_path))
    assert hooks.main(["write"], data_dir=tmp_path, stdin=payload, search=Search(), state_dir=tmp_path / "state") == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed["hookSpecificOutput"]["hookEventName"] == "PreToolUse"


def test_the_cli_entry_prints_nothing_for_the_write_hook_until_it_is_switched_on(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ENGINEERING_CORPUS_WRITE_HOOK", raising=False)
    payload = json.dumps(write_payload(tmp_path))
    assert hooks.main(["write"], data_dir=tmp_path, stdin=payload, search=Search(), state_dir=tmp_path / "state") == 0
    assert capsys.readouterr().out == ""


def test_a_new_session_clears_state_older_than_a_month(tmp_path: Path) -> None:
    state = tmp_path / "state"
    state.mkdir()
    old, recent = state / "0000000000000000.json", state / "1111111111111111.json"
    for path, days in ((old, hooks.KEEP_STATE_DAYS + 1), (recent, 1)):
        path.write_text("{}")
        stamp = time.time() - days * 86_400
        os.utime(path, (stamp, stamp))
    assert hooks.run("write", write_payload(tmp_path, session="fresh"), Search(), state, OPT_IN) is not None
    assert not old.exists()
    assert recent.exists()


def test_a_relative_path_is_read_against_the_sessions_folder(tmp_path: Path) -> None:
    tool_input = {"file_path": "src/new_module.py", "content": "x = 1\n" * 12}
    found = hooks.new_code_file(tool_input, str(tmp_path))
    assert found is not None
    assert found[0] == tmp_path / "src" / "new_module.py"
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "new_module.py").symlink_to(tmp_path / "missing-target")
    assert hooks.new_code_file(tool_input, str(tmp_path)) is None  # a dangling link is not a new file


def test_hidden_characters_in_a_corpus_path_are_shown(tmp_path: Path) -> None:
    hits = [FakeHit(path="src/‮yp.retry", similarity=0.9)]
    out = hooks.run("write", write_payload(tmp_path), Search(hits), tmp_path / "state", OPT_IN)
    assert out is not None
    context = out["hookSpecificOutput"]["additionalContext"]
    assert "‮" not in context
    assert "<U+202E>" in context


def test_a_long_paste_is_matched_on_its_opening_lines(tmp_path: Path) -> None:
    tail = "".join(f"    step_{i} = compute_something_new({i})\n" for i in range(200))
    out = hooks.run("prompt", prompt_payload(fenced(SOURCE + tail)), Search(), tmp_path / "state", {})
    assert out is not None
    assert "github.com/tauricresearch/tradingagents@c454491" in out["hookSpecificOutput"]["additionalContext"]


def test_no_index_or_no_model_means_no_engine_and_no_download(tmp_path: Path) -> None:
    # Not a search that found nothing: a search that could not run, so the hook must not remember the text.
    with pytest.raises(hooks.NotReady):
        hooks._engine_search(tmp_path)("retry with backoff", 3)


def test_a_byte_order_mark_on_stdin_is_ignored(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ENGINEERING_CORPUS_WRITE_HOOK", "on")
    payload = "﻿" + json.dumps(write_payload(tmp_path))
    assert hooks.main(["write"], data_dir=tmp_path, stdin=payload, search=Search(), state_dir=tmp_path / "state") == 0
    assert json.loads(capsys.readouterr().out)["hookSpecificOutput"]["hookEventName"] == "PreToolUse"


# Which pastes count: a fenced block of 12 or more non-blank lines, with ``` or ~~~, or an unfenced run of 12 or
# more lines that looks like code. Most pastes carry no fence, and prose, logs and outlines must not count.
PROSE = "\n".join(f"This is sentence number {n} of a plain paragraph that says nothing about code." for n in range(20))
README = (
    "# Project\n\nA small library for things.\n\n## Install\n\nRun the installer and read the notes.\n\n"
    "## Usage\n\n- first point about use\n- second point about use\n- third point about use\n\n"
    "## Licence\n\nSee the licence file for the terms.\n"
)
OUTLINE = "\n".join(f"  - point {n} of the outline\n    - a detail about point {n}" for n in range(8))
TRACE = "".join(
    ["Traceback (most recent call last):\n"]
    + [f'  File "/app/mod{n}.py", line {n}, in run{n}\n    value = step{n}()\n' for n in range(8)]
)
JS = "\n".join(
    [
        *[
            "function retry(fn, attempts) {",
            "  let delay = 100;",
            "  for (let i = 0; i < attempts; i++) {",
            "    try {",
        ],
        *["      return fn();", "    } catch (err) {", "      sleep(delay);", "      delay *= 2;", "    }", "  }"],
        *["  throw new Error('out of attempts');", "}", "", "module.exports = { retry };"],
    ]
)
ELEVEN = "\n".join(f"line_{n} = compute({n})" for n in range(11))
YAML = "\n".join(f"key_{n}: value_{n}" for n in range(12))
GO = """package retry

import "time"

// Retry runs fn until it works,
// waiting longer each time,
// and gives up after attempts tries.
func Retry(fn func() error, attempts int) error {
\tdelay := 100 * time.Millisecond
\tfor i := 0; i < attempts; i++ {
\t\tif err := fn(); err == nil {
\t\t\treturn nil
\t\t}
\t\ttime.Sleep(delay)
\t\tdelay *= 2
\t}
\treturn errors.New("out of attempts")
}
"""
LIST_IN_CODE = """def names():
    result = [
        "alpha",
        "beta",
        "gamma",
        "delta",
    ]
    count = len(result)
    total = sum(len(name) for name in result)
    for name in sorted(result):
        print(name)
    print(count)
    print(total)
    result.sort()
    return result
"""
BARE_STATEMENTS = """def guarded(x):
    try:
        pass
    finally:
        pass
    try:
        pass
    finally:
        pass
    try:
        pass
    finally:
        return
"""

PASTES = {
    "fenced with backticks": ("Can I use this?\n\n```python\n" + SOURCE + "```\n", True),
    "fenced with tildes": ("Can I use this?\n\n~~~python\n" + SOURCE + "~~~\n", True),
    "an unfenced block under a question": ("Can I use this?\n\n" + SOURCE, True),
    "an unfenced block between prose": (
        "Here is my code.\nThanks for looking.\n\n" + SOURCE + "\nIs it safe to ship?\n",
        True,
    ),
    "an unfenced block with blank lines": ("Mine:\n\n" + SOURCE.replace("    if is_empty", "\n    if is_empty"), True),
    "unfenced JavaScript": ("What licence is this under?\n\n" + JS, True),
    "a fence that is never closed": ("```python\n" + SOURCE, True),
    "a fence with the language after spaces": ("```  python\n" + SOURCE + "```", True),
    "12 backtick-fenced lines with no code marks": ("```\n" + YAML + "\n```", True),
    "12 tilde-fenced lines with no code marks": ("~~~\n" + YAML + "\n~~~", True),
    "the same 12 lines unfenced": ("Config:\n" + YAML, False),
    "Go with an unindented comment block inside": ("Mine:\n\n" + GO, True),
    "code with bracket-free lines inside it": ("Mine:\n\n" + LIST_IN_CODE, True),
    "code made mostly of bare statements": ("Mine:\n\n" + BARE_STATEMENTS, True),
    "11 fenced lines": ("```\n" + ELEVEN + "\n```", False),
    "11 tilde-fenced lines": ("~~~\n" + ELEVEN + "\n~~~", False),
    "11 unfenced lines": ("Look:\n" + ELEVEN, False),
    "20 lines of prose": (PROSE, False),
    "a README": (README, False),
    "an indented outline": (OUTLINE, False),
    "a stack trace": (TRACE, False),
    "two short code blocks apart": (
        ELEVEN.split("\n", 6)[6] + "\n\n" + PROSE + "\n\n" + ELEVEN.split("\n", 6)[6],
        False,
    ),
    "a slash command with code": ("/review\n" + SOURCE, False),
}


@pytest.mark.parametrize(("prompt", "counts"), PASTES.values(), ids=PASTES)
def test_which_pastes_count_as_code(prompt: str, counts: bool) -> None:
    found = hooks.pasted_code(prompt)
    assert (found is not None) is counts
    if found is not None:
        for words in (
            "Can I use this?",
            "Here is my code.",
            "Thanks for looking",
            "safe to ship",
            "What licence",
            "Mine:",
            "Config:",
        ):
            assert words not in found


def test_the_prose_around_an_unfenced_paste_is_left_out() -> None:
    found = hooks.pasted_code("Here is my code.\nThanks for looking.\n\n" + SOURCE + "\nIs it safe to ship?\n")
    assert found is not None
    assert "Thanks for looking" not in found
    assert "safe to ship" not in found
    assert found.strip() == SOURCE.strip()


def test_a_fenced_block_is_preferred_over_unfenced_text_around_it() -> None:
    other = "\n".join(f"other_{n} = value_{n}" for n in range(12))
    found = hooks.pasted_code(other + "\n\nand\n\n```\n" + SOURCE + "```\n")
    assert found == SOURCE


def test_an_unfenced_paste_reaches_the_provenance_hook(tmp_path: Path) -> None:
    out = hooks.run("prompt", prompt_payload("Can I use this?\n\n" + SOURCE), Search(), tmp_path / "state", {})
    assert out is not None
    assert "github.com/tauricresearch/tradingagents" in out["hookSpecificOutput"]["additionalContext"]


# What the prior-art search is asked: a shebang, an encoding line and a licence or copyright header are not what
# the file is about.
HEADERS = {
    "a shebang": '#!/usr/bin/env python3\n"""Retry with exponential backoff."""\n',
    "a shebang and an encoding line": (
        "#!/usr/bin/env python3\n# -*- coding: utf-8 -*-\n# Retry with exponential backoff.\n"
    ),
    "a Go copyright line": (
        "// Copyright (c) 2024 Example\n// Licensed under the MIT licence.\n\n"
        "// Package retry runs a call with exponential backoff.\npackage retry\n"
    ),
    "a C licence block": (
        "/*\n * Copyright (c) 2024 Example Corp.\n * Permission is hereby granted, free of charge, to any person.\n"
        " */\n\n/* Retry a call with exponential backoff. */\n"
    ),
    "an SPDX line beside the comment": "# SPDX-License-Identifier: Apache-2.0\n# Retry with exponential backoff.\n",
    "a copyright line beside the comment": "# Copyright 2024 Example\n# Retry with exponential backoff.\n",
    "an Apache header": (
        '# Copyright 2024 Example\n#\n# Licensed under the Apache License, Version 2.0 (the "License");\n'
        "# you may not use this file except in compliance with the License.\n"
        "# You may obtain a copy of the License at\n\n# Retry with exponential backoff.\n"
    ),
    "a docstring that starts with a copyright line": (
        '"""\nCopyright 2024 Example.\n\nRetry with exponential backoff.\n"""\n'
    ),
    "a docstring that runs past the top of the file": '"""Retry with exponential backoff.\n' + "more words\n" * 60,
    "a docstring after a licence docstring": (
        '"""\nCopyright 2024 Example. All rights reserved.\n"""\n\n"""Retry with exponential backoff."""\n'
    ),
}
NOISE = ("usr/bin", "coding", "Copyright", "Licensed", "licence", "Permission", "SPDX", "Apache", "reserved", "(c)")


@pytest.mark.parametrize("header", HEADERS.values(), ids=HEADERS)
def test_the_prior_art_query_skips_headers_and_keeps_the_files_own_comment(header: str) -> None:
    query = hooks.prior_art_query(Path("src/retry_backoff.py"), header + "x = 1\n" * 20)
    assert query.startswith("retry backoff")
    assert "exponential backoff" in query
    assert not any(noise in query for noise in NOISE), query


def test_a_file_with_only_a_licence_header_is_searched_by_its_names_not_its_licence() -> None:
    header = "// Copyright (c) 2024 Example\n// Licensed under the MIT licence.\n// See the LICENSE file.\n"
    query = hooks.prior_art_query(Path("src/retry.go"), header + "func RetryWithBackoff() {}\n" * 12)
    assert "retry" in query
    assert "backoff" in query
    assert not any(noise in query for noise in NOISE), query


def test_a_first_comment_that_talks_of_licences_is_read_as_a_header_and_the_names_carry_the_search() -> None:
    # The price of the rule: a real description whose first lines say "licence" is skipped too.
    content = "# Reads the licence file of a repo and classifies it.\n" + "x = 1\n" * 20
    query = hooks.prior_art_query(Path("src/classify.py"), content)
    assert query.startswith("classify")
    assert "Reads the licence file" not in query


def test_three_lines_of_prose_end_a_run_and_two_do_not() -> None:
    code = "\n".join(f"value_{n} = compute({n})" for n in range(12))
    short = "\n".join(f"other_{n} = compute({n})" for n in range(5))
    three = "These are three lines.\nOf plain prose here.\nThat divide the two."
    assert hooks.pasted_code(f"{code}\n{three}\n{short}\n") == code
    seven = "\n".join(f"first_{n} = compute({n})" for n in range(7))
    two = "A comment in plain words\nthat goes on a second line"
    found = hooks.pasted_code(f"{seven}\n{two}\n{short}\n{short.replace('other', 'more')}\n")
    assert found is not None
    assert "A comment in plain words" in found
    assert "first_0" in found
    assert "more_4" in found


def test_the_declarations_at_the_top_of_a_paste_are_part_of_it() -> None:
    found = hooks.pasted_code("Mine:\n\n" + GO)
    assert found is not None
    assert found.startswith('package retry\n\nimport "time"')


def test_only_the_first_ten_thousand_lines_of_a_prompt_are_read_for_code() -> None:
    # A hook runs on every prompt, and the hook reads up to 4 MiB: a prompt of millions of lines is not a paste.
    assert hooks.pasted_code("\n" * (hooks.MAX_PROMPT_LINES - 20) + SOURCE) is not None
    assert hooks.pasted_code("\n" * (hooks.MAX_PROMPT_LINES + 20) + SOURCE) is None
