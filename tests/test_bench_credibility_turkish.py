"""The Turkish-as-written headline of the credibility kit (O33): the nine Turkish queries of track A asked as written
and as their English translations, one source built from four reports, the judge-free numbers first."""

import json
import os
from pathlib import Path

import pytest

from engineering_corpus.bench import credibility
from engineering_corpus.bench.credibility import (
    SITE_INTERIM,
    SOURCE_DIR,
    CredibilityError,
    HeadlineSpec,
    Source,
    _turkish_summary,
    default_specs,
)

ROOT = Path(__file__).resolve().parents[1]
REPORTS = "data/bench/reports"
ARMS = {"tr": "as_written", "en": "translated"}
# The judged run and the proof-only replay of each arm, as `corpus bench` writes them.
FIGURES = {
    ("tr", "judged"): ({"recall@20": 0.587, "ndcg@10": 0.493, "mrr": 0.677}, 0.53),
    ("tr", "proof"): ({"recall@20": 0.611, "ndcg@10": 0.463, "mrr": 0.42}, 0.93),
    ("en", "judged"): ({"recall@20": 0.97, "ndcg@10": 0.908, "mrr": 1.0}, 0.1),
    ("en", "proof"): ({"recall@20": 0.944, "ndcg@10": 0.694, "mrr": 0.618}, 0.9),
}


def report(metrics: dict[str, float], unjudged: float, **changes: object) -> dict[str, object]:
    tool = {
        "tool": "engineering-corpus",
        "queries": 9,
        "answered": 9,
        "errors": 0,
        "metrics": metrics,
        "unjudged_at_10": unjudged,
        "latency_p50_ms": 300.0,
        "latency_p95_ms": 2000.0,
        "failed": [],
        "answer_tokens_mean": 9000.0,
        "tokens_per_relevant_hit": 12345.0,
    }
    return {"tools": [{**tool, **changes}]}


def name(arm: str, kind: str) -> str:
    return f"{REPORTS}/o33c-{arm}.json" if kind == "judged" else f"{REPORTS}/o33c-{arm}-proof.json"


def write_reports(root: Path, **changes: dict[tuple[str, str], object]) -> Path:
    for (arm, kind), (metrics, unjudged) in FIGURES.items():
        path = root / name(arm, kind)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report(metrics, unjudged, **changes.get(f"{arm}-{kind}", {}))), encoding="utf-8")
    return root


def test_the_source_keeps_the_proof_numbers_apart_from_the_judged_ones_and_takes_the_ungraded_share_from_the_judged_run(
    tmp_path: Path,
) -> None:
    document, _ = _turkish_summary(write_reports(tmp_path))
    assert document["queries"] == 9
    for arm, key in ARMS.items():
        proof, _ = FIGURES[(arm, "proof")]
        judged, share = FIGURES[(arm, "judged")]
        assert document[key]["proof"] == proof
        assert document[key]["judged"] == {**judged, "unjudged_at_10": share}
    # The replay without grades counts every file but a proof file as ungraded: 0.93 and 0.90 are not a finding, and
    # neither are its tokens per relevant hit, so none of them is in the file.
    assert "0.93" not in json.dumps(document) and "12345" not in json.dumps(document)


def test_the_source_holds_figures_only_and_no_text_of_a_repository_or_a_path(tmp_path: Path) -> None:
    document, _ = _turkish_summary(write_reports(tmp_path))

    def leaves(value: object) -> list[object]:
        return [leaf for item in value.values() for leaf in leaves(item)] if isinstance(value, dict) else [value]

    assert all(isinstance(leaf, int | float) for leaf in leaves(document))


def test_its_day_is_the_day_of_the_judged_run_of_the_translated_queries_or_the_turkish_ones_whichever_is_later(
    tmp_path: Path,
) -> None:
    root = write_reports(tmp_path)
    older, newer = 1_763_000_000, 1_764_000_000  # 2025-11-13 and 2025-11-24 (UTC)
    os.utime(root / name("tr", "judged"), (newer, newer))
    os.utime(root / name("en", "judged"), (older, older))
    assert _turkish_summary(root)[1] == "2025-11-24"
    os.utime(root / name("tr", "judged"), (older, older))
    os.utime(root / name("en", "judged"), (newer, newer))
    assert _turkish_summary(root)[1] == "2025-11-24"


def test_two_files_that_look_swapped_are_refused(tmp_path: Path) -> None:
    root = write_reports(tmp_path)
    proof = (root / name("tr", "proof")).read_text(encoding="utf-8")
    judged = (root / name("tr", "judged")).read_text(encoding="utf-8")
    (root / name("tr", "judged")).write_text(proof, encoding="utf-8")
    (root / name("tr", "proof")).write_text(judged, encoding="utf-8")
    with pytest.raises(CredibilityError, match=r"o33c-tr.*swapped"):
        _turkish_summary(root)


