"""Produce and consume fresh, slice-bound GitHub decisions for hosted merges."""

import hashlib
import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from engineering_corpus.github import SAME_BLOB_SOURCE, fetch_hosted_evidence, fetch_organization_memberships
from engineering_corpus.intake import (
    MAX_LICENCE_BYTES,
    IntakeError,
    SliceConfig,
    filter_repos,
    is_canonical_id,
    owner_prefixes,
    parse_slice_config,
)
from engineering_corpus.licence import Licence, LicenceClass, classify_spdx

_SHA256 = re.compile(r"[0-9a-f]{64}")
_COMMIT = re.compile(r"[0-9a-f]{40}")
_SPDX_ID = re.compile(r"[A-Za-z0-9.+-]+")
_RECORD_KEYS = {
    "canonical_id",
    "visibility",
    "owner_type",
    "licence_spdx",
    "licence_class",
    "licence_source",
    "verified_at",
    "commit",
}
_MAX_AGE = timedelta(hours=48)
_EVIDENCE_KEYS = {
    "repo",
    "pin",
    "head",
    "path_pin",
    "sha_pin",
    "path_now",
    "sha_now",
    "pin_spdx",
    "repo_spdx",
    "detected",
    "detected_class",
    "root_files_pin",
    "root_files_head",
    "checked_at",
}
_CLASSES = {"P", "B", "W", "C", "R", "U", "L"}


def load_licence_admit(path: Path) -> dict[tuple[str, str], dict[str, Any]]:
    """Read a licence review file into {(canonical id, pin): review record}.

    No pin outside it can use the same-blob path.
    """
    try:
        document = json.loads(_read_file(path, "licence review file"), object_pairs_hook=_unique_object)
    except (ValueError, RecursionError):
        raise IntakeError("invalid licence review file") from None
    entries = document.get("admit") if isinstance(document, dict) else None
    if not isinstance(entries, list):
        raise IntakeError("licence review file needs an admit list")
    admitted: dict[tuple[str, str], dict[str, Any]] = {}
    for number, entry in enumerate(entries, 1):
        prefix = f"licence review entry {number}"
        if not isinstance(entry, dict):
            raise IntakeError(f"{prefix}: invalid record")
        repo, pin = entry.get("repo"), entry.get("pin")
        spdx, klass = entry.get("repo_spdx"), entry.get("class_detected")
        canonical = f"github.com/{repo.lower()}" if isinstance(repo, str) else None
        if (
            canonical is None
            or not is_canonical_id(canonical)
            or not isinstance(pin, str)
            or not _COMMIT.fullmatch(pin)
            or not isinstance(spdx, str)
            or not _SPDX_ID.fullmatch(spdx)
            or spdx == "NOASSERTION"
            or klass not in _CLASSES
        ):
            raise IntakeError(f"{prefix}: needs repo, a 40-hex pin, a known SPDX name and a licence class")
        if (canonical, pin) in admitted:
            raise IntakeError(f"{prefix}: duplicate repository and pin")
        admitted[(canonical, pin)] = entry
    return admitted


def _check_evidence(evidence: object, canonical: str, commit: str, spdx: str | None, klass: str) -> None:
    """The same-blob proof must be self-consistent and bound to this repo, pin and decision."""
    fail = IntakeError("licence evidence is missing or inconsistent")
    if not isinstance(evidence, dict) or evidence.keys() != _EVIDENCE_KEYS:
        raise fail
    strings = (
        *("repo", "pin", "head", "path_pin", "sha_pin", "path_now", "sha_now"),
        *("pin_spdx", "repo_spdx", "checked_at"),
    )
    if not all(isinstance(evidence[key], str) for key in strings):
        raise fail
    if (
        evidence["repo"] != canonical
        or evidence["pin"] != commit
        or not _COMMIT.fullmatch(evidence["head"])
        or evidence["path_pin"] != evidence["path_now"]
        or evidence["sha_pin"] != evidence["sha_now"]
        or evidence["pin_spdx"] != "NOASSERTION"
        or evidence["repo_spdx"] != spdx
        or evidence["detected_class"] != klass
        or not (evidence["detected"] is None or isinstance(evidence["detected"], str))
    ):
        raise fail
    names_pin, names_head = evidence["root_files_pin"], evidence["root_files_head"]
    if not (
        isinstance(names_pin, list)
        and all(isinstance(name, str) for name in names_pin)
        and names_pin == names_head
    ):
        raise fail
    try:
        checked = datetime.fromisoformat(evidence["checked_at"])
    except ValueError:
        raise fail from None
    if checked.utcoffset() != timedelta(0):
        raise fail


def _read_file(path: Path, description: str) -> bytes:
    try:
        return path.read_bytes()
    except OSError:
        raise IntakeError(f"cannot read {description}") from None


