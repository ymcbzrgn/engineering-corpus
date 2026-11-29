"""What a public repo must hold, and must not (D-046): the community files exist, and no tracked file names a private
path, an internal host, a credential in a URL or a personal email address."""

import re
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
# Fixtures a scanner would flag if they stood whole in this file, so they are joined at run time: a scan of the history
# or of a diff then finds nothing here to explain.
_PASSWORD = "hunter" + "2"
_HOST = "mac-studio" + ".local"
THIS_FILE = Path(__file__).resolve()

# Home folders every machine has: examples and CI paths, not anyone's own.
_GENERIC_USERS = {
    "runner",
    "runneradmin",
    "user",
    "username",
    "you",
    "me",
    "name",
    "app",
    "vscode",
    "public",
    "default",
}
_HOME = re.compile(r"/(?:Users|home)/([A-Za-z0-9._-]+)|[A-Za-z]:\\Users\\([A-Za-z0-9._-]+)")
_TEMP = re.compile(r"/private/var/folders/|/var/folders/[a-z0-9]{2}/")
_PRIVATE_IP = re.compile(r"(?<![\w.])(?:10\.\d{1,3}|192\.168|172\.(?:1[6-9]|2\d|3[01]))\.\d{1,3}\.\d{1,3}(?![\w.])")
# Tailscale, mDNS and the private suffixes networks use; `.env.local` and `app.local.yml` are file names, not hosts.
_INTERNAL_HOST = re.compile(
    r"(?<![\w.-])[a-z0-9-]+(?:\.[a-z0-9-]+)*\.(?:ts\.net|internal|corp|lan|home\.arpa)\b"
    r"|(?<![\w.-])[a-z0-9-]+\.local\b(?!\.(?:ya?ml|json|toml|ini|cfg|conf|env|js|ts|py|md|txt|sh)\b)"
)
_URL_PASSWORD = re.compile(r"https?://[^/\s:@]+:([^/\s@]+)@([A-Za-z0-9.-]+)")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@([A-Za-z0-9.-]+\.[A-Za-z]{2,})")
# The one address the project publishes (D-112): vulnerability reports GitHub's private reporting cannot take, removal
# requests and the code of conduct.
SECURITY_CONTACT = "hello@engineeringcorpus.com"
# Hosts that never belong to a person: the names RFC 2606 reserves for documentation and tests, and GitHub's own forms.
_FICTIONAL_HOSTS = (
    "example.com",
    "example.org",
    "example.net",
    "example",
    "test",
    "invalid",
    "localhost",
    "users.noreply.github.com",
    "github.com",
)


def _fictional(host: str) -> bool:
    return host == "localhost" or any(host == name or host.endswith("." + name) for name in _FICTIONAL_HOSTS)


def findings(text: str, *, addresses: bool = True, emails: bool = True) -> list[str]:
    """Every private-looking thing in `text`, each as a short description. `addresses=False` leaves IP-shaped numbers
    out, for lockfiles, where a four-part version number can look like one. `emails=False` leaves email addresses out,
    for the third-party notices, whose license texts carry their authors' copyright lines as they are."""
    found: list[str] = []
    for match in _HOME.finditer(text):
        user = (match.group(1) or match.group(2)).lower()
        if user not in _GENERIC_USERS:
            found.append(f"home folder {match.group(0)}")
    found += [f"temporary folder {match.group(0)}" for match in _TEMP.finditer(text)]
    if addresses:
        found += [f"private address {match.group(0)}" for match in _PRIVATE_IP.finditer(text)]
    found += [f"internal host {match.group(0)}" for match in _INTERNAL_HOST.finditer(text)]
    found += [
        f"password in a URL at {match.group(2)}"
        for match in _URL_PASSWORD.finditer(text)
        if not _fictional(match.group(2))
    ]
    if emails:
        found += [
            f"email address {match.group(0)}"
            for match in _EMAIL.finditer(text)
            if not _fictional(match.group(1)) and match.group(0) != SECURITY_CONTACT
        ]
    return found


