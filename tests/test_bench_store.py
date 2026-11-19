"""The benchmark's answer store: every tool's raw answer is kept under a hash of its request, and scoring
replays only what was recorded, failing closed on anything missing, corrupt or mismatched."""

import json
from pathlib import Path

import pytest

from engineering_corpus.bench import store
from engineering_corpus.bench.store import ReplayError, Store, request_key

REQUEST = {
    "tool": "sourcegraph",
    "query_id": "itsdangerous-hmac-sign-verify",
    "form": "keywords",
    "args": {"q": "hmac"},
}
ANSWER = {"results": [{"repository": "github.com/pallets/itsdangerous", "path": "src/itsdangerous/signer.py"}]}
NOW = "2026-11-04T18:00:00Z"


def test_an_answer_round_trips_under_its_request(tmp_path: Path) -> None:
    answers = Store(tmp_path)
    key = answers.put(REQUEST, ANSWER, now=NOW)
    assert answers.get(REQUEST) == ANSWER
    entry = json.loads((tmp_path / "sourcegraph" / f"{key}.json").read_text(encoding="utf-8"))
    assert entry["request"] == REQUEST
    assert entry["recorded_at"] == NOW
    assert entry["schema"] == store.SCHEMA


def test_the_key_ignores_key_order_but_not_any_value(monkeypatch: pytest.MonkeyPatch) -> None:
    reordered = {"args": {"q": "hmac"}, "form": "keywords", "query_id": REQUEST["query_id"], "tool": "sourcegraph"}
    assert request_key(reordered) == request_key(REQUEST)
    assert request_key({**REQUEST, "form": "query"}) != request_key(REQUEST)
    assert request_key({**REQUEST, "args": {"q": "hmac sign"}}) != request_key(REQUEST)
    before = request_key(REQUEST)
    monkeypatch.setattr(store, "SCHEMA", store.SCHEMA + 1)
    # A new harness schema never replays an old answer.
    assert request_key(REQUEST) != before


def test_replay_never_guesses(tmp_path: Path) -> None:
    answers = Store(tmp_path)
    with pytest.raises(ReplayError, match="missing") as missing:
        answers.get(REQUEST)
    assert missing.value.kind == "missing"
    key = answers.put(REQUEST, ANSWER, now=NOW)
    path = tmp_path / "sourcegraph" / f"{key}.json"
    entry = json.loads(path.read_text(encoding="utf-8"))

    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(ReplayError) as corrupt:
        answers.get(REQUEST)
    assert corrupt.value.kind == "corrupt"

    path.write_text(json.dumps({**entry, "response": {"results": []}}), encoding="utf-8")
    with pytest.raises(ReplayError) as edited:
        answers.get(REQUEST)
    assert edited.value.kind == "corrupt"

    path.write_text(json.dumps({**entry, "request": {**REQUEST, "form": "query"}}), encoding="utf-8")
    with pytest.raises(ReplayError) as moved:
        answers.get(REQUEST)
    assert moved.value.kind == "mismatch"


@pytest.mark.parametrize(
    "request_",
    [
        {**REQUEST, "token": "t0ken"},
        {**REQUEST, "args": {"q": "hmac", "headers": {"Authorization": "Bearer t0ken"}}},
        {**REQUEST, "args": {"api_key": "k"}},
    ],
)
def test_a_request_holding_a_credential_is_refused(tmp_path: Path, request_: dict[str, object]) -> None:
    # The key is a hash of the request, and entries may be shared: a credential must never be part of either.
    with pytest.raises(ValueError, match="credential"):
        Store(tmp_path).put(request_, ANSWER, now=NOW)
    assert list(tmp_path.rglob("*")) == []


@pytest.mark.parametrize("tool", ["", "../escape", "Sourcegraph", "a/b", None])
def test_the_tool_names_the_folder_so_it_must_be_plain(tmp_path: Path, tool: object) -> None:
    with pytest.raises(ValueError, match="tool"):
        Store(tmp_path).put({**REQUEST, "tool": tool}, ANSWER, now=NOW)


def test_writing_again_replaces_the_entry_and_leaves_no_temporary_file(tmp_path: Path) -> None:
    answers = Store(tmp_path)
    answers.put(REQUEST, ANSWER, now=NOW)
    answers.put(REQUEST, {"results": []}, now="2026-11-05T09:00:00Z")
    assert answers.get(REQUEST) == {"results": []}
    assert [path.name for path in (tmp_path / "sourcegraph").iterdir()] == [f"{request_key(REQUEST)}.json"]
