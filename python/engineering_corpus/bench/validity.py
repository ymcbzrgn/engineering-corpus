"""Threats to the benchmark's validity, measured where a number can be had.

Every function here reads what a rerun publishes (the rankings artifact of `bench/rerun.py`, the labels, the frozen
queries), so an outsider can reproduce each figure; the few that need more (the recorded answers, the repos at their
pins, the bake-off's file list) are named as such. Nothing here changes a query, a form, a request or a label: it only
asks how far the numbers could move under a different, equally fair choice.

Each function answers one question:
- `pool_sensitivity`: the labels were pooled from some arms' files. How far could a tool's scores rise if its
  unjudged files were all relevant (its best case), and is our published score still above every other tool's best case?
- `depth_profile`, `equal_depth`: a tool that returns fewer than 20 files is capped on Recall@20; do the tools return
  the same depth, and does the order hold at a depth every tool reaches?
- `win_table`: the unit of independence is the repo (12 of them), not the query (124): per repo and per stratum, ours
  against one tool, and in how many repos ours is ahead.
- `partial_answers`: a tool whose answers ended in errors is scored on the rest; are the lost queries a random loss?
- `judge_agreement`: two judges' grades on the same pairs, as kappa and as the share of pairs on which they disagree
  about relevance (the grade-2 line).
- `label_sensitivity`: the scores on the hand-checked proof files alone, and with the judged files added: how much
  of every number is the judges' doing, and does the order of the tools depend on it?
- `judge_sensitivity`: the same rankings scored with the labels one judge gives and with the other's (on the pairs
  both graded): do the scores or the order of the tools change with the judge?
- `token_sensitivity`: tokens per relevant hit under another tokenizer, and with hits credited over the whole
  answer instead of its first ten files (the cost counts the whole answer text).
- `outside_export`: the share of a tool's top files that lie outside the bake-off's file list, where the proofs were
  checked, so they can only be judged, never proof-labelled.
- `keyword_presence`: how many of a query's keyword terms occur in its relevant files (a property of how the queries
  were written, which helps the lexical tools).
"""

import argparse
import hashlib
import json
import sys
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from typing import Any

from engineering_corpus.bench.forms import keywords
from engineering_corpus.bench.pool import ARMS
from engineering_corpus.bench.run import UNLABELLED, load_judged, merged_queries
from engineering_corpus.bench.score import RELEVANT_GRADE, labels, score
from engineering_corpus.bench.tools import OURS, scope_of
from engineering_corpus.evaluate import METRICS, SeedQuery, load_queries

OURS_ARM = f"{OURS}/query"
CUTOFF = 20
JUDGED_DEPTH = 10


def _answered(arm: Mapping[str, Any]) -> dict[str, list[str]]:
    return {qid: list(dict.fromkeys(files)) for qid, files in arm["rankings"].items()}


def _relevant(queries: Sequence[SeedQuery], judged: Mapping[str, Mapping[str, int]]) -> dict[str, set[str]]:
    return labels(queries, judged, scope_of)


def _unjudged(
    qid: str, files: Sequence[str], proofs: Mapping[str, Collection[str]], judged: Mapping[str, Mapping[str, int]]
) -> list[str]:
    """The files with neither a grade nor a proof."""
    return [f for f in files if f not in judged.get(qid, {}) and f not in proofs.get(qid, ())]


def _unjudged_share(
    ranked: Mapping[str, Sequence[str]],
    k: int,
    proofs: Mapping[str, Collection[str]],
    judged: Mapping[str, Mapping[str, int]],
) -> float:
    """The share of the files in the top `k` of every answer that carry neither a grade nor a proof."""
    shown = sum(len(files[:k]) for files in ranked.values())
    unknown = sum(len(_unjudged(qid, files[:k], proofs, judged)) for qid, files in ranked.items())
    return unknown / shown if shown else 0.0


def _mean(arm: Mapping[str, Any], relevant: Mapping[str, set[str]], qids: Collection[str]) -> dict[str, float] | None:
    chosen = {qid: files for qid, files in _answered(arm).items() if qid in qids}
    return score(chosen, relevant) if chosen else None