@pytest.mark.parametrize(
    "text",
    [
        "cd /Users/jane/Projects/app",
        "see /home/jane/.config/x",
        r"C:\Users\Jane\AppData",
        "/private/var/folders/w1/abc/T/x",
        "ssh 192.168.1.20",
        "curl http://10.0.3.7:8080/",
        "host 172.20.0.5",
        "ssh build-box.tailnet-1234.ts.net",
        "http://wiki.corp/x",
        "mac-studio.local",
        f"ssh {_HOST}.",
        f"http://{_HOST}:8080/x",
        "https://deploy:" + _PASSWORD + "@git.company.io/repo.git",
        "mail jane.doe@company.io",
    ],
)
def test_private_looking_text_is_found(text: str) -> None:
    assert findings(text), text


@pytest.mark.parametrize(
    "text",
    [
        "/home/runner/work/engineering-corpus",
        "/Users/you/Projects",
        "~/.local/share/engineering-corpus",
        "http://127.0.0.1:8765/mcp and http://localhost:8765",
        "https://github.com/ymcbzrgn/engineering-corpus",
        "git@github.com:owner/repo.git",
        "https://token:x@registry.example.com/simple",
        "fixture@example.com and t@example.invalid and a@b.test",
        "copy .env.local to .env",
        # A file name with `.local` before its extension is not a host (a third-party issue title quotes one).
        "the docs say `<id>-config.local.yml`, the code `local-config.yml`",
        "app.local.json and docker-compose.local.yml",
        "ports 8765 and 39725, versions 1.2.3 and 10.5",
        "https://pypi.org/p/engineering-corpus",
    ],
)
def test_ordinary_text_is_not_flagged(text: str) -> None:
    assert findings(text) == [], text


def test_only_the_published_security_contact_may_be_named() -> None:
    assert findings(f"write to {SECURITY_CONTACT}") == []
    assert findings("write to someone@gmail.com") == ["email address someone@gmail.com"]
    assert findings(f"write to x{SECURITY_CONTACT}") != []


def test_a_lockfile_may_hold_a_four_part_version() -> None:
    assert findings('name = "x"\nversion = "10.1.2.3"\n', addresses=False) == []
    assert findings("/Users/jane/x", addresses=False) != []


def test_the_third_party_notices_may_hold_the_authors_addresses_and_nothing_else_private() -> None:
    # The licenses of the crates we ship ask for their copyright lines as they are; those name the authors' addresses.
    notice = "Copyright (c) 2015 A. Author <author@some-company.io>"
    assert findings(notice) != []
    assert findings(notice, emails=False) == []
    for text in (
        "/Users/jane/x",
        "build-box.tailnet-1234.ts.net",
        "ssh 192.168.1.20",
        "https://deploy:" + _PASSWORD + "@git.company.io/r",
    ):
        assert findings(text, emails=False) != [], text


def test_only_the_notices_file_at_the_root_is_exempt_from_the_address_check() -> None:
    assert not _scans_emails(ROOT / "THIRD_PARTY_NOTICES.md")
    assert _scans_emails(ROOT / "README.md")
    assert _scans_emails(ROOT / "npm" / "THIRD_PARTY_NOTICES.md")


def _scans_emails(path: Path) -> bool:
    """Only the generated notices file at the repo root may hold addresses that are not ours (H26)."""
    return path != ROOT / "THIRD_PARTY_NOTICES.md"


