"""The held-out set's score, recomputed from tracked files: paths and grades, no excerpt text."""

import json
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from engineering_corpus.bench.held_out import (
    HeldOut,
    HeldOutError,
    figures,
    load,
    robustness,
    score_tool,
    summary,
)
from engineering_corpus.evaluate import SeedQuery

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "eval" / "benchmark" / "held-out"
OURS, GITHUB, SEARCHCODE = "engineering-corpus", "github", "searchcode"
REPO = "github.com/o/r"


def tracked() -> HeldOut:
    return load(ROOT)


def copy_inputs(tmp_path: Path) -> Path:
    """A root with the tracked inputs, to change one of them."""
    (tmp_path / "eval").mkdir()
    for name in ("heldout_queries.toml", "heldout_sources.json"):
        shutil.copy(ROOT / "eval" / name, tmp_path / "eval" / name)
    shutil.copytree(FOLDER, tmp_path / "eval" / "benchmark" / "held-out")
    return tmp_path


def small(answers: dict[str, list[str]], labels: dict[str, int]) -> HeldOut:
    """One query whose proof is a.py; `answers` is each tool's list, `labels` the judged files."""
    query = SeedQuery("q1", "find a", (f"{REPO}/a.py",), stratum="issue")
    return HeldOut(
        queries=(query,),
        labels={"q1": {f"{REPO}/{name}": grade for name, grade in labels.items()}},
        answers={tool: {"q1": [f"{REPO}/{name}" for name in files]} for tool, files in answers.items()},
        post_pin={GITHUB: {}, SEARCHCODE: {}},
        dropped=(),
        graded="2026-11-13",
    )


def test_the_tracked_inputs_hold_paths_and_grades_only_for_the_58_queries() -> None:
    data = tracked()
    assert len(data.queries) == 58 and sum(len(g) for g in data.labels.values()) == 916
    assert set(data.answers) == {OURS, GITHUB, SEARCHCODE}
    for tool, by_query in data.answers.items():
        assert set(by_query) == {q.id for q in data.queries}, tool
        assert all(isinstance(f, str) for files in by_query.values() for f in files), tool
    assert {q.stratum for q in data.queries} == {"issue", "docs-index", "layout"}
    raw = json.loads((FOLDER / "answers.json").read_text(encoding="utf-8"))
    assert all(isinstance(files, list) for by_query in raw.values() for files in by_query.values())
    # No excerpt text, no score, no line range: a path has no whitespace and no more than the repo and its file.
    assert all(" " not in f and "\n" not in f for by_query in raw.values() for fs in by_query.values() for f in fs)


def test_the_module_recomputes_every_figure_the_kit_publishes_today_from_the_tracked_inputs() -> None:
    published = {
        row["key"]: row
        for row in json.loads((ROOT / "eval/benchmark/sources/held-out-score.json").read_text("utf-8"))["figures"]
    }
    mine = {row["key"]: row for row in figures(tracked())}
    assert set(published) <= set(mine), sorted(set(published) - set(mine))
    for key, row in published.items():
        assert mine[key]["value"] == pytest.approx(row["value"], abs=1e-12), key
        assert (mine[key]["expression"], mine[key]["unit"], mine[key]["group"]) == (
            row["expression"],
            row["unit"],
            row["group"],
        ), key
    assert mine["ours-recall-20"]["value"] == pytest.approx(0.89325910780085, abs=1e-12)


def test_a_changed_grade_changes_the_score() -> None:
    data = tracked()
    before = score_tool(data, OURS)["metrics"]["ndcg@10"]
    query, ranked = next((q, files) for q, files in data.answers[OURS].items() if files)
    top = ranked[0]
    flipped = {**data.labels, query: {**data.labels[query], top: 3 if data.labels[query].get(top, 0) < 2 else 0}}
    after = score_tool(replace(data, labels=flipped), OURS)["metrics"]["ndcg@10"]
    assert after != before


