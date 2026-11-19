"""The part of THIRD_PARTY_NOTICES.md that cargo-about does not write: the NOTICE files some Apache-2.0 crates
ship (Apache-2.0 section 4(d) asks for their text) and the license files of vendored libraries that sit in a crate's
subfolder. `packaging/notices/generate.py` collects them from the crates cargo-about lists and appends them, verbatim,
to cargo-about's output."""

import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "packaging" / "notices" / "generate.py"
spec = importlib.util.spec_from_file_location("notices_generate", SCRIPT)
assert spec is not None and spec.loader is not None
generate = importlib.util.module_from_spec(spec)
spec.loader.exec_module(generate)

ARROW_NOTICE = (
    b"Apache Arrow\nCopyright 2016-2025 The Apache Software Foundation\r\n\r\nThis product includes software.\r\n"
)


def crate(root: Path, name: str, version: str, files: dict[str, bytes]) -> dict:
    folder = root / f"{name}-{version}"
    folder.mkdir(parents=True)
    for relative, data in files.items():
        target = folder / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    (folder / "Cargo.toml").write_text("[package]\n", encoding="utf-8")
    return {"package": {"name": name, "version": version, "manifest_path": str(folder / "Cargo.toml")}, "license": "x"}


def test_crates_with_the_same_notice_text_share_one_group_and_other_texts_get_their_own(tmp_path: Path) -> None:
    crates = [
        crate(tmp_path, "arrow-b", "1.0.0", {"NOTICE.txt": ARROW_NOTICE, "LICENSE": b"MIT"}),
        crate(tmp_path, "arrow-a", "1.0.0", {"NOTICE.txt": ARROW_NOTICE}),
        crate(tmp_path, "moka", "0.1.0", {"NOTICE": b"moka notice\n"}),
        crate(tmp_path, "plain", "2.0.0", {"LICENSE": b"MIT"}),
    ]
    groups = generate.notice_groups(crates)
    assert [(text, users) for text, users in groups] == [
        (ARROW_NOTICE.decode(), ["arrow-a 1.0.0", "arrow-b 1.0.0"]),
        ("moka notice\n", ["moka 0.1.0"]),
    ]


def test_the_text_is_kept_byte_for_byte_including_crlf(tmp_path: Path) -> None:
    [(text, _)] = generate.notice_groups([crate(tmp_path, "a", "1.0.0", {"NOTICE.txt": ARROW_NOTICE})])
    assert text.encode() == ARROW_NOTICE


@pytest.mark.parametrize("name", ["NOTICE", "NOTICE.txt", "NOTICES.md", "notice.md"])
def test_every_spelling_of_a_notice_file_is_found(tmp_path: Path, name: str) -> None:
    assert len(generate.notice_groups([crate(tmp_path, "a", "1.0.0", {name: b"n\n"})])) == 1


def test_a_folder_named_notice_and_a_license_file_are_not_notices(tmp_path: Path) -> None:
    crates = [crate(tmp_path, "a", "1.0.0", {"NOTICE/inner.txt": b"x", "LICENSE-APACHE": b"y", "README.md": b"z"})]
    assert generate.notice_groups(crates) == []


def test_two_versions_of_one_crate_are_two_users(tmp_path: Path) -> None:
    crates = [
        crate(tmp_path, "object_store", "0.14.2", {"NOTICE.txt": b"n\n"}),
        crate(tmp_path, "object_store", "0.13.2", {"NOTICE.txt": b"n\n"}),
    ]
    assert generate.notice_groups(crates)[0][1] == ["object_store 0.13.2", "object_store 0.14.2"]


def test_a_text_that_cannot_sit_in_a_fence_stops_the_run(tmp_path: Path) -> None:
    crates = [crate(tmp_path, "a", "1.0.0", {"NOTICE": b"before\n~~~~\nafter\n"})]
    with pytest.raises(generate.NoticeError, match=r"a 1\.0\.0"):
        generate.notice_groups(crates)


def test_a_notice_that_is_not_utf8_stops_the_run(tmp_path: Path) -> None:
    with pytest.raises(generate.NoticeError, match="UTF-8"):
        generate.notice_groups([crate(tmp_path, "a", "1.0.0", {"NOTICE": b"caf\xe9\n"})])


def test_a_vendored_library_s_license_is_read_from_the_crate_s_subfolder(tmp_path: Path) -> None:
    crates = [crate(tmp_path, "onig_sys", "69.9.3", {"oniguruma/COPYING": b"Copyright (c) 2002 K.Kosako\n"})]
    entries = [{"crate": "onig_sys", "library": "Oniguruma", "path": "oniguruma/COPYING"}]
    [found] = generate.vendored_texts(crates, entries)
    assert (found.library, found.user, found.path, found.text) == (
        "Oniguruma",
        "onig_sys 69.9.3",
        "oniguruma/COPYING",
        "Copyright (c) 2002 K.Kosako\n",
    )


def test_a_vendored_entry_for_a_crate_that_is_not_linked_or_a_missing_file_stops_the_run(tmp_path: Path) -> None:
    crates = [crate(tmp_path, "onig_sys", "69.9.3", {})]
    with pytest.raises(generate.NoticeError, match="gone"):
        generate.vendored_texts(crates, [{"crate": "gone", "library": "X", "path": "x/COPYING"}])
    with pytest.raises(generate.NoticeError, match=r"oniguruma/COPYING"):
        generate.vendored_texts(crates, [{"crate": "onig_sys", "library": "Oniguruma", "path": "oniguruma/COPYING"}])


def test_a_vendored_path_cannot_leave_the_crate(tmp_path: Path) -> None:
    crates = [crate(tmp_path, "a", "1.0.0", {})]
    (tmp_path / "secret.txt").write_text("s", encoding="utf-8")
    with pytest.raises(generate.NoticeError, match="inside"):
        generate.vendored_texts(crates, [{"crate": "a", "library": "X", "path": "../secret.txt"}])


def test_the_section_names_each_text_its_users_and_is_the_same_whatever_the_crate_order(tmp_path: Path) -> None:
    crates = [
        crate(tmp_path, "arrow-a", "1.0.0", {"NOTICE.txt": ARROW_NOTICE}),
        crate(tmp_path, "onig_sys", "69.9.3", {"oniguruma/COPYING": b"Oniguruma terms\n"}),
        crate(tmp_path, "moka", "0.1.0", {"NOTICE": b"moka notice\n"}),
    ]
    entries = [{"crate": "onig_sys", "library": "Oniguruma", "path": "oniguruma/COPYING"}]
    section = generate.section(crates, entries)
    assert section == generate.section(list(reversed(crates)), entries)
    assert "## Notices" in section and "## Vendored libraries" in section
    assert "Used by: arrow-a 1.0.0\n" in section and "Used by: moka 0.1.0\n" in section
    assert "### Oniguruma, in onig_sys 69.9.3 (`oniguruma/COPYING`)" in section
    assert "~~~~text\r\n" not in section  # the fence lines themselves use plain line ends
    assert ARROW_NOTICE.decode() in section and "Oniguruma terms\n" in section


def test_a_run_with_nothing_to_add_adds_no_empty_sections(tmp_path: Path) -> None:
    assert generate.section([crate(tmp_path, "a", "1.0.0", {"LICENSE": b"MIT"})], []) == ""
