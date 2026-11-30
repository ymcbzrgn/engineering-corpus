"""The model choice in the credibility kit: why the engine embeds with granite-embedding-english-r2 and not with the
smaller, faster model of the same family, nor with EmbeddingGemma 2 or NightJar-CodeSearch. The figures come from the
bake-off's own reports and notes, read into four tracked sources; the tests build them from small fixtures, and the
last ones read the real kit."""

import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest

from engineering_corpus.bench.credibility import (
    SITE_NAME,
    SOURCE_DIR,
    SOURCES,
    CredibilityError,
    default_specs,
)
from engineering_corpus.bench.model_choice import (
    NOTES,
    gemma_summary,
    nightjar_summary,
    ranking_summary,
    rates_summary,
)

ROOT = Path(__file__).resolve().parents[1]
RUNS = "data/bakeoff/runs-judged"
GEMMA_LOG = "data/bakeoff/logs/eg2-score-judged.log"
ARMS = ("granite-r2", "granite-small-r2", "qwen3-0.6b", "papr-code-1-0.6b")


def report(arm: str, ndcg10: float, ndcg5: float, recall20: float, queries: int = 3, **extra: object) -> dict:
    return {
        "arm": f"{arm}+bm25-cc",
        "export": "export",
        "labels": "proof + qrels.json (median grade >= 2)",
        "chunks_per_query": 50,
        "metrics": {"recall@20": recall20, "ndcg@10": ndcg10, "ndcg@5": ndcg5, "mrr": 0.9, "hit_rate@3": 0.9},
        "first_relevant_rank": {f"q{i}": 1 for i in range(queries)},
        **extra,
    }


def ranking_root(tmp_path: Path, **change: dict) -> Path:
    folder = tmp_path / RUNS
    folder.mkdir(parents=True)
    figures = {
        "granite-r2": (0.8083, 0.7935, 0.8876),
        "granite-small-r2": (0.7808, 0.7600, 0.8911),
        "qwen3-0.6b": (0.7711, 0.7464, 0.8691),
        "papr-code-1-0.6b": (0.7813, 0.7597, 0.8748),
    }
    for arm, (n10, n5, r20) in figures.items():
        document = report(arm, n10, n5, r20)
        document.update(change.get(arm, {}))
        (folder / f"{arm}+bm25-cc.json").write_text(json.dumps(document), encoding="utf-8")
    return tmp_path


def test_the_ranking_summary_keeps_each_arms_three_figures_the_label_state_and_the_query_count(tmp_path: Path) -> None:
    document, day = ranking_summary(ranking_root(tmp_path))
    assert document["labels"] == "proof + qrels.json (median grade >= 2)"
    assert document["chunks_per_query"] == 50 and document["queries"] == 3
    assert set(document["arms"]) == set(ARMS)
    small = document["arms"]["granite-small-r2"]
    assert (small["ndcg@10"], small["ndcg@5"], small["recall@20"]) == (0.7808, 0.7600, 0.8911)
    assert small["report"] == f"{RUNS}/granite-small-r2+bm25-cc.json"
    assert small["report_sha256"] == hashlib.sha256((tmp_path / small["report"]).read_bytes()).hexdigest()
    assert day == datetime.fromtimestamp((tmp_path / small["report"]).stat().st_mtime, UTC).strftime("%Y-%m-%d")


@pytest.mark.parametrize(
    "change, why",
    [
        ({"qwen3-0.6b": {"labels": "another label file"}}, "labels"),
        ({"qwen3-0.6b": {"chunks_per_query": 100}}, "chunks"),
        ({"papr-code-1-0.6b": {"first_relevant_rank": {"q0": 1}}}, "queries"),
    ],
)
def test_arms_scored_on_different_labels_depths_or_queries_are_never_put_in_one_row_group(
    tmp_path: Path, change: dict, why: str
) -> None:
    with pytest.raises(CredibilityError, match=why):
        ranking_summary(ranking_root(tmp_path, **change))


def test_a_missing_arm_report_stops_the_ranking_summary_naming_the_file(tmp_path: Path) -> None:
    root = ranking_root(tmp_path)
    (root / RUNS / "qwen3-0.6b+bm25-cc.json").unlink()
    with pytest.raises(CredibilityError, match=r"qwen3-0\.6b"):
        ranking_summary(root)


