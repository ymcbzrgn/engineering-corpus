"""The explore half of the judge round: the requests, the no-answer controls, and the recorder that keeps what
the grouping would be given. Nothing here loads a model: the engine is faked."""

import json
from pathlib import Path

import pytest

from engineering_corpus.bench.explore_round import (
    EXPLORE,
    Expecting,
    ProfileRecorder,
    Recorded,
    controls,
    explore_request,
    load_recorded,
    questions,
)

ROOT = Path(__file__).resolve().parents[1]
NOANSWER = ROOT / "eval" / "bakeoff_noanswer.toml"
PROFILES = [
    (0.91, [[1.0, 0.0], [0.5, 0.5]], ["redis", "celery"], ["enqueue a job", "worker loop"]),
    (0.85, [[0.0, 1.0]], [], []),
]
NAMES = ["github.com/a/queue", "github.com/b/cron"]
LINEAGES = ["a", "b"]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def test_the_explore_request_names_the_tool_the_problem_and_the_question():
    request = explore_request("cmp-x", "retry with backoff")
    assert request == {
        "tool": EXPLORE,
        "query_id": "cmp-x",
        "form": "question",
        "args": {"question": "retry with backoff"},
    }
    assert EXPLORE == "engineering-corpus-explore"


def test_the_controls_are_the_no_answer_queries_as_id_and_question():
    found = controls(NOANSWER)
    assert len(found) >= 5
    assert all(pid.startswith("none-") and question for pid, question in found)
    assert len({pid for pid, _ in found}) == len(found)


def test_the_recorder_keeps_the_profiles_with_their_repos_and_returns_no_groups(tmp_path: Path):
    recorder = ProfileRecorder(tmp_path)
    recorder.expect("cmp-queue")
    assert recorder(PROFILES, NAMES, LINEAGES) == ([], [])
    kept = load_recorded(tmp_path)
    assert set(kept) == {"cmp-queue"}
    assert kept["cmp-queue"] == Recorded("cmp-queue", tuple(NAMES), tuple(PROFILES), tuple(LINEAGES))
    assert recorder.has("cmp-queue") and not recorder.has("cmp-other")


def test_the_file_is_plain_json_a_reader_without_this_code_can_use(tmp_path: Path):
    recorder = ProfileRecorder(tmp_path)
    recorder.expect("cmp-queue")
    recorder(PROFILES, NAMES, LINEAGES)
    data = json.loads((tmp_path / "cmp-queue.json").read_text(encoding="utf-8"))
    assert data["names"] == NAMES
    assert data["lineages"] == LINEAGES
    assert data["profiles"][0] == {
        "relevance": 0.91,
        "vectors": [[1.0, 0.0], [0.5, 0.5]],
        "packages": ["redis", "celery"],
        "texts": ["enqueue a job", "worker loop"],
    }


def test_a_profile_arriving_before_a_problem_is_expected_is_an_error_not_a_lost_file(tmp_path: Path):
    with pytest.raises(RuntimeError, match="expect"):
        ProfileRecorder(tmp_path)(PROFILES, NAMES, LINEAGES)


def test_names_and_profiles_must_pair_up(tmp_path: Path):
    recorder = ProfileRecorder(tmp_path)
    recorder.expect("cmp-queue")
    with pytest.raises(ValueError, match="profiles"):
        recorder(PROFILES, NAMES[:1], LINEAGES[:1])


def test_the_recorder_lists_the_problems_it_holds_profiles_for(tmp_path: Path):
    recorder = ProfileRecorder(tmp_path)
    assert recorder.kept() == []
    for problem in ("cmp-b", "cmp-a"):
        recorder.expect(problem)
        recorder(PROFILES, NAMES, LINEAGES)
    assert recorder.kept() == ["cmp-a", "cmp-b"]


def test_asking_a_problem_again_forgets_the_old_profiles(tmp_path: Path):
    recorder = ProfileRecorder(tmp_path)
    recorder.expect("cmp-queue")
    recorder(PROFILES, NAMES, LINEAGES)
    recorder.expect("cmp-queue")
    assert not recorder.has("cmp-queue")
    assert load_recorded(tmp_path) == {}


def test_a_problem_id_that_is_not_a_plain_slug_is_refused_before_it_names_a_file(tmp_path: Path):
    for bad in ("../escape", "a/b", "", "Upper", ".hidden"):
        with pytest.raises(ValueError, match="problem id"):
            ProfileRecorder(tmp_path).expect(bad)


def test_a_folder_that_does_not_exist_holds_no_profiles_and_a_broken_file_is_named(tmp_path: Path):
    assert load_recorded(tmp_path / "absent") == {}
    (tmp_path / "cmp-bad.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(ValueError, match=r"cmp-bad\.json"):
        load_recorded(tmp_path)
    (tmp_path / "cmp-bad.json").write_text(
        json.dumps({"names": ["a"], "lineages": ["a"], "profiles": []}), encoding="utf-8"
    )
    with pytest.raises(ValueError, match=r"cmp-bad\.json"):
        load_recorded(tmp_path)


def test_two_problems_may_not_share_a_question_or_a_profile_could_not_be_filed():
    assert questions([("a", "one"), ("b", "two")]) == {"one": "a", "two": "b"}
    with pytest.raises(ValueError, match="same question"):
        questions([("a", "one"), ("b", "one")])


class FakeTool:
    def __init__(self, recorder: ProfileRecorder) -> None:
        self.recorder = recorder
        self.calls: list[object] = []

    async def call(self, arguments):
        self.calls.append(dict(arguments))
        self.recorder(PROFILES, NAMES, LINEAGES)
        return {"is_error": False}


@pytest.mark.anyio
async def test_the_tool_is_told_which_problem_each_question_is_for_so_its_profiles_are_filed_under_it(tmp_path: Path):
    recorder = ProfileRecorder(tmp_path)
    inner = FakeTool(recorder)
    tool = Expecting(inner, recorder, {"retry": "cmp-retry", "queue": "cmp-queue"})
    await tool.call({"question": "queue"})
    await tool.call({"question": "retry"})
    assert set(load_recorded(tmp_path)) == {"cmp-queue", "cmp-retry"}
    assert [call["question"] for call in inner.calls] == ["queue", "retry"]
    with pytest.raises(KeyError, match="stranger"):
        await tool.call({"question": "stranger"})