def pool_sensitivity(
    arms: Mapping[str, Mapping[str, Any]],
    queries: Sequence[SeedQuery],
    judged: Mapping[str, Mapping[str, int]],
    *,
    depth: int = CUTOFF,
) -> dict[str, Any]:
    """Per arm: its scores as published (unjudged files count as not relevant), the same scores if every one of its
    unjudged files in the top `depth` were relevant (`generous`), and the better of the two per metric (`best_case`:
    adding relevant files can lower nDCG, so `generous` is not always the higher), with the unjudged shares of its top
    10 and top `depth`. `headline` sets our published scores against the highest best case of any other arm."""
    proofs = {q.id: q.relevant for q in queries}
    relevant = _relevant(queries, judged)
    out: dict[str, Any] = {}
    for name, arm in arms.items():
        ranked = _answered(arm)
        if not ranked:
            continue
        published = score(ranked, {qid: relevant[qid] for qid in ranked})
        generous = score(
            ranked,
            {qid: relevant[qid] | set(_unjudged(qid, files[:depth], proofs, judged)) for qid, files in ranked.items()},
        )
        out[name] = {
            "answered": len(ranked),
            "published": published,
            "generous": generous,
            "best_case": {m: max(published[m], generous[m]) for m in METRICS},
            "unjudged_at_10": _unjudged_share(ranked, JUDGED_DEPTH, proofs, judged),
            f"unjudged_at_{depth}": _unjudged_share(ranked, depth, proofs, judged),
        }
    ours = out.get(OURS_ARM)
    others = {name: v for name, v in out.items() if name != OURS_ARM}
    if ours and others:
        out["headline"] = {
            metric: {
                "ours_published": ours["published"][metric],
                "best_other_best_case": max(v["best_case"][metric] for v in others.values()),
                "best_other": max(others, key=lambda name: others[name]["best_case"][metric]),
            }
            for metric in METRICS
        }
    return out


def depth_profile(arms: Mapping[str, Mapping[str, Any]], *, cutoff: int = CUTOFF) -> dict[str, Any]:
    """Per arm: how many distinct files an answer holds, against the cutoff Recall@20 reads to."""
    out: dict[str, Any] = {}
    for name, arm in arms.items():
        sizes = [len(files) for files in _answered(arm).values()]
        if sizes:
            out[name] = {
                "answered": len(sizes),
                "mean_files": sum(sizes) / len(sizes),
                "share_empty": sum(s == 0 for s in sizes) / len(sizes),
                f"share_below_{cutoff}": sum(s < cutoff for s in sizes) / len(sizes),
            }
    return out


def equal_depth(
    arms: Mapping[str, Mapping[str, Any]],
    queries: Sequence[SeedQuery],
    judged: Mapping[str, Mapping[str, int]],
    ks: Sequence[int] = (5, 10),
) -> dict[str, Any]:
    """Every arm's Recall@k and nDCG@k at depths every tool reaches, so the cutoff cannot decide the order."""
    relevant = _relevant(queries, judged)
    metrics = [f"{name}@{k}" for k in ks for name in ("recall", "ndcg")]
    out: dict[str, Any] = {}
    for name, arm in arms.items():
        ranked = _answered(arm)
        if ranked:
            out[name] = score(ranked, {qid: relevant[qid] for qid in ranked}, metrics)
    return out


def split_queries(
    arm: Mapping[str, Any],
    queries: Sequence[SeedQuery],
    judged: Mapping[str, Mapping[str, int]],
    groups: Mapping[str, Collection[str]],
) -> dict[str, Any]:
    """An arm's mean metrics on each named group of query ids (among the queries it answered), with the group's size."""
    relevant = _relevant(queries, judged)
    ranked = _answered(arm)
    out: dict[str, Any] = {}
    for name, ids in groups.items():
        chosen = {qid: files for qid, files in ranked.items() if qid in ids}
        out[name] = {"queries": len(chosen), "metrics": score(chosen, relevant) if chosen else None}
    return out


def split_by_presence(
    arm: Mapping[str, Any],
    queries: Sequence[SeedQuery],
    judged: Mapping[str, Mapping[str, int]],
    presence: Mapping[str, float],
) -> dict[str, Any]:
    """An arm's mean metrics on the queries whose keyword terms all occur in a relevant file (`presence` 1.0) and on
    the rest, each with its query count: how much of a lexical tool's result depends on the query sharing its words
    with the answer."""
    return split_queries(
        arm,
        queries,
        judged,
        {
            "all_terms_present": {q for q, share in presence.items() if share == 1.0},
            "some_missing": {q for q, share in presence.items() if share < 1.0},
        },
    )


