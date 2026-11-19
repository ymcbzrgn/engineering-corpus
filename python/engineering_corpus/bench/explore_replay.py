"""Replay recorded profiles through a grouping and read the map `corpus_explore` would have served.

The tool's body assembles its answer from the grouping: it shows at most EXPLORE_MAX_OPTIONS options and
EXPLORE_LEADS leads, counts the options and leads before the cut, counts `backing` in distinct lineages (an owner, or
for a fork the owner of its origin), and says `ok` from two options on. This repeats exactly that part, on the
fields the scorer reads (`explore_eval.MapView`), so a cut-off or weight can be swept over recorded profiles with no
model. `tests/test_bench_explore_replay.py` runs the real
tool and this on the same fakes and compares, so the two cannot drift apart unnoticed.
"""

from engineering_corpus.bench.explore_eval import MapView, OptionView
from engineering_corpus.bench.explore_round import Recorded
from engineering_corpus.server import (
    EXPLORE_LEADS,
    EXPLORE_MAX_OPTIONS,
    EXPLORE_MIN_OPTIONS,
    ExploreOptionsFn,
)


def replay(recorded: Recorded, grouping: ExploreOptionsFn) -> MapView:
    """The map `grouping` makes of one problem's recorded profiles."""
    names = list(recorded.names)
    lineages = list(recorded.lineages)
    grouped, left_out = grouping(list(recorded.profiles), names, lineages)

    def repos_of(members: list[int]) -> list[str]:
        for member in members:
            if not 0 <= member < len(names):
                raise ValueError(f"{recorded.problem}: the grouping names member {member} of {len(names)} repos")
        return [names[member] for member in members]

    options = tuple(
        OptionView(tuple(repos_of(members)), len({lineages[member] for member in members}))
        for members, _, _ in grouped[:EXPLORE_MAX_OPTIONS]
    )
    every_lead = [repo for members in left_out for repo in repos_of(members)]
    return MapView(
        status="ok" if len(grouped) >= EXPLORE_MIN_OPTIONS else "few_options",
        options=options,
        total_options=len(grouped),
        leads=tuple(every_lead[:EXPLORE_LEADS]),
        total_leads=len(every_lead),
    )
