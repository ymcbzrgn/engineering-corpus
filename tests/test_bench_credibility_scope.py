import hashlib
import json
from pathlib import Path

import pytest

from engineering_corpus.bench import credibility as c


def payload(value):
    return (json.dumps({"generated": "2026-11-26", "value": value}, indent=2) + "\n").encode()


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    dest = tmp_path / c.SOURCE_DIR
    dest.mkdir(parents=True)
    docs = {"held-out-judges.json": payload(3), "held-out2-score.json": payload(41)}
    for name, data in docs.items():
        (dest / name).write_bytes(data)
    manifest = {
        "schema": 1,
        "sources": {
            name: {"origin": name, "date": "2026-11-26", "sha256": hashlib.sha256(data).hexdigest()}
            for name, data in docs.items()
        },
    }
    (dest / "manifest.json").write_text(json.dumps(manifest))
    specs = tuple(
        c.HeadlineSpec(
            ident,
            ident,
            "final",
            "caveat",
            metrics=(c.MetricSpec("count", f"{c.SOURCE_DIR}/{name}", "/value", "count"),),
        )
        for ident, name in [("held-out-judges", "held-out-judges.json"), ("held-out-2", "held-out2-score.json")]
    )
    dates = {f"{c.SOURCE_DIR}/{name}": "2026-11-26" for name in docs}
    kit = c.build(specs, tmp_path, dates)
    kit_bytes = (json.dumps(kit, indent=2, ensure_ascii=False) + "\n").encode()
    (tmp_path / c.KIT).write_bytes(kit_bytes)
    site = c.site_export(kit, hashlib.sha256(kit_bytes).hexdigest())
    (dest.parent / c.SITE_NAME).write_text(json.dumps(site))
    monkeypatch.setattr(c, "_launch_specs", lambda: (specs[0],))
    monkeypatch.setattr(
        c, "_held_out_judges_summary", lambda root: ({"generated": "2026-11-26", "value": 9}, "2026-11-26")
    )
    monkeypatch.setattr(c, "_held_out2_summary", lambda root: pytest.fail("Set 2 refresh invoked"))
    monkeypatch.setattr(c, "refresh_sources", lambda *args, **kwargs: pytest.fail("full source refresh invoked"))
    return tmp_path, kit, site, docs


def test_scoped_refresh_preserves_set2_exactly(fixture):
    root, old, old_site, docs = fixture
    assert c.main(["--root", str(root), "--refresh-held-out-judges-only"]) == 0
    kit = json.loads((root / c.KIT).read_text())
    site = json.loads((root / c.SOURCE_DIR).parent.joinpath(c.SITE_NAME).read_text())
    assert kit["headlines"][1] == old["headlines"][1]
    assert site["headlines"]["held-out-2"] == old_site["headlines"]["held-out-2"]
    assert site["numbers"]["held-out-2/count"] == old_site["numbers"]["held-out-2/count"]
    assert (root / c.SOURCE_DIR / "held-out2-score.json").read_bytes() == docs["held-out2-score.json"]
    manifest = json.loads((root / c.SOURCE_DIR / "manifest.json").read_text())
    assert manifest["sources"]["held-out2-score.json"] == {
        "origin": "held-out2-score.json",
        "date": "2026-11-26",
        "sha256": hashlib.sha256(docs["held-out2-score.json"]).hexdigest(),
    }
    assert kit["headlines"][0]["metrics"][0]["value"] == 9


def test_scope_rejects_corrupt_set2_before_any_write(fixture):
    root, _, _, _ = fixture
    target = root / c.SOURCE_DIR / "held-out2-score.json"
    target.write_bytes(b"changed")
    before = (root / c.KIT).read_bytes()
    assert c.main(["--root", str(root), "--refresh-held-out-judges-only"]) == 1
    assert (root / c.KIT).read_bytes() == before


