"""The late-interaction arm: LateOn-Code scores a query's candidates with MaxSim, and plugs into rerank.py
as the same `predict(pairs)` the cross-encoders offer, so score.py reads its output like every other reranker's."""

import importlib.util
from pathlib import Path

import numpy as np
import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "bakeoff" / "late.py"
spec = importlib.util.spec_from_file_location("late", SCRIPT)
assert spec and spec.loader
late = importlib.util.module_from_spec(spec)
spec.loader.exec_module(late)

ALPHABET = "abcdefgh"


def tokens(text: str) -> np.ndarray:
    """One unit vector per letter of the alphabet that the text holds, as a token-embedding matrix."""
    rows = [np.eye(len(ALPHABET), dtype=np.float32)[ALPHABET.index(c)] for c in text if c in ALPHABET]
    return np.stack(rows) if rows else np.zeros((1, len(ALPHABET)), dtype=np.float32)


class FakeLateModel:
    """encode_query / encode_document / similarity with MaxSim, as MultiVectorEncoder offers them."""

    def __init__(self) -> None:
        self.document_calls: list[dict[str, object]] = []

    def encode_query(self, inputs: str) -> np.ndarray:
        return tokens(inputs)

    def encode_document(self, inputs: list[str], **kwargs: object) -> list[np.ndarray]:
        self.document_calls.append(kwargs)
        return [tokens(text) for text in inputs]

    def similarity(self, query: np.ndarray, documents: list[np.ndarray]) -> np.ndarray:
        # MaxSim: for each query token the best document token, summed over the query's tokens.
        return np.array([[float((query @ d.T).max(axis=1).sum()) for d in documents]], dtype=np.float32)


def test_each_candidate_gets_the_maxsim_of_the_query_against_it_in_input_order() -> None:
    predict = late.late_predictor(FakeLateModel(), batch=4)
    pairs = [("abc", "xyz"), ("abc", "ab"), ("abc", "cabbage")]
    scores = predict(pairs)
    # Letters of the query found in the text: none, two, all three.
    assert scores.tolist() == [0.0, 2.0, 3.0]
    assert scores.dtype == np.float32 and scores.shape == (3,)


def test_the_batch_size_and_a_quiet_progress_bar_reach_the_encoder() -> None:
    model = FakeLateModel()
    late.late_predictor(model, batch=16)([("ab", "a"), ("ab", "b")])
    assert model.document_calls == [{"batch_size": 16, "show_progress_bar": False}]


def test_a_call_scores_one_querys_candidates_and_nothing_else() -> None:
    predict = late.late_predictor(FakeLateModel(), batch=4)
    with pytest.raises(ValueError, match="one query"):
        predict([("ab", "a"), ("cd", "c")])
    assert predict([]).shape == (0,)


def test_a_torch_like_result_is_moved_off_the_device_and_made_a_float32_array() -> None:
    class Tensorish:
        def __init__(self, values: list[list[float]]) -> None:
            self.values = values
            self.moved: list[str] = []

        def detach(self) -> "Tensorish":
            self.moved.append("detach")
            return self

        def cpu(self) -> "Tensorish":
            self.moved.append("cpu")
            return self

        def float(self) -> "Tensorish":
            self.moved.append("float")
            return self

        def numpy(self) -> np.ndarray:
            return np.array(self.values)

    result = Tensorish([[1.5, 2.5]])

    class TorchishModel(FakeLateModel):
        def similarity(self, query: object, documents: object) -> Tensorish:  # type: ignore[override]
            return result

    scores = late.late_predictor(TorchishModel(), batch=2)([("a", "a"), ("a", "b")])
    assert scores.tolist() == [1.5, 2.5] and scores.dtype == np.float32
    assert result.moved == ["detach", "cpu", "float"]
