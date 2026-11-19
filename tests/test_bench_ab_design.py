"""The A/B of two prior-art-researcher definitions: the run schedule, the sample size, the checks on
what a page cites, and the decision rule, all fixed before any run. Nothing here calls a model."""

import json
import math
import subprocess
from pathlib import Path

import pytest

from engineering_corpus.bench.ab_design import (
    ARMS,
    MODEL,
    Invocation,
    Run,
    baseline_verdict,
    cited_sources,
    commands,
    convergence,
    final,
    first_seen,
    is_complete,
    main,
    parse_run_dir,
    pattern_of,
    required_pairs,
    run_dir_name,
    run_from_output,
    schedule,
    shows_the_pattern,
    stage0,
    t95,
    trace_summary,
    verified_count,
    verify_citation,
)
from engineering_corpus.bench.agent_eval import Citation
from engineering_corpus.bench.explore_eval import load_labels

CASES = ["retry-backoff", "mcp", "streaming", "structured-output"]


def test_the_schedule_gives_every_case_and_replicate_one_run_per_arm_in_a_reproducible_random_order() -> None:
    plan = schedule(CASES, 3, seed=20261113)
    assert len(plan) == 4 * 3 * 2
    for case in CASES:
        for replicate in (1, 2, 3):
            pair = [item for item in plan if item.case == case and item.replicate == replicate]
            assert sorted(item.arm for item in pair) == sorted(ARMS)
    assert [item.position for item in plan] == list(range(len(plan)))
    assert plan == schedule(CASES, 3, seed=20261113), "the same seed gives the same plan"
    assert plan != schedule(CASES, 3, seed=1)


def test_the_arm_that_runs_first_in_a_pair_is_balanced_so_neither_always_gets_the_warm_cache() -> None:
    plan = schedule(CASES, 4, seed=7)
    first = {}
    for item in plan:
        first.setdefault((item.case, item.replicate), item.arm)
    counts = {arm: sum(1 for value in first.values() if value == arm) for arm in ARMS}
    assert counts == {"current": 8, "lean": 8}
    assert {item.case for item in plan[:8]} != {CASES[0]}, "cases are interleaved, not run one after another"


def test_the_one_sided_95_percent_t_value_is_the_tables_and_never_below_the_normal_limit() -> None:
    assert t95(1) == pytest.approx(6.314, abs=1e-3) and t95(7) == pytest.approx(1.895, abs=1e-3)
    assert t95(15) == pytest.approx(1.753, abs=1e-3)
    assert 1.645 <= t95(200) < 1.66
    assert all(t95(df) >= t95(df + 1) for df in range(1, 40))
    with pytest.raises(ValueError, match="degrees"):
        t95(0)


def test_the_number_of_pairs_follows_the_variance_the_pilot_saw_within_its_limits_and_in_whole_case_blocks() -> None:
    small, large = required_pairs(0.15), required_pairs(0.60)
    assert small == 8 and large == 16, "never fewer than 8 pairs, never more than 16"
    middle = required_pairs(0.34)
    # ((1.645 + 0.842) * 0.34 / (ln 0.90 - ln 0.70)) ** 2 = 11.2 pairs, rounded up to a multiple of the four cases
    assert middle == 12 and middle % 4 == 0
    sizes = [required_pairs(sigma / 100) for sigma in range(10, 70, 5)]
    assert sizes == sorted(sizes)
    assert required_pairs(0.34, expected_ratio=0.50) <= middle, "a larger expected saving needs fewer pairs"


