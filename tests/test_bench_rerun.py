"""Rerunning the benchmark: the published rankings and the frozen labels rescore to the published numbers exactly,
and a rerun's numbers are compared with the published ones under the tolerance each tool earns. Answers are faked."""

import json
from pathlib import Path

import pytest

from engineering_corpus.bench.public import (
    GITHUB,
    SEARCHCODE,
    merged_requests_for,
    native_requests_for,
    parse_searchcode,
    searchcode_request,
)
from engineering_corpus.bench.rerun import (
    Comparison,
    compare,
    main,
    rankings_from_store,
    rescore,
    verify,
)
from engineering_corpus.bench.run import report
from engineering_corpus.bench.store import ReplayError, Store
from engineering_corpus.bench.tools import OURS, ours_request, parse_ours, scope_of
from engineering_corpus.evaluate import METRICS, SeedQuery

REPO = "github.com/pallets/itsdangerous"
URL = "https://github.com/pallets/itsdangerous"
NOW = "2026-11-12T08:00:00Z"
SIGNER = f"{REPO}/src/itsdangerous/signer.py"
TIMED = f"{REPO}/src/itsdangerous/timed.py"
URLSAFE = f"{REPO}/src/itsdangerous/url_safe.py"
QUERIES = [
    SeedQuery("sign", "verify the HMAC signature of a value", (SIGNER,), "how-to"),
    SeedQuery("age", "reject an old timestamp", (TIMED,), "how-to"),
    SeedQuery("safe", "encode a payload for a url", (URLSAFE,), "identifier"),
]
JUDGED = {"sign": {TIMED: 3}, "age": {SIGNER: 1}}


def searchcode_raw(*paths: str, error: bool = False) -> dict[str, object]:
    results = [{"file": path} for path in paths]
    return {"is_error": error, "text": [json.dumps({"results": results})], "repository": URL, "latency_ms": 5.0}


def ours_raw(*paths: str) -> dict[str, object]:
    hits = [{"repo": REPO, "path": path} for path in paths]
    return {"is_error": False, "text": ["hits"], "structured": {"hits": hits}, "latency_ms": 5.0}


def recorded(tmp_path: Path) -> Store:
    """searchcode on keywords: two answers and one error; ours on the query: all three; nothing else."""
    store = Store(tmp_path / "answers")
    store.put(searchcode_request(QUERIES[0], "keywords"), searchcode_raw("src/itsdangerous/signer.py", "x.py"), now=NOW)
    store.put(searchcode_request(QUERIES[1], "keywords"), searchcode_raw("src/itsdangerous/signer.py"), now=NOW)
    store.put(searchcode_request(QUERIES[2], "keywords"), searchcode_raw(error=True), now=NOW)
    store.put(ours_request(QUERIES[0]), ours_raw("src/itsdangerous/signer.py", "src/itsdangerous/timed.py"), now=NOW)
    store.put(ours_request(QUERIES[1]), ours_raw("src/itsdangerous/timed.py"), now=NOW)
    store.put(ours_request(QUERIES[2]), ours_raw("src/itsdangerous/url_safe.py"), now=NOW)
    return store


ARMS = ((SEARCHCODE, "keywords"), (OURS, "query"), (SEARCHCODE, "query"))


def test_the_rankings_artifact_holds_every_answered_query_whole_the_errors_apart_and_skips_the_unasked(tmp_path: Path):
    store = recorded(tmp_path)
    long = [f"src/f{i}.py" for i in range(25)]
    store.put(searchcode_request(QUERIES[0], "query"), searchcode_raw(*long), now=NOW)
    got = rankings_from_store(store, QUERIES, {}, arms=ARMS)
    assert got["schema"] == 1 and got["track"] == "A"
    arms = got["arms"]
    assert set(arms) == {"searchcode/keywords", "engineering-corpus/query", "searchcode/query"}
    assert arms["searchcode/keywords"]["rankings"] == {
        "sign": [SIGNER, f"{REPO}/x.py"],
        "age": [SIGNER],
    }
    assert arms["searchcode/keywords"]["failed"] == ["safe"]
    assert arms["engineering-corpus/query"]["failed"] == []
    assert len(arms["searchcode/query"]["rankings"]["sign"]) == 25  # nothing is cut: MRR looks past 20
    assert set(arms["searchcode/query"]["rankings"]) == {"sign"}


