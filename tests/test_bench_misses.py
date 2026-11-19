"""The per-query miss list for our track A answers. Pure functions over recorded hits, the labels and the export:
no model runs here (the recording step takes a search function, faked below)."""

import json
from pathlib import Path

import pytest

from engineering_corpus.bench.misses import (
    SERVED_CHUNKS,
    FileFacts,
    FileRow,
    analyse,
    causes,
    count_causes,
    file_table,
    main,
    record,
    words_of,
)
from engineering_corpus.evaluate import SeedQuery

R = "github.com/o/r"


def hit(path: str, score: float, dense: int | None = None, keyword: int | None = None, repo: str = R) -> dict:
    return {
        "repo": repo,
        "path": path,
        "start_line": 1,
        "end_line": 9,
        "score": score,
        "dense_rank": dense,
        "keyword_rank": keyword,
        "language": "Python",
    }


def facts(role: str = "implementation", language: str | None = "Python", text: str | None = "", chunks=()) -> FileFacts:
    return FileFacts(role=role, language=language, text=text, chunk_texts=tuple(chunks))


def test_a_file_scores_its_best_chunk_plus_a_fifth_of_its_second_and_keeps_its_best_list_ranks():
    hits = [hit("a.py", 0.9, dense=3), hit("b.py", 0.95, keyword=1), hit("a.py", 0.5, dense=1, keyword=7)]
    table = file_table(hits)
    # a.py: 0.9 + 0.2 x 0.5 = 1.0 beats b.py's 0.95, although b.py holds the single best chunk.
    assert [row.doc for row in table] == [f"{R}/a.py", f"{R}/b.py"]
    assert table[0] == FileRow(f"{R}/a.py", pytest.approx(1.0), 1, 7, 2)
    assert table[1] == FileRow(f"{R}/b.py", 0.95, None, 1, 1)


def test_the_query_words_are_the_content_words_in_order_without_repeats():
    assert words_of("How to verify the HMAC signature, verify it twice") == ["verify", "hmac", "signature", "twice"]


def served_ranks(n: int) -> list[str]:
    return [f"{R}/f{i}.py" for i in range(n)]


def why(doc: str, query: str = "verify signature", **given) -> list[str]:
    defaults = {
        "facts": facts(),
        "row": FileRow(doc, 0.4, None, None, 1),
        "rank": 30,
        "dominant": "Python",
    }
    defaults.update(given)
    return causes(words_of(query), defaults["facts"], defaults["row"], defaults["rank"], defaults["dominant"])


def test_a_test_file_the_query_did_not_ask_for_is_a_test_file_miss_and_a_query_for_tests_is_not():
    assert "test file" in why(f"{R}/t.py", facts=facts(role="test"))
    assert "test file" not in why(f"{R}/t.py", query="tests for the signature", facts=facts(role="test"))


def test_a_docs_file_and_other_roles_are_named_apart():
    assert "docs file" in why(f"{R}/README.md", facts=facts(role="docs"))
    assert "docs file" not in why(f"{R}/README.md", query="docs on signature", facts=facts(role="docs"))
    assert "file role" in why(f"{R}/pyproject.toml", facts=facts(role="config"))
    assert "file role" not in why(f"{R}/x.py", facts=facts(role="implementation"))


def test_a_file_in_another_language_than_the_answer_is_an_other_language_miss():
    assert "other language" in why(f"{R}/x.kt", facts=facts(language="Kotlin"), dominant="Java")
    assert "other language" not in why(f"{R}/x.java", facts=facts(language="Java"), dominant="Java")
    assert "other language" not in why(f"{R}/x.kt", facts=facts(language="Kotlin"), dominant=None)
    # Prose and config files have a markup language of their own; that is their kind (docs file, file role), not a miss.
    assert "other language" not in why(f"{R}/x.rst", facts=facts(role="docs", language="reStructuredText"))
    assert "other language" not in why(f"{R}/x.toml", facts=facts(role="config", language="TOML"))


def test_query_words_found_only_inside_longer_identifiers_are_an_identifier_split_miss():
    glued = facts(text="def VerifySignature(data):\n    return SignatureChecker(data)\n")
    assert "identifier split" in why(f"{R}/x.py", facts=glued)
    whole = facts(text="def verify_signature(data):\n    return check(data)\n")
    assert "identifier split" not in why(f"{R}/x.py", facts=whole)
    assert "identifier split" not in why(f"{R}/x.py", facts=facts(text="nothing relevant"))


def test_a_file_whose_query_words_never_meet_in_one_chunk_is_a_chunk_boundary_miss():
    split = facts(text="verify here\n...\nsignature there", chunks=("verify here", "signature there", "filler"))
    assert "chunk boundary" in why(f"{R}/x.py", facts=split)
    together = facts(text="verify signature here\n...\n", chunks=("verify signature here", "filler"))
    assert "chunk boundary" not in why(f"{R}/x.py", facts=together)


