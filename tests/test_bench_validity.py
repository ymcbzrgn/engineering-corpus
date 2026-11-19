"""The benchmark's threats to validity, measured from what a rerun publishes: pool sensitivity, the
depth each tool returns, per-repo wins, the queries a lossy tool lost, judge agreement, files outside the
proof-checked export, and the keyword terms present in the relevant files. The arms are small hand-made rankings."""

import json
from pathlib import Path

import pytest

from engineering_corpus.bench.store import Store
from engineering_corpus.bench.tools import ours_request
from engineering_corpus.bench.validity import (
    OURS_ARM,
    _cluster_gap,
    depth_profile,
    equal_depth,
    judge_agreement,
    judge_sensitivity,
    keyword_presence,
    label_sensitivity,
    main,
    outside_export,
    partial_answers,
    pick_decoys,
    pool_sensitivity,
    split_by_presence,
    split_queries,
    token_sensitivity,
    win_table,
)
from engineering_corpus.evaluate import SeedQuery

R1, R2 = "github.com/a/one", "github.com/b/two"
F = [f"{R1}/f{i}.py" for i in range(30)]
G = [f"{R2}/g{i}.py" for i in range(30)]
QUERIES = [
    SeedQuery("q1", "sign a value", (F[0],), "how-to"),
    SeedQuery("q2", "walk a tree", (G[0],), "how-to"),
    SeedQuery("q3", "parse the config file", (G[1],), "config-docs"),
]
JUDGED = {"q1": {F[1]: 0}, "q2": {G[2]: 3}, "q3": {}}


def arm(rankings: dict[str, list[str]], failed: tuple[str, ...] = ()) -> dict[str, object]:
    return {"rankings": rankings, "failed": list(failed)}


OURS = arm({"q1": [F[0], F[1]], "q2": [G[0], G[2]], "q3": [G[1], G[5]]})
THEIRS_Q1 = [F[3], F[0]]
THEIRS = arm({"q1": THEIRS_Q1, "q2": [G[7]], "q3": []})


def test_the_pool_bounds_set_a_tool_s_published_score_against_its_unjudged_files_counted_relevant() -> None:
    got = pool_sensitivity({OURS_ARM: OURS, "other": THEIRS}, QUERIES, JUDGED)
    other = got["other"]
    # q1: F[3] is unjudged and q3 has no files; published recall@20 is the proofs and graded-relevant found.
    assert other["answered"] == 3
    assert other["published"]["recall@20"] == pytest.approx((1.0 + 0.0 + 0.0) / 3)
    # Counted relevant, q1's F[3] and q2's G[7] join the labels: q1 recall 2/2, q2 1/3 (G[0], G[2] unfound still).
    assert other["generous"]["recall@20"] == pytest.approx((1.0 + 1 / 3 + 0.0) / 3)
    # nDCG can fall when relevant files are added, so the best case is the higher of the two per metric.
    for metric in other["published"]:
        assert other["best_case"][metric] == max(other["published"][metric], other["generous"][metric])
    # q1 returns two files, q2 one: unjudged are F[3] (q1) and G[7] (q2): 2 of 3 files shown in the top 10 of q1, q2.
    assert other["unjudged_at_10"] == pytest.approx(2 / 3)
    assert got[OURS_ARM]["unjudged_at_10"] == pytest.approx(1 / 6)  # only G[5] is unjudged among its six files


def test_the_generous_case_counts_unjudged_files_down_to_the_depth_asked_and_the_shares_follow_it() -> None:
    deep = arm({"q2": [G[8], G[9], G[0]]})  # two unjudged files before the one relevant file
    got = pool_sensitivity({"deep": deep}, QUERIES, JUDGED)["deep"]
    assert got["published"]["recall@20"] == pytest.approx(1 / 2)  # G0 of {G0, G2}
    assert got["generous"]["recall@20"] == pytest.approx(3 / 4)  # G8, G9 join: G0, G8, G9 of {G0, G2, G8, G9}
    assert pool_sensitivity({"deep": deep}, QUERIES, JUDGED, depth=1)["deep"]["generous"]["recall@20"] == pytest.approx(
        2 / 3
    )
    # The unjudged shares are over the top 10 and the top 20 separately: F0 is the proof, F1 to F5 are graded, F6 to
    # F12 are not, so 4 of the first ten files are unjudged (not 4 of 13) and 7 of the 13 in the top 20.
    judged = {"q1": {F[i]: 0 for i in range(1, 6)}}
    long = pool_sensitivity({"long": arm({"q1": F[:13]})}, QUERIES, judged)["long"]
    assert long["unjudged_at_10"] == pytest.approx(4 / 10) and long["unjudged_at_20"] == pytest.approx(7 / 13)


