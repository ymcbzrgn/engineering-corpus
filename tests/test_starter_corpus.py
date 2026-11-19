"""The starter corpus's selection: the criteria are written code, applied the same way to every candidate, and the
slice config it writes is one `corpus index` accepts."""

import importlib.util
import re
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from engineering_corpus.intake import load_slice_config

ROOT = Path(__file__).resolve().parents[1]
TODAY = date(2026, 11, 12)


def module():
    spec = importlib.util.spec_from_file_location("starter_corpus", ROOT / "eval" / "starter_corpus.py")
    assert spec and spec.loader
    loaded = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(loaded)
    return loaded


sc = module()


def files(*extra: tuple[str, int], tests: int = 6, docs: int = 4, source_bytes: int = 1_000_000) -> list[list[Any]]:
    """A tree listing: a README, source, `tests` test files and `docs` doc pages."""
    pieces, rest = divmod(source_bytes, 250_000)
    listing: list[list[Any]] = [["README.md", 4000]]
    listing += [[f"src/m{i}.py", 250_000] for i in range(pieces)] + ([["src/rest.py", rest]] if rest else [])
    listing += [[f"tests/test_{i}.py", 2000] for i in range(tests)]
    listing += [[f"docs/page{i}.md", 3000] for i in range(docs)]
    listing += [list(e) for e in extra]
    return listing


def facts(repo: str = "o/a", **changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "repo": repo,
        "default_branch": "main",
        "spdx": "MIT",
        "archived": False,
        "fork": False,
        "private": False,
        "mirror": False,
        "pushed_at": "2026-10-01T00:00:00Z",
        "created_at": "2020-01-01T00:00:00Z",
        "stars": 5000,
        "language": "Python",
        "tree_truncated": False,
        "files": files(),
    }
    return {**base, **changes}


def test_the_walkers_path_and_size_rules_are_applied_to_a_tree_listing():
    survives = sc.survives
    assert survives("src/a.py", 100)
    assert not survives("node_modules/x/a.js", 100), "an excluded directory anywhere above the file"
    assert not survives("a/vendor/b.go", 100)
    assert not survives("package-lock.json", 100), "a lock file"
    assert not survives("static/logo.PNG", 100), "an excluded suffix, any case"
    assert not survives("dist/app.min.js", 100)
    assert survives("src/just.py", 300_000)
    assert survives("src/big.py", 300_001), "a source file may be larger, up to the source cap"
    assert survives("src/big.py", 2_000_000)
    assert not survives("src/huge.py", 2_000_001), "over the source cap"
    assert survives("CHANGELOG.md", 1_000_000), (
        "a Markdown file outside a test folder may be as large as the source cap"
    )
    assert not survives("CHANGELOG.md", 2_000_001), "over the document cap"
    assert not survives("tests/notes.md", 300_001), "a document in a test folder keeps the general cap"
    assert not survives("page.mdx", 300_001), "mdx is not Markdown to the walker"
    assert not survives("data/openapi.json", 300_001)


def test_the_cap_follows_the_files_language_as_the_walker_decides_it():
    cap = sc.size_cap
    source = ("src/a.py", "web/App.tsx", "Makefile", "sub/Dockerfile", "CMakeLists.txt", "build.gradle", "api.proto")
    documents = ("CHANGELOG.md", "docs/spec.rst", "README.markdown", "a/B.MD")
    general = (
        *("notes.txt", "NOTES", "a/.hidden", "conf/app.yml", "app.toml", "x.JSON"),
        *("i.htm", "m.css", "m.SCSS", "s.sql", "p.xml", "i.svg", "data.jsonl", "page.mdx", "trailing."),
    )
    for path in (*source, *documents, "x.RS"):
        assert cap(path) == sc.MAX_SOURCE_FILE_BYTES, path
    for path in general:
        assert cap(path) == sc.MAX_FILE_BYTES, path


def test_a_source_file_in_a_test_folder_keeps_the_general_cap():
    cap = sc.size_cap
    for path in (
        "test/gtest/gtest/gtest.h",
        "tests/test_big.py",
        "pkg/__tests__/a.ts",
        "x/testdata/big.go",
        "spec/models_spec.rb",
        "app/fixtures/data.py",
        "src/Tests/Big.cs",
        "a/TEST/b.c",
        "docs/tests/spec.md",
        "test/README.rst",
    ):
        assert cap(path) == sc.MAX_FILE_BYTES, path
    for path in (
        "packages/workflows/src/dag-executor.test.ts",
        "src/test_helpers.py",
        "src/attestation/a.py",
        "specs/a.py",
        "src/fixtures.py",
        "test.py",
        "src/tests.py",
    ):
        assert cap(path) == sc.MAX_SOURCE_FILE_BYTES, path
    assert not sc.survives("test/gtest/gtest/gtest.h", 454_000), "vendored googletest under a test folder stays out"
    assert sc.survives("packages/workflows/src/dag-executor.ts", 546_894)