def test_an_arm_with_no_recorded_answer_is_left_out(tmp_path: Path):
    got = rankings_from_store(Store(tmp_path / "none"), QUERIES, {}, arms=ARMS)
    assert got["arms"] == {}


def test_rescoring_the_rankings_gives_exactly_what_the_store_gives(tmp_path: Path):
    store = recorded(tmp_path)
    arms = rankings_from_store(store, QUERIES, {}, arms=ARMS)["arms"]
    for tool, form, parse in ((SEARCHCODE, "keywords", parse_searchcode), (OURS, "query", parse_ours)):
        requests = (
            [ours_request(q) for q in QUERIES] if tool == OURS else [searchcode_request(q, form) for q in QUERIES]
        )
        from_store = report(tool, QUERIES, JUDGED, requests, store, parse, scope_of)
        from_rankings = rescore(arms[f"{tool}/{form}"], QUERIES, JUDGED)
        assert from_rankings == from_store.metrics
        assert set(from_rankings) == set(METRICS)


def row(tool: str, form: str, metrics: dict[str, float] | None, answered: int, errors: int = 0) -> dict[str, object]:
    return {
        "tool": tool,
        "form": form,
        "queries": answered + errors,
        "answered": answered,
        "errors": errors,
        "metrics": metrics,
    }


def published(tmp_path: Path) -> tuple[dict[str, object], dict[str, object]]:
    store = recorded(tmp_path)
    arms = rankings_from_store(store, QUERIES, {}, arms=ARMS)
    rows = [
        row(
            tool,
            form,
            rescore(arms["arms"][f"{tool}/{form}"], QUERIES, JUDGED),
            len(arms["arms"][f"{tool}/{form}"]["rankings"]),
            len(arms["arms"][f"{tool}/{form}"]["failed"]),
        )
        for tool, form in ((OURS, "query"), (SEARCHCODE, "keywords"))
    ]
    return {"tracks": [{"id": "A", "tools": rows}]}, arms


def test_a_report_that_rescores_to_its_own_numbers_verifies_and_a_changed_number_is_named(tmp_path: Path):
    report_json, arms = published(tmp_path)
    assert verify(report_json, arms, QUERIES, JUDGED) == []
    tools = report_json["tracks"][0]["tools"]  # type: ignore[index]
    tools[0]["metrics"] = {**tools[0]["metrics"], "ndcg@10": tools[0]["metrics"]["ndcg@10"] + 0.01}
    problems = verify(report_json, arms, QUERIES, JUDGED)
    assert any("engineering-corpus" in p and "ndcg@10" in p for p in problems)


def test_a_report_row_with_no_rankings_or_other_counts_is_named(tmp_path: Path):
    report_json, arms = published(tmp_path)
    del arms["arms"]["searchcode/keywords"]
    assert any("searchcode/keywords" in p and "no rankings" in p for p in verify(report_json, arms, QUERIES, JUDGED))
    report_json, arms = published(tmp_path)
    report_json["tracks"][0]["tools"][1]["answered"] = 3  # type: ignore[index]
    assert any("answered" in p for p in verify(report_json, arms, QUERIES, JUDGED))


def comparison_pair(delta: float = 0.0) -> tuple[dict[str, object], dict[str, object]]:
    base = {"recall@20": 0.9, "ndcg@10": 0.8, "mrr": 0.85}
    moved = {name: value + delta for name, value in base.items()}
    one = {"tracks": [{"id": "A", "tools": [row(OURS, "query", base, 124), row(SEARCHCODE, "keywords", base, 124)]}]}
    two = {"tracks": [{"id": "A", "tools": [row(OURS, "query", moved, 124), row(SEARCHCODE, "keywords", moved, 124)]}]}
    return one, two


