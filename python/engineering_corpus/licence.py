"""Licence classes behind the serving policy: snippets for P, B, W and C files; location only for R and U."""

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

    @property
    def allows_snippet(self) -> bool:
        # An allowlist, so any class added later is location-only until it is reviewed.
        return self in (LicenceClass.P, LicenceClass.B, LicenceClass.W, LicenceClass.C)


@dataclass(frozen=True, slots=True)
class Licence:
    spdx: str | None
    licence_class: LicenceClass


def classify_spdx(declared: str | None) -> Licence:
    """Classify a declared SPDX identifier or expression, by the engine's one set of rules (`corpus-core`)."""
    spdx, licence_class = classify_licence(declared)
    return Licence(spdx, LicenceClass(licence_class))