def _per_query(rankings: Mapping[str, Sequence[str]], relevant: Mapping[str, set[str]]) -> dict[str, dict[str, float]]:
    from ranx import Qrels, Run, evaluate  # type: ignore[import-untyped]  # ranx ships no type information

    ids = list(rankings)
    qrels = Qrels({qid: dict.fromkeys(relevant[qid], 1) for qid in ids}, name="labels")
    run = Run(
        {
            qid: {f: float(len(rankings[qid]) - i) for i, f in enumerate(rankings[qid])} or {"<none>": 0.0}
            for qid in ids
        },
        name="tool",
    )
    values = evaluate(qrels, run, list(METRICS), return_mean=False)
    return {qid: {m: float(values[m][i]) for m in METRICS} for i, qid in enumerate(run.get_query_ids())}


def win_table(
    ours: Mapping[str, Any],
    other: Mapping[str, Any],
    queries: Sequence[SeedQuery],
    judged: Mapping[str, Mapping[str, int]],
) -> dict[str, Any]:
    """Ours against `other` on the queries both answered, by repo and by stratum. The repo is the unit that counts:
    `repos_ahead` is the number of repos where our mean beats theirs, per metric."""
    by_id = {q.id: q for q in queries}
    relevant = _relevant(queries, judged)
    a, b = _answered(ours), _answered(other)
    common = [qid for qid in a if qid in b]
    mine, theirs = _per_query({q: a[q] for q in common}, relevant), _per_query({q: b[q] for q in common}, relevant)
    groups: dict[str, dict[str, list[str]]] = {"repos": defaultdict(list), "strata": defaultdict(list)}
    for qid in common:
        groups["repos"]["+".join(scope_of(by_id[qid]))].append(qid)
        groups["strata"][by_id[qid].stratum or UNLABELLED].append(qid)

    def means(values: Mapping[str, Mapping[str, float]], qids: Sequence[str]) -> dict[str, float]:
        return {m: sum(values[q][m] for q in qids) / len(qids) for m in METRICS}

    table: dict[str, Any] = {"queries": len(common)}
    for kind, groups_of in groups.items():
        table[kind] = {
            name: {"queries": len(qids), "ours": means(mine, qids), "other": means(theirs, qids)}
            for name, qids in sorted(groups_of.items())
        }
    table["repos_ahead"] = {m: sum(v["ours"][m] > v["other"][m] for v in table["repos"].values()) for m in METRICS}
    table["repos_tied"] = {m: sum(v["ours"][m] == v["other"][m] for v in table["repos"].values()) for m in METRICS}
    table["gap"] = {
        m: _cluster_gap({repo: [mine[q][m] - theirs[q][m] for q in qids] for repo, qids in groups["repos"].items()})
        for m in METRICS
    }
    table["repos"] = dict(table["repos"])
    return table


def _cluster_gap(
    diffs: Mapping[str, Sequence[float]], *, resamples: int = 2000, seed: int = 20261112
) -> dict[str, Any]:
    """The mean per-query difference (ours minus theirs), with a 95% interval from resampling whole repos (the unit
    that counts: a repo's queries are not independent), `resamples` times with a fixed seed."""
    import numpy as np

    repos = sorted(diffs)
    flat = [d for repo in repos for d in diffs[repo]]
    rng = np.random.default_rng(seed)
    means = []
    for _ in range(resamples):
        chosen = rng.integers(0, len(repos), len(repos))
        picked = [d for i in chosen for d in diffs[repos[i]]]
        means.append(sum(picked) / len(picked))
    low, high = np.percentile(means, [2.5, 97.5])
    return {"mean": sum(flat) / len(flat), "low": float(low), "high": float(high), "repos": len(repos)}


def partial_answers(
    arms: Mapping[str, Mapping[str, Any]],
    queries: Sequence[SeedQuery],
    judged: Mapping[str, Mapping[str, int]],
    lossy: str,
) -> dict[str, Any]:
    """The arm `lossy` lost some queries to errors. Which strata and repos the losses fall in, and how every other
    arm scores on the queries `lossy` answered and on the ones it lost: if the lost queries are the hard ones, its
    mean over the rest is flattering."""
    by_id = {q.id: q for q in queries}
    relevant = _relevant(queries, judged)
    failed = sorted(arms[lossy]["failed"])
    kept = set(arms[lossy]["rankings"])
    out: dict[str, Any] = {
        "arm": lossy,
        "answered": len(kept),
        "failed": len(failed),
        "failed_by_stratum": dict(sorted(Counter(by_id[q].stratum or UNLABELLED for q in failed).items())),
        "failed_by_repo": dict(sorted(Counter("+".join(scope_of(by_id[q])) for q in failed).items())),
        "others": {},
    }
    for name, arm in arms.items():
        if name == lossy:
            continue
        out["others"][name] = {
            "on_answered": _mean(arm, relevant, kept),
            "on_failed": _mean(arm, relevant, set(failed)),
        }
    out["lossy_on_answered"] = _mean(arms[lossy], relevant, kept)
    return out


