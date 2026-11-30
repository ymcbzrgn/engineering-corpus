"""The benchmark report: one table per track, tools as rows, each tool on its better query form, with the
per-stratum scores beside the means, as JSON the site renders and as Markdown."""

import json
from pathlib import Path

import pytest

from engineering_corpus.bench.pool import POOL_DEPTH
from engineering_corpus.bench.public import SEARCHCODE, merged_requests_for, pins_from, searchcode_request
from engineering_corpus.bench.report import better_form, build, collect_arms, main, render_markdown
from engineering_corpus.bench.run import StratumScore, ToolReport
from engineering_corpus.bench.store import Store
from engineering_corpus.bench.tools import OURS, ours_request, track_b
from engineering_corpus.evaluate import SeedQuery

REPO = "github.com/pallets/itsdangerous"
SIGNER = f"{REPO}/src/itsdangerous/signer.py"
NOW = "2026-11-11T21:00:00Z"
GENERATED = "2026-11-11T22:00:00Z"


def metrics(recall: float, ndcg: float = 0.5, mrr: float = 0.5) -> dict[str, float]:
    return {"recall@20": recall, "ndcg@10": ndcg, "mrr": mrr}


def tool_report(
    label: str,
    recall: float,
    *,
    answered: int = 4,
    queries: int = 4,
    tokens: float | None = None,
    unjudged: float = 0.25,
) -> ToolReport:
    strata = {
        "how-to": StratumScore(3, min(answered, 3), metrics(recall) if answered else None),
        "identifier": StratumScore(1, max(answered - 3, 0), metrics(recall / 2) if answered > 3 else None),
    }
    return ToolReport(
        tool=label,
        queries=queries,
        answered=answered,
        errors=queries - answered,
        metrics=metrics(recall) if answered else None,
        unjudged_at_10=unjudged,
        latency_p50_ms=100.0 if answered else None,
        latency_p95_ms=900.0 if answered else None,
        failed=tuple(f"q{i}" for i in range(queries - answered)),
        answer_tokens_mean=tokens * 2 if tokens else None,
        tokens_per_relevant_hit=tokens,
        strata=strata,
    )


def test_the_better_form_is_the_one_with_more_recall_unless_one_form_failed_on_queries() -> None:
    assert better_form({"keywords": tool_report("k", 0.6), "query": tool_report("q", 0.3)}) == "keywords"
    assert better_form({"keywords": tool_report("k", 0.2), "query": tool_report("q", 0.3)}) == "query"
    # A form that lost queries to errors does not win on the queries that were left: it answered fewer.
    partial = tool_report("k", 0.9, answered=3)
    assert better_form({"keywords": partial, "query": tool_report("q", 0.3)}) == "query"
    # A form that answered nothing never wins.
    assert better_form({"keywords": tool_report("k", 0.0, answered=0), "query": tool_report("q", 0.1)}) == "query"
    # A tie keeps the first form in the order the benchmark asks them.
    assert better_form({"keywords": tool_report("k", 0.3), "query": tool_report("q", 0.3)}) == "keywords"


ARMS = {
    OURS: {"query": tool_report(OURS, 0.9, tokens=3000.0, unjudged=0.1)},
    "searchcode": {"keywords": tool_report("sc", 0.4, tokens=1500.0), "query": tool_report("sc", 0.2, tokens=1400.0)},
    "sourcegraph": {"keywords": tool_report("sg", 0.5, answered=3), "query": tool_report("sg", 0.0, answered=0)},
}


def test_the_data_has_one_row_per_tool_on_its_better_form_and_keeps_the_other_form_in_view() -> None:
    data = build(ARMS, {"how-to": 3, "identifier": 1}, GENERATED, skipped=["github (query)"])
    assert data["schema"] == 1 and data["generated"] == GENERATED
    [track] = data["tracks"]
    assert (track["id"], track["queries"], track["strata"]) == ("A", 4, {"how-to": 3, "identifier": 1})
    # Ours first, then the public tools alphabetically; never ordered by score.
    assert [(row["tool"], row["form"]) for row in track["tools"]] == [
        (OURS, "query"),
        ("searchcode", "keywords"),
        ("sourcegraph", "keywords"),
    ]
    searchcode = track["tools"][1]
    assert searchcode["metrics"] == metrics(0.4)
    assert searchcode["tokens_per_relevant_hit"] == 1500.0
    assert searchcode["other_forms"] == {"query": {"answered": 4, "errors": 0, **metrics(0.2)}}
    assert searchcode["strata"]["how-to"] == {"queries": 3, "answered": 3, **metrics(0.4)}
    sourcegraph = track["tools"][2]
    assert sourcegraph["partial"] is True and searchcode["partial"] is False
    assert sourcegraph["other_forms"]["query"] == {
        "answered": 0,
        "errors": 4,
        "recall@20": None,
        "ndcg@10": None,
        "mrr": None,
    }