GEMMA = """arm | dim | recall@20 | ndcg@10 | mrr | hit_rate@3 | ndcg@5 | config-docs ndcg@10 | turkish ndcg@10 | abstain auc
bm25 | - | 0.773 | 0.675 | 0.837 | 0.925 | 0.666 | 0.623 | 0.382 | 0.92
granite-r2+bm25-cc | - | 0.920 | 0.818 | 0.948 | 0.947 | 0.804 | 0.748 | 0.380 | 0.81
embeddinggemma-2+bm25-cc | - | 0.899 | 0.788 | 0.955 | 0.977 | 0.776 | 0.734 | 0.623 | 0.77
"""  # noqa: E501


def gemma_root(tmp_path: Path, text: str = GEMMA) -> Path:
    (tmp_path / GEMMA_LOG).parent.mkdir(parents=True)
    (tmp_path / GEMMA_LOG).write_text(text, encoding="utf-8")
    return tmp_path


def test_the_gemma_summary_reads_the_two_fused_rows_of_the_score_table_by_column_name(tmp_path: Path) -> None:
    document, day = gemma_summary(gemma_root(tmp_path))
    assert document["arms"]["granite-r2"] == {"recall@20": 0.920, "ndcg@10": 0.818, "turkish ndcg@10": 0.380}
    assert document["arms"]["embeddinggemma-2"] == {"recall@20": 0.899, "ndcg@10": 0.788, "turkish ndcg@10": 0.623}
    assert document["log"] == GEMMA_LOG
    assert document["log_sha256"] == hashlib.sha256((tmp_path / GEMMA_LOG).read_bytes()).hexdigest()
    assert day == datetime.fromtimestamp((tmp_path / GEMMA_LOG).stat().st_mtime, UTC).strftime("%Y-%m-%d")


@pytest.mark.parametrize(
    "text",
    [
        GEMMA.replace("embeddinggemma-2+bm25-cc", "embeddinggemma-2+bm25-rrf"),
        GEMMA.replace(" | turkish ndcg@10", ""),
        GEMMA.replace("0.899", "n/a"),
        "",
    ],
)
def test_a_score_table_without_a_fused_row_a_column_or_a_number_stops_the_gemma_summary(
    tmp_path: Path, text: str
) -> None:
    with pytest.raises(CredibilityError, match="eg2-score-judged"):
        gemma_summary(gemma_root(tmp_path, text))


PLAN = """# The bake-off
some text before

## New embedding arms (2026-11-01; merged labels and proofs, 133 gate queries, fetched at 100 chunks)
| Arm | Labels | Dense nDCG@10 | CC nDCG@10 | CC nDCG@5 | CC R@20 | CC MRR | Turkish CC nDCG@10 | Judged share of its CC top 5 |
|---|---|---|---|---|---|---|---|---|
| granite-r2 | merged | 0.751 | 0.808 | 0.793 | 0.893 | 0.948 | 0.378 | 77% |
| nightjar-codesearch | merged | 0.613 | 0.737 | 0.725 | 0.843 | 0.902 | 0.330 | 68% |
| granite-r2 | proofs only | 0.712 | 0.671 | 0.641 | 0.903 | 0.635 | 0.235 | all |
| nightjar-codesearch | proofs only | 0.590 | 0.625 | 0.595 | 0.896 | 0.586 | 0.146 | all |

- **NightJar is out.** Merged labels undercount it. Its one strength: 13.7 chunks/s and 14 ms per query on MPS, and dense abstention AUC 0.98 against 0.95.

- **CPU embedding rates on a quiet CPU (2026-10-30 21:00; PyTorch fp32, batch 8, the 256-chunk sample, up to 2,048 tokens; same runner):**

  | Arm | Chunks/s | Peak memory | 300k chunks (about 300 starred repos) |
  |---|---|---|---|
  | granite-small-r2 (384 dims) | 6.67 | 1.2 GB | about 12.5 h |
  | granite-r2 (768 dims) | 2.59 | 1.6 GB | about 32 h |
  | jina-v2-code (768 dims) | 2.72 | 5.2 GB | about 31 h |
"""  # noqa: E501


def plan_root(tmp_path: Path, text: str = PLAN) -> Path:
    """A repository folder holding the notes excerpt where the repository tracks it."""
    engine = tmp_path / "engine"
    engine.mkdir(parents=True)
    notes = engine / NOTES
    notes.parent.mkdir(parents=True, exist_ok=True)
    notes.write_text(text, encoding="utf-8")
    return engine


