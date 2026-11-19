"""The Homebrew launcher formula: `brew install` puts one script on the PATH that runs
`uvx engineering-corpus@<the formula's version>` with the caller's arguments. A source build would compile the Rust core
and LanceDB on the user's machine, so nothing is built. The formula's tarball digest cannot be known before the release
tag exists, so the repo holds a template and `render.py` fills in the digest; these tests run the real renderer, check
the Ruby, and run the install step's launcher script with a stand-in `uvx`."""

import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

import engineering_corpus

ROOT = Path(__file__).resolve().parents[1]
FOLDER = ROOT / "packaging" / "homebrew"
TEMPLATE = FOLDER / "engineering-corpus.rb.in"
RENDER = FOLDER / "render.py"
RUBY = shutil.which("ruby")
DIGEST = "0123456789abcdef" * 4
# The tests that are about the formula, not about the engine's version, render this release: a trial build of the
# engine is a pre-release (`0.1.0-dev.1`), and the tap has no pre-releases.
RELEASE = "1.2.3"
ENGINE_IS_A_PLAIN_RELEASE = re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", engineering_corpus.__version__) is not None


def _render(*args: str) -> subprocess.CompletedProcess[str]:
    # The arguments are flags and values this file wrote.
    return subprocess.run([sys.executable, str(RENDER), *args], capture_output=True, text=True, check=False)  # noqa: S603


def _formula(tmp_path: Path, version: str = RELEASE) -> Path:
    rendered = _render("--sha256", DIGEST, "--version", version)
    assert rendered.returncode == 0, rendered.stderr
    path = tmp_path / "engineering-corpus.rb"
    path.write_text(rendered.stdout, encoding="utf-8")
    return path


def test_the_template_is_a_launcher_with_no_build_step() -> None:
    template = TEMPLATE.read_text(encoding="utf-8")
    assert "class EngineeringCorpus < Formula" in template
    assert 'depends_on "uv"' in template
    assert 'license "MIT"' in template
    # Compiling the extension on the user's machine is what this formula exists to avoid: no build-time dependency, no
    # command run during the install.
    assert "=> :build" not in template
    assert "system " not in template
    assert "ENV[" not in template


def test_the_rendered_formula_names_the_release_and_the_digest_it_was_given(tmp_path: Path) -> None:
    formula = _formula(tmp_path).read_text(encoding="utf-8")
    assert f'url "https://github.com/ymcbzrgn/engineering-corpus/archive/refs/tags/v{RELEASE}.tar.gz"' in formula
    assert f'sha256 "{DIGEST}"' in formula
    assert "__VERSION__" not in formula
    assert "__SHA256__" not in formula


@pytest.mark.skipif(not ENGINE_IS_A_PLAIN_RELEASE, reason="the engine's version is a pre-release: see the next test")
def test_without_a_version_the_formula_is_the_engines_own(tmp_path: Path) -> None:
    rendered = _render("--sha256", DIGEST)
    assert rendered.returncode == 0, rendered.stderr
    version = engineering_corpus.__version__
    assert f"/refs/tags/v{version}.tar.gz" in rendered.stdout


@pytest.mark.skipif(ENGINE_IS_A_PLAIN_RELEASE, reason="the engine's version is a plain release: see the test above")
def test_without_a_version_a_pre_release_engine_is_refused_because_the_tap_has_no_pre_releases() -> None:
    rendered = _render("--sha256", DIGEST)
    assert rendered.returncode == 2
    assert rendered.stdout == ""
    assert engineering_corpus.__version__ in rendered.stderr


def test_a_release_other_than_the_engines_can_be_rendered_for_the_tap(tmp_path: Path) -> None:
    formula = _formula(tmp_path, "4.5.6").read_text(encoding="utf-8")
    assert "/refs/tags/v4.5.6.tar.gz" in formula


@pytest.mark.parametrize("version", ["1.2", "v1.2.3", "0.1.0rc1", "1.2.3-rc.1", "1.2.3.4", "", "1.2.3\n"])
def test_a_version_that_is_not_a_plain_release_is_refused(version: str) -> None:
    result = _render("--sha256", DIGEST, "--version", version)
    assert result.returncode == 2
    assert result.stdout == ""
    assert "version" in result.stderr


