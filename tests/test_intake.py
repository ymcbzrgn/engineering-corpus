from pathlib import Path

import pytest

from engineering_corpus.intake import (
    IntakeError,
    RepoSpec,
    filter_repos,
    is_canonical_id,
    load_slice_config,
    parse_github_url,
    register_slice,
    validate_branch,
)
from engineering_corpus.licence import LicenceClass
from engineering_corpus.registry import list_repos, open_registry

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize(
    ("url", "owner", "name"),
    [
        ("https://github.com/sindresorhus/ky", "sindresorhus", "ky"),
        ("https://github.com/BurntSushi/walkdir.git", "BurntSushi", "walkdir"),
        ("https://github.com/pallets/itsdangerous/", "pallets", "itsdangerous"),
        ("https://github.com/a-b/c.d_e", "a-b", "c.d_e"),
    ],
)
def test_parse_github_url_accepts_canonical_forms(url: str, owner: str, name: str) -> None:
    assert parse_github_url(url) == (owner, name)


@pytest.mark.parametrize(
    "url",
    [
        "",
        "http://github.com/a/b",
        "https://gitlab.com/a/b",
        "https://github.com/a",
        "https://github.com/a/b/c",
        "https://github.com/a/..",
        "https://github.com/a/.",
        "https://github.com/-a/b",
        "https://github.com/a-/b",
        "https://github.com/a_b/c",
        "https://github.com/a/b?x=1",
        "https://github.com/a/b#readme",
        "https://user@github.com/a/b",
        "https://github.com:8443/a/b",
        "https://github.com/a/b c",
        "file:///etc/passwd",
    ],
)
def test_parse_github_url_rejects_everything_else(url: str) -> None:
    with pytest.raises(IntakeError):
        parse_github_url(url)


@pytest.mark.parametrize("branch", ["main", "master", "release/1.0", "v2.x", "feature_a-b"])
def test_validate_branch_accepts_plain_names(branch: str) -> None:
    assert validate_branch(branch) == branch


@pytest.mark.parametrize(
    "branch",
    [
        "",
        "-x",
        "--upload-pack=touch /tmp/pwned",
        "a..b",
        "a//b",
        "/a",
        "a/",
        "a.lock",
        "HEAD",
        "a b",
        "a~1",
        "feat@{0}",
        ".hidden",
        "a/.b",
        "a.",
        "x" * 256,
    ],
)
def test_validate_branch_rejects_unsafe_names(branch: str) -> None:
    with pytest.raises(IntakeError):
        validate_branch(branch)


def _spec(owner: str, *, private: bool = False) -> RepoSpec:
    return RepoSpec(
        url=f"https://github.com/{owner}/repo",
        owner=owner,
        name="repo",
        default_branch="main",
        licence="MIT",
        private=private,
    )


def test_filter_drops_private_repos_and_excluded_owners() -> None:
    accepted, rejected = filter_repos(
        [_spec("pallets"), _spec("Acme-Labs"), _spec("acme"), _spec("someone", private=True)],
        exclude_owners=("ACME",),
    )
    assert [spec.owner for spec in accepted] == ["pallets"]
    assert sorted((r.spec.owner, r.reason) for r in rejected) == [
        ("Acme-Labs", "excluded owner"),
        ("acme", "excluded owner"),
        ("someone", "private"),
    ]


def test_filter_rejects_an_empty_owner_prefix() -> None:
    with pytest.raises(IntakeError):
        filter_repos([_spec("pallets")], exclude_owners=(" ",))


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "slice.toml"
    path.write_text(text, encoding="utf-8")
    return path


def _entry(url: str, licence: str = "MIT", *, private: bool = False) -> str:
    text = f'[[repos]]\nurl = "{url}"\ndefault_branch = "main"\nlicence = "{licence}"\n'
    return text + ("private = true\n" if private else "") + "\n"


def test_load_slice_config_reads_repos_and_exclusions(tmp_path: Path) -> None:
    config = load_slice_config(
        _write(
            tmp_path,
            'exclude_owners = ["acme"]\n\n'
            + _entry("https://github.com/pallets/itsdangerous", "BSD-3-Clause")
            + _entry("https://github.com/acme/tool", private=True),
        )
    )
    assert config.exclude_owners == ("acme",)
    assert [(s.owner, s.name, s.private) for s in config.repos] == [
        ("pallets", "itsdangerous", False),
        ("acme", "tool", True),
    ]


