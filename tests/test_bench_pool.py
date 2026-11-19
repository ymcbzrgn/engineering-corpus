"""Pooling for the judge: each tool's top files go to the bake-off judge as a run report, each file
with the export chunk that best shows it, chosen the same way for every tool."""

import json
from pathlib import Path

import pytest

from engineering_corpus.bench import pool
from engineering_corpus.bench.pool import POOL_DEPTH, PoolSummary, export_pool, judge_run, main
from engineering_corpus.bench.public import (
    GITHUB,
    SEARCHCODE,
    merged_requests_for,
    native_requests_for,
    pins_from,
    searchcode_request,
)
from engineering_corpus.bench.run import merged_queries
from engineering_corpus.bench.store import Store
from engineering_corpus.bench.tools import OURS, ours_request, track_a
from engineering_corpus.evaluate import SeedQuery

REPO = "github.com/pallets/itsdangerous"
SIGNER = f"{REPO}/src/itsdangerous/signer.py"
TIMED = f"{REPO}/src/itsdangerous/timed.py"


def chunk(path: str, start: int, text: str) -> dict[str, object]:
    return {"repo": REPO, "path": path, "start_line": start, "end_line": start + 9, "text": text}


CHUNKS = [
    chunk("src/itsdangerous/signer.py", 1, "import hashlib\nimport hmac\n"),
    chunk(
        "src/itsdangerous/signer.py", 11, "def verify_signature(self, value, sig):\n    return hmac.compare_digest(...)"
    ),
    chunk("src/itsdangerous/timed.py", 1, "class TimestampSigner(Signer):\n    pass\n"),
]
QUERIES = {"sign": "verify the HMAC signature of a value", "age": "reject an old timestamp"}


def test_a_run_report_in_the_judges_format_with_the_best_chunk_per_file() -> None:
    report, missing = judge_run("sourcegraph", {"sign": [SIGNER, TIMED], "age": [TIMED]}, QUERIES, CHUNKS)
    assert report == {
        "arm": "bench:sourcegraph",
        "export": "export",
        # signer.py's second chunk holds verify, signature (split from verify_signature), value and hmac; the first
        # only hmac.
        "top_files": {"sign": [[SIGNER, 1], [TIMED, 2]], "age": [[TIMED, 2]]},
    }
    assert missing == []


def test_files_the_export_lacks_are_named_not_dropped_silently() -> None:
    report, missing = judge_run("github", {"sign": [f"{REPO}/package-lock.json", SIGNER]}, QUERIES, CHUNKS)
    assert report["top_files"] == {"sign": [[SIGNER, 1]]}
    assert missing == [("sign", f"{REPO}/package-lock.json")]


def test_only_the_top_k_files_once_each_are_pooled() -> None:
    files = [SIGNER, SIGNER, TIMED]
    report, _ = judge_run("searchcode", {"sign": files}, QUERIES, CHUNKS, k=1)
    assert report["top_files"] == {"sign": [[SIGNER, 1]]}


SEED = [
    SeedQuery("sign", "verify the HMAC signature of a value", (SIGNER,)),
    SeedQuery("age", "reject an old timestamp", (TIMED,)),
]
NOW = "2026-11-11T20:00:00Z"
URL = "https://github.com/pallets/itsdangerous"


def searchcode_raw(*paths: str, error: bool = False) -> dict[str, object]:
    results = [{"file": path} for path in paths]
    return {"is_error": error, "text": [json.dumps({"results": results})], "repository": URL, "latency_ms": 5.0}


def ours_raw(*paths: str) -> dict[str, object]:
    hits = [{"repo": REPO, "path": path} for path in paths]
    return {"is_error": False, "text": ["hits"], "structured": {"hits": hits}, "latency_ms": 5.0}


def recorded(tmp_path: Path) -> Store:
    """searchcode on keywords: one answer, one error; ours on the query: both; nothing for searchcode's query form."""
    store = Store(tmp_path / "answers")
    store.put(searchcode_request(SEED[0], "keywords"), searchcode_raw("src/itsdangerous/signer.py"), now=NOW)
    store.put(searchcode_request(SEED[1], "keywords"), searchcode_raw(error=True), now=NOW)
    store.put(ours_request(SEED[0]), ours_raw("src/itsdangerous/timed.py", "src/itsdangerous/signer.py"), now=NOW)
    store.put(ours_request(SEED[1]), ours_raw("src/itsdangerous/timed.py"), now=NOW)
    return store


ARMS = [(SEARCHCODE, "keywords"), (SEARCHCODE, "query"), (OURS, "query"), (GITHUB, "query")]