def test_the_cap_mirror_agrees_with_the_walkers_own_language_table():
    """The extension table of `chunk::language` and the document-and-data list of `walk::size_cap`, read from the Rust
    source, give the same cap as the Python mirror for every extension the table names."""
    chunk = (ROOT / "crates/corpus-core/src/chunk.rs").read_text(encoding="utf-8")
    table = chunk[chunk.index("fn by_extension") :]
    table = table[: table.index("\n}\n")]
    language_of: dict[str, str] = {}
    for arms, language in re.findall(r'((?:"[a-z0-9]+"\s*\|?\s*)+)=>\s*"([^"]+)"', table):
        for ext in re.findall(r'"([a-z0-9]+)"', arms):
            language_of[ext] = language
    assert len(language_of) > 50
    walk = (ROOT / "crates/corpus-core/src/walk.rs").read_text(encoding="utf-8")
    listed = walk[walk.index("fn size_cap") :]
    listed = listed[listed.index("matches!(") : listed.index("MAX_FILE_BYTES")]
    general = set(re.findall(r'"([^"]+)"', listed))
    assert {"Text", "YAML", "SVG"} <= general and not {"Markdown", "reStructuredText"} & general
    documents = walk[walk.index("fn is_long_document") :]
    documents = documents[documents.index("matches!(") : documents.index("&&")]
    assert set(re.findall(r'"([^"]+)"', documents)) == {"Markdown", "reStructuredText"}
    for ext, language in language_of.items():
        want = sc.MAX_FILE_BYTES if language in general else sc.MAX_SOURCE_FILE_BYTES
        assert sc.size_cap(f"a/file.{ext}") == want, f"{ext} ({language})"
    folders = re.search(r"const TEST_DIRS: \[&str; (\d+)\] = \[([^\]]*)\]", walk)
    assert folders, "TEST_DIRS"
    names = re.findall(r'"([^"]+)"', folders[2])
    assert len(names) == int(folders[1])
    assert frozenset(names) == sc.CAP_TEST_FOLDERS
    for name in ("MAX_FILE_BYTES", "MAX_SOURCE_FILE_BYTES"):
        found = re.search(rf"{name}: u64 = ([\d_]+)", walk)
        assert found, name
        assert getattr(sc, name) == int(found[1].replace("_", "")), name
    assert "MAX_DOC_FILE_BYTES: u64 = MAX_SOURCE_FILE_BYTES;" in walk, "the mirror has one cap for source and documents"


def test_a_good_candidate_is_accepted_with_its_measures():
    got = sc.assess(facts(), TODAY)
    assert got.accepted and got.reasons == ()
    assert got.measures["surviving_files"] == 1 + 4 + 6 + 4
    assert got.measures["predicted_chunks"] == round(sc.CHUNKS_PER_MB * (4000 + 1_000_000 + 12_000 + 12_000) / 1e6)
    assert got.measures["licence_class"] == "P"


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"archived": True}, "archived"),
        ({"fork": True}, "fork"),
        ({"private": True}, "private"),
        ({"mirror": True}, "mirror"),
        ({"spdx": None}, "licence"),
        ({"spdx": "NOASSERTION"}, "licence"),
        ({"spdx": "GPL-3.0"}, "licence"),
        ({"spdx": "MPL-2.0"}, "licence"),
        ({"pushed_at": "2025-01-01T00:00:00Z"}, "inactive"),
        ({"created_at": "2026-06-01T00:00:00Z"}, "young"),
        ({"stars": 10}, "stars"),
        ({"tree_truncated": True}, "truncated"),
        ({"files": files(tests=2)}, "tests"),
        ({"files": files(docs=0)}, "docs"),
        ({"files": files(*[(f"src/big{i}.py", 290_000) for i in range(70)])}, "size"),
        ({"files": [["README.md", 10], ["a.py", 10]]}, "size"),
    ],
)
def test_each_criterion_rejects_and_names_why(changes: dict[str, Any], reason: str):
    got = sc.assess(facts(**changes), TODAY)
    assert not got.accepted
    assert any(reason in r for r in got.reasons), got.reasons


def test_every_failing_criterion_is_listed_not_only_the_first():
    got = sc.assess(facts(archived=True, stars=3, spdx="GPL-3.0"), TODAY)
    assert len(got.reasons) == 3


def test_permissive_and_branding_licences_pass_and_the_class_comes_from_the_engines_own_rules():
    assert sc.assess(facts(spdx="Apache-2.0"), TODAY).measures["licence_class"] == "P"
    assert sc.assess(facts(spdx="BSD-3-Clause"), TODAY).measures["licence_class"] == "P"
    assert sc.assess(facts(spdx="Unlicense"), TODAY).measures["licence_class"] == "P"
    assert sc.assess(facts(spdx="curl"), TODAY).measures["licence_class"] == "U", "unknown to the engine: not accepted"


def accepted(repo: str, language: str, stars: int, chunks: int = 1000) -> Any:
    got = sc.assess(
        facts(repo, language=language, stars=stars, files=files(source_bytes=int(chunks / sc.CHUNKS_PER_MB * 1e6))),
        TODAY,
    )
    assert got.accepted, got.reasons
    return got