def test_the_notes_say_what_the_numbers_cannot() -> None:
    notes = " ".join(build(ARMS, {"how-to": 3, "identifier": 1}, GENERATED, skipped=["github (query)"])["notes"])
    assert "not judged" in notes and "either way" in notes and "lower bound" not in notes
    assert "sourcegraph answered 3 of 4" in notes and "not scored as zero" in notes
    assert "github (query)" in notes and "not recorded" in notes
    assert "track B" in notes
    assert "o200k_base" in notes


def test_the_markdown_has_the_table_the_strata_and_both_forms() -> None:
    text = render_markdown(build(ARMS, {"how-to": 3, "identifier": 1}, GENERATED, skipped=[]))
    assert (
        "| Tool | Form | Answered | Recall@20 | nDCG@10 | MRR | Unjudged@10 | p50 / p95 (ms) | Tokens per"
        " relevant hit |" in text
    )
    assert "| engineering-corpus | query | 4/4 | 0.900 | 0.500 | 0.500 | 0.10 | 100 / 900 | 3,000 |" in text
    # Sourcegraph has no agent-facing answer: n/a, and its partial row says how many it answered.
    assert "| sourcegraph | keywords | 3/4 (partial) |" in text and "n/a |" in text
    # Per-stratum Recall@20, with a stratum a tool could not answer shown as such rather than as a score.
    assert "| Tool | how-to (3) | identifier (1) |" in text
    assert "| sourcegraph | 0.500 | - (0/1) |" in text
    assert "## Both query forms" in text