def test_each_arm_with_answers_becomes_a_run_report_the_judge_reads(tmp_path: Path) -> None:
    out = tmp_path / "runs"
    summaries = export_pool(recorded(tmp_path), SEED, {}, CHUNKS, out, arms=ARMS)
    assert sorted(path.name for path in out.glob("*.json")) == [
        "bench-engineering-corpus-query.json",
        "bench-searchcode-keywords.json",
    ]
    ours = json.loads((out / "bench-engineering-corpus-query.json").read_text(encoding="utf-8"))
    # The same shape judge.py's pool reads: top_files per query, each file with its export chunk's index.
    assert ours == {
        "arm": "bench:engineering-corpus-query",
        "export": "export",
        "top_files": {"sign": [[TIMED, 2], [SIGNER, 1]], "age": [[TIMED, 2]]},
    }
    assert [s.arm for s in summaries] == [
        "searchcode (keywords)",
        "searchcode (query)",
        "engineering-corpus (query)",
        "github (query)",
    ]


def test_an_error_is_left_out_and_named_and_an_arm_nobody_asked_writes_nothing(tmp_path: Path) -> None:
    out = tmp_path / "runs"
    by_arm = {s.arm: s for s in export_pool(recorded(tmp_path), SEED, {}, CHUNKS, out, arms=ARMS)}
    keywords = json.loads((out / "bench-searchcode-keywords.json").read_text(encoding="utf-8"))
    # "age" ended in an error: it is not pooled (not zero hits), and the summary names it.
    assert keywords["top_files"] == {"sign": [[SIGNER, 1]]}
    assert by_arm["searchcode (keywords)"] == PoolSummary("searchcode (keywords)", 1, ("age",), 0, 1, ())
    # Nothing was asked of searchcode's query form or of GitHub: no report, and every query is counted unasked.
    assert by_arm["searchcode (query)"] == PoolSummary("searchcode (query)", 0, (), 2, 0, ())
    assert by_arm["github (query)"].unasked == 2
    assert not (out / "bench-github-query.json").exists()


def test_the_pool_depth_and_the_files_the_export_lacks_are_reported(tmp_path: Path) -> None:
    store = Store(tmp_path / "answers")
    store.put(
        ours_request(SEED[0]),
        ours_raw("package-lock.json", "src/itsdangerous/timed.py", "src/itsdangerous/signer.py"),
        now=NOW,
    )
    summary = export_pool(store, SEED[:1], {}, CHUNKS, tmp_path / "runs", arms=[(OURS, "query")], k=2)[0]
    # Depth 2 takes package-lock.json and timed.py; the export has no chunk for the lock file.
    assert (summary.files, summary.missing) == (1, (("sign", f"{REPO}/package-lock.json"),))


