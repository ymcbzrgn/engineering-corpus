import pytest

from engineering_corpus.licence import LicenceClass, classify_spdx


@pytest.mark.parametrize(
    ("declared", "spdx", "licence_class"),
    [
        ("MIT", "MIT", LicenceClass.P),
        ("mit", "MIT", LicenceClass.P),
        (" Apache-2.0 ", "Apache-2.0", LicenceClass.P),
        ("BSD-3-Clause", "BSD-3-Clause", LicenceClass.P),
        ("Unlicense", "Unlicense", LicenceClass.P),
        ("ISC", "ISC", LicenceClass.P),
        ("0BSD", "0BSD", LicenceClass.P),
        ("CC0-1.0", "CC0-1.0", LicenceClass.P),
        ("LGPL-2.0", "LGPL-2.0", LicenceClass.W),
        ("LGPL-2.0-only", "LGPL-2.0-only", LicenceClass.W),
        ("LGPL-2.0-or-later", "LGPL-2.0-or-later", LicenceClass.W),
        ("LGPL-2.0+", "LGPL-2.0+", LicenceClass.W),
        ("LGPL-2.1-only", "LGPL-2.1-only", LicenceClass.W),
        ("MPL-2.0", "MPL-2.0", LicenceClass.W),
        ("EPL-2.0", "EPL-2.0", LicenceClass.W),
        ("GPL-3.0-or-later", "GPL-3.0-or-later", LicenceClass.C),
        ("AGPL-3.0-only", "AGPL-3.0-only", LicenceClass.C),
        ("BUSL-1.1", "BUSL-1.1", LicenceClass.R),
        ("SSPL-1.0", "SSPL-1.0", LicenceClass.R),
        ("Elastic-2.0", "Elastic-2.0", LicenceClass.R),
        ("CC-BY-NC-4.0", "CC-BY-NC-4.0", LicenceClass.R),
        ("PolyForm-Noncommercial-1.0.0", "PolyForm-Noncommercial-1.0.0", LicenceClass.R),
    ],
)
def test_known_identifiers_map_to_their_class(declared: str, spdx: str, licence_class: LicenceClass) -> None:
    licence = classify_spdx(declared)
    assert (licence.spdx, licence.licence_class) == (spdx, licence_class)


@pytest.mark.parametrize("declared", [None, "", "  ", "NOASSERTION", "noassertion"])
def test_missing_licence_is_unknown(declared: str | None) -> None:
    licence = classify_spdx(declared)
    assert (licence.spdx, licence.licence_class) == (None, LicenceClass.U)


@pytest.mark.parametrize(
    ("declared", "spdx", "licence_class"),
    [
        # OR offers a choice, so the most permissive operand decides
        ("MIT OR Apache-2.0", "MIT OR Apache-2.0", LicenceClass.P),
        ("mit or apache-2.0", "MIT OR Apache-2.0", LicenceClass.P),
        ("BUSL-1.1 OR GPL-3.0-only", "BUSL-1.1 OR GPL-3.0-only", LicenceClass.C),
        ("Elastic-2.0 OR SSPL-1.0", "Elastic-2.0 OR SSPL-1.0", LicenceClass.R),
        ("MIT OR LicenseRef-Proprietary", "MIT OR LicenseRef-Proprietary", LicenceClass.P),
        ("MIT OR Foo-1.0", "MIT OR Foo-1.0", LicenceClass.P),
        # AND binds both, so the most restrictive operand decides; anything unknown makes the whole unknown
        ("MIT AND GPL-3.0-only", "MIT AND GPL-3.0-only", LicenceClass.C),
        ("Apache-2.0 AND LicenseRef-Proprietary", "Apache-2.0 AND LicenseRef-Proprietary", LicenceClass.U),
        # AND binds tighter than OR; parentheses group
        ("(MIT OR GPL-3.0-only) AND Apache-2.0", "(MIT OR GPL-3.0-only) AND Apache-2.0", LicenceClass.P),
        ("MIT OR GPL-3.0-only AND BUSL-1.1", "MIT OR GPL-3.0-only AND BUSL-1.1", LicenceClass.P),
        ("GPL-3.0-only AND (MIT OR BUSL-1.1)", "GPL-3.0-only AND (MIT OR BUSL-1.1)", LicenceClass.C),
        # WITH adds a known exception to a licence and keeps the licence's class
        ("GPL-2.0-only WITH Classpath-exception-2.0", "GPL-2.0-only WITH Classpath-exception-2.0", LicenceClass.C),
        ("Apache-2.0 WITH LLVM-exception", "Apache-2.0 WITH LLVM-exception", LicenceClass.P),
        # the deprecated "+" suffix means "or later" and keeps the base licence's class
        ("GPL-2.0+", "GPL-2.0+", LicenceClass.C),
        ("LGPL-2.1+ OR MIT", "LGPL-2.1+ OR MIT", LicenceClass.P),
        # Python's licence stack, from the licence-v2 golden set (home-assistant LICENSE.Python)
        ("Python-2.0", "Python-2.0", LicenceClass.P),
        ("Python-2.0.1", "Python-2.0.1", LicenceClass.P),
        ("PSF-2.0", "PSF-2.0", LicenceClass.P),
        # a permissive licence with branding terms is class B: served like P, but its own class; AND keeps the
        # most restrictive operand, OR the most permissive
        ("Apache-2.0 AND LicenseRef-branding-terms", "Apache-2.0 AND LicenseRef-branding-terms", LicenceClass.B),
        ("MIT AND LicenseRef-branding-terms", "MIT AND LicenseRef-branding-terms", LicenceClass.B),
        ("LicenseRef-branding-terms", "LicenseRef-branding-terms", LicenceClass.B),
        (
            "GPL-3.0-only AND LicenseRef-branding-terms",
            "GPL-3.0-only AND LicenseRef-branding-terms",
            LicenceClass.C,
        ),
        ("Apache-2.0 OR LicenseRef-branding-terms", "Apache-2.0 OR LicenseRef-branding-terms", LicenceClass.P),
    ],
)
def test_expressions_follow_or_and_and_with(declared: str, spdx: str, licence_class: LicenceClass) -> None:
    licence = classify_spdx(declared)
    assert (licence.spdx, licence.licence_class) == (spdx, licence_class)


@pytest.mark.parametrize(
    "declared",
    [
        "Foo-1.0",
        "MIT AND",
        "OR MIT",
        "(MIT",
        "MIT)",
        "MIT OR OR Apache-2.0",
        "MIT Apache-2.0",
        "MIT WITH Foo-exception",
        "MIT WITH",
        "()",
    ],
)
def test_unrecognised_and_malformed_declarations_fail_closed(declared: str) -> None:
    # Served as location only, with the declared text kept so a person can read what the repo said.
    licence = classify_spdx(declared)
    assert (licence.spdx, licence.licence_class) == (declared, LicenceClass.U)


def test_only_permissive_copyleft_and_local_classes_allow_snippets() -> None:
    allowed = {c for c in LicenceClass if c.allows_snippet}
    assert allowed == {LicenceClass.P, LicenceClass.B, LicenceClass.W, LicenceClass.C, LicenceClass.L}
