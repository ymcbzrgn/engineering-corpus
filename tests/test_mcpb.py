"""The Claude Desktop bundle: `packaging/mcpb/` holds what a `.mcpb` is made of, and `build.py` zips it.

The bundle is the `uv` kind: it carries no dependencies, only `pyproject.toml` pinning `engineering-corpus==<version>`,
and the host installs that with uv. (A `python` bundle must carry every wheel inside the archive, and ours are native
wheels for four platforms.) Whether Claude Desktop runs the `uv` kind today only a person with Claude Desktop can show;
these tests hold everything else: the manifest against the spec's own schema, the versions against the engine's, the
tools against the tools reference, the data folder against the engine's default, and the archive's shape.

`tests/data/mcpb-manifest-v0.4.schema.json` is `schemas/mcpb-manifest-v0.4.schema.json` of
github.com/modelcontextprotocol/mcpb at commit 1dbbffc9727637a9bb4b7a796bdd45781ef9c22c (2025-12-04), unchanged; the
project's licence (MIT, moving to Apache-2.0), and it is read by tests only, never shipped."""

import hashlib
import json
import re
import shutil
import subprocess
import sys
import tomllib
import zipfile
from pathlib import Path

import jsonschema
import pytest

import engineering_corpus
from engineering_corpus import cli

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "packaging" / "mcpb"
BUILD = SOURCE / "build.py"
MANIFEST = (
    json.loads((SOURCE / "manifest.json").read_text(encoding="utf-8")) if (SOURCE / "manifest.json").is_file() else {}
)
PYPROJECT = SOURCE / "pyproject.toml"
SCHEMA = json.loads((ROOT / "tests" / "data" / "mcpb-manifest-v0.4.schema.json").read_text(encoding="utf-8"))
NAME = f"engineering-corpus-{engineering_corpus.__version__}.mcpb"


def _python(script: Path, *args: str) -> subprocess.CompletedProcess[str]:
    # The script and its arguments are this repo's file and paths this test made.
    return subprocess.run([sys.executable, str(script), *args], capture_output=True, text=True, check=False)  # noqa: S603


def test_the_manifest_is_valid_against_the_specs_own_schema() -> None:
    assert MANIFEST, "packaging/mcpb/manifest.json is missing"
    jsonschema.Draft7Validator(SCHEMA).validate(MANIFEST)


def test_the_server_is_the_uv_kind_started_by_uv_in_the_bundles_own_folder() -> None:
    server = MANIFEST["server"]
    assert MANIFEST["manifest_version"] == "0.4"  # the first version with the uv kind
    assert server["type"] == "uv"
    assert (SOURCE / server["entry_point"]).is_file()
    # MANIFEST.md calls `mcp_config` optional for uv, the schema requires it, so it is there (the spec's example too).
    config = server["mcp_config"]
    assert config["command"] == "uv"
    assert config["args"][:4] == ["run", "--directory", "${__dirname}", server["entry_point"]]


def test_the_data_folder_is_asked_for_and_defaults_to_the_engines_own(monkeypatch: pytest.MonkeyPatch) -> None:
    option = MANIFEST["user_config"]["data_dir"]
    assert option["type"] == "directory" and option["required"] is True
    # The engine's default, written with the host's `${HOME}`: a blank value would reach `--data-dir` as "".
    monkeypatch.delenv("ENGINEERING_CORPUS_DATA", raising=False)
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    assert Path(option["default"].replace("${HOME}", str(Path.home()))) == cli.default_data_dir()
    assert MANIFEST["server"]["mcp_config"]["args"][4:] == ["--data-dir", "${user_config.data_dir}"]


def test_every_variable_the_manifest_uses_is_one_the_host_knows() -> None:
    host = {"__dirname", "HOME", "DESKTOP", "DOCUMENTS", "DOWNLOADS", "pathSeparator", "/"}
    used = set(re.findall(r"\$\{([^}]+)\}", json.dumps(MANIFEST)))
    declared = {f"user_config.{key}" for key in MANIFEST["user_config"]}
    assert used <= host | declared, used - host - declared
    assert declared <= used, "a declared option nothing reads"


def test_the_manifest_the_pyproject_and_the_engine_share_one_version_and_the_pin_is_exact() -> None:
    project = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]
    version = engineering_corpus.__version__
    assert MANIFEST["version"] == project["version"] == version
    assert project["dependencies"] == [f"engineering-corpus=={version}"]


def test_the_python_the_bundle_asks_for_is_the_engines() -> None:
    engine = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["requires-python"]
    bundle = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))["project"]["requires-python"]
    assert bundle == engine == MANIFEST["compatibility"]["runtimes"]["python"]
    assert MANIFEST["compatibility"]["platforms"] == ["darwin", "win32", "linux"]


def test_the_tools_are_the_main_servers_in_its_order_with_its_titles() -> None:
    # docs/tools.json is held equal to the live servers by tests/test_tools_schema.py: the manifest follows the server.
    reference = json.loads((ROOT / "docs" / "tools.json").read_text(encoding="utf-8"))["tools"]
    expected = [{"name": tool["name"], "description": tool["title"]} for tool in reference if tool["server"] == "mcp"]
    assert MANIFEST["tools"] == expected
    assert MANIFEST["tools_generated"] is False