def test_load_refuses_an_answer_with_anything_but_paths(tmp_path: Path) -> None:
    root = copy_inputs(tmp_path)
    path = root / "eval" / "benchmark" / "held-out" / "answers.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    first = next(iter(document[OURS]))
    document[OURS][first][0] = {"path": document[OURS][first][0], "snippet": "def f(): ..."}
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(HeldOutError, match="paths only"):
        load(root)


def test_load_refuses_a_grade_outside_zero_to_three_and_a_grade_for_an_unknown_query(tmp_path: Path) -> None:
    root = copy_inputs(tmp_path)
    path = root / "eval" / "benchmark" / "held-out" / "labels.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    query = next(iter(document))
    document[query][next(iter(document[query]))] = 4
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(HeldOutError, match="grade"):
        load(root)
    document[query][next(iter(document[query]))] = 2
    document["no-such-query"] = {f"{REPO}/z.py": 3}
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(HeldOutError, match="unknown quer"):
        load(root)


def test_a_relevant_unjudged_file_joins_the_denominator_of_the_tools_that_did_not_return_it() -> None:
    """Ours returns a (proof) and b (graded 3); GitHub returns c (graded 0) and x (not graded); searchcode returns x
    and y (neither graded). Published, ours has recall 1.0 and the others 0. If x is relevant ours falls to 2/3."""
    data = small(
        {OURS: ["a.py", "b.py"], GITHUB: ["c.py", "x.py"], SEARCHCODE: ["x.py", "y.py"]},
        {"b.py": 3, "c.py": 0},
    )
    assert score_tool(data, OURS)["metrics"]["recall@20"] == pytest.approx(1.0)
    assert score_tool(data, OURS)["unjudged_at_20"] == 0.0
    assert score_tool(data, GITHUB)["unjudged_at_20"] == pytest.approx(0.5)
    assert score_tool(data, SEARCHCODE)["unjudged_at_20"] == pytest.approx(1.0)
    worlds = robustness(data)["worlds"]
    assert set(worlds) == {
        "none",
        OURS,
        GITHUB,
        SEARCHCODE,
        f"{OURS}+{GITHUB}",
        f"{OURS}+{SEARCHCODE}",
        f"{GITHUB}+{SEARCHCODE}",
        f"{OURS}+{GITHUB}+{SEARCHCODE}",
    }
    assert worlds[GITHUB][OURS]["recall@20"] == pytest.approx(2 / 3)
    assert worlds[GITHUB][GITHUB]["recall@20"] == pytest.approx(1 / 3)
    assert worlds[f"{GITHUB}+{SEARCHCODE}"][OURS]["recall@20"] == pytest.approx(2 / 4)
    low_high = robustness(data)["range"]
    assert low_high[OURS]["recall@20"] == (pytest.approx(0.5), pytest.approx(1.0))


def test_ours_stays_ahead_of_both_tools_in_every_one_of_the_eight_worlds_on_all_three_metrics() -> None:
    result = robustness(tracked())
    assert len(result["worlds"]) == 8
    assert result["worlds_total"] == 8
    for metric in ("recall@20", "ndcg@10", "mrr"):
        assert result["ours_leads"][metric] == 8, metric
        for name, world in result["worlds"].items():
            assert all(world[OURS][metric] > world[t][metric] for t in (GITHUB, SEARCHCODE)), (name, metric)


def test_the_summary_is_the_kit_table_source_with_the_figures_and_the_day_they_were_graded() -> None:
    document, day = summary(ROOT)
    assert day == "2026-11-13" and document["schema"] == 1 and document["derived"] == []
    keys = [row["key"] for row in document["figures"]]
    assert len(keys) == len(set(keys))
    assert {"ours-unjudged-20", "github-keywords-unjudged-20", "searchcode-keywords-unjudged-20"} <= set(keys)
    assert {"worlds", "ours-leads-in-worlds-recall-20", "ours-leads-in-worlds-ndcg-10", "ours-leads-in-worlds-mrr"} <= (
        set(keys)
    )
    for row in document["figures"]:
        assert set(row) == {"key", "expression", "group", "unit", "value"}, row["key"]