def test_the_headline_compares_our_published_score_with_the_best_case_of_every_other_arm() -> None:
    got = pool_sensitivity({OURS_ARM: OURS, "other": THEIRS, "third": arm({"q1": [F[0]]})}, QUERIES, JUDGED)
    head = got["headline"]["recall@20"]
    assert head["ours_published"] == got[OURS_ARM]["published"]["recall@20"]
    assert head["best_other_best_case"] == max(
        got["other"]["best_case"]["recall@20"], got["third"]["best_case"]["recall@20"]
    )
    assert head["best_other"] in {"other", "third"}
    assert "headline" not in pool_sensitivity({OURS_ARM: OURS}, QUERIES, JUDGED)


def test_an_arm_that_answered_nothing_is_left_out_of_the_pool_table() -> None:
    assert "none" not in pool_sensitivity({OURS_ARM: OURS, "none": arm({}, ("q1", "q2", "q3"))}, QUERIES, JUDGED)


def test_the_depth_profile_counts_the_files_an_answer_holds_against_the_cutoff() -> None:
    wide = arm({"q1": F[:20], "q2": F[:25], "q3": []})
    got = depth_profile({"wide": wide, OURS_ARM: OURS})
    assert got["wide"]["mean_files"] == pytest.approx(15.0)
    assert got["wide"]["share_empty"] == pytest.approx(1 / 3)
    assert got["wide"]["share_below_20"] == pytest.approx(1 / 3)  # the empty one; 20 and 25 files are not below 20
    assert got[OURS_ARM]["share_below_20"] == 1.0 and got[OURS_ARM]["answered"] == 3
    assert "none" not in depth_profile({"none": arm({}, ("q1",))})
    assert depth_profile({"short": arm({"q1": [F[0]], "q2": []})})["short"]["share_empty"] == pytest.approx(1 / 2)


def test_equal_depth_scores_every_arm_at_the_depths_all_tools_reach() -> None:
    got = equal_depth({OURS_ARM: OURS, "other": THEIRS}, QUERIES, JUDGED, ks=(1, 2))
    assert set(got[OURS_ARM]) == {"recall@1", "ndcg@1", "recall@2", "ndcg@2"}
    assert got[OURS_ARM]["recall@1"] == pytest.approx((1.0 + 0.5 + 1.0) / 3)  # q2 has two relevant files
    # q1's proof is at rank 2 for the other arm, q2 and q3 have none: recall@1 0, recall@2 (1 / 2 relevant... 1.0) / 3.
    assert got["other"]["recall@1"] == pytest.approx(0.0)
    assert got["other"]["recall@2"] == pytest.approx(1 / 3)


def test_the_win_table_counts_repos_not_queries_and_uses_only_the_queries_both_answered() -> None:
    table = win_table(OURS, THEIRS, QUERIES, JUDGED)
    assert table["queries"] == 3
    assert set(table["repos"]) == {R1, R2}
    assert set(table["strata"]) == {"how-to", "config-docs"}
    assert table["repos"][R1]["queries"] == 1 and table["repos"][R2]["queries"] == 2
    # q1: the other arm finds the proof at rank 2, so recall@20 ties and mrr does not; in b/two it finds nothing.
    assert table["repos"][R1]["ours"]["recall@20"] == 1.0 and table["repos"][R1]["other"]["recall@20"] == 1.0
    assert table["repos"][R1]["ours"]["mrr"] == 1.0 and table["repos"][R1]["other"]["mrr"] == 0.5
    assert table["repos"][R2]["other"]["recall@20"] == 0.0
    assert table["repos_ahead"]["recall@20"] == 1 and table["repos_tied"]["recall@20"] == 1
    assert table["repos_ahead"]["mrr"] == 2
    assert table["strata"]["config-docs"]["queries"] == 1
    # Queries the other arm lost are not compared.
    lossy = arm({"q1": [F[0]]}, ("q2", "q3"))
    small = win_table(OURS, lossy, QUERIES, JUDGED)
    assert small["queries"] == 1 and set(small["repos"]) == {R1}


