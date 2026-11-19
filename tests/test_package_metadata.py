"""The listing metadata: what PyPI, npm and the plugin manifests say about the package. A person or an agent searching
for it finds it by these words, so they are one vocabulary on every surface, and no label claims more than was run
(the Python classifiers) or is rejected by the index (a license classifier beside an SPDX `license`)."""

import json
import re
import tomllib
from pathlib import Path

from engineering_corpus import pack

ROOT = Path(__file__).resolve().parents[1]
PROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
NPM = json.loads((ROOT / "npm" / "package.json").read_text(encoding="utf-8"))
REPOSITORY = tomllib.loads((ROOT / "Cargo.toml").read_text(encoding="utf-8"))["workspace"]["package"]["repository"]
# The one sentence that says what the product does, as every surface words it after its own lead-in.
PRODUCT = "study how open-source projects solved your problem and cite every source"


def test_the_keywords_are_one_lower_case_vocabulary_on_pypi_npm_and_the_plugin() -> None:
    keywords = PROJECT["keywords"]
    assert len(keywords) == len(set(keywords)) and all(re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", k) for k in keywords)
    # npm and the plugin manifests pick from PyPI's list, so one search term never has two spellings.
    assert set(NPM["keywords"]) <= set(keywords)
    assert set(pack.KEYWORDS) <= set(keywords)
    assert {"mcp", "mcp-server", "claude-code", "codex"} <= set(pack.KEYWORDS)


def test_the_classifiers_say_beta_and_name_only_the_pythons_that_run() -> None:
    classifiers = PROJECT["classifiers"]
    assert len(classifiers) == len(set(classifiers))
    assert "Development Status :: 4 - Beta" in classifiers
    # What runs: the floor the wheel is built for (requires-python), and the interpreter the suite runs on.
    floor = PROJECT["requires-python"].removeprefix(">=")
    suite = ".".join((ROOT / ".python-version").read_text(encoding="utf-8").strip().split(".")[:2])
    named = {
        c.rsplit(" :: ", 1)[1] for c in classifiers if re.fullmatch(r"Programming Language :: Python :: 3\.\d+", c)
    }
    assert named == {floor, suite}
    # `license = "MIT"` is an SPDX expression (PEP 639): a License classifier beside it can make a build tool fail.
    assert not [c for c in classifiers if c.startswith("License ::")]


def test_the_project_urls_are_short_labels_that_point_at_this_repository_and_site() -> None:
    urls = PROJECT["urls"]
    assert all(len(label) <= 32 and url.startswith("https://") for label, url in urls.items())
    assert urls["Homepage"] == pack.HOMEPAGE == NPM["homepage"]
    assert urls["Source"] == REPOSITORY
    assert urls["Issues"] == f"{REPOSITORY}/issues" == NPM["bugs"]["url"]
    assert urls["Changelog"] == f"{REPOSITORY}/blob/main/CHANGELOG.md"
    assert urls["Security"] == f"{REPOSITORY}/security/policy"


def test_pypi_npm_and_the_plugin_say_the_same_thing_the_product_does() -> None:
    assert PRODUCT in PROJECT["description"].lower()
    assert PRODUCT in NPM["description"].lower()
    assert PRODUCT in pack.DESCRIPTION


def test_the_pypi_summary_names_the_kind_of_thing_it_is_where_people_search() -> None:
    # Search on PyPI and in package lists reads the summary: the category words are in it, and it fits the
    # index's limit (512 characters, pypi/warehouse forklift/metadata.py).
    summary = PROJECT["description"]
    assert "MCP server" in summary and "CLI" in summary and "MIT" in summary
    assert len(summary) <= 512
