"""The MCP Registry entry: `server.json` names a server under the verified domain, and the PyPI README and
the image carry the proof of ownership the registry looks for. A package version the registry cannot find, or a name
under a domain we cannot prove, fails the publish after the tag, when it can no longer be undone, so these run first."""

import json
import re
import tomllib
from pathlib import Path

import pytest

import engineering_corpus
from engineering_corpus import cli, pack

ROOT = Path(__file__).resolve().parents[1]
NAME = "com.engineeringcorpus/engineering-corpus"
SCHEMA = "https://static.modelcontextprotocol.io/schemas/2025-12-11/server.schema.json"
SERVER = json.loads((ROOT / "server.json").read_text(encoding="utf-8")) if (ROOT / "server.json").is_file() else {}


def test_the_entry_exists_and_names_the_schema_it_was_written_against() -> None:
    assert SERVER, "server.json is missing"
    assert SERVER["$schema"] == SCHEMA


def test_the_name_is_under_the_verified_domain_and_fits_the_registry_rules() -> None:
    # The schema's own pattern and limits (name 3-200 characters, one slash, description 1-100).
    assert SERVER["name"] == NAME
    assert re.fullmatch(r"[a-zA-Z0-9.-]+/[a-zA-Z0-9._-]+", SERVER["name"]) and 3 <= len(SERVER["name"]) <= 200
    assert 1 <= len(SERVER["description"]) <= 100
    assert 1 <= len(SERVER["title"]) <= 100


def test_the_description_says_what_the_server_is_now() -> None:
    # The registry shows only this line, and it asks for capabilities: the first launch plan's "code search over your
    # GitHub stars" is not what the product is any more.
    description = SERVER["description"]
    assert "stars" not in description.lower()
    assert "cite" in description and "license" in description
    # A person scanning a list of MCP servers sees the kind of thing this is before anything else.
    assert "MCP" in description and description.startswith("Research agents")


def test_the_entry_carries_the_projects_logo_as_its_icon() -> None:
    # A registry version cannot be edited after it is published, so the icon is in the entry from the start. The
    # schema's Icon object takes src (an HTTPS URL, at most 255 characters), mimeType, sizes ("WxH") and theme.
    [icon] = SERVER["icons"]
    assert icon == {"src": f"{pack.HOMEPAGE}/logo.png", "mimeType": "image/png", "sizes": ["512x512"]}
    assert icon["src"].startswith("https://") and len(icon["src"]) <= 255


def test_the_entry_points_at_this_repository() -> None:
    cargo = tomllib.loads((ROOT / "Cargo.toml").read_text(encoding="utf-8"))
    assert SERVER["repository"] == {"url": cargo["workspace"]["package"]["repository"], "source": "github"}


def test_every_version_in_the_entry_is_the_one_this_engine_has() -> None:
    # A release bumps the engine version, so the entry cannot be forgotten: the registry rejects a version PyPI lacks.
    version = engineering_corpus.__version__
    assert SERVER["version"] == version
    for package in SERVER["packages"]:
        if package["registryType"] == "oci":
            assert package["identifier"].rsplit(":", 1)[1] == version
        else:
            assert package["version"] == version


def test_the_pypi_package_is_this_projects_own_and_runs_with_uvx() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    [pypi] = [package for package in SERVER["packages"] if package["registryType"] == "pypi"]
    assert pypi["identifier"] == project["name"]
    assert pypi["runtimeHint"] == "uvx"
    assert pypi["transport"] == {"type": "stdio"}


def test_the_image_package_is_on_ghcr_under_the_owners_account_and_runs_over_stdio() -> None:
    [image] = [package for package in SERVER["packages"] if package["registryType"] == "oci"]
    assert image["identifier"].startswith("ghcr.io/ymcbzrgn/engineering-corpus:")
    assert image["transport"] == {"type": "stdio"}
    # `docker run -i` keeps stdin open for the protocol; the image's own default is the HTTP server.
    assert {"type": "positional", "value": "-i"} in image["runtimeArguments"]


@pytest.mark.parametrize("registry_type", ["pypi", "oci"])
def test_the_arguments_are_a_real_subcommand_of_the_command(registry_type: str) -> None:
    [package] = [package for package in SERVER["packages"] if package["registryType"] == registry_type]
    arguments = [argument["value"] for argument in package["packageArguments"] if argument["type"] == "positional"]
    assert arguments[0] == "serve"
    assert cli._parser().parse_args(arguments).command == "serve"


def test_the_pypi_description_carries_the_ownership_marker() -> None:
    # The registry reads `mcp-name: <name>` in the README, which is the description PyPI shows.
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert project["readme"] == "README.md"
    assert f"<!-- mcp-name: {NAME} -->" in (ROOT / "README.md").read_text(encoding="utf-8")


def test_the_image_carries_the_ownership_label() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert f'LABEL io.modelcontextprotocol.server.name="{NAME}"' in dockerfile
