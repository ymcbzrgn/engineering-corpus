"""corpus_explore's eval stratum: the judge's labels for a problem, and how a recorded answer scores
against them.

A correct option is a group of repos that solve the problem by one mechanism, backed by at least two independent
repos. The judge round labels each problem's repos: it names the problem's mechanisms and puts every repo that
answers the problem under one of them, or under none when the repo does not answer it. The labels file is JSON:

    {"<problem id>": {"mechanisms": {"<slug>": "<what the mechanism is>"},
                      "repos": {"github.com/<owner>/<name>": "<slug>" | null}}}

`null` is a repo the judge found off topic; a repo the file does not name is unjudged, and counts against the score
as an off-topic one does, reported apart. A mechanism two or more independent backers use is a reference approach;
one backer's own mechanism is a loner, which the tool rightly leaves out as a lead. A backer is what the server counts
as one: a repo's lineage, its owner or for a fork the owner of its origin. The scorer takes the recorded lineages as
a mapping and falls back to the owner for a repo it does not name.

Per problem, on the options the server showed:
- covered: a reference approach is covered by an option whose repos lean to it (most of the option's repos that
  belong to a reference approach use it, a tie going to the slug named first) and that holds at least two of its
  backers. A blob that mixes everything covers one approach, not all.
- pure members: the repos that use their option's leading reference approach; every other member (off topic, unjudged,
  a loner, another approach) is impure, so purity falls when a map invents or merges options.
- split options: options that lead with an approach another option already leads with.
- leads missed: leads whose mechanism two or more backers share, which belonged in an option.
- violations: what the shape must never do (fewer than two backers in an option, a repo in two options, more than the
  cap of options, a status the options contradict, totals below what was shown).
- status: `ok` is expected when the labels hold at least two reference approaches, `few_options` otherwise.

The tool shows at most EXPLORE_MAX_OPTIONS options and EXPLORE_LEADS leads; `options_cut` and `leads_cut` count what
the answer left out, and coverage is read on what it showed.
"""

import json
import re
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from engineering_corpus.intake import is_canonical_id
from engineering_corpus.server import EXPLORE_MAX_OPTIONS, ExploreResult

_SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
# Statuses that come with no options at all.
_EMPTY_STATUSES = frozenset({"no_strong_match", "no_hits", "not_indexed"})


class LabelsError(ValueError):
    """A labels file that breaks its contract; the message names the file and the problem."""


@dataclass(frozen=True, slots=True)
class Labels:
    """One problem's labels: its mechanisms with their definitions, and each judged repo's mechanism (None: off
    topic)."""

    mechanisms: Mapping[str, str]
    repos: Mapping[str, str | None]


@dataclass(frozen=True, slots=True)
class OptionView:
    repos: tuple[str, ...]
    backing: int


@dataclass(frozen=True, slots=True)
class MapView:
    """The fields of a map the scorer reads, for a map replayed offline from recorded profiles: it has the grouping
    but none of the evidence (hits, packages, trade-offs) a served answer carries."""

    status: str
    options: tuple[OptionView, ...]
    total_options: int
    leads: tuple[str, ...]
    total_leads: int


@dataclass(frozen=True, slots=True)
class ProblemScore:
    problem: str
    status: str
    expected_status: str
    references: tuple[str, ...]
    covered: tuple[str, ...]
    options: int
    split_options: int
    options_cut: int
    members: int
    pure_members: int
    unlabelled_members: int
    off_topic_members: int
    leads: int
    leads_missed: int
    unlabelled_leads: int
    leads_cut: int
    violations: tuple[str, ...]

    @property
    def status_ok(self) -> bool:
        return self.status == self.expected_status


def _labels_of(path: Path, problem: str, entry: object) -> Labels:
    where = f"{path}: {problem}"
    if not isinstance(entry, dict):
        raise LabelsError(f"{where}: expected an object with mechanisms and repos")
    for key in entry:
        if key not in ("mechanisms", "repos"):
            raise LabelsError(f"{where}: unknown key {key!r}")
    mechanisms, repos = entry.get("mechanisms"), entry.get("repos")
    if not isinstance(mechanisms, dict):
        raise LabelsError(f"{where}: missing mechanisms")
    if not isinstance(repos, dict):
        raise LabelsError(f"{where}: missing repos")
    for slug, definition in mechanisms.items():
        if not _SLUG.fullmatch(slug):
            raise LabelsError(f"{where}: mechanism {slug!r} is not a lowercase slug")
        if not isinstance(definition, str) or not definition.strip():
            raise LabelsError(f"{where}: mechanism {slug!r} has no definition")
    if not repos:
        raise LabelsError(f"{where}: no repos")
    for repo, slug in repos.items():
        if not is_canonical_id(repo):
            raise LabelsError(f"{where}: {repo!r} is not a canonical repo id")
        if slug is not None and (not isinstance(slug, str) or slug not in mechanisms):
            raise LabelsError(f"{where}: {repo} names {slug!r}, which is not one of the problem's mechanisms")
    return Labels(dict(mechanisms), dict(repos))