def test_the_nightjar_summary_reads_both_label_states_the_judged_share_and_the_speed_and_abstention_it_wins(
    tmp_path: Path,
) -> None:
    document, day = nightjar_summary(plan_root(tmp_path))
    assert day == "2026-11-01"
    assert (document["queries"], document["chunks_fetched"]) == (133, 100)
    merged, proofs = document["merged"], document["proofs_only"]
    assert merged["nightjar-codesearch"] == {
        "ndcg@10": 0.737, "ndcg@5": 0.725, "recall@20": 0.843, "turkish ndcg@10": 0.330, "judged_share_top5": 0.68,
    }  # fmt: skip
    assert merged["granite-r2"]["ndcg@10"] == 0.808 and merged["granite-r2"]["recall@20"] == 0.893
    assert merged["granite-r2"]["judged_share_top5"] == 0.77
    assert proofs["nightjar-codesearch"]["ndcg@10"] == 0.625 and proofs["granite-r2"]["ndcg@10"] == 0.671
    assert proofs["nightjar-codesearch"]["judged_share_top5"] == 1.0
    assert document["nightjar_wins"] == {
        "mps_chunks_per_s": 13.7, "mps_ms_per_query": 14, "abstention_auc": 0.98, "granite_r2_abstention_auc": 0.95,
    }  # fmt: skip


def test_a_summary_of_the_notes_records_where_it_came_from_by_the_digest_of_the_lines_it_read(tmp_path: Path) -> None:
    root = plan_root(tmp_path)
    document, _ = nightjar_summary(root)
    lines = PLAN.splitlines()
    first = next(i for i, line in enumerate(lines, 1) if line.startswith("| granite-r2 | merged"))
    last = next(i for i, line in enumerate(lines, 1) if "Its one strength" in line)
    assert document["notes"]["file"] == NOTES == "eval/benchmark/model-choice-notes.md"
    assert document["notes"]["lines"] == f"{first}-{last}"
    assert document["notes"]["lines_sha256"] == hashlib.sha256("\n".join(lines[first - 1 : last]).encode()).hexdigest()
    again, _ = nightjar_summary(plan_root(tmp_path / "other", PLAN.replace("some text before", "other words before")))
    assert again["notes"]["lines_sha256"] == document["notes"]["lines_sha256"], "the digest is of the lines read only"


@pytest.mark.parametrize(
    "text, why",
    [
        (
            PLAN.replace("| nightjar-codesearch | merged |", "| nightjar-codesearch | merged-ish |"),
            "nightjar-codesearch",
        ),
        (PLAN.replace("## New embedding arms", "## Other arms"), "New embedding arms"),
        (PLAN.replace("Its one strength", "Its single strength"), "one strength"),
        (PLAN.replace("| 68% |", "| unknown |"), "judged share"),
    ],
)
def test_a_notes_file_that_does_not_say_what_the_summary_needs_stops_it_naming_what_is_missing(
    tmp_path: Path, text: str, why: str
) -> None:
    with pytest.raises(CredibilityError, match=why):
        nightjar_summary(plan_root(tmp_path, text))


def test_a_missing_notes_file_stops_the_summary_and_says_where_it_looks(tmp_path: Path) -> None:
    with pytest.raises(CredibilityError, match=r"model-choice-notes\.md"):
        rates_summary(tmp_path)


def test_the_rates_summary_reads_the_runtime_the_sample_and_the_two_models_rates(tmp_path: Path) -> None:
    document, day = rates_summary(plan_root(tmp_path))
    assert day == "2026-10-30"
    assert (document["runtime"], document["batch"], document["sample_chunks"], document["max_tokens"]) == (
        "PyTorch fp32", 8, 256, 2048,
    )  # fmt: skip
    assert document["arms"] == {
        "granite-small-r2": {"dims": 384, "chunks_per_s": 6.67},
        "granite-r2": {"dims": 768, "chunks_per_s": 2.59},
    }
    assert document["notes"]["lines"].split("-")[0].isdigit()