def _kappa(a: Sequence[int], b: Sequence[int]) -> float:
    """Quadratic-weighted Cohen's kappa over grades 0-3."""
    observed = [[0.0] * 4 for _ in range(4)]
    for x, y in zip(a, b, strict=True):
        observed[x][y] += 1
    total = float(len(a))
    rows = [sum(observed[i]) for i in range(4)]
    cols = [sum(observed[i][j] for i in range(4)) for j in range(4)]
    weights = [[(i - j) ** 2 / 9 for j in range(4)] for i in range(4)]
    seen = sum(weights[i][j] * observed[i][j] for i in range(4) for j in range(4))
    chance = sum(weights[i][j] * rows[i] * cols[j] / total for i in range(4) for j in range(4))
    return 1.0 - seen / chance if chance else 1.0


def judge_agreement(first: Mapping[str, int], second: Mapping[str, int]) -> dict[str, float | int]:
    """Two judges' grades (pair id to 0-3) on the pairs both graded: quadratic-weighted kappa, the share of pairs that
    differ at all, and the share that fall on opposite sides of the relevance line (grade 2)."""
    shared = sorted(first.keys() & second.keys())
    if not shared:
        raise ValueError("the judges share no pair")
    a, b = [first[p] for p in shared], [second[p] for p in shared]
    return {
        "pairs": len(shared),
        "kappa": _kappa(a, b),
        "differ": sum(x != y for x, y in zip(a, b, strict=True)) / len(shared),
        "disagree_on_relevance": sum((x >= RELEVANT_GRADE) != (y >= RELEVANT_GRADE) for x, y in zip(a, b, strict=True))
        / len(shared),
    }


def _orders(scores: Mapping[str, Mapping[str, Mapping[str, float]]]) -> dict[str, dict[str, list[str]]]:
    """Per label set and metric, the arms from best to worst (a tie keeps the order the arms were given)."""
    return {
        which: {m: sorted(by_arm, key=lambda name: -by_arm[name][m]) for m in METRICS}
        for which, by_arm in scores.items()
    }


def label_sensitivity(
    arms: Mapping[str, Mapping[str, Any]], queries: Sequence[SeedQuery], judged: Mapping[str, Mapping[str, int]]
) -> dict[str, Any]:
    """Each arm's scores with the proof files as the only labels (`proofs_only`) and with the judged files added
    (`judged`), on the same rankings, and whether the order of the arms differs between the two."""
    sets = {"proofs_only": {}, "judged": judged}
    scores: dict[str, dict[str, dict[str, float]]] = {name: {} for name in sets}
    for which, grades in sets.items():
        relevant = _relevant(queries, grades)
        for name, arm in arms.items():
            ranked = _answered(arm)
            if ranked:
                scores[which][name] = score(ranked, {qid: relevant[qid] for qid in ranked})
    order = _orders(scores)
    return {
        "arms": {name: {which: scores[which][name] for which in sets} for name in scores["judged"]},
        "order": order,
        "order_changed": any(order["proofs_only"][m] != order["judged"][m] for m in METRICS),
    }


