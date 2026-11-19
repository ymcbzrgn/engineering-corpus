"""How stable is the no_strong_match line?: the harness embeds identical texts under different ONNX
Runtime settings and asks how far each vector moves. Because the engine's similarity is the dot product of two unit
vectors, a vector that moves by d moves any similarity it enters by at most d, so the measured shifts bound how far a
query's best similarity can travel against its margin to the threshold."""

import importlib.util
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "bakeoff" / "stability.py"
spec = importlib.util.spec_from_file_location("stability", SCRIPT)
assert spec and spec.loader
stability = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stability)


@dataclass
class FakeEncoding:
    ids: list[int]
    attention_mask: list[int]


class FakeTokenizer:
    """One token per character; encode_batch pads the batch to its longest, as the engine's tokenizer does."""

    def encode_batch(self, texts: list[str]) -> list[FakeEncoding]:
        width = max(len(t) for t in texts)
        return [
            FakeEncoding([ord(c) for c in t] + [0] * (width - len(t)), [1] * len(t) + [0] * (width - len(t)))
            for t in texts
        ]

    def count(self, text: str) -> int:
        return len(text)


class FakeSession:
    """A model whose vector for a text depends on the text alone, so padding and batch order must not matter."""

    def __init__(self, noise: float = 0.0) -> None:
        self.noise = noise
        self.calls: list[int] = []

    def embed_batch(self, ids: np.ndarray, mask: np.ndarray) -> np.ndarray:
        self.calls.append(len(ids))
        out = np.zeros((len(ids), 4), dtype=np.float32)
        for row, (token_ids, attention) in enumerate(zip(ids, mask, strict=True)):
            real = token_ids[attention == 1]
            out[row] = [real.sum(), len(real), real.max(), 1.0 + self.noise]
        return out / np.linalg.norm(out, axis=1, keepdims=True)


TEXTS = ["a", "bbb", "cc", "dddddd", "e", "ffff", "gg"]


@pytest.mark.parametrize("sort", ["bytes", "tokens", "none", "shuffled"])
@pytest.mark.parametrize("batch", [1, 2, 3, 8])
def test_every_order_and_batch_size_returns_the_vectors_in_input_order(sort: str, batch: int) -> None:
    reference = stability.embed(FakeSession(), FakeTokenizer(), TEXTS, batch=1, sort="none")
    got = stability.embed(FakeSession(), FakeTokenizer(), TEXTS, batch=batch, sort=sort)
    assert got.shape == (len(TEXTS), 4)
    np.testing.assert_allclose(got, reference, atol=1e-6)


def test_the_engine_order_is_longest_first_by_utf8_bytes_and_keeps_ties_in_input_order() -> None:
    texts = ["aa", "bbbb", "cc", "dddd", "e"]
    # Rust's stable sort_by_key(Reverse(len)), where str::len is bytes: the two 4-byte texts keep their order.
    assert stability.batch_order("bytes", texts, FakeTokenizer().count) == [1, 3, 0, 2, 4]
    # An accented letter is two bytes, so it outranks a longer all-ASCII text of the same character count.
    assert stability.batch_order("bytes", ["abc", "\u00e9\u00e9\u00e9"], FakeTokenizer().count) == [1, 0]
    assert stability.batch_order("none", texts, FakeTokenizer().count) == [0, 1, 2, 3, 4]
    assert stability.batch_order("tokens", ["a", "bbb", "cc"], FakeTokenizer().count) == [1, 2, 0]
    with pytest.raises(ValueError, match="unknown sort"):
        stability.batch_order("alphabetical", texts, FakeTokenizer().count)


def test_a_shuffled_order_is_a_fixed_permutation_that_is_not_the_input_order() -> None:
    # The sample is ordered by length, so "none" (arrival order) batches it exactly as the token sort does; only a
    # permutation unrelated to length shows what padding a real, unsorted arrival can cost.
    texts = [chr(97 + i) * (i + 1) for i in range(20)]
    order = stability.batch_order("shuffled", texts, FakeTokenizer().count)
    assert sorted(order) == list(range(20)) and order != list(range(20)) and order != order[::-1]
    assert order == stability.batch_order("shuffled", texts, FakeTokenizer().count)
    assert "d-sort-none" not in {c.name for c in stability.DOC_CONFIGS}
    assert any(c.sort == "shuffled" for c in stability.DOC_CONFIGS)


def test_batches_of_the_requested_size_are_what_the_model_sees() -> None:
    session = FakeSession()
    stability.embed(session, FakeTokenizer(), TEXTS, batch=3, sort="bytes")
    assert session.calls == [3, 3, 1]


def test_shift_statistics_are_l2_distances_between_unit_vectors() -> None:
    base = np.array([[1.0, 0.0], [0.0, 1.0], [1.0, 0.0]], dtype=np.float32)
    other = np.array([[1.0, 0.0], [0.0, 1.0], [0.6, 0.8]], dtype=np.float32)
    stats = stability.shift_stats(base, other)
    assert stats["max"] == pytest.approx(np.hypot(0.4, 0.8))
    assert stats["median"] == 0.0 and stats["count"] == 3
    assert stats["min_cosine"] == pytest.approx(0.6)


def test_a_query_is_provably_safe_only_when_its_margin_exceeds_every_shift_it_can_suffer() -> None:
    margins = {"on-the-line": 4.05e-5, "close": 2.2e-4, "none-gc": -3.57e-3, "far": 4.5e-2}
    verdict = stability.provably_safe(margins, query_shift=3e-5, chunk_shift=3e-5)
    assert verdict == {"safe": ["close", "far", "none-gc"], "not_provable": ["on-the-line"]}
    # A bigger shift takes more queries out of the provable set, never fewer.
    wide = stability.provably_safe(margins, query_shift=1.2e-4, chunk_shift=1.2e-4)
    assert wide["not_provable"] == ["close", "on-the-line"] and wide["safe"] == ["far", "none-gc"]