def recorded(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    queries = tmp_path / "gate.toml"
    entry = '[[queries]]\nid = "{id}"\nquery = "{query}"\nstratum = "how-to"\nrelevant = ["{doc}"]\n'
    queries.write_text(
        entry.format(id="sign", query="sign a value", doc=SIGNER)
        + entry.format(id="age", query="old signature", doc=SIGNER),
        encoding="utf-8",
    )
    pins = tmp_path / "corpus.toml"
    pins.write_text(
        f'[[repos]]\nurl = "https://{REPO}"\ndefault_branch = "main"\ncommit = "{"a" * 40}"\n', encoding="utf-8"
    )
    store = Store(tmp_path / "answers")
    seed = [SeedQuery("sign", "sign a value", (SIGNER,)), SeedQuery("age", "old signature", (SIGNER,))]
    hit = {
        "is_error": False,
        "text": ["hits"],
        "structured": {"hits": [{"repo": REPO, "path": "src/itsdangerous/signer.py"}]},
    }
    for query in seed:
        store.put(ours_request(query), {**hit, "latency_ms": 5.0}, now=NOW)
    # searchcode keywords is recorded for one query only: an incomplete recording is skipped and named, not scored.
    body = json.dumps(
        {"repository": f"https://{REPO}", "commit_sha": "a" * 40, "results": [{"file": "src/itsdangerous/signer.py"}]}
    )
    sc = {"is_error": False, "text": [body], "repository": f"https://{REPO}", "latency_ms": 7.0}
    store.put(searchcode_request(seed[0], "keywords"), sc, now=NOW)
    return queries, pins, store.root, tmp_path


def test_only_complete_recordings_are_collected_and_the_rest_are_named(tmp_path: Path) -> None:
    queries, pins, store, _ = recorded(tmp_path)
    arms, skipped = collect_arms([queries], None, store, pins)
    assert list(arms) == [OURS] and list(arms[OURS]) == ["query"]
    assert arms[OURS]["query"].metrics == pytest.approx(metrics(1.0, 1.0, 1.0))
    assert "searchcode (keywords)" in skipped and "github (query)" in skipped and (OURS + " (query)") not in skipped


def test_the_command_writes_the_json_and_the_markdown(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    queries, pins, store, out = recorded(tmp_path)
    argv = ["--store", str(store), "--queries", str(queries), "--pins", str(pins), "--out-dir", str(out / "report")]
    assert main(argv) == 0
    data = json.loads((out / "report" / "benchmark-track-a.json").read_text(encoding="utf-8"))
    assert [row["tool"] for row in data["tracks"][0]["tools"]] == [OURS]
    assert "| engineering-corpus | query | 2/2 |" in (out / "report" / "benchmark-track-a.md").read_text(
        encoding="utf-8"
    )
    assert "benchmark-track-a.json" in capsys.readouterr().out


def test_the_report_names_the_frozen_inputs_it_was_made_from() -> None:
    arms = {OURS: {"query": tool_report(OURS, 0.9)}}
    digest = "ab" * 32
    named = build(arms, {"how-to": 3, "identifier": 1}, GENERATED, skipped=[], inputs=digest)
    assert named["inputs"] == digest
    assert f"`{digest}`" in render_markdown(named)
    unnamed = build(arms, {"how-to": 3, "identifier": 1}, GENERATED, skipped=[])
    assert unnamed["inputs"] is None
    assert "not frozen" in render_markdown(unnamed)


def test_the_command_takes_the_digest_from_the_manifest_in_the_repo_folder(tmp_path: Path) -> None:
    queries, pins, store, out = recorded(tmp_path)
    root = tmp_path / "repo"
    (root / "eval" / "benchmark").mkdir(parents=True)
    (root / "eval" / "benchmark" / "manifest.json").write_text(json.dumps({"digest": "cd" * 32}), encoding="utf-8")
    argv = ["--store", str(store), "--queries", str(queries), "--pins", str(pins), "--out-dir", str(out / "r")]
    assert main([*argv, "--root", str(root)]) == 0
    assert json.loads((out / "r" / "benchmark-track-a.json").read_text(encoding="utf-8"))["inputs"] == "cd" * 32
    assert main([*argv, "--root", str(tmp_path / "elsewhere")]) == 0
    assert json.loads((out / "r" / "benchmark-track-a.json").read_text(encoding="utf-8"))["inputs"] is None


def test_the_method_states_the_form_rule_the_row_order_and_the_latency_caveat() -> None:
    data = build(ARMS, {"how-to": 3, "identifier": 1}, GENERATED, skipped=[])
    method = " ".join(data["method"])
    assert "answered the most queries" in method and "Recall@20, then nDCG@10, then MRR" in method
    assert "ours first, then the public tools alphabetically" in method
    assert "not a like-for-like" in method
    text = render_markdown(data)
    assert "## Method" in text and text.index("## Method") < text.index("## Notes")


def test_the_method_says_whose_grades_the_labels_are_and_that_this_round_has_one_judge() -> None:
    # What happened (`bakeoff/judge.py quick`): the bake-off's labels are Sonnet's grades, Haiku's where only
    # Haiku graded a pair, with no Opus round, so they are not the three-model median the bake-off planned. This
    # round's new pairs are graded by Sonnet alone, on the first 10 files of every tool's answer.
    method = " ".join(build(ARMS, {"how-to": 3, "identifier": 1}, GENERATED, skipped=[])["method"])
    assert "one judge, Sonnet" in method
    assert f"first {POOL_DEPTH} files" in method
    assert "Sonnet's grade where both" in method and "Haiku's where only Haiku" in method
    assert "no Opus round" in method
    assert "not the three-model median" in method
    assert "which the bake-off's own rounds used" not in method and "the judges graded" not in method


def test_the_notes_say_ranks_beyond_the_judged_depth_are_not_judged_even_when_the_top_ten_is() -> None:
    arms = {OURS: {"query": tool_report(OURS, 0.9, unjudged=0.0)}}
    notes = " ".join(build(arms, {"how-to": 3}, GENERATED, skipped=[])["notes"])
    assert f"ranked {POOL_DEPTH + 1} to 20" in notes and "Recall@20" in notes and "either way" in notes
    assert "lower bound" not in notes


REPO_B = "github.com/burntsushi/walkdir"
WALK = f"{REPO_B}/src/walk.rs"


def recorded_with_track_b(tmp_path: Path) -> tuple[Path, Path, Path, Path]:
    """`recorded`, plus one cross-repo query with our answer and searchcode's keyword answer (one part per repo, as
    `MergedTool` records it); nothing else is recorded for track B."""
    queries, pins, store_dir, out = recorded(tmp_path)
    queries.write_text(
        queries.read_text(encoding="utf-8")
        + '\n[[queries]]\nid = "cross"\nquery = "sign and walk"\nstratum = "cross-repo"\n'
        + f'relevant = ["{SIGNER}", "{WALK}"]\n',
        encoding="utf-8",
    )
    pins.write_text(
        pins.read_text(encoding="utf-8")
        + f'\n[[repos]]\nurl = "https://{REPO_B}"\ndefault_branch = "master"\ncommit = "{"b" * 40}"\n',
        encoding="utf-8",
    )
    hits = [{"repo": REPO, "path": "src/itsdangerous/signer.py"}, {"repo": REPO_B, "path": "src/walk.rs"}]
    raw = {"is_error": False, "text": ["hits"], "structured": {"hits": hits}, "latency_ms": 9.0}
    cross = SeedQuery("cross", "sign and walk", (SIGNER, WALK))
    store = Store(store_dir)
    store.put(ours_request(cross), raw, now=NOW)

    def searchcode_part(repo: str, path: str) -> dict[str, object]:
        body = json.dumps({"repository": f"https://{repo}", "commit_sha": "a" * 40, "results": [{"file": path}]})
        return {"is_error": False, "text": [body], "repository": f"https://{repo}", "latency_ms": 7.0}

    parts = {"parts": [searchcode_part(REPO, "src/itsdangerous/signer.py"), searchcode_part(REPO_B, "src/walk.rs")]}
    [request] = merged_requests_for(SEARCHCODE, track_b([cross]), "keywords", pins_from(pins))
    store.put(request, {**parts, "latency_ms": 14.0}, now=NOW)
    return queries, pins, store_dir, out


def test_a_track_b_report_names_its_track_and_how_each_tool_was_asked() -> None:
    data = build(ARMS, {"cross-repo": 4}, GENERATED, skipped=[], track="B")
    [track] = data["tracks"]
    assert (track["id"], track["queries"], track["strata"]) == ("B", 4, {"cross-repo": 4})
    assert "Cross-repo" in track["title"]
    # From the code's own table (TRACK_B_METHOD): searchcode cannot search several repos at once.
    assert track["asked"] == {OURS: "native", "searchcode": "round-robin", "sourcegraph": "native"}
    notes = " ".join(data["notes"])
    assert "Track B has 4 queries" in notes and "a sample" in notes
    assert "searchcode: round-robin" in notes
    text = render_markdown(data)
    assert text.startswith("# Benchmark, track B")
    # Said above the tables, not only in the notes at the end.
    assert 0 < text.index("How each tool was asked: ") < text.index("| Tool | Form")


def test_track_a_does_not_carry_the_asked_field_and_points_to_track_b() -> None:
    data = build(ARMS, {"how-to": 3, "identifier": 1}, GENERATED, skipped=[])
    assert "asked" not in data["tracks"][0]
    assert "scored apart, as track B" in " ".join(data["notes"])


def test_track_b_is_collected_from_its_own_recordings(tmp_path: Path) -> None:
    queries, pins, store, _ = recorded_with_track_b(tmp_path)
    arms, skipped = collect_arms([queries], None, store, pins, track="B")
    assert set(arms) == {OURS, SEARCHCODE}
    assert arms[OURS]["query"].queries == 1 and arms[OURS]["query"].metrics == pytest.approx(metrics(1.0, 1.0, 1.0))
    # Searchcode's merged answer (one part per repo, round-robin) scores as ours does; its query form is not recorded.
    assert list(arms[SEARCHCODE]) == ["keywords"]
    assert arms[SEARCHCODE]["keywords"].metrics == pytest.approx(metrics(1.0, 1.0, 1.0))
    assert (
        "searchcode (query)" in skipped and "searchcode (keywords)" not in skipped and OURS + " (query)" not in skipped
    )
    track_a_arms, _ = collect_arms([queries], None, store, pins)
    assert track_a_arms[OURS]["query"].queries == 2  # the cross-repo query is not in track A


def test_the_command_writes_track_b_beside_track_a_when_it_is_recorded(tmp_path: Path) -> None:
    queries, pins, store, out = recorded_with_track_b(tmp_path)
    argv = ["--store", str(store), "--queries", str(queries), "--pins", str(pins), "--out-dir", str(out / "report")]
    assert main(argv) == 0
    folder = out / "report"
    track_a = json.loads((folder / "benchmark-track-a.json").read_text(encoding="utf-8"))
    track_b = json.loads((folder / "benchmark-track-b.json").read_text(encoding="utf-8"))
    assert [t["id"] for t in track_a["tracks"]] == ["A"] and [t["id"] for t in track_b["tracks"]] == ["B"]
    assert track_a["tracks"][0]["queries"] == 2 and track_b["tracks"][0]["queries"] == 1
    assert track_b["tracks"][0]["strata"] == {"cross-repo": 1}
    assert [row["tool"] for row in track_b["tracks"][0]["tools"]] == [OURS, SEARCHCODE]
    assert track_b["tracks"][0]["asked"] == {OURS: "native", SEARCHCODE: "round-robin"}
    assert "| engineering-corpus | query | 1/1 |" in (folder / "benchmark-track-b.md").read_text(encoding="utf-8")


def test_no_track_b_file_is_written_while_nothing_of_track_b_is_recorded(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    queries, pins, store, out = recorded(tmp_path)  # no cross-repo query, so no track B answer exists
    argv = ["--store", str(store), "--queries", str(queries), "--pins", str(pins), "--out-dir", str(out / "report")]
    assert main(argv) == 0
    assert (out / "report" / "benchmark-track-a.json").exists()
    assert not (out / "report" / "benchmark-track-b.json").exists()
    assert "track B: nothing recorded, not written" in capsys.readouterr().out
