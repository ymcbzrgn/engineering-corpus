"""The bake-off judge's pooling knows the held-out queries and reads each run report's chunks
from the export the report names, so a held-out round never reads the gate's excerpts."""

import argparse
import importlib.util
import json
import tomllib
from pathlib import Path

import pytest

from engineering_corpus.evaluate import load_queries

ROOT = Path(__file__).resolve().parents[1]


def judge_module():
    spec = importlib.util.spec_from_file_location("bakeoff_judge", ROOT / "bakeoff" / "judge.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_judge_knows_every_held_out_query_with_its_proved_files() -> None:
    known = judge_module().queries()
    held = load_queries(ROOT / "eval" / "heldout_queries.toml")
    assert len(held) == 58
    for query in held:
        assert known[query.id] == {"query": query.query, "relevant": set(query.relevant)}, query.id


def test_the_judge_knows_every_second_held_out_query_and_no_id_is_shared_with_another_file() -> None:
    known = judge_module().queries()
    second = load_queries(ROOT / "eval" / "heldout2_queries.toml")
    assert second
    for query in second:
        assert known[query.id] == {"query": query.query, "relevant": set(query.relevant)}, query.id
    others = [
        tomllib.loads(p.read_text(encoding="utf-8"))
        for p in (ROOT / "eval").glob("*.toml")
        if p.name != "heldout2_queries.toml" and "[[queries]]" in p.read_text(encoding="utf-8")
    ]
    shared = {q.id for q in second} & {q["id"] for data in others for q in data["queries"]}
    assert not shared, shared


def test_a_report_naming_another_export_is_excerpted_from_that_exports_chunks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    judge = judge_module()
    export = tmp_path / "data" / "bakeoff" / "heldout-export"
    export.mkdir(parents=True)
    chunk = {
        "repo": "github.com/o/r",
        "path": "a.py",
        "start_line": 3,
        "end_line": 5,
        "text": "def rotate_proxies(): ...",
    }
    (export / "chunks.jsonl").write_text(json.dumps(chunk) + "\n", encoding="utf-8")
    runs = tmp_path / "runs"
    runs.mkdir()
    report = {
        "arm": "bench:github-keywords",
        "export": "heldout-export",
        "top_files": {"q1": [["github.com/o/r/a.py", 0]]},
    }
    (runs / "bench-github-keywords.json").write_text(json.dumps(report), encoding="utf-8")
    monkeypatch.setattr(judge, "ROOT", tmp_path)
    monkeypatch.setattr(judge, "queries", lambda: {"q1": {"query": "rotate proxies", "relevant": set()}})
    out = tmp_path / "judge"
    judge.pool(argparse.Namespace(runs=[runs], out=out))
    pair = json.loads((out / "pairs.jsonl").read_text(encoding="utf-8").splitlines()[0])
    assert pair["file"] == "github.com/o/r/a.py"
    assert "rotate_proxies" in pair["excerpts"][0]["text"] and pair["excerpts"][0]["start_line"] == 3
