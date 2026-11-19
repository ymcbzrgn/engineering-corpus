"""The corpus_compare judge round: design problems the multi-repo corpus answers in several ways, the files
our server proposes for each (its search and its comparison), and the run reports `bakeoff/judge.py pool` turns into
pairs for the relevance judge. Nothing here loads a model: the recorded answers are faked."""

import importlib.util
import json
import tomllib
from pathlib import Path

import pytest

from engineering_corpus.bench.compare_round import (
    COMPARE,
    ERROR_CHARS,
    SEARCH,
    Problem,
    _first_words,
    compare_request,
    export_round,
    hits_of,
    main,
    problems,
    record,
    search_request,
)
from engineering_corpus.bench.explore_round import explore_request, load_recorded
from engineering_corpus.bench.store import Store
from engineering_corpus.server import build_server
from test_server import COMPARE_REPOS, FakeHitPackage, FakeRepo, _compare_hit, _no_grep

ROOT = Path(__file__).resolve().parents[1]
FILE = ROOT / "eval" / "compare_queries.toml"
NOW = "2026-11-12T09:00:00Z"
PROBLEMS = [Problem("p1", "retry with backoff", "retry", 12), Problem("p2", "stream a response", "streaming", 6)]


def hit(repo: str, path: str, start: int = 1, snippet: str | None = "code") -> dict[str, object]:
    return {"repo": repo, "path": path, "start_line": start, "end_line": start + 9, "snippet": snippet}


def search_raw(*hits: dict[str, object]) -> dict[str, object]:
    return {"is_error": False, "text": ["hits"], "structured": {"hits": list(hits)}, "latency_ms": 5.0}


def compare_raw(*groups: list[dict[str, object]]) -> dict[str, object]:
    approaches = [{"repos": [], "hits": group} for group in groups]
    return {"is_error": False, "text": ["groups"], "structured": {"approaches": approaches}, "latency_ms": 7.0}


def test_the_problem_file_holds_distinct_unlabelled_problems_with_a_stated_coverage() -> None:
    found = problems(FILE)
    assert len(found) == 19
    assert len({p.id for p in found}) == len(found) and len({p.query for p in found}) == len(found)
    assert all(p.id.startswith("cmp-") and p.topic and p.query for p in found)
    # Coverage is how many of the 12 repos hold the topic; a problem only one repo can answer cannot be compared.
    assert all(2 <= p.coverage <= 12 for p in found)
    assert all("relevant" not in entry for entry in tomllib.loads(FILE.read_text(encoding="utf-8"))["queries"])


def test_the_judge_knows_the_problems_without_a_proof_list() -> None:
    spec = importlib.util.spec_from_file_location("judge", ROOT / "bakeoff" / "judge.py")
    assert spec and spec.loader
    judge = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(judge)
    known = judge.queries()
    assert known["cmp-retry-backoff"]["relevant"] == set() and known["cmp-memory"]["query"]
    assert "gate-retry" not in known or known["gate-retry"]["relevant"]  # the bake-off's own queries are unchanged


def test_the_two_requests_name_the_tool_the_problem_and_ask_for_every_indexed_repo() -> None:
    search = search_request(PROBLEMS[0])
    assert search == {
        "tool": SEARCH,
        "query_id": "p1",
        "form": "query",
        "args": {"query": "retry with backoff", "k": 20},
    }
    compare = compare_request(PROBLEMS[0])
    assert compare == {"tool": COMPARE, "query_id": "p1", "form": "problem", "args": {"problem": "retry with backoff"}}


def test_the_hits_of_an_answer_come_from_the_search_list_or_from_every_comparison_group() -> None:
    a, b, c = hit("github.com/o/a", "x.py"), hit("github.com/o/b", "y.py"), hit("github.com/o/c", "z.py")
    assert [h["path"] for h in hits_of(SEARCH, search_raw(a, b))] == ["x.py", "y.py"]
    assert [h["path"] for h in hits_of(COMPARE, compare_raw([a, b], [c]))] == ["x.py", "y.py", "z.py"]
    assert hits_of(SEARCH, {"is_error": True, "text": ["boom"], "structured": None}) == []


