"""The second-judge round of the first held-out set: what the judge runs and the agreement figures read.

A judge's reply is its grades: `parse_grades` reads one grade per pair out of the reply, exactly, or refuses it with
the reason.
"""

import hashlib
import random
import re
from collections.abc import Collection, Iterable, Mapping
from statistics import median
from typing import Any

_LINE = re.compile(r"^(?P<pair>p[0-9a-f]{10})\s+(?P<grade>\S+)\s*$")
GRADES = frozenset("0123")
RELEVANT = 2  # a file graded 2 or 3 is relevant (`bench.score.RELEVANT_GRADE`)
AUDIT_PERCENT = 10  # `bakeoff/judge.py`'s fixed sample: a pair whose id, read as hex, is below 10 modulo 100
BOOTSTRAP_DRAWS = 2000  # the resamples of an interval, and the seed that makes a rerun print the same numbers
BOOTSTRAP_SEED = 7


class JudgeError(ValueError):
    """A judge's reply or a set of grades that cannot be used; the message says why."""


def parse_grades(reply: str, ids: Collection[str]) -> dict[str, int]:
    """The grades in a judge's reply, one `<pair id> <grade 0-3>` line per pair of the batch `ids`. Lines that do not
    start with a pair id (prose, code fences, blank lines) are ignored; a line that starts with one must carry a whole
    grade from 0 to 3, and every pair of the batch must be there once and no other."""
    grades: dict[str, int] = {}
    for raw in reply.splitlines():
        found = _LINE.match(raw.strip())
        if found is None:
            continue
        pair, grade = found["pair"], found["grade"]
        if grade not in GRADES:
            raise JudgeError(f"{pair} has the grade {grade!r}, not a whole number from 0 to 3")
        if pair in grades:
            raise JudgeError(f"{pair} is graded twice")
        if pair not in ids:
            raise JudgeError(f"{pair} is not in the batch")
        grades[pair] = int(grade)
    if not grades:
        raise JudgeError("no grade lines in the reply")
    if missing := sorted(set(ids) - set(grades)):
        raise JudgeError(
            f"{len(missing)} pair{'s' if len(missing) != 1 else ''} of the batch not graded: {', '.join(missing[:5])}"
        )
    return grades


def lines(grades: Mapping[str, int], order: Collection[str]) -> str:
    """The grade file of a batch: one `<pair id>\\t<grade>` line per pair, in the batch's order."""
    return "".join(f"{pair}\t{grades[pair]}\n" for pair in order)


# ---------------------------------------------------------------- who grades what, and how far the judges agree


def pair_id(query_id: str, file: str) -> str:
    """The id of a (query, file) pair as the judge batches carry it (`bakeoff/judge.py` `pair_id`): `p` and the first
    ten hex digits of the sha256 of the query id, a tab and the file. The fixed tenth is picked by it, so grades kept as
    {query id: {file: grade}} can say which pairs were in it."""
    return "p" + hashlib.sha256(f"{query_id}\t{file}".encode()).hexdigest()[:10]


def in_audit(pair: str) -> bool:
    """The pairs of the fixed tenth (`bakeoff/judge.py` `in_audit`): the same in every round, chosen by the pair id."""
    return int(pair[1:], 16) % 100 < AUDIT_PERCENT


def _need(label: str, grades: Mapping[str, int], pairs: Iterable[str]) -> None:
    if missing := [p for p in pairs if p not in grades]:
        raise JudgeError(f"{missing[0]} has no {label} grade ({len(missing)} pairs lack one)")


def _crosses(a: int, b: int) -> bool:
    return (a >= RELEVANT) != (b >= RELEVANT)


def opus_wanted(haiku: Mapping[str, int], sonnet: Mapping[str, int], pairs: Iterable[str]) -> set[str]:
    """The pairs Opus grades: those Haiku and Sonnet put on different sides of the relevance line, and the fixed tenth.
    A pair they grade 2 and 3, or 0 and 1, is left out: the middle grade of three stays on the same side of the line
    whatever the third grade is, and the benchmark counts a file relevant by the line alone."""
    pairs = list(pairs)
    _need("Haiku", haiku, pairs)
    _need("Sonnet", sonnet, pairs)
    return {p for p in pairs if in_audit(p) or _crosses(haiku[p], sonnet[p])}


def median_grades(
    haiku: Mapping[str, int], sonnet: Mapping[str, int], opus: Mapping[str, int], pairs: Iterable[str]
) -> dict[str, int]:
    """The grade of each pair under the median of the three judges where Opus graded it. Where Opus did not, Haiku and
    Sonnet either agree (their grade is the median whatever Opus would say) or differ within one side of the line, and
    the grade kept is Sonnet's, the published one: the line, which is all the benchmark reads, is the median's either
    way. A pair they put on different sides of the line needs Opus, and without its grade there is no median."""
    pairs = list(pairs)
    _need("Haiku", haiku, pairs)
    _need("Sonnet", sonnet, pairs)
    out: dict[str, int] = {}
    for pair in pairs:
        if pair in opus:
            out[pair] = int(median([haiku[pair], sonnet[pair], opus[pair]]))
        elif _crosses(haiku[pair], sonnet[pair]):
            raise JudgeError(f"{pair} needs Opus: Haiku and Sonnet are on different sides of the relevance line")
        else:
            out[pair] = sonnet[pair]
    return out


