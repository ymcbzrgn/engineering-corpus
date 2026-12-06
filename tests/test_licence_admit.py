"""`github-current-same-blob`: a reviewed (repo, pin) whose pin licence GitHub cannot name, but whose licence file is
byte-identical to the one GitHub names today (Tolunay's 5 Dec rule, conditions 2 to 5 re-checked at decision time)."""

from __future__ import annotations

import hashlib
import json
from base64 import b64encode
from pathlib import Path

import pytest

from engineering_corpus import cli, github
from engineering_corpus.hosted_decisions import HostedDecisions, create_hosted_decisions, load_licence_admit
from engineering_corpus.intake import IntakeError

PIN = "a" * 40
HEAD = "b" * 40
CANONICAL = "github.com/example/one"
MIT_TEXT = "MIT License\n\nPermission is hereby granted, free of charge ...\n"
ADMIT = {(CANONICAL, PIN): {"repo": "example/one", "pin": PIN, "repo_spdx": "MIT", "class_detected": "P"}}


class FakeGitHub:
    """Answers the REST calls of `fetch_hosted_evidence`; every field can be bent per test."""

    def __init__(self, **over: object) -> None:
        self.o: dict[str, object] = {
            "repo_spdx": "MIT",
            "pin_spdx": "NOASSERTION",
            "now_spdx": "MIT",
            "path_pin": "LICENSE",
            "path_now": "LICENSE",
            "sha_pin": "1" * 40,
            "sha_now": "1" * 40,
            "text": MIT_TEXT,
            "pin_root": {"LICENSE": "1" * 40, "README.md": "2" * 40, "NOTICE": "3" * 40},
            "head_root": {"LICENSE": "1" * 40, "README.md": "9" * 40, "NOTICE": "4" * 40, "src": "5" * 40},
            "contents_status": 200,
        }
        self.o.update(over)
        self.urls: list[str] = []

    def _doc(self, which: str) -> dict[str, object]:
        spdx = self.o["pin_spdx"] if which == "pin" else self.o["now_spdx"]
        return {
            "path": self.o[f"path_{which}"],
            "sha": self.o[f"sha_{which}"],
            "content": b64encode(str(self.o["text"]).encode()).decode(),
            "encoding": "base64",
            "license": {"spdx_id": spdx},
        }

    @staticmethod
    def _listing(root: dict[str, str]) -> list[dict[str, str]]:
        return [{"name": n, "sha": s, "type": "dir" if n in ("src", "LICENSES") else "file"} for n, s in root.items()]

    def __call__(self, url: str, headers: dict[str, str]) -> tuple[int, dict[str, str], bytes]:
        self.urls.append(url)
        if url.endswith("/repos/example/one"):
            body = {
                "full_name": "example/one",
                "private": False,
                "visibility": "public",
                "owner": {"login": "example", "type": "User"},
                "license": {"spdx_id": self.o["repo_spdx"]},
            }
            return 200, {}, json.dumps(body).encode()
        if "/commits/" in url:
            return 200, {}, (HEAD if "heads" in url else PIN).encode()
        if url.endswith(f"/license?ref={PIN}"):
            return 200, {}, json.dumps(self._doc("pin")).encode()
        if url.endswith("/license"):
            return 200, {}, json.dumps(self._doc("now")).encode()
        if url.endswith(f"/contents?ref={PIN}") or url.endswith("/contents"):
            root = self.o["pin_root" if "ref=" in url else "head_root"]
            assert isinstance(root, dict)
            status = int(self.o["contents_status"])  # type: ignore[call-overload]
            return status, {}, json.dumps(self._listing(root)).encode()
        return 404, {}, b""


def _slice(tmp_path: Path) -> tuple[Path, Path, Path]:
    config = tmp_path / "slice.toml"
    config.write_text(
        '[[repos]]\nurl = "https://github.com/example/one"\ndefault_branch = "main"\n'
        f'commit = "{PIN}"\nlicence = "MIT"\n',
        encoding="utf-8",
    )
    protected = tmp_path / "protected.txt"
    protected.write_text("blocked-example", encoding="utf-8")
    return config, protected, tmp_path / "decisions.json"


