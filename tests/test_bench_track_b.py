"""Track B of the benchmark: the queries whose relevant files live in more than one repo. A tool
that searches one repo at a time is asked once per repo and its lists are merged round-robin by rank, so no repo's list
outranks another's; our server searches several repos at once and is asked once."""

import json
from collections.abc import Mapping
from pathlib import Path

import pytest

from engineering_corpus.bench import public
from engineering_corpus.bench.public import (
    GITHUB,
    SEARCHCODE,
    SOURCEGRAPH,
    TRACK_B_METHOD,
    github_request,
    merged_requests_for,
    native_requests_for,
    parse_searchcode,
    requests_for,
    run_public,
    searchcode_request,
    sourcegraph_request,
)
from engineering_corpus.bench.run import ToolReport
from engineering_corpus.bench.store import ReplayError, Store
from engineering_corpus.bench.tools import (
    Answer,
    MergedTool,
    ours_request,
    parse_merged,
    round_robin,
    scope_of,
    track_a,
    track_b,
)
from engineering_corpus.evaluate import SeedQuery

pytestmark = pytest.mark.anyio

REPO_A = "github.com/pallets/itsdangerous"
REPO_B = "github.com/sindresorhus/ky"
PINS = {REPO_A: "a" * 40, REPO_B: "b" * 40}
CROSS = SeedQuery("cross", "retry a request with backoff", (f"{REPO_A}/src/a.py", f"{REPO_B}/source/b.ts"))
SINGLE = SeedQuery("single", "sign a value", (f"{REPO_A}/src/a.py",))


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def test_track_b_is_the_queries_spanning_repos_and_track_a_the_rest() -> None:
    assert track_b([SINGLE, CROSS]) == [CROSS]
    assert track_a([SINGLE, CROSS]) == [SINGLE]


def test_round_robin_takes_one_file_per_list_per_rank_and_keeps_each_file_once() -> None:
    assert round_robin([["a1", "a2", "a3"], ["b1"], ["c1", "c2"]]) == ("a1", "b1", "c1", "a2", "c2", "a3")
    assert round_robin([["x", "y"], ["x", "z"]]) == ("x", "y", "z")
    assert round_robin([]) == () and round_robin([[], []]) == ()


def test_a_repo_outside_the_queries_scope_is_refused() -> None:
    with pytest.raises(ValueError, match="not in the query's repos"):
        sourcegraph_request(CROSS, "keywords", PINS, repo="github.com/other/repo")


@pytest.mark.parametrize("tool", [SOURCEGRAPH, SEARCHCODE, GITHUB])
def test_a_merged_request_holds_each_repos_own_request_in_scope_order(tool: str) -> None:
    [request] = merged_requests_for(tool, [CROSS], "keywords", PINS)
    assert (request["tool"], request["query_id"], request["form"], request["track"]) == (tool, "cross", "keywords", "B")
    builders = {
        SOURCEGRAPH: lambda repo: sourcegraph_request(CROSS, "keywords", PINS, repo=repo),
        SEARCHCODE: lambda repo: searchcode_request(CROSS, "keywords", repo=repo),
        GITHUB: lambda repo: github_request(CROSS, "keywords", repo=repo),
    }
    assert request["args"] == {"parts": [builders[tool](repo)["args"] for repo in scope_of(CROSS)]}
    # The per-repo requests are the ones track A asks, repo by repo: one repo filter each.
    assert scope_of(CROSS) == [REPO_A, REPO_B]


def test_track_b_has_its_own_request_keys_so_it_never_replays_a_track_a_answer() -> None:
    track_a_request = requests_for(SEARCHCODE, [SINGLE], "keywords", {})[0]
    [track_b_request] = merged_requests_for(SEARCHCODE, [CROSS], "keywords", {})
    assert track_b_request != track_a_request and "track" not in track_a_request


def test_ours_is_asked_once_with_all_the_repos_of_the_query() -> None:
    assert ours_request(CROSS)["args"]["repos"] == [REPO_A, REPO_B]


def ok(*files: str) -> dict[str, object]:
    return {"is_error": False, "text": ["hits"], "latency_ms": 10.0, "files": list(files)}