@pytest.mark.parametrize(
    "text",
    [
        'repos = "nope"\n',
        '[[repos]]\nurl = "https://github.com/a/b"\ndefault_branch = "-x"\nlicence = "MIT"\n',
        '[[repos]]\nurl = "https://github.com/a/b"\ndefault_branch = "main"\nlicnece = "MIT"\n',
        '[[repos]]\nurl = "https://github.com/a/b"\nlicence = "MIT"\n',
        '[[repos]]\nurl = "https://github.com/a/b"\ndefault_branch = "main"\nlicence = "MIT"\nprivate = "no"\n',
        '[[repos]]\nurl = "https://github.com/a/b"\ndefault_branch = "main"\nlicence = "MIT"\n'
        '[[repos]]\nurl = "https://github.com/A/B.git"\ndefault_branch = "main"\nlicence = "MIT"\n',
        "unexpected = 1\n",
        'exclude_owners = ["ok", 3]\n',
        "[[repos\n",
    ],
)
def test_load_slice_config_rejects_invalid_files(tmp_path: Path, text: str) -> None:
    with pytest.raises(IntakeError):
        load_slice_config(_write(tmp_path, text))


def test_register_slice_stores_only_accepted_repos(tmp_path: Path) -> None:
    config = load_slice_config(
        _write(
            tmp_path,
            'exclude_owners = ["acme"]\n\n'
            + _entry("https://github.com/pallets/itsdangerous", "BSD-3-Clause")
            + _entry("https://github.com/acme-corp/tool")
            + _entry("https://github.com/someone/secret", private=True),
        )
    )
    with open_registry(tmp_path / "registry.sqlite") as conn:
        report = register_slice(conn, config, now="2026-10-29T00:00:00+00:00")
        stored = list_repos(conn)
    assert [r.canonical_id for r in report.accepted] == ["github.com/pallets/itsdangerous"]
    assert sorted((r.spec.owner, r.reason) for r in report.rejected) == [
        ("acme-corp", "excluded owner"),
        ("someone", "private"),
    ]
    assert [(r.canonical_id, r.licence_class, r.licence_source) for r in stored] == [
        ("github.com/pallets/itsdangerous", LicenceClass.P, "config"),
    ]


def test_a_repo_that_declares_no_licence_registers_with_the_source_unknown(tmp_path: Path) -> None:
    undeclared = '[[repos]]\nurl = "https://github.com/someone/bare"\ndefault_branch = "main"\n'
    config = load_slice_config(
        _write(tmp_path, _entry("https://github.com/pallets/click", "BSD-3-Clause") + undeclared)
    )
    with open_registry(tmp_path / "registry.sqlite") as conn:
        register_slice(conn, config)
        stored = list_repos(conn)
    assert [(r.canonical_id, r.licence_class, r.licence_spdx, r.licence_source) for r in stored] == [
        ("github.com/pallets/click", LicenceClass.P, "BSD-3-Clause", "config"),
        ("github.com/someone/bare", LicenceClass.U, None, "unknown"),
    ]


def test_the_committed_slice_config_is_valid() -> None:
    config = load_slice_config(REPO_ROOT / "slice.toml")
    accepted, rejected = filter_repos(config.repos, config.exclude_owners)
    assert rejected == []
    assert sorted((s.owner, s.name, s.default_branch) for s in accepted) == [
        ("BurntSushi", "walkdir", "master"),
        ("pallets", "itsdangerous", "main"),
        ("sindresorhus", "ky", "main"),
    ]


def test_load_slice_config_reads_an_optional_commit_pin(tmp_path: Path) -> None:
    sha = "3541888878c4d303a8bc2ad61815f4e048f55a5d"
    path = _write(
        tmp_path,
        f'[[repos]]\nurl = "https://github.com/sindresorhus/ky"\ndefault_branch = "main"\ncommit = "{sha}"\n',
    )
    (spec,) = load_slice_config(path).repos
    assert spec.commit == sha


@pytest.mark.parametrize(
    "path",
    [
        "",
        "/",
        "/assets",
        "assets/../..",
        "a\\\\b",
        "./assets",
        "assets//open",
        "assets/./open",
        "assets/*",
        "*.png",
        " assets",
    ],
)
def test_load_slice_config_rejects_an_override_outside_the_repo(tmp_path: Path, path: str) -> None:
    config = tmp_path / "s.toml"
    config.write_text(
        f'[[repos]]\nurl = "https://github.com/sindresorhus/ky"\ndefault_branch = "main"\n'
        f'[repos.licence_overrides]\n"{path}" = "MIT"\n',
        encoding="utf-8",
    )
    with pytest.raises(IntakeError, match="licence_overrides"):
        load_slice_config(config)