def test_the_sample_spans_the_length_distribution_and_always_holds_the_longest_chunks() -> None:
    lengths = list(range(1, 1001))
    picked = stability.stratified_sample(lengths, size=20, longest=3)
    assert len(picked) == len(set(picked)) == 20
    assert {997, 998, 999} <= set(picked)  # indexes of the three longest
    values = sorted(lengths[i] for i in picked)
    assert values[0] <= 60 and values[-1] == 1000
    assert stability.stratified_sample(lengths, size=20, longest=3) == picked  # deterministic, no seed to forget


def test_every_config_is_named_once_and_the_baselines_are_the_engines_own() -> None:
    names = [c.name for c in stability.DOC_CONFIGS]
    assert len(names) == len(set(names))
    engine = stability.DOC_CONFIGS[0]
    # embed.rs: batches of 8, longest first by UTF-8 bytes, default threads.
    assert (engine.name, engine.batch, engine.sort, engine.threads) == ("d-engine", 8, "bytes", 0)
    assert (stability.QUERY_CONFIGS[0].name, stability.QUERY_CONFIGS[0].batch) == ("q-engine", 1)


def test_the_baseline_runs_the_optimisation_level_the_engine_runs() -> None:
    # embed.rs:82 asks the ort crate for Level3, which ort 2.0.0-rc.15 maps to ORT_ENABLE_LAYOUT (3), not to
    # ORT_ENABLE_ALL (99), the Python wheel's default; "all" stays a variant to measure.
    assert stability.DOC_CONFIGS[0].opt == stability.QUERY_CONFIGS[0].opt == "layout"
    assert int(stability.OPT_LEVELS["layout"]) == 3 and int(stability.OPT_LEVELS["all"]) == 99
    assert {c.opt for c in (*stability.QUERY_CONFIGS, *stability.DOC_CONFIGS)} == set(stability.OPT_LEVELS)


def test_the_report_turns_saved_vectors_into_shifts_a_worst_case_and_a_verdict(tmp_path: Path) -> None:
    import json

    rng = np.random.default_rng(0)
    unit = lambda m: m / np.linalg.norm(m, axis=1, keepdims=True)  # noqa: E731
    queries = unit(rng.normal(size=(4, 8))).astype(np.float32)
    docs = unit(rng.normal(size=(6, 8))).astype(np.float32)
    # One query config that moves every vector a little, one that does not move them, one never run.
    np.save(tmp_path / "queries-q-engine.npy", queries)
    np.save(tmp_path / "queries-q-threads1.npy", unit(queries + 1e-4).astype(np.float32))
    np.save(tmp_path / "queries-q-engine-again.npy", queries)
    np.save(tmp_path / "docs-d-engine.npy", docs)
    np.save(tmp_path / "docs-d-batch1.npy", unit(docs + 3e-5).astype(np.float32))
    rows = [
        {"set": "gate", "id": "near", "best_similarity": 0.8298 + 4e-5},
        {"set": "gate", "id": "mid", "best_similarity": 0.8298 + 2.2e-3},
        {"set": "gate", "id": "far", "best_similarity": 0.95},
        {"set": "gate", "id": "none", "best_similarity": 0.8298 - 3.6e-3},
    ]
    h2 = tmp_path / "h2.json"
    h2.write_text(json.dumps({"summary": {"threshold": 0.8298}, "rows": rows}), encoding="utf-8")
    result = stability.report(tmp_path, h2)
    assert set(result["shifts"]) == {"q-threads1", "q-engine-again", "d-batch1"}  # configs without a file are skipped
    assert result["shifts"]["q-engine-again"]["max"] == 0.0
    assert 0 < result["worst_chunk_shift"] < 1e-3 and result["worst_query_shift"] > result["worst_chunk_shift"]
    # A margin of 4e-5 is inside the worst shift, so "near" cannot be proved safe; "far" can, even with ten times
    # the headroom.
    assert result["verdict_x1"]["not_provable"] == ["gate:near"]
    assert "gate:far" in result["verdict_x10"]["safe"] and "gate:near" in result["verdict_x10"]["not_provable"]
    assert result["queries"] == 4 and result["margins"]["smallest"][0] == pytest.approx(4e-5)


def test_a_report_without_the_chunk_stage_says_it_is_incomplete_instead_of_claiming_a_verdict(tmp_path: Path) -> None:
    import json

    rng = np.random.default_rng(1)
    queries = rng.normal(size=(3, 8))
    queries = (queries / np.linalg.norm(queries, axis=1, keepdims=True)).astype(np.float32)
    np.save(tmp_path / "queries-q-engine.npy", queries)
    np.save(tmp_path / "queries-q-engine-again.npy", queries)
    h2 = tmp_path / "h2.json"
    h2.write_text(
        json.dumps({"summary": {"threshold": 0.8298}, "rows": [{"set": "gate", "id": "far", "best_similarity": 0.95}]}),
        encoding="utf-8",
    )
    result = stability.report(tmp_path, h2)
    # No chunk config ran, so a chunk shift of 0.0 is "not measured", never "measured and zero".
    assert result["measured"] == {"queries": 1, "docs": 0}
    assert result["complete"] is False
    np.save(tmp_path / "docs-d-engine.npy", queries)
    np.save(tmp_path / "docs-d-batch1.npy", queries)
    full = stability.report(tmp_path, h2)
    assert full["measured"] == {"queries": 1, "docs": 1} and full["complete"] is True