def test_the_win_table_reports_a_tie_as_a_tie_not_a_win() -> None:
    table = win_table(OURS, OURS, QUERIES, JUDGED)
    assert table["repos_ahead"]["recall@20"] == 0 and table["repos_tied"]["recall@20"] == 2


def test_partial_answers_name_where_the_losses_fall_and_how_the_others_score_on_them() -> None:
    lossy = arm({"q1": [F[0]], "q2": [G[0]]}, ("q3",))
    got = partial_answers({"lossy": lossy, OURS_ARM: OURS}, QUERIES, JUDGED, "lossy")
    assert (got["answered"], got["failed"]) == (2, 1)
    assert got["failed_by_stratum"] == {"config-docs": 1} and got["failed_by_repo"] == {R2: 1}
    ours = got["others"][OURS_ARM]
    assert ours["on_answered"]["recall@20"] == pytest.approx(1.0) and ours["on_failed"]["recall@20"] == pytest.approx(
        1.0
    )
    assert got["lossy_on_answered"]["recall@20"] == pytest.approx(0.75)  # q2: one of its two relevant files
    assert "lossy" not in got["others"]
    # An arm that answered none of the lost queries has nothing to show for them.
    assert (
        partial_answers({"lossy": lossy, "x": arm({"q1": [F[0]]})}, QUERIES, JUDGED, "lossy")["others"]["x"][
            "on_failed"
        ]
        is None
    )


def test_the_judge_agreement_is_kappa_and_the_share_that_disagree_about_relevance() -> None:
    same = {"p1": 0, "p2": 1, "p3": 2, "p4": 3}
    assert judge_agreement(same, same) == {
        "pairs": 4,
        "kappa": pytest.approx(1.0),
        "differ": 0.0,
        "disagree_on_relevance": 0.0,
    }
    other = {"p1": 0, "p2": 2, "p3": 1, "p4": 3, "p9": 3}  # p9 is not shared; p2 and p3 cross the grade-2 line
    got = judge_agreement(same, other)
    assert got["pairs"] == 4 and got["differ"] == pytest.approx(0.5)
    assert got["disagree_on_relevance"] == pytest.approx(0.5)
    # Two of four pairs one grade off: the quadratic weights give 1 - (2/9) / (40/36) = 0.8 exactly.
    assert got["kappa"] == pytest.approx(0.8)
    # One grade apart on the same side of the line is a difference, not a disagreement about relevance.
    near = judge_agreement({"p1": 0, "p2": 2}, {"p1": 1, "p2": 3})
    assert near["differ"] == 1.0 and near["disagree_on_relevance"] == 0.0
    with pytest.raises(ValueError, match="share no pair"):
        judge_agreement({"p1": 1}, {"p2": 1})


def test_the_kappa_of_two_judges_that_never_agree_is_below_zero() -> None:
    assert judge_agreement({"a": 0, "b": 3}, {"a": 3, "b": 0})["kappa"] < 0


def test_outside_export_is_the_share_of_top_files_the_proofs_were_never_checked_against() -> None:
    arms = {"a": arm({"q1": [F[0], F[1], "github.com/a/one/new.py"], "q2": [G[0]]}), "none": arm({})}
    got = outside_export(arms, {F[0], F[1], G[0]})
    assert got == {"a": pytest.approx(1 / 4)}
    assert outside_export(arms, {F[0], F[1], G[0]}, depth=1) == {"a": 0.0}
    # The default depth is the judged one, 10: the fifth file of a long answer is read.
    long = {"b": arm({"q1": [F[0], F[1], F[2], F[3], "x/y/z.py"]})}
    assert outside_export(long, {F[0], F[1], F[2], F[3]}) == {"b": pytest.approx(1 / 5)}


