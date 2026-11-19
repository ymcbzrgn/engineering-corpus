"""The held-out query set (eval/heldout_queries.toml, a draft): it loads as queries, it shares no repository and no
query with the gate, it is what its generator writes, and every proof still matches its file when the clones exist."""

import importlib.util
import json
import re
import tomllib
from collections import Counter
from pathlib import Path

import pytest

from engineering_corpus.evaluate import load_queries

ROOT = Path(__file__).resolve().parents[1]
TOML = ROOT / "eval" / "heldout_queries.toml"
SOURCES = ROOT / "eval" / "heldout_sources.json"
GATE_FILES = ("bakeoff_gate.toml", "bakeoff_turkish_en.toml", "seed_queries.toml")


def generator():
    spec = importlib.util.spec_from_file_location("heldout_queries", ROOT / "eval" / "heldout_queries.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def repos_of(queries) -> set[str]:
    return {"/".join(doc.split("/")[:3]) for q in queries for doc in q.relevant}


def test_the_draft_loads_as_queries_with_a_mix_of_strata_and_one_repo_per_query():
    queries = load_queries(TOML)
    assert 36 <= len(queries) <= 70
    assert {q.stratum for q in queries} == {"how-to", "config-docs", "identifier"}
    assert all(len(repos_of([q])) == 1 for q in queries), "a held-out query is track A shaped: one repository"
    assert all(q.relevant for q in queries)


def test_it_shares_no_repository_and_no_query_text_with_the_gate_or_the_seeds():
    held = load_queries(TOML)
    gate = [q for name in GATE_FILES for q in load_queries(ROOT / "eval" / name)]
    assert not repos_of(held) & repos_of(gate), sorted(repos_of(held) & repos_of(gate))
    assert not {q.query.lower() for q in held} & {q.query.lower() for q in gate}
    assert not {q.id for q in held} & {q.id for q in gate}


def test_the_file_is_exactly_what_the_generator_writes_so_nobody_edits_it_by_hand():
    text = TOML.read_text(encoding="utf-8")
    pins = dict(re.findall(r"^#   (\S+)@([0-9a-f]{40})$", text, flags=re.M))
    assert pins, "the pinned commits are listed in the header"
    assert generator().render(pins) == text
    assert set(tomllib.loads(text)) == {"queries"}


def test_every_proof_still_matches_its_file_in_the_clones():
    clones = ROOT / "data" / "compare" / "repos" / "github.com"
    if not clones.is_dir():
        pytest.skip("the multi-repo clones are not on this machine")
    pins = generator().verify()
    assert set(pins) == {repo.removeprefix("github.com/") for repo in repos_of(load_queries(TOML))}


def test_every_query_carries_its_provenance_as_data_so_a_result_can_be_split_by_source():
    # The `# source:` comment is not data and `load_queries` accepts no extra key, so provenance is a sidecar file:
    # `issue` (a public issue of the repository), `docs-index` (a documentation index page) or `layout` (the file
    # layout).
    queries = load_queries(TOML)
    sources = json.loads(SOURCES.read_text(encoding="utf-8"))
    assert set(sources) == {q.id for q in queries}
    assert Counter(entry["kind"] for entry in sources.values()) == {"issue": 24, "docs-index": 5, "layout": 29}
    text = TOML.read_text(encoding="utf-8")
    for qid, entry in sources.items():
        assert f'# source: {entry["source"]}\n[[queries]]\nid = "{qid}"\n' in text, qid
    assert SOURCES.read_text(encoding="utf-8") == generator().render_sources(), (
        "the sidecar is what the generator writes"
    )