def load_labels(path: Path, problems: Collection[str]) -> dict[str, Labels]:
    """The judge's labels per problem; a problem the file names that is not in `problems` is refused."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise LabelsError(f"{path}: {exc}") from exc
    if not isinstance(data, dict):
        raise LabelsError(f"{path}: expected an object of problems")
    found: dict[str, Labels] = {}
    for problem, entry in data.items():
        if problem not in problems:
            raise LabelsError(f"{path}: {problem!r} is not one of the problems")
        found[problem] = _labels_of(path, problem, entry)
    return found


LineageOf = Callable[[str], str]


def _owner(repo: str) -> str:
    """The owner in a canonical id, as the server counts independence when it knows no better (`server._owner`)."""
    return repo.split("/")[1]


def _lineage_of(lineage: Mapping[str, str] | None) -> LineageOf:
    """What makes two repos one backer: the recorded lineage of the repo, else its owner."""
    return (lambda repo: lineage.get(repo) or _owner(repo)) if lineage else _owner


def _references(labels: Labels, lineage_of: LineageOf) -> dict[str, set[str]]:
    """Each mechanism two or more backers use, with its backers."""
    backers: dict[str, set[str]] = {}
    for repo, slug in labels.repos.items():
        if slug is not None:
            backers.setdefault(slug, set()).add(lineage_of(repo))
    return {slug: who for slug, who in backers.items() if len(who) >= 2}


def explore_of(raw: Mapping[str, Any]) -> ExploreResult | None:
    """The result of a recorded `corpus_explore` answer; None for an errored one. An answer that no longer fits the
    server's model raises, so a change of shape stops the run instead of scoring as zero."""
    structured = raw.get("structured")
    if raw.get("is_error") is True or not isinstance(structured, dict):
        return None
    try:
        return ExploreResult.model_validate(structured)
    except ValidationError as exc:
        raise ValueError(f"a recorded corpus_explore answer does not fit the server's ExploreResult: {exc}") from exc


def abstained(raw: Mapping[str, Any]) -> bool:
    """A no-answer control (a question the corpus cannot answer, `eval/bakeoff_noanswer.toml`) passes when the tool
    says nothing matched; an errored answer does not pass."""
    got = explore_of(raw)
    return got is not None and got.status in ("no_strong_match", "no_hits")


def _violations(problem: str, got: ExploreResult | MapView, lineage_of: LineageOf) -> list[str]:
    found: list[str] = []
    if len(got.options) > EXPLORE_MAX_OPTIONS:
        found.append(f"{problem}: {len(got.options)} options shown, more than the cap of {EXPLORE_MAX_OPTIONS}")
    if got.total_options < len(got.options):
        found.append(f"{problem}: total_options {got.total_options} is less than the {len(got.options)} shown")
    if got.total_leads < len(got.leads):
        found.append(f"{problem}: total_leads {got.total_leads} is less than the {len(got.leads)} shown")
    if got.status in ("ok", "few_options") and (got.total_options >= 2) != (got.status == "ok"):
        found.append(f"{problem}: status {got.status} with total_options {got.total_options}")
    if got.status in _EMPTY_STATUSES and (got.options or got.leads):
        found.append(f"{problem}: status {got.status} with options or leads")
    in_option: dict[str, int] = {}
    for at, shown in enumerate(got.options):
        backers = {lineage_of(repo) for repo in shown.repos}
        if len(backers) < 2:
            found.append(f"{problem}: option {at} has fewer than two backers ({len(backers)})")
        if shown.backing != len(backers):
            found.append(
                f"{problem}: option {at} claims backing {shown.backing}, its repos have {len(backers)} backers"
            )
        for repo in shown.repos:
            if repo in in_option:
                found.append(f"{problem}: {repo} is in two options ({in_option[repo]} and {at})")
            in_option[repo] = at
    seen: set[str] = set()
    for lead in got.leads:
        if lead in in_option:
            found.append(f"{problem}: lead {lead} is also in option {in_option[lead]}")
        if lead in seen:
            found.append(f"{problem}: lead {lead} repeats")
        seen.add(lead)
    return found