def test_ours_may_move_by_one_query_and_a_public_tool_gets_no_band_until_it_is_measured():
    one, two = comparison_pair(0.0)
    result = compare(one, two)
    assert isinstance(result, Comparison)
    assert result.ok
    by = {(f.tool, f.metric): f for f in result.findings}
    assert by[(OURS, "ndcg@10")].verdict == "match"
    assert by[(SEARCHCODE, "ndcg@10")].verdict == "match"  # no change at all
    small = compare(*comparison_pair(0.5 / 124))
    assert {f.verdict for f in small.findings if f.tool == OURS} == {"match"}
    assert {f.verdict for f in small.findings if f.tool == SEARCHCODE} == {"no band"}
    assert small.ok  # a public tool's movement is reported, not failed
    big = compare(*comparison_pair(2 / 124))
    assert {f.verdict for f in big.findings if f.tool == OURS} == {"outside"}
    assert not big.ok


def test_two_reports_made_from_different_frozen_inputs_are_not_comparable():
    one, two = comparison_pair(0.0)
    one["inputs"], two["inputs"] = "a" * 64, "b" * 64
    result = compare(one, two)
    assert result.inputs == "different"
    assert not result.ok
    two["inputs"] = "a" * 64
    assert compare(one, two).inputs == "same"
    del two["inputs"]
    assert compare(one, two).inputs == "unknown"
    assert compare(one, two).ok


def test_a_tool_or_track_in_only_one_report_is_named_not_skipped():
    one, two = comparison_pair(0.0)
    two["tracks"][0]["tools"].pop()  # type: ignore[index]
    result = compare(one, two)
    assert any(f.tool == SEARCHCODE and f.verdict == "missing" for f in result.findings)
    assert not result.ok