def _line_statistics(line: list[list[int]], n: int) -> tuple[float, float | None]:
    """The share of pairs on the same side of the relevance line and Cohen's kappa on it, from the 2 by 2 table of
    counts (rows the first judge, columns the second); the kappa is None when chance agreement is total."""
    raw_line = (line[0][0] + line[1][1]) / n
    chance = sum(sum(line[i]) * sum(row[i] for row in line) for i in range(2)) / n**2
    return raw_line, None if chance == 1 else (raw_line - chance) / (1 - chance)


def agreement(a: Mapping[str, int], b: Mapping[str, int], pairs: Iterable[str]) -> dict[str, Any]:
    """How two judges' grades of the same pairs agree: the 4 by 4 table of grades (rows `a`, columns `b`), the 2 by 2
    table of the relevance line (rows and columns: not relevant, relevant), the share with the same grade and with the
    same side of the line, Cohen's kappa on the line and the quadratic-weighted kappa on 0 to 3 (None when chance
    agreement is total)."""
    pairs = list(pairs)
    _need("first judge's", a, pairs)
    _need("second judge's", b, pairs)
    n = len(pairs)
    grade = [[0] * 4 for _ in range(4)]
    line = [[0] * 2 for _ in range(2)]
    for p in pairs:
        grade[a[p]][b[p]] += 1
        line[a[p] >= RELEVANT][b[p] >= RELEVANT] += 1
    raw = sum(grade[i][i] for i in range(4)) / n
    raw_line, kappa_line = _line_statistics(line, n)
    rows = [sum(grade[i]) / n for i in range(4)]
    cols = [sum(grade[i][j] for i in range(4)) / n for j in range(4)]
    observed = sum(grade[i][j] * (i - j) ** 2 for i in range(4) for j in range(4)) / n
    expected = sum(rows[i] * cols[j] * (i - j) ** 2 for i in range(4) for j in range(4))
    return {
        "pairs": n,
        "grade_table": grade,
        "line_table": line,
        "raw": raw,
        "raw_line": raw_line,
        "kappa_line": kappa_line,
        "qwk": None if expected == 0 else 1 - observed / expected,
    }


def analyse(
    haiku: Mapping[str, int], sonnet: Mapping[str, int], opus: Mapping[str, int], pairs: Iterable[str]
) -> dict[str, Any]:
    """The round's figures. Haiku against Sonnet over every pair. Opus against each of them over the fixed tenth only:
    that sample is not chosen by disagreement, so its kappa is not biased by it. Over the pairs Haiku and Sonnet put on
    different sides of the line, which of them Opus sided with. And how many pairs each judge, and the median, call
    relevant."""
    pairs = list(pairs)
    audit = [p for p in pairs if in_audit(p)]
    cross = [p for p in pairs if _crosses(haiku[p], sonnet[p])]
    _need("Opus", opus, [*audit, *cross])
    median_of = median_grades(haiku, sonnet, opus, pairs)
    with_sonnet = sum((opus[p] >= RELEVANT) == (sonnet[p] >= RELEVANT) for p in cross)
    return {
        "pairs": len(pairs),
        "haiku_vs_sonnet": agreement(haiku, sonnet, pairs),
        "opus_audit": {
            "pairs": len(audit),
            "vs_sonnet": agreement(opus, sonnet, audit),
            "vs_haiku": agreement(opus, haiku, audit),
        },
        "opus_cross_line": {
            "pairs": len(cross),
            "sided_with_sonnet": with_sonnet,
            "sided_with_haiku": len(cross) - with_sonnet,
        },
        "relevant": {
            "haiku": sum(haiku[p] >= RELEVANT for p in pairs),
            "sonnet": sum(sonnet[p] >= RELEVANT for p in pairs),
            "median": sum(median_of[p] >= RELEVANT for p in pairs),
        },
    }


def line_intervals(
    a: Mapping[str, int],
    b: Mapping[str, int],
    pairs: Iterable[str],
    *,
    draws: int = BOOTSTRAP_DRAWS,
    seed: int = BOOTSTRAP_SEED,
) -> dict[str, tuple[float, float] | None]:
    """The 95% bootstrap intervals of the two figures on the relevance line, `raw_line` and `kappa_line`, over `pairs`:
    the pairs are drawn again with replacement `draws` times (the same seed gives the same draws, and both figures
    read each draw) and an interval is the 2.5th and 97.5th percentile of the values the figure had. None for a figure
    every draw left undefined."""
    cells = [2 * (a[p] >= RELEVANT) + (b[p] >= RELEVANT) for p in pairs]
    n = len(cells)
    rng = random.Random(seed)  # noqa: S311  (a seeded resample, not a secret)
    raw: list[float] = []
    kappa: list[float] = []
    for _ in range(draws):
        counts = [0, 0, 0, 0]
        for _ in range(n):
            counts[rng.choice(cells)] += 1
        raw_line, kappa_line = _line_statistics([counts[:2], counts[2:]], n)
        raw.append(raw_line)
        if kappa_line is not None:
            kappa.append(kappa_line)

    def percentiles(values: list[float]) -> tuple[float, float] | None:
        values.sort()
        return (values[int(0.025 * len(values))], values[int(0.975 * len(values))]) if values else None

    return {"raw_line": percentiles(raw), "kappa_line": percentiles(kappa)}