def test_selection_fills_each_language_up_to_its_quota_by_stars_and_stops_at_the_budget():
    pool = [accepted(f"o/py{i}", "Python", 9000 - i) for i in range(6)] + [
        accepted(f"o/go{i}", "Go", 8000 - i) for i in range(3)
    ]
    picked = sc.select(pool, per_language=2, max_repos=10, chunk_budget=10**9, areas={})
    assert [p.repo for p in picked] == ["o/py0", "o/py1", "o/go0", "o/go1"]
    small = sc.select(pool, per_language=5, max_repos=10, chunk_budget=2500, areas={})
    assert sum(p.measures["predicted_chunks"] for p in small) <= 2500
    assert len(sc.select(pool, per_language=5, max_repos=3, chunk_budget=10**9, areas={})) == 3


def test_selection_prefers_the_repo_that_covers_an_area_nothing_picked_covers_yet():
    pool = [accepted("o/a", "Python", 9000), accepted("o/b", "Python", 8000), accepted("o/c", "Python", 7000)]
    areas = {"o/a": ("web",), "o/b": ("web",), "o/c": ("parsing",)}
    picked = sc.select(pool, per_language=2, max_repos=2, chunk_budget=10**9, areas=areas, area_target=1)
    assert {p.repo for p in picked} == {"o/a", "o/c"}, "o/b adds nothing: web is covered by o/a"


def test_selection_is_deterministic_and_never_picks_a_rejected_repo():
    bad = sc.assess(facts("o/bad", archived=True), TODAY)
    pool = [bad, accepted("o/a", "Python", 9000)]
    assert [p.repo for p in sc.select(pool, per_language=3, max_repos=5, chunk_budget=10**9, areas={})] == ["o/a"]


def test_the_slice_config_it_writes_loads_through_the_intake_the_index_command_uses(tmp_path: Path):
    pool = [accepted("o/a", "Python", 9000), accepted("o/b", "Go", 8000)]
    path = tmp_path / "slice.toml"
    path.write_text(sc.render_slice(pool, {"o/a": ("web",), "o/b": ()}, TODAY), encoding="utf-8")
    config = load_slice_config(path)
    assert [spec.canonical_id for spec in config.repos] == ["github.com/o/a", "github.com/o/b"]
    assert [spec.licence for spec in config.repos] == ["MIT", "MIT"]
    assert [spec.default_branch for spec in config.repos] == ["main", "main"]


def test_the_candidate_pool_has_no_duplicates_and_every_repo_is_owner_slash_name():
    pool = [repo for repo, _ in sc.CANDIDATES]
    assert len(pool) == len(set(p.lower() for p in pool))
    assert all(p.count("/") == 1 and not p.startswith("/") for p in pool)


def test_a_proposal_from_facts_is_json_serialisable_names_what_it_rejected_and_prices_what_it_picked():
    import json

    found = {
        "o/a": facts("o/a", files=files(source_bytes=800_000)),
        "o/b": facts("o/b", archived=True),
        "o/c": {"repo": "o/c", "error": "HTTP 404"},
    }
    assessed, chosen, report = sc.propose(found, TODAY, {"o/a": ("web",)})
    assert [a.repo for a in assessed] == ["o/a", "o/b"], "an unreadable candidate is reported, not assessed"
    assert [a.repo for a in chosen] == ["o/a"]
    assert report["selected"] == ["o/a"]
    assert report["unreadable"] == {"o/c": "HTTP 404"}
    assert report["rejected"] == {"o/b": ["archived"]}
    assert report["cost"]["repos"] == 1 and report["cost"]["chunks"] > 0
    json.dumps(report)


def test_a_tree_the_gatherer_skipped_adds_no_tree_reason_of_its_own():
    got = sc.assess(facts(archived=True, tree_truncated=True, files=[], skipped_tree="failed a cheap criterion"), TODAY)
    assert got.reasons == ("archived",)
    real = sc.assess(facts(tree_truncated=True, files=[]), TODAY)
    assert [r for r in real.reasons if "truncated" in r], "a tree GitHub really truncated is still named"


def test_test_files_are_found_by_directory_in_any_case_and_by_the_name_conventions_of_each_language():
    listing = [
        ["README.md", 10],
        *[[f"src/Tests/Case{i}.php", 10] for i in range(2)],
        *[[f"src/Foo{i}Test.php", 10] for i in range(2)],
        ["src/foo_test.go", 10],
        ["spec/models/user_spec.rb", 10],
        ["src/main.go", 300_000 - 1],
    ]
    assert sc.assess(facts(files=listing), TODAY).measures["test_files"] == 6


def test_the_proposal_file_loads_as_a_slice_config_and_holds_only_permissive_or_branding_licences():
    from engineering_corpus.licence import classify_spdx

    config = load_slice_config(ROOT / "eval" / "starter_corpus.toml")
    assert 30 <= len(config.repos) <= 60
    assert {classify_spdx(spec.licence).licence_class.value for spec in config.repos} <= {"P", "B"}
    assert len({spec.canonical_id for spec in config.repos}) == len(config.repos)
