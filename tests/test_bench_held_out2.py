"""The second held-out set's score: the first set's rules, five tools (ours, two lists of ours, two public tools)."""

import json
from pathlib import Path

import pytest

from engineering_corpus.bench.held_out import (
    SET_1,
    SET_2,
    HeldOutError,
    figures,
    load,
    load_recorded,
    main,
    recorded_figures,
    recorded_only,
    robustness,
    score_tool,
    summary,
)

REPO = "github.com/o/r"
OURS, SEMANTIC, KEYWORD, GITHUB, SEARCHCODE = (
    "engineering-corpus",
    "engineering-corpus-semantic",
    "engineering-corpus-keyword",
    "github",
    "searchcode",
)
TOOLS = (OURS, SEMANTIC, KEYWORD, GITHUB, SEARCHCODE)


def write(path: Path, content: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content if isinstance(content, str) else json.dumps(content), encoding="utf-8")


def second_set(tmp_path: Path, *, answers: dict[str, dict[str, list[str]]] | None = None) -> Path:
    """Two queries (an issue and a docs page) whose proof is a.py; ours finds it first, the others do not."""
    write(
        tmp_path / "eval" / "heldout2_queries.toml",
        f'[[queries]]\nid = "q1"\nquery = "find a"\nrelevant = ["{REPO}/a.py"]\n\n'
        f'[[queries]]\nid = "q2"\nquery = "find a too"\nrelevant = ["{REPO}/a.py"]\n',
    )
    write(
        tmp_path / "eval" / "heldout2_sources.json",
        {
            "q1": {"kind": "issue", "source": "issue o/r#1", "basis": "rule"},
            "q2": {"kind": "docs-page", "source": "page o/r", "basis": "judgement"},
        },
    )
    folder = tmp_path / "eval" / "benchmark" / "held-out2"
    write(folder / "labels.json", {"q1": {f"{REPO}/b.py": 3, f"{REPO}/c.py": 0}, "q2": {f"{REPO}/b.py": 2}})
    ranked = {
        OURS: ["a.py", "b.py"],
        SEMANTIC: ["b.py", "a.py"],
        KEYWORD: ["c.py", "d.py"],
        GITHUB: ["c.py", "e.py"],
        SEARCHCODE: ["d.py", "a.py"],
    }
    write(
        folder / "answers.json",
        answers
        or {tool: {q: [f"{REPO}/{name}" for name in files] for q in ("q1", "q2")} for tool, files in ranked.items()},
    )
    write(folder / "post-pin.json", {GITHUB: {"q1": [f"{REPO}/e.py"]}, SEARCHCODE: {}})
    write(
        folder / "meta.json",
        {
            "dropped": [],
            "graded": "2026-11-17",
            "graded_files": 3,
            "judge": "one Sonnet model, one grade 0 to 3 per file; a file graded 2 or 3 is relevant",
            "queries": 2,
            "recorded": ["2026-11-16"],
        },
    )
    return tmp_path


def test_the_second_set_is_read_from_its_own_folder_with_its_five_tools(tmp_path: Path) -> None:
    data = load(second_set(tmp_path), SET_2)
    assert set(data.answers) == set(TOOLS) and data.spec is SET_2
    assert [q.stratum for q in data.queries] == ["issue", "docs-page"]
    assert data.graded == "2026-11-17" and data.dropped == ()
    assert SET_1.tools != SET_2.tools and SET_1.folder != SET_2.folder


def test_every_one_of_the_five_tools_must_answer_every_query(tmp_path: Path) -> None:
    answers = {tool: {"q1": [f"{REPO}/a.py"], "q2": [f"{REPO}/a.py"]} for tool in TOOLS[:-1]}
    with pytest.raises(HeldOutError, match="every tool"):
        load(second_set(tmp_path, answers=answers), SET_2)


def test_the_five_tools_are_scored_by_the_first_sets_rules(tmp_path: Path) -> None:
    data = load(second_set(tmp_path), SET_2)
    ours = score_tool(data, OURS)
    assert ours["metrics"]["recall@20"] == 1.0 and ours["metrics"]["mrr"] == 1.0
    assert score_tool(data, SEMANTIC)["metrics"]["recall@20"] == 1.0, "b.py is graded 3, a.py is the proof"
    assert score_tool(data, KEYWORD)["metrics"]["recall@20"] == 0.0