def _files() -> list[Path]:
    git = shutil.which("git")
    if git is None or not (ROOT / ".git").exists():
        pytest.skip("not a git checkout")
    listed = subprocess.run(  # noqa: S603  (the arguments are literals)
        [git, "-C", str(ROOT), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        capture_output=True,
        check=True,
    ).stdout
    paths = [ROOT / name.decode("utf-8") for name in listed.split(b"\0") if name]
    return [path for path in paths if path.is_file() and path != THIS_FILE]


def test_no_tracked_file_names_a_private_path_host_or_person() -> None:
    problems = []
    for path in _files():
        data = path.read_bytes()
        if b"\0" in data[:8192]:
            continue
        text = data.decode("utf-8", errors="ignore")
        for found in findings(text, addresses=path.name not in {"uv.lock", "Cargo.lock"}, emails=_scans_emails(path)):
            problems.append(f"{path.relative_to(ROOT)}: {found}")
    assert problems == []


@pytest.mark.parametrize(
    "name",
    [
        "LICENSE",
        "README.md",
        "SECURITY.md",
        "CONTRIBUTING.md",
        "CODE_OF_CONDUCT.md",
        "CHANGELOG.md",
        ".github/PULL_REQUEST_TEMPLATE.md",
        ".github/ISSUE_TEMPLATE/config.yml",
        ".github/ISSUE_TEMPLATE/bug_report.yml",
        ".github/ISSUE_TEMPLATE/feature_request.yml",
        ".github/ISSUE_TEMPLATE/question_wrong.yml",
        ".github/ISSUE_TEMPLATE/question.yml",
    ],
)
def test_the_public_repo_has_its_community_files(name: str) -> None:
    assert (ROOT / name).is_file(), name


def test_issue_forms_cannot_be_skipped_and_security_reports_go_private() -> None:
    config = (ROOT / ".github" / "ISSUE_TEMPLATE" / "config.yml").read_text(encoding="utf-8")
    assert "blank_issues_enabled: false" in config
    assert "https://github.com/ymcbzrgn/engineering-corpus/security/advisories/new" in config
    security = (ROOT / "SECURITY.md").read_text(encoding="utf-8")
    assert "https://github.com/ymcbzrgn/engineering-corpus/security/advisories/new" in security
    assert SECURITY_CONTACT in security


def test_the_plain_question_form_sends_vulnerabilities_to_the_private_route_and_asks_for_little() -> None:
    import yaml

    form = yaml.safe_load((ROOT / ".github" / "ISSUE_TEMPLATE" / "question.yml").read_text(encoding="utf-8"))
    assert form["name"] == "A question" and form["labels"] == ["question"]
    fields = {item["id"]: item for item in form["body"] if "id" in item}
    assert list(fields) == ["question", "tried", "version"]
    assert fields["question"]["validations"]["required"] is True
    assert not any(item.get("validations", {}).get("required") for key, item in fields.items() if key != "question")
    intro = next(item for item in form["body"] if item["type"] == "markdown")["attributes"]["value"]
    assert "SECURITY.md" in intro, "a vulnerability is not a question: the form must point to the private route"


def test_the_failed_question_form_asks_for_what_a_report_of_a_wrong_answer_needs() -> None:
    import yaml

    from engineering_corpus import pack

    form = yaml.safe_load((ROOT / ".github" / "ISSUE_TEMPLATE" / "question_wrong.yml").read_text(encoding="utf-8"))
    assert form["name"] == "A question the agents got wrong" and form["labels"] == ["agent-wrong-answer"]
    fields = {item["id"]: item for item in form["body"] if "id" in item}
    assert list(fields) == ["question", "agent", "receipt", "wrong", "version"]
    required = {name: field["validations"]["required"] for name, field in fields.items()}
    # The receipt is optional: a report whose agent printed no receipt block says so in that field.
    assert required == {"question": True, "agent": True, "receipt": False, "wrong": True, "version": True}
    # The dropdown offers every agent the pack ships, then the tools alone, and nothing else.
    options = fields["agent"]["attributes"]["options"]
    assert sorted(options[:-1]) == sorted(agent.name for agent in pack.agents())
    assert options[-1] == "The tools alone, no agent"
    # A vulnerability goes to the private route, as in the bug form, and the README links to this form.
    assert "SECURITY.md" in form["body"][0]["attributes"]["value"]
    assert "issues/new?template=question_wrong.yml" in (ROOT / "README.md").read_text(encoding="utf-8")


# A release that changes the index format makes every existing index unreadable, so the changelog says so (D-095).
_SECTION = re.compile(r"^## \[([^\]]+)\]", re.MULTILINE)
_INDEX_FORMAT = re.compile(r"^Index format: (\d+)$", re.MULTILINE)
_RE_INDEX = re.compile(r"^Re-index required: yes\b.*`corpus index .*--rebuild.*`", re.MULTILINE)


def index_format_problems(changelog: str) -> list[str]:
    """What the release sections (newest first) get wrong about the index format: a missing `Index format: N` line, or
    a format that differs from the next older release's without a `Re-index required: yes` line naming the command."""
    starts = list(_SECTION.finditer(changelog))
    sections = [
        (match.group(1), changelog[match.end() : starts[i + 1].start() if i + 1 < len(starts) else len(changelog)])
        for i, match in enumerate(starts)
    ]
    formats = [_INDEX_FORMAT.search(body) for _name, body in sections]
    problems = []
    for i, ((name, body), found) in enumerate(zip(sections, formats, strict=True)):
        if found is None:
            problems.append(f"{name}: no `Index format: N` line")
            continue
        older = formats[i + 1] if i + 1 < len(formats) else None
        if older is not None and older.group(1) != found.group(1) and not _RE_INDEX.search(body):
            problems.append(
                f"{name}: format {older.group(1)} -> {found.group(1)} needs a `Re-index required: yes` line"
            )
    return problems


def test_a_release_section_states_its_index_format() -> None:
    assert index_format_problems("## [Unreleased]\n\nText.\n") == ["Unreleased: no `Index format: N` line"]
    assert index_format_problems("## [Unreleased]\n\nIndex format: 1\n") == []


def test_a_release_that_changes_the_index_format_says_to_re_index() -> None:
    older = "## [0.1.0] - 2026-12-02\n\nIndex format: 1\n"
    changed = "## [0.2.0] - 2027-01-10\n\nIndex format: 2\n\n"
    assert index_format_problems(changed + older) == ["0.2.0: format 1 -> 2 needs a `Re-index required: yes` line"]
    said = "Re-index required: yes: run `corpus index slice.toml --rebuild`.\n\n"
    assert index_format_problems(changed + said + older) == []
    assert index_format_problems("## [0.1.1] - 2026-12-09\n\nIndex format: 1\n\n" + older) == []


def test_the_changelog_follows_the_index_format_convention() -> None:
    assert index_format_problems((ROOT / "CHANGELOG.md").read_text(encoding="utf-8")) == []


def test_the_0_1_0_section_is_dated_the_day_the_release_goes_out() -> None:
    # The packages are published on the evening of 2026-11-25, and the draft GitHub Release is cut from this section.
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert re.search(r"^## \[0\.1\.0\] - 2026-11-25$", changelog, re.MULTILINE)


def test_the_changelog_has_no_bold_labels_or_dashes() -> None:
    # The writing rule for what a person reads: a plain sentence starts each entry, and no entry is dressed with a bold
    # label or joined with a dash (the draft GitHub Release is cut from this file).
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert "**" not in text
    assert not re.search(r"[\u2013\u2014]| -- ", text)


def test_the_changelog_names_the_index_format_this_engine_writes() -> None:
    from engineering_corpus._core import index_format

    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    newest = _INDEX_FORMAT.search(changelog)
    assert newest is not None and int(newest.group(1)) == index_format()


def test_the_image_binds_beyond_loopback_only_with_the_flag_and_every_example_publishes_on_localhost() -> None:
    # Inside a container the server must listen on 0.0.0.0 to be reachable through -p, and the engine refuses that
    # without the flag; so the flag is the image's, and the published port is the only guard (E6, H12).
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert '"--host", "0.0.0.0", "--allow-remote-bind"' in dockerfile
    for name in ("Dockerfile", "README.md"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert not re.search(r"\s-p\s+(?!127\.0\.0\.1:)\S", text), name


# The names of the sessions that wrote this repo's early files. They belong to the working notes, not to a history that
# goes public. `elif` alone is Python's keyword, so only the forms that are names count: `elif_docs`, `Elif`, `elif's`.
_STAFF = re.compile(r"\b(?i:hamdi|olcay|deniz|kerem)(?:_\w+|['\u2019]s)?\b|\b(?i:elif)_\w+|\bElif\b|\belif['\u2019]s\b")
# What a reader of the public pages must not meet: a brief id (E26, H31, O7, W9) or a decision id (D-094).
_INTERNAL_ID = re.compile(r"\b[EHOW]\d{1,2}[a-z]?\b|\bD-\d{3}\b")
PUBLIC_PAGES = (
    "README.md",
    "ARCHITECTURE.md",
    "LICENSING.md",
    "SECURITY.md",
    "CONTRIBUTING.md",
    "CODE_OF_CONDUCT.md",
    "plugin/README.md",
    "docs/example-brief.md",
    "docs/sources/ARCHITECTURE.md",
    "docs/sources/LICENSING.md",
    "CHANGELOG.md",
    "eval/benchmark/README.md",
)
_COMMENT = re.compile(r"<!--(.*?)-->", re.DOTALL)


@pytest.mark.parametrize(
    "text",
    [
        "hamdi_backend",
        "see hamdi's report",
        "olcay_eval",
        "Deniz",
        "deniz_web",
        "kerem_backend",
        "Kerem",
        "see kerem's note",
        "elif_docs",
        "Elif wrote",
        "elif's text",
    ],
)
def test_the_staff_pattern_finds_a_name(text: str) -> None:
    assert _STAFF.search(text), text


@pytest.mark.parametrize("text", ["elif x > 1:", "else|elif|try", "an elif branch", "a denizen of the web"])
def test_the_staff_pattern_leaves_the_keyword_and_other_words_alone(text: str) -> None:
    assert not _STAFF.search(text), text


def test_no_file_names_a_staff_session() -> None:
    problems = []
    for path in _files():
        data = path.read_bytes()
        if b"\0" in data[:8192]:
            continue
        for number, line in enumerate(data.decode("utf-8", errors="ignore").splitlines(), start=1):
            found = _STAFF.search(line)
            if found:
                problems.append(f"{path.relative_to(ROOT)}:{number}: {found.group(0)}")
    assert problems == []


@pytest.mark.parametrize("name", [name for name in PUBLIC_PAGES if (ROOT / name).is_file()])
def test_a_public_page_names_no_brief_or_decision_id(name: str) -> None:
    found = sorted(set(_INTERNAL_ID.findall((ROOT / name).read_text(encoding="utf-8"))))
    assert found == [], f"{name} names internal ids {found}"


_DECISION_ID = re.compile(r"\bD-\d{3}\b")


def test_the_plugin_and_the_tool_reference_name_no_decision_id() -> None:
    # What a client shows and a user opens: the generated plugin files and the tool schemas the docs are built from.
    generated = [path for path in sorted((ROOT / "plugin").rglob("*")) if path.is_file()] + [ROOT / "docs/tools.json"]
    problems = [
        f"{path.relative_to(ROOT)}: {found}"
        for path in generated
        for found in sorted(set(_DECISION_ID.findall(path.read_text(encoding="utf-8", errors="ignore"))))
    ]
    assert problems == []


def test_a_secret_scan_allowlist_that_names_a_path_and_a_pattern_needs_both() -> None:
    # Without `condition = "AND"`, gitleaks allows a finding that matches EITHER: every finding of the rule in that
    # path, or the pattern in any file. Checked on a scratch folder: a fake token on a non-key line under the path, and
    # a key-shaped line outside it, were both let through until the condition was set.
    config = tomllib.loads((ROOT / ".gitleaks.toml").read_text(encoding="utf-8"))
    both = [entry for entry in config["allowlists"] if entry.get("paths") and entry.get("regexes")]
    assert both, "no allowlist names a path and a pattern: this guard is looking at nothing"
    assert [entry["description"] for entry in both if entry.get("condition") != "AND"] == []


def test_the_readme_holds_no_html_comment_but_the_registry_marker() -> None:
    comments = [comment.strip() for comment in _COMMENT.findall((ROOT / "README.md").read_text(encoding="utf-8"))]
    assert [c for c in comments if not c.startswith("mcp-name: ")] == []
    assert len(comments) == 1, "the registry's ownership marker is missing or repeated"


# The folders where the project's working notes live, and the names of the files drafted there: no file of the
# repo may point a reader at them, since a reader of the public repo cannot open them.
_WORKING_NOTES = re.compile(
    r"(?<![\w./-])(?:company|handoff|drafts)/|\.\./(?:company|handoff|drafts)/|_generators\b|\.sources\.md\b|-v0\.1\.md\b"
)


@pytest.mark.parametrize(
    "text",
    [
        "see company/drafts/x.tsv",
        "handoff/a/001.md",
        "in drafts/E1.md",
        "_generators/build.py",
        "README-v0.1.md",
        "../company/x",
    ],
)
def test_the_working_notes_pattern_finds_a_pointer(text: str) -> None:
    assert _WORKING_NOTES.search(text), text


@pytest.mark.parametrize(
    "text", ["github.com/company/repo", "a handoff to the next shift", "docs/sources/ARCHITECTURE.md"]
)
def test_the_working_notes_pattern_leaves_ordinary_text_alone(text: str) -> None:
    assert not _WORKING_NOTES.search(text), text


def test_no_file_points_at_the_working_notes() -> None:
    problems = []
    for path in _files():
        data = path.read_bytes()
        if b"\0" in data[:8192]:
            continue
        for number, line in enumerate(data.decode("utf-8", errors="ignore").splitlines(), start=1):
            found = _WORKING_NOTES.search(line)
            if found:
                problems.append(f"{path.relative_to(ROOT)}:{number}: {found.group(0)}")
    assert problems == []


# References to the private plan: its file, its decision numbers (D-014), and the brief and idea codes in comments (H29,
# C20, E6). A reader of the public repo cannot open any of them, so a comment says what the code does instead.
_PLAN_REFERENCE = re.compile(r"PLAN\.md|\bD-\d{3}\b|docs/plans/|(?:bake-off|plan's) Phase \d")
_CODE_IN_COMMENT = re.compile(r"\b[HEO]\d{1,2}[a-z]?\b|\b[CKRW]\d{1,2}\b")
_COMMENT_LINE = re.compile(r"\s*(?:#|//|--)")
# Every lane is swept; only the test that is about the guard itself is exempt, because it names ids on purpose.
_EXEMPT = ("tests/test_public_repo.py",)
_CODE_SUFFIXES = (".rs", ".py", ".toml", ".yml", ".yaml", ".sh")


def _is_swept(rel: str) -> bool:
    """Code and configuration files, and the notes under `evals/`, except the guard's own test."""
    if rel.startswith(_EXEMPT):
        return False
    return (
        rel.endswith(_CODE_SUFFIXES)
        or rel in {"Dockerfile", ".gitignore"}
        or (rel.startswith("evals/") and rel.endswith(".md"))
    )


def _swept_files() -> list[Path]:
    return [path for path in _files() if _is_swept(path.relative_to(ROOT).as_posix())]


def _plan_reference(line: str) -> str | None:
    """The reference to the private plan on this line, if any: the plan's file or a decision number anywhere, a brief or
    idea code only on a comment line."""
    if found := _PLAN_REFERENCE.search(line):
        return found.group(0)
    if _COMMENT_LINE.match(line) and (found := _CODE_IN_COMMENT.search(line)):
        return found.group(0)
    return None


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("# Mask secrets before anything is embedded (D-016).", "D-016"),
        ("//! Fuses the lists into one ranking (C20), as measured.", "C20"),
        ("/// A stars slice config (PLAN.md section 3).", "PLAN.md"),
        ("# Hostile input (H19): every argument is bounded.", "H19"),
        ("//! Pairs repos by approach (`docs/plans/m2-compare.md`).", "docs/plans/"),
        ("/// so fewer loses it (bake-off Phase 5).", "bake-off Phase 5"),
        ("# The abstention line follows the index.", None),
        ("let hash = 0xE4;", None),
        ("name = 'H1'  # a heading level", None),
    ],
)
def test_the_plan_reference_pattern_finds_a_reference(line: str, expected: str | None) -> None:
    assert _plan_reference(line) == expected


def test_no_comment_or_docstring_cites_the_private_plan() -> None:
    problems = []
    for path in _swept_files():
        for number, line in enumerate(path.read_text(encoding="utf-8", errors="ignore").splitlines(), start=1):
            if reference := _plan_reference(line):
                problems.append(f"{path.relative_to(ROOT)}:{number}: {reference}")
    assert problems == []


def test_no_public_text_states_the_turkish_query_scores_that_have_no_public_source() -> None:
    # "0.756 against 0.380" came from private working notes. The advice to translate a query stays; the figures return
    # when the published benchmark measures them.
    for name in (*PUBLIC_PAGES, "python/engineering_corpus/pack/instructions.md"):
        path = ROOT / name
        if path.is_file():
            text = path.read_text(encoding="utf-8")
            assert "0.756" not in text and "0.380" not in text, name