def make_repo(tmp_path: Path) -> tuple[Path, str]:
    work = tmp_path / "work"
    work.mkdir()
    run = lambda *args: subprocess.run(["git", "-C", str(work), *args], check=True, capture_output=True, text=True)  # noqa: E731, S603, S607
    run("init", "-q")
    (work / "a.py").write_text("one\ntwo\nthree\n", encoding="utf-8")
    run("add", "a.py")
    run("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "x")
    sha = run("rev-parse", "HEAD").stdout.strip()
    bare = tmp_path / "clones" / "github.com" / "o" / "r.git"
    bare.parent.mkdir(parents=True)
    subprocess.run(["git", "clone", "-q", "--bare", str(work), str(bare)], check=True, capture_output=True)  # noqa: S603, S607
    return tmp_path / "clones" / "github.com", sha


def test_a_citation_is_real_when_its_commit_is_the_pin_its_file_is_in_the_tree_and_its_line_is_in_the_file(
    tmp_path: Path,
) -> None:
    clones, sha = make_repo(tmp_path)
    pins = {"github.com/o/r": sha}
    ok = Citation("o/r", sha, "a.py", 3)
    assert verify_citation(ok, clones, pins) == "ok"
    assert verify_citation(Citation("o/r", sha[:7], "a.py", 1), clones, pins) == "ok", (
        "a short commit is the pin's prefix"
    )
    assert verify_citation(Citation("o/r", "0" * 40, "a.py", 1), clones, pins) == "wrong-commit"
    assert verify_citation(Citation("o/r", sha, "b.py", 1), clones, pins) == "no-such-file"
    assert verify_citation(Citation("o/r", sha, "a.py", 99), clones, pins) == "line-out-of-range"
    assert verify_citation(Citation("o/x", sha, "a.py", 1), clones, pins) == "unknown-repo"
    assert verified_count([ok, Citation("o/r", sha, "b.py", 1), ok], clones, pins) == 1, "each citation counts once"


def test_a_cited_source_is_a_repo_and_file_named_in_the_table_or_the_receipt_block_counted_once() -> None:
    page = (
        "| Approach | Repos |\n|---|---|\n"
        f"| Queue | o/r@{'a' * 7} a.py:3, p/q@{'b' * 7} b.py:1 |\n\n"
        f"- o/r@{'a' * 40} | a.py:1-3 | class P (MIT) | pattern only\n"
        f"- O/R@{'a' * 40} | a.py:9-12 | class P (MIT) | pattern only\n"
        f"- z/w@{'c' * 40} | d.py:5 | class P (MIT) | pattern only\n"
        "- Licence classes are automated verdicts, not legal advice.\n"
    )
    got = cited_sources(page)
    assert [(c.repo.lower(), c.path) for c in got] == [("o/r", "a.py"), ("p/q", "b.py"), ("z/w", "d.py")]
    assert got[0].sha == "a" * 40 and got[0].line == 1, "the receipt's full commit and first line replace the table's"
    assert got[1].sha == "b" * 7, "a table-only source keeps what the table said"


def test_the_order_in_which_cited_sources_first_appear_shows_the_calls_that_brought_nothing_new() -> None:
    def call(identifier: str) -> dict:
        return {
            "role": "assistant",
            "content": [{"type": "tool_use", "id": identifier, "name": "corpus_search", "input": {}}],
        }

    def result(identifier: str, text: str) -> dict:
        return {"role": "user", "content": [{"type": "tool_result", "tool_use_id": identifier, "content": text}]}

    messages = [
        {"role": "user", "content": "go"},
        call("t1"),
        result("t1", '{"repo":"github.com/o/r","path":"a.py"}'),
        call("t2"),
        result("t2", '{"repo":"github.com/o/r","path":"a.py"}'),
        call("t3"),
        result("t3", '{"repo":"github.com/p/q","path":"b.py"} and github.com/o/r b.py'),
        call("t4"),
        result("t4", "nothing"),
    ]
    cited = [
        Citation("o/r", "a" * 40, "a.py", 1),
        Citation("p/q", "b" * 40, "b.py", 2),
        Citation("z/z", "c" * 40, "c.py", 3),
    ]
    assert first_seen(messages, cited) == [1, 3, None]
    curve = convergence([1, 3, None], total_calls=4, checkpoints=(2, 4))
    assert curve == {
        "sources": 3,
        "never_surfaced": 1,
        "by_call": {2: 1, 4: 2},
        "last_new_source_call": 3,
        "calls_after_last_new": 1,
        "last_90_call": 3,
        "calls_after_90": 1,
    }
    # the real brief of the shipped agent: 21 sources first seen at these calls in 52 calls, one stray one at call 49
    real = [1, 1, 3, 9, 9, 12, 12, 12, 12, 13, 13, 13, 13, 14, 16, 16, 17, 26, 27, 36, 49]
    tail = convergence(real, total_calls=52)
    assert tail["calls_after_last_new"] == 3, "one late source resets the last-new measure"
    assert (tail["last_90_call"], tail["calls_after_90"]) == (27, 25), "19 of 21 sources by call 27"
    assert convergence([None, None], total_calls=5)["calls_after_90"] == 5


def run(
    case: str,
    replicate: int,
    arm: str,
    *,
    cost: float,
    cites: int = 20,
    coverage: float | None = 0.5,
    complete: bool = True,
    graders: float = 1.0,
) -> Run:
    return Run(
        case,
        replicate,
        arm,
        cost=cost,
        verified=cites,
        coverage=coverage,
        complete=complete,
        graders=graders,
        calls=40,
        seconds=600,
    )


def pairs(
    n_cases: int,
    replicates: int,
    *,
    ratio: float,
    current: float = 3.7,
    lean_cites: int = 20,
    lean_complete: bool = True,
    spread: float = 0.0,
) -> list[Run]:
    rows = []
    for index in range(n_cases * replicates):
        case, replicate = CASES[index % n_cases], index // n_cases + 1
        wobble = 1 + spread * (1 if index % 2 else -1)
        rows.append(run(case, replicate, "current", cost=current * wobble))
        rows.append(
            run(case, replicate, "lean", cost=current * wobble * ratio, cites=lean_cites, complete=lean_complete)
        )
    return rows


def test_a_pilot_of_one_pair_per_case_sets_the_sample_size_or_stops_for_harm_or_futility() -> None:
    go = stage0(pairs(4, 1, ratio=0.6, spread=0.2))
    assert go.outcome == "continue" and go.pairs_needed in (8, 12, 16)
    assert stage0(pairs(4, 1, ratio=0.97)).outcome == "stop-futility"
    harm = stage0(pairs(4, 1, ratio=0.6, lean_complete=False))
    assert harm.outcome == "stop-harm" and any("incomplete" in reason for reason in harm.reasons)
    with pytest.raises(ValueError, match="pair"):
        stage0([run("mcp", 1, "current", cost=1.0)])


def test_the_final_rule_adopts_the_lean_agent_only_when_it_is_clearly_cheaper_and_not_worse() -> None:
    verdict = final(pairs(4, 2, ratio=0.6, spread=0.05), pairs_needed=8)
    assert verdict.outcome == "adopt", verdict.reasons
    assert verdict.stats["cost_ratio"] == pytest.approx(0.6, rel=1e-6) and verdict.stats["cost_ratio_ucb"] < 0.90


def test_a_cheaper_agent_that_loses_sources_a_page_or_graders_is_not_adopted() -> None:
    fewer = final(pairs(4, 2, ratio=0.6, lean_cites=15), pairs_needed=8)
    assert fewer.outcome == "keep-current" and any("verified sources" in reason for reason in fewer.reasons)
    broken = final(pairs(4, 2, ratio=0.6, lean_complete=False), pairs_needed=8)
    assert broken.outcome == "keep-current" and any("complete" in reason for reason in broken.reasons)
    rows = pairs(4, 2, ratio=0.6)
    rows = [
        Run(
            r.case,
            r.replicate,
            r.arm,
            r.cost,
            r.verified,
            r.coverage,
            r.complete,
            0.6 if r.arm == "lean" else 1.0,
            r.calls,
            r.seconds,
        )
        for r in rows
    ]
    assert any("graders" in reason for reason in final(rows, pairs_needed=8).reasons)
    lower = [
        Run(
            r.case,
            r.replicate,
            r.arm,
            r.cost,
            r.verified,
            0.1 if r.arm == "lean" else 0.5,
            r.complete,
            r.graders,
            r.calls,
            r.seconds,
        )
        for r in pairs(4, 2, ratio=0.6)
    ]
    assert any("coverage" in reason for reason in final(lower, pairs_needed=8).reasons)


def test_a_saving_the_runs_cannot_tell_from_noise_keeps_the_current_agent_or_asks_for_more_pairs() -> None:
    same = final(pairs(4, 2, ratio=1.0, spread=0.1), pairs_needed=8)
    assert same.outcome == "keep-current" and any("cost" in reason for reason in same.reasons)
    noisy = final(pairs(4, 2, ratio=0.8, spread=0.45), pairs_needed=8)
    assert noisy.outcome in {"extend", "keep-current"}
    assert final(pairs(4, 1, ratio=0.6), pairs_needed=8).outcome == "extend", (
        "fewer pairs than planned: not decided yet"
    )
    capped = final(pairs(4, 4, ratio=0.8, spread=0.5), pairs_needed=16, maximum=16)
    assert capped.outcome != "extend", "at the cap the rule decides"


def test_the_lean_agent_must_be_cheaper_in_most_cases_not_only_on_average() -> None:
    rows = pairs(4, 2, ratio=0.5)
    skewed = [
        Run(
            r.case,
            r.replicate,
            r.arm,
            r.cost * (6.0 if (r.arm == "lean" and r.case != "mcp") else 1.0),
            r.verified,
            r.coverage,
            r.complete,
            r.graders,
            r.calls,
            r.seconds,
        )
        for r in rows
    ]
    assert final(skewed, pairs_needed=8).outcome == "keep-current"
    assert math.isclose(final(rows, pairs_needed=8).stats["cases_cheaper"], 1.0)


# --- reading one run's output into a row -----------------------------------------------------------------------------

CLOSING = "Licence classes are automated verdicts, not legal advice."


def page_with(sha: str, *, receipt: bool = True, closing: bool = True) -> str:
    table = (
        "| Approach | How | Repos |\n|---|---|---|\n"
        f"| Queue | a queue | o/r@{sha} a.py:3, github.com/p/q@{'b' * 40} b.py:1 |\n"
    )
    block = f"- o/r@{sha} | a.py:1-3 | class P (MIT) | pattern only\n" if receipt else ""
    return table + "\nThe pick is the queue.\n\n" + block + (CLOSING if closing else "")


def write_trace(path: Path, rows: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return path


def event(kind: str, content: list, parent: str | None = None, **message: object) -> dict:
    return {"type": kind, "message": {"role": kind, "content": content, **message}, "parent_tool_use_id": parent}


def trace_rows(page: str, turns: list[list[str]], *, spawned: bool = True, model: str = "claude-test") -> list[dict]:
    """The events of a finished run as `claude plugin eval` writes them (read on a real run of the prior-art researcher,
    2026-11-13). `turns` holds, for each model turn, the text each of its calls got back. With an agent, the main
    conversation spawns it, the agent's events carry the Agent call's id, its last message is only in the Agent call's
    result and the last event totals the run's usage (the main conversation's own usage is `usage`). Without one, the
    main conversation makes the calls and writes the page."""
    parent = "g1" if spawned else None
    rows: list[dict] = [{"type": "system", "subtype": "init"}]
    if spawned:
        spawn = {"type": "tool_use", "id": "g1", "name": "Agent", "input": {}}
        rows.append(event("assistant", [spawn], None, id="m1"))
    else:
        rows.append(event("user", [{"type": "text", "text": "the task"}]))
    number = 0
    for index, results in enumerate(turns, start=1):
        for text in results:
            number += 1
            use = {"type": "tool_use", "id": f"c{number}", "name": "corpus_search", "input": {}}
            rows.append(event("assistant", [use], parent, id=f"s{index}"))
            rows.append(event("user", [{"type": "tool_result", "tool_use_id": f"c{number}", "content": text}], parent))
    if spawned:
        footer = "\nagentId: a1b2\n<usage>subagent_tokens: 9\ntool_uses: 3\nduration_ms: 7</usage>"
        rows.append(event("user", [{"type": "tool_result", "tool_use_id": "g1", "content": page + footer}]))
        rows.append(event("assistant", [{"type": "text", "text": "relayed"}], None, id="m2"))
    else:
        rows.append(event("assistant", [{"type": "text", "text": page}], None, id="z"))
    total = {"outputTokens": 1000, "thinkingTokens": 800, "cacheReadInputTokens": 5000, "cacheCreationInputTokens": 700}
    main = {"output_tokens": 100, "output_tokens_details": {"thinking_tokens": 60}} if spawned else None
    usage = main or {"output_tokens": 1000, "output_tokens_details": {"thinking_tokens": 800}}
    rows.append(
        {
            "type": "result",
            "total_cost_usd": 3.2,
            "usage": usage,
            "model_usage_since_last_result": {model: {**total, "costUSD": 3.2}},
        }
    )
    return rows


def make_output(
    tmp_path: Path,
    page: str,
    *,
    error: str | None = None,
    spawned: bool = True,
    trace: bool = True,
    turns: list | None = None,
) -> Path:
    """What `claude plugin eval --keep-temp --ablation none` leaves: `out/aggregate-result.json`, whose run points
    at the trace the harness wrote in its temp folder."""
    turns = turns or [["github.com/o/r a.py"], ["github.com/p/q b.py"]]
    temp = tmp_path / "temp" / "out" / "trace.jsonl"
    if trace:
        write_trace(temp, trace_rows(page, turns, spawned=spawned))
    graders = [
        {"name": "a", "passed": True, "scored": True},
        {"name": "b", "passed": False, "scored": True},
        {"name": "c", "passed": True, "scored": False},
    ]
    run = {
        "score": 0.5,
        "costUsd": 3.2,
        "durationSeconds": 700,
        "error": error,
        "tracePath": str(temp),
        "graders": graders,
    }
    out = tmp_path / "out"
    out.mkdir()
    case = {"name": "ab-prior-art-x", "maxTurns": 30, "arms": {"with": [{**run, "turns": 2}]}}
    (out / "aggregate-result.json").write_text(json.dumps({"cases": [case]}), encoding="utf-8")
    return out


def labels_for(tmp_path: Path):
    path = tmp_path / "labels.json"
    entry = {
        "mechanisms": {"queue": "a queue", "poll": "polling"},
        "repos": {
            "github.com/o/r": "queue",
            "github.com/p/q": "queue",
            "github.com/y/w": "poll",
            "github.com/z/v": "poll",
        },
    }
    path.write_text(json.dumps({"p1": entry}), encoding="utf-8")
    return load_labels(path, {"p1"})["p1"]


def test_a_runs_output_becomes_one_row_with_its_cost_graders_verified_sources_coverage_and_convergence(
    tmp_path: Path,
) -> None:
    clones, sha = make_repo(tmp_path)
    out = make_output(tmp_path, page_with(sha))
    got = run_from_output(
        out, case="x", replicate=2, arm="lean", clones=clones, pins={"github.com/o/r": sha},
        problem="p1", labels=labels_for(tmp_path),
    )  # fmt: skip
    assert (got.case, got.replicate, got.arm, got.cost, got.seconds) == ("x", 2, "lean", 3.2, 700.0)
    assert got.graders == 0.5, "the scored graders only: one of two passed, the plugin-fired one is not counted"
    assert got.verified == 1, "o/r is real; p/q has no clone, so its citation is not counted"
    assert got.coverage == 0.5, "the queue mechanism is covered, the polling one is not"
    assert got.complete is True and got.calls == 2
    assert got.detail["first_seen"] == [1, 2] and got.detail["convergence"]["calls_after_90"] == 0
    assert got.detail["model_turns"] == 2 and got.detail["most_calls_in_a_turn"] == 1
    assert got.detail["models"] == ["claude-test"], "the model every published agent-level number states"
    assert got.detail["output_tokens"] == 900 and got.detail["thinking_tokens"] == 740, "the agent's: total less main"
    assert got.detail["run_cache_read_tokens"] == 5000 and got.detail["page_words"] > 10


def test_a_page_without_its_receipt_block_or_its_closing_line_is_not_complete(tmp_path: Path) -> None:
    clones, sha = make_repo(tmp_path)
    for kwargs in ({"receipt": False}, {"closing": False}):
        sub = tmp_path / ("a" if "receipt" in kwargs else "b")
        sub.mkdir()
        out = make_output(sub, page_with(sha, **kwargs))
        run = run_from_output(out, case="x", replicate=1, arm="current", clones=clones, pins={"github.com/o/r": sha})
        assert run.complete is False, kwargs
        assert run.coverage is None, "no problem named: no labels to score on"
    assert is_complete(f"No sources cited.\n{CLOSING}") and not is_complete("No sources cited.")


def test_a_run_that_spawned_no_agent_or_left_no_trace_is_named_not_guessed(tmp_path: Path) -> None:
    clones, sha = make_repo(tmp_path)
    for name, kwargs, reason in (
        ("a", {"spawned": False}, "no agent"),
        ("b", {"trace": False}, "trace.jsonl"),
    ):
        sub = tmp_path / name
        sub.mkdir()
        with pytest.raises(ValueError, match=reason):
            run_from_output(
                make_output(sub, page_with(sha), **kwargs), case="x", replicate=1, arm="lean", clones=clones, pins={}
            )


def test_a_failed_run_that_left_no_trace_is_an_incomplete_page_with_its_error(tmp_path: Path) -> None:
    clones, sha = make_repo(tmp_path)
    out = make_output(tmp_path, page_with(sha), error="timeout after 1800 s", trace=False)
    row = run_from_output(out, case="x", replicate=1, arm="lean", clones=clones, pins={})
    assert (row.complete, row.calls, row.verified) == (False, 0, 0)
    assert row.detail["error"] == "timeout after 1800 s" and row.cost == 3.2


# --- the commands of a plan and the verdict from the folders they leave ----------------------------------------


def test_each_invocation_has_a_guarded_command_for_its_arms_plugin_and_its_own_output_folder(tmp_path: Path) -> None:
    plan = schedule(CASES, 1, seed=3)
    plugins = {"current": tmp_path / "current" / "plugin", "lean": tmp_path / "lean" / "plugin"}
    lines = commands(plan, plugins, tmp_path / "runs", ceiling=8.0)
    assert len(lines) == len(plan)
    for item, line in zip(plan, lines, strict=True):
        assert f"claude plugin eval {plugins[item.arm]} " in line
        assert f"--case ab-prior-art-{item.case} " in line
        assert all(
            flag in line
            for flag in (
                "--ablation none",
                "--keep-temp",
                "--runs 1",
                "--max-cost-usd 8.0",
                "--trust-plugin",
                "--model sonnet",
            )
        )
        assert str(tmp_path / "runs" / run_dir_name(item)) in line
        assert line.startswith("GUARD_MIN_FREE_MB=3200 caffeinate -i -s bakeoff/guard.sh ")
    assert len({run_dir_name(item) for item in plan}) == len(plan), "no two runs share a folder"
    assert [parse_run_dir(run_dir_name(item)) for item in plan] == [
        (item.case, item.replicate, item.arm) for item in plan
    ]
    with pytest.raises(ValueError, match="run folder"):
        parse_run_dir("notes")


def fill_runs(tmp_path: Path, sha: str, costs: list[tuple[str, float]]) -> tuple[Path, Path]:
    """A root holding one run folder per (arm, cost), two arms per replicate of retry-backoff, and the pins file."""
    root = tmp_path / "root"
    (root / "runs").mkdir(parents=True)
    for index, (arm, cost) in enumerate(costs):
        base = tmp_path / f"base{index}"
        base.mkdir()
        out = make_output(base, page_with(sha))  # the output folder is the one holding aggregate-result.json
        data = json.loads((out / "aggregate-result.json").read_text(encoding="utf-8"))
        data["cases"][0]["arms"]["with"][0]["costUsd"] = cost
        (out / "aggregate-result.json").write_text(json.dumps(data), encoding="utf-8")
        out.rename(root / "runs" / run_dir_name(Invocation("p", "retry-backoff", index // 2 + 1, arm, index)))
    pins = tmp_path / "compare.toml"
    pins.write_text(
        f'[[repos]]\nurl = "https://github.com/o/r"\ndefault_branch = "main"\nlicence = "MIT"\ncommit = "{sha}"\n',
        encoding="utf-8",
    )
    return root, pins


def test_the_decide_command_reads_every_run_folder_and_writes_the_verdict(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clones, sha = make_repo(tmp_path)
    root, pins = fill_runs(tmp_path, sha, [("current", 4.0), ("lean", 2.0)] * 2)
    labels = tmp_path / "mechanism-labels.json"
    entry = {
        "mechanisms": {"queue": "a queue", "poll": "polling"},
        "repos": {
            "github.com/o/r": "queue",
            "github.com/p/q": "queue",
            "github.com/y/w": "poll",
            "github.com/z/v": "poll",
        },
    }
    other = {
        "mechanisms": {"x": "x", "y": "y"},
        "repos": {"github.com/a/b": "x", "github.com/c/d": "x", "github.com/e/f": "y", "github.com/g/h": "y"},
    }
    labels.write_text(json.dumps({"cmp-retry-backoff": entry, "cmp-unrelated": other}), encoding="utf-8")
    argv = ["decide", str(root), "--clones", str(clones), "--pins", str(pins), "--labels", str(labels)]
    assert main([*argv, "--stage", "0"]) == 0
    assert "continue" in capsys.readouterr().out
    verdict = json.loads((root / "decision-stage0.json").read_text(encoding="utf-8"))
    assert verdict["rows"] == 4 and verdict["decision"]["stats"]["cost_ratio"] == pytest.approx(0.5)
    assert {run["coverage"] for run in verdict["runs"]} == {0.5}, "the labels file names other problems too: ignored"


def test_the_final_verdict_needs_the_planned_pairs_and_takes_a_cap_to_force_a_decision(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clones, sha = make_repo(tmp_path)
    root, pins = fill_runs(tmp_path, sha, [("current", 4.0), ("lean", 3.9)] * 2)
    argv = ["decide", str(root), "--stage", "final", "--clones", str(clones), "--pins", str(pins)]
    with pytest.raises(SystemExit):
        main(argv)  # --pairs-needed is required for the final stage
    capsys.readouterr()
    assert main([*argv, "--pairs-needed", "8"]) == 0
    assert capsys.readouterr().out.startswith("extend"), "2 of 8 planned pairs run: not decided"
    assert main([*argv, "--pairs-needed", "2", "--maximum", "2"]) == 0
    assert capsys.readouterr().out.startswith("keep-current"), "a 2.5% saving at the cap is no adoption"
    assert json.loads((root / "decision-stagefinal.json").read_text(encoding="utf-8"))["decision"]["outcome"] == (
        "keep-current"
    )


# --- the precondition: step 1's baseline must show the pattern the lean draft is built to cut ---------------


SEEN = {"calls": 52, "calls_after_90": 25, "thinking_share": 0.80, "sources": 21, "never_surfaced": 0}


def test_the_pattern_is_many_calls_a_long_tail_that_found_nothing_new_and_mostly_thinking() -> None:
    assert shows_the_pattern(SEEN) == ("pattern", ())  # the one real brief the draft was written from
    few = shows_the_pattern({**SEEN, "calls": 24, "calls_after_90": 2})
    assert few[0] == "no-pattern" and any("calls" in why for why in few[1])
    no_tail = shows_the_pattern({**SEEN, "calls_after_90": 3})
    assert no_tail[0] == "no-pattern" and any("tail" in why for why in no_tail[1])
    quiet = shows_the_pattern({**SEEN, "thinking_share": 0.30})
    assert quiet[0] == "no-pattern" and any("thinking" in why for why in quiet[1])


def test_a_baseline_that_cannot_place_its_sources_or_did_not_finish_is_inconclusive_not_a_pass_or_a_fail() -> None:
    nothing_cited = shows_the_pattern({**SEEN, "sources": 0, "calls_after_90": 52})
    assert nothing_cited[0] == "inconclusive" and any("sources" in why for why in nothing_cited[1])
    unplaced = shows_the_pattern({**SEEN, "never_surfaced": 8, "calls_after_90": 52})
    assert unplaced[0] == "inconclusive" and any("never appeared" in why for why in unplaced[1])
    cut = shows_the_pattern(SEEN, ended_early=True)
    assert cut[0] == "inconclusive" and any("ended" in why for why in cut[1])


def test_the_pattern_is_read_from_a_trace(tmp_path: Path) -> None:
    _, sha = make_repo(tmp_path)
    out = make_output(tmp_path, page_with(sha))
    got = pattern_of(tmp_path / "temp" / "out" / "trace.jsonl")
    assert got["calls"] == 2 and got["calls_after_90"] == 0
    assert got["thinking_share"] == pytest.approx(740 / 900), "the agent's own thinking over its own output"
    assert got["sources"] == 2 and got["never_surfaced"] == 0 and out.is_dir()


def make_baseline(tmp_path: Path, *, calls: int, turns: int, max_turns: int = 30, error: str | None = None) -> Path:
    """A skill-arm output folder: the main conversation itself makes `calls` corpus calls and then writes the page."""
    page = "| A | B | C |\n|---|---|---|\n" + "".join(
        f"| m{n} | x | r{n}/x@{'c' * 40} f{n}.py:1 |\n" for n in range(1, 6)
    )
    first = "github.com/r1/x f1.py github.com/r2/x f2.py github.com/r3/x f3.py"
    second = "github.com/r4/x f4.py github.com/r5/x f5.py"
    results = [first, second] + ["nothing new"] * (calls - 2)
    out = make_output(tmp_path, page, spawned=False, error=error, turns=[[text] for text in results])
    data = json.loads((out / "aggregate-result.json").read_text(encoding="utf-8"))
    data["cases"][0]["maxTurns"] = max_turns
    data["cases"][0]["arms"]["with"][0]["turns"] = turns
    (out / "aggregate-result.json").write_text(json.dumps(data), encoding="utf-8")
    return out


def test_the_baseline_verdict_reads_the_main_conversation_of_step_ones_skill_run(tmp_path: Path) -> None:
    out = make_baseline(tmp_path, calls=40, turns=28)
    verdict, why = baseline_verdict(out)
    assert (verdict, why) == ("pattern", ()), "40 calls, the last new source at call 2, 80% thinking"
    stopped = tmp_path / "again"
    stopped.mkdir()
    verdict, why = baseline_verdict(make_baseline(stopped, calls=40, turns=30))
    assert verdict == "inconclusive" and any("ended" in reason for reason in why), "it used all its turns"


def test_the_baseline_command_prints_the_verdict(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["baseline", str(make_baseline(tmp_path, calls=12, turns=14))]) == 0
    printed = capsys.readouterr().out
    assert printed.startswith("no-pattern") and "12 calls" in printed


def test_a_second_block_of_pairs_continues_the_replicate_and_position_numbers_after_the_pilot() -> None:
    pilot = schedule(CASES, 1, seed=5)
    starts = [item.arm for item in pilot[::2]]
    assert sorted(starts) == ["current", "current", "lean", "lean"], "one pair per case is still balanced"
    more = schedule(CASES, 2, seed=6, first_replicate=2, first_position=len(pilot))
    assert {item.replicate for item in more} == {2, 3}
    assert [item.position for item in more] == list(range(len(pilot), len(pilot) + len(more)))
    names = [run_dir_name(item) for item in pilot + more]
    assert len(set(names)) == len(names), "no run folder is used twice"
    pairs = {(item.case, item.replicate) for item in pilot + more}
    assert len(pairs) == len(CASES) * 3, "the pilot's pairs are kept, the new ones are the other replicates"
    first = {}
    for item in more:
        first.setdefault((item.case, item.replicate), item.arm)
    assert sorted(first.values()).count("current") == len(first) // 2, "the new block is balanced on its own"


def test_the_plan_command_prints_each_runs_command_in_order_and_runs_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    argv = ["plan", "--cases", *CASES, "--pairs-per-case", "1", "--current", "/p/cur", "--lean", "/p/lean"]
    assert main([*argv, "--runs", str(tmp_path / "runs")]) == 0
    printed = capsys.readouterr().out
    assert printed.count("claude plugin eval") == 8 and printed.count("# 00") >= 8
    assert not (tmp_path / "runs").exists(), "printing a plan creates nothing"
    assert main([*argv, "--runs", str(tmp_path / "runs"), "--first-replicate", "2", "--first-position", "8"]) == 0
    assert "# 008 " in capsys.readouterr().out


def with_one_unfinished_lean_page(rows: list[Run]) -> list[Run]:
    index = next(i for i, r in enumerate(rows) if r.arm == "lean")
    r = rows[index]
    rows[index] = Run(r.case, r.replicate, r.arm, r.cost, r.verified, r.coverage, False, r.graders, r.calls, r.seconds)
    return rows


def test_one_unfinished_lean_page_blocks_adoption_at_eight_pairs_but_not_at_twelve() -> None:
    # 90% of the pairs: all 8 of 8 are needed at the smallest size, 11 of 12 are enough at 12.
    eight = final(with_one_unfinished_lean_page(pairs(4, 2, ratio=0.6)), pairs_needed=8)
    assert eight.outcome == "keep-current" and any("complete pages" in reason for reason in eight.reasons)
    twelve = final(with_one_unfinished_lean_page(pairs(4, 3, ratio=0.6)), pairs_needed=12)
    assert twelve.outcome == "adopt", twelve.reasons
    assert twelve.stats["lean_complete"] == 11 and twelve.stats["current_complete"] == 12


# --- one finished run, from the harness's trace.jsonl -----------------------------------------------------


def test_a_finished_runs_trace_is_summarised_without_any_machine_detail(tmp_path: Path) -> None:
    page = (
        "| Approach | Repos |\n|---|---|\n| Q | r1/x@" + "c" * 7 + " f1.py:1, r2/y@" + "d" * 7 + " f2.py:1 |\n\n"
        "- r1/x@" + "c" * 40 + " | f1.py:1-2 | class P (MIT) | pattern only\n"
        "- r2/y@" + "d" * 40 + " | f2.py:1-9 | class P (MIT) | pattern only\n"
        "- Licence classes are automated verdicts, not legal advice.\n"
    )
    turns = [["github.com/r1/x f1.py", "nothing"], ["github.com/r2/y f2.py"]]
    summary = trace_summary(write_trace(tmp_path / "trace.jsonl", trace_rows(page, turns)))
    assert summary["models"] == ["claude-test"] and summary["costUsd"] == 3.2
    assert summary["run"] == {
        "output_tokens": 1000,
        "thinking_tokens": 800,
        "cache_read_tokens": 5000,
        "cache_write_tokens": 700,
    }
    assert summary["subagent"] == {
        "model_turns": 2,
        "calls": 3,
        "most_calls_in_a_turn": 2,
        "output_tokens": 900,
        "thinking_tokens": 740,
    }, "the run's total less the main conversation's own usage"
    assert summary["page"]["sources"] == 2 and summary["page"]["complete"] is True
    assert summary["page"]["by_call"] == {"10": 2, "20": 2, "30": 2, "40": 2, "50": 2}
    assert (summary["page"]["last_90_call"], summary["page"]["calls_after_90"]) == (3, 0)
    assert summary["page"]["words"] > 10
    assert "/Users/" not in json.dumps(summary)
    with pytest.raises(ValueError, match="no agent"):
        trace_summary(write_trace(tmp_path / "main.jsonl", trace_rows(page, turns, spawned=False)))


def test_the_runs_of_one_decision_must_all_have_used_the_same_model(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clones, sha = make_repo(tmp_path)
    root, pins = fill_runs(tmp_path, sha, [("current", 4.0), ("lean", 2.0)] * 2)
    argv = ["decide", str(root), "--stage", "0", "--clones", str(clones), "--pins", str(pins)]
    assert main(argv) == 0
    record = json.loads((root / "decision-stage0.json").read_text(encoding="utf-8"))
    assert record["models"] == ["claude-test"]
    odd = next((root / "runs").iterdir())
    trace = next(tmp_path.glob("base*/temp/out/trace.jsonl"))
    for path in tmp_path.glob("base*/temp/out/trace.jsonl"):
        if path.parent.parent.parent.name == "base0":
            path.write_text(path.read_text(encoding="utf-8").replace("claude-test", "claude-other"), encoding="utf-8")
    assert odd.is_dir() and trace.is_file()
    with pytest.raises(SystemExit):
        main(argv)
    assert "one model" in capsys.readouterr().err


def test_every_run_of_the_agent_level_work_is_pinned_to_sonnet_and_the_protocol_says_so() -> None:
    protocol = (Path(__file__).resolve().parents[1] / "evals" / "AB-PRIOR-ART.md").read_text(encoding="utf-8")
    assert MODEL == "sonnet" and "`--model sonnet`" in protocol
