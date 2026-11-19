"""The late-interaction reranker arm: LateOn-Code scores a query's candidates with MaxSim.

rerank.py scores `(query, text)` pairs through a `predict(pairs)` function and writes one JSON file that score.py reads
with `--rerank`; this adds the late-interaction scorer behind the same function, so the output has the cross-encoders'
shape and nothing downstream changes.

The model is loaded by sentence-transformers 6's `MultiVectorEncoder`, which reads PyLate checkpoints itself (it maps
`pylate.models.Dense.Dense` to its own Dense layer and takes the query and document prefixes, lengths and skip list from
the checkpoint's config), so PyLate is not installed. Scores are the MaxSim of the query's token vectors against each
candidate's: for every query token the best document token, summed (the model card's `similarity`). Each call encodes
the candidates afresh, as a cross-encoder reads them afresh, so the per-query latency is what a server without
precomputed token vectors would wait.
"""

from collections.abc import Callable, Sequence
from typing import Any, Protocol

import numpy as np

Pair = tuple[str, str]


class LateModel(Protocol):
    """The parts of `sentence_transformers.MultiVectorEncoder` this arm uses."""

    def encode_query(self, inputs: str, **kwargs: Any) -> Any: ...

    def encode_document(self, inputs: Sequence[str], **kwargs: Any) -> Any: ...

    def similarity(self, embeddings1: Any, embeddings2: Any) -> Any: ...


def _to_numpy(scores: Any) -> np.ndarray:
    """A float32 array from a torch tensor (whatever device it lives on) or from an array."""
    if hasattr(scores, "detach"):
        scores = scores.detach().cpu().float().numpy()
    return np.asarray(scores, dtype=np.float32)


def late_predictor(model: LateModel, batch: int) -> Callable[[list[Pair]], np.ndarray]:
    """`predict(pairs)` for one query's candidates: one MaxSim score per pair, in order."""

    def predict(pairs: list[Pair]) -> np.ndarray:
        if not pairs:
            return np.zeros(0, dtype=np.float32)
        queries = {query for query, _ in pairs}
        if len(queries) != 1:
            raise ValueError("late interaction scores one query's candidates per call")
        [query] = queries
        documents = model.encode_document([text for _, text in pairs], batch_size=batch, show_progress_bar=False)
        return _to_numpy(model.similarity(model.encode_query(query), documents)).reshape(-1)

    return predict
