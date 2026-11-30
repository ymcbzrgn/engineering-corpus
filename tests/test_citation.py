"""CITATION.cff: GitHub's "Cite this repository" button and Zenodo read it, so its facts are the package's own and
it names the owner and nobody else."""

import re
import tomllib
from pathlib import Path

import yaml

from engineering_corpus import __version__, pack

ROOT = Path(__file__).resolve().parent.parent
CITATION = yaml.safe_load((ROOT / "CITATION.cff").read_text(encoding="utf-8"))
# The top-level keys of Citation File Format 1.2.0 (https://citation-file-format.github.io/, schema 1.2.0).
CFF_KEYS = {
    "abstract",
    "authors",
    "cff-version",
    "commit",
    "contact",
    "date-released",
    "doi",
    "identifiers",
    "keywords",
    "license",
    "license-url",
    "message",
    "preferred-citation",
    "references",
    "repository",
    "repository-artifact",
    "repository-code",
    "title",
    "type",
    "url",
    "version",
}


def test_the_citation_uses_citation_file_format_1_2_0_and_only_its_keys() -> None:
    assert CITATION["cff-version"] == "1.2.0"
    assert set(CITATION) <= CFF_KEYS
    assert {"authors", "message", "title"} <= set(CITATION)
    assert CITATION["type"] == "software"


def test_the_owner_is_the_only_author_and_names_no_affiliation() -> None:
    # The name as the site's privacy page writes it ("Yamaç Bezirgan makes Engineering Corpus").
    assert CITATION["authors"] == [{"family-names": "Bezirgan", "given-names": "Yamaç"}]


def test_the_version_licence_and_links_are_the_packages() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    assert CITATION["title"] == "Engineering Corpus"
    assert CITATION["version"] == __version__
    assert CITATION["license"] == project["license"] == "MIT"
    assert CITATION["repository-code"] == pack.REPOSITORY
    assert CITATION["url"] == pack.HOMEPAGE
    assert CITATION["keywords"] == project["keywords"]


def test_the_release_date_is_the_one_the_changelog_gives_the_version() -> None:
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    heading = re.search(rf"^## \[{re.escape(__version__)}\] - (\d{{4}}-\d{{2}}-\d{{2}})$", changelog, re.MULTILINE)
    assert heading is not None, f"CHANGELOG.md has no dated heading for {__version__}"
    assert CITATION["date-released"] == heading.group(1)