def test_keyword_presence_counts_the_query_terms_found_in_the_relevant_files() -> None:
    texts = {F[0]: "def SIGN(Value): hmac signature", G[0]: "walk the tree", G[1]: "nothing here"}
    got = keyword_presence(QUERIES, texts.get)
    # q1 terms (sign, value): both in F[0]; q2 (walk, tree): both in G[0]; q3 (parse, config, file): none in G[1].
    assert got["queries"] == 3 and got["skipped"] == 0
    assert got["by_stratum"] == {"config-docs": 0.0, "how-to": 1.0}
    assert got["mean"] == pytest.approx(2 / 3) and got["all_terms_present"] == pytest.approx(2 / 3)
    # A term counts when any relevant file holds it, not only when every one does.
    two = [SeedQuery("q4", "walk a tree", (G[0], G[1]), "how-to")]
    assert keyword_presence(two, texts.get)["mean"] == 1.0
    # A file that cannot be read leaves its query out instead of counting as a miss.
    assert keyword_presence(QUERIES, lambda path: None) == {
        "queries": 0,
        "skipped": 3,
        "mean": None,
        "all_terms_present": None,
        "by_stratum": {},
        "per_file_mean": None,
        "decoy_per_file_mean": None,
        "decoy_queries": 0,
        "per_query": {},
    }