def test_a_file_one_list_ranked_high_but_fusion_pushed_below_the_cut_is_a_fusion_miss():
    doc = f"{R}/x.py"
    assert "fusion" in why(doc, row=FileRow(doc, 0.4, 5, None, 1), rank=40)
    assert "fusion" not in why(doc, row=FileRow(doc, 0.4, 90, 120, 1), rank=40)
    assert "fusion" not in why(doc, row=FileRow(doc, 0.4, 5, None, 1), rank=12)


def test_position_alone_names_depth_ranked_low_or_not_retrieved():
    doc = f"{R}/x.py"
    assert why(doc, row=FileRow(doc, 0.4, None, None, 1), rank=30) == ["depth"]
    assert why(doc, row=None, rank=None) == ["not retrieved"]
    assert why(doc, row=FileRow(doc, 0.4, None, None, 1), rank=7)[-1] == "ranked low"


def query(qid: str, relevant: tuple[str, ...], stratum: str = "how-to", text: str = "verify signature") -> SeedQuery:
    return SeedQuery(id=qid, query=text, relevant=relevant, stratum=stratum)


def analysed(queries, served, deep, labels=None, facts_of=None):
    return analyse(
        queries,
        served=served,
        deep={qid: file_table(hits) for qid, hits in deep.items()},
        judged=labels or {},
        facts_of=facts_of or (lambda doc: facts()),
    )


def test_a_query_that_misses_a_relevant_file_is_listed_with_its_rank_grade_and_the_files_above_it():
    target = f"{R}/target.py"
    q = query("q1", (f"{R}/a.py", target))
    served = {"q1": [f"{R}/a.py", f"{R}/x.py", f"{R}/y.py"]}
    deep = {"q1": [hit("a.py", 0.9), hit("x.py", 0.8), hit("y.py", 0.7), hit("target.py", 0.1)]}
    got = analysed([q], served, deep, labels={"q1": {f"{R}/x.py": 1}})
    assert [e["id"] for e in got] == ["q1"]
    entry = got[0]
    assert entry["stratum"] == "how-to"
    assert entry["reasons"] == ["missed", "ndcg@10 below 0.8"]
    missed = next(f for f in entry["relevant"] if f["file"] == target)
    assert missed["served_rank"] is None
    assert missed["deep_rank"] == 4
    assert missed["grade"] == "proof"
    assert missed["cause"] == "ranked low"
    assert [a["file"] for a in missed["above"]] == [f"{R}/x.py", f"{R}/y.py"]
    assert [a["grade"] for a in missed["above"]] == [1, None]


def test_a_relevant_file_outside_the_deep_list_is_not_in_the_first_400_chunks():
    q = query("q1", (f"{R}/a.py", f"{R}/gone.py"))
    got = analysed([q], {"q1": [f"{R}/a.py"]}, {"q1": [hit("a.py", 0.9)]})
    gone = next(f for f in got[0]["relevant"] if f["file"].endswith("gone.py"))
    assert (gone["served_rank"], gone["deep_rank"], gone["cause"]) == (None, None, "not retrieved")


def test_a_query_with_every_relevant_file_on_top_is_left_out_and_one_below_08_ndcg_is_listed():
    good = query("good", (f"{R}/a.py",))
    low = query("low", (f"{R}/r.py",))
    served = {"good": [f"{R}/a.py"], "low": [f"{R}/n{i}.py" for i in range(7)] + [f"{R}/r.py"]}
    deep = {
        "good": [hit("a.py", 0.9)],
        "low": [hit(f"n{i}.py", 0.9 - i * 0.01) for i in range(7)] + [hit("r.py", 0.5)],
    }
    got = analysed([good, low], served, deep)
    assert [e["id"] for e in got] == ["low"]
    assert got[0]["reasons"] == ["ndcg@10 below 0.8"]
    target = got[0]["relevant"][0]
    assert target["served_rank"] == 8 and target["cause"] == "ranked low"
    assert len(target["above"]) == 7


def test_the_causes_are_counted_over_the_listed_files_and_by_stratum():
    entries = [
        {"stratum": "how-to", "relevant": [{"target": True, "cause": "depth", "flags": ["depth"]}]},
        {
            "stratum": "identifier",
            "relevant": [
                {"target": True, "cause": "fusion", "flags": ["fusion", "depth"]},
                {"target": False, "cause": "depth", "flags": ["depth"]},
            ],
        },
    ]
    counts = count_causes(entries)
    assert counts["primary"] == {"depth": 1, "fusion": 1}
    assert counts["any_flag"] == {"depth": 2, "fusion": 1}
    assert counts["by_stratum"] == {"how-to": {"depth": 1}, "identifier": {"fusion": 1}}


