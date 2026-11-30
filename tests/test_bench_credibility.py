"""The credibility kit: one generated file holds every headline number with its source file, its date, its
caveat and its status, and every number in it traces to a file it can be re-read from. The tests build it from small
fixture files; the last ones build the real kit when the reports are on this machine."""

import hashlib
import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest

from engineering_corpus.bench import public
from engineering_corpus.bench.credibility import (
    README,
    README_ROWS,
    SITE_INTERIM,
    SITE_NAME,
    SOURCE_DIR,
    STATUSES,
    CredibilityError,
    DerivedSpec,
    HeadlineSpec,
    MetricSpec,
    Source,
    TableSpec,
    _agent_level_figures,
    _bound_summary,
    _brief_summary,
    _first_run_summary,
    _slug,
    apply_blocks,
    build,
    check,
    check_published,
    check_site,
    default_specs,
    display_name,
    format_value,
    main,
    publish,
    readme_blocks,
    refresh_sources,
    render_markdown,
    resolve,
    site_export,
    source_dates,
    stale_sources,
)
from engineering_corpus.bench.credibility import (
    SOURCES as REAL_SOURCES,
)

ROOT = Path(__file__).resolve().parents[1]
REPORT = {
    "generated": "2026-11-12T16:49:37Z",
    "tracks": [
        {
            "id": "A",
            "tools": [
                {"tool": "ours", "form": "query", "metrics": {"recall@20": 0.95, "ndcg@10": 0.87}, "tokens": 3470.5},
                {"tool": "other", "form": "keywords", "metrics": {"recall@20": 0.44}, "tokens": 941.0},
                {"tool": "ours", "form": "keywords", "metrics": {"recall@20": 0.5}, "tokens": 1.0},
            ],
        },
        {"id": "B", "tools": []},
    ],
    "arms": {"with": [{"costUsd": 4.8, "turns": 39}]},
}


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "reports").mkdir()
    (tmp_path / "reports" / "a.json").write_text(json.dumps(REPORT), encoding="utf-8")
    plain = tmp_path / "reports" / "b.json"
    plain.write_text(json.dumps({"tools": [{"tool": "ours", "tokens": 1806.2}]}), encoding="utf-8")
    os.utime(plain, (1794312000, 1794312000))  # 2026-11-10 12:00:00 UTC
    return tmp_path


A = "reports/a.json"
OURS = "/tracks[id=A]/tools[tool=ours][form=query]"
SPECS = (
    HeadlineSpec(
        "track-a",
        "Track A",
        "final",
        "Lower bounds until judged.",
        metrics=(
            MetricSpec("ours recall@20", A, f"{OURS}/metrics/recall@20", "fraction"),
            MetricSpec("ours tokens", A, f"{OURS}/tokens", "tokens"),
            MetricSpec("cost with", A, "/arms/with/0/costUsd", "usd"),
            MetricSpec("turns", A, "/arms/with/0/turns", "turns"),
        ),
        derived=(DerivedSpec("cost per turn", "per_unit", "turns", "cost with"),),
    ),
    HeadlineSpec(
        "tokens",
        "Tokens",
        "interim",
        "Re-recorded at the freeze.",
        metrics=(
            MetricSpec("published", A, f"{OURS}/tokens", "tokens"),
            MetricSpec("after", "reports/b.json", "/tools[tool=ours]/tokens", "tokens"),
        ),
        derived=(DerivedSpec("saving", "relative_change", "published", "after"),),
    ),
    HeadlineSpec("held-out", "Held-out", "pending", "Nothing judged.", waiting_on="a judge round"),
)


def test_a_pointer_walks_keys_filters_a_list_by_field_and_indexes_a_list() -> None:
    assert resolve(REPORT, f"{OURS}/metrics/recall@20") == 0.95
    assert resolve(REPORT, "/arms/with/0/turns") == 39
    assert resolve(REPORT, "/generated") == "2026-11-12T16:49:37Z"
    # a filter that matches nothing, one that matches two, an index past the end, a missing key, a broken filter
    for bad in ("/tracks[id=C]/id", "/tracks[id=A]/tools[tool=ours]/form", "/arms/with/3", "/nope", "/tracks[id=A"):
        with pytest.raises(CredibilityError, match="pointer"):
            resolve(REPORT, bad)


def test_every_metric_carries_its_value_its_source_a_digest_and_the_files_date(root: Path) -> None:
    doc = build(SPECS, root)
    ours = doc["headlines"][0]["metrics"][0]
    assert ours["value"] == 0.95 and ours["shown"] == "0.950" and ours["unit"] == "fraction"
    assert ours["source"]["path"] == A and ours["source"]["pointer"] == f"{OURS}/metrics/recall@20"
    assert len(ours["source"]["sha256"]) == 64
    assert ours["source"]["date"] == "2026-11-12", "a report's own `generated` stamp dates it"
    after = doc["headlines"][1]["metrics"][1]
    assert after["source"]["date"] == "2026-11-10", "a file with no stamp is dated by its modification time (UTC)"
    assert doc["headlines"][1]["date"] == "2026-11-12", "a headline is as new as its newest source"


def test_a_derived_number_names_its_inputs_and_is_computed_from_them(root: Path) -> None:
    saving = build(SPECS, root)["headlines"][1]["derived"][0]
    assert saving["inputs"] == ["published", "after"] and saving["formula"] == "relative_change"
    assert saving["value"] == pytest.approx(1806.2 / 3470.5 - 1) and saving["shown"] == "-48.0%"


def test_a_cost_per_unit_is_the_new_number_over_the_base_shown_in_dollars(root: Path) -> None:
    per_turn = build(SPECS, root)["headlines"][0]["derived"][0]
    assert per_turn["value"] == pytest.approx(4.8 / 39) and per_turn["shown"] == "$0.12" and per_turn["unit"] == "usd"


def test_a_share_is_the_new_number_over_the_base_shown_as_a_fraction(root: Path) -> None:
    spec = HeadlineSpec(
        "share",
        "Share",
        "interim",
        "One run.",
        metrics=(
            MetricSpec("all", A, "/arms/with/0/turns", "turns"),
            MetricSpec("some", A, "/arms/with/0/costUsd", "usd"),
        ),
        derived=(DerivedSpec("some of all", "share", "all", "some"),),
    )
    share = build((spec,), root)["headlines"][0]["derived"][0]
    assert share["value"] == pytest.approx(4.8 / 39) and share["shown"] == "0.123" and share["unit"] == "fraction"