def test_the_command_writes_the_reports_and_prints_a_line_per_arm(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = recorded(tmp_path)
    gate = tmp_path / "gate.toml"
    gate.write_text(
        "".join(f'[[queries]]\nid = "{q.id}"\nquery = "{q.query}"\nrelevant = ["{q.relevant[0]}"]\n' for q in SEED),
        encoding="utf-8",
    )
    pins = tmp_path / "corpus.toml"
    commit = "a" * 40
    pins.write_text(f'[[repos]]\nurl = "{URL}"\ndefault_branch = "main"\ncommit = "{commit}"\n', encoding="utf-8")
    chunks = tmp_path / "chunks.jsonl"
    chunks.write_text("".join(json.dumps(c) + "\n" for c in CHUNKS), encoding="utf-8")
    out = tmp_path / "runs"
    argv = ["--store", str(store.root), "--queries", str(gate), "--pins", str(pins), "--chunks", str(chunks)]
    assert main([*argv, "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert "searchcode (keywords): 1 queries pooled, 1 errors, 0 unasked, 1 files, 0 without a chunk" in printed
    assert (out / "bench-engineering-corpus-query.json").exists()


def test_the_command_pools_only_the_arms_it_is_given_including_our_own_lists(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = Store(tmp_path / "answers")
    store.put(ours_request(SEED[0]), ours_raw("src/itsdangerous/signer.py"), now=NOW)
    store.put(ours_request(SEED[0], "semantic"), ours_raw("src/itsdangerous/timed.py"), now=NOW)
    store.put(ours_request(SEED[0], "keyword"), ours_raw("src/itsdangerous/signer.py"), now=NOW)
    gate = tmp_path / "gate.toml"
    gate.write_text(f'[[queries]]\nid = "sign"\nquery = "{SEED[0].query}"\nrelevant = ["{SIGNER}"]\n', encoding="utf-8")
    pins = tmp_path / "corpus.toml"
    pins.write_text(f'[[repos]]\nurl = "{URL}"\ndefault_branch = "main"\ncommit = "{"a" * 40}"\n', encoding="utf-8")
    chunks = tmp_path / "chunks.jsonl"
    chunks.write_text("".join(json.dumps(c) + "\n" for c in CHUNKS), encoding="utf-8")
    argv = ["--store", str(store.root), "--queries", str(gate), "--pins", str(pins), "--chunks", str(chunks)]
    out = tmp_path / "runs"
    arms = [
        "--arm",
        "engineering-corpus:query",
        "--arm",
        "engineering-corpus:semantic",
        "--arm",
        "engineering-corpus:keyword",
    ]
    assert main([*argv, *arms, "--out", str(out)]) == 0
    printed = capsys.readouterr().out
    assert printed.count("queries pooled") == 3 and "searchcode" not in printed
    assert sorted(path.name for path in out.iterdir()) == [
        "bench-engineering-corpus-keyword.json",
        "bench-engineering-corpus-query.json",
        "bench-engineering-corpus-semantic.json",
    ]
    assert main([*argv, "--arm", "engineering-corpus:nonsense", "--out", str(out)]) == 2
    assert "no such arm" in capsys.readouterr().err


def test_a_damaged_store_entry_stops_the_command_with_a_message_instead_of_a_gap(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    store = recorded(tmp_path)
    for entry in (store.root / "searchcode").glob("*.json"):
        entry.write_text("{broken", encoding="utf-8")
    gate = tmp_path / "gate.toml"
    entry = f'[[queries]]\nid = "sign"\nquery = "{SEED[0].query}"\nrelevant = ["{SIGNER}"]\n'
    gate.write_text(entry, encoding="utf-8")
    pins = tmp_path / "corpus.toml"
    pins.write_text(f'[[repos]]\nurl = "{URL}"\ndefault_branch = "main"\ncommit = "{"a" * 40}"\n', encoding="utf-8")
    chunks = tmp_path / "chunks.jsonl"
    chunks.write_text("", encoding="utf-8")
    argv = ["--store", str(store.root), "--queries", str(gate), "--pins", str(pins), "--chunks", str(chunks)]
    assert main([*argv, "--out", str(tmp_path / "runs")]) == 1
    assert "corrupt answer" in capsys.readouterr().err


def test_the_pool_takes_each_tools_first_ten_files_and_leaves_ranks_eleven_to_twenty_unjudged(tmp_path: Path) -> None:
    # The benchmark's judge round grades the first ten files of every tool, as the bake-off's own rounds did.
    assert POOL_DEPTH == 10
    paths = [f"src/itsdangerous/mod{i}.py" for i in range(12)]
    chunks = [chunk(path, 1, "verify the signature") for path in paths]
    files = [f"{REPO}/{path}" for path in paths]
    report, missing = judge_run("sourcegraph", {"sign": files}, QUERIES, chunks)
    assert [row[0] for row in report["top_files"]["sign"]] == files[:POOL_DEPTH] and not missing  # type: ignore[index]
    store = Store(tmp_path / "answers")
    store.put(ours_request(SEED[0]), ours_raw(*paths), now=NOW)
    summary = export_pool(store, SEED[:1], {}, chunks, tmp_path / "runs", arms=[(OURS, "query")])[0]
    assert summary.files == POOL_DEPTH


def test_our_semantic_and_keyword_lists_are_pooled_as_arms_of_their_own_beside_the_hybrid(tmp_path: Path) -> None:
    store = Store(tmp_path / "answers")
    store.put(ours_request(SEED[0]), ours_raw("src/itsdangerous/signer.py", "src/itsdangerous/timed.py"), now=NOW)
    store.put(ours_request(SEED[0], "semantic"), ours_raw("src/itsdangerous/timed.py"), now=NOW)
    store.put(ours_request(SEED[0], "keyword"), ours_raw("src/itsdangerous/signer.py"), now=NOW)
    arms = [(OURS, "query"), (OURS, "semantic"), (OURS, "keyword")]
    summaries = export_pool(store, SEED[:1], {}, CHUNKS, tmp_path / "runs", arms=arms)
    assert [(s.arm, s.pooled, s.files) for s in summaries] == [
        ("engineering-corpus (query)", 1, 2),
        ("engineering-corpus (semantic)", 1, 1),
        ("engineering-corpus (keyword)", 1, 1),
    ]
    written = sorted(path.name for path in (tmp_path / "runs").iterdir())
    assert written == [
        "bench-engineering-corpus-keyword.json",
        "bench-engineering-corpus-query.json",
        "bench-engineering-corpus-semantic.json",
    ]
    semantic = json.loads((tmp_path / "runs" / "bench-engineering-corpus-semantic.json").read_text(encoding="utf-8"))
    assert [row[0] for row in semantic["top_files"]["sign"]] == [f"{REPO}/src/itsdangerous/timed.py"]


def test_the_text_names_the_single_judge_and_not_the_three_judges_of_the_bake_off() -> None:
    assert pool.__doc__ is not None
    text = " ".join(pool.__doc__.split())
    assert "Sonnet alone" in text and "the same three judges" not in text


ROOT = Path(__file__).resolve().parents[1]


def test_the_pool_takes_the_held_out_set_with_the_compare_pins_and_ours_slots_in_when_recorded(tmp_path: Path) -> None:
    # The 58 held-out queries are track A, their repositories are the compare corpus's, so Sourcegraph's request
    # needs `eval/compare.toml`'s pins; the bake-off pins hold none of those repositories.
    queries = track_a(merged_queries([ROOT / "eval" / "heldout_queries.toml"]))
    assert len(queries) == 58
    pins = pins_from(ROOT / "eval" / "compare.toml")
    summaries = export_pool(Store(tmp_path / "store"), queries, pins, CHUNKS, tmp_path / "out")
    assert {s.arm: s.unasked for s in summaries} == {
        "sourcegraph (keywords)": 58,
        "sourcegraph (query)": 58,
        "searchcode (keywords)": 58,
        "searchcode (query)": 58,
        "github (keywords)": 58,
        "github (query)": 58,
        "engineering-corpus (query)": 58,
    }
    assert not (tmp_path / "out").exists(), "an arm nobody asked writes nothing"
    with pytest.raises(ValueError, match="no pinned commit"):
        export_pool(
            Store(tmp_path / "store"), queries, pins_from(ROOT / "bakeoff" / "corpus.toml"), CHUNKS, tmp_path / "out"
        )


# Track B: a query whose relevant files live in two repos. GitHub is asked once across both repos,
# searchcode once per repo with the lists merged round-robin, ours once with both repos; each is pooled as it was read.
REPO_B = "github.com/pallets/flask"
FLASK = f"{REPO_B}/src/flask/app.py"
CROSS = SeedQuery("cross", "sign a value and send it in a response", (SIGNER, FLASK))
CHUNKS_B = [
    *CHUNKS,
    {"repo": REPO_B, "path": "src/flask/app.py", "start_line": 1, "end_line": 9, "text": "response sign"},
]


def github_raw(*repo_paths: tuple[str, str]) -> dict[str, object]:
    items = [{"repository": repo, "path": path} for repo, path in repo_paths]
    return {"is_error": False, "text": [json.dumps({"items": items})], "latency_ms": 5.0}


def searchcode_part(repo_url: str, *paths: str) -> dict[str, object]:
    results = [{"file": path} for path in paths]
    return {"is_error": False, "text": [json.dumps({"results": results})], "repository": repo_url, "latency_ms": 5.0}


def recorded_track_b(tmp_path: Path) -> Store:
    store = Store(tmp_path / "answers")
    store.put(
        native_requests_for(GITHUB, [CROSS], "keywords", {})[0],
        github_raw(("pallets/flask", "src/flask/app.py"), ("pallets/itsdangerous", "src/itsdangerous/signer.py")),
        now=NOW,
    )
    parts = [
        searchcode_part(URL, "src/itsdangerous/signer.py", "src/itsdangerous/timed.py"),
        searchcode_part("https://github.com/pallets/flask", "src/flask/app.py"),
    ]
    store.put(merged_requests_for(SEARCHCODE, [CROSS], "keywords", {})[0], {"parts": parts}, now=NOW)
    hits = [{"repo": REPO_B, "path": "src/flask/app.py"}, {"repo": REPO, "path": "src/itsdangerous/signer.py"}]
    store.put(
        ours_request(CROSS),
        {"is_error": False, "text": ["hits"], "structured": {"hits": hits}, "latency_ms": 5.0},
        now=NOW,
    )
    return store


TRACK_B_ARMS = [(GITHUB, "keywords"), (SEARCHCODE, "keywords"), (SEARCHCODE, "query"), (OURS, "query")]


def test_track_b_pools_each_tools_cross_repo_ranking_as_that_tool_was_read(tmp_path: Path) -> None:
    out = tmp_path / "runs"
    summaries = export_pool(recorded_track_b(tmp_path), [CROSS], {}, CHUNKS_B, out, arms=TRACK_B_ARMS, track="B")
    assert sorted(path.name for path in out.glob("*.json")) == [
        "bench-engineering-corpus-query-b.json",
        "bench-github-keywords-b.json",
        "bench-searchcode-keywords-b.json",
    ], "track B reports carry a -b suffix, so they cannot overwrite track A's"
    read = lambda name: json.loads((out / name).read_text(encoding="utf-8"))  # noqa: E731
    assert read("bench-github-keywords-b.json") == {
        "arm": "bench:github-keywords-b",
        "export": "export",
        "top_files": {"cross": [[FLASK, 3], [SIGNER, 1]]},
    }
    # searchcode: round-robin by rank, every repo's first file, then every repo's second
    assert read("bench-searchcode-keywords-b.json")["top_files"] == {"cross": [[SIGNER, 1], [FLASK, 3], [TIMED, 2]]}
    assert [s.arm for s in summaries] == [
        "github (keywords)",
        "searchcode (keywords)",
        "searchcode (query)",
        "engineering-corpus (query)",
    ]
    assert {s.arm: s.unasked for s in summaries}["searchcode (query)"] == 1


def test_track_a_keeps_its_file_names_when_no_track_is_given(tmp_path: Path) -> None:
    out = tmp_path / "runs"
    export_pool(recorded(tmp_path), SEED, {}, CHUNKS, out, arms=ARMS)
    assert not list(out.glob("*-b.json"))


def test_the_command_pools_track_b_with_the_track_flag(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    store = recorded_track_b(tmp_path)
    gate = tmp_path / "gate.toml"
    gate.write_text(
        f'[[queries]]\nid = "cross"\nquery = "{CROSS.query}"\nrelevant = ["{SIGNER}", "{FLASK}"]\n', encoding="utf-8"
    )
    pins = tmp_path / "corpus.toml"
    pins.write_text(
        f'[[repos]]\nurl = "{URL}"\ndefault_branch = "main"\ncommit = "{"a" * 40}"\n'
        f'[[repos]]\nurl = "https://{REPO_B}"\ndefault_branch = "main"\ncommit = "{"b" * 40}"\n',
        encoding="utf-8",
    )
    chunks = tmp_path / "chunks.jsonl"
    chunks.write_text("".join(json.dumps(c) + "\n" for c in CHUNKS_B), encoding="utf-8")
    argv = ["--store", str(store.root), "--queries", str(gate), "--pins", str(pins), "--chunks", str(chunks)]
    assert main([*argv, "--track", "B", "--out", str(tmp_path / "runs")]) == 0
    printed = capsys.readouterr().out
    assert "github (keywords): 1 queries pooled, 0 errors, 0 unasked, 2 files, 0 without a chunk" in printed
    assert (tmp_path / "runs" / "bench-github-keywords-b.json").exists()


def test_a_held_out_pool_names_its_own_export_in_every_report_and_reads_its_chunks_by_default(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "runs"
    export_pool(recorded(tmp_path), SEED, {}, CHUNKS, out, arms=ARMS, export="heldout-export")
    ours = json.loads((out / "bench-engineering-corpus-query.json").read_text(encoding="utf-8"))
    assert ours["export"] == "heldout-export"
    # Without --chunks the command reads data/bakeoff/<export>/chunks.jsonl, so a report and its chunks cannot part.
    store = recorded(tmp_path / "again")
    gate = tmp_path / "gate.toml"
    gate.write_text(f'[[queries]]\nid = "sign"\nquery = "{SEED[0].query}"\nrelevant = ["{SIGNER}"]\n', encoding="utf-8")
    pins = tmp_path / "corpus.toml"
    pins.write_text(f'[[repos]]\nurl = "{URL}"\ndefault_branch = "main"\ncommit = "{"a" * 40}"\n', encoding="utf-8")
    folder = tmp_path / "data" / "bakeoff" / "heldout-export"
    folder.mkdir(parents=True)
    (folder / "chunks.jsonl").write_text("".join(json.dumps(c) + "\n" for c in CHUNKS), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    argv = ["--store", str(store.root), "--queries", str(gate), "--pins", str(pins), "--export", "heldout-export"]
    assert main([*argv, "--out", str(tmp_path / "again-runs")]) == 0
    assert "searchcode (keywords): 1 queries pooled" in capsys.readouterr().out
    report = json.loads((tmp_path / "again-runs" / "bench-engineering-corpus-query.json").read_text(encoding="utf-8"))
    assert report["export"] == "heldout-export"