def judge_sensitivity(
    arms: Mapping[str, Mapping[str, Any]],
    queries: Sequence[SeedQuery],
    pairs: Mapping[str, Mapping[str, Any]],
    first: Mapping[str, int],
    second: Mapping[str, int],
) -> dict[str, Any]:
    """Each arm's scores when the labels are the proofs plus the files one judge graded 2 or 3, among the pairs both
    judges graded (`pairs`: pair id to its query id and file), once per judge. `order` lists the arms from best to
    worst per metric under each judge, and `order_changed` says whether any metric's order differs."""
    shared = [pid for pid in sorted(first.keys() & second.keys()) if pid in pairs]
    if not shared:
        raise ValueError("the judges share no pooled pair")
    judged: dict[str, dict[str, dict[str, int]]] = {"first": defaultdict(dict), "second": defaultdict(dict)}
    for pid in shared:
        for which, grades in (("first", first), ("second", second)):
            judged[which][pairs[pid]["query_id"]][pairs[pid]["file"]] = grades[pid]
    scores: dict[str, dict[str, dict[str, float]]] = {"first": {}, "second": {}}
    for which in judged:
        relevant = _relevant(queries, judged[which])
        for name, arm in arms.items():
            ranked = _answered(arm)
            if ranked:
                scores[which][name] = score(ranked, {qid: relevant[qid] for qid in ranked})
    order = _orders(scores)
    return {
        "pairs": len(shared),
        "arms": {name: {which: scores[which][name] for which in scores} for name in scores["first"]},
        "order": order,
        "order_changed": any(order["first"][m] != order["second"][m] for m in METRICS),
    }


def token_sensitivity(
    answers: Mapping[str, Mapping[str, tuple[str, Sequence[str]]]],
    queries: Sequence[SeedQuery],
    judged: Mapping[str, Mapping[str, int]],
    counters: Mapping[str, Callable[[str], int]],
    depths: Sequence[int] = (JUDGED_DEPTH, CUTOFF),
) -> dict[str, Any]:
    """The cost measure, `tokens per relevant hit`, as the report computes it (every answer's whole text over the
    relevant files in the first `JUDGED_DEPTH` files), and under the changes a critic would ask for: another tokenizer,
    and credit for the relevant files anywhere in the answer's first `depths` files. `answers` maps an arm to each
    answered query's agent-facing text and ranked files; a hit-less arm has no value (None)."""
    relevant = _relevant(queries, judged)
    out: dict[str, Any] = {}
    for arm_name, by_query in answers.items():
        row: dict[str, Any] = {"answered": len(by_query)}
        files_per_answer = [len(list(dict.fromkeys(files))) for _, files in by_query.values()]
        row["mean_files"] = sum(files_per_answer) / len(files_per_answer) if files_per_answer else 0.0
        for counter_name, count in counters.items():
            total = sum(count(text) for text, _ in by_query.values())
            row[counter_name] = {"mean_tokens": total / len(by_query) if by_query else None}
            for depth in depths:
                found = sum(
                    len(set(list(dict.fromkeys(files))[:depth]) & relevant[qid]) for qid, (_, files) in by_query.items()
                )
                row[counter_name][f"per_hit_at_{depth}"] = total / found if found else None
        out[arm_name] = row
    return out


def outside_export(
    arms: Mapping[str, Mapping[str, Any]], exported: Collection[str], *, depth: int = JUDGED_DEPTH
) -> dict[str, float]:
    """Per arm, the share of its top-`depth` files that are not in `exported` (repo/path): the file list the proofs
    were checked against. Such a file can be graded by a judge but was never proof-labelled."""
    out: dict[str, float] = {}
    for name, arm in arms.items():
        top = [f for files in _answered(arm).values() for f in files[:depth]]
        if top:
            out[name] = sum(f not in exported for f in top) / len(top)
    return out


def _repo_of(name: str) -> str:
    return "/".join(name.split("/")[:3])


def pick_decoys(
    queries: Sequence[SeedQuery], names: Collection[str], *, per_query: int = 5, seed: str = "o17"
) -> dict[str, list[str]]:
    """For each query, up to `per_query` files of the repos its relevant files live in that are not relevant, chosen
    by the order of a hash of `seed`, the query id and the file name: the same pick on every run, and none made by
    looking at an answer."""
    by_repo: dict[str, list[str]] = defaultdict(list)
    for name in sorted(names):
        by_repo[_repo_of(name)].append(name)
    picks: dict[str, list[str]] = {}
    for q in queries:
        repos = {_repo_of(f) for f in q.relevant}
        pool = [name for repo in sorted(repos) for name in by_repo[repo] if name not in q.relevant]
        pool.sort(key=lambda name: hashlib.sha256(f"{seed}:{q.id}:{name}".encode()).hexdigest())
        picks[q.id] = pool[:per_query]
    return picks