@pytest.mark.parametrize(
    "text, why",
    [
        (PLAN.replace("| granite-r2 (768 dims) | 2.59 |", "| granite-r2 (768 dims) | slow |"), "granite-r2"),
        (PLAN.replace("PyTorch fp32, batch 8", "ONNX, batch 8"), "PyTorch"),
        (PLAN.replace("CPU embedding rates", "Embedding rates"), "CPU embedding rates"),
    ],
)
def test_a_rates_table_without_its_runtime_or_a_number_stops_the_summary(tmp_path: Path, text: str, why: str) -> None:
    with pytest.raises(CredibilityError, match=why):
        rates_summary(plan_root(tmp_path, text))


# ---- the real kit -------------------------------------------------------------------------------------------------

KIT = json.loads((ROOT / "eval" / "benchmark" / "credibility.json").read_text(encoding="utf-8"))
HEADLINES = {h["id"]: h for h in KIT["headlines"]}
CHOICE = ("model-choice-ranking", "model-choice-gemma", "model-choice-nightjar", "model-choice-cpu-rates")


def numbers(headline: str) -> dict[str, float]:
    return {m["name"]: m["value"] for m in HEADLINES[headline]["metrics"]} | {
        d["name"]: d["value"] for d in HEADLINES[headline]["derived"]
    }


def test_the_four_model_choice_headlines_are_in_the_default_kit_and_each_source_is_listed() -> None:
    ids = [spec.id for spec in default_specs()]
    assert all(i in ids for i in CHOICE)
    listed = {source.name for source in SOURCES}
    assert {f"{i}.json" for i in CHOICE} <= listed
    for spec in default_specs():
        if spec.id in CHOICE:
            assert spec.metrics and {m.path for m in spec.metrics} == {f"{SOURCE_DIR}/{spec.id}.json"}, spec.id


def test_the_published_ranking_numbers_are_the_judged_reports_figures_for_the_two_granite_models() -> None:
    n = numbers("model-choice-ranking")
    ours = "granite-embedding-english-r2 (the engine's model)"
    small = "granite-embedding-small-english-r2"
    assert round(n[f"{ours}: nDCG@10"], 3) == 0.808 and round(n[f"{small}: nDCG@10"], 3) == 0.781
    assert round(n[f"{ours}: nDCG@5"], 3) == 0.793 and round(n[f"{small}: nDCG@5"], 3) == 0.760
    assert round(n[f"{ours}: Recall@20"], 3) == 0.888 and round(n[f"{small}: Recall@20"], 3) == 0.891
    assert round(n["Qwen3-Embedding-0.6B: nDCG@10"], 3) == 0.771
    assert round(n["papr-embed-code-1-0.6b: nDCG@10"], 3) == 0.781
    assert n[f"{small}: nDCG@10"] < n[f"{ours}: nDCG@10"] and n[f"{small}: Recall@20"] > n[f"{ours}: Recall@20"]


def test_the_cpu_rate_ratio_is_derived_from_the_two_rates_and_not_typed() -> None:
    headline = HEADLINES["model-choice-cpu-rates"]
    ratio = next(d for d in headline["derived"] if d["formula"] == "ratio")
    inputs = {m["name"]: m["value"] for m in headline["metrics"]}
    base, new = ratio["inputs"]
    assert ratio["value"] == pytest.approx(inputs[new] / inputs[base])
    assert ratio["shown"] == "2.6x" and sorted(inputs[name] for name in ratio["inputs"]) == [2.59, 6.67]


def test_every_caveat_names_its_label_state_and_the_ones_that_cut_against_the_choice_say_so() -> None:
    caveat = {i: HEADLINES[i]["caveat"] for i in CHOICE}
    assert "124 queries" in caveat["model-choice-ranking"] and "not the benchmark's" in caveat["model-choice-ranking"]
    assert numbers("model-choice-ranking")["queries scored"] == 133, (
        "the query count is a number of the headline, not typed"
    )
    assert "slightly higher" in caveat["model-choice-ranking"] and "no judge graded" in caveat["model-choice-ranking"]
    assert "judged labels" in caveat["model-choice-gemma"] and "Turkish" in caveat["model-choice-gemma"]
    assert "ahead" in caveat["model-choice-gemma"], "EmbeddingGemma 2's lead on the Turkish queries is said"
    assert "merged labels" in caveat["model-choice-nightjar"] and "graded" in caveat["model-choice-nightjar"]
    assert "faster" in caveat["model-choice-nightjar"] and "abstains" in caveat["model-choice-nightjar"]
    rates = caveat["model-choice-cpu-rates"]
    assert "PyTorch" in rates and "ONNX" in rates and "no number here says how long" in rates
    assert "once" in rates and "log" in rates, "measured once, and the run's own log was not kept"