@pytest.mark.parametrize("digest", ["", "abc", "g" * 64, DIGEST[:-1], DIGEST + "0", DIGEST.upper() + "\n"])
def test_a_digest_that_is_not_sha256_is_refused(digest: str) -> None:
    result = _render("--sha256", digest)
    assert result.returncode == 2
    assert result.stdout == ""
    assert "sha256" in result.stderr


def test_the_digest_can_be_taken_from_the_archive_itself(tmp_path: Path) -> None:
    archive = tmp_path / "v0.1.0.tar.gz"
    archive.write_bytes(b"the release tarball")
    rendered = _render("--archive", str(archive), "--version", RELEASE)
    assert rendered.returncode == 0, rendered.stderr
    assert f'sha256 "{hashlib.sha256(b"the release tarball").hexdigest()}"' in rendered.stdout


def test_a_missing_archive_is_refused_and_one_source_of_the_digest_is_required(tmp_path: Path) -> None:
    missing = _render("--archive", str(tmp_path / "nothing.tar.gz"))
    assert missing.returncode == 2
    assert "archive" in missing.stderr
    neither = _render()
    assert neither.returncode == 2
    both = _render("--sha256", DIGEST, "--archive", str(tmp_path / "x"))
    assert both.returncode == 2


@pytest.mark.skipif(RUBY is None, reason="Ruby is not installed")
def test_the_rendered_formula_is_valid_ruby(tmp_path: Path) -> None:
    assert RUBY is not None
    checked = subprocess.run([RUBY, "-c", str(_formula(tmp_path))], capture_output=True, text=True, check=False)  # noqa: S603
    assert checked.returncode == 0, checked.stderr


# A stand-in for the part of Homebrew's Formula DSL that `install` uses, so the real formula's install step runs.
HARNESS = textwrap.dedent(
    """
    require "pathname"
    class Formula
      def self.desc(value = nil); value; end
      def self.homepage(value = nil); value; end
      def self.sha256(value = nil); value; end
      def self.license(value = nil); value; end
      def self.url(value = nil); value ? (@url = value) : @url; end
      def self.depends_on(*); nil; end
      def self.test(&_block); nil; end
      def self.[](_name); Struct.new(:opt_bin).new(Pathname(ENV.fetch("UV_BIN"))); end
      def version; self.class.url[%r{/v([^/]+)\\.tar\\.gz}, 1]; end
      def bin; Pathname(ENV.fetch("PREFIX_BIN")); end
      def chmod(mode, path); File.chmod(mode, path); end
    end
    load ARGV.fetch(0)
    EngineeringCorpus.new.install
    """
)


@pytest.mark.skipif(RUBY is None, reason="Ruby is not installed")
def test_the_installed_launcher_runs_uvx_pinned_to_the_version_with_the_arguments_and_nothing_else(
    tmp_path: Path,
) -> None:
    assert RUBY is not None
    uv_bin, prefix_bin = tmp_path / "uv bin", tmp_path / "prefix bin"
    uv_bin.mkdir()
    prefix_bin.mkdir()
    uvx = uv_bin / "uvx"
    uvx.write_text(
        f'#!/bin/sh\nprintf "%s\\n" "$@" > "{tmp_path}/args.txt"\nprintf "protocol bytes"\nexit 3\n', encoding="utf-8"
    )
    uvx.chmod(uvx.stat().st_mode | stat.S_IEXEC)
    harness = tmp_path / "harness.rb"
    harness.write_text(HARNESS, encoding="utf-8")

    installed = subprocess.run(  # noqa: S603
        [RUBY, str(harness), str(_formula(tmp_path))],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "UV_BIN": str(uv_bin), "PREFIX_BIN": str(prefix_bin)},
    )
    assert installed.returncode == 0, installed.stderr
    launcher = prefix_bin / "engineering-corpus"
    assert launcher.stat().st_mode & stat.S_IXUSR

    # Even with no uv on the PATH: the formula points at the uv it depends on.
    ran = subprocess.run(  # noqa: S603
        [str(launcher), "serve", "--data-dir", "some folder"],
        capture_output=True,
        text=True,
        check=False,
        env={"PATH": "/usr/bin:/bin"},
    )
    assert ran.returncode == 3
    assert ran.stdout == "protocol bytes"  # only the child's bytes reach stdout: this is an MCP stdio command
    assert (tmp_path / "args.txt").read_text(encoding="utf-8").splitlines() == [
        f"engineering-corpus@{RELEASE}",
        "serve",
        "--data-dir",
        "some folder",
    ]