def _parse_slice(body: bytes, path: Path) -> SliceConfig:
    try:
        return parse_slice_config(body.decode("utf-8"), path)
    except (ValueError, RecursionError):
        raise IntakeError("invalid hosted slice") from None


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate JSON field")
        result[key] = value
    return result


def _approved_licence(spdx: object, source: object, declared: str | None) -> Licence | None:
    if spdx is not None and (not isinstance(spdx, str) or len(spdx.encode()) > MAX_LICENCE_BYTES):
        return None
    if source in ("github", SAME_BLOB_SOURCE):
        if not isinstance(spdx, str) or not _SPDX_ID.fullmatch(spdx) or spdx == "NOASSERTION":
            return None
    elif source == "github-no-licence":
        if spdx is not None:
            return None
    elif source != "licence-file":
        return None
    observed = classify_spdx(spdx)
    configured = classify_spdx(declared)
    if (
        observed.licence_class != LicenceClass.U
        and configured.licence_class != LicenceClass.U
        and observed != configured
    ):
        return None
    return observed


@dataclass(frozen=True, slots=True)
class HostedDecisions:
    path: Path
    sha256: str | None
    slice_sha256: str | None
    allow_public_organizations: bool = False

    def verified_slice(self, path: Path) -> tuple[SliceConfig, dict[str, str]]:
        if not (
            self.sha256
            and self.slice_sha256
            and _SHA256.fullmatch(self.sha256)
            and _SHA256.fullmatch(self.slice_sha256)
        ):
            raise IntakeError("hosted decisions requires both expected SHA256 values as lowercase hex")
        body = _read_file(self.path, "hosted decision file")
        if hashlib.sha256(body).hexdigest() != self.sha256:
            raise IntakeError("hosted decision SHA256 mismatch")
        slice_body = _read_file(path, "hosted slice")
        if hashlib.sha256(slice_body).hexdigest() != self.slice_sha256:
            raise IntakeError("hosted slice SHA256 mismatch")
        config = _parse_slice(slice_body, path)
        accepted, rejected = filter_repos(config.repos, config.exclude_owners)
        if rejected or not accepted:
            raise IntakeError("hosted decision slice is empty or contains a private or excluded repository")
        try:
            document = json.loads(body, object_pairs_hook=_unique_object)
        except (ValueError, RecursionError):
            raise IntakeError("invalid hosted decision JSON") from None
        if (
            not isinstance(document, dict)
            or document.keys() != {"version", "slice_sha256", "repos"}
            or type(document["version"]) is not int
            or document["version"] != 1
            or not isinstance(document["repos"], list)
        ):
            raise IntakeError("invalid hosted decision schema version 1")
        if document["slice_sha256"] != self.slice_sha256:
            raise IntakeError("hosted decision file is bound to a different slice")
        return _apply_decisions(config, document["repos"], datetime.now(UTC), self.allow_public_organizations)


def _apply_decisions(
    config: SliceConfig, records: list[Any], now: datetime, allow_public_organizations: bool
) -> tuple[SliceConfig, dict[str, str]]:
    expected = {repo.canonical_id: repo for repo in config.repos}
    pins: dict[str, str] = {}
    location_only: dict[str, str] = {}
    for number, record in enumerate(records, 1):
        prefix = f"hosted decision entry {number}"
        if not isinstance(record, dict):
            raise IntakeError(f"{prefix}: invalid record fields")
        organization = record.get("owner_type") == "Organization"
        if record.get("visibility") != "public" or (
            record.get("owner_type") != "User" and not (organization and allow_public_organizations)
        ):
            raise IntakeError(f"{prefix}: requires a public User repository or an explicitly permitted Organization")
        keys = _RECORD_KEYS | {"non_member"} if organization else _RECORD_KEYS
        if record.get("licence_source") == SAME_BLOB_SOURCE:
            keys = keys | {"licence_evidence"}
        if record.keys() != keys:
            raise IntakeError(f"{prefix}: invalid record fields")
        if organization and record["non_member"] is not True:
            raise IntakeError(f"{prefix}: Organization requires verified non-membership")
        repo = record["canonical_id"]
        if not isinstance(repo, str) or not is_canonical_id(repo) or repo not in expected:
            raise IntakeError(f"{prefix}: repository outside the slice")
        if repo in pins:
            raise IntakeError(f"{prefix}: duplicate repository")
        timestamp = record["verified_at"]
        try:
            verified = datetime.fromisoformat(timestamp) if isinstance(timestamp, str) else None
        except ValueError:
            verified = None
        if verified is None or verified.utcoffset() != timedelta(0):
            raise IntakeError(f"{prefix}: requires a UTC verification timestamp")
        if verified > now:
            raise IntakeError(f"{prefix}: future timestamp")
        if now - verified > _MAX_AGE:
            raise IntakeError(f"{prefix}: older than 48 hours")
        spec = expected[repo]
        commit = record["commit"]
        if not isinstance(commit, str) or not _COMMIT.fullmatch(commit) or (spec.commit and commit != spec.commit):
            raise IntakeError(f"{prefix}: invalid or mismatched commit pin")
        source = record["licence_source"]
        licence = _approved_licence(record["licence_spdx"], source, spec.licence)
        if licence is None or licence.licence_class.value != record["licence_class"]:
            raise IntakeError(f"{prefix}: licence differs from the slice declaration or is invalid")
        if source == SAME_BLOB_SOURCE:
            try:
                klass = licence.licence_class.value
                _check_evidence(record["licence_evidence"], repo, commit, record["licence_spdx"], klass)
            except IntakeError as exc:
                raise IntakeError(f"{prefix}: {exc}") from None
        if licence.licence_class == LicenceClass.U:
            location_only[repo] = source
        pins[repo] = commit
    if pins.keys() != expected.keys():
        raise IntakeError("hosted decisions missing repository records")
    pinned = replace(config, repos=tuple(replace(repo, commit=pins[repo.canonical_id]) for repo in config.repos))
    return pinned, location_only