def test_load_slice_config_reads_licence_overrides(tmp_path: Path) -> None:
    config = tmp_path / "s.toml"
    config.write_text(
        '[[repos]]\nurl = "https://github.com/sindresorhus/ky"\ndefault_branch = "main"\n'
        '[repos.licence_overrides]\n"assets/" = "CC-BY-NC-4.0"\n',
        encoding="utf-8",
    )
    [spec] = load_slice_config(config).repos
    assert spec.licence_overrides == (("assets", "CC-BY-NC-4.0"),)


def test_load_slice_config_needs_a_licence_in_an_override(tmp_path: Path) -> None:
    config = tmp_path / "s.toml"
    config.write_text(
        '[[repos]]\nurl = "https://github.com/sindresorhus/ky"\ndefault_branch = "main"\n'
        '[repos.licence_overrides]\n"assets" = 1\n',
        encoding="utf-8",
    )
    with pytest.raises(IntakeError, match="needs a licence"):
        load_slice_config(config)


@pytest.mark.parametrize("value", ['"3541888"', '"3541888878C4D303A8BC2AD61815F4E048F55A5D"', '"HEAD"', "1"])
def test_load_slice_config_rejects_a_bad_commit_pin(tmp_path: Path, value: str) -> None:
    path = _write(
        tmp_path,
        f'[[repos]]\nurl = "https://github.com/sindresorhus/ky"\ndefault_branch = "main"\ncommit = {value}\n',
    )
    with pytest.raises(IntakeError, match="commit"):
        load_slice_config(path)


def test_the_committed_bakeoff_corpus_is_valid_and_pinned() -> None:
    config = load_slice_config(Path(__file__).resolve().parents[1] / "bakeoff" / "corpus.toml")
    assert len(config.repos) == 12
    assert all(spec.commit is not None for spec in config.repos)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("github.com/pallets/itsdangerous", True),
        ("github.com/burntsushi/walkdir", True),
        ("github.com/a", False),
        ("GitHub.com/pallets/itsdangerous", False),
        ("github.com/Pallets/itsdangerous", False),
        ("github.com/a/b/c", False),
        ("gitlab.com/a/b", False),
        ("github.com/a/..", False),
        ("github.com/-a/b", False),
    ],
)
def test_canonical_ids_are_recognised(value: str, expected: bool) -> None:
    assert is_canonical_id(value) is expected


@pytest.mark.parametrize("prefix", ["ACME-DİGİTAL", "acme corp", "acme/", "ünlü", "a" * 40])
def test_an_exclude_owner_that_no_github_name_can_start_with_is_refused(prefix: str) -> None:
    # The owner exclusion must not fail open: "İ".lower() is "i" plus a combining dot, which no GitHub owner name
    # ever starts with.
    with pytest.raises(IntakeError, match="exclude_owners"):
        filter_repos([], [prefix])


_REPO = '[[repos]]\nurl = "https://github.com/a/b"\ndefault_branch = "main"\n'


@pytest.mark.parametrize(
    ("text", "hint"),
    [
        (_REPO + 'license = "MIT"\n', "unknown keys ['license'] (did you mean 'licence' for 'license'?)"),
        (
            _REPO + 'licence = "MIT"\nlicence_override = []\n',
            "did you mean 'licence_overrides' for 'licence_override'?",
        ),
        ('exclude_owner = ["acme"]\n', "did you mean 'exclude_owners' for 'exclude_owner'?"),
        (
            '[[repos]]\nurl = "https://github.com/a/b"\ndefault-branch = "main"\nlicence = "MIT"\n',
            "did you mean 'default_branch' for 'default-branch'?",
        ),
        (
            _REPO + 'licence = "MIT"\nstars = 3\n',
            "(known keys: commit, default_branch, licence, licence_overrides, private, url)",
        ),
        ("unexpected = 1\n", "unknown keys ['unexpected'] (known keys: exclude_owners, repos)"),
    ],
)
def test_an_unknown_key_names_the_one_it_was_probably_meant_to_be(tmp_path: Path, text: str, hint: str) -> None:
    with pytest.raises(IntakeError) as error:
        load_slice_config(_write(tmp_path, text))
    assert hint in str(error.value)
