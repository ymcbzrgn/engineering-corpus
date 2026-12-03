"""Licence classes behind the serving policy: snippets for P, B, W, C and local L files; location only for R and U."""

from dataclasses import dataclass
from enum import StrEnum

from engineering_corpus._core import classify_licence


class LicenceClass(StrEnum):
    P = "P"  # permissive
    B = "B"  # permissive with branding terms
    W = "W"  # weak copyleft
    C = "C"  # copyleft
    R = "R"  # restricted: source-available or non-commercial terms
    U = "U"  # unknown or missing
    L = "L"  # unlicensed code from an explicitly selected local source

    @property
    def allows_snippet(self) -> bool:
        # An allowlist, so any class added later is location-only until it is reviewed.
        return self in (LicenceClass.P, LicenceClass.B, LicenceClass.W, LicenceClass.C, LicenceClass.L)


@dataclass(frozen=True, slots=True)
class Licence:
    spdx: str | None
    licence_class: LicenceClass


def classify_spdx(declared: str | None) -> Licence:
    """Classify a declared SPDX identifier or expression, by the engine's one set of rules (`corpus-core`)."""
    spdx, licence_class = classify_licence(declared)
    return Licence(spdx, LicenceClass(licence_class))


def detect_licence_file(text: str) -> str | None:
    """Use the indexer's licence matcher on a licence file."""
    try:
        from engineering_corpus._core import detect_licence_file as detect
    except ImportError:
        raise RuntimeError("licence file detector is unavailable; rebuild the engine extension") from None
    return detect(text)
