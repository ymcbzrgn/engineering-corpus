"""The second held-out set's draw (eval/heldout2_sample.py): the seed is not chosen, the draw is repeatable, it spreads
over the repositories, it skips what the first set used, and the tracked sample is the draw of the tracked frame."""

import hashlib
import importlib.util
import json
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def sampler():
    spec = importlib.util.spec_from_file_location("heldout2_sample", ROOT / "eval" / "heldout2_sample.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def frame(repos: int = 5, issues: int = 12, pages: int = 8) -> dict:
    return {
        "schema": 1,
        "repos": {
            f"o/r{r}": {
                "pin": "abc",
                "pin_date": "2026-01-01T00:00:00Z",
                "issues": [
                    {"number": n, "title": f"t{n}", "url": f"u{n}", "created": "2025-01-01T00:00:00Z"}
                    for n in range(issues)
                ],
                "pages": [{"path": f"docs/p{n}.md", "bytes": 3000, "url": f"u{n}"} for n in range(pages)],
            }
            for r in range(repos)
        },
    }


def test_the_seed_is_the_hash_of_the_frame_so_nobody_picks_it() -> None:
    assert sampler().seed_of(b"frame") == int(hashlib.sha256(b"frame").hexdigest()[:16], 16)
    assert sampler().seed_of(b"frame") != sampler().seed_of(b"frame ")


def test_the_same_frame_gives_the_same_draw_and_another_frame_another() -> None:
    mod = sampler()
    used = {"issue": set(), "docs-page": set()}
    one, two = frame(), frame(issues=13)
    assert mod.pick(one, used, 7) == mod.pick(one, used, 7)
    assert mod.pick(one, used, 7)["items"] != mod.pick(one, used, 8)["items"]
    assert mod.pick(one, used, 7)["items"] != mod.pick(two, used, 7)["items"]


def test_the_draw_has_the_quota_and_the_spares_per_kind_spread_over_the_repositories() -> None:
    mod = sampler()
    drawn = mod.pick(frame(), {"issue": set(), "docs-page": set()}, 1)["items"]
    for kind in mod.KINDS:
        items = [i for i in drawn if i["kind"] == kind]
        assert [i["position"] for i in items] == list(range(1, mod.QUOTA[kind] + mod.SPARES[kind] + 1))
        assert sum(not i["spare"] for i in items) == mod.QUOTA[kind]
        assert all(i["spare"] == (i["position"] > mod.QUOTA[kind]) for i in items)
        per_repo = {r: sum(i["repo"] == r for i in items) for r in {i["repo"] for i in items}}
        assert max(per_repo.values()) - min(per_repo.values()) <= 1, (kind, per_repo)
    assert len({mod.item_id(i["kind"], i) for i in drawn}) == len(drawn)


def test_an_item_the_first_set_used_is_never_drawn_and_a_frame_too_small_is_refused() -> None:
    mod = sampler()
    used = {"issue": {f"o/r{r}#{n}" for r in range(5) for n in range(6)}, "docs-page": {"o/r0:docs/p0.md"}}
    drawn = mod.pick(frame(), used, 3)["items"]
    assert not any(mod.item_id(i["kind"], i) in used[i["kind"]] for i in drawn)
    with pytest.raises(ValueError, match="needed"):
        mod.pick(frame(repos=2, issues=3, pages=2), {"issue": set(), "docs-page": set()}, 3)


def test_a_page_is_documentation_of_a_reasonable_size_and_not_a_translation_or_a_vendored_file() -> None:
    page = sampler().is_page
    assert page("docs/guide/loops.md", 5000) and page("README.md", 5000) and page("a/documentation/x.rst", 2000)
    assert not page("docs/locales/de/loops.md", 5000)  # a translation
    assert not page("README_pt.md", 5000) and not page("docs/CHANGELOG.md", 5000)
    assert not page("src/readme.md", 5000)  # not under a docs folder
    assert not page("docs/tiny.md", 100) and not page("docs/huge.md", 900_000)
    assert not page("docs/node_modules/x/a.md", 5000) and not page("docs/a.py", 5000)


def test_the_tracked_sample_is_the_draw_of_the_tracked_frame_and_names_the_frame_it_came_from() -> None:
    frame_path, sample_path = ROOT / "eval" / "heldout2" / "frame.json", ROOT / "eval" / "heldout2" / "sample.json"
    if not (frame_path.is_file() and sample_path.is_file()):
        pytest.skip("the frame and the sample are not drawn yet")
    mod = sampler()
    tracked = json.loads(sample_path.read_text(encoding="utf-8"))
    assert tracked["frame_sha256"] == hashlib.sha256(frame_path.read_bytes()).hexdigest()
    assert tracked == mod.draw(frame_path.read_bytes())
    assert sum(not i["spare"] for i in tracked["items"]) == sum(mod.QUOTA.values()) == 40