def parse_fake(raw: Mapping[str, object]) -> Answer:
    if raw.get("is_error"):
        return Answer("error", (), "", error="boom")
    files = tuple(str(f) for f in raw["files"])  # type: ignore[attr-defined]
    return Answer("ok" if files else "empty", files, "text")


def test_the_merged_parser_interleaves_the_repos_lists_by_rank() -> None:
    raw = {"parts": [ok(f"{REPO_A}/a1", f"{REPO_A}/a2"), ok(f"{REPO_B}/b1")], "latency_ms": 20.0}
    answer = parse_merged(parse_fake)(raw)
    assert (answer.status, answer.files) == ("ok", (f"{REPO_A}/a1", f"{REPO_B}/b1", f"{REPO_A}/a2"))
    assert answer.text == "text\ntext"


def test_the_merged_parser_is_empty_only_when_every_repo_is_and_an_error_when_any_is() -> None:
    parse = parse_merged(parse_fake)
    assert parse({"parts": [ok(), ok()]}).status == "empty"
    # One repo's list missing would make the merge look like a worse ranking, so it is the query's error, never a score.
    broken = parse({"parts": [ok(f"{REPO_A}/a1"), {"is_error": True}]})
    assert (broken.status, broken.files) == ("error", ())


class RecordingTool:
    def __init__(self) -> None:
        self.calls: list[Mapping[str, object]] = []

    async def __aenter__(self) -> "RecordingTool":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        return None

    async def call(self, arguments: Mapping[str, object]) -> dict[str, object]:
        self.calls.append(arguments)
        return {"is_error": False, "text": ["t"], "latency_ms": 5.0, "files": [str(arguments["repo"])]}


async def test_the_merged_tool_asks_each_repo_in_turn_and_adds_up_the_latency() -> None:
    inner = RecordingTool()
    async with MergedTool(inner) as tool:
        raw = await tool.call({"parts": [{"repo": "a"}, {"repo": "b"}]})
    assert inner.calls == [{"repo": "a"}, {"repo": "b"}]
    assert raw["latency_ms"] == 10.0 and [part["files"] for part in raw["parts"]] == [["a"], ["b"]]  # type: ignore[index]


def test_a_track_b_run_records_one_entry_per_query_and_scores_the_merged_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gate = tmp_path / "gate.toml"
    gate.write_text(
        "".join(
            f'[[queries]]\nid = "{q.id}"\nquery = "{q.query}"\nrelevant = {json.dumps(list(q.relevant))}\n'
            for q in (SINGLE, CROSS)
        ),
        encoding="utf-8",
    )
    answers = {
        REPO_A: ["src/a.py", "src/other.py"],
        REPO_B: ["source/b.ts"],
    }

    class SearchcodeLike(RecordingTool):
        async def call(self, arguments: Mapping[str, object]) -> dict[str, object]:
            self.calls.append(arguments)
            repo = str(arguments["repository"]).removeprefix("https://")
            results = [{"file": path} for path in answers[repo]]
            text = json.dumps({"results": results})
            return {"is_error": False, "text": [text], "repository": arguments["repository"], "latency_ms": 7.0}

    session = SearchcodeLike()
    monkeypatch.setattr(public, "connect", lambda tool, token: session)
    kwargs = {"form": "query", "pins_path": tmp_path / "unused.toml", "record_missing": True, "refresh": False}
    result = run_public(SEARCHCODE, [gate], None, tmp_path / "answers", token=None, track="B", **kwargs)
    assert isinstance(result, ToolReport) and result.queries == 1 and result.answered == 1
    # One query, two repos: two calls, one store entry holding both repos' answers.
    assert len(session.calls) == 2 and len(list((tmp_path / "answers" / "searchcode").glob("*"))) == 1
    [request] = merged_requests_for(SEARCHCODE, [CROSS], "query", {})
    answer = parse_merged(parse_searchcode)(Store(tmp_path / "answers").get(request))  # type: ignore[arg-type]
    assert answer.files == (f"{REPO_A}/src/a.py", f"{REPO_B}/source/b.ts", f"{REPO_A}/src/other.py")
    assert result.metrics is not None and result.metrics["recall@20"] == 1.0
    # Scoring from the store alone asks nothing more and needs no session.
    monkeypatch.setattr(public, "connect", lambda tool, token: pytest.fail("no session for a replay"))
    again = run_public(
        SEARCHCODE, [gate], None, tmp_path / "answers", token=None, track="B", **{**kwargs, "record_missing": False}
    )
    assert again.metrics == result.metrics
    with pytest.raises(ReplayError, match="missing"):
        run_public(
            SEARCHCODE, [gate], None, tmp_path / "other", token=None, track="B", **{**kwargs, "record_missing": False}
        )