def _decide(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fake: FakeGitHub, admit=ADMIT, detected: str | None = "MIT"
):
    monkeypatch.setattr(github, "_fetch", fake)
    monkeypatch.setattr(github, "detect_licence_file", lambda text: detected)
    config, protected, out = _slice(tmp_path)
    create_hosted_decisions(config, protected, out, "tok", licence_admit=admit)
    return json.loads(out.read_text())["repos"][0], config, out


def test_same_blob_pin_is_accepted_with_evidence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    record, _, _ = _decide(tmp_path, monkeypatch, FakeGitHub())
    assert record["licence_source"] == "github-current-same-blob"
    assert record["licence_spdx"] == "MIT"  # GitHub's current name, never the detector's (condition 5)
    assert record["licence_class"] == "P"
    ev = record["licence_evidence"]
    assert (ev["repo"], ev["pin"], ev["head"]) == (CANONICAL, PIN, HEAD)
    assert (ev["path_pin"], ev["path_now"], ev["sha_pin"], ev["sha_now"]) == ("LICENSE", "LICENSE", "1" * 40, "1" * 40)
    assert (ev["pin_spdx"], ev["repo_spdx"], ev["detected"], ev["detected_class"]) == ("NOASSERTION", "MIT", "MIT", "P")
    assert ev["root_files_pin"] == ["LICENSE", "NOTICE"] == ev["root_files_head"]
    assert ev["checked_at"]


def _sub(tmp_path: Path, name: str) -> Path:
    path = tmp_path / name
    path.mkdir()
    return path


def test_without_admit_the_pin_stays_on_hold(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for number, admit in enumerate((None, {}, {(CANONICAL, "c" * 40): ADMIT[(CANONICAL, PIN)]})):
        with pytest.raises(IntakeError, match="cannot confirm"):
            _decide(_sub(tmp_path, f"case{number}"), monkeypatch, FakeGitHub(), admit=admit)


def test_known_pin_licence_takes_the_ordinary_github_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeGitHub(pin_spdx="MIT")
    record, _, _ = _decide(tmp_path, monkeypatch, fake)
    assert record["licence_source"] == "github"
    assert "licence_evidence" not in record
    assert not any("/contents" in u for u in fake.urls)


@pytest.mark.parametrize(
    "over",
    [
        {"sha_now": "9" * 40},  # blob changed since the pin
        {"path_now": "COPYING"},  # file moved
        {"now_spdx": "Apache-2.0"},  # GitHub's name changed under us (repo-level answer stays MIT)
        # a new licence-like name appeared
        {"pin_root": {"LICENSE": "1" * 40}, "head_root": {"LICENSE": "1" * 40, "COPYING": "6" * 40}},
        {"head_root": {"LICENSE": "8" * 40, "NOTICE": "3" * 40}},  # LICENSE blob differs in the root listing
        {"contents_status": 403},  # cannot list: not proven
        {"repo_spdx": "Apache-2.0", "now_spdx": "Apache-2.0"},  # reviewed as MIT, GitHub now says another name
    ],
)
def test_any_changed_condition_puts_the_pin_back_on_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, over: dict[str, object]
) -> None:
    with pytest.raises(IntakeError, match="cannot confirm"):
        _decide(tmp_path, monkeypatch, FakeGitHub(**over))