def test_the_commands_verify_and_compare(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    one, two = comparison_pair(2 / 124)
    a, b = tmp_path / "a.json", tmp_path / "b.json"
    a.write_text(json.dumps(one), encoding="utf-8")
    b.write_text(json.dumps(two), encoding="utf-8")
    assert main(["compare", str(a), str(a)]) == 0
    assert main(["compare", str(a), str(b)]) == 1
    out = capsys.readouterr().out
    assert "engineering-corpus" in out and "outside" in out
    report_json, arms = published(tmp_path)
    rankings = tmp_path / "rankings.json"
    rankings.write_text(json.dumps(arms), encoding="utf-8")
    labels = tmp_path / "labels.json"
    labels.write_text(json.dumps(JUDGED), encoding="utf-8")
    rep = tmp_path / "report.json"
    rep.write_text(json.dumps(report_json), encoding="utf-8")
    queries = tmp_path / "q.toml"
    queries.write_text(
        "\n".join(
            f'[[queries]]\nid = "{q.id}"\nquery = "{q.query}"\nrelevant = {json.dumps(list(q.relevant))}\n'
            f'stratum = "{q.stratum}"\n'
            for q in QUERIES
        ),
        encoding="utf-8",
    )
    argv = [
        "verify",
        "--report",
        str(rep),
        "--rankings",
        str(rankings),
        "--labels",
        str(labels),
        "--queries",
        str(queries),
    ]
    assert main(argv) == 0
    assert "matches" in capsys.readouterr().out
    report_json["tracks"][0]["tools"][0]["metrics"]["mrr"] = 0.5
    rep.write_text(json.dumps(report_json), encoding="utf-8")
    assert main(argv) == 1
    assert "mrr" in capsys.readouterr().err


def test_a_damaged_answer_stops_the_rankings_and_so_does_a_response_that_is_not_an_object(tmp_path: Path):
    store = Store(tmp_path / "answers")
    request = searchcode_request(QUERIES[0], "keywords")
    key = store.put(request, searchcode_raw("src/itsdangerous/signer.py"), now=NOW)
    (store.root / str(request["tool"]) / f"{key}.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(ReplayError) as damaged:
        rankings_from_store(store, QUERIES, {}, arms=ARMS)
    assert damaged.value.kind == "corrupt"
    store.put(request, ["not", "an", "object"], now=NOW)  # a whole, signed answer of the wrong shape
    with pytest.raises(ReplayError) as odd:
        rankings_from_store(store, QUERIES, {}, arms=ARMS)
    assert odd.value.kind == "corrupt"


def test_an_arm_where_every_answer_failed_has_no_metrics_and_a_report_row_must_say_so(tmp_path: Path):
    store = Store(tmp_path / "answers")
    for query in QUERIES:
        store.put(searchcode_request(query, "keywords"), searchcode_raw(error=True), now=NOW)
    arm = rankings_from_store(store, QUERIES, {}, arms=((SEARCHCODE, "keywords"),))["arms"]["searchcode/keywords"]
    assert arm == {"rankings": {}, "failed": ["age", "safe", "sign"]}
    assert rescore(arm, QUERIES, JUDGED) is None
    arms = {"arms": {"searchcode/keywords": arm}}
    none = {"tracks": [{"id": "A", "tools": [row(SEARCHCODE, "keywords", None, 0, 3)]}]}
    assert verify(none, arms, QUERIES, JUDGED) == []
    claimed = {name: 0.5 for name in METRICS}
    wrong = {"tracks": [{"id": "A", "tools": [row(SEARCHCODE, "keywords", claimed, 0, 3)]}]}
    assert any("metrics" in problem for problem in verify(wrong, arms, QUERIES, JUDGED))


def test_verify_reads_track_a_only(tmp_path: Path):
    report_json, arms = published(tmp_path)
    report_json["tracks"].append(  # type: ignore[attr-defined]
        {"id": "B", "tools": [row(SEARCHCODE, "keywords", {name: 0.1 for name in METRICS}, 9)]}
    )
    assert verify(report_json, arms, QUERIES, JUDGED) == []


@pytest.mark.parametrize("action", ["rankings", "verify"])
def test_an_action_without_its_files_is_a_usage_error(action: str):
    with pytest.raises(SystemExit) as stopped:
        main([action])
    assert stopped.value.code == 2


REPO_B = "github.com/burntsushi/walkdir"
WALK = f"{REPO_B}/src/walk.rs"
CROSS = SeedQuery("cross", "sign and walk", (SIGNER, WALK), "cross-repo")
BOTH = [SIGNER, WALK]


def recorded_track_b(tmp_path: Path) -> Store:
    """One cross-repo query, answered by ours (native), GitHub (native) and searchcode (a part per repo, merged)."""
    store = Store(tmp_path / "answers-b")
    ours_hits = [{"repo": REPO, "path": "src/itsdangerous/signer.py"}, {"repo": REPO_B, "path": "src/walk.rs"}]
    store.put(
        ours_request(CROSS),
        {"is_error": False, "text": ["hits"], "structured": {"hits": ours_hits}, "latency_ms": 5.0},
        now=NOW,
    )
    items = [
        {"repository": "pallets/itsdangerous", "path": "src/itsdangerous/signer.py"},
        {"repository": "burntsushi/walkdir", "path": "src/walk.rs"},
    ]
    github = {"is_error": False, "text": [json.dumps({"items": items})], "latency_ms": 5.0}
    [native] = native_requests_for(GITHUB, [CROSS], "keywords", {})
    store.put(native, github, now=NOW)

    def part(repo: str, path: str) -> dict[str, object]:
        body = json.dumps({"results": [{"file": path}]})
        return {"is_error": False, "text": [body], "repository": f"https://{repo}", "latency_ms": 3.0}

    parts = [part(REPO, "src/itsdangerous/signer.py"), part(REPO_B, "src/walk.rs")]
    [merged] = merged_requests_for(SEARCHCODE, [CROSS], "keywords", {})
    store.put(merged, {"parts": parts, "latency_ms": 6.0}, now=NOW)
    return store


ARMS_B = ((OURS, "query"), (GITHUB, "keywords"), (SEARCHCODE, "keywords"), (SEARCHCODE, "query"))


def test_track_b_rankings_come_from_the_requests_each_tool_was_asked_on_track_b(tmp_path: Path):
    got = rankings_from_store(recorded_track_b(tmp_path), [CROSS], {}, arms=ARMS_B, track="B")
    assert got["track"] == "B"
    # Ours and GitHub were asked once across the repos, searchcode once per repo and merged by rank; the unrecorded
    # form is left out.
    assert set(got["arms"]) == {"engineering-corpus/query", "github/keywords", "searchcode/keywords"}
    for arm in got["arms"].values():
        assert arm == {"rankings": {"cross": BOTH}, "failed": []}


def test_a_track_a_recording_is_not_read_as_track_b(tmp_path: Path):
    """Track B asks a public tool differently (a `repo:` list, or a part per repo), so its requests have other keys."""
    public = [arm for arm in ARMS if arm[0] != OURS]
    store = recorded(tmp_path)
    assert rankings_from_store(store, QUERIES, {}, arms=public)["arms"] != {}  # control: recorded for track A
    assert rankings_from_store(store, QUERIES, {}, arms=public, track="B")["arms"] == {}


def test_a_track_b_report_verifies_against_the_rankings_and_a_track_a_report_does_not(tmp_path: Path):
    arms = rankings_from_store(recorded_track_b(tmp_path), [CROSS], {}, arms=ARMS_B, track="B")
    rows = [
        row(tool, form, rescore(arm, [CROSS], {}), 1)
        for (tool, form), arm in zip(ARMS_B, arms["arms"].values(), strict=False)
    ]
    assert verify({"tracks": [{"id": "B", "tools": rows}]}, arms, [CROSS], {}) == []
    problems = verify({"tracks": [{"id": "A", "tools": rows}]}, arms, [CROSS], {})
    assert any("track B" in p for p in problems)


@pytest.mark.parametrize("track", ["A", "B"])
def test_a_rankings_artifact_names_its_track_and_verify_reads_that_track_only(tmp_path: Path, track: str):
    """`verify` follows the artifact's track, so a track B artifact is not checked against track A's rows."""
    report_json, arms = published(tmp_path)
    arms = {**arms, "track": track}
    problems = verify(report_json, arms, QUERIES, JUDGED)
    assert (problems == []) == (track == "A")


def test_the_commands_write_and_verify_a_track_b_artifact(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    store = recorded_track_b(tmp_path)
    queries = tmp_path / "q.toml"
    queries.write_text(
        f'[[queries]]\nid = "cross"\nquery = "sign and walk"\nstratum = "cross-repo"\n'
        f"relevant = {json.dumps(list(CROSS.relevant))}\n",
        encoding="utf-8",
    )
    pins = tmp_path / "pins.toml"
    pins.write_text(
        f'[[repos]]\nurl = "https://{REPO}"\ndefault_branch = "main"\ncommit = "{"a" * 40}"\n'
        f'[[repos]]\nurl = "https://{REPO_B}"\ndefault_branch = "master"\ncommit = "{"b" * 40}"\n',
        encoding="utf-8",
    )
    out = tmp_path / "rankings-b.json"
    argv = ["--queries", str(queries), "--pins", str(pins), "--store", str(store.root), "--out", str(out)]
    assert main(["rankings", "--track", "B", *argv]) == 0
    assert "track B queries" in capsys.readouterr().out
    artifact = json.loads(out.read_text(encoding="utf-8"))
    assert artifact["track"] == "B" and "engineering-corpus/query" in artifact["arms"]
    report_json = {
        "tracks": [
            {
                "id": "B",
                "tools": [row(OURS, "query", rescore(artifact["arms"]["engineering-corpus/query"], [CROSS], {}), 1)],
            }
        ]
    }
    rep, labels = tmp_path / "report-b.json", tmp_path / "labels.json"
    rep.write_text(json.dumps(report_json), encoding="utf-8")
    labels.write_text("{}", encoding="utf-8")
    verify_argv = [
        "verify",
        "--report",
        str(rep),
        "--rankings",
        str(out),
        "--labels",
        str(labels),
        "--queries",
        str(queries),
    ]
    assert main(verify_argv) == 0
    assert "matches" in capsys.readouterr().out


def test_verify_refuses_a_rankings_artifact_of_an_unknown_track(tmp_path: Path, capsys: pytest.CaptureFixture[str]):
    rankings, report_path, labels = tmp_path / "r.json", tmp_path / "rep.json", tmp_path / "l.json"
    rankings.write_text(json.dumps({"schema": 1, "track": "C", "arms": {}}), encoding="utf-8")
    report_path.write_text(json.dumps({"tracks": []}), encoding="utf-8")
    labels.write_text("{}", encoding="utf-8")
    argv = ["verify", "--report", str(report_path), "--rankings", str(rankings), "--labels", str(labels)]
    assert main(argv) == 1
    assert "unknown track 'C'" in capsys.readouterr().err