def test_the_gemma_and_nightjar_numbers_keep_the_turkish_stratum_and_the_speed_where_they_lead() -> None:
    gemma = numbers("model-choice-gemma")
    assert (
        gemma["EmbeddingGemma 2: Turkish queries nDCG@10"]
        > gemma["granite-embedding-english-r2: Turkish queries nDCG@10"]
    )
    assert gemma["EmbeddingGemma 2: nDCG@10"] < gemma["granite-embedding-english-r2: nDCG@10"]
    assert gemma["EmbeddingGemma 2: Recall@20"] < gemma["granite-embedding-english-r2: Recall@20"]
    nightjar = numbers("model-choice-nightjar")
    assert nightjar["NightJar-CodeSearch: nDCG@10"] < nightjar["granite-embedding-english-r2: nDCG@10"]
    assert (
        nightjar["NightJar-CodeSearch: nDCG@10 on the hand-read proofs alone"]
        < nightjar["granite-embedding-english-r2: nDCG@10 on the hand-read proofs alone"]
    )
    assert nightjar["NightJar-CodeSearch: embedding speed on MPS (chunks/s)"] == 13.7


def test_statuses_follow_provenance_reports_are_final_and_figures_only_the_notes_hold_are_interim() -> None:
    assert HEADLINES["model-choice-ranking"]["status"] == "final"
    assert HEADLINES["model-choice-gemma"]["status"] == "final"
    assert HEADLINES["model-choice-nightjar"]["status"] == "interim"
    assert HEADLINES["model-choice-cpu-rates"]["status"] == "interim"
    site = json.loads((ROOT / "eval" / "benchmark" / SITE_NAME).read_text(encoding="utf-8"))
    shown = {n["headline"] for n in site["numbers"].values()}
    assert {"model-choice-ranking", "model-choice-gemma"} <= shown
    assert not shown & {"model-choice-nightjar", "model-choice-cpu-rates"}, "interim and not on the site's list"


def test_the_model_choice_text_names_the_models_by_their_published_names_and_no_brief_or_decision() -> None:
    text = json.dumps([HEADLINES[i] for i in CHOICE], ensure_ascii=False)
    assert "granite-embedding-small-english-r2" in text and "granite-embedding-small-r2" not in text
    assert not re.search(r"\b[EHOW]\d{1,2}[a-z]?\b|\bD-\d{3}\b|\bPM\b", text)
    for name in ("google/embeddinggemma-2", "Shuu12121/NightJar-CodeSearch-Embedding"):
        assert name in text, name


def test_the_notes_the_kit_reads_are_a_file_of_this_repository_and_no_tracked_source_names_a_private_file() -> None:
    assert (ROOT / NOTES).is_file() and not NOTES.startswith(("..", "/"))
    origins = {source.name: source.origin for source in SOURCES}
    assert origins["model-choice-nightjar.json"] == NOTES == origins["model-choice-cpu-rates.json"]
    for name in (*(f"{i}.json" for i in CHOICE), "manifest.json"):
        text = (ROOT / SOURCE_DIR / name).read_text(encoding="utf-8")
        assert "docs/plans" not in text and "../" not in text, name
    assert "docs/plans" not in (ROOT / NOTES).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("build", "name"),
    [(nightjar_summary, "model-choice-nightjar.json"), (rates_summary, "model-choice-cpu-rates.json")],
)
def test_the_tracked_notes_give_the_two_notes_sources_their_figures_and_their_line_digests(build, name: str) -> None:
    fresh, _ = build(ROOT)
    tracked = json.loads((ROOT / SOURCE_DIR / name).read_text(encoding="utf-8"))
    assert fresh == tracked
    assert tracked["notes"]["file"] == NOTES


@pytest.mark.skipif(not (ROOT / RUNS).is_dir(), reason="no bake-off reports here")
def test_where_the_bakeoff_reports_are_here_the_tracked_ranking_source_is_what_they_say() -> None:
    fresh, _ = ranking_summary(ROOT)
    tracked = json.loads((ROOT / SOURCE_DIR / "model-choice-ranking.json").read_text(encoding="utf-8"))
    assert fresh == tracked