def test_the_command_writes_every_measurement_from_the_published_files(tmp_path: Path) -> None:
    rankings = tmp_path / "rankings.json"
    rankings.write_text(
        json.dumps(
            {
                "schema": 1,
                "track": "A",
                "arms": {
                    OURS_ARM: OURS,
                    "other/keywords": arm({"q1": THEIRS_Q1}, ("q2", "q3")),
                    "dead/query": arm({}, ("q1", "q2", "q3")),
                },
            }
        ),
        encoding="utf-8",
    )
    labels = tmp_path / "labels.json"
    labels.write_text(json.dumps(JUDGED), encoding="utf-8")
    queries = tmp_path / "q.toml"
    queries.write_text(
        "\n".join(
            f'[[queries]]\nid = "{q.id}"\nquery = "{q.query}"\nrelevant = {json.dumps(list(q.relevant))}\n'
            f'stratum = "{q.stratum}"\n'
            for q in QUERIES
        ),
        encoding="utf-8",
    )
    export = tmp_path / "files.jsonl"
    export.write_text(
        "\n".join(json.dumps({"repo": R1, "path": p, "text": ""}) for p in ("f0.py", "f1.py", "f3.py")),
        encoding="utf-8",
    )
    out = tmp_path / "validity.json"
    argv = ["--rankings", str(rankings), "--labels", str(labels), "--queries", str(queries), "--export", str(export)]
    assert main([*argv, "--out", str(out)]) == 0
    got = json.loads(out.read_text(encoding="utf-8"))
    assert set(got) == {
        "pool",
        "depth",
        "equal_depth",
        "labels",
        "partial",
        "wins",
        "outside_export",
        "keyword_presence",
        "presence_split",
    }
    assert "per_query" not in got["keyword_presence"] and set(got["presence_split"]) == {OURS_ARM, "other/keywords"}
    # q1's file is in the export (an empty text holds no term), q2's and q3's files are not: skipped, not misses.
    assert got["keyword_presence"]["queries"] == 1 and got["keyword_presence"]["skipped"] == 2
    assert got["keyword_presence"]["mean"] == 0.0
    assert [p["arm"] for p in got["partial"]] == ["other/keywords"]
    assert set(got["wins"]) == {"other/keywords"}
    # Ours returns six files, F0 and F1 are in the export given (repo and path), the g files are not.
    assert got["outside_export"][OURS_ARM] == pytest.approx(4 / 6)
    assert "dead/query" not in got["wins"] and "dead/query" not in got["outside_export"]
    # Judges: two folders of grade files.
    judge_a, judge_b = tmp_path / "a", tmp_path / "b"
    judge_a.mkdir()
    judge_b.mkdir()
    (judge_a / "r1.tsv").write_text("pair\tgrade\np1\t3\np2\t0\n", encoding="utf-8")  # a header line is skipped
    (judge_b / "r1.tsv").write_text("p1\t3\np2\t1\n", encoding="utf-8")
    assert main([*argv, "--judge-a", str(judge_a), "--judge-b", str(judge_b), "--out", str(out)]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["judges"]["pairs"] == 2
    # With the pool's pairs, the same rankings are scored under each judge's labels.
    pairs = tmp_path / "pairs.jsonl"
    pairs.write_text("\n".join(json.dumps(row) for row in PAIRS.values()), encoding="utf-8")
    (judge_a / "r1.tsv").write_text("p1\t0\np2\t3\np3\t0\n", encoding="utf-8")
    (judge_b / "r1.tsv").write_text("p1\t0\np2\t0\np3\t0\n", encoding="utf-8")
    judges = ["--judge-a", str(judge_a), "--judge-b", str(judge_b), "--pairs", str(pairs), "--out", str(out)]
    assert main([*argv, *judges]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["judge_sensitivity"]["pairs"] == 3
    # Seed queries: here the file of queries doubles as the seed file, so every answered query is a seed.
    assert main([*argv, "--seeds", str(queries), "--out", str(out)]) == 0
    split = json.loads(out.read_text(encoding="utf-8"))["seed_split"][OURS_ARM]
    assert split["seed"]["queries"] == 3 and split["other"] == {"queries": 0, "metrics": None}


def test_the_command_measures_the_token_metric_from_the_recorded_answers(tmp_path: Path) -> None:
    rankings, labels, out = tmp_path / "rankings.json", tmp_path / "labels.json", tmp_path / "validity.json"
    rankings.write_text(json.dumps({"schema": 1, "track": "A", "arms": {OURS_ARM: OURS}}), encoding="utf-8")
    labels.write_text(json.dumps(JUDGED), encoding="utf-8")
    queries = tmp_path / "q.toml"
    queries.write_text(
        "\n".join(
            f'[[queries]]\nid = "{q.id}"\nquery = "{q.query}"\nrelevant = {json.dumps(list(q.relevant))}\n'
            f'stratum = "{q.stratum}"\n'
            for q in QUERIES
        ),
        encoding="utf-8",
    )
    pins = tmp_path / "pins.toml"
    pins.write_text(
        f'[[repos]]\nurl = "https://{R1}"\ndefault_branch = "main"\ncommit = "{"a" * 40}"\n'
        f'[[repos]]\nurl = "https://{R2}"\ndefault_branch = "main"\ncommit = "{"b" * 40}"\n',
        encoding="utf-8",
    )
    store = Store(tmp_path / "answers")
    for q in QUERIES:
        files = OURS["rankings"][q.id]
        hits = [{"repo": "/".join(f.split("/")[:3]), "path": "/".join(f.split("/")[3:])} for f in files]
        raw = {"is_error": False, "text": ["hits for " + q.id], "structured": {"hits": hits}, "latency_ms": 1.0}
        store.put(ours_request(q), raw, now="2026-11-12T00:00:00Z")
    argv = ["--rankings", str(rankings), "--labels", str(labels), "--queries", str(queries), "--out", str(out)]
    assert main([*argv, "--store", str(store.root), "--pins", str(pins)]) == 0
    tokens = json.loads(out.read_text(encoding="utf-8"))["tokens"]
    assert set(tokens) == {OURS_ARM}  # only the arms whose answer an agent reads, and only the recorded ones
    assert tokens[OURS_ARM]["answered"] == 3 and set(tokens[OURS_ARM]) >= {"o200k_base", "cl100k_base", "mean_files"}
    assert tokens[OURS_ARM]["o200k_base"]["mean_tokens"] > 0


def test_the_command_refuses_a_file_that_is_not_a_rankings_artifact(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    bad, labels = tmp_path / "bad.json", tmp_path / "labels.json"
    bad.write_text("[]", encoding="utf-8")
    labels.write_text("{}", encoding="utf-8")
    assert main(["--rankings", str(bad), "--labels", str(labels)]) == 1
    assert "not a rankings artifact" in capsys.readouterr().err


PAIRS = {
    "p1": {"pair": "p1", "query_id": "q1", "file": F[1]},
    "p2": {"pair": "p2", "query_id": "q2", "file": G[5]},
    "p3": {"pair": "p3", "query_id": "q3", "file": G[2]},
}


def test_judge_sensitivity_scores_the_same_rankings_under_each_judge_s_labels() -> None:
    # q2's G5 is relevant to the generous judge only; q1's F1 and q3's G2 to both or neither.
    lenient = {"p1": 0, "p2": 3, "p3": 0}
    strict = {"p1": 0, "p2": 0, "p3": 0}
    got = judge_sensitivity({OURS_ARM: OURS, "other": THEIRS}, QUERIES, PAIRS, lenient, strict)
    assert got["pairs"] == 3
    ours = got["arms"][OURS_ARM]
    # Ours returns G5 in q2, so the lenient labels give q2 two more relevant files to find than the proofs alone.
    assert ours["first"]["recall@20"] != ours["second"]["recall@20"]
    assert ours["second"]["recall@20"] == pytest.approx(1.0)  # proofs only (no grade reaches 2)
    assert set(got["order"]) == {"first", "second"} and set(got["order"]["first"]) == {"recall@20", "ndcg@10", "mrr"}
    assert got["order"]["first"]["recall@20"][0] == OURS_ARM and got["order_changed"] is False


def test_judge_sensitivity_reports_a_changed_order_and_refuses_judges_with_no_pair_in_common() -> None:
    # Under the first judge the other arm's unjudged-looking file G7 is relevant, under the second it is not.
    pairs = {**PAIRS, "p4": {"pair": "p4", "query_id": "q2", "file": G[7]}}
    first = {"p1": 0, "p2": 0, "p3": 0, "p4": 3}
    second = {"p1": 0, "p2": 0, "p3": 0, "p4": 0}
    swapped = {"a": arm({"q2": [G[7]]}), "b": arm({"q2": [G[0]]})}
    got = judge_sensitivity(swapped, QUERIES, pairs, first, second)
    # First judge: both find 1 of 2 relevant files (a tie, so the order asked); second judge: only b finds its file.
    assert got["order"]["first"]["recall@20"] == ["a", "b"]
    assert got["order"]["second"]["recall@20"] == ["b", "a"]
    assert got["order_changed"] is True
    # A change in the order of nDCG and MRR alone counts too: both arms find G0 and G7, but b ranks G7 first.
    reversed_arms = {"b": arm({"q2": [G[7], G[0]]}), "a": arm({"q2": [G[0], G[7]]})}
    same_recall = judge_sensitivity(reversed_arms, QUERIES, pairs, first, second)
    assert same_recall["order"]["first"]["recall@20"] == same_recall["order"]["second"]["recall@20"]
    assert same_recall["order"]["first"]["mrr"] == ["b", "a"] and same_recall["order"]["second"]["mrr"] == ["a", "b"]
    assert same_recall["order_changed"] is True
    with pytest.raises(ValueError, match="share no pooled pair"):
        judge_sensitivity({OURS_ARM: OURS}, QUERIES, PAIRS, {"p1": 1}, {"p9": 1})
    with pytest.raises(ValueError, match="share no pooled pair"):
        judge_sensitivity({OURS_ARM: OURS}, QUERIES, {}, {"p1": 1}, {"p1": 1})


def test_tokens_per_relevant_hit_under_each_tokenizer_and_each_credit_depth() -> None:
    # Ours pays for 6 files and finds its relevant file at rank 5; the other pays for 1 file and finds it at rank 1.
    answers = {
        "wide": {"q1": ("a" * 6, [F[5], F[4], F[3], F[2], F[0], F[6]])},
        "narrow": {"q1": ("a" * 2, [F[0]])},
    }
    counters = {"chars": len, "halves": lambda text: len(text) // 2}
    got = token_sensitivity(answers, QUERIES, JUDGED, counters, depths=(3, 6))
    assert got["narrow"]["chars"] == {"mean_tokens": 2.0, "per_hit_at_3": 2.0, "per_hit_at_6": 2.0}
    # The relevant file is at rank 5: no credit inside the first 3, full credit inside 6; half the cost in "halves".
    assert got["wide"]["chars"] == {"mean_tokens": 6.0, "per_hit_at_3": None, "per_hit_at_6": 6.0}
    assert got["wide"]["halves"] == {"mean_tokens": 3.0, "per_hit_at_3": None, "per_hit_at_6": 3.0}
    assert got["wide"]["mean_files"] == 6.0 and got["narrow"]["mean_files"] == 1.0 and got["wide"]["answered"] == 1


def test_token_sensitivity_counts_every_answered_query_s_text_over_all_the_hits_found() -> None:
    answers = {"a": {"q1": ("x" * 10, [F[0]]), "q2": ("x" * 30, [G[0], G[2], G[9]])}}
    got = token_sensitivity(answers, QUERIES, JUDGED, {"chars": len}, depths=(10,))["a"]
    # q1 finds 1 relevant file (F0), q2 finds 2 (G0 and the graded G2): 40 characters over 3 hits.
    assert got["chars"]["mean_tokens"] == 20.0 and got["chars"]["per_hit_at_10"] == pytest.approx(40 / 3)
    assert token_sensitivity({"none": {}}, QUERIES, JUDGED, {"chars": len})["none"]["chars"]["mean_tokens"] is None


def test_the_per_file_share_has_a_baseline_in_other_files_of_the_same_repos() -> None:
    texts = {
        F[0]: "sign value",  # q1's only relevant file holds both terms
        F[9]: "sign",  # a decoy of q1's repo: one of two terms
        F[8]: "nothing",
        G[0]: "walk tree",
        G[1]: "config parse file",
        G[9]: "walk",
    }
    decoys = {"q1": [F[9], F[8], F[7]], "q2": [G[9]], "q3": [G[9]]}  # F7 cannot be read: left out
    got = keyword_presence(QUERIES, texts.get, decoys)
    assert got["per_file_mean"] == pytest.approx(1.0)
    # q1: (1/2 + 0) / 2 = 0.25; q2: terms walk, tree, G9 holds one of two: 0.5; q3: G9 holds none of its 3 terms: 0.
    assert got["decoy_queries"] == 3 and got["decoy_per_file_mean"] == pytest.approx((0.25 + 0.5 + 0.0) / 3)
    # Two relevant files: the per-file share averages them, while the union share counts a term found in either.
    two = [SeedQuery("q4", "walk a tree", (G[0], G[9]), "how-to")]
    got = keyword_presence(two, texts.get)
    assert got["per_file_mean"] == pytest.approx((1.0 + 0.5) / 2) and got["mean"] == pytest.approx(1.0)


def test_decoys_are_other_files_of_the_query_s_repos_and_the_same_on_every_run() -> None:
    names = [*F[:12], *G[:12], "github.com/c/three/x.py"]
    picks = pick_decoys(QUERIES, names, per_query=4)
    assert picks == pick_decoys(QUERIES, names, per_query=4)
    assert picks != pick_decoys(QUERIES, names, per_query=4, seed="other")
    for q in QUERIES:
        assert len(picks[q.id]) == 4 and len(set(picks[q.id])) == 4
        assert not set(picks[q.id]) & set(q.relevant)
        assert {"/".join(f.split("/")[:3]) for f in picks[q.id]} == {"/".join(f.split("/")[:3]) for f in q.relevant}
    assert len(pick_decoys(QUERIES[:1], [F[0], F[1]], per_query=4)["q1"]) == 1  # fewer files than asked for


def test_the_split_by_presence_scores_the_queries_whose_terms_all_occur_apart_from_the_rest() -> None:
    lexical = arm({"q1": [F[0]], "q2": [G[7]], "q3": [G[1]]})
    got = split_by_presence(lexical, QUERIES, JUDGED, {"q1": 1.0, "q2": 0.5, "q3": 1.0})
    assert got["all_terms_present"]["queries"] == 2 and got["some_missing"]["queries"] == 1
    assert got["all_terms_present"]["metrics"]["recall@20"] == pytest.approx(1.0)  # q1 and q3 find their proof
    assert got["some_missing"]["metrics"]["recall@20"] == pytest.approx(0.0)
    # A query with no presence figure (an unreadable file) is in neither group; an empty group has no metrics.
    only = split_by_presence(lexical, QUERIES, JUDGED, {"q1": 1.0})
    assert only["all_terms_present"]["queries"] == 1 and only["some_missing"] == {"queries": 0, "metrics": None}


def test_the_gap_between_two_arms_has_an_interval_from_resampling_repos() -> None:
    gap = win_table(OURS, THEIRS, QUERIES, JUDGED)["gap"]
    assert set(gap) == {"recall@20", "ndcg@10", "mrr"}
    recall = gap["recall@20"]
    # Per-query recall differences: q1 0 (both find the proof), q2 1 and q3 1 (the other arm finds nothing).
    assert recall["repos"] == 2 and recall["low"] <= recall["mean"] <= recall["high"]
    assert recall["mean"] == pytest.approx(2 / 3)
    same = win_table(OURS, OURS, QUERIES, JUDGED)["gap"]["recall@20"]
    assert same["mean"] == 0.0 and same["low"] == 0.0 and same["high"] == 0.0
    # Fixed seed: the same interval on every run.
    assert win_table(OURS, THEIRS, QUERIES, JUDGED)["gap"] == win_table(OURS, THEIRS, QUERIES, JUDGED)["gap"]


def test_keyword_presence_keeps_each_query_s_union_share_for_the_split() -> None:
    texts = {F[0]: "def SIGN(Value)", G[0]: "walk", G[1]: "nothing"}
    got = keyword_presence(QUERIES, texts.get)
    assert got["per_query"] == {"q1": 1.0, "q2": 0.5, "q3": 0.0}


def test_the_token_means_and_the_file_count_are_averages_over_the_answered_queries() -> None:
    answers = {"a": {"q1": ("x" * 10, [F[0], F[1], F[2], F[3], F[4], F[5]]), "q2": ("x" * 30, [G[0], G[1]])}}
    got = token_sensitivity(answers, QUERIES, JUDGED, {"chars": len})["a"]
    assert got["answered"] == 2 and got["mean_files"] == 4.0 and got["chars"]["mean_tokens"] == 20.0


def test_a_decoy_pick_differs_between_two_queries_of_the_same_repo() -> None:
    names = [f"github.com/a/one/f{i}.py" for i in range(40)]
    same = [SeedQuery("x1", "one", ("github.com/a/one/f0.py",)), SeedQuery("x2", "two", ("github.com/a/one/f0.py",))]
    picks = pick_decoys(same, names, per_query=5)
    assert picks["x1"] != picks["x2"]


def test_the_repo_interval_is_the_95_percent_one_and_averages_the_resampled_queries() -> None:
    # Three repos, two where ours leads by 1 and one where it ties: resampled means run from 0 to 1, and a resample
    # of three repos is all-ties with probability 1/27 (above the 2.5% tail), so the 95% interval is the whole range.
    gap = _cluster_gap({"a": [1.0], "b": [1.0], "c": [0.0]})
    assert gap["mean"] == pytest.approx(2 / 3) and gap["repos"] == 3
    assert gap["low"] == 0.0 and gap["high"] == 1.0
    assert _cluster_gap({"a": [0.5, 0.5], "b": [0.5]})["low"] == pytest.approx(0.5)


def test_the_queries_can_be_split_into_named_groups_with_a_score_for_each() -> None:
    got = split_queries(OURS, QUERIES, JUDGED, {"first": {"q1"}, "rest": {"q2", "q3", "q9"}, "none": {"q9"}})
    assert got["first"]["queries"] == 1 and got["rest"]["queries"] == 2  # q9 is not an answered query
    assert got["first"]["metrics"]["recall@20"] == pytest.approx(1.0)
    assert got["none"] == {"queries": 0, "metrics": None}
    # An arm's lost queries are in no group: only answered ones count.
    lossy = arm({"q1": [F[0]]}, ("q2", "q3"))
    assert split_queries(lossy, QUERIES, JUDGED, {"rest": {"q2", "q3"}})["rest"]["queries"] == 0


def test_the_judged_files_move_the_scores_and_can_move_the_order() -> None:
    # q2's G2 is graded 3: the proofs alone make the other arm's G2 answer a miss, the judged labels a hit.
    arms = {"a": arm({"q2": [G[2]]}), "b": arm({"q2": [G[0]]})}
    got = label_sensitivity(arms, QUERIES, JUDGED)
    assert got["arms"]["a"]["proofs_only"]["recall@20"] == 0.0 and got["arms"]["a"]["judged"]["recall@20"] == 0.5
    assert got["arms"]["b"]["proofs_only"]["recall@20"] == 1.0 and got["arms"]["b"]["judged"]["recall@20"] == 0.5
    assert got["order"]["proofs_only"]["recall@20"] == ["b", "a"] and got["order"]["judged"]["recall@20"] == ["a", "b"]
    assert got["order_changed"] is True
    assert label_sensitivity({"a": arms["a"]}, QUERIES, {})["order_changed"] is False
    assert "none" not in label_sensitivity({"none": arm({}, ("q1",)), "a": arms["a"]}, QUERIES, JUDGED)["arms"]
