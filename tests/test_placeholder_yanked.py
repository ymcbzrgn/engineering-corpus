"""The release-day check that PyPI's 0.0.1 placeholder is yanked (`.github/scripts/check-placeholder-yanked.py`).

PyPI holds `engineering-corpus` 0.0.1, a `py3-none-any` wheel and an sdist whose command prints "version 0.1 is not
out yet". A machine with no wheel of 0.1.0 (an Intel Mac, Alpine, Windows on Arm) resolves that placeholder unless
it is yanked, and then the README's no-wheels message never appears (reproduced with uv 0.13.6 and pip 26.1.1). The
owner yanks it on release day; the script reads PyPI's JSON for the version and fails while any of its files is live.
The fixtures in `tests/data/pypi-*.json` have the shape of `https://pypi.org/pypi/engineering-corpus/<version>/json`
(read 2026-11-18), trimmed to the fields the check reads."""

import http.client
import importlib.util
import io
import json
import ssl
import urllib.error
import urllib.request
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "tests" / "data"
SCRIPT = ROOT / ".github" / "scripts" / "check-placeholder-yanked.py"


def _script() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_placeholder_yanked", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str]:
    code = _script().main(list(args))
    return code, capsys.readouterr().out


def test_a_placeholder_that_is_still_live_fails_and_names_both_of_its_files(capsys: pytest.CaptureFixture[str]) -> None:
    code, out = _run(capsys, "--placeholder-json", str(DATA / "pypi-0.0.1-live.json"))
    assert code == 1
    assert "FAIL" in out
    assert "engineering_corpus-0.0.1-py3-none-any.whl" in out and "engineering_corpus-0.0.1.tar.gz" in out


def test_a_placeholder_with_every_file_yanked_passes(capsys: pytest.CaptureFixture[str]) -> None:
    code, out = _run(capsys, "--placeholder-json", str(DATA / "pypi-0.0.1-yanked.json"))
    assert code == 0
    assert "PASS" in out and "FAIL" not in out


def test_one_file_left_live_fails_and_names_only_that_file(capsys: pytest.CaptureFixture[str]) -> None:
    # The wheel is yanked and the sdist is not: pip falls back to building the sdist, so the placeholder still installs.
    code, out = _run(capsys, "--placeholder-json", str(DATA / "pypi-0.0.1-half-yanked.json"))
    assert code == 1
    assert "engineering_corpus-0.0.1.tar.gz" in out and "engineering_corpus-0.0.1-py3-none-any.whl" not in out


def test_an_answer_with_no_files_proves_nothing_and_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    answer = json.loads((DATA / "pypi-0.0.1-yanked.json").read_text(encoding="utf-8"))
    answer["urls"] = []
    empty = tmp_path / "empty.json"
    empty.write_text(json.dumps(answer), encoding="utf-8")
    code, out = _run(capsys, "--placeholder-json", str(empty))
    assert code == 1 and "lists no files" in out


def test_an_answer_for_another_version_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    code, out = _run(capsys, "--placeholder-json", str(DATA / "pypi-0.1.0-yanked.json"))
    assert code == 1 and "0.1.0" in out and "0.0.1" in out


def test_the_release_must_not_be_yanked_by_mistake(capsys: pytest.CaptureFixture[str]) -> None:
    both = ("--placeholder-json", str(DATA / "pypi-0.0.1-yanked.json"), "--release", "0.1.0")
    code, out = _run(capsys, *both, "--release-json", str(DATA / "pypi-0.1.0-live.json"))
    assert code == 0 and out.count("PASS") == 2
    code, out = _run(capsys, *both, "--release-json", str(DATA / "pypi-0.1.0-yanked.json"))
    assert code == 1 and "FAIL" in out and "macosx_11_0_arm64" in out


def test_a_file_that_is_not_json_is_not_a_pass(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    broken = tmp_path / "broken.json"
    broken.write_text("<html>502</html>", encoding="utf-8")
    code, out = _run(capsys, "--placeholder-json", str(broken))
    assert code == 2 and "PASS" not in out


@pytest.mark.parametrize("bad", ["../0.0.1", "0.0.1/json", "0.0.1 ", "", "latest"])
def test_a_version_that_is_not_a_plain_version_is_refused_before_any_request(
    bad: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    asked: list[str] = []

    def urlopen(url: str, timeout: int) -> _Response:
        # Exit status 2 is also what an unreachable PyPI gives, so only the count of requests tells the refusal apart.
        asked.append(url)
        raise urllib.error.URLError("no network")

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    code, _ = _run(capsys, "--placeholder", bad)
    assert code == 2
    assert asked == []


class _Response(io.BytesIO):
    """What `urllib.request.urlopen` returns, enough of it: a context manager with `read`."""


def test_without_a_file_it_asks_pypi_for_the_version_over_https_and_reads_the_answer(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    asked: list[tuple[str, int]] = []

    def urlopen(url: str, timeout: int) -> _Response:
        asked.append((url, timeout))
        return _Response((DATA / "pypi-0.0.1-yanked.json").read_bytes())

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    code, out = _run(capsys)
    assert code == 0 and "PASS" in out
    assert asked == [("https://pypi.org/pypi/engineering-corpus/0.0.1/json", 20)]


class _Dropped(_Response):
    """An answer whose body is cut off while it is read."""

    def __init__(self, error: Exception) -> None:
        super().__init__()
        self._error = error

    def read(self, size: int | None = -1) -> bytes:
        raise self._error


@pytest.mark.parametrize("where", ["request", "body"])
@pytest.mark.parametrize(
    "error",
    [http.client.RemoteDisconnected("closed"), ConnectionResetError("reset"), http.client.IncompleteRead(b"{", 100)],
    ids=["RemoteDisconnected", "ConnectionResetError", "IncompleteRead"],
)
def test_a_dropped_connection_is_not_run_and_never_a_traceback_or_a_failed_check(
    where: str, error: Exception, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    # urllib wraps only what the connection raises while it opens; these pass through it, and the script's contract
    # gives status 1 to "a check failed" and 2 to "could not be read".
    def urlopen(url: str, timeout: int) -> _Response:
        if where == "request":
            raise error
        return _Dropped(error)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    code, out = _run(capsys)
    assert code == 2
    assert "NOT RUN" in out and "PASS" not in out and "FAIL" not in out


def test_a_python_without_ca_certificates_says_how_to_run_it_and_does_not_pass(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def urlopen(url: str, timeout: int) -> _Response:
        raise urllib.error.URLError(ssl.SSLCertVerificationError("CERTIFICATE_VERIFY_FAILED"))

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    code, out = _run(capsys)
    assert code == 2 and "PASS" not in out
    assert "uv run --no-project python -I .github/scripts/check-placeholder-yanked.py" in out
