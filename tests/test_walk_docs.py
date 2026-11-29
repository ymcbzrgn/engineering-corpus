"""The README states the walk's limits as the walk has them: how many skip rules there are and which, the size caps and
the line ceilings. The numbers are read from `walk.rs` and `cli.SKIP_REASONS`, so a change there that the page does not
follow fails here."""

import re
from pathlib import Path

from engineering_corpus import cli

ROOT = Path(__file__).resolve().parents[1]
README = (ROOT / "README.md").read_text(encoding="utf-8")
WALK = (ROOT / "crates" / "corpus-core" / "src" / "walk.rs").read_text(encoding="utf-8")


def constant(name: str) -> str:
    """A `pub const NAME: type = 1_000;` of the walk, written with thousands separators as the page writes it."""
    found = re.search(rf"pub const {name}: \w+ = ([0-9_]+);", WALK)
    assert found, f"{name} is not a number constant of walk.rs"
    return f"{int(found.group(1).replace('_', '')):,}"


def test_the_readme_counts_the_skip_rules_and_names_each_of_them() -> None:
    assert f"Every skipped file names its rule, one of {len(cli.SKIP_REASONS)}." in README
    rules = re.search(r"^ *- The rules: (.*)$", README, re.MULTILINE)
    assert rules is not None
    assert sorted(re.findall(r"`([a-z_0-9]+)`", rules.group(1))) == sorted(cli.SKIP_REASONS)


def test_the_readme_states_the_size_caps_and_the_line_ceilings_of_the_walk() -> None:
    page = " ".join(README.split())
    source, general = constant("MAX_SOURCE_FILE_BYTES"), constant("MAX_FILE_BYTES")
    caps = f"Size caps: {source} bytes for source code, Markdown and reStructuredText outside test folders"
    assert f"{caps}, {general} for the rest." in page
    ceilings = (
        f"A file over {general} bytes that is not a long document and has more than "
        f"{constant('MAX_SOURCE_LINES')} lines is skipped as `too_large`; Markdown and reStructuredText files over "
        f"{general} bytes keep their own ceiling of {constant('MAX_DOC_LINES')} lines; a file under {general} bytes is "
        "never judged by its lines."
    )
    assert ceilings in page