def test_scope_rejects_stale_kit_even_when_site_and_manifest_are_consistent(fixture, monkeypatch):
    root, _, _, _ = fixture
    folder = root / c.SOURCE_DIR
    source = folder / "held-out2-score.json"
    changed = payload(99)
    source.write_bytes(changed)
    manifest_path = folder / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["sources"]["held-out2-score.json"]["sha256"] = hashlib.sha256(changed).hexdigest()
    manifest_path.write_text(json.dumps(manifest))
    before = {p: p.read_bytes() for p in (source, manifest_path, root / c.KIT, (root / c.KIT).with_name(c.SITE_NAME))}
    monkeypatch.setattr(c, "_held_out_judges_summary", lambda root: pytest.fail("summary must not run"))
    assert c.main(["--root", str(root), "--refresh-held-out-judges-only"]) == 1
    assert all(p.read_bytes() == data for p, data in before.items())


def test_unscoped_cli_retains_the_existing_publish_path(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(c, "default_sources", lambda root: ("normal",))
    monkeypatch.setattr(c, "publish", lambda root, specs, sources, **kwargs: seen.append(sources) or {"headlines": []})
    monkeypatch.setattr(c, "refresh_held_out_judges_only", lambda *args: pytest.fail("unexpected scoped refresh"))
    assert c.main(["--root", str(tmp_path)]) == 0
    assert seen == [("normal",)]


@pytest.mark.parametrize("failure", ["kit", "site"])
def test_output_failure_and_retry(fixture, monkeypatch, failure):
    root, _, _, _ = fixture
    folder = root / c.SOURCE_DIR
    kit = root / c.KIT
    markdown = kit.with_suffix(".md")
    markdown.write_text("old markdown")
    paths = {
        "judge source": folder / "held-out-judges.json",
        "manifest": folder / "manifest.json",
        "kit": kit,
        "markdown": markdown,
        "site": kit.with_name(c.SITE_NAME),
        "set2 source": folder / "held-out2-score.json",
    }
    before = {name: path.read_bytes() for name, path in paths.items()}
    original_replace = c.os.replace
    with monkeypatch.context() as patch:

        def replace(source, destination):
            if Path(destination) == paths[failure]:
                raise OSError("injected output failure")
            return original_replace(source, destination)

        patch.setattr(c.os, "replace", replace)
        assert c.main(["--root", str(root), "--refresh-held-out-judges-only"]) == 1
    changed = [name for name, path in paths.items() if path.read_bytes() != before[name]]
    assert changed == []
    retry = c.main(["--root", str(root), "--refresh-held-out-judges-only"])
    assert retry == 0
    assert paths["set2 source"].read_bytes() == before["set2 source"]
    print(f"{failure} failure: changed={changed}; retry_exit={retry}")


def test_rollback_failure_reports_the_original_backup(fixture, monkeypatch, capsys):
    root, _, _, _ = fixture
    kit = root / c.KIT
    site = kit.with_name(c.SITE_NAME)
    before = kit.read_bytes()
    original_replace = c.os.replace
    with monkeypatch.context() as patch:

        def replace(source, destination):
            if Path(destination) == site:
                raise OSError("injected site failure")
            if Path(destination) == kit and Path(source).name.startswith(".credibility-old-"):
                raise OSError("injected rollback failure")
            return original_replace(source, destination)

        patch.setattr(c.os, "replace", replace)
        assert c.main(["--root", str(root), "--refresh-held-out-judges-only"]) == 1
    error = capsys.readouterr().err
    assert "rollback incomplete" in error and str(kit) in error
    import re

    match = re.search(r"restore from (\S+) \(injected rollback failure\)", error)
    assert match, error
    backup = Path(match.group(1))
    assert backup.read_bytes() == before
    original_replace(backup, kit)
    assert c.main(["--root", str(root), "--refresh-held-out-judges-only"]) == 0
    print("rollback failure: exact original retained at reported backup path; restored and retried")