def keyword_presence(
    queries: Sequence[SeedQuery],
    read_file: Callable[[str], str | None],
    decoys: Mapping[str, Sequence[str]] | None = None,
) -> dict[str, Any]:
    """How many of each query's keyword terms occur (case-insensitively) in the files it was written for, from
    `read_file(repo/path)` (None for a file it cannot read). `mean` and `all_terms_present` count a term when any
    relevant file holds it; `per_file_mean` is the share per relevant file, averaged. With `decoys` (query id to
    other files of its repos, `pick_decoys`) the same per-file share is taken over them, so the figure has a baseline:
    terms a lexical tool can match in a relevant file that any file of the repo would also hold are no advantage.
    `per_query` is each query's union share, for `split_by_presence`."""
    per_stratum: dict[str, list[float]] = defaultdict(list)
    per_query: dict[str, float] = {}
    per_file: list[float] = []
    per_decoy: list[float] = []
    skipped = 0

    def shares(terms: Sequence[str], texts: Sequence[str]) -> list[float]:
        return [sum(term in text for term in terms) / len(terms) for text in texts]

    for q in queries:
        terms = [t.casefold() for t in keywords(q.query).split()]
        texts = [t.casefold() for f in q.relevant if (t := read_file(f)) is not None]
        if not terms or not texts:
            skipped += 1
            continue
        union = sum(any(term in text for text in texts) for term in terms) / len(terms)
        per_stratum[q.stratum or UNLABELLED].append(union)
        per_query[q.id] = union
        per_file.append(sum(shares(terms, texts)) / len(texts))
        others = [t.casefold() for f in (decoys or {}).get(q.id, ()) if (t := read_file(f)) is not None]
        if others:
            per_decoy.append(sum(shares(terms, others)) / len(others))
    every = [v for values in per_stratum.values() for v in values]
    return {
        "queries": len(every),
        "skipped": skipped,
        "mean": sum(every) / len(every) if every else None,
        "all_terms_present": sum(v == 1.0 for v in every) / len(every) if every else None,
        "by_stratum": {s: sum(v) / len(v) for s, v in sorted(per_stratum.items())},
        "per_file_mean": sum(per_file) / len(per_file) if per_file else None,
        "decoy_per_file_mean": sum(per_decoy) / len(per_decoy) if per_decoy else None,
        "decoy_queries": len(per_decoy),
        "per_query": per_query,
    }


def _counter(encoding: Any) -> Callable[[str], int]:
    """A token counter over a tiktoken encoding; special-token text counts as ordinary text, as the report counts it."""
    return lambda text: len(encoding.encode(text, disallowed_special=()))