def test_the_worlds_are_every_subset_of_five_tools_and_ours_leads_over_the_public_tools_and_its_own_lists(
    tmp_path: Path,
) -> None:
    data = load(second_set(tmp_path), SET_2)
    result = robustness(data)
    assert result["worlds_total"] == 32
    assert set(result["range"]) == set(TOOLS)
    assert all(0 <= result["ours_leads"][m] <= 32 for m in ("recall@20", "ndcg@10", "mrr"))
    assert result["ours_above"].keys() == {SEMANTIC, KEYWORD}, "ours against each of its own two lists"
    published = result["worlds"]["none"]
    assert published[OURS]["mrr"] > published[KEYWORD]["mrr"], (
        "the keyword list never finds a.py in the published score"
    )


def test_the_second_sets_figures_name_every_tool_each_kind_and_the_thirty_two_worlds(tmp_path: Path) -> None:
    rows = {row["key"]: row for row in figures(load(second_set(tmp_path), SET_2))}
    for key in (
        "ours-recall-20",
        "semantic-list-alone-ndcg-10",
        "keyword-list-alone-mrr",
        "github-keywords-unjudged-10",
        "searchcode-keywords-queries-answered",
        "ours-docs-page-queries-recall-20",
        "semantic-list-alone-issue-queries-mrr",
        "worlds",
        "ours-above-semantic-list-alone-in-worlds-recall-20",
        "ours-above-keyword-list-alone-in-worlds-mrr",
        "queries-docs-page",
    ):
        assert key in rows, key
    assert rows["worlds"]["value"] == 32
    assert rows["ours-recall-20"]["group"] == "Main rule, all 2 queries (files absent at the pin count as not relevant)"
    assert "semantic-list-alone-post-pin-upper-bound-recall-20" not in rows, "only the two public tools search HEAD"
    assert "github-keywords-post-pin-upper-bound-recall-20" in rows
    assert rows["post-pin-files"]["value"] == 1, "github's e.py for q1, the only post-pin file in a top ten"


def test_the_second_sets_summary_is_a_kit_table_source_dated_by_its_grades(tmp_path: Path) -> None:
    document, day = summary(second_set(tmp_path), SET_2)
    assert day == "2026-11-17" and document["generated"] == "2026-11-17" and document["derived"] == []
    assert any(row["key"] == "worlds" for row in document["figures"])


def recorded_set(tmp_path: Path) -> Path:
    """The fixture set as it is after the recording and before any grade: the answers and the recording day only."""
    root = second_set(tmp_path)
    folder = root / "eval" / "benchmark" / "held-out2"
    (folder / "labels.json").unlink()
    (folder / "post-pin.json").unlink()
    write(folder / "meta.json", {"recorded": ["2026-11-19"]})
    return root


def test_a_folder_with_answers_and_no_grades_is_a_recorded_set_and_one_with_grades_is_not(tmp_path: Path) -> None:
    assert recorded_only(recorded_set(tmp_path / "a"), SET_2)
    assert not recorded_only(second_set(tmp_path / "b"), SET_2)
    assert not recorded_only(tmp_path / "nothing", SET_2), "no folder at all is not a recorded set either"


def test_a_recorded_set_loads_its_queries_answers_and_days_without_a_label_or_a_judge(tmp_path: Path) -> None:
    data = load_recorded(recorded_set(tmp_path), SET_2)
    assert [q.id for q in data.queries] == ["q1", "q2"] and data.recorded == ("2026-11-19",)
    assert set(data.answers) == set(SET_2.tools) and len(data.answers_sha256) == 64
    with pytest.raises(HeldOutError, match=r"labels\.json"):
        load(recorded_set(tmp_path / "again"), SET_2)  # the graded form still needs its grades