def test_notice_content_may_change_but_not_its_name(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    record, _, _ = _decide(tmp_path, monkeypatch, FakeGitHub())  # NOTICE blob 3.. vs 4.. in the default fixture
    assert record["licence_source"] == "github-current-same-blob"


def test_a_licence_named_directory_is_not_a_blob_to_compare(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeGitHub(
        pin_root={"LICENSE": "1" * 40, "LICENSES": "7" * 40}, head_root={"LICENSE": "1" * 40, "LICENSES": "8" * 40}
    )
    record, _, _ = _decide(tmp_path, monkeypatch, fake)  # REUSE-style LICENSES/ changed (nextcloud/server)
    assert record["licence_evidence"]["root_files_pin"] == ["LICENSE"]


def test_detector_must_agree_with_the_class_github_names(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for number, detected in enumerate((None, "GPL-3.0")):  # no match is class U, GPL is class C, GitHub names MIT (P)
        with pytest.raises(IntakeError, match="cannot confirm"):
            _decide(_sub(tmp_path, f"case{number}"), monkeypatch, FakeGitHub(), detected=detected)


def test_reviewed_class_must_match_too(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    admit = {(CANONICAL, PIN): {**ADMIT[(CANONICAL, PIN)], "class_detected": "C"}}
    with pytest.raises(IntakeError, match="cannot confirm"):
        _decide(tmp_path, monkeypatch, FakeGitHub(), admit=admit)


def _consume(config: Path, out: Path):
    body = out.read_bytes()
    return HostedDecisions(
        out, hashlib.sha256(body).hexdigest(), hashlib.sha256(config.read_bytes()).hexdigest()
    ).verified_slice(config)


def test_merge_side_accepts_the_decision(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, config, out = _decide(tmp_path, monkeypatch, FakeGitHub())
    pinned, location_only = _consume(config, out)
    assert pinned.repos[0].commit == PIN and location_only == {}


def _tamper(out: Path, mutate) -> None:
    doc = json.loads(out.read_text())
    mutate(doc["repos"][0])
    out.write_text(json.dumps(doc, indent=2) + "\n")


@pytest.mark.parametrize(
    "mutate",
    [
        lambda r: r["licence_evidence"].update(sha_now="9" * 40),
        lambda r: r["licence_evidence"].update(path_now="COPYING"),
        lambda r: r["licence_evidence"].update(pin_spdx="MIT"),
        lambda r: r["licence_evidence"].update(repo_spdx="Apache-2.0"),
        lambda r: r["licence_evidence"].update(pin="c" * 40),
        lambda r: r["licence_evidence"].update(root_files_head=["LICENSE", "COPYING", "NOTICE"]),
        lambda r: r["licence_evidence"].update(detected_class="C"),
        lambda r: r["licence_evidence"].pop("head"),
        lambda r: r.pop("licence_evidence"),
        lambda r: r.update(licence_source="github"),  # evidence only belongs to the new source
    ],
)
def test_merge_side_rejects_bad_or_misplaced_evidence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mutate) -> None:
    _, config, out = _decide(tmp_path, monkeypatch, FakeGitHub())
    _tamper(out, mutate)
    with pytest.raises(IntakeError):
        _consume(config, out)


def test_other_sources_keep_their_exact_schema(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _, config, out = _decide(tmp_path, monkeypatch, FakeGitHub(pin_spdx="MIT"))
    _tamper(out, lambda r: r.update(licence_evidence={"x": 1}))
    with pytest.raises(IntakeError):
        _consume(config, out)


def test_cli_flag_and_loader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(github, "_fetch", FakeGitHub())
    monkeypatch.setattr(github, "detect_licence_file", lambda text: "MIT")
    monkeypatch.setattr(cli, "_github_token", lambda: "tok")
    config, protected, out = _slice(tmp_path)
    admit = tmp_path / "admit.json"
    admit.write_text(json.dumps({"reviewed": "2026-12-05", "admit": [ADMIT[(CANONICAL, PIN)]], "hold": {}}))
    assert load_licence_admit(admit) == ADMIT
    args = ["hosted-decisions", str(config), "--protected-owners-file", str(protected), "--out", str(out)]
    assert cli.main(args) == 2  # no flag: the pin is still on hold
    capsys.readouterr()
    assert cli.main([*args, "--licence-admit", str(admit)]) == 0
    assert json.loads(out.read_text())["repos"][0]["licence_source"] == "github-current-same-blob"


@pytest.mark.parametrize(
    "document",
    [
        {"admit": [{"repo": "example/one", "pin": "short", "repo_spdx": "MIT", "class_detected": "P"}]},
        {"admit": [{"repo": "example/one", "pin": PIN, "repo_spdx": "NOASSERTION", "class_detected": "P"}]},
        {"admit": [{"repo": "example/one", "pin": PIN, "repo_spdx": "MIT", "class_detected": "Z"}]},
        {"admit": [{"repo": "bad", "pin": PIN, "repo_spdx": "MIT", "class_detected": "P"}]},
        {"admit": [ADMIT[(CANONICAL, PIN)], ADMIT[(CANONICAL, PIN)]]},
        {"nope": []},
    ],
)
def test_loader_rejects_malformed_review_files(tmp_path: Path, document: dict[str, object]) -> None:
    path = tmp_path / "admit.json"
    path.write_text(json.dumps(document))
    with pytest.raises(IntakeError):
        load_licence_admit(path)
