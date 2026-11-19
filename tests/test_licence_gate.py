"""No strong copyleft in the MIT package, and weak copyleft only by name. CI checks the Rust crates with
cargo-deny (`deny.toml`) and the Python packages the wheel depends on with pip-licenses (`[tool.pip-licenses]` in
`pyproject.toml`). These tests keep the two allowlists permissive and the CI steps pinned, so the gate cannot be
loosened or switched off by accident."""

import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DENY = tomllib.loads((ROOT / "deny.toml").read_text(encoding="utf-8"))
PIP_LICENSES = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["pip-licenses"]
CI = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
# Names of licences that ask for the source of the code that uses them (or of its changes) back. An allowlist must not
# hold any of them, except the two MPL-2.0 crates `deny.toml` names (a file-level copyleft: the crates' files stay MPL
# and their source is on crates.io).
COPYLEFT = re.compile(
    r"GPL|MPL|EPL|EUPL|CDDL|CPL|OSL|SSPL|CC-BY-SA|Sleepycat|Mozilla|Eclipse|Common Public", re.IGNORECASE
)
MPL_CRATES = {"option-ext", "uluru"}


def _licence_ids(allowed: str | list[str]) -> list[str]:
    names = allowed.split(";") if isinstance(allowed, str) else allowed
    return [name.strip() for name in names if name.strip()]


def test_the_rust_allowlist_holds_no_copyleft_licence() -> None:
    allowed = DENY["licenses"]["allow"]
    assert len(allowed) >= 8, "the allowlist is gone or nearly empty"
    assert [name for name in allowed if COPYLEFT.search(name)] == []


def test_the_only_copyleft_exceptions_are_the_two_named_mpl_crates() -> None:
    exceptions = DENY["licenses"]["exceptions"]
    assert {entry["crate"] for entry in exceptions} == MPL_CRATES
    assert all(entry["allow"] == ["MPL-2.0"] for entry in exceptions)


def test_the_gate_covers_every_target_the_wheels_are_built_for_and_skips_dev_only_crates() -> None:
    graph = DENY.get("graph", {})
    assert "targets" not in graph, "a target list would hide the crates of the platforms left out"
    assert graph.get("exclude-dev") is True


def test_the_python_allowlist_holds_no_copyleft_licence() -> None:
    allowed = _licence_ids(PIP_LICENSES["allow-only"])
    assert len(allowed) >= 8, "the allowlist is gone or nearly empty"
    assert [name for name in allowed if COPYLEFT.search(name)] == []
    assert "UNKNOWN" not in allowed, "a package with no licence metadata must fail the check"


def test_ci_checks_the_licences_with_pinned_tools() -> None:
    assert "\n  licences:\n" in CI, "CI has no licence job"
    job = CI[CI.index("\n  licences:\n") :]
    assert re.search(r"VERSION: \d+\.\d+\.\d+\n\s+SHA256: [0-9a-f]{64}\n", job), "cargo-deny is not pinned by checksum"
    assert "cargo-deny --locked check licenses" in job
    assert re.search(r"uvx pip-licenses==\d+\.\d+\.\d+ ", job), "pip-licenses is not pinned to a version"
    assert "uv export --no-dev --no-emit-project --locked" in job, "the check must read the wheel's runtime closure"
    assert "uv venv --python 3." in job, "the closure depends on the interpreter, so the check pins one"
    assert "--ignore-packages" not in job, "a package may not be skipped in the step"
    assert "--allow-only" not in job, "the allowlist lives in pyproject.toml, not in the step"
