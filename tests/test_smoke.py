import json
from importlib.metadata import version
from pathlib import Path

import pytest
from packaging.version import Version

import engineering_corpus
from engineering_corpus import _core, cli


def test_extension_version_matches_package_metadata() -> None:
    # Cargo spells a pre-release `0.1.0-dev.1`; the wheel's metadata has the same version as `0.1.0.dev1` (PEP 440).
    assert Version(_core.version()) == Version(version("engineering-corpus"))


def test_package_exposes_the_engine_version() -> None:
    assert engineering_corpus.__version__ == _core.version()


@pytest.mark.parametrize("search", ["search", "deep_search"])
def test_a_kind_the_engine_does_not_have_is_refused_naming_the_three_it_has(tmp_path: Path, search: str) -> None:
    # The kind is checked before anything loads, so this needs no model and no index.
    engine = _core.Engine(tmp_path)
    with pytest.raises(ValueError, match=r'kind must be decision, changelog or agent-instructions, not "plain"'):
        getattr(engine, search)("anything", 5, None, "plain")


def test_package_check_answers_on_an_empty_index(tmp_path: Path) -> None:
    engine = _core.Engine(tmp_path)
    check = engine.package("serde@1")
    assert (check.facts, check.not_parsed) == ([], [])
    with pytest.raises(ValueError, match="invalid package"):
        engine.package("go:x")
    with pytest.raises(ValueError, match="invalid repo id"):
        engine.package("serde", ["../x"])


def test_usage_answers_on_an_empty_index(tmp_path: Path) -> None:
    engine = _core.Engine(tmp_path)
    report = engine.usage("pypi:requests@2", "get")
    assert (report.call_sites, report.dependents, report.dependents_without_calls, report.dependents_unread) == (
        [],
        0,
        [],
        [],
    )
    with pytest.raises(ValueError, match="invalid package"):
        engine.usage("go:x", "get")
    with pytest.raises(ValueError, match="one name"):
        engine.usage("pypi:requests", "two words")


def test_hit_packages_are_empty_for_a_repo_not_cloned(tmp_path: Path) -> None:
    engine = _core.Engine(tmp_path)
    assert engine.hit_packages("github.com/pallets/itsdangerous", "a" * 40, "src/app.py") == []
    with pytest.raises(ValueError, match="invalid repo id"):
        engine.hit_packages("../x", "a" * 40, "src/app.py")


def test_read_and_grep_serve_nothing_the_index_did_not_record(tmp_path: Path) -> None:
    # Only files the index scanned for secrets are served, so an index that recorded none serves none.
    engine = _core.Engine(tmp_path)
    with pytest.raises(ValueError, match="index the repo again"):
        engine.grep("github.com/pallets/itsdangerous", "a" * 40, "x")
    with pytest.raises(ValueError, match="invalid repo id"):
        engine.read_file("../x", "a" * 40, "README.md")


def test_remove_repo_deletes_the_clone_and_is_quiet_when_there_is_nothing_to_remove(tmp_path: Path) -> None:
    engine = _core.Engine(tmp_path)
    # An index with no tables and no clone has nothing to forget.
    engine.remove_repo("github.com/pallets/itsdangerous")
    owner = tmp_path / "repos" / "github.com" / "pallets"
    (owner / "itsdangerous.git" / "objects").mkdir(parents=True)
    (owner / "itsdangerous.git.partial").mkdir()
    (owner / "click.git").mkdir()
    engine.remove_repo("github.com/pallets/itsdangerous")
    assert sorted(path.name for path in owner.iterdir()) == ["click.git"]
    for bad in ("../x", "github.com/Pallets/Click", ""):
        with pytest.raises(ValueError, match="invalid repo id"):
            engine.remove_repo(bad)
    assert (owner / "click.git").exists()


def test_removing_the_last_clone_of_an_owner_takes_the_empty_owner_folder_with_it(tmp_path: Path) -> None:
    engine = _core.Engine(tmp_path)
    host = tmp_path / "repos" / "github.com"
    (host / "pallets" / "click.git").mkdir(parents=True)
    (host / "pallets" / "itsdangerous.git").mkdir()
    (host / "burntsushi" / "walkdir.git").mkdir(parents=True)
    engine.remove_repo("github.com/pallets/itsdangerous")
    assert sorted(path.name for path in (host / "pallets").iterdir()) == ["click.git"]
    engine.remove_repo("github.com/pallets/click")
    # The owner's folder goes with its last clone; the host's and the other owners' stay.
    assert sorted(path.name for path in host.iterdir()) == ["burntsushi"]
    engine.remove_repo("github.com/pallets/click")
    assert (host / "burntsushi" / "walkdir.git").exists()


def _stamp(folder: Path, **fields: object) -> Path:
    """Writes the `format.json` a data folder carries, with the given fields over a readable stamp's."""
    stamp = {"format": _core.index_format(), "embedding": "an older model", "dim": 768, "engine": "0.0.0"} | fields
    path = folder / "format.json"
    path.write_text(json.dumps(stamp), encoding="utf-8")
    return path


def test_a_data_folder_gets_its_stamp_with_its_first_index_and_not_before(tmp_path: Path) -> None:
    _core.Engine(tmp_path)
    assert not (tmp_path / "format.json").exists()


def test_a_folder_stamped_by_another_embedding_is_refused_with_the_command_to_run(tmp_path: Path) -> None:
    stamp = _stamp(tmp_path)
    with pytest.raises(RuntimeError, match=r"older model.*--rebuild --data-dir") as refusal:
        _core.Engine(tmp_path)
    # The CLI recognises a refusal by this prefix (cli.INDEX_FORMAT_REFUSAL), so the engine must keep it.
    assert str(refusal.value).startswith(cli.INDEX_FORMAT_REFUSAL)
    assert stamp.exists()


def test_rebuild_drops_the_stamp_and_the_folder_is_readable_again(tmp_path: Path) -> None:
    stamp = _stamp(tmp_path)
    _core.Engine(tmp_path, rebuild=True)
    assert not stamp.exists()
    _core.Engine(tmp_path)


def test_a_folder_from_a_newer_engine_is_left_alone_and_the_user_is_told_to_update(tmp_path: Path) -> None:
    stamp = _stamp(tmp_path, format=_core.index_format() + 1, embedding="anything")
    with pytest.raises(RuntimeError, match="update engineering-corpus"):
        _core.Engine(tmp_path)
    assert stamp.exists()


def test_a_damaged_stamp_is_refused_not_ignored(tmp_path: Path) -> None:
    (tmp_path / "format.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(RuntimeError, match=r"index format: .*delete that file"):
        _core.Engine(tmp_path)


def test_the_model_cache_is_the_data_folders_unless_told_otherwise(tmp_path: Path) -> None:
    assert Path(_core.Engine(tmp_path).models_dir) == tmp_path / "models"
    shared = tmp_path / "elsewhere"
    assert Path(_core.Engine(tmp_path / "data", models_dir=shared).models_dir) == shared