def test_the_recording_asks_the_engine_once_per_query_scoped_to_the_repo_and_keeps_the_hits(tmp_path: Path):
    asked: list[tuple[str, int, list[str] | None]] = []

    class FakeHit:
        def __init__(self, path: str) -> None:
            self.repo, self.path, self.start_line, self.end_line = R, path, 1, 4
            self.score, self.dense_rank, self.keyword_rank, self.language = 0.5, 2, None, "Python"

    def search(text: str, k: int, repos: list[str] | None) -> list[FakeHit]:
        asked.append((text, k, repos))
        return [FakeHit("a.py")]

    q = query("q1", (f"{R}/a.py",))
    out = tmp_path / "deep.json"
    record([q], search, out)
    assert asked == [("verify signature", SERVED_CHUNKS, [R])]
    saved = json.loads(out.read_text(encoding="utf-8"))
    assert saved["q1"]["hits"][0] == {
        "repo": R,
        "path": "a.py",
        "start_line": 1,
        "end_line": 4,
        "score": 0.5,
        "dense_rank": 2,
        "keyword_rank": None,
        "language": "Python",
    }
    assert len(saved["q1"]["hits"]) == 1


def test_the_report_command_writes_the_list_the_counts_and_the_parity_with_the_recorded_answers(tmp_path: Path):
    # Twenty files fill the served answer; the test file ranks 21st among the 100 chunks' files, so it is missed.
    filler = [hit(f"f{i}.py", 0.9 - i * 0.01) for i in range(20)]
    hits = {"q1": {"hits": [*filler, hit("t/test_b.py", 0.1)]}}
    (tmp_path / "hits.json").write_text(json.dumps(hits), encoding="utf-8")
    answer = [f"{R}/f{i}.py" for i in range(20)]
    rankings = {"arms": {"engineering-corpus/query": {"rankings": {"q1": answer}}}}
    (tmp_path / "rankings.json").write_text(json.dumps(rankings), encoding="utf-8")
    labels = {"q1": {f"{R}/t/test_b.py": 2}}
    (tmp_path / "labels.json").write_text(json.dumps(labels), encoding="utf-8")
    queries = tmp_path / "queries.toml"
    queries.write_text(
        f'[[queries]]\nid = "q1"\nstratum = "how-to"\nquery = "verify signature"\nrelevant = ["{R}/f0.py"]\n',
        encoding="utf-8",
    )
    export = tmp_path / "export"
    export.mkdir()
    rows = [
        {"repo": R, "path": "a.py", "language": "Python", "text": "x"},
        {"repo": R, "path": "t/test_b.py", "language": "Python", "text": "verify signature"},
    ]
    (export / "files.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    (export / "chunks.jsonl").write_text("", encoding="utf-8")
    out = tmp_path / "out"
    code = main(
        [
            "report",
            "--hits",
            str(tmp_path / "hits.json"),
            "--rankings",
            str(tmp_path / "rankings.json"),
            "--labels",
            str(tmp_path / "labels.json"),
            "--queries",
            str(queries),
            "--export",
            str(export),
            "--out-dir",
            str(out),
        ]
    )
    assert code == 0
    result = json.loads((out / "misses.json").read_text(encoding="utf-8"))
    assert result["parity"] == {"queries": 1, "same_top_20": 1}
    assert [e["id"] for e in result["queries"]] == ["q1"]
    assert result["counts"]["primary"] == {"test file": 1}
    assert "q1" in (out / "misses.md").read_text(encoding="utf-8")


def test_the_deep_flag_records_the_engines_deep_search_and_the_default_records_plain_search(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    calls: list[str] = []

    class FakeEngine:
        def __init__(self, data_dir: Path) -> None:
            assert data_dir == tmp_path / "index"

        def search(self, text: str, k: int, repos: list[str] | None) -> list:
            calls.append("search")
            return []

        def deep_search(self, text: str, k: int, repos: list[str] | None) -> list:
            calls.append("deep_search")
            return []

    monkeypatch.setattr("engineering_corpus._core.Engine", FakeEngine)
    queries = tmp_path / "q.toml"
    queries.write_text(
        '[[queries]]\nid = "q1"\nstratum = "how-to"\nquery = "verify signature"\nrelevant = ["github.com/o/r/a.py"]\n',
        encoding="utf-8",
    )
    base = ["record", "--queries", str(queries), "--data-dir", str(tmp_path / "index")]
    assert main([*base, "--out", str(tmp_path / "plain.json")]) == 0
    assert main([*base, "--deep", "--out", str(tmp_path / "deep.json")]) == 0
    assert calls == ["search", "deep_search"]
    assert json.loads((tmp_path / "deep.json").read_text(encoding="utf-8")) == {"q1": {"hits": []}}