def _empty(problem: str, status: str, labels: Labels, lineage_of: LineageOf) -> ProblemScore:
    refs = _references(labels, lineage_of)
    return ProblemScore(
        problem,
        status,
        "ok" if len(refs) >= 2 else "few_options",
        tuple(sorted(refs)),
        (),
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        0,
        (),
    )


def score_problem(
    problem: str, got: ExploreResult | MapView, labels: Labels, *, lineage: Mapping[str, str] | None = None
) -> ProblemScore:
    """One problem's map, served or replayed, against its labels. `lineage` maps each repo to its backer (the
    recorded lineages); a repo it does not name counts under its owner."""
    lineage_of = _lineage_of(lineage)
    refs = _references(labels, lineage_of)
    covered: set[str] = set()
    leaders: list[str] = []
    members = pure = unlabelled = off_topic = 0
    for shown in got.options:
        use = Counter(slug for repo in shown.repos if (slug := labels.repos.get(repo)) is not None and slug in refs)
        lead = min(use, key=lambda slug: (-use[slug], slug)) if use else None
        members += len(shown.repos)
        unlabelled += sum(repo not in labels.repos for repo in shown.repos)
        off_topic += sum(repo in labels.repos and labels.repos[repo] is None for repo in shown.repos)
        if lead is None:
            continue
        pure += use[lead]
        leaders.append(lead)
        if len({lineage_of(repo) for repo in shown.repos if labels.repos.get(repo) == lead}) >= 2:
            covered.add(lead)
    leads_missed = sum(labels.repos.get(repo) in refs for repo in got.leads)
    return ProblemScore(
        problem=problem,
        status=got.status,
        expected_status="ok" if len(refs) >= 2 else "few_options",
        references=tuple(sorted(refs)),
        covered=tuple(sorted(covered)),
        options=len(got.options),
        split_options=len(leaders) - len(set(leaders)),
        options_cut=max(got.total_options - len(got.options), 0),
        members=members,
        pure_members=pure,
        unlabelled_members=unlabelled,
        off_topic_members=off_topic,
        leads=len(got.leads),
        leads_missed=leads_missed,
        unlabelled_leads=sum(repo not in labels.repos for repo in got.leads),
        leads_cut=max(got.total_leads - len(got.leads), 0),
        violations=tuple(_violations(problem, got, lineage_of)),
    )


def score_answer(
    problem: str, raw: Mapping[str, Any], labels: Labels, *, lineage: Mapping[str, str] | None = None
) -> ProblemScore:
    """A recorded answer against its labels; an errored one is no answer: status `error`, nothing covered."""
    got = explore_of(raw)
    if got is None:
        return _empty(problem, "error", labels, _lineage_of(lineage))
    return score_problem(problem, got, labels, lineage=lineage)


def _stats(rows: Sequence[ProblemScore]) -> dict[str, Any]:
    ratios = [len(row.covered) / len(row.references) for row in rows if row.references]
    members = sum(row.members for row in rows)
    return {
        "problems": len(rows),
        "coverage": sum(ratios) / len(ratios) if ratios else None,
        "purity": sum(row.pure_members for row in rows) / members if members else None,
        "status_ok": sum(row.status_ok for row in rows),
        "split_options": sum(row.split_options for row in rows),
        "leads_missed": sum(row.leads_missed for row in rows),
        "unlabelled": sum(row.unlabelled_members + row.unlabelled_leads for row in rows),
        "options_cut": sum(row.options_cut for row in rows),
        "leads_cut": sum(row.leads_cut for row in rows),
        "violations": sum(len(row.violations) for row in rows),
    }


def summary(rows: Sequence[ProblemScore], strata: Mapping[str, str] | None = None) -> dict[str, dict[str, Any]]:
    """Coverage (a problem's covered share of its reference approaches, averaged over the problems that have any),
    purity (pure members over all members) and the counts above, over all problems and per stratum. Empty for no
    rows."""
    if not rows:
        return {}
    out = {"all": _stats(rows)}
    for name in sorted({strata[row.problem] for row in rows if strata and row.problem in strata}):
        out[name] = _stats([row for row in rows if strata and strata.get(row.problem) == name])
    return out