def _load_arms(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    arms = data.get("arms") if isinstance(data, dict) else None
    if not isinstance(arms, dict):
        raise ValueError(f"{path}: not a rankings artifact (bench.rerun rankings)")
    return arms


def _export_texts(path: Path) -> dict[str, str]:
    """The bake-off export's files (`repo/path` to text): the file list the proofs were checked against."""
    rows = (json.loads(line) for line in path.read_text("utf-8").splitlines())
    return {f"{row['repo']}/{row['path']}": row.get("text") or "" for row in rows}


def _agent_answers(
    store_dir: Path, queries: Sequence[SeedQuery], pins: Mapping[str, str]
) -> dict[str, dict[str, tuple[str, tuple[str, ...]]]]:
    """For the arms whose answer an agent reads in full (ours, GitHub, searchcode), each answered query's text and
    ranked files, from the recorded answers; an arm or a query with no recorded answer is left out."""
    from engineering_corpus.bench.public import AGENT_FACING, track_plan
    from engineering_corpus.bench.store import ReplayError, Store
    from engineering_corpus.bench.tools import ours_request, parse_ours

    store = Store(store_dir)
    out: dict[str, dict[str, tuple[str, tuple[str, ...]]]] = {}
    for tool, form in ARMS:
        if tool == OURS:
            requests, parse = [ours_request(q) for q in queries], parse_ours
        elif tool in AGENT_FACING:
            build, parse = track_plan(tool, "A")
            requests = build(tool, queries, form, pins)
        else:
            continue
        answers: dict[str, tuple[str, tuple[str, ...]]] = {}
        for request in requests:
            try:
                raw = store.get(request)
            except ReplayError as exc:
                if exc.kind != "missing":
                    raise
                continue
            answer = parse(raw)  # type: ignore[arg-type]
            if answer.status != "error":
                answers[str(request["query_id"])] = (answer.text, answer.files)
        if answers:
            out[f"{tool}/{form}"] = answers
    return out


def _grades(folder: Path) -> dict[str, int]:
    """A judge's grade files (`<pair id><tab><grade>` per line) as one map."""
    out: dict[str, int] = {}
    for tsv in sorted(folder.glob("*.tsv")):
        for line in tsv.read_text(encoding="utf-8").splitlines():
            pair, _, grade = line.partition("\t")
            if pair and grade.strip().isdigit():
                out[pair] = int(grade)
    return out


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m engineering_corpus.bench.validity",
        description="measure the benchmark's threats to validity from a rerun's published files",
    )
    parser.add_argument("--rankings", type=Path, required=True, help="track A's rankings (bench.rerun rankings)")
    parser.add_argument("--labels", type=Path, required=True, help="the judge's grades, {query id: {file: 0-3}}")
    parser.add_argument("--queries", type=Path, action="append", help="query files (default: the frozen two)")
    parser.add_argument("--export", type=Path, help="the bake-off's files.jsonl: outside_export, keyword_presence")
    parser.add_argument("--store", type=Path, help="the recorded answers: the token metric's sensitivity")
    parser.add_argument("--seeds", type=Path, help="eval/seed_queries.toml: the queries the engine was developed on")
    parser.add_argument("--pins", type=Path, default=Path("bakeoff/corpus.toml"), help="pinned commits (Sourcegraph)")
    parser.add_argument("--judge-a", type=Path, help="one judge's grade files, with --judge-b and --pairs")
    parser.add_argument("--judge-b", type=Path, help="another judge's grade files")
    parser.add_argument("--pairs", type=Path, help="the judge pool's pairs.jsonl, for the judges' label sensitivity")
    parser.add_argument("--out", type=Path, help="write the measurements as JSON")
    args = parser.parse_args(argv)
    from engineering_corpus.bench.pool import DEFAULT_QUERIES
    from engineering_corpus.bench.tools import track_a

    queries = track_a(merged_queries(args.queries or DEFAULT_QUERIES))
    judged = load_judged(args.labels)
    try:
        arms = _load_arms(args.rankings)
    except (OSError, ValueError) as exc:
        print(f"corpus: {exc}", file=sys.stderr)
        return 1
    result: dict[str, Any] = {
        "pool": pool_sensitivity(arms, queries, judged),
        "depth": depth_profile(arms),
        "equal_depth": equal_depth(arms, queries, judged),
        "labels": label_sensitivity(arms, queries, judged),
    }
    lossy = [name for name, arm in arms.items() if arm["rankings"] and arm["failed"]]
    result["partial"] = [partial_answers(arms, queries, judged, name) for name in lossy]
    if OURS_ARM in arms:
        result["wins"] = {
            name: win_table(arms[OURS_ARM], arm, queries, judged)
            for name, arm in arms.items()
            if name != OURS_ARM and arm["rankings"]
        }
    if args.export is not None:
        texts = _export_texts(args.export)
        result["outside_export"] = outside_export(arms, texts.keys())
        presence = keyword_presence(queries, texts.get, pick_decoys(queries, texts.keys()))
        result["keyword_presence"] = {k: v for k, v in presence.items() if k != "per_query"}
        result["presence_split"] = {
            name: split_by_presence(arm, queries, judged, presence["per_query"])
            for name, arm in arms.items()
            if arm["rankings"]
        }
    if args.seeds is not None:
        seeds = {q.id for q in load_queries(args.seeds)}
        in_gate = {q.id for q in queries}
        result["seed_split"] = {
            name: split_queries(arm, queries, judged, {"seed": seeds & in_gate, "other": in_gate - seeds})
            for name, arm in arms.items()
            if arm["rankings"]
        }
    if args.store is not None:
        import tiktoken

        from engineering_corpus.bench.public import pins_from

        counters = {name: _counter(tiktoken.get_encoding(name)) for name in ("o200k_base", "cl100k_base")}
        result["tokens"] = token_sensitivity(
            _agent_answers(args.store, queries, pins_from(args.pins)), queries, judged, counters
        )
    if args.judge_a is not None and args.judge_b is not None:
        first, second = _grades(args.judge_a), _grades(args.judge_b)
        result["judges"] = judge_agreement(first, second)
        if args.pairs is not None:
            pairs = {row["pair"]: row for row in map(json.loads, args.pairs.read_text("utf-8").splitlines())}
            result["judge_sensitivity"] = judge_sensitivity(arms, queries, pairs, first, second)
    text = json.dumps(result, indent=1, sort_keys=True) + "\n"
    if args.out is not None:
        args.out.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