def test_ours_on_track_b_is_scored_from_one_native_multi_repo_answer(tmp_path: Path) -> None:
    from engineering_corpus.bench.run import run_ours

    gate = tmp_path / "gate.toml"
    gate.write_text(
        f'[[queries]]\nid = "cross"\nquery = "{CROSS.query}"\nrelevant = {json.dumps(list(CROSS.relevant))}\n'
        f'[[queries]]\nid = "single"\nquery = "{SINGLE.query}"\nrelevant = {json.dumps(list(SINGLE.relevant))}\n',
        encoding="utf-8",
    )
    store = Store(tmp_path / "answers")
    hits = [{"repo": REPO_B, "path": "source/b.ts"}, {"repo": REPO_A, "path": "src/a.py"}]
    raw = {"is_error": False, "text": ["hits"], "structured": {"hits": hits}, "latency_ms": 5.0}
    store.put(ours_request(CROSS), raw, now="2026-11-12T08:00:00Z")
    result = run_ours([gate], None, tmp_path / "answers", tmp_path, record_missing=False, refresh=False, track="B")
    assert result.queries == 1 and result.answered == 1 and result.metrics is not None
    assert result.metrics["recall@20"] == 1.0
    with pytest.raises(ValueError, match="unknown track"):
        run_ours([gate], None, tmp_path / "answers", tmp_path, record_missing=False, refresh=False, track="C")