def brief_root(tmp_path: Path, *, cost: float = 1.5) -> Path:
    """The two files the brief run's source is built from: the harness's aggregate result and its trace."""
    folder = tmp_path / "data" / "agent-arms" / "brief-run"
    folder.mkdir(parents=True)
    aggregate = {
        "claudeVersion": "9.9.9",
        "startedAt": "2026-11-13T04:43:28.090Z",
        "cases": [{"name": "brief-x", "arms": {"with": [{"costUsd": cost, "durationSeconds": 862, "turns": 2}]}}],
    }
    (folder / "aggregate-result.json").write_text(json.dumps(aggregate), encoding="utf-8")
    page = "| A | B |\n|---|---|\n| q | r1/x@" + "c" * 7 + " f1.py:1, r2/y@" + "d" * 7 + " f2.py:1 |\n"
    page += "- r1/x@" + "c" * 40 + " | f1.py:1-2 | class P (MIT) | pattern only\n"
    page += "- Licence classes are automated verdicts, not legal advice.\n"

    def event(kind: str, content: list, parent: str | None = None, **message: object) -> dict:
        return {"type": kind, "message": {"role": kind, "content": content, **message}, "parent_tool_use_id": parent}

    use = lambda i, n: {"type": "tool_use", "id": i, "name": n, "input": {}}  # noqa: E731
    back = lambda i, s: {"type": "tool_result", "tool_use_id": i, "content": s}  # noqa: E731
    rows = [
        event("assistant", [use("g1", "Agent")], None, id="m1"),
        event("assistant", [use("c1", "corpus_search")], "g1", id="s1"),
        event("user", [back("c1", "github.com/r1/x f1.py github.com/r2/y f2.py")], "g1"),
        event("user", [back("g1", page)]),
        {
            "type": "result",
            "total_cost_usd": 1.5,
            "usage": {"output_tokens": 10, "output_tokens_details": {"thinking_tokens": 5}},
            "model_usage_since_last_result": {
                "m": {
                    "outputTokens": 100,
                    "thinkingTokens": 80,
                    "cacheReadInputTokens": 9,
                    "cacheCreationInputTokens": 3,
                }
            },
        },
    ]
    (folder / "trace.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
    return tmp_path


def test_the_brief_run_is_summarised_from_its_trace_with_its_cost_checked_against_the_harness(tmp_path: Path) -> None:
    document, day = _brief_summary(brief_root(tmp_path))
    assert day == "2026-11-13" and document["case"] == "brief-x" and document["harness"] == "claude plugin eval 9.9.9"
    assert document["durationSeconds"] == 862 and document["costUsd"] == 1.5 and document["runs"] == 1
    assert document["subagent"]["calls"] == 1 and document["page"]["sources"] == 2
    other = tmp_path / "other"
    other.mkdir()
    with pytest.raises(CredibilityError, match="cost"):
        _brief_summary(brief_root(other, cost=9.0))
    with pytest.raises(CredibilityError, match="not found"):
        _brief_summary(tmp_path / "nowhere")


def test_a_pending_headline_has_no_numbers_and_says_what_it_waits_for(root: Path) -> None:
    pending = build(SPECS, root)["headlines"][2]
    assert (pending["status"], pending["metrics"], pending["waiting_on"], pending["date"]) == (
        "pending",
        [],
        "a judge round",
        "",
    )


def test_a_clean_document_checks_and_every_change_to_a_source_is_found(root: Path) -> None:
    doc = build(SPECS, root)
    assert check(doc, root) == []
    report = json.loads((root / A).read_text(encoding="utf-8"))
    report["tracks"][0]["tools"][0]["metrics"]["recall@20"] = 0.99
    (root / A).write_text(json.dumps(report), encoding="utf-8")
    problems = check(doc, root)
    assert any("changed since it was read" in p and A in p for p in problems)
    (root / "reports" / "b.json").unlink()
    assert any("reports/b.json" in p and "not found" in p for p in check(doc, root))


def test_a_hand_edited_number_is_found_even_when_the_source_is_untouched(root: Path) -> None:
    doc = build(SPECS, root)
    doc["headlines"][0]["metrics"][0]["value"] = 0.99
    problems = check(doc, root)
    assert any("ours recall@20" in p and "0.99" in p for p in problems)
    doc = build(SPECS, root)
    doc["headlines"][1]["derived"][0]["value"] = -0.5
    assert any("saving" in p for p in check(doc, root))


def test_the_rules_for_statuses_caveats_and_waiting_are_checked(root: Path) -> None:
    doc = build(SPECS, root)
    doc["headlines"][0]["status"] = "great"
    doc["headlines"][1]["caveat"] = " "
    doc["headlines"][2]["waiting_on"] = ""
    problems = check(doc, root)
    assert any("status 'great'" in p for p in problems)
    assert any("track-a" in p for p in problems) and any("caveat" in p and "tokens" in p for p in problems)
    assert any("held-out" in p and "waiting_on" in p for p in problems)
    assert STATUSES == ("final", "interim", "pending", "unpublished")


def test_a_missing_source_stops_the_build_naming_the_file(root: Path) -> None:
    broken = (HeadlineSpec("x", "X", "final", "c", metrics=(MetricSpec("m", "reports/none.json", "/a", "count"),)),)
    with pytest.raises(CredibilityError, match=r"reports/none\.json: not found"):
        build(broken, root)


def test_values_are_shown_by_their_unit() -> None:
    assert format_value(0.9534, "fraction") == "0.953"
    assert format_value(3470.39, "tokens") == "3,470"
    assert format_value(4.8053, "usd") == "$4.81"
    assert format_value(-0.4797, "fraction_change") == "-48.0%" and format_value(0.122, "fraction_change") == "+12.2%"
    assert format_value(2.857, "ratio") == "2.9x" and format_value(0.122, "delta") == "+0.122"
    assert format_value(58, "count") == "58" and format_value(1211.4, "seconds") == "1,211 s"
    assert format_value(0.09135, "percent") == "9.1%" and format_value(0.1, "percent") == "10.0%"
    assert format_value(166.94, "ms") == "167 ms" and format_value(27330.447, "ms") == "27,330 ms"
    assert format_value(7.34677, "decimal1") == "7.3" and format_value(0.5049, "decimal2") == "0.50"
    assert format_value(0.5116, "signed2") == "+0.51" and format_value(-0.02, "signed2") == "-0.02"
    assert format_value(0.4217, "percent0") == "42%" and format_value(0.0, "percent0") == "0%"
    assert format_value(13.1, "minutes") == "13 min" and format_value(2.19, "hours") == "2.2 h"
    with pytest.raises(CredibilityError, match="unit"):
        format_value(1, "furlongs")


def test_the_markdown_view_shows_each_headline_with_status_caveat_value_and_source(root: Path) -> None:
    text = render_markdown(build(SPECS, root))
    for needle in (
        "Track A",
        "final",
        "Lower bounds until judged.",
        "0.950",
        "3,470",
        "-48.0%",
        A,
        "waiting on: a judge round",
    ):
        assert needle in text, needle
    assert text.count("\n## ") == 3


def test_the_default_kit_has_the_headlines_the_launch_asks_for_with_valid_statuses_and_caveats() -> None:
    specs = {spec.id: spec for spec in default_specs()}
    assert list(specs) == [
        "track-a-tuned",
        "track-a-bound",
        "track-a-forms",
        "track-a-kinds",
        "turkish-as-written",
        "track-a-latency",
        "track-a-threats",
        "first-run-time",
        "held-out",
        "held-out-judges",
        "track-b",
        "agent-level",
        "tokens-per-relevant-hit",
        "abstention-controls",
        "explore-coverage-purity",
        "agent-pilot-cost",
        "brief-run-cost",
        "model-choice-ranking",
        "model-choice-gemma",
        "model-choice-nightjar",
        "model-choice-cpu-rates",
    ]
    assert specs["held-out"].status == "final" and specs["agent-level"].status == "final"
    assert specs["track-b"].status == "final" and specs["track-a-tuned"].status == "final"
    for detail in ("track-a-bound", "track-a-forms", "track-a-kinds", "track-a-latency"):
        assert specs[detail].status == "final" and specs[detail].metrics, detail
    assert specs["brief-run-cost"].status == "interim" and "n=1" in specs["brief-run-cost"].caveat
    for spec in specs.values():
        assert spec.status in STATUSES and spec.caveat.strip(), spec.id
        assert spec.metrics or spec.tables or spec.waiting_on, f"{spec.id}: no number says what it waits for"
    tokens = {metric.name for metric in specs["tokens-per-relevant-hit"].metrics}
    assert {"published: ours", "build with compact results: ours"} <= tokens


def test_a_given_date_replaces_the_files_own_so_a_checkout_cannot_change_it(root: Path) -> None:
    doc = build(SPECS, root, dates={"reports/b.json": "2026-01-02"})
    assert doc["headlines"][1]["metrics"][1]["source"]["date"] == "2026-01-02"
    assert doc["headlines"][1]["metrics"][0]["source"]["date"] == "2026-11-12", (
        "a source with no given date keeps its own"
    )


# The kit is published as a tracked file, so its sources are tracked copies with a manifest.
SRC = "pub/sources"
SOURCES = (
    Source("a.json", "reports/a.json"),
    Source("b.json", "reports/b.json"),
    Source(
        "c.json",
        "reports/c-parts",
        build=lambda base: (
            {"n": 7, "parts": sorted(p.name for p in (base / "reports" / "c-parts").iterdir())},
            "2026-11-11",
        ),
    ),
)


def published_specs(root: Path | None = None) -> tuple[HeadlineSpec, ...]:
    on = f"{SRC}/a.json"
    return (
        HeadlineSpec(
            "track-a",
            "Track A",
            "final",
            "Lower bounds until judged.",
            metrics=(MetricSpec("ours recall@20", on, f"{OURS}/metrics/recall@20", "fraction"),),
        ),
        HeadlineSpec(
            "tokens",
            "Tokens",
            "interim",
            "Re-recorded at the freeze.",
            metrics=(
                MetricSpec("published", on, f"{OURS}/tokens", "tokens"),
                MetricSpec("after", f"{SRC}/b.json", "/tools[tool=ours]/tokens", "tokens"),
                MetricSpec("parts", f"{SRC}/c.json", "/n", "count"),
            ),
            derived=(DerivedSpec("saving", "relative_change", "published", "after"),),
        ),
        HeadlineSpec("held-out", "Held-out", "pending", "Nothing judged.", waiting_on="a judge round"),
    )


README_TEXT = (
    "# Benchmark\n\nintro stays.\n\n"
    "<!-- credibility:begin held-out -->\nstale text\n<!-- credibility:end held-out -->\n\nmiddle stays.\n\n"
    "<!-- credibility:begin track-a -->\n<!-- credibility:end track-a -->\n\nend stays.\n"
)
BLOCKS = ("held-out", "track-a")


@pytest.fixture
def published(root: Path) -> Path:
    (root / "reports" / "c-parts").mkdir()
    (root / "reports" / "c-parts" / "x").write_text("1", encoding="utf-8")
    (root / "README.md").write_text(README_TEXT, encoding="utf-8")
    publish(
        root,
        published_specs(),
        SOURCES,
        kit=Path("pub/credibility.json"),
        readme=Path("README.md"),
        dest=SRC,
        blocks=BLOCKS,
    )
    return root


def test_sources_are_copied_byte_for_byte_with_origin_digest_and_date_in_a_manifest(root: Path) -> None:
    (root / "reports" / "c-parts").mkdir()
    (root / "reports" / "c-parts" / "x").write_text("1", encoding="utf-8")
    manifest = refresh_sources(root, SOURCES, dest=SRC)
    assert (root / SRC / "a.json").read_bytes() == (root / "reports" / "a.json").read_bytes()
    entry = manifest["sources"]["a.json"]
    assert entry["origin"] == "reports/a.json" and entry["date"] == "2026-11-12" and len(entry["sha256"]) == 64
    assert manifest["sources"]["b.json"]["date"] == "2026-11-10", "no stamp: the origin's modification day"
    built = json.loads((root / SRC / "c.json").read_text(encoding="utf-8"))
    assert built == {"n": 7, "parts": ["x"]} and manifest["sources"]["c.json"]["date"] == "2026-11-11"
    assert json.loads((root / SRC / "manifest.json").read_text(encoding="utf-8")) == manifest
    assert source_dates(root, SRC) == {
        f"{SRC}/a.json": "2026-11-12",
        f"{SRC}/b.json": "2026-11-10",
        f"{SRC}/c.json": "2026-11-11",
    }


def test_a_missing_origin_stops_the_refresh_naming_it_and_leaves_the_tracked_copy_alone(published: Path) -> None:
    (published / "reports" / "a.json").unlink()
    before = (published / SRC / "a.json").read_bytes()
    with pytest.raises(CredibilityError, match=r"reports/a\.json: not found"):
        refresh_sources(published, SOURCES, dest=SRC)
    assert (published / SRC / "a.json").read_bytes() == before


def test_a_copy_that_differs_from_its_origin_is_named_stale_and_a_built_source_is_left_out(published: Path) -> None:
    assert stale_sources(published, SOURCES, dest=SRC) == []
    (published / "reports" / "a.json").write_text(json.dumps({**REPORT, "arms": {}}), encoding="utf-8")
    assert stale_sources(published, SOURCES, dest=SRC) == [
        f"{SRC}/a.json differs from reports/a.json: run the command again"
    ]
    (published / "reports" / "a.json").unlink()
    assert stale_sources(published, SOURCES, dest=SRC) == [], "an origin that is not here (CI) is not stale"


def test_the_readme_blocks_are_the_headlines_as_text_and_replace_only_what_lies_between_their_markers(
    published: Path,
) -> None:
    doc = json.loads((published / "pub" / "credibility.json").read_text(encoding="utf-8"))
    blocks = readme_blocks(doc, BLOCKS)
    assert blocks["held-out"].startswith("### Held-out (pending)")
    assert "waiting on: a judge round" in blocks["held-out"] and "Caveat: Nothing judged." in blocks["held-out"]
    assert "0.950" in blocks["track-a"] and "Lower bounds until judged." in blocks["track-a"]
    text = (published / "README.md").read_text(encoding="utf-8")
    for kept in ("# Benchmark", "intro stays.", "middle stays.", "end stays."):
        assert kept in text
    assert "stale text" not in text and blocks["held-out"] in text and blocks["track-a"] in text
    assert apply_blocks(text, blocks) == text, "applying the same blocks again changes nothing"
    with pytest.raises(CredibilityError, match="marker"):
        apply_blocks("no markers here", blocks)
    with pytest.raises(CredibilityError, match="marker"):
        apply_blocks(README_TEXT + README_TEXT, blocks)


def test_a_published_kit_checks_clean_in_a_checkout_that_has_only_the_tracked_files(
    published: Path, tmp_path: Path
) -> None:
    kit, readme = Path("pub/credibility.json"), Path("README.md")
    assert check_published(published, kit, readme, SRC, specs=published_specs()) == []
    only = tmp_path / "checkout"
    for name in ("pub", "README.md"):
        src = published / name
        if src.is_dir():
            for path in src.rglob("*"):
                if path.is_file():
                    (only / path.relative_to(published)).parent.mkdir(parents=True, exist_ok=True)
                    (only / path.relative_to(published)).write_bytes(path.read_bytes())
        else:
            only.mkdir(exist_ok=True)
            (only / name).write_bytes(src.read_bytes())
    assert (
        check_published(only, kit, readme, SRC, specs=published_specs()) == []
    )  # no reports, no origins: nothing to re-read but the copies


def test_every_way_the_published_kit_can_drift_is_caught(published: Path) -> None:
    kit, readme = Path("pub/credibility.json"), Path("README.md")
    original = {
        p: (published / p).read_bytes()
        for p in (SRC + "/a.json", "pub/credibility.json", "pub/credibility.md", "README.md")
    }

    def broken(path: str, mutate) -> list[str]:
        (published / path).write_bytes(mutate((published / path).read_bytes()))
        problems = check_published(published, kit, readme, SRC, specs=published_specs())
        (published / path).write_bytes(original[path])
        return problems

    assert any("changed since it was read" in p for p in broken(SRC + "/a.json", lambda b: b.replace(b"0.95", b"0.96")))
    assert any(
        "0.95" in p or "0.99" in p
        for p in broken("pub/credibility.json", lambda b: b.replace(b'"value": 0.95', b'"value": 0.99'))
    )
    assert any("credibility.md" in p for p in broken("pub/credibility.md", lambda b: b + b"\nextra\n"))
    assert any(
        "README" in p and "held-out" in p
        for p in broken("README.md", lambda b: b.replace(b"waiting on: a judge round", b"waiting on: nothing"))
    )
    assert check_published(published, kit, readme, SRC, specs=published_specs()) == []
    # a kit whose numbers still match the copies but no longer match what the specs build
    other = published_specs()[:1]
    assert any("is not what the specs build" in p for p in check_published(published, kit, readme, SRC, specs=other))


def test_the_command_publishes_and_checks_and_names_a_stale_copy(
    published: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    module = "engineering_corpus.bench.credibility"
    monkeypatch.setattr(f"{module}.default_specs", published_specs)
    monkeypatch.setattr(f"{module}.SOURCES", SOURCES)
    monkeypatch.setattr(f"{module}.SOURCE_DIR", SRC)
    monkeypatch.setattr(f"{module}.README_BLOCKS", BLOCKS)
    monkeypatch.setattr(f"{module}.README_ROWS", {})
    argv = ["--root", str(published), "--out", "pub/credibility.json", "--readme", "README.md"]
    assert main(argv) == 0
    assert "headlines" in capsys.readouterr().out
    assert main([*argv, "--check"]) == 0
    (published / "reports" / "a.json").write_text(json.dumps({**REPORT, "arms": {}}), encoding="utf-8")
    assert main([*argv, "--check"]) == 0, (
        "CI has no origins, and a changed origin alone is not a drift of the published files"
    )
    assert main([*argv, "--check", "--against-origins"]) == 1
    assert "differs from reports/a.json" in capsys.readouterr().err


# The published files themselves: tracked in the repository, so these run in CI where no report exists.
PUBLISHED = [ROOT / "eval" / "benchmark" / name for name in ("credibility.json", "credibility.md", SITE_NAME)]


def test_the_published_kit_traces_to_its_tracked_sources_and_its_readme_blocks_and_view_are_current() -> None:
    assert all(path.is_file() for path in PUBLISHED), "run: python -m engineering_corpus.bench.credibility"
    assert check_published(ROOT) == []


def test_every_default_number_points_into_the_tracked_sources_folder_and_each_source_is_listed() -> None:
    names = {source.name for source in REAL_SOURCES}
    for spec in default_specs():
        for metric in spec.metrics:
            assert metric.path == f"{SOURCE_DIR}/{metric.path.rsplit('/', 1)[1]}", (spec.id, metric.name)
            assert metric.path.rsplit("/", 1)[1] in names, (spec.id, metric.name)
    used = {metric.path.rsplit("/", 1)[1] for spec in default_specs() for metric in spec.metrics}
    used |= {table.path.rsplit("/", 1)[1] for spec in default_specs() for table in spec.tables}
    assert used == names, "a listed source nothing reads is dead weight"


def test_the_tracked_sources_and_the_kit_hold_no_secret_path_or_machine_detail() -> None:
    files = [*sorted((ROOT / SOURCE_DIR).glob("*.json")), *PUBLISHED]
    assert len(files) >= len(REAL_SOURCES) + 3
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert not public._SECRET.search(text), path
        for needle in ("/Users/", "find-generic-password", "guard.sh", "caffeinate", "GH_TOKEN=gh", "@gmail"):
            assert needle not in text, (path, needle)


@pytest.mark.skipif(
    not (ROOT / "data" / "bench" / "report" / "benchmark-track-a.json").is_file(), reason="no reports here"
)
def test_where_the_reports_are_here_the_tracked_copies_are_what_they_say() -> None:
    assert stale_sources(ROOT) == [], "run: python -m engineering_corpus.bench.credibility"


def test_every_agent_level_headline_states_its_model_and_the_stated_model_is_the_one_the_source_recorded() -> None:
    specs = {spec.id: spec for spec in default_specs()}
    recorded = json.loads((ROOT / SOURCE_DIR / "brief-run.json").read_text(encoding="utf-8"))["models"]
    assert recorded and all(model in specs["brief-run-cost"].caveat for model in recorded)
    assert "claude-opus-5-5" in specs["agent-pilot-cost"].caveat, "the pilot's model is stated, and where it was read"
    assert "claude-sonnet-5-5" in specs["agent-level"].caveat and "pilot" in specs["agent-level"].caveat


# --- the site-facing export -------------------------------------------------------------------------


def test_the_site_file_carries_only_numbers_a_page_may_show_each_with_its_display_string_model_date_and_caveat(
    root: Path,
) -> None:
    (root / "reports" / "c-parts").mkdir()
    (root / "reports" / "c-parts" / "x").write_text("1", encoding="utf-8")
    refresh_sources(root, SOURCES, dest=SRC)
    specs = tuple(
        HeadlineSpec(
            s.id,
            s.title,
            s.status,
            s.caveat,
            tuple(MetricSpec(m.name, f"{SRC}/{m.path.rsplit('/', 1)[1]}", m.pointer, m.unit) for m in s.metrics),
            s.derived,
            s.waiting_on,
            "claude-test" if s.id == "track-a" else "",
        )
        for s in published_specs()
    )
    kit = build(specs, root, source_dates(root, SRC))
    site = site_export(kit, "d" * 64, {"tokens": ("published",)})
    assert site["schema"] == 1 and site["kit"] == {"path": "eval/benchmark/credibility.json", "sha256": "d" * 64}
    assert sorted(site["numbers"]) == ["tokens/published", "track-a/ours-recall-20"], (
        "no pending, no other interim number"
    )
    final = site["numbers"]["track-a/ours-recall-20"]
    assert final == {
        "headline": "track-a",
        "name": "ours recall@20",
        "shown": "0.950",
        "value": 0.95,
        "unit": "fraction",
        "status": "final",
        "label": None,
        "model": "claude-test",
        "date": "2026-11-12",
        "caveat": "Lower bounds until judged.",
        "derived": False,
    }
    interim = site["numbers"]["tokens/published"]
    assert interim["status"] == "interim" and interim["label"] == "Interim" and interim["shown"] == "3,470"
    assert interim["model"] is None and interim["caveat"] == "Re-recorded at the freeze."
    assert site["headlines"] == {
        "track-a": {"title": "Track A", "status": "final", "label": None, "model": "claude-test",
                    "caveat": "Lower bounds until judged.", "date": "2026-11-12", "keys": ["ours-recall-20"]},
        "tokens": {"title": "Tokens", "status": "interim", "label": "Interim", "model": None,
                   "caveat": "Re-recorded at the freeze.", "date": "2026-11-12", "keys": ["published"]},
    }  # fmt: skip


def test_a_headline_can_carry_the_days_its_answers_were_recorded_and_graded(root: Path) -> None:
    """A page heading says when the answers were recorded and graded from these fields, not from typed words."""
    (root / "reports" / "c-parts").mkdir()
    (root / "reports" / "c-parts" / "x").write_text("1", encoding="utf-8")
    refresh_sources(root, SOURCES, dest=SRC)
    specs = tuple(
        HeadlineSpec(
            s.id,
            s.title,
            s.status,
            s.caveat,
            tuple(MetricSpec(m.name, f"{SRC}/{m.path.rsplit('/', 1)[1]}", m.pointer, m.unit) for m in s.metrics),
            s.derived,
            s.waiting_on,
            recorded_on="2026-11-12" if s.id == "track-a" else "",
            graded_on="2026-11-13" if s.id == "track-a" else "",
        )
        for s in published_specs()
    )
    kit = build(specs, root, source_dates(root, SRC))
    by_id = {h["id"]: h for h in kit["headlines"]}
    assert (by_id["track-a"]["recordedOn"], by_id["track-a"]["gradedOn"]) == ("2026-11-12", "2026-11-13")
    assert "recordedOn" not in by_id["tokens"] and "gradedOn" not in by_id["tokens"]
    site = site_export(kit, "d" * 64, {"tokens": ("published",)})
    assert site["headlines"]["track-a"]["recordedOn"] == "2026-11-12"
    assert site["headlines"]["track-a"]["gradedOn"] == "2026-11-13"
    assert "recordedOn" not in site["headlines"]["tokens"]


def mixed_day_headlines(site: dict) -> dict[str, list[str]]:
    """The headlines of a site file whose numbers do not all carry the headline's day (a page shows one day each)."""
    found = {}
    for headline_id, headline in site["headlines"].items():
        days = sorted({site["numbers"][f"{headline_id}/{key}"]["date"] for key in headline["keys"]})
        if len(days) > 1 or days != [headline["date"]]:
            found[headline_id] = days
    return found


def test_every_headline_of_the_site_file_has_one_day_for_all_its_numbers() -> None:
    site = json.loads((ROOT / "eval" / "benchmark" / "credibility-site.json").read_text(encoding="utf-8"))
    assert mixed_day_headlines(site) == {}
    skewed = json.loads(json.dumps(site))
    # A day no report can carry, so the check holds on whatever day the track A figures were last published.
    skewed["numbers"]["track-a-bound/worlds"]["date"] = "2000-01-01"
    assert mixed_day_headlines(skewed) == {
        "track-a-bound": sorted({"2000-01-01", site["headlines"]["track-a-bound"]["date"]})
    }


def test_the_held_out_headline_says_its_recorded_and_graded_days_in_fields_that_match_its_words() -> None:
    held = json.loads((ROOT / "eval" / "benchmark" / "credibility-site.json").read_text(encoding="utf-8"))["headlines"]
    headline = held["held-out"]
    assert (headline["recordedOn"], headline["gradedOn"]) == ("2026-11-12", "2026-11-13")
    assert f"recorded {headline['recordedOn']}" in headline["title"]
    assert headline["title"] == (
        "Held-out: 58 queries, answers recorded 2026-11-12 before any change made from them"
    ), "the set's misses fed ranking work since, so no title says it was never tuned on"
    assert f"recorded on {headline['recordedOn']} and graded on {headline['gradedOn']}" in headline["caveat"]
    for name in ("recordedOn", "gradedOn"):
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}", headline[name]), name
    # Set 2's headline, once its folder is published, carries its own recorded day (test_bench_credibility_set2).
    assert all("recordedOn" not in h for k, h in held.items() if k not in ("held-out", "held-out-2"))


def test_a_pending_an_unpublished_or_an_unlisted_interim_number_can_never_reach_the_site_file(root: Path) -> None:
    (root / "reports" / "c-parts").mkdir()
    (root / "reports" / "c-parts" / "x").write_text("1", encoding="utf-8")
    refresh_sources(root, SOURCES, dest=SRC)
    on = f"{SRC}/a.json"
    metric = (MetricSpec("secret", on, f"{OURS}/tokens", "tokens"),)
    kit = build(
        (
            *published_specs(),
            HeadlineSpec("pending-with-numbers", "P", "pending", "c", metric, waiting_on="a judge"),
            HeadlineSpec("unpublished", "U", "unpublished", "c", metric),
            HeadlineSpec("unlisted", "I", "interim", "c", metric),
        ),
        root,
        source_dates(root, SRC),
    )
    site = site_export(kit, "d" * 64, {"tokens": ("published",)})
    assert not any(key.split("/")[0] in {"pending-with-numbers", "unpublished", "unlisted"} for key in site["numbers"])
    assert "3,470" not in json.dumps({k: v for k, v in site["numbers"].items() if not k.startswith("tokens/")})
    leaked = json.loads(json.dumps(site))
    for hid in ("pending-with-numbers", "unpublished", "unlisted"):
        leaked["numbers"][f"{hid}/secret"] = {**site["numbers"]["tokens/published"], "headline": hid}
    problems = check_site(leaked, kit, "d" * 64, {"tokens": ("published",)})
    for hid in ("pending-with-numbers", "unpublished", "unlisted"):
        assert any(hid in p and "may not be on the site" in p for p in problems), (hid, problems)
    assert check_site(site, kit, "d" * 64, {"tokens": ("published",)}) == []


def test_an_interim_headline_gives_only_the_numbers_its_allowlist_names_and_derived_ones_need_both_inputs(
    root: Path,
) -> None:
    (root / "reports" / "c-parts").mkdir()
    (root / "reports" / "c-parts" / "x").write_text("1", encoding="utf-8")
    refresh_sources(root, SOURCES, dest=SRC)
    kit = build(published_specs(), root, source_dates(root, SRC))
    both = site_export(kit, "d" * 64, {"tokens": ("published", "after")})
    assert "tokens/saving" in both["numbers"] and both["numbers"]["tokens/saving"]["derived"] is True
    assert "tokens/parts" not in both["numbers"]
    one = site_export(kit, "d" * 64, {"tokens": ("published",)})
    assert "tokens/saving" not in one["numbers"], "a derived number whose input is not shown is not shown"
    assert not any(key.startswith("tokens/") for key in site_export(kit, "d" * 64, {})["numbers"])


def test_two_numbers_of_one_headline_that_make_the_same_key_stop_the_export(root: Path) -> None:
    (root / "reports" / "c-parts").mkdir()
    (root / "reports" / "c-parts" / "x").write_text("1", encoding="utf-8")
    refresh_sources(root, SOURCES, dest=SRC)
    on = f"{SRC}/a.json"
    twin = HeadlineSpec(
        "twin",
        "T",
        "final",
        "c",
        (
            MetricSpec("ours: tokens", on, f"{OURS}/tokens", "tokens"),
            MetricSpec("ours tokens", on, f"{OURS}/tokens", "tokens"),
        ),
    )
    with pytest.raises(CredibilityError, match="same key"):
        site_export(build((twin,), root, source_dates(root, SRC)), "d" * 64, {})


def test_the_published_site_file_follows_the_kit_and_a_hand_edit_or_a_missing_file_is_caught(published: Path) -> None:
    kit, readme = Path("pub/credibility.json"), Path("README.md")
    site_path = published / "pub" / SITE_NAME
    assert site_path.is_file() and check_published(published, kit, readme, SRC, specs=published_specs()) == []
    site = json.loads(site_path.read_text(encoding="utf-8"))
    assert site["kit"]["sha256"] == hashlib.sha256((published / kit).read_bytes()).hexdigest()
    assert list(site["numbers"]) == ["track-a/ours-recall-20"], "the default allowlist knows no `tokens` headline"
    site["numbers"]["track-a/ours-recall-20"]["shown"] = "0.999"
    site_path.write_text(json.dumps(site, indent=2) + "\n", encoding="utf-8")
    assert any(SITE_NAME in p for p in check_published(published, kit, readme, SRC, specs=published_specs()))
    site_path.unlink()
    assert any(SITE_NAME in p for p in check_published(published, kit, readme, SRC, specs=published_specs()))


def test_the_real_site_file_holds_only_final_numbers_and_the_interim_ones_the_site_already_shows() -> None:
    site = json.loads((ROOT / "eval" / "benchmark" / SITE_NAME).read_text(encoding="utf-8"))
    kit = json.loads((ROOT / "eval" / "benchmark" / "credibility.json").read_text(encoding="utf-8"))
    status = {h["id"]: h["status"] for h in kit["headlines"]}
    assert site["numbers"] and set(status[n["headline"]] for n in site["numbers"].values()) <= {"final", "interim"}
    # A headline that turned final (the tokens one, once track A is recorded on the compact build) shows none.
    shown = {
        display_name(name)
        for headline, names in SITE_INTERIM.items()
        if status[headline] == "interim"
        for name in names
    }
    for key, number in site["numbers"].items():
        assert number["caveat"].strip() and number["date"] and number["shown"], key
        if number["status"] == "interim":
            assert number["label"] == "Interim" and number["name"] in shown, key
        else:
            assert number["status"] == "final" and number["label"] is None, key
    assert {n["name"] for n in site["numbers"].values() if n["status"] == "interim"} == shown
    assert any(n["headline"] == "agent-level" for n in site["numbers"].values()), "the pilot is final and shown"


def test_a_headline_about_an_agent_run_states_its_model_in_the_kit_itself() -> None:
    kit = {
        h["id"]: h
        for h in json.loads((ROOT / "eval" / "benchmark" / "credibility.json").read_text("utf-8"))["headlines"]
    }
    recorded = json.loads((ROOT / SOURCE_DIR / "brief-run.json").read_text(encoding="utf-8"))["models"]
    assert [kit["brief-run-cost"]["model"]] == recorded
    assert kit["agent-pilot-cost"]["model"] == "claude-opus-5-5" and kit["agent-level"]["model"] == "claude-sonnet-5-5"
    assert kit["track-a-tuned"]["model"] is None, "a retrieval number has no language model behind it"


def validity_root(tmp_path: Path, headline: dict | None = None) -> Path:
    """A root with a pool-validity report shaped like `bench.validity`'s, which also holds much more than the bound."""
    folder = tmp_path / "data" / "bench" / "final"
    folder.mkdir(parents=True)
    pool = {
        "headline": headline
        if headline is not None
        else {
            "recall@20": {"best_other": "a/keywords", "best_other_best_case": 0.5, "ours_published": 0.95},
            "ndcg@10": {"best_other": "b/keywords", "best_other_best_case": 0.4, "ours_published": 0.87},
            "mrr": {"best_other": "b/keywords", "best_other_best_case": 0.7, "ours_published": 0.99},
        },
        "a/keywords": {"best_case": {"recall@20": 0.5}},
    }
    path = folder / "validity-pool.json"
    path.write_text(json.dumps({"pool": pool, "paths": ["a local path"], "labels": {"arms": {}}}), encoding="utf-8")
    stamp = datetime(2026, 11, 12, 12, tzinfo=UTC).timestamp()
    os.utime(path, (stamp, stamp))
    return tmp_path


def test_the_bound_is_summarised_from_the_validity_report_keeping_only_the_headline_and_its_day(tmp_path: Path) -> None:
    document, day = _bound_summary(validity_root(tmp_path))
    assert day == "2026-11-12"
    assert set(document) == {"pool"} and set(document["pool"]) == {"headline"}, "nothing else of the report comes along"
    assert document["pool"]["headline"]["recall@20"]["best_other_best_case"] == 0.5
    other = tmp_path / "other"
    other.mkdir()
    with pytest.raises(CredibilityError, match="not found"):
        _bound_summary(other)
    broken = tmp_path / "broken"
    broken.mkdir()
    with pytest.raises(CredibilityError, match="ndcg@10"):
        _bound_summary(
            validity_root(
                broken,
                {"recall@20": {"best_other": "a", "best_other_best_case": 0.5, "ours_published": 0.9}, "mrr": {}},
            )
        )


def agent_level_run(
    case: str, arm: str, agent: str, *, passed: int, verified: int, cost: float, **changes: object
) -> dict:
    run = {
        "agent": agent, "case": case, "arm": arm, "model": "claude-sonnet-5-5",
        "pack": {"copy": "launch-week", "plugin_sha256": "a" * 12, "prompts_sha256": "b" * 12},
        "graders_passed": passed, "graders_total": 3, "sources_cited": verified + 1 if verified else 0,
        "sources_verified": verified, "cost_usd": cost, "turns": 10, "seconds": 100.0,
        "cost_per_verified_source": cost / verified if verified else None, "error": None,
    }  # fmt: skip
    return {**run, **changes}


def agent_level_root(tmp_path: Path, runs: list[dict] | None = None, engine_commit: str | None = "c" * 40) -> Path:
    folder = tmp_path / "data" / "bench" / "agent-level"
    folder.mkdir(parents=True)
    rows = runs or [
        agent_level_run("miner-x", "with", "corpus-miner", passed=3, verified=10, cost=2.0),
        agent_level_run("miner-x", "without", "corpus-miner", passed=0, verified=0, cost=0.25),
        agent_level_run("guard-y", "with", "provenance-guard", passed=2, verified=1, cost=0.5),
        agent_level_run("guard-y", "without", "provenance-guard", passed=1, verified=0, cost=0.25),
    ]
    path = folder / "agent-level.json"
    path.write_text(json.dumps({"schema": 1, "engine_commit": engine_commit, "runs": rows}), encoding="utf-8")
    stamp = datetime(2026, 11, 18, 12, tzinfo=UTC).timestamp()
    os.utime(path, (stamp, stamp))
    return tmp_path


def test_the_agent_level_figures_are_the_totals_and_each_case_by_arm_with_keys_that_are_their_names_slugs(
    tmp_path: Path,
) -> None:
    document, day = _agent_level_figures(agent_level_root(tmp_path))
    assert day == "2026-11-18"
    figures = {row["key"]: row for row in document["figures"]}
    assert all(row["key"] == _slug(row["expression"]) for row in document["figures"])
    assert len(figures) == len(document["figures"]), "no key twice"
    assert figures["cases"]["value"] == 2 and figures["agents"]["value"] == 2 and figures["runs"]["value"] == 4
    assert figures["both-arms-cost-usd"]["value"] == 3.0 and figures["both-arms-cost-usd"]["unit"] == "usd"
    assert figures["with-graders-passed"]["value"] == 5 and figures["with-graders-total"]["value"] == 6
    assert figures["without-graders-passed"]["value"] == 1 and figures["without-graders-total"]["value"] == 6
    assert figures["with-sources-verified"]["value"] == 11 and figures["with-sources-cited"]["value"] == 13
    assert figures["without-sources-verified"]["value"] == 0
    assert figures["with-cost-usd"]["value"] == 2.5 and figures["without-cost-usd"]["value"] == 0.5
    assert figures["with-cost-per-verified-source"]["value"] == pytest.approx(2.5 / 11)
    assert "without-cost-per-verified-source" not in figures, "no verified source: no cost per source, never a zero"
    assert figures["miner-x-with-graders-passed"]["value"] == 3
    assert figures["miner-x-with-graders-passed"]["group"] == "miner-x"
    assert figures["guard-y-without-cost-usd"]["unit"] == "usd" and figures["guard-y-with-turns"]["unit"] == "turns"
    assert "guard-y-without-cost-per-verified-source" not in figures
    assert document["pack"] == {"copy": "launch-week", "plugin_sha256": "a" * 12, "prompts_sha256": "b" * 12}
    assert document["engine_commit"] == "c" * 40 and document["model"] == "claude-sonnet-5-5"
    assert document["derived"] == []


def test_a_pilot_needs_no_engine_commit_and_says_so_while_a_final_run_without_one_is_refused(tmp_path: Path) -> None:
    root = agent_level_root(tmp_path / "pilot", engine_commit=None)
    path = root / "data" / "bench" / "agent-level" / "agent-level.json"
    path.write_text(json.dumps({**json.loads(path.read_text(encoding="utf-8")), "stage": "pilot"}), encoding="utf-8")
    document, _ = _agent_level_figures(root)
    assert document["stage"] == "pilot" and document["engine_commit"] is None
    with pytest.raises(CredibilityError, match="engine commit"):
        _agent_level_figures(agent_level_root(tmp_path / "final", engine_commit=None))
    assert _agent_level_figures(agent_level_root(tmp_path / "shipped"))[0]["stage"] == "final"


def test_the_agent_level_figures_refuse_a_file_that_is_not_one_pack_one_model_one_run_per_arm_and_case(
    tmp_path: Path,
) -> None:
    def rows(**changes: object) -> list[dict]:
        base = [
            agent_level_run("a", "with", "corpus-miner", passed=3, verified=2, cost=1.0),
            agent_level_run("a", "without", "corpus-miner", passed=0, verified=0, cost=0.1),
        ]
        return [{**base[0], **changes}, base[1]]

    cases = {
        "two packs": rows(pack={"copy": "step1b", "plugin_sha256": "z" * 12, "prompts_sha256": "b" * 12}),
        "two models": rows(model="claude-opus-5-5"),
        "a failed run": rows(error="usage limit"),
        "no engine commit": None,
    }
    for message, bad in cases.items():
        root = tmp_path / message.replace(" ", "-")
        with pytest.raises(CredibilityError, match=r"pack|model|failed|engine commit"):
            _agent_level_figures(agent_level_root(root, bad, engine_commit=None if bad is None else "c" * 40))
    twice = tmp_path / "twice"
    with pytest.raises(CredibilityError, match="twice"):
        _agent_level_figures(
            agent_level_root(
                twice,
                [agent_level_run("a", "with", "x", passed=1, verified=1, cost=1.0)] * 2,
            )
        )


def test_the_bound_is_a_listed_built_source() -> None:
    sources = {source.name: source for source in REAL_SOURCES}
    assert sources["track-a-bound.json"].origin == "data/bench/final/validity-pool.json"
    assert sources["track-a-bound.json"].build is _bound_summary


TOOLS_A = (("ours", "engineering-corpus"), ("github-keywords", "github"), ("searchcode-keywords", "searchcode"),
           ("sourcegraph-keywords", "sourcegraph"))  # fmt: skip
KINDS = ("how-to", "config-docs", "identifier", "turkish-translated")


def site_numbers() -> dict:
    return json.loads((ROOT / "eval" / "benchmark" / SITE_NAME).read_text(encoding="utf-8"))["numbers"]


def test_the_site_file_holds_every_number_of_the_final_track_a_report_the_benchmark_page_shows() -> None:
    """The /benchmark page reads every number from the site file, so the keys below are the contract with it: each is
    built here from the tracked report by its own rule, never by reading the kit's names back."""
    report = json.loads((ROOT / SOURCE_DIR / "track-a.json").read_text(encoding="utf-8"))["tracks"][0]
    numbers = site_numbers()
    tools = {(tool["tool"]): tool for tool in report["tools"]}
    for label, tool in TOOLS_A:
        entry = tools[tool]
        expected = {
            f"track-a-tuned/{label}-unjudged-10": (entry["unjudged_at_10"], f"{entry['unjudged_at_10'] * 100:.1f}%"),
            f"track-a-forms/{label}-queries-answered": (entry["answered"], f"{entry['answered']:,}"),
            f"track-a-forms/{label}-errors": (entry["errors"], f"{entry['errors']:,}"),
            f"track-a-latency/{label}-latency-p50": (entry["latency_p50_ms"], f"{entry['latency_p50_ms']:,.0f} ms"),
            f"track-a-latency/{label}-latency-p95": (entry["latency_p95_ms"], f"{entry['latency_p95_ms']:,.0f} ms"),
        }
        for kind in KINDS:
            for metric in ("recall@20", "ndcg@10"):
                value = entry["strata"][kind][metric]
                expected[f"track-a-kinds/{label}-{kind}-{_slug(metric)}"] = (value, f"{value:.3f}")
        for key, (value, shown) in expected.items():
            assert key in numbers, key
            assert numbers[key]["value"] == value and numbers[key]["shown"] == shown, key
            assert numbers[key]["status"] == "final" and numbers[key]["caveat"].strip(), key
        for form, other in entry["other_forms"].items():
            for field in ("recall@20", "ndcg@10", "mrr"):
                key = f"track-a-forms/{tool}-{form}-{_slug(field)}"
                assert numbers[key]["value"] == other[field] and numbers[key]["shown"] == f"{other[field]:.3f}", key
            for field, name in (("answered", "queries-answered"), ("errors", "errors")):
                key = f"track-a-forms/{tool}-{form}-{name}"
                assert numbers[key]["value"] == other[field] and numbers[key]["shown"] == f"{other[field]:,}", key
    for kind in KINDS:
        key = f"track-a-kinds/queries-of-kind-{kind}"
        assert numbers[key]["value"] == report["strata"][kind] and numbers[key]["shown"] == str(report["strata"][kind])
    assert numbers["track-a-forms/queries-asked-per-tool"]["value"] == report["queries"]


def test_the_site_file_carries_the_other_tools_upper_bound_as_final_numbers_with_a_caveat_that_names_the_tools() -> (
    None
):
    bound = json.loads((ROOT / SOURCE_DIR / "track-a-bound.json").read_text(encoding="utf-8"))["pool"]["headline"]
    numbers = site_numbers()
    for metric in ("recall@20", "ndcg@10", "mrr"):
        number = numbers[f"track-a-bound/other-tools-upper-bound-{_slug(metric)}"]
        assert number["value"] == bound[metric]["best_other_best_case"], metric
        assert number["shown"] == f"{bound[metric]['best_other_best_case']:.3f}" and number["status"] == "final"
        assert number["label"] is None and number["model"] is None
    assert {bound[m]["best_other"] for m in ("recall@20", "ndcg@10", "mrr")} == {
        "searchcode/keywords",
        "github/keywords",
    }
    caveat = numbers["track-a-bound/other-tools-upper-bound-recall-20"]["caveat"]
    for word in ("unjudged", "what-if", "searchcode", "GitHub", "keyword"):
        assert word in caveat, word


def test_the_pre_final_scores_are_in_neither_the_kit_nor_the_site_file_nor_the_tracked_sources() -> None:
    """The final judge round moved ours from 0.9622 / 0.8790 to 0.9534 / 0.8714; the history stays in the README's
    threats section and the site drops that sentence, so no machine-read file carries the old pair, and the numbers
    the site shows for ours are the final ones."""
    for path in (
        ROOT / "eval" / "benchmark" / "credibility.json",
        ROOT / "eval" / "benchmark" / SITE_NAME,
        *sorted((ROOT / SOURCE_DIR).glob("*.json")),
    ):
        text = path.read_text(encoding="utf-8")
        for old in ("0.9622", "0.8790"):
            assert old not in text, (path.name, old)
    numbers = site_numbers()
    assert numbers["track-a-tuned/ours-recall-20"]["shown"] == "0.953"
    assert numbers["track-a-tuned/ours-ndcg-10"]["shown"] == "0.871"


def test_unjudged_at_10_is_shown_as_a_percentage_while_its_value_stays_a_fraction() -> None:
    kit = {
        h["id"]: h
        for h in json.loads((ROOT / "eval" / "benchmark" / "credibility.json").read_text("utf-8"))["headlines"]
    }
    ours = next(m for m in kit["track-a-tuned"]["metrics"] if m["name"] == "ours: unjudged@10")
    assert ours["unit"] == "percent" and ours["shown"].endswith("%") and 0 < ours["value"] < 1
    assert ours["shown"] == f"{ours['value'] * 100:.1f}%"


def threats_file(root: Path, figures: list[dict] | None = None, derived: list[dict] | None = None) -> str:
    """A table source shaped like `threats-figures.json`: figures with key, expression, group, unit and value."""
    path = "src/threats.json"
    (root / "src").mkdir(exist_ok=True)
    figures = figures if figures is not None else [
        {"key": "lab-ours-proofs-only-ndcg-10", "expression": "lab('ours','proofs_only','ndcg@10')",
         "group": "Threat 2: labels", "unit": "fraction", "value": 0.761},
        {"key": "lab-ours-judged-ndcg-10", "expression": "lab('ours','judged','ndcg@10')",
         "group": "Threat 2: labels", "unit": "fraction", "value": 0.8714},
        {"key": "dep-ghk-mean-files", "expression": "dep('ghk','mean_files')", "group": "Threat 8: files",
         "unit": "decimal1", "value": 7.3468},
    ]  # fmt: skip
    derived = derived if derived is not None else [
        {"expression": "lab('ours','judged','ndcg@10')-lab('ours','proofs_only','ndcg@10')",
         "group": "Threat 2: labels", "formula": "difference", "base": "lab('ours','proofs_only','ndcg@10')",
         "new": "lab('ours','judged','ndcg@10')"},
    ]  # fmt: skip
    document = {"schema": 1, "generated": "2026-11-13T09:00:00Z", "figures": figures, "derived": derived}
    (root / path).write_text(json.dumps(document), encoding="utf-8")
    return path


def threats_spec(path: str) -> HeadlineSpec:
    return HeadlineSpec("threats", "Threats", "final", "Lower bounds.", tables=(TableSpec(path),))


def test_a_table_source_expands_into_one_number_per_figure_with_its_group_and_a_pointer_that_re_reads_it(
    tmp_path: Path,
) -> None:
    path = threats_file(tmp_path)
    kit = build([threats_spec(path)], tmp_path)
    headline = kit["headlines"][0]
    names = [m["name"] for m in headline["metrics"]]
    assert names == ["lab('ours','proofs_only','ndcg@10')", "lab('ours','judged','ndcg@10')", "dep('ghk','mean_files')"]
    first, _, third = headline["metrics"]
    assert first["shown"] == "0.761" and first["group"] == "Threat 2: labels" and third["shown"] == "7.3"
    assert first["source"]["pointer"] == "/figures[key=lab-ours-proofs-only-ndcg-10]/value"
    assert first["source"]["date"] == "2026-11-13" and headline["date"] == "2026-11-13"
    (item,) = headline["derived"]
    assert item["formula"] == "difference" and item["group"] == "Threat 2: labels"
    assert item["value"] == pytest.approx(0.8714 - 0.761) and item["shown"] == "0.110"
    assert item["inputs"] == ["lab('ours','proofs_only','ndcg@10')", "lab('ours','judged','ndcg@10')"]
    assert check(kit, tmp_path) == [], "a table's numbers re-read from the file like any other"
    (tmp_path / path).write_text((tmp_path / path).read_text().replace("0.761", "0.762"), encoding="utf-8")
    assert any("changed" in problem for problem in check(kit, tmp_path))


def test_the_difference_the_absolute_difference_and_the_reduction_are_derived_from_two_numbers() -> None:
    values = {"low": 0.9, "high": 0.7, "tk10": 3470.0, "tk20": 2984.2, "files": 663, "absent": 34}
    spec = {
        "difference": ("low", "high"),
        "abs_difference": ("low", "high"),
        "reduction": ("tk10", "tk20"),
        "share_percent": ("files", "absent"),
    }
    from engineering_corpus.bench.credibility import _derive

    got = {f: _derive("h", DerivedSpec(f, f, base, new), values) for f, (base, new) in spec.items()}
    assert got["difference"]["value"] == pytest.approx(-0.2) and got["difference"]["shown"] == "-0.200"
    assert got["abs_difference"]["value"] == pytest.approx(0.2) and got["abs_difference"]["shown"] == "0.200"
    assert got["reduction"]["value"] == pytest.approx(1 - 2984.2 / 3470.0) and got["reduction"]["shown"] == "14.0%"
    assert got["share_percent"]["value"] == pytest.approx(34 / 663) and got["share_percent"]["shown"] == "5.1%"


def test_a_table_with_a_wrong_key_a_duplicate_an_unknown_unit_or_an_unknown_input_stops_the_build(
    tmp_path: Path,
) -> None:
    good = {"key": "dep-ghk-mean-files", "expression": "dep('ghk','mean_files')", "group": "g", "unit": "decimal1",
            "value": 7.3}  # fmt: skip
    cases = {
        "key": [{**good, "key": "other"}],
        "twice": [good, good],
        "unit": [{**good, "unit": "furlongs"}],
        "group": [{k: v for k, v in good.items() if k != "group"}],
        "number": [{**good, "value": "7.3"}],
    }
    for match, figures in cases.items():
        folder = tmp_path / match
        folder.mkdir()
        path = threats_file(folder, figures, [])
        with pytest.raises(CredibilityError, match=match):
            build([threats_spec(path)], folder)
    folder = tmp_path / "input"
    folder.mkdir()
    bad = [{"expression": "x-y", "group": "g", "formula": "difference", "base": "nope", "new": good["expression"]}]
    with pytest.raises(CredibilityError, match="nope"):
        build([threats_spec(threats_file(folder, [good], bad))], folder)


def test_the_site_file_carries_a_numbers_group_when_the_kit_has_one_and_nothing_when_it_has_not(
    tmp_path: Path,
) -> None:
    kit = build([threats_spec(threats_file(tmp_path))], tmp_path)
    site = site_export(kit, "d" * 64)
    numbers = site["numbers"]
    assert sorted(numbers) == [
        "threats/dep-ghk-mean-files",
        "threats/lab-ours-judged-ndcg-10",
        "threats/lab-ours-judged-ndcg-10-lab-ours-proofs-only-ndcg-10",
        "threats/lab-ours-proofs-only-ndcg-10",
    ]
    assert numbers["threats/dep-ghk-mean-files"]["group"] == "Threat 8: files"
    derived = next(n for n in numbers.values() if n["derived"])
    assert derived["group"] == "Threat 2: labels" and derived["shown"] == "0.110"
    assert check_site(site, kit, "d" * 64) == []
    (tmp_path / "x.json").write_text('{"a": 3}', encoding="utf-8")
    metric = MetricSpec("a", "x.json", "/a", "count")
    plain = site_export(build([HeadlineSpec("t", "T", "final", "c", (metric,))], tmp_path), "d" * 64)
    assert "group" not in plain["numbers"]["t/a"]


def test_the_real_threats_headline_is_final_grouped_by_threat_and_agrees_with_the_published_numbers() -> None:
    kit = {
        h["id"]: h
        for h in json.loads((ROOT / "eval" / "benchmark" / "credibility.json").read_text("utf-8"))["headlines"]
    }
    threats = kit["track-a-threats"]
    assert threats["status"] == "final" and threats["model"] is None and len(threats["metrics"]) > 50
    by_name = {m["name"]: m for m in threats["metrics"]}
    for item in (*threats["metrics"], *threats["derived"]):
        assert item["group"].startswith(("Threat ", "Threats: ")), item["name"]
        assert item["name"].strip() and item["shown"], item["name"]
    for item in threats["derived"]:
        assert set(item["inputs"]) <= set(by_name), item["name"]
    tuned = {m["name"]: m for m in kit["track-a-tuned"]["metrics"]}
    for tool, label in (("ours", "ours"), ("ghk", "github keywords"), ("sck", "searchcode keywords")):
        for metric in ("recall@20", "ndcg@10", "mrr"):
            name = f"pub('{tool}','{metric}')"
            if name in by_name:
                assert by_name[name]["value"] == tuned[f"{label}: {metric}"]["value"], name
    assert "0.9622" not in json.dumps(threats) and "0.8790" not in json.dumps(threats)


def test_the_counts_the_page_states_about_the_queries_and_the_drift_are_figures_of_the_threats_headline() -> None:
    """Counts the threats text and the page state in words: the query set, the seed split, and how many of the files
    searchcode returned from drifted repositories did not exist at our pin."""
    kit = {
        h["id"]: h
        for h in json.loads((ROOT / "eval" / "benchmark" / "credibility.json").read_text("utf-8"))["headlines"]
    }
    figures = {m["name"]: m for m in kit["track-a-threats"]["metrics"]}
    derived = {d["name"]: d for d in kit["track-a-threats"]["derived"]}
    counts = {
        "x.queries_written": 133, "x.queries_seed": 20, "x.queries_not_seed": 104, "x.drift_repos": 7,
        "x.drift_repos_total": 12, "x.drift_queries": 75, "x.drift_files_keywords": 663, "x.drift_absent_keywords": 34,
        "x.drift_files_query": 357, "x.drift_absent_query": 17, "x.drift_modified_pairs": 158,
    }  # fmt: skip
    for name, value in counts.items():
        assert figures[name]["value"] == value and figures[name]["unit"] == "count", name
    assert figures["x.queries_seed"]["value"] + figures["x.queries_not_seed"]["value"] == 124
    assert derived["x.drift_absent_share_keywords"]["shown"] == "5.1%"
    assert derived["x.drift_absent_share_query"]["shown"] == "4.8%"
    assert derived["x.drift_absent_share_query"]["inputs"] == ["x.drift_files_query", "x.drift_absent_query"]
    for name in (*counts, "x.drift_absent_share_keywords", "x.drift_absent_share_query"):
        item = figures.get(name) or derived[name]
        assert item["group"].startswith(("Threat 1:", "Threat 6:")), name


PROGRESS = """2026-11-13 07:59:36 start 01-small (free 5232 MB)
2026-11-13 08:00:27 end 01-small: exit: 0 (pid 1, peak sampled footprint 1157MB)
2026-11-13 08:00:27   github.com/o/small @ 672971d: 46 files, 85 chunks, 4 skipped, 69 dependency facts
2026-11-13 08:00:27 start 02-big (free 5230 MB)
2026-11-13 09:10:27 end 02-big: exit: 0 (pid 2, peak sampled footprint 1565MB)
2026-11-13 09:10:27   github.com/o/big @ 16d1ccf: 863 files, 5448 chunks, 20 skipped, 14 secrets masked
2026-11-13 09:10:27 all two done; free disk 4.3Gi
"""


def first_run_root(tmp_path: Path, progress: str = PROGRESS, tokens: dict | None = None) -> Path:
    folder = tmp_path / "data" / "h35-logs"
    folder.mkdir(parents=True)
    (folder / "h35.progress").write_text(progress, encoding="utf-8")
    tokens = tokens if tokens is not None else {
        "github.com/o/small": {"chunks": 85, "tokens": 38753},
        "github.com/o/big": {"chunks": 5448, "tokens": 3400787},
    }  # fmt: skip
    (folder / "tokens.json").write_text(json.dumps(tokens), encoding="utf-8")
    return tmp_path


BRIEF_OR_DECISION_ID = re.compile(r"\b[EHOW]\d{1,2}[a-z]?\b|\bD-\d{3}\b")
# A staff session's name in any tracked file is already refused by test_public_repo; here the role that runs the work.
ROLE_NAME = re.compile(r"\bPM\b")


def test_no_public_kit_text_names_a_brief_a_decision_or_a_staff_session() -> None:
    """The kit and the benchmark README are read by the public: a brief id, a decision id or a staff
    name for the role that runs the work means nothing to a reader. Say what changed and its date."""
    folder = ROOT / "eval" / "benchmark"
    for name in ("credibility.json", "credibility.md", SITE_NAME, "README.md"):
        text = (folder / name).read_text(encoding="utf-8")
        for pattern in (BRIEF_OR_DECISION_ID, ROLE_NAME):
            found = sorted({m.group(0) for m in pattern.finditer(text)})
            assert not found, (name, found)


def test_no_caveat_calls_a_score_a_lower_bound() -> None:
    """A file no judge graded counts as not relevant, but if it is relevant it also joins the relevant set that every
    tool which did not return it is scored against, so grading can lower a score as well as raise it: no score is a
    one-sided bound. Only a measured time (the first run's) is a lower bound."""
    kit = json.loads((ROOT / "eval" / "benchmark" / "credibility.json").read_text("utf-8"))["headlines"]
    for headline in kit:
        if headline["id"] != "first-run-time":
            # "The most", "a ceiling" and "no assignment" claim more than the worlds checked: say what-if instead.
            assert not re.search(r"lower[ -]bound|ceiling", headline["caveat"], re.IGNORECASE), headline["id"]
            assert "lower bound" not in headline["title"].lower(), headline["id"]


@pytest.mark.parametrize("name", ["track-a.json", "track-b.json"])
def test_the_notes_of_the_tracked_track_reports_call_no_score_a_lower_bound(name: str) -> None:
    """The same rule for the notes the two track reports carry: a file nobody graded can lower a tool's score as well
    as raise it, so the two notes about ungraded files say "either way", never "lower bound"."""
    notes = json.loads((ROOT / "eval" / "benchmark" / "sources" / name).read_text("utf-8"))["notes"]
    assert not [note for note in notes if re.search(r"lower[ -]bound", note, re.IGNORECASE)]
    about_ungraded = [note for note in notes if note.startswith(("Files a tool returned", "Only the first"))]
    assert len(about_ungraded) == 2
    assert all("either way" in note for note in about_ungraded)


def test_the_first_run_is_summarised_from_the_run_log_and_the_stored_chunks_with_rates_and_a_total(
    tmp_path: Path,
) -> None:
    document, day = _first_run_summary(first_run_root(tmp_path))
    assert day == "2026-11-13"
    small, big = document["repos"]
    assert (small["name"], small["commit"], small["files"], small["chunks"], small["skipped"]) == (
        "small", "672971d", 46, 85, 4,
    )  # fmt: skip
    assert small["seconds"] == 51 and small["peak_footprint_mb"] == 1157 and small["tokens"] == 38753
    assert small["chunks_per_second"] == pytest.approx(85 / 51) and small["tokens_per_second"] == pytest.approx(
        38753 / 51
    )
    assert (
        big["seconds"] == 4200 and big["chunks"] == 5448 and big["tokens_per_second"] == pytest.approx(3400787 / 4200)
    )
    total = document["total"]
    assert total["files"] == 909 and total["chunks"] == 5533 and total["seconds"] == 4251
    assert total["chunks_per_second"] == pytest.approx(5533 / 4251)
    assert total["tokens"] == 38753 + 3400787 and total["peak_footprint_mb"] == 1565
    assert document["calculated"]["chunks_1000_minutes"] == pytest.approx(1000 / (5533 / 4251) / 60)
    assert document["calculated"]["chunks_10000_hours"] == pytest.approx(10000 / (5533 / 4251) / 3600)


def test_a_first_run_log_with_a_failed_repo_a_missing_summary_or_missing_tokens_stops_the_build(
    tmp_path: Path,
) -> None:
    cases = {
        "exit": PROGRESS.replace("exit: 0 (pid 2", "exit: 137 (pid 2"),
        "summary": "\n".join(line for line in PROGRESS.splitlines() if "o/big @" not in line) + "\n",
        "end": PROGRESS.replace("2026-11-13 09:10:27 end 02-big: exit: 0 (pid 2, peak sampled footprint 1565MB)\n", ""),
    }  # fmt: skip
    for match, progress in cases.items():
        folder = tmp_path / match
        folder.mkdir()
        with pytest.raises(CredibilityError, match=match):
            _first_run_summary(first_run_root(folder, progress))
    folder = tmp_path / "tokens"
    folder.mkdir()
    with pytest.raises(CredibilityError, match="tokens"):
        _first_run_summary(first_run_root(folder, tokens={"github.com/o/small": {"chunks": 85, "tokens": 1}}))
    folder = tmp_path / "chunks"
    folder.mkdir()
    wrong = {"github.com/o/small": {"chunks": 85, "tokens": 1}, "github.com/o/big": {"chunks": 5, "tokens": 1}}
    with pytest.raises(CredibilityError, match="chunks"):
        _first_run_summary(first_run_root(folder, tokens=wrong))


def test_the_real_first_run_headline_holds_the_measured_table_with_its_rates_and_its_limits() -> None:
    kit = {
        h["id"]: h
        for h in json.loads((ROOT / "eval" / "benchmark" / "credibility.json").read_text("utf-8"))["headlines"]
    }
    first = kit["first-run-time"]
    assert first["status"] == "final" and first["model"] is None
    by_name = {m["name"]: m for m in first["metrics"]}
    assert by_name["all: chunks"]["value"] == 9536 and by_name["all: chunks"]["shown"] == "9,536"
    assert by_name["all: seconds"]["shown"] == "7,513 s" and by_name["all: chunks per second"]["shown"] == "1.27"
    assert by_name["rtk: tokens per second"]["value"] == pytest.approx(820, abs=1)
    assert by_name["calculated: 1,000 chunks take"]["shown"] == "13 min"
    assert by_name["calculated: 10,000 chunks take"]["shown"] == "2.2 h"
    assert by_name["rtk: peak footprint (MB)"]["shown"] == "1,565"
    for repo in ("itsdangerous", "markitdown", "fmt", "moneyprinterturbo", "rtk"):
        assert 700 < by_name[f"{repo}: tokens per second"]["value"] < 900, repo
    for word in ("lower bound", "clone", "download", "one machine"):
        assert word in first["caveat"], word


HELD_OUT_TOOLS = ("ours", "github-keywords", "searchcode-keywords")
HELD_OUT_METRICS = ("recall-20", "ndcg-10", "mrr")
HELD_OUT_SOURCES = ("issue", "docs-index", "layout")


def test_the_held_out_headline_is_final_and_carries_the_keys_the_benchmark_page_reads() -> None:
    """The keys are the contract with the page (the key map sent to its builder): any rename is announced first."""
    kit = {
        h["id"]: h
        for h in json.loads((ROOT / "eval" / "benchmark" / "credibility.json").read_text("utf-8"))["headlines"]
    }
    held = kit["held-out"]
    assert held["status"] == "final" and held["model"] is None and "waiting_on" not in held
    for word in (
        "before any change made from these queries",
        "spent for tuning",
        "Sonnet",
        "upstream HEAD",
        "pinned commit",
        "not relevant",
        "unjudged@20",
        "either way",
    ):
        assert word in held["caveat"], word
    # The set's misses have fed ranking work since the answers were recorded: no sentence says it was never used.
    assert "never used" not in held["caveat"]
    # An ungraded file that is relevant also joins the denominator of every tool that did not return it, so no score is
    # a bound in one direction; the caveat must not call one.
    assert "lower bound" not in held["caveat"]
    site = site_numbers()
    expected = []
    for tool in HELD_OUT_TOOLS:
        public = tool != "ours"
        expected += [
            f"{tool}-{m}" for m in (*HELD_OUT_METRICS, "unjudged-10", "unjudged-20", "queries-answered", "errors")
        ]
        expected += [f"{tool}-proofs-at-head-{m}" for m in HELD_OUT_METRICS]
        expected += [f"{tool}-{src}-queries-{m}" for src in HELD_OUT_SOURCES for m in HELD_OUT_METRICS]
        if public:
            expected += [f"{tool}-post-pin-upper-bound-{m}" for m in HELD_OUT_METRICS]
            expected += [f"{tool}-proofs-at-head-post-pin-upper-bound-{m}" for m in HELD_OUT_METRICS]
            expected.append(f"{tool}-post-pin-files")
    expected += [
        "queries-total",
        "queries-with-proof-at-head",
        "post-pin-files",
        *(f"queries-{s}" for s in HELD_OUT_SOURCES),
        "worlds",
        *(f"ours-leads-in-worlds-{m}" for m in HELD_OUT_METRICS),
        *(
            f"{tool}-{m}-{end}-of-the-eight-worlds"
            for tool in HELD_OUT_TOOLS
            for m in HELD_OUT_METRICS
            for end in ("lowest", "highest")
        ),
    ]
    for key in expected:
        number = site[f"held-out/{key}"]
        assert number["status"] == "final" and number["label"] is None and number["model"] is None, key
        assert number["caveat"].strip() and number["date"] and number["shown"], key
    held_keys = {k.split("/", 1)[1] for k in site if k.startswith("held-out/")}
    assert held_keys == set(expected), sorted(held_keys ^ set(expected))
    # The page prints one "measured on" day per headline, so every number of it carries that one day.
    days = {site[f"held-out/{key}"]["date"] for key in expected}
    assert days == {held["date"]}, (sorted(days), held["date"])
    assert not any(k.startswith("held-out/ours-") and "upper-bound" in k for k in site), "ours has no post-pin files"


def test_track_b_is_final_with_four_tools_the_bound_and_the_worlds_and_says_it_is_a_sample() -> None:
    kit = {
        h["id"]: h
        for h in json.loads((ROOT / "eval" / "benchmark" / "credibility.json").read_text("utf-8"))["headlines"]
    }
    track = kit["track-b"]
    assert track["status"] == "final" and track["model"] is None and "waiting_on" not in track
    for word in ("9 cross-repo queries", "a sample, not a rate", "either way", "Sourcegraph", "post-pin"):
        assert word in track["caveat"], word
    site = site_numbers()
    tools = ("ours", "github-keywords", "searchcode-keywords", "sourcegraph-keywords")
    value = lambda key: site[f"track-b/{key}"]["value"]  # noqa: E731
    for tool in tools:
        for m in ("recall-20", "ndcg-10", "mrr", "unjudged-10", "unjudged-20"):
            number = site[f"track-b/{tool}-{m}"]
            assert number["status"] == "final" and number["label"] is None and number["caveat"].strip(), (tool, m)
        assert 0 <= value(f"{tool}-unjudged-10") <= value(f"{tool}-unjudged-20") <= 1, tool
    for tool in ("github-keywords", "searchcode-keywords"):
        for m in ("recall-20", "ndcg-10", "mrr"):
            assert value(f"{tool}-post-pin-upper-bound-{m}") >= value(f"{tool}-{m}") - 1e-12, (tool, m)
    assert value("queries-total") == 9 and value("worlds") == 16
    for m in ("recall-20", "ndcg-10", "mrr"):
        assert value(f"ours-leads-in-worlds-{m}") == 16, m
        assert (
            value(f"ours-{m}-lowest-of-the-worlds") > 0
            and value(f"ours-{m}-smallest-margin-over-the-best-other-tool-in-the-worlds") > 0
        )
        assert all(value(f"ours-{m}") > value(f"{tool}-{m}") for tool in tools[1:]), m
    assert not any(k.startswith("track-b/ours-post-pin") for k in site), "ours returns no post-pin file"


def test_track_a_bound_carries_the_128_combinations_in_which_ours_stays_first() -> None:
    site = site_numbers()
    assert site["track-a-bound/worlds"]["value"] == 128
    for m in ("recall-20", "ndcg-10", "mrr"):
        assert site[f"track-a-bound/ours-leads-in-worlds-{m}"]["value"] == 128, m
        assert site[f"track-a-bound/ours-{m}-smallest-margin-over-the-best-other-arm-in-the-worlds"]["value"] > 0, m
    assert "128 combinations" in site["track-a-bound/worlds"]["caveat"]


def test_the_readme_held_out_block_lists_the_main_rows_and_points_to_the_kit_for_the_rest() -> None:
    text = (ROOT / README).read_text(encoding="utf-8")
    block = text.split("<!-- credibility:begin held-out -->", 1)[1].split("<!-- credibility:end held-out -->", 1)[0]
    rows = [line for line in block.splitlines() if line.startswith("| ") and not line.startswith("| number")]
    assert len(rows) == len(README_ROWS["held-out"]) == 21, len(rows)
    assert "| ours: recall@20 | 0.893 |" in block and "| GitHub code search keywords: unjudged@20 |" in block
    assert "upper bound" not in "".join(rows) and "issue queries" not in "".join(rows)
    assert "eval/benchmark/credibility.md" in block


def test_the_held_out_numbers_agree_with_each_other_and_with_the_rule_that_defines_them() -> None:
    site = site_numbers()
    value = lambda key: site[f"held-out/{key}"]["value"]  # noqa: E731
    for tool in HELD_OUT_TOOLS:
        # The top twenty holds the top ten, so the ungraded share over twenty cannot be smaller than over ten.
        assert 0 <= value(f"{tool}-unjudged-10") <= value(f"{tool}-unjudged-20") <= 1, tool
    assert value("ours-unjudged-10") == 0 and value("ours-unjudged-20") > 0.4  # ranks 11 to 20 were not graded
    assert value("worlds") == 8
    for m in HELD_OUT_METRICS:
        assert value(f"ours-leads-in-worlds-{m}") == 8, m  # ours is first in every combination, on every metric
        for tool in HELD_OUT_TOOLS:
            assert (
                value(f"{tool}-{m}-lowest-of-the-eight-worlds")
                <= value(f"{tool}-{m}")
                <= value(f"{tool}-{m}-highest-of-the-eight-worlds")
            ), (tool, m)
    assert value("queries-total") == 58 and value("queries-with-proof-at-head") == 57
    assert sum(value(f"queries-{s}") for s in HELD_OUT_SOURCES) == value("queries-total")
    assert value("github-keywords-post-pin-files") + value("searchcode-keywords-post-pin-files") == value(
        "post-pin-files"
    )
    for tool in HELD_OUT_TOOLS:
        assert value(f"{tool}-queries-answered") == 58 and value(f"{tool}-errors") == 0, tool
        for m in HELD_OUT_METRICS:
            assert 0 <= value(f"{tool}-{m}") <= 1 and 0 <= value(f"{tool}-proofs-at-head-{m}") <= 1, (tool, m)
            if tool != "ours":
                # Counting every post-pin file relevant can only help a tool, on all 58 and on the 57.
                assert value(f"{tool}-post-pin-upper-bound-{m}") >= value(f"{tool}-{m}") - 1e-12, (tool, m)
                assert (
                    value(f"{tool}-proofs-at-head-post-pin-upper-bound-{m}")
                    >= value(f"{tool}-proofs-at-head-{m}") - 1e-12
                )
    assert (
        site["held-out/ours-unjudged-10"]["unit"] == "percent" and site["held-out/ours-recall-20"]["unit"] == "fraction"
    )
    # The page leads with ours: first on every metric, even against the other tools' upper bounds.
    for m in HELD_OUT_METRICS:
        for tool in ("github-keywords", "searchcode-keywords"):
            assert value(f"ours-{m}") > value(f"{tool}-post-pin-upper-bound-{m}"), (tool, m)


def test_the_display_name_calls_the_tool_github_code_search_and_leaves_other_names_alone() -> None:
    assert display_name("github keywords: recall@20") == "GitHub code search keywords: recall@20"
    assert display_name("github query: errors") == "GitHub code search query: errors"
    assert display_name("published: github keywords") == "published: GitHub code search keywords"
    assert display_name("github keywords, post-pin upper bound: mrr") == (
        "GitHub code search keywords, post-pin upper bound: mrr"
    )
    assert display_name("ours: recall@20") == "ours: recall@20"
    assert display_name("searchcode keywords: recall@20") == "searchcode keywords: recall@20"


def test_a_number_shows_the_display_name_and_keeps_the_key_of_the_name_it_was_built_with(root: Path) -> None:
    spec = HeadlineSpec(
        "t",
        "Title",
        "final",
        "Caveat.",
        (MetricSpec("github keywords: recall@20", "r.json", "/a", "fraction"),),
        (
            DerivedSpec(
                "github keywords change", "relative_change", "github keywords: recall@20", "github keywords: recall@20"
            ),
        ),
    )
    (root / "r.json").write_text('{"a": 0.5}', encoding="utf-8")
    document = build([spec], root, {"r.json": "2026-11-13"})
    headline = document["headlines"][0]
    assert [m["name"] for m in headline["metrics"]] == ["GitHub code search keywords: recall@20"]
    assert headline["metrics"][0]["key"] == "github-keywords-recall-20"
    assert headline["derived"][0]["name"] == "GitHub code search keywords change"
    assert headline["derived"][0]["inputs"] == ["GitHub code search keywords: recall@20"] * 2
    assert check(document, root) == []
    site = site_export(document, "0" * 64)
    assert set(site["numbers"]) == {"t/github-keywords-recall-20", "t/github-keywords-change"}
    assert site["numbers"]["t/github-keywords-recall-20"]["name"] == "GitHub code search keywords: recall@20"


def test_the_kit_and_the_site_file_call_the_tool_github_code_search_everywhere_and_every_key_stays() -> None:
    kit = json.loads((ROOT / "eval" / "benchmark" / "credibility.json").read_text(encoding="utf-8"))["headlines"]
    site = json.loads((ROOT / "eval" / "benchmark" / SITE_NAME).read_text(encoding="utf-8"))
    texts = [h["title"] + " " + h["caveat"] for h in kit]
    texts += [m["name"] for h in kit for m in (*h["metrics"], *h["derived"])]
    texts += [n["name"] for n in site["numbers"].values()]
    texts += [h["title"] + " " + h["caveat"] for h in site["headlines"].values()]
    assert not [t for t in texts if re.search(r"\bgithub (keywords|query)\b|GitHub(?! code search)", t)]
    assert "GitHub code search keywords: recall@20" in {n["name"] for n in site["numbers"].values()}
    for key in (
        "held-out/github-keywords-recall-20",
        "track-a-tuned/github-keywords-recall-20",
        "track-b/github-keywords-mrr",
    ):
        assert key in site["numbers"], key
    assert not [k for k in site["numbers"] if "code-search" in k]


def test_the_published_agent_level_headline_is_the_pilot_with_its_totals_its_model_and_its_pack() -> None:
    kit = {
        h["id"]: h
        for h in json.loads((ROOT / "eval" / "benchmark" / "credibility.json").read_text("utf-8"))["headlines"]
    }
    held = kit["agent-level"]
    assert held["status"] == "final" and held["model"] == "claude-sonnet-5-5" and "waiting_on" not in held
    assert held["date"] == "2026-11-13", "dated by the day the runs ended, not the day the file was made"
    by_key = {m["key"]: m["value"] for m in held["metrics"]}
    assert (by_key["cases"], by_key["agents"], by_key["runs"]) == (7, 7, 14)
    assert (by_key["with-graders-passed"], by_key["without-graders-passed"]) == (17, 2)
    assert by_key["with-graders-total"] == by_key["without-graders-total"] == 21
    assert round(by_key["both-arms-cost-usd"], 2) == 16.01
    source = json.loads((ROOT / SOURCE_DIR / "agent-level.json").read_text(encoding="utf-8"))
    assert source["stage"] == "pilot" and source["engine_commit"] is None and source["model"] == "claude-sonnet-5-5"
    for digest in (source["pack"]["plugin_sha256"], source["pack"]["prompts_sha256"]):
        assert digest in held["caveat"], "the caveat names the pack by its digests"
    for words in (
        "pilot",
        "run once with the pack and once without it",
        "2026-11-13",
        "list price",
        "none of them called",
    ):
        assert words in held["caveat"], words
    assert not re.search(r"benchmark|\u2014|\u2013", held["caveat"] + held["title"], re.IGNORECASE)
    assert held["title"].startswith("Agent level, a pilot")


def _token_sources(root: Path, published: float, compact: float) -> Path:
    """The two tracked reports the tokens headline reads: track A's and the compact-results build's."""
    folder = root / "eval" / "benchmark" / "sources"
    folder.mkdir(parents=True)
    ours = {"tool": "engineering-corpus", "form": "query", "tokens_per_relevant_hit": published}
    (folder / "track-a.json").write_text(json.dumps({"tracks": [{"id": "A", "tools": [ours]}]}), encoding="utf-8")
    compact_ours = {"tool": "engineering-corpus", "tokens_per_relevant_hit": compact}
    (folder / "ours-h28.json").write_text(json.dumps({"tools": [compact_ours]}), encoding="utf-8")
    return root


def tokens_headline(root: Path) -> HeadlineSpec:
    return next(spec for spec in default_specs(root) if spec.id == "tokens-per-relevant-hit")


def test_the_tokens_headline_stays_interim_while_the_published_figure_predates_the_compact_build(
    tmp_path: Path,
) -> None:
    spec = tokens_headline(_token_sources(tmp_path, 3470.4, 1806.0))
    assert spec.status == "interim"
    assert {d.name for d in spec.derived} == {
        "change in tokens per relevant hit with compact results",
        "change in tokens per answer with compact results",
    }
    assert "still shows the published figure" in spec.caveat


def test_the_tokens_headline_turns_final_and_drops_the_comparison_once_track_a_is_recorded_on_the_compact_build(
    tmp_path: Path,
) -> None:
    spec = tokens_headline(_token_sources(tmp_path, 1806.0, 1806.0))
    assert spec.status == "final" and spec.derived == ()
    assert [m.name for m in spec.metrics] == [
        "published: ours",
        "published: github keywords",
        "published: searchcode keywords",
    ]
    assert "still shows" not in spec.caveat and "re-recorded" not in spec.caveat
    assert "o200k_base" in spec.caveat


def test_the_published_figure_counts_as_the_compact_build_within_five_percent_and_not_beyond(tmp_path: Path) -> None:
    assert tokens_headline(_token_sources(tmp_path / "near", 1806.0 * 1.049, 1806.0)).status == "final"
    assert tokens_headline(_token_sources(tmp_path / "far", 1806.0 * 1.06, 1806.0)).status == "interim"


def test_specs_given_as_a_function_are_built_after_the_sources_are_refreshed(root: Path) -> None:
    (root / "reports" / "c-parts").mkdir()
    (root / "reports" / "c-parts" / "x").write_text("1", encoding="utf-8")
    (root / "README.md").write_text(README_TEXT, encoding="utf-8")
    seen: list[bool] = []

    def specs(at: Path) -> tuple[HeadlineSpec, ...]:
        seen.append((at / SRC / "a.json").is_file())
        return published_specs()

    publish(root, specs, SOURCES, kit=Path("pub/credibility.json"), readme=Path("README.md"), dest=SRC, blocks=BLOCKS)
    assert seen == [True]


NOTE = "reports/note.json"


def _note_spec() -> HeadlineSpec:
    return HeadlineSpec(
        "x", "X", "final", "Base caveat.", metrics=(MetricSpec("m", A, f"{OURS}/tokens", "tokens"),), caveat_note=NOTE
    )


def test_a_headline_takes_a_caveat_note_from_a_tracked_file_and_an_empty_note_changes_nothing(root: Path) -> None:
    (root / NOTE).write_text(json.dumps({"schema": 1, "note": ""}), encoding="utf-8")
    assert build((_note_spec(),), root)["headlines"][0]["caveat"] == "Base caveat."
    (root / NOTE).write_text(json.dumps({"schema": 1, "note": "Ours ran on the release wheel."}), encoding="utf-8")
    doc = build((_note_spec(),), root)
    assert doc["headlines"][0]["caveat"] == "Base caveat. Ours ran on the release wheel."
    assert check(doc, root) == []


@pytest.mark.parametrize(
    ("body", "match"),
    [
        ({"note": "A note."}, "schema"),
        ({"schema": 2, "note": "A note."}, "schema"),
        ({"schema": 1, "note": 5}, "note"),
        ({"schema": 1}, "note"),
        ({"schema": 1, "note": "no full stop at the end"}, "full stop"),
        ({"schema": 1, "note": " leading space."}, "space"),
    ],
)
def test_a_caveat_note_that_is_malformed_or_unfinished_stops_the_build_naming_the_file(
    root: Path, body: dict, match: str
) -> None:
    (root / NOTE).write_text(json.dumps(body), encoding="utf-8")
    with pytest.raises(CredibilityError, match=rf"reports/note\.json.*{match}"):
        build((_note_spec(),), root)


def test_a_caveat_note_file_that_is_missing_stops_the_build_naming_it(root: Path) -> None:
    with pytest.raises(CredibilityError, match=r"reports/note\.json: not found"):
        build((_note_spec(),), root)


def _published_specs_with_note(root: Path | None = None) -> tuple[HeadlineSpec, ...]:
    latency = HeadlineSpec(
        "latency",
        "Latency",
        "final",
        "Base caveat.",
        metrics=(MetricSpec("m", f"{SRC}/a.json", f"{OURS}/tokens", "tokens"),),
        caveat_note=NOTE,
    )
    return (*published_specs(), latency)


def test_a_note_edited_without_regenerating_turns_the_published_check_red(published: Path) -> None:
    kit, readme = Path("pub/credibility.json"), Path("README.md")
    specs = _published_specs_with_note()
    (published / NOTE).write_text(json.dumps({"schema": 1, "note": ""}), encoding="utf-8")
    publish(published, specs, SOURCES, kit=kit, readme=readme, dest=SRC, blocks=BLOCKS)
    assert check_published(published, kit, readme, SRC, specs=specs) == []
    (published / NOTE).write_text(json.dumps({"schema": 1, "note": "Ours ran on the release wheel."}), encoding="utf-8")
    problems = check_published(published, kit, readme, SRC, specs=specs)
    assert any("is not what the specs build from the tracked sources" in p for p in problems), problems
    publish(published, specs, SOURCES, kit=kit, readme=readme, dest=SRC, blocks=BLOCKS)
    assert check_published(published, kit, readme, SRC, specs=specs) == []


def test_the_latency_headline_reads_its_note_from_the_tracked_file() -> None:
    spec = next(s for s in default_specs() if s.id == "track-a-latency")
    assert spec.caveat_note == "eval/benchmark/latency-build.json"
    note = json.loads((ROOT / spec.caveat_note).read_text(encoding="utf-8"))
    assert note["schema"] == 1 and isinstance(note["note"], str)
    assert note["note"] == "" or note["note"].endswith(".")


def test_the_tuned_caveat_says_the_first_held_out_set_is_spent_for_tuning() -> None:
    caveat = next(s for s in default_specs() if s.id == "track-a-tuned").caveat
    assert "The held-out set was the check, and it is now spent for tuning." in caveat
    assert "The held-out set is the check" not in caveat