def create_hosted_decisions(
    path: Path,
    protected_owners_file: Path,
    out: Path,
    token: str | None,
    *,
    allow_public_organizations: bool = False,
    licence_admit: Mapping[tuple[str, str], dict[str, Any]] | None = None,
) -> tuple[str, str]:
    """Write one decision per approved repo, without emitting input names or API errors."""
    if not token:
        raise IntakeError("hosted decisions creation requires a GitHub token")
    slice_body = _read_file(path, "hosted slice")
    config = _parse_slice(slice_body, path)
    try:
        protected = owner_prefixes(_read_file(protected_owners_file, "protected owners file").decode("utf-8").split())
    except ValueError:
        raise IntakeError("invalid or unreadable protected owners file") from None
    if not protected:
        raise IntakeError("protected owners file is empty")
    accepted, rejected = filter_repos(config.repos, (*config.exclude_owners, *protected))
    if rejected:
        number = config.repos.index(rejected[0].spec) + 1
        raise IntakeError(f"hosted slice entry {number}: private or excluded repository")
    if not accepted:
        raise IntakeError("hosted decision slice is empty")

    memberships = set()
    if allow_public_organizations:
        verified_memberships = fetch_organization_memberships(token)
        if verified_memberships is None:
            raise IntakeError("cannot verify the authenticated user's organization memberships")
        memberships = verified_memberships

    records = []
    organizations = {}
    for number, repo in enumerate(accepted, 1):
        owner = repo.owner.lower()
        if owner in memberships:
            raise IntakeError(f"hosted slice entry {number}: organization membership excludes this repository")
        verified = datetime.now(UTC)
        proof: dict[str, object] = {}
        evidence = fetch_hosted_evidence(
            repo,
            token,
            allow_public_organizations=allow_public_organizations,
            licence_admit=licence_admit,
            evidence_out=proof,
        )
        if evidence is None:
            raise IntakeError(
                f"hosted slice entry {number}: cannot confirm canonical public ownership, commit and licence"
            )
        commit, spdx, source, owner_type = evidence
        licence = _approved_licence(spdx, source, repo.licence)
        if licence is None:
            raise IntakeError(f"hosted slice entry {number}: licence differs from the slice declaration")
        record: dict[str, object] = {
            "canonical_id": repo.canonical_id,
            "visibility": "public",
            "owner_type": owner_type,
            "licence_spdx": spdx,
            "licence_class": licence.licence_class.value,
            "licence_source": source,
            "verified_at": verified.isoformat(),
            "commit": commit,
        }
        if source == SAME_BLOB_SOURCE:
            record["licence_evidence"] = proof
        if owner_type == "Organization":
            organizations.setdefault(owner, number)
            record["non_member"] = True
        records.append(record)
    if organizations:
        current = fetch_organization_memberships(token)
        if current is None:
            raise IntakeError("cannot recheck the authenticated user's organization memberships")
        for owner, number in organizations.items():
            if owner in current:
                raise IntakeError(f"hosted slice entry {number}: organization membership excludes this repository")
    slice_sha256 = hashlib.sha256(slice_body).hexdigest()
    body = (json.dumps({"version": 1, "slice_sha256": slice_sha256, "repos": records}, indent=2) + "\n").encode()
    try:
        with TemporaryDirectory(dir=out.parent) as directory:
            staged = Path(directory) / "decisions.json"
            staged.write_bytes(body)
            os.link(staged, out)
    except OSError:
        raise IntakeError("cannot publish hosted decision file; a new output path is required") from None
    return slice_sha256, hashlib.sha256(body).hexdigest()