def test_the_round_pools_the_first_files_of_the_search_and_every_representative_hit(tmp_path: Path) -> None:
    store = Store(tmp_path / "answers")
    files = [hit("github.com/o/a", f"f{i}.py", snippet=f"text {i}") for i in range(12)]
    store.put(search_request(PROBLEMS[0]), search_raw(*files, files[0]), now=NOW)  # a repeated file counts once
    store.put(compare_request(PROBLEMS[0]), compare_raw([files[3], hit("github.com/o/b", "g.py")]), now=NOW)
    store.put(search_request(PROBLEMS[1]), search_raw(hit("github.com/o/a", "s.py")), now=NOW)
    store.put(compare_request(PROBLEMS[1]), compare_raw(), now=NOW)
    summary = export_round(store, PROBLEMS, depth=10, runs=tmp_path / "runs", export=tmp_path / "export")
    assert (summary.problems, summary.failed, summary.unasked) == (2, (), ())
    chunks = [
        json.loads(line) for line in (tmp_path / "export" / "chunks.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    search_run = json.loads((tmp_path / "runs" / "compare-round-search.json").read_text(encoding="utf-8"))
    compare_run = json.loads((tmp_path / "runs" / "compare-round-compare.json").read_text(encoding="utf-8"))
    assert search_run["export"] == "compare-export" and search_run["arm"] == "compare-round:search"
    # Depth 10 keeps the first ten distinct files of the search; the comparison's two representative hits all stay.
    assert [doc for doc, _ in search_run["top_files"]["p1"]] == [f"github.com/o/a/f{i}.py" for i in range(10)]
    assert [doc for doc, _ in compare_run["top_files"]["p1"]] == ["github.com/o/a/f3.py", "github.com/o/b/g.py"]
    assert compare_run["top_files"]["p2"] == []
    # Each pooled file points at a chunk of the export, whose text is the hit's snippet.
    index = dict(search_run["top_files"]["p1"])["github.com/o/a/f4.py"]
    assert chunks[index]["text"] == "text 4" and chunks[index]["repo"] == "github.com/o/a"
    # A file two arms hold points at the same chunk: it is exported once.
    assert (
        dict(compare_run["top_files"]["p1"])["github.com/o/a/f3.py"]
        == dict(search_run["top_files"]["p1"])["github.com/o/a/f3.py"]
    )
    assert summary.files == {"search": 11, "compare": 2} and summary.location_only == 0


def test_a_hit_without_a_snippet_cannot_be_judged_and_is_counted_not_pooled(tmp_path: Path) -> None:
    store = Store(tmp_path / "answers")
    store.put(
        search_request(PROBLEMS[0]),
        search_raw(hit("github.com/o/a", "r.py", snippet=None), hit("github.com/o/a", "k.py")),
        now=NOW,
    )
    store.put(compare_request(PROBLEMS[0]), compare_raw(), now=NOW)
    summary = export_round(store, PROBLEMS[:1], depth=10, runs=tmp_path / "runs", export=tmp_path / "export")
    run = json.loads((tmp_path / "runs" / "compare-round-search.json").read_text(encoding="utf-8"))
    assert [doc for doc, _ in run["top_files"]["p1"]] == ["github.com/o/a/k.py"] and summary.location_only == 1


def test_an_errored_or_missing_answer_is_named_and_never_pooled_as_empty(tmp_path: Path) -> None:
    store = Store(tmp_path / "answers")
    store.put(
        search_request(PROBLEMS[0]),
        {"is_error": True, "text": ["boom"], "structured": None, "latency_ms": 1.0},
        now=NOW,
    )
    store.put(compare_request(PROBLEMS[0]), compare_raw(), now=NOW)
    summary = export_round(store, PROBLEMS, depth=10, runs=tmp_path / "runs", export=tmp_path / "export")
    assert summary.failed == ("p1",) and summary.unasked == ("p2",)
    run = json.loads((tmp_path / "runs" / "compare-round-search.json").read_text(encoding="utf-8"))
    assert "p1" not in run["top_files"] and "p2" not in run["top_files"]


def test_the_command_lists_the_problems(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--list"]) == 0
    out = capsys.readouterr().out
    assert "cmp-retry-backoff" in out and "19 problems" in out


def test_the_round_asks_search_comparison_and_map_of_every_problem_and_control_in_one_session(tmp_path: Path) -> None:
    controls_file = tmp_path / "none.toml"
    controls_file.write_text('[[queries]]\nid = "none-cake"\nquery = "bake a chocolate cake"\n', encoding="utf-8")
    sessions: list[object] = []

    def serve(data_dir: Path, explore_options: object):
        sessions.append(data_dir)

        def search(question: str, k: int, repos: list[str] | None):
            return [] if question == "bake a chocolate cake" else [_compare_hit(repo) for repo in COMPARE_REPOS]

        return build_server(
            search,
            lambda: [FakeRepo(repo) for repo in COMPARE_REPOS],
            lambda repo, commit, path: ("sha", "one\ntwo\n"),
            _no_grep,
            no_match_below=0.8,
            hit_packages=lambda repo, commit, path: [FakeHitPackage(name="redis")],
            chunk_vectors=lambda repo, chunks: [[1.0, 0.0] for _ in chunks],
            group_approaches=lambda profiles: [([0, 1], ["enqueue"], ["redis"]), ([2, 3], ["cron"], [])],
            explore_options=explore_options,
        )

    store = Store(tmp_path / "answers")
    profiles = tmp_path / "profiles"
    summary = record(PROBLEMS, store, tmp_path / "data", profiles=profiles, no_answer=controls_file, serve=serve)
    assert (summary.asked, summary.total) == (3 * len(PROBLEMS) + 1, 3 * len(PROBLEMS) + 1)
    assert (summary.errors, summary.profiles) == ((), 2)
    assert sessions == [tmp_path / "data"]
    for problem in PROBLEMS:
        for request in (search_request(problem), compare_request(problem), explore_request(problem.id, problem.query)):
            assert store.get(request)["is_error"] is False
        assert store.get(explore_request(problem.id, problem.query))["structured"]["status"] == "few_options"
    cake = store.get(explore_request("none-cake", "bake a chocolate cake"))
    assert cake["structured"]["status"] == "no_hits"
    kept = load_recorded(profiles)
    assert set(kept) == {"p1", "p2"}
    assert kept["p1"].names == COMPARE_REPOS
    # A second run finds every answer in the store, and leaves the profiles alone.
    again = record(PROBLEMS, store, tmp_path / "data", profiles=profiles, no_answer=controls_file, serve=serve)
    assert (again.asked, again.total, again.profiles) == (0, 3 * len(PROBLEMS) + 1, 2)
    assert load_recorded(profiles) == kept


def test_errored_answers_are_counted_by_tool_and_problem_and_fail_the_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    controls_file = tmp_path / "none.toml"
    controls_file.write_text("queries = []\n", encoding="utf-8")

    def serve(data_dir: Path, explore_options: object):
        def search(question: str, k: int, repos: list[str] | None):
            if question == PROBLEMS[1].query:
                raise RuntimeError("the store is gone")
            return [_compare_hit(repo) for repo in COMPARE_REPOS]

        return build_server(
            search,
            lambda: [FakeRepo(repo) for repo in COMPARE_REPOS],
            lambda repo, commit, path: ("sha", "one\ntwo\n"),
            _no_grep,
            no_match_below=0.8,
            hit_packages=lambda repo, commit, path: [FakeHitPackage(name="redis")],
            chunk_vectors=lambda repo, chunks: [[1.0, 0.0] for _ in chunks],
            explore_options=explore_options,
        )

    store = Store(tmp_path / "answers")
    summary = record(PROBLEMS, store, tmp_path / "data", profiles=tmp_path / "p", no_answer=controls_file, serve=serve)
    assert summary.asked == 6
    assert sorted((tool, pid) for tool, pid, _ in summary.errors) == [
        ("corpus_compare", "p2"),
        ("corpus_explore", "p2"),
        ("corpus_search", "p2"),
    ]
    assert all(text for _, _, text in summary.errors)
    assert summary.profiles == 1

    monkeypatch.setattr("engineering_corpus.bench.compare_round.record", lambda *a, **k: summary)
    argv = [
        "record",
        "--store",
        str(tmp_path / "answers"),
        "--controls",
        str(controls_file),
        "--data-dir",
        str(tmp_path),
    ]
    assert main(argv) == 1
    err = capsys.readouterr().err
    assert "corpus_search p2" in err
    assert "asked 6 requests of 6" in err
    clean = type(summary)(asked=6, total=6, errors=(), profiles=2)
    monkeypatch.setattr("engineering_corpus.bench.compare_round.record", lambda *a, **k: clean)
    assert main(argv) == 0
    assert "2 problems have explore profiles" in capsys.readouterr().err


def test_an_errors_first_words_are_short_tidy_and_never_empty() -> None:
    assert _first_words({"text": ["Error executing", "tool   x\n y"]}) == "Error executing tool x y"
    assert len(_first_words({"text": ["w " * 500]})) == ERROR_CHARS
    assert _first_words({"text": []}) == "no error text"
    assert _first_words({}) == "no error text"