def test_the_manifest_names_the_project_the_way_the_repo_does() -> None:
    cargo = tomllib.loads((ROOT / "Cargo.toml").read_text(encoding="utf-8"))["workspace"]["package"]
    assert MANIFEST["name"] == "engineering-corpus" and MANIFEST["license"] == cargo["license"] == "MIT"
    assert MANIFEST["repository"] == {"type": "git", "url": cargo["repository"]}
    assert MANIFEST["author"]["name"] == "ymcbzrgn"  # LICENSE's copyright holder
    assert MANIFEST["support"] == f"{cargo['repository']}/issues"


def test_the_entry_point_hands_its_arguments_to_the_serve_command() -> None:
    entry = SOURCE / MANIFEST["server"]["entry_point"]
    # `--help` is `serve`'s own: the arguments after it reached the serve parser, in this interpreter's environment.
    ran = _python(entry, "--help")
    assert ran.returncode == 0, ran.stderr
    assert "corpus serve" in ran.stdout and "--data-dir" in ran.stdout and "--http" in ran.stdout


def test_the_bundle_carries_no_environment_and_no_dependencies_of_its_own() -> None:
    # The spec forbids `server/lib` and `server/venv` in a uv bundle; a stray one would also grow it past 100 KB.
    names = {
        path.relative_to(SOURCE).as_posix()
        for path in SOURCE.rglob("*")
        if path.is_file() and "__pycache__" not in path.parts
    }
    assert names == {"manifest.json", "pyproject.toml", "build.py", "server/main.py", "LICENSE"}


def test_the_bundle_s_license_is_the_projects_own_and_a_bundle_without_it_is_not_built(tmp_path: Path) -> None:
    assert (SOURCE / "LICENSE").read_bytes() == (ROOT / "LICENSE").read_bytes()
    copy = _copy_sources(tmp_path)
    (copy / "LICENSE").unlink()
    built = _build(tmp_path / "out", "--source", str(copy))
    assert built.returncode == 2 and "LICENSE" in built.stderr


def _build(out: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    return _python(BUILD, "--out", str(out), *extra)


def test_the_archive_is_a_zip_of_the_four_files_with_the_manifest_at_its_root(tmp_path: Path) -> None:
    built = _build(tmp_path)
    assert built.returncode == 0, built.stderr
    archive = tmp_path / NAME
    with zipfile.ZipFile(archive) as bundle:
        assert bundle.testzip() is None
        assert sorted(bundle.namelist()) == ["LICENSE", "manifest.json", "pyproject.toml", "server/main.py"]
        assert bundle.read("LICENSE") == (ROOT / "LICENSE").read_bytes()
        assert json.loads(bundle.read("manifest.json")) == MANIFEST
        assert bundle.read("server/main.py") == (SOURCE / "server" / "main.py").read_bytes()
    # `sha256sum`'s own format, so a registry entry or a person can check the download with it.
    assert built.stdout == f"{hashlib.sha256(archive.read_bytes()).hexdigest()}  {NAME}\n"


def test_the_same_sources_always_give_the_same_bytes(tmp_path: Path) -> None:
    first, second = tmp_path / "a", tmp_path / "b"
    assert _build(first).returncode == 0 and _build(second).returncode == 0
    assert (first / NAME).read_bytes() == (second / NAME).read_bytes()


def test_no_entry_has_an_absolute_path_a_dot_dot_a_time_of_its_own_or_a_compressed_body(tmp_path: Path) -> None:
    assert _build(tmp_path).returncode == 0
    with zipfile.ZipFile(tmp_path / NAME) as bundle:
        for entry in bundle.infolist():
            assert not entry.filename.startswith("/") and ".." not in entry.filename.split("/")
            assert entry.date_time == (1980, 1, 1, 0, 0, 0)
            assert entry.compress_type == zipfile.ZIP_STORED  # no zlib in the bytes: they cannot differ by build
            assert (entry.external_attr >> 16) & 0o777 == 0o644


def _copy_sources(tmp_path: Path) -> Path:
    copy = tmp_path / "source"
    shutil.copytree(SOURCE, copy, ignore=shutil.ignore_patterns("__pycache__"))
    return copy


def test_a_manifest_and_pyproject_that_disagree_are_not_built(tmp_path: Path) -> None:
    copy = _copy_sources(tmp_path)
    pyproject = copy / "pyproject.toml"
    pyproject.write_text(
        pyproject.read_text(encoding="utf-8").replace("engineering-corpus==", "engineering-corpus==9."),
        encoding="utf-8",
    )
    built = _build(tmp_path / "out", "--source", str(copy))
    assert built.returncode == 2
    assert built.stdout == "" and "pin" in built.stderr
    assert not (tmp_path / "out").exists() or not list((tmp_path / "out").iterdir())


def test_a_source_without_its_entry_point_is_not_built(tmp_path: Path) -> None:
    copy = _copy_sources(tmp_path)
    (copy / "server" / "main.py").unlink()
    built = _build(tmp_path / "out", "--source", str(copy))
    assert built.returncode == 2
    assert built.stdout == "" and "main.py" in built.stderr


@pytest.mark.parametrize("type_", ["python", "node", "binary"])
def test_only_the_uv_kind_is_built(tmp_path: Path, type_: str) -> None:
    # A python or binary bundle would have to carry the native wheels; this builder makes the one that does not.
    copy = _copy_sources(tmp_path)
    manifest = json.loads((copy / "manifest.json").read_text(encoding="utf-8"))
    manifest["server"]["type"] = type_
    (copy / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    built = _build(tmp_path / "out", "--source", str(copy))
    assert built.returncode == 2 and "uv" in built.stderr
