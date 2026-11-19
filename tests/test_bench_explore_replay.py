"""Replaying recorded profiles through a grouping: the map it yields must be the map the real `corpus_explore`
assembles from the same grouping, so each case runs the real tool and the replay on the same fakes and compares."""

from pathlib import Path
from typing import Any

import pytest
from mcp import Client

from engineering_corpus.bench.explore_eval import MapView, OptionView
from engineering_corpus.bench.explore_replay import replay
from engineering_corpus.bench.explore_round import ProfileRecorder, Recorded, load_recorded
from engineering_corpus.server import build_server
from test_server import COMPARE_REPOS, FakeHitPackage, FakeRepo, _compare_hit, _no_grep

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


Groups = list[tuple[list[int], list[str], list[str]]]


async def served_and_replayed(
    names: list[str],
    options: Groups,
    leads: list[list[int]] | None = None,
    catalog: list[FakeRepo] | None = None,
) -> tuple[dict[str, Any], MapView, Recorded]:
    """The real tool's structured answer for these repos and grouping, and the replay of what it gave the grouping."""
    seen: list[Any] = []

    def explore_options(profiles: list[Any], kept: list[str], lineages: list[str]) -> tuple[Groups, list[list[int]]]:
        seen.append((profiles, kept, lineages))
        return options, leads or []

    hits = [_compare_hit(repo) for repo in names]
    records = catalog if catalog is not None else [FakeRepo(repo) for repo in names]
    server = build_server(
        lambda q, k, r: hits,
        lambda: records,
        lambda repo, commit, path: ("sha", "one\ntwo\nthree\n"),
        _no_grep,
        no_match_below=0.8,
        hit_packages=lambda repo, commit, path: [FakeHitPackage(name="redis")],
        chunk_vectors=lambda repo, chunks: [[1.0, 0.0] for _ in chunks],
        explore_options=explore_options,
    )
    async with Client(server, raise_exceptions=False) as client:
        result = await client.call_tool("corpus_explore", {"question": "job queue"})
    assert not result.is_error
    profiles, kept, lineages = seen[0]
    recorded = Recorded("p", tuple(kept), tuple(profiles), tuple(lineages))
    view = replay(recorded, lambda p, n, lin: (options, leads or []))
    return result.structured_content, view, recorded


def same_map(served: dict[str, Any], replayed: MapView) -> None:
    assert replayed.status == served["status"]
    assert [list(option.repos) for option in replayed.options] == [option["repos"] for option in served["options"]]
    assert [option.backing for option in replayed.options] == [option["backing"] for option in served["options"]]
    assert replayed.total_options == served["total_options"]
    assert list(replayed.leads) == served["leads"]
    assert replayed.total_leads == served["total_leads"]


async def test_a_map_of_two_options_is_the_same_served_and_replayed():
    served, replayed, _ = await served_and_replayed(list(COMPARE_REPOS), [([0, 1], [], []), ([2, 3], [], [])])
    assert served["status"] == "ok"
    same_map(served, replayed)


async def test_one_option_is_few_options_in_both_and_leads_follow_the_left_out_groups():
    served, replayed, _ = await served_and_replayed(list(COMPARE_REPOS), [([0, 1], [], [])], leads=[[3], [2]])
    assert served["status"] == "few_options"
    assert served["leads"] == [COMPARE_REPOS[3], COMPARE_REPOS[2]]
    same_map(served, replayed)


async def test_the_cap_of_options_and_the_cut_of_leads_are_counted_the_same():
    repos = [f"github.com/o{i}/r{i}" for i in range(30)]
    options: Groups = [([2 * i, 2 * i + 1], [], []) for i in range(9)]
    leads = [[i] for i in range(18, 30)]
    served, replayed, _ = await served_and_replayed(repos, options, leads)
    assert (served["total_options"], len(served["options"])) == (9, 8)
    assert (served["total_leads"], len(served["leads"])) == (12, 10)
    same_map(served, replayed)


async def test_backing_counts_lineages_so_two_repos_of_one_owner_back_an_option_once():
    repos = ["github.com/h/one", "github.com/h/two", "github.com/i/x", "github.com/j/y"]
    served, replayed, recorded = await served_and_replayed(repos, [([0, 1], [], []), ([2, 3], [], [])])
    assert [option["backing"] for option in served["options"]] == [1, 2]
    assert recorded.lineages == ("h", "h", "i", "j")
    same_map(served, replayed)


async def test_a_fork_counts_under_the_owner_of_its_origin_in_both():
    repos = list(COMPARE_REPOS)
    catalog = [
        FakeRepo(repos[0], fork=False),
        FakeRepo(repos[1], fork=True, fork_source=repos[0]),
        FakeRepo(repos[2], fork=False),
        FakeRepo(repos[3], fork=False),
    ]
    served, replayed, recorded = await served_and_replayed(repos, [([0, 1], [], []), ([2, 3], [], [])], catalog=catalog)
    assert recorded.lineages[:2] == ("a", "a")  # b/queue is a fork of a/queue
    assert [option["backing"] for option in served["options"]] == [1, 2]
    same_map(served, replayed)


async def test_the_grouping_is_given_the_recorded_profiles_names_and_lineages_unchanged():
    _, _, recorded = await served_and_replayed(list(COMPARE_REPOS), [([0, 1], [], []), ([2, 3], [], [])])
    given: list[Any] = []

    def grouping(profiles: list[Any], names: list[str], lineages: list[str]) -> tuple[Groups, list[list[int]]]:
        given.append((profiles, names, lineages))
        return [([0, 1], [], [])], []

    view = replay(recorded, grouping)
    assert given == [(list(recorded.profiles), list(recorded.names), list(recorded.lineages))]
    assert view == MapView("few_options", (OptionView((recorded.names[0], recorded.names[1]), 2),), 1, (), 0)


async def test_profiles_survive_the_json_file_the_recorder_writes(tmp_path: Path):
    served, _, recorded = await served_and_replayed(list(COMPARE_REPOS), [([0, 1], [], []), ([2, 3], [], [])])
    recorder = ProfileRecorder(tmp_path)
    recorder.expect("p")
    recorder(list(recorded.profiles), list(recorded.names), list(recorded.lineages))
    loaded = load_recorded(tmp_path)["p"]
    assert loaded == recorded
    same_map(served, replay(loaded, lambda p, n, lin: ([([0, 1], [], []), ([2, 3], [], [])], [])))


async def test_a_grouping_that_names_a_repo_the_profiles_do_not_have_is_an_error():
    _, _, recorded = await served_and_replayed(list(COMPARE_REPOS), [([0, 1], [], [])])
    with pytest.raises(ValueError, match="member 9"):
        replay(recorded, lambda p, n, lin: ([([0, 9], [], [])], []))
