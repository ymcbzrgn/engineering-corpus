"""Our server asked without a repo filter: the same labelled queries, all indexed repos
searched together, recorded and scored beside the gate, which stays scoped. The labels stay the gate's: a judged file in
a repo a query was not written for is still not counted, so two builds are compared on one set of labels."""

import json
from collections.abc import Mapping
from pathlib import Path

import pytest

from engineering_corpus.bench import run as bench_run
from engineering_corpus.bench.run import run_ours
from engineering_corpus.bench.store import ReplayError, Store
from engineering_corpus.bench.tools import OURS, ours_request
from engineering_corpus.bench.unscoped import main
from engineering_corpus.evaluate import SeedQuery

REPO_A = "github.com/pallets/itsdangerous"
REPO_B = "github.com/sindresorhus/ky"
SIGNER = f"{REPO_A}/src/itsdangerous/signer.py"
QUERY = SeedQuery("sign", "sign a value with HMAC and verify the signature", (SIGNER,), stratum="issue")
NOW = "2026-11-26T20:00:00Z"


def gate_file(tmp_path: Path) -> Path:
    gate = tmp_path / "gate.toml"
    gate.write_text(
        f'[[queries]]\nid = "{QUERY.id}"\nquery = "{QUERY.query}"\nrelevant = {json.dumps(list(QUERY.relevant))}\n'
        'stratum = "issue"\n',
        encoding="utf-8",
    )
    return gate


def raw_answer(*hits: tuple[str, str]) -> dict[str, object]:
    structured = {"hits": [{"repo": repo, "path": path} for repo, path in hits]}
    return {"is_error": False, "text": ["hits"], "structured": structured, "latency_ms": 5.0}


def test_an_unscoped_run_scores_the_answers_stored_under_the_unscoped_request(tmp_path: Path) -> None:
    store = Store(tmp_path / "answers")
    store.put(
        ours_request(QUERY, scoped=False),
        raw_answer((REPO_B, "source/a.ts"), (REPO_A, "src/itsdangerous/signer.py")),
        now=NOW,
    )
    result = run_ours(
        [gate_file(tmp_path)], None, tmp_path / "answers", tmp_path, record_missing=False, refresh=False, scoped=False
    )
    assert result.tool == f"{OURS} (unscoped)"
    assert result.queries == 1 and result.answered == 1 and result.metrics is not None
    assert result.metrics["recall@20"] == 1.0
    assert result.metrics["ndcg@10"] == pytest.approx(0.6309297535714574), (
        "the proof sits at rank 2 of an unscoped list"
    )


def test_scoped_and_unscoped_answers_do_not_stand_in_for_each_other(tmp_path: Path) -> None:
    store = Store(tmp_path / "answers")
    store.put(ours_request(QUERY), raw_answer((REPO_A, "src/itsdangerous/signer.py")), now=NOW)
    with pytest.raises(ReplayError, match="missing"):
        run_ours(
            [gate_file(tmp_path)],
            None,
            tmp_path / "answers",
            tmp_path,
            record_missing=False,
            refresh=False,
            scoped=False,
        )
    scoped = run_ours([gate_file(tmp_path)], None, tmp_path / "answers", tmp_path, record_missing=False, refresh=False)
    assert scoped.tool == OURS, "the scoped report keeps its name"


def test_recording_unscoped_asks_the_server_without_repos(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[Mapping[str, object]] = []

    class FakeTool:
        def __init__(self, server: object, tool: str) -> None:
            assert tool == "corpus_search"

        async def __aenter__(self) -> "FakeTool":
            return self

        async def __aexit__(self, *exc_info: object) -> None:
            return None

        async def call(self, arguments: Mapping[str, object]) -> dict[str, object]:
            asked.append(arguments)
            return raw_answer((REPO_A, "src/itsdangerous/signer.py"))

    monkeypatch.setattr(bench_run, "McpTool", FakeTool)
    result = run_ours(
        [gate_file(tmp_path)], None, tmp_path / "answers", tmp_path, record_missing=True, refresh=False, scoped=False
    )
    assert asked == [{"query": QUERY.query, "k": 20}], "no `repos` key reaches the server"
    assert result.answered == 1 and result.metrics is not None and result.metrics["recall@20"] == 1.0


def test_the_command_reports_from_the_store_and_writes_the_gate_report_shape(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    Store(tmp_path / "answers").put(
        ours_request(QUERY, scoped=False), raw_answer((REPO_A, "src/itsdangerous/signer.py")), now=NOW
    )
    out = tmp_path / "report.json"
    code = main(["--queries", str(gate_file(tmp_path)), "--store", str(tmp_path / "answers"), "--out", str(out)])
    assert code == 0
    assert "engineering-corpus (unscoped): 1/1 answered" in capsys.readouterr().out
    tools = json.loads(out.read_text(encoding="utf-8"))["tools"]
    assert len(tools) == 1 and tools[0]["tool"] == f"{OURS} (unscoped)"
    assert tools[0]["metrics"]["recall@20"] == 1.0 and "issue" in tools[0]["strata"], "o37_track_a_gate.py reads this"


def test_the_command_names_what_is_missing_and_the_way_out(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code = main(["--queries", str(gate_file(tmp_path)), "--store", str(tmp_path / "empty")])
    assert code == 1
    assert "record it with --record" in capsys.readouterr().err