def test_a_recorded_set_whose_tool_is_missing_or_whose_day_is_not_a_day_is_refused(tmp_path: Path) -> None:
    root = recorded_set(tmp_path / "a")
    answers = root / "eval" / "benchmark" / "held-out2" / "answers.json"
    kept = json.loads(answers.read_text(encoding="utf-8"))
    write(answers, {tool: files for tool, files in kept.items() if tool != GITHUB})
    with pytest.raises(HeldOutError, match="every tool"):
        load_recorded(root, SET_2)
    other = recorded_set(tmp_path / "b")
    write(other / "eval" / "benchmark" / "held-out2" / "meta.json", {"recorded": ["19 Nov"]})
    with pytest.raises(HeldOutError, match="recorded"):
        load_recorded(other, SET_2)


def test_the_recorded_figures_count_what_each_arm_returned_and_hold_no_score(tmp_path: Path) -> None:
    data = load_recorded(recorded_set(tmp_path), SET_2)
    rows = {row["key"]: row for row in recorded_figures(data)}
    assert rows["queries-total"]["value"] == 2 and rows["queries-issue"]["value"] == 1
    assert rows["queries-docs-page"]["value"] == 1
    for tool in ("ours", "semantic-list-alone", "keyword-list-alone", "github-keywords", "searchcode-keywords"):
        assert rows[f"{tool}-queries-answered"]["value"] == 2, tool
        assert rows[f"{tool}-files-in-the-first-ten"]["value"] == 4, tool
        assert rows[f"{tool}-files-in-the-first-twenty"]["value"] == 4, tool
    assert not any(word in key for key in rows for word in ("recall", "ndcg", "mrr", "unjudged", "worlds")), (
        "nothing is graded, so no score and no world exists yet"
    )
    assert rows["ours-queries-answered"]["group"] == "Recording: what each tool returned for the 2 queries"


def test_an_arm_that_returned_nothing_for_a_query_has_not_answered_it(tmp_path: Path) -> None:
    root = recorded_set(tmp_path)
    answers = root / "eval" / "benchmark" / "held-out2" / "answers.json"
    kept = json.loads(answers.read_text(encoding="utf-8"))
    kept[GITHUB]["q2"] = []
    write(answers, kept)
    rows = {row["key"]: row for row in recorded_figures(load_recorded(root, SET_2))}
    assert rows["github-keywords-queries-answered"]["value"] == 1
    assert rows["github-keywords-files-in-the-first-ten"]["value"] == 2


def test_the_command_prints_the_counts_of_a_recorded_set_and_no_score(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(recorded_set(tmp_path))
    assert main(["--set", "2"]) == 0
    out = capsys.readouterr().out
    assert "2 queries recorded 2026-11-19, not graded" in out and "ours: queries answered" in out
    assert "recall" not in out and "answers sha256 " in out


def test_both_states_count_the_queries_by_how_their_proofs_were_made(tmp_path: Path) -> None:
    graded = {row["key"]: row for row in figures(load(second_set(tmp_path / "g"), SET_2))}
    recorded = {row["key"]: row for row in recorded_figures(load_recorded(recorded_set(tmp_path / "r"), SET_2))}
    for rows in (graded, recorded):
        assert (rows["queries-by-rule"]["value"], rows["queries-by-judgement"]["value"]) == (1, 1)
        assert rows["queries-by-rule"]["group"] == "Counts" == rows["queries-by-judgement"]["group"]
    assert "queries-by-rule" not in {row["key"] for row in figures(load(Path(), SET_1))}, "the first set has no basis"


def test_a_query_with_no_or_an_unknown_proof_basis_is_refused_for_the_second_set(tmp_path: Path) -> None:
    for index, bad in enumerate((None, "guess")):
        root = second_set(tmp_path / f"b{index}")
        path = root / "eval" / "heldout2_sources.json"
        sources = json.loads(path.read_text(encoding="utf-8"))
        sources["q1"].pop("basis")
        if bad:
            sources["q1"]["basis"] = bad
        write(path, sources)
        with pytest.raises(HeldOutError, match="basis"):
            load(root, SET_2)


def test_the_tracked_second_set_sources_hold_the_counts_the_page_will_say() -> None:
    sources = json.loads((Path(__file__).resolve().parents[1] / "eval" / "heldout2_sources.json").read_text("utf-8"))
    by = [row["basis"] for row in sources.values()]
    assert (by.count("rule"), by.count("judgement"), len(by)) == (21, 19, 40)