def test_the_command_lists_the_track_b_queries_and_the_requests_each_tool_needs(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from engineering_corpus.bench.track_b import main

    gate = tmp_path / "gate.toml"
    gate.write_text(
        f'[[queries]]\nid = "cross"\nquery = "{CROSS.query}"\nrelevant = {json.dumps(list(CROSS.relevant))}\n'
        f'[[queries]]\nid = "single"\nquery = "{SINGLE.query}"\nrelevant = {json.dumps(list(SINGLE.relevant))}\n',
        encoding="utf-8",
    )
    assert main(["--list", "--queries", str(gate)]) == 0
    out = capsys.readouterr().out
    assert "cross" in out and REPO_A in out and REPO_B in out and "single" not in out
    # One query in two repos: one request for ours, two for each tool that searches one repo, per query form.
    assert "1 queries, 2 requests per tool and form" in out


def test_the_command_scores_a_recorded_track_b_run_and_names_the_track(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from engineering_corpus.bench.track_b import main

    gate = tmp_path / "gate.toml"
    gate.write_text(
        f'[[queries]]\nid = "cross"\nquery = "{CROSS.query}"\nrelevant = {json.dumps(list(CROSS.relevant))}\n',
        encoding="utf-8",
    )
    store = Store(tmp_path / "answers")
    [request] = merged_requests_for(SEARCHCODE, [CROSS], "query", {})
    parts = []
    for repo, path in ((REPO_A, "src/a.py"), (REPO_B, "source/b.ts")):
        text = json.dumps({"results": [{"file": path}]})
        parts.append({"is_error": False, "text": [text], "repository": f"https://{repo}", "latency_ms": 4.0})
    store.put(request, {"parts": parts, "latency_ms": 8.0}, now="2026-11-12T08:00:00Z")
    out = tmp_path / "report.json"
    argv = ["--tool", "searchcode", "--form", "query", "--store", str(tmp_path / "answers"), "--queries", str(gate)]
    assert main([*argv, "--out", str(out)]) == 0
    assert "searchcode (query, track B, round-robin): 1/1 answered" in capsys.readouterr().out
    assert json.loads(out.read_text(encoding="utf-8"))["tools"][0]["answered"] == 1
    # Nothing recorded and no --record: the way out is named, not a guess.
    assert main([*argv[:5], str(tmp_path / "empty"), *argv[6:]]) == 1
    assert "record it with --record" in capsys.readouterr().err


def test_each_tool_takes_its_native_cross_repo_form_and_only_searchcode_is_merged() -> None:
    # PM, 2026-11-12: native where the tool has one, round-robin only where it has none.
    assert TRACK_B_METHOD == {SOURCEGRAPH: "native", GITHUB: "native", SEARCHCODE: "round-robin"}


def test_github_is_asked_once_with_a_repo_qualifier_per_repo() -> None:
    [request] = native_requests_for(GITHUB, [CROSS], "query", PINS)
    assert request["args"] == {
        "query": f"{CROSS.query} repo:pallets/itsdangerous repo:sindresorhus/ky",
        "perPage": 20,
    }
    assert (request["tool"], request["query_id"], request["form"], request["track"]) == (GITHUB, "cross", "query", "B")
    # One request for the query, not one per repo; its key is not a track A key.
    assert "parts" not in request["args"] and request != github_request(SINGLE, "query")


def test_sourcegraph_is_asked_once_with_each_repo_at_its_own_pin_joined_by_or() -> None:
    [request] = native_requests_for(SOURCEGRAPH, [CROSS], "keywords", PINS)
    args = request["args"]
    assert isinstance(args, dict) and args["t"] == "keyword" and args["v"] == "V3"
    assert args["q"] == (
        rf"(repo:^github\.com/pallets/itsdangerous$@{'a' * 40} or repo:^github\.com/sindresorhus/ky$@{'b' * 40}) "
        "retry request backoff select:file count:all"
    )
    with pytest.raises(ValueError, match="no pinned commit"):
        native_requests_for(SOURCEGRAPH, [CROSS], "keywords", {REPO_A: "a" * 40})


def test_searchcode_has_no_native_cross_repo_form() -> None:
    with pytest.raises(ValueError, match="no native cross-repo form"):
        native_requests_for(SEARCHCODE, [CROSS], "query", PINS)


def test_a_native_track_b_run_asks_once_per_query_and_parses_the_answer_as_track_a_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    gate = tmp_path / "gate.toml"
    gate.write_text(
        f'[[queries]]\nid = "cross"\nquery = "{CROSS.query}"\nrelevant = {json.dumps(list(CROSS.relevant))}\n',
        encoding="utf-8",
    )

    class GithubLike(RecordingTool):
        async def call(self, arguments: Mapping[str, object]) -> dict[str, object]:
            self.calls.append(arguments)
            items = [
                {"repository": "sindresorhus/ky", "path": "source/b.ts"},
                {"repository": "pallets/itsdangerous", "path": "src/a.py"},
            ]
            return {"is_error": False, "text": [json.dumps({"items": items})], "latency_ms": 9.0}

    session = GithubLike()
    monkeypatch.setattr(public, "connect", lambda tool, token: session)
    result = run_public(
        GITHUB,
        [gate],
        None,
        tmp_path / "answers",
        token=None,
        track="B",
        form="query",
        pins_path=tmp_path / "unused.toml",
        record_missing=True,
        refresh=False,
    )
    assert len(session.calls) == 1 and "repo:pallets/itsdangerous repo:sindresorhus/ky" in str(
        session.calls[0]["query"]
    )
    assert result.tool == "github (query, track B, native)" and result.answered == 1
    assert result.metrics is not None and result.metrics["recall@20"] == 1.0


def test_the_round_robin_fallback_is_a_named_method_of_the_command(tmp_path: Path) -> None:
    from engineering_corpus.bench.track_b import main

    with pytest.raises(SystemExit):
        main(["--tool", "github", "--store", str(tmp_path), "--method", "alphabetical"])
    with pytest.raises(SystemExit):
        main(["--tool", "engineering-corpus", "--store", str(tmp_path), "--method", "round-robin"])