@pytest.mark.parametrize(
    ("changes", "words"),
    [
        ({"tr-judged": {"errors": 1}}, "error"),
        ({"en-proof": {"answered": 8}}, "answered"),
        ({"en-judged": {"queries": 8, "answered": 8}}, "same number of queries"),
        ({"tr-proof": {"tool": "github"}}, "engineering-corpus"),
    ],
)
def test_a_run_with_errors_or_missing_answers_or_another_query_count_or_another_tool_is_refused(
    tmp_path: Path, changes: dict[str, dict[str, object]], words: str
) -> None:
    with pytest.raises(CredibilityError, match=words):
        _turkish_summary(write_reports(tmp_path, **changes))


def test_a_report_without_its_metrics_or_ungraded_share_is_named(tmp_path: Path) -> None:
    root = write_reports(tmp_path)
    path = root / name("en", "judged")
    document = json.loads(path.read_text(encoding="utf-8"))
    del document["tools"][0]["metrics"], document["tools"][0]["unjudged_at_10"]
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(CredibilityError, match=r"o33c-en\.json: .* no metrics, unjudged_at_10"):
        _turkish_summary(root)


def test_a_missing_report_is_named(tmp_path: Path) -> None:
    root = write_reports(tmp_path)
    (root / name("en", "proof")).unlink()
    with pytest.raises(CredibilityError, match=r"o33c-en-proof\.json: not found"):
        _turkish_summary(root)


def spec() -> HeadlineSpec:
    return next(s for s in default_specs() if s.id == "turkish-as-written")


def test_the_headline_is_final_reads_its_one_source_and_leads_with_the_numbers_no_judge_made() -> None:
    headline = spec()
    assert headline.status == "final" and headline.model == ""
    assert {m.path for m in headline.metrics} == {f"{SOURCE_DIR}/turkish-as-written.json"}
    names = [m.name for m in headline.metrics]
    proof = [i for i, n in enumerate(names) if "proof files only" in n]
    judged = [i for i, n in enumerate(names) if "judged labels" in n]
    assert len(proof) == 6 and len(judged) == 6 and max(proof) < min(judged)
    assert names[: len(proof)] == [
        f"{arm}, proof files only: {metric}"
        for arm in ("as written", "translated")
        for metric in ("recall@20", "ndcg@10", "mrr")
    ]
    assert "queries asked" in names and "as written: unjudged@10" in names and "translated: unjudged@10" in names


def test_its_caveat_says_nine_queries_a_sample_an_upper_estimate_and_that_no_judge_graded_the_turkish_files() -> None:
    caveat = spec().caveat
    for words in (
        "nine queries",
        "sample, not a rate",
        "upper estimate",
        "no judge",
        "proof files",
        "same index",
    ):
        assert words in caveat, words
    assert "interval" in caveat  # it says none is shown, so nobody adds one


def test_its_build_note_is_the_tracked_file_the_latency_headline_uses_the_same_way() -> None:
    headline = spec()
    note = json.loads((ROOT / headline.caveat_note).read_text(encoding="utf-8"))
    assert note["schema"] == 1 and note["note"].endswith(".") and note["note"] == note["note"].strip()
    # What was run, exactly: not the released wheel, and no claim that the walk changes of the day make no difference.
    assert "not the released wheel" in note["note"] and "2026-11-26" in note["note"] and "CPU only" in note["note"]
    assert "0.1.0" not in note["note"]


def test_the_source_is_registered_with_its_four_reports_and_nothing_else_reads_it() -> None:
    source = next(s for s in credibility.SOURCES if s.name == "turkish-as-written.json")
    assert isinstance(source, Source) and source.build is _turkish_summary
    assert source.origin == name("tr", "judged")
    assert "turkish-as-written" not in SITE_INTERIM  # final: the site gets the whole headline


def test_the_published_kit_carries_the_numbers_of_the_run_of_2026_11_26() -> None:
    kit = json.loads((ROOT / "eval/benchmark/credibility.json").read_text(encoding="utf-8"))
    headline = next(h for h in kit["headlines"] if h["id"] == "turkish-as-written")
    shown = {m["key"]: m["shown"] for m in headline["metrics"]}
    assert shown["as-written-proof-files-only-recall-20"] == "0.611"
    assert shown["translated-proof-files-only-recall-20"] == "0.944"
    assert shown["as-written-proof-files-only-ndcg-10"] == "0.463"
    assert shown["translated-proof-files-only-ndcg-10"] == "0.694"
    assert shown["as-written-judged-labels-recall-20"] == "0.587"
    assert shown["as-written-unjudged-10"] == "53.3%" and shown["translated-unjudged-10"] == "10.0%"
    assert shown["queries-asked"] == "9"
