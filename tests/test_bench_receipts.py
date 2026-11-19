"""The receipt check of the agent eval: after a run, every page an agent wrote must
end with a receipt block in the agreed form, every source it cites in the text must have a receipt line, and every
receipt line must resolve in the corpus's own clones (the commit is the pin, the file is in the pinned tree, the lines
are in the file). Nothing here calls a model."""

import json
import subprocess
from pathlib import Path

import pytest

from engineering_corpus.bench.receipts import (
    check_page,
    decision_searches,
    main,
    parse_receipts,
)

CLOSING = "Licence classes are automated verdicts, not legal advice."
SHA = "a" * 40


def make_repo(tmp_path: Path) -> tuple[Path, str]:
    """A bare clone of one commit holding `a.py` (three lines), at `<clones>/o/r.git`: the clones folder and the pin."""
    work = tmp_path / "work"
    work.mkdir()
    run = lambda *args: subprocess.run(["git", "-C", str(work), *args], check=True, capture_output=True, text=True)  # noqa: E731, S603, S607
    run("init", "-q")
    (work / "a.py").write_text("one\ntwo\nthree\n", encoding="utf-8")
    run("add", "a.py")
    run("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "x")
    sha = run("rev-parse", "HEAD").stdout.strip()
    bare = tmp_path / "clones" / "o" / "r.git"
    bare.parent.mkdir(parents=True)
    subprocess.run(["git", "clone", "-q", "--bare", str(work), str(bare)], check=True, capture_output=True)  # noqa: S603, S607
    return tmp_path / "clones", sha


def block(*lines: str, closing: bool = True) -> str:
    return "Some page.\n\n" + "\n".join(lines) + ("\n" + CLOSING if closing else "") + "\n"


def line(
    sha: str = SHA, *, repo: str = "o/r", where: str = "a.py:1-3", klass: str = "P (MIT)", mode: str = "pattern only"
) -> str:
    return f"- {repo}@{sha} | {where} | class {klass} | {mode}"


def test_a_receipt_line_is_read_with_its_source_class_licence_and_mode() -> None:
    page = block(
        line(),
        line(where="b.py:5-9", klass="W (LGPL-2.1-only)", mode="copied with notice | notice: (c) A. B., LGPL-2.1-only"),
        line(repo="x/y", where="c.go:7", klass="U (none)"),
    )
    receipts, problems = parse_receipts(page)
    assert problems == []
    assert [(r.repo, r.sha, r.path, r.first, r.last) for r in receipts] == [
        ("o/r", SHA, "a.py", 1, 3),
        ("o/r", SHA, "b.py", 5, 9),
        ("x/y", SHA, "c.go", 7, 7),
    ]
    assert [(r.klass, r.spdx, r.mode) for r in receipts] == [
        ("P", "MIT", "pattern only"),
        ("W", "LGPL-2.1-only", "copied with notice"),
        ("U", "none", "pattern only"),
    ]
    assert receipts[1].notice == "(c) A. B., LGPL-2.1-only"


@pytest.mark.parametrize(
    ("bad", "why"),
    [
        (line("a" * 7), "40-character commit"),
        (line(klass="X (MIT)"), "class"),
        (line(klass="R (GPL-3.0-only)", mode="copied with notice | notice: x"), "R and U are pattern only"),
        (line(klass="W (LGPL-2.1-only)", mode="copied with notice"), "notice"),
        (line(klass="U (MIT)"), "class U has no licence id"),
        (line(klass="P (none)"), "licence id"),
        (line(mode="paste it"), "pattern only"),
    ],
)
def test_a_receipt_line_that_breaks_the_form_is_named(bad: str, why: str) -> None:
    receipts, problems = parse_receipts(block(bad))
    assert receipts == [] and len(problems) == 1 and why in problems[0], problems


def test_a_page_must_end_with_its_closing_line_and_say_no_sources_cited_when_it_cites_none() -> None:
    clones = Path("/nonexistent")
    assert any("closing line" in p for p in check_page(block(line(), closing=False), clones, {}).problems)
    none = f"The corpus has nothing on this.\n\nNo sources cited.\n{CLOSING}\n"
    assert check_page(none, clones, {}).problems == ()
    silent = f"The corpus has nothing on this.\n{CLOSING}\n"
    assert any("No sources cited" in p for p in check_page(silent, clones, {}).problems)
    both = block(line(), "No sources cited.")
    assert any("No sources cited" in p for p in check_page(both, clones, {}).problems)
    cites = f"See o/r@{'b' * 7} a.py:2.\n\nNo sources cited.\n{CLOSING}\n"
    assert any("cited without a receipt" in p for p in check_page(cites, clones, {}).problems)


def test_a_source_cited_in_the_text_needs_its_own_receipt_line(tmp_path: Path) -> None:
    clones, pin = make_repo(tmp_path)
    page = "| Approach | Repos |\n|---|---|\n| Q | o/r@" + pin[:7] + " a.py:2, o/r@" + pin[:7] + " b.py:1 |\n\n"
    page += line(pin) + "\n" + CLOSING + "\n"
    report = check_page(page, clones, {"github.com/o/r": pin})
    assert [p for p in report.problems if "cited without a receipt" in p] == ["cited without a receipt: o/r b.py"]


def test_every_receipt_line_must_resolve_in_the_corpus_clones(tmp_path: Path) -> None:
    clones, pin = make_repo(tmp_path)
    pins = {"github.com/o/r": pin}
    good = check_page(block(line(pin, where="a.py:1-3")), clones, pins)
    assert good.problems == () and (good.receipts, good.resolved) == (1, 1)
    cases = {
        "wrong-commit": line("0" * 40),
        "no-such-file": line(pin, where="b.py:1-2"),
        "line-out-of-range": line(pin, where="a.py:2-9"),
        "unknown-repo": line(pin, repo="o/z"),
    }
    for reason, bad in cases.items():
        report = check_page(block(bad), clones, pins)
        assert (report.receipts, report.resolved) == (1, 0), reason
        assert any(reason in p for p in report.problems), (reason, report.problems)


def test_the_licence_id_must_be_the_one_the_index_holds_for_the_repo(tmp_path: Path) -> None:
    clones, pin = make_repo(tmp_path)
    pins = {"github.com/o/r": pin}
    report = check_page(block(line(pin, klass="P (Apache-2.0)")), clones, pins, licences={"github.com/o/r": "MIT"})
    assert any("licence id" in p and "MIT" in p for p in report.problems)
    assert check_page(block(line(pin)), clones, pins, licences={"github.com/o/r": "MIT"}).problems == ()


def test_the_decision_searches_of_a_run_are_the_corpus_searches_that_asked_for_that_kind() -> None:
    def use(name: str, **args: object) -> dict:
        return {"role": "assistant", "content": [{"type": "tool_use", "id": "x", "name": name, "input": args}]}

    server = "mcp__plugin_engineering-corpus_engineering-corpus__"
    messages = [
        use(server + "corpus_search", query="why we chose this", kind="decision", repos=["o/r"]),
        use(server + "corpus_search", query="retry", kind=None),
        use(server + "corpus_read", repo="o/r", path="a.py"),
        {"role": "user", "content": "kind decision"},
        use("corpus_search", query="alternatives we considered", kind="decision"),
    ]
    assert decision_searches(messages) == 2


# --- the command over a run's output folder -----------------------------------------------------------


def trace_of(page: str, *, searched: bool = True) -> list[dict]:
    search = {"type": "tool_use", "id": "c1", "name": "corpus_search", "input": {"query": "why", "kind": "decision"}}
    plain = {"type": "tool_use", "id": "c1", "name": "corpus_search", "input": {"query": "retry"}}
    rows = [
        {"type": "assistant", "message": {"role": "assistant", "id": "m1", "content": [search if searched else plain]}},
        {
            "type": "user",
            "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "c1", "content": "x"}]},
        },
        {
            "type": "assistant",
            "message": {"role": "assistant", "id": "m2", "content": [{"type": "text", "text": page}]},
        },
        {"type": "result", "total_cost_usd": 1.0, "usage": {}, "model_usage_since_last_result": {}},
    ]
    return [{**row, "parent_tool_use_id": None} for row in rows]


def test_the_command_checks_every_plugin_run_of_every_case_and_fails_on_any_problem(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    clones, pin = make_repo(tmp_path)
    pins = tmp_path / "compare.toml"
    pins.write_text(
        f'[[repos]]\nurl = "https://github.com/o/r"\ndefault_branch = "main"\nlicence = "MIT"\ncommit = "{pin}"\n',
        encoding="utf-8",
    )
    out = tmp_path / "out"
    out.mkdir()
    cases = []
    for name, page, searched in (
        ("explorer-x", block(line(pin)), True),
        ("explorer-y", block(line(pin)), False),
        ("miner-z", block(line("0" * 40)), False),
    ):
        trace = tmp_path / f"{name}.jsonl"
        trace.write_text("".join(json.dumps(row) + "\n" for row in trace_of(page, searched=searched)), encoding="utf-8")
        run = {"tracePath": str(trace), "score": 1, "costUsd": 1.0, "durationSeconds": 1, "graders": [], "error": None}
        base = {"tracePath": None, "score": 0, "costUsd": 0.1, "durationSeconds": 1, "graders": [], "error": None}
        cases.append({"name": name, "arms": {"with": [run], "without": [base]}})
    (out / "aggregate-result.json").write_text(json.dumps({"cases": cases}), encoding="utf-8")
    argv = [str(out), "--clones", str(clones), "--pins", str(pins)]
    assert main(argv) == 1, "the explorer that never searched for decisions and the miner's wrong commit are problems"
    printed = capsys.readouterr().out
    assert "explorer-x" in printed and "ok" in printed.split("explorer-x")[1].splitlines()[0]
    assert "no search for decision records" in printed and "wrong-commit" in printed
    report = json.loads((out / "receipts.json").read_text(encoding="utf-8"))
    assert [row["case"] for row in report["runs"]] == ["explorer-x", "explorer-y", "miner-z"], (
        "the baseline arm has no plugin"
    )
    assert main([*argv, "--case", "explorer-x"]) == 0
