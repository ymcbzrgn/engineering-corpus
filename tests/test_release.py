"""The release pipeline's guards: what `.github/scripts/check-dist.sh` lets through to PyPI, and where the workflow
keeps its publish rights. PyPI never lets a file name be used twice, so a wrong upload cannot be taken back."""

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

import engineering_corpus

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / ".github" / "scripts" / "check-dist.sh"
WORKFLOW = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")

PLATFORMS = ("manylinux_2_28_x86_64", "manylinux_2_28_aarch64", "macosx_11_0_arm64", "win_amd64")
# A trial build of the engine is a pre-release (`0.1.0-dev.1`); only a plain X.Y.Z is a release with a changelog
# section and a GitHub release, so the tests that need one are for the plain version and the others for the trial.
ENGINE_IS_A_PLAIN_RELEASE = re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", engineering_corpus.__version__) is not None


def _wheel(version: str, platform: str) -> str:
    return f"engineering_corpus-{version}-cp311-abi3-{platform}.whl"


def _dist(tmp_path: Path, names: tuple[str, ...]) -> Path:
    dist = tmp_path / "dist"
    dist.mkdir()
    for name in names:
        (dist / name).write_bytes(b"PK")
    return dist


def _check(dist: Path, *tag: str) -> subprocess.CompletedProcess[str]:
    bash = shutil.which("bash")
    assert bash is not None
    # The arguments are paths and tags this file made.
    return subprocess.run([bash, str(SCRIPT), str(dist), *tag], capture_output=True, text=True, check=False)  # noqa: S603


def test_a_tag_publishes_the_full_wheel_set_of_its_own_version(tmp_path: Path) -> None:
    dist = _dist(tmp_path, tuple(_wheel("0.1.0", platform) for platform in PLATFORMS))
    result = _check(dist, "v0.1.0")
    assert result.returncode == 0, result.stderr
    assert _wheel("0.1.0", "win_amd64") in result.stdout


def test_a_tag_refuses_a_wheel_of_another_version(tmp_path: Path) -> None:
    names = [_wheel("0.1.0", platform) for platform in PLATFORMS]
    names[3] = _wheel("0.0.9", "win_amd64")
    result = _check(_dist(tmp_path, tuple(names)), "v0.1.0")
    assert result.returncode == 1
    assert "0.0.9" in result.stderr and "v0.1.0" in result.stderr


def test_a_tag_refuses_an_incomplete_wheel_set(tmp_path: Path) -> None:
    dist = _dist(tmp_path, tuple(_wheel("0.1.0", platform) for platform in PLATFORMS[:3]))
    result = _check(dist, "v0.1.0")
    assert result.returncode == 1
    assert "win_amd64" in result.stderr


@pytest.mark.parametrize("tag", ["0.1.0", "vx", "v", "release-1"])
def test_a_tag_must_be_v_and_a_version(tmp_path: Path, tag: str) -> None:
    dist = _dist(tmp_path, tuple(_wheel("0.1.0", platform) for platform in PLATFORMS))
    result = _check(dist, tag)
    assert result.returncode == 1
    assert "tag" in result.stderr


def test_a_manual_run_takes_the_wheels_it_has_without_a_tag(tmp_path: Path) -> None:
    result = _check(_dist(tmp_path, (_wheel("0.0.1", "manylinux_2_28_x86_64"),)))
    assert result.returncode == 0, result.stderr


def test_a_manual_run_still_refuses_mixed_versions(tmp_path: Path) -> None:
    dist = _dist(tmp_path, (_wheel("0.0.1", "manylinux_2_28_x86_64"), _wheel("0.0.2", "win_amd64")))
    result = _check(dist)
    assert result.returncode == 1
    assert "versions" in result.stderr


def test_nothing_to_publish_is_an_error(tmp_path: Path) -> None:
    result = _check(_dist(tmp_path, ()))
    assert result.returncode == 1
    assert "no wheels" in result.stderr


def test_a_folder_with_anything_but_wheels_is_refused(tmp_path: Path) -> None:
    dist = _dist(tmp_path, (_wheel("0.0.1", "manylinux_2_28_x86_64"), "engineering_corpus-0.0.1.tar.gz"))
    result = _check(dist)
    assert result.returncode == 1
    assert "tar.gz" in result.stderr


def test_a_missing_folder_is_an_error(tmp_path: Path) -> None:
    assert _check(tmp_path / "nowhere").returncode == 1


def _jobs() -> dict[str, str]:
    """The workflow's jobs by name, each as its own text: a job starts at a two-space-indented key under `jobs:`."""
    jobs = WORKFLOW.split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([a-z][a-z0-9-]*):\n", jobs, flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


# GitHub retires macOS runner images: macOS 14 on 2026-11-02, after which `macos-14`, `macos-14-large` and
# `macos-14-xlarge` fail at once with "The configuration 'macos-14-arm64-us-xl' is not supported" (run 44268987473).
# Its replacement labels for arm64 are macos-15 and macos-latest, in the standard 3-core size.
# https://github.blog/changelog/2026-10-01-github-actions-macos-14-runner-image-retirement
RETIRED_MACOS_RUNNERS = ("macos-11", "macos-12", "macos-13", "macos-14")


def _macos_plan() -> dict[str, str]:
    """The macOS entry of the `plan` job's wheel matrix, as the workflow writes it."""
    entry = re.search(r"macos='(\{[^']*\})'", WORKFLOW)
    assert entry is not None, "the plan job has no macos entry"
    return json.loads(entry.group(1))


def test_the_macos_wheel_is_built_and_smoke_tested_on_a_standard_runner_github_still_has() -> None:
    runner = _macos_plan()["runner"]
    assert runner.startswith("macos-"), runner
    assert not runner.startswith(RETIRED_MACOS_RUNNERS), f"{runner} is a retired image"
    # A larger runner is a paid one, and the repository's compute is limited.
    assert not runner.endswith(("-large", "-xlarge")), runner
    # The smoke job takes its runner from the same matrix entry, so the wheel is tested where it was built.
    smoke = _jobs()["smoke"]
    assert "runs-on: ${{ matrix.runner }}" in smoke
    assert "fromJSON(needs.plan.outputs.wheels)" in smoke


def test_the_macos_wheel_targets_the_oldest_macos_its_tag_says_whatever_sdk_the_runner_has() -> None:
    build = _jobs()["wheel"].split("- name: Build the wheel", 1)[1].split("\n      - ", 2)[0]
    target = re.search(r'MACOSX_DEPLOYMENT_TARGET: "(\d+)\.(\d+)"', build)
    assert target is not None, "the build step does not pin MACOSX_DEPLOYMENT_TARGET"
    # check-dist.sh refuses a wheel set without this tag, so the pin and the tag must say the same minimum.
    assert f"macosx_{target.group(1)}_{target.group(2)}_arm64" in SCRIPT.read_text(encoding="utf-8")


def test_only_the_publish_jobs_may_mint_a_trusted_publishing_token() -> None:
    jobs = _jobs()
    assert "id-token" not in WORKFLOW.split("\njobs:\n", 1)[0]
    assert {name for name, text in jobs.items() if "id-token: write" in text} == {
        "publish-pypi",
        "publish-testpypi",
        "publish-npm",
    }
    assert {name for name, text in jobs.items() if "pypa/gh-action-pypi-publish" in text} == {
        "publish-pypi",
        "publish-testpypi",
    }


def test_publishing_waits_for_every_wheel_and_every_smoke_test() -> None:
    jobs = _jobs()
    for name in ("publish-pypi", "publish-testpypi"):
        needs = re.search(r"^    needs: \[([^\]]*)\]$", jobs[name], flags=re.MULTILINE)
        assert needs is not None, name
        assert {"wheel", "smoke"} <= {part.strip() for part in needs.group(1).split(",")}, name
        assert "needs.wheel.result == 'success'" in jobs[name]
        assert "needs.smoke.result == 'success'" in jobs[name]


def test_pypi_is_for_version_tags_and_testpypi_for_manual_runs() -> None:
    jobs = _jobs()
    assert "startsWith(github.ref, 'refs/tags/v')" in jobs["publish-pypi"]
    assert "environment:\n      name: pypi\n" in jobs["publish-pypi"]
    assert "github.event_name == 'workflow_dispatch'" in jobs["publish-testpypi"]
    assert "environment:\n      name: testpypi\n" in jobs["publish-testpypi"]
    assert "https://test.pypi.org/legacy/" in jobs["publish-testpypi"]
    assert "test.pypi.org" not in jobs["publish-pypi"]


def test_a_partial_pypi_upload_is_finished_by_re_running_the_job_not_stopped_by_the_files_already_there() -> None:
    # PyPI takes the four wheels one at a time and never lets a file name be used twice. "Re-run failed jobs" re-uses
    # the run's artifacts (the same bytes), so a job that died after two wheels must upload the other two: without
    # skip-existing, twine stops at the first file that exists and the release stays without two platforms.
    publish = re.search(
        r"- uses: pypa/gh-action-pypi-publish@release/v1\n        with:\n((?:          .*\n)+)", _jobs()["publish-pypi"]
    )
    assert publish is not None, "the publish step has no `with:` block"
    assert "skip-existing: true" in publish.group(1)
    assert "repository-url" not in publish.group(1), "the real index is PyPI's default"
    # The version and the platform set are checked before, by the dist check, whatever skip-existing then skips.
    job = _jobs()["publish-pypi"]
    assert job.index('check-dist.sh dist "$GITHUB_REF_NAME"') < job.index("pypa/gh-action-pypi-publish")


def _needs(job: str) -> set[str]:
    found = re.search(r"^    needs: \[([^\]]*)\]$", job, flags=re.MULTILINE)
    assert found is not None
    return {part.strip() for part in found.group(1).split(",")}


def test_the_image_is_pushed_only_by_a_version_tag_after_everything_else_passed() -> None:
    # The image goes public at the flip, so no other run may push it. Every run builds it in `docker`.
    jobs = _jobs()
    job = jobs["publish-ghcr"]
    assert {"wheel", "smoke", "docker"} <= _needs(job)
    assert "startsWith(github.ref, 'refs/tags/v')" in job
    for upstream in ("wheel", "smoke", "docker"):
        assert f"needs.{upstream}.result == 'success'" in job
    assert {name for name, text in jobs.items() if "docker push" in text or "docker login" in text} == {"publish-ghcr"}


def test_the_image_job_may_write_packages_and_nothing_else() -> None:
    job = _jobs()["publish-ghcr"]
    assert "packages: write" in job and "contents: read" in job
    assert "id-token" not in job
    # The workflow's own token, handed over in the environment, never a stored credential.
    assert "${{ secrets.GITHUB_TOKEN }}" in job and "--password-stdin" in job
    assert not re.search(r"secrets\.(?!GITHUB_TOKEN)", job)


def test_the_image_goes_where_the_registry_entry_says_under_the_version_and_latest() -> None:
    entry = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
    [image] = [package for package in entry["packages"] if package["registryType"] == "oci"]
    repository = image["identifier"].rsplit(":", 1)[0]
    job = _jobs()["publish-ghcr"]
    assert f'image="{repository}"' in job
    assert '"$image:${GITHUB_REF_NAME#v}"' in job and '"$image:latest"' in job
    # GitHub links a package to its repository by this label, so it inherits the repository's access.
    assert "org.opencontainers.image.source" in job


def test_the_registry_entry_follows_pypi_and_the_image_and_needs_the_owners_key() -> None:
    job = _jobs()["registry"]
    assert _needs(job) == {"publish-pypi", "publish-ghcr"}
    assert "startsWith(github.ref, 'refs/tags/v')" in job
    for upstream in ("publish-pypi", "publish-ghcr"):
        assert f"needs.{upstream}.result == 'success'" in job
    assert "environment:\n      name: registry\n" in job
    assert "id-token" not in job
    # Without the secret the job says so and publishes nothing, instead of failing a release that otherwise worked.
    assert 'if [ -z "$MCP_REGISTRY_KEY" ]' in job and "steps.key.outputs.present == 'true'" in job


def test_the_registry_key_is_only_ever_read_into_a_step_environment() -> None:
    job = _jobs()["registry"]
    lines = [line for line in job.splitlines() if "secrets.MCP_REGISTRY_KEY" in line]
    assert len(lines) == 2 and all(
        line.strip() == "MCP_REGISTRY_KEY: ${{ secrets.MCP_REGISTRY_KEY }}" for line in lines
    )
    assert "secrets.MCP_REGISTRY_KEY" not in WORKFLOW.split("\njobs:\n", 1)[0]
    # The secret's name may be printed in a notice; its value (`$MCP_REGISTRY_KEY`) never.
    assert not re.search(r"echo[^\n]*\$\{?MCP_REGISTRY_KEY", job)
    assert '--private-key "$MCP_REGISTRY_KEY"' in job


def test_the_registry_tool_is_pinned_by_version_and_checksum_and_the_domain_is_ours() -> None:
    job = _jobs()["registry"]
    assert "download/v1.8.9/mcp-publisher_linux_amd64.tar.gz" in job
    assert "4d527ca8f1ced0394c962dc925c2a4a4addef441cbefd62501c875e9481823a8  mcp-publisher.tar.gz" in job
    assert "sha256sum -c" in job
    assert "login dns --domain engineeringcorpus.com" in job
    # The entry is the tagged version, or the registry would list one PyPI does not have.
    assert "jq -r .version server.json" in job and "${GITHUB_REF_NAME#v}" in job


def test_the_npm_launcher_goes_out_by_trusted_publishing_after_pypi_for_a_tag_only() -> None:
    # `npx engineering-corpus@<version>` runs `uvx engineering-corpus@<version>`, so PyPI must have that version first.
    job = _jobs()["publish-npm"]
    assert _needs(job) == {"publish-pypi"}
    assert "startsWith(github.ref, 'refs/tags/v')" in job and "needs.publish-pypi.result == 'success'" in job
    assert "environment:\n      name: npm\n" in job
    assert "id-token: write" in job and "contents: read" in job
    assert "npm publish --provenance --access public" in job
    assert "working-directory: npm" in job


def test_the_npm_job_stores_no_token_and_waits_for_the_owner_to_configure_the_package() -> None:
    job = _jobs()["publish-npm"]
    # Trusted publishing needs no credential: not a secret, not a token variable, not an .npmrc line.
    assert not re.search(r"secrets\.|NODE_AUTH_TOKEN|NPM_TOKEN|_authToken", job)
    # The owner's first manual publish configures the package, then he sets the variable; until then the job
    # says so and publishes nothing, so the release is not failed for a step that is not his yet.
    assert "vars.NPM_TRUSTED_PUBLISHING" in job
    assert 'if [ "$READY" != "true" ]' in job and "steps.ready.outputs.present == 'true'" in job
    # It publishes the version the tag names, or the launcher would pin a package PyPI does not have.
    assert "require('./npm/package.json').version" in job and "${GITHUB_REF_NAME#v}" in job


CHANGELOG_SCRIPT = ROOT / ".github" / "scripts" / "changelog-section.sh"
CHANGELOG = """# Changelog

Intro text.

## [Unreleased]

Pending.

## [0.2.0] - 2026-12-01

Index format: 2

### Added

- Two.

## [0.1.0] - 2026-11-30

Index format: 1

- One.

[Unreleased]: https://example.org/compare/v0.2.0...HEAD
[0.2.0]: https://example.org/compare/v0.1.0...v0.2.0
[0.1.0]: https://example.org/releases/v0.1.0
"""


BASH = shutil.which("bash") or "/bin/bash"


def _bash(*args: str, cwd: Path = ROOT, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    # The arguments are versions, paths and shell text this file wrote.
    return subprocess.run([BASH, *args], cwd=cwd, env=env, capture_output=True, text=True, check=False)  # noqa: S603


def _section(tmp_path: Path, version: str, changelog: str = CHANGELOG) -> subprocess.CompletedProcess[str]:
    file = tmp_path / "CHANGELOG.md"
    file.write_text(changelog, encoding="utf-8")
    return _bash(str(CHANGELOG_SCRIPT), version, str(file))


@pytest.mark.parametrize(
    ("version", "notes"),
    [
        ("0.2.0", "Index format: 2\n\n### Added\n\n- Two.\n"),
        # The last section: the link definitions that close the file are not notes.
        ("0.1.0", "Index format: 1\n\n- One.\n"),
    ],
)
def test_a_release_gets_the_notes_under_its_own_heading_and_nothing_else(
    tmp_path: Path, version: str, notes: str
) -> None:
    result = _section(tmp_path, version)
    assert result.returncode == 0, result.stderr
    assert result.stdout == notes


@pytest.mark.parametrize(
    "changelog",
    [
        CHANGELOG,  # no such version
        "## [0.1.01] - 2026-11-30\n\n- Near miss.\n",
        "## [0.1.0-rc1] - 2026-11-30\n\n- A pre-release is not 0.1.0.\n",
        "## [0.1.0] - 2026-11-30\n\n## [0.0.9] - 2026-11-01\n\n- Older.\n",  # a heading with nothing under it
        "",
    ],
)
def test_a_version_without_notes_is_an_error(tmp_path: Path, changelog: str) -> None:
    result = _section(tmp_path, "0.3.0" if changelog == CHANGELOG else "0.1.0", changelog)
    assert result.returncode == 1
    assert result.stdout == ""
    assert "no notes" in result.stderr


@pytest.mark.parametrize("version", ["0.1", "v0.1.0", "0.1.0rc1", "0.1.0-rc.1", "1.2.3.4", "", "0.1.0\n"])
def test_a_version_that_is_not_plain_is_refused_before_the_file_is_read(tmp_path: Path, version: str) -> None:
    result = _section(tmp_path, version)
    assert result.returncode == 2
    assert result.stdout == ""


def test_a_missing_changelog_is_refused(tmp_path: Path) -> None:
    result = _bash(str(CHANGELOG_SCRIPT), "0.1.0", str(tmp_path / "nothing.md"))
    assert result.returncode == 2
    assert "not a file" in result.stderr


@pytest.mark.skipif(not ENGINE_IS_A_PLAIN_RELEASE, reason="the engine's version is a pre-release: see the next test")
def test_the_repos_own_changelog_has_no_released_section_yet_so_unreleased_is_never_taken_for_one(
    tmp_path: Path,
) -> None:
    result = _bash(str(CHANGELOG_SCRIPT), engineering_corpus.__version__, str(ROOT / "CHANGELOG.md"))
    assert result.returncode in (0, 1)  # 0 once the release's section exists, 1 before: never the Unreleased notes
    if result.returncode == 0:
        assert "Nothing has been published yet" not in result.stdout


@pytest.mark.skipif(ENGINE_IS_A_PLAIN_RELEASE, reason="the engine's version is a plain release: see the test above")
def test_a_pre_release_engine_version_has_no_changelog_section_to_take_either() -> None:
    result = _bash(str(CHANGELOG_SCRIPT), engineering_corpus.__version__, str(ROOT / "CHANGELOG.md"))
    assert result.returncode == 2
    assert result.stdout == ""
    assert "not a plain X.Y.Z version" in result.stderr


def test_the_release_is_drafted_by_a_version_tag_after_pypi_and_never_published_by_the_workflow() -> None:
    jobs = _jobs()
    job = jobs["github-release"]
    assert _needs(job) == {"publish-pypi"}
    assert "startsWith(github.ref, 'refs/tags/v')" in job and "needs.publish-pypi.result == 'success'" in job
    # Drafts are not public: publishing is a person's step, so nothing in the workflow may make a release public.
    assert WORKFLOW.count("gh release create") == 1
    create = re.search(r"gh release create [^\n]*", job)
    assert create is not None
    assert "--draft" in create.group(0) and "--verify-tag" in create.group(0)
    assert "--notes-file" in create.group(0) and "--generate-notes" not in WORKFLOW
    assert not re.search(r"gh release edit|--draft=false|--latest|prerelease=false|gh release delete", WORKFLOW)
    assert "bash .github/scripts/changelog-section.sh" in job


def test_a_release_is_never_drafted_twice_and_a_missing_changelog_section_does_not_fail_the_release() -> None:
    job = _jobs()["github-release"]
    # `gh release view` finds drafts too, so a re-run leaves the draft (and any notes a person edited) alone.
    assert 'if gh release view "$GITHUB_REF_NAME"' in job
    assert "::warning::" in job and "notes need writing by hand" in job


def test_the_release_job_and_the_jobs_that_attach_to_it_alone_may_write_releases_with_the_jobs_own_token() -> None:
    jobs = _jobs()
    writers = {"github-release", "homebrew-formula", "mcpb-bundle"}
    assert {name for name, text in jobs.items() if "contents: write" in text} == writers
    for name in writers:
        job = jobs[name]
        assert "id-token" not in job and "persist-credentials: false" in job
        assert "GH_TOKEN: ${{ github.token }}" in job
        # No stored credential, no tap, no push.
        assert not re.search(r"secrets\.|git push|git commit|homebrew-tap", job), name


def test_the_homebrew_formula_is_rendered_and_attached_to_the_draft_after_pypi_and_the_release() -> None:
    # The formula's launcher runs `uvx engineering-corpus@<version>`, so PyPI must have that version first.
    job = _jobs()["homebrew-formula"]
    assert _needs(job) == {"publish-pypi", "github-release"}
    assert "startsWith(github.ref, 'refs/tags/v')" in job and "needs.publish-pypi.result == 'success'" in job
    # Only for what the release job accepted: a plain tag of the engine's version.
    assert "needs.github-release.result == 'success'" in job and "needs.github-release.outputs.plain == 'true'" in job
    # From the tag's own tarball, the one a brew user downloads, by the renderer the tests cover.
    assert "https://github.com/${GITHUB_REPOSITORY}/archive/refs/tags/${GITHUB_REF_NAME}.tar.gz" in job
    assert "curl --fail" in job
    assert "python3 packaging/homebrew/render.py" in job and '--archive "$RUNNER_TEMP/source.tar.gz"' in job
    assert 'gh release upload "$GITHUB_REF_NAME" engineering-corpus.rb --clobber' in job
    assert "gh release create" not in job


def _run_block(job: str, step: str) -> str:
    """The shell of one step of a job, as the runner would be handed it: the lines of its `run: |` block, dedented."""
    found = re.search(
        rf"^      - name: {re.escape(step)}\n(?:        [^\n]*\n)*?        run: \|\n((?:          [^\n]*\n)+)",
        job,
        re.MULTILINE,
    )
    assert found is not None, step
    return "".join(line[10:] + "\n" for line in found.group(1).splitlines())


def _step(
    tmp_path: Path, script: str, tag: str, stubs: dict[str, str] | None = None, cwd: Path = ROOT
) -> tuple[subprocess.CompletedProcess[str], str]:
    """Runs a step's shell with bash -e (as GitHub does) in `cwd`, `python3` and any stubs first on PATH."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    (bin_dir / "python3").symlink_to(sys.executable)
    for name, body in (stubs or {}).items():
        stub = bin_dir / name
        stub.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
        stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    output = tmp_path / "output.txt"
    env = {
        **os.environ,
        "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
        "GITHUB_REF_NAME": tag,
        "GITHUB_OUTPUT": str(output),
        "RUNNER_TEMP": str(tmp_path),
        "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md"),
    }
    ran = _bash("-e", "-c", script, cwd=cwd, env=env)
    return ran, output.read_text(encoding="utf-8") if output.exists() else ""


STEP_PLAIN = "Check that this is a plain release of the engine's version"


@pytest.mark.skipif(not ENGINE_IS_A_PLAIN_RELEASE, reason="the engine's version is a pre-release: see the next test")
def test_a_plain_tag_of_the_engine_version_is_a_release(tmp_path: Path) -> None:
    script = _run_block(_jobs()["github-release"], STEP_PLAIN)
    ran, output = _step(tmp_path, script, f"v{engineering_corpus.__version__}")
    assert ran.returncode == 0, ran.stderr
    assert output == "present=true\n"


@pytest.mark.skipif(ENGINE_IS_A_PLAIN_RELEASE, reason="the engine's version is a plain release: see the test above")
def test_a_tag_of_a_pre_release_engine_version_is_no_release(tmp_path: Path) -> None:
    script = _run_block(_jobs()["github-release"], STEP_PLAIN)
    tag = f"v{engineering_corpus.__version__}"
    ran, output = _step(tmp_path, script, tag)
    assert ran.returncode == 0, ran.stderr
    assert output == "present=false\n"
    assert f"::notice::{tag} is not a plain release" in ran.stdout


@pytest.mark.parametrize("tag", ["v0.1.0rc1", "v0.1.0-rc.1", "v1.2", "v1.2.3.4", "v1.2.3-beta"])
def test_a_tag_that_is_not_a_plain_release_ends_the_job_green_with_a_notice_and_no_release(
    tmp_path: Path, tag: str
) -> None:
    script = _run_block(_jobs()["github-release"], STEP_PLAIN)
    ran, output = _step(tmp_path, script, tag)
    assert ran.returncode == 0, ran.stderr
    assert output == "present=false\n"
    assert f"::notice::{tag} is not a plain release" in ran.stdout


def test_a_tag_that_is_not_the_engine_version_fails_the_job(tmp_path: Path) -> None:
    script = _run_block(_jobs()["github-release"], STEP_PLAIN)
    ran, output = _step(tmp_path, script, "v9.9.9")
    assert ran.returncode != 0
    assert "present=true" not in output
    assert f"::error::the tag is v9.9.9 but Cargo.toml says {engineering_corpus.__version__}" in ran.stdout


STEP_DRAFT = "Draft the release from the CHANGELOG"
RECORD = 'printf "%s\\n" "$*" >> "{log}"'


def _repo_with_changelog(tmp_path: Path, changelog: str) -> Path:
    """A checkout of what the draft step reads: the script and a CHANGELOG."""
    repo = tmp_path / "repo"
    (repo / ".github" / "scripts").mkdir(parents=True)
    shutil.copy(CHANGELOG_SCRIPT, repo / ".github" / "scripts" / "changelog-section.sh")
    (repo / "CHANGELOG.md").write_text(changelog, encoding="utf-8")
    return repo


def test_the_draft_gets_the_changelog_section_as_its_notes_and_is_a_draft_of_that_tag(tmp_path: Path) -> None:
    script = _run_block(_jobs()["github-release"], STEP_DRAFT)
    log = tmp_path / "gh.txt"
    # `gh release view` fails: the tag has no release yet.
    gh = RECORD.format(log=log) + '\n[ "$1 $2" != "release view" ]'
    ran, _ = _step(tmp_path, script, "v0.1.0", {"gh": gh}, cwd=_repo_with_changelog(tmp_path, CHANGELOG))
    assert ran.returncode == 0, ran.stderr
    assert log.read_text(encoding="utf-8").splitlines() == [
        "release view v0.1.0",
        f"release create v0.1.0 --draft --verify-tag --title v0.1.0 --notes-file {tmp_path}/notes.md",
    ]
    assert (tmp_path / "notes.md").read_text(encoding="utf-8") == "Index format: 1\n\n- One.\n"


def test_a_release_that_already_exists_is_left_alone(tmp_path: Path) -> None:
    script = _run_block(_jobs()["github-release"], STEP_DRAFT)
    log = tmp_path / "gh.txt"
    ran, _ = _step(
        tmp_path, script, "v0.1.0", {"gh": RECORD.format(log=log)}, cwd=_repo_with_changelog(tmp_path, CHANGELOG)
    )
    assert ran.returncode == 0, ran.stderr
    assert log.read_text(encoding="utf-8").splitlines() == ["release view v0.1.0"]
    assert "::notice::v0.1.0 already has a release" in ran.stdout


def test_a_tag_with_no_changelog_section_still_gets_a_draft_with_a_warning(tmp_path: Path) -> None:
    script = _run_block(_jobs()["github-release"], STEP_DRAFT)
    log = tmp_path / "gh.txt"
    gh = RECORD.format(log=log) + '\n[ "$1 $2" != "release view" ]'
    ran, _ = _step(tmp_path, script, "v0.3.0", {"gh": gh}, cwd=_repo_with_changelog(tmp_path, CHANGELOG))
    assert ran.returncode == 0, ran.stderr
    assert (
        "::warning::" in ran.stdout and "no notes for 0.3.0" not in ran.stdout
    )  # the script's own error is not the notice
    assert log.read_text(encoding="utf-8").splitlines()[-1].startswith("release create v0.3.0 --draft --verify-tag")
    assert "CHANGELOG.md" in (tmp_path / "notes.md").read_text(encoding="utf-8")


STEP_ATTACH = "Attach it to the release"


def test_the_formula_is_attached_to_the_draft_and_clobbers_an_earlier_upload(tmp_path: Path) -> None:
    script = _run_block(_jobs()["homebrew-formula"], STEP_ATTACH)
    log = tmp_path / "gh.txt"
    ran, _ = _step(tmp_path, script, "v0.1.0", {"gh": RECORD.format(log=log)})
    assert ran.returncode == 0, ran.stderr
    assert log.read_text(encoding="utf-8").splitlines() == ["release upload v0.1.0 engineering-corpus.rb --clobber"]


def test_the_formula_job_fails_loudly_when_the_release_is_missing(tmp_path: Path) -> None:
    script = _run_block(_jobs()["homebrew-formula"], STEP_ATTACH)
    ran, _ = _step(tmp_path, script, "v0.1.0", {"gh": 'echo "release not found" >&2; exit 1'})
    assert ran.returncode != 0


def test_the_desktop_bundle_is_built_and_attached_to_the_draft_after_pypi_and_the_release() -> None:
    # The bundle pins `engineering-corpus==<version>`, so PyPI must have that version before anyone installs it.
    job = _jobs()["mcpb-bundle"]
    assert _needs(job) == {"publish-pypi", "github-release"}
    assert "startsWith(github.ref, 'refs/tags/v')" in job and "needs.publish-pypi.result == 'success'" in job
    assert "needs.github-release.result == 'success'" in job and "needs.github-release.outputs.plain == 'true'" in job
    assert 'python3 packaging/mcpb/build.py --out "$RUNNER_TEMP/bundle"' in job
    bundle = '"$RUNNER_TEMP/bundle/engineering-corpus-${GITHUB_REF_NAME#v}.mcpb"'
    upload = f'gh release upload "$GITHUB_REF_NAME" {bundle} --clobber'
    assert upload in job
    assert "gh release create" not in job and "id-token" not in job


@pytest.mark.parametrize(
    "name, variable", [("homebrew-formula", "ATTACH_HOMEBREW_FORMULA"), ("mcpb-bundle", "ATTACH_MCPB_BUNDLE")]
)
def test_the_formula_and_the_bundle_are_attached_only_when_their_variable_is_true_and_nothing_waits_for_them(
    name: str, variable: str
) -> None:
    # Neither is part of the first release: a tag run attaches them only after the PM or the owner sets the variable.
    jobs = _jobs()
    condition = re.search(r"^    if: (.*)$", jobs[name], flags=re.MULTILINE)
    assert condition is not None
    assert f"vars.{variable} == 'true'" in condition.group(1)
    waiting = [other for other, text in jobs.items() if "\n    needs: [" in text and name in _needs(text)]
    assert waiting == [], f"{waiting} wait for {name}, which is skipped unless {variable} is true"


STEP_BUNDLE = "Build the bundle"


def test_the_build_step_makes_the_archive_and_puts_its_checksum_in_the_run_summary(tmp_path: Path) -> None:
    script = _run_block(_jobs()["mcpb-bundle"], STEP_BUNDLE)
    ran, _ = _step(tmp_path, script, f"v{engineering_corpus.__version__}")
    assert ran.returncode == 0, ran.stderr
    archive = tmp_path / "bundle" / f"engineering-corpus-{engineering_corpus.__version__}.mcpb"
    checksum = f"{hashlib.sha256(archive.read_bytes()).hexdigest()}  {archive.name}"
    assert checksum in (tmp_path / "summary.md").read_text(encoding="utf-8")
    assert ran.stdout.strip() == checksum


def test_the_bundle_is_attached_to_the_draft_and_clobbers_an_earlier_upload(tmp_path: Path) -> None:
    script = _run_block(_jobs()["mcpb-bundle"], "Attach it to the release")
    log = tmp_path / "gh.txt"
    ran, _ = _step(tmp_path, script, "v0.1.0", {"gh": RECORD.format(log=log)})
    assert ran.returncode == 0, ran.stderr
    assert log.read_text(encoding="utf-8").splitlines() == [
        f"release upload v0.1.0 {tmp_path}/bundle/engineering-corpus-0.1.0.mcpb --clobber"
    ]


def test_the_bundle_job_fails_loudly_when_the_release_is_missing(tmp_path: Path) -> None:
    script = _run_block(_jobs()["mcpb-bundle"], "Attach it to the release")
    ran, _ = _step(tmp_path, script, "v0.1.0", {"gh": 'echo "release not found" >&2; exit 1'})
    assert ran.returncode != 0


STEP_PROTOC = "Install protoc"
NO_UNZIP = shutil.which("unzip") is None


def _protoc_step(tmp_path: Path, expected: str | None = None) -> subprocess.CompletedProcess[str]:
    """Runs the "Install protoc" step's shell for real, with a stand-in `curl` that hands it a small zip: the checksum
    tool is whatever this machine has, as on a runner. `expected` is the checksum the matrix would pin."""
    fixture = tmp_path / "fixture.zip"
    with zipfile.ZipFile(fixture, "w") as archive:
        archive.writestr("bin/protoc", "#!/bin/sh\n")
    digest = expected or hashlib.sha256(fixture.read_bytes()).hexdigest()
    env = f"export PLATFORM=osx-aarch_64 PROTOC_VERSION=36.2 SHA256={digest} GITHUB_ENV={tmp_path / 'github.env'}\n"
    curl = 'while [ $# -gt 0 ]; do if [ "$1" = -o ]; then out="$2"; fi; shift; done; cp "{fixture}" "$out"'
    script = _run_block(_jobs()["wheel"], STEP_PROTOC)
    ran, _ = _step(tmp_path, env + script, "v0.1.0", {"curl": curl.format(fixture=fixture)})
    return ran


def test_the_protoc_step_checks_the_download_with_the_tools_every_runner_has(tmp_path: Path) -> None:
    # macOS 15 ships a BSD `sha256sum`, so `command -v sha256sum` is true there, and that one rejects `--check` and a
    # checksum on stdin (run 44281383721: "usage: sha256sum [-bctwz] [files ...]"); GNU's on Windows takes both.
    code = "\n".join(
        line for line in _run_block(_jobs()["wheel"], STEP_PROTOC).splitlines() if not line.startswith("#")
    )
    assert not re.search(r"\|\s*(?:sha256sum|shasum)\b", code), "a checksum piped in is refused by BSD sha256sum"
    assert "--check" not in code, "BSD sha256sum has no --check"


@pytest.mark.skipif(NO_UNZIP, reason="unzip is not installed")
def test_the_protoc_step_accepts_the_pinned_checksum_and_exports_the_binary(tmp_path: Path) -> None:
    ran = _protoc_step(tmp_path)
    assert ran.returncode == 0, ran.stderr
    assert (tmp_path / "github.env").read_text(encoding="utf-8") == f"PROTOC={tmp_path}/protoc/bin/protoc\n"


@pytest.mark.skipif(NO_UNZIP, reason="unzip is not installed")
def test_the_protoc_step_refuses_a_download_that_is_not_the_pinned_one(tmp_path: Path) -> None:
    ran = _protoc_step(tmp_path, expected="0" * 64)
    assert ran.returncode != 0
    # The checksum comes before anything is unpacked or put on the PATH of later steps.
    assert not (tmp_path / "protoc").exists() and not (tmp_path / "github.env").exists()
    assert "usage:" not in ran.stderr, "the checker was misused, so the mismatch was never really tested"


STEP_WAIT = "Wait until PyPI and GHCR serve what the registry reads"
NO_JQ = shutil.which("jq") is None
MARKER = "mcp-name: com.engineeringcorpus/engineering-corpus"
# What the stand-in `curl` answers: PyPI's JSON page of the version after `pypi_lag` refusals (a new release takes a
# moment to appear, which the registry's own error says), and GHCR's anonymous token and manifest after `ghcr_lag`
# refusals (a new package is private until its owner makes it public, and the registry reads it without a login).
CURL_STAND_IN = """
url=""; for arg in "$@"; do url="$arg"; done
count() { n=$(cat "STATE/$1" 2>/dev/null || echo 0); n=$((n + 1)); echo "$n" > "STATE/$1"; echo "$n"; }
case "$url" in
  https://pypi.org/pypi/engineering-corpus/0.1.0/json)
    n=$(count pypi); [ "$n" -le PYPI_LAG ] && exit 22; printf '%s' 'PYPI_BODY' ;;
  https://ghcr.io/token?scope=repository:ymcbzrgn/engineering-corpus:pull) printf '%s' '{"token":"anonymous"}' ;;
  https://ghcr.io/v2/ymcbzrgn/engineering-corpus/manifests/0.1.0)
    n=$(count ghcr); [ "$n" -le GHCR_LAG ] && exit 22; : ;;
  *) echo "unexpected request: $url" >&2; exit 99 ;;
esac
"""


def _wait_step(
    tmp_path: Path, pypi_lag: int = 0, ghcr_lag: int = 0, description: str = MARKER
) -> tuple[subprocess.CompletedProcess[str], Path]:
    """Runs the registry job's waiting step for the tag v0.1.0 with stand-ins for `curl` and `sleep`."""
    state = tmp_path / "state"
    state.mkdir()
    body = json.dumps({"info": {"version": "0.1.0", "description": f"# Engineering Corpus\n\n<!-- {description} -->"}})
    curl = (
        CURL_STAND_IN.replace("STATE", str(state))
        .replace("PYPI_LAG", str(pypi_lag))
        .replace("GHCR_LAG", str(ghcr_lag))
        .replace("PYPI_BODY", body)
    )
    sleeps = f'echo "$1" >> "{state}/sleeps"'
    script = _run_block(_jobs()["registry"], STEP_WAIT)
    ran, _ = _step(tmp_path, script, "v0.1.0", {"curl": curl, "sleep": sleeps})
    return ran, state


def _slept(state: Path) -> list[str]:
    log = state / "sleeps"
    return log.read_text(encoding="utf-8").split() if log.is_file() else []


def test_the_registry_job_waits_for_what_the_registry_reads_before_it_publishes() -> None:
    job = _jobs()["registry"]
    steps = re.findall(r"^      - name: (.*)$", job, flags=re.MULTILINE)
    assert (
        steps.index(STEP_WAIT)
        < steps.index("Install mcp-publisher")
        < steps.index("Log in with the DNS key and publish")
    )
    assert f"- name: {STEP_WAIT}\n        if: steps.key.outputs.present == 'true'" in job
    # The wait is up to 5 minutes for PyPI and 30 for a person to make the package public, so the job's limit allows it.
    limit = re.search(r"timeout-minutes: (\d+)", job)
    assert limit is not None and int(limit.group(1)) >= 45


@pytest.mark.skipif(NO_JQ, reason="jq is not installed")
def test_the_wait_passes_at_once_when_pypi_and_the_image_are_there(tmp_path: Path) -> None:
    ran, state = _wait_step(tmp_path)
    assert ran.returncode == 0, ran.stderr
    assert _slept(state) == []


@pytest.mark.skipif(NO_JQ, reason="jq is not installed")
def test_the_wait_rides_out_pypis_delay_and_a_package_that_is_made_public_late(tmp_path: Path) -> None:
    ran, state = _wait_step(tmp_path, pypi_lag=3, ghcr_lag=5)
    assert ran.returncode == 0, ran.stderr
    assert len(_slept(state)) == 3 + 5
    assert (state / "pypi").read_text(encoding="utf-8").strip() == "4"


@pytest.mark.skipif(NO_JQ, reason="jq is not installed")
def test_the_wait_gives_up_on_an_image_that_stays_private_and_says_how_to_make_it_public(tmp_path: Path) -> None:
    ran, state = _wait_step(tmp_path, ghcr_lag=10**6)
    assert ran.returncode != 0
    out = ran.stdout + ran.stderr
    assert "::error::" in out and "Change visibility" in out and "ghcr.io/ymcbzrgn/engineering-corpus:0.1.0" in out
    # Bounded: 30 minutes at 30 seconds, not for ever.
    assert len(_slept(state)) <= 60


@pytest.mark.skipif(NO_JQ, reason="jq is not installed")
def test_the_wait_refuses_a_pypi_page_without_the_ownership_marker(tmp_path: Path) -> None:
    ran, state = _wait_step(tmp_path, description="mcp-name: com.example/other")
    assert ran.returncode != 0
    assert "mcp-name: com.engineeringcorpus/engineering-corpus" in ran.stdout + ran.stderr
    assert not (state / "ghcr").exists(), "the image is not asked about before PyPI says yes"


@pytest.mark.parametrize("step", [STEP_WAIT, "Install mcp-publisher"])
def test_every_download_of_the_registry_job_has_a_time_limit_so_a_stalled_connection_cannot_use_its_45_minutes(
    step: str,
) -> None:
    # A `curl` with no limit waits for ever on a connection that accepts and never answers: the loop never reaches its
    # own `::error::` and the job is cancelled at the timeout, with publish never run (shown on 2026-11-18 with a local
    # server that accepts the connection and never answers).
    calls = [line for line in _run_block(_jobs()["registry"], step).splitlines() if "curl " in line]
    assert calls, step
    assert all("--connect-timeout" in line and "--max-time" in line for line in calls), calls


def test_the_wait_checks_what_server_json_names() -> None:
    # The step's literals are written out in the shell, so a rename in server.json must not leave the wait watching
    # the old package: the server name, the image's repository path and the PyPI project.
    script = _run_block(_jobs()["registry"], STEP_WAIT)
    server = json.loads((ROOT / "server.json").read_text(encoding="utf-8"))
    [image] = [p for p in server["packages"] if p["registryType"] == "oci"]
    [wheel] = [p for p in server["packages"] if p["registryType"] == "pypi"]
    path = image["identifier"].removeprefix("ghcr.io/").rsplit(":", 1)[0]
    assert f'name="{server["name"]}"' in script
    assert f'path="{path}"' in script
    assert f"https://pypi.org/pypi/{wheel['identifier']}/$version/json" in script


def _latest_labels(workflow: str) -> list[str]:
    """The `-latest` runner labels of a workflow: in `runs-on:` lines and in the JSON of the plan job's wheel matrix."""
    return re.findall(r"runs-on: *(\S*-latest)\b", workflow) + re.findall(r'"runner": *"(\S*?-latest)"', workflow)


def test_the_latest_label_check_also_reads_the_wheel_matrix() -> None:
    # The matrix is JSON in the plan job and reaches `runs-on` as `${{ matrix.runner }}`, which is how `macos-14`
    # was retired under us without a `runs-on:` line naming it.
    matrix = """macos='{"name":"macos-arm64","runner":"macos-latest","target":"aarch64-apple-darwin"}'"""
    assert _latest_labels(matrix) == ["macos-latest"]
    assert _latest_labels("    runs-on: ubuntu-latest\n") == ["ubuntu-latest"]
    assert _latest_labels("    runs-on: ubuntu-24.04\n") == []


def test_no_workflow_runs_on_a_latest_label_because_the_image_behind_it_changes_in_release_week() -> None:
    # `ubuntu-latest` moved to Ubuntu 26.04 under us on 2026-11-18 (https://github.com/actions/runner-images/issues/14748:
    # rolled out from 2026-10-19 to 2026-11-19; CI's runs of that day were on 26.04.1), as `macos-14` was retired under
    # us (run 44268987473). Every job names its image, so the next move is a change we make.
    for workflow in sorted((ROOT / ".github" / "workflows").glob("*.yml")):
        latest = _latest_labels(workflow.read_text(encoding="utf-8"))
        assert latest == [], f"{workflow.name} runs on {latest}"


# The install a user would type, run against what TestPyPI serves for the file this run published. `skip-existing` keeps
# an older file of the same name and stays green: the job then installs that file and says so (a warning and the
# `T3-RECORD` line), because a file name is never taken twice and waiting will not change it. An unpinned command
# resolves the PyPI placeholder whenever the version is a pre-release or has no wheel for the platform, and a dependency
# could come from TestPyPI: the job fails the run for each. Its steps are run here with stand-ins for `curl`, `uvx` and
# `uv`, as the registry job's wait is.
T3_WAIT = "Wait until TestPyPI serves the wheel this run built"
T3_RUN = "Run the command a user types, pinned to this version"
T3_CLOSURE = "No dependency came from TestPyPI"
T3_FLAGS = (
    "--default-index https://test.pypi.org/simple/ --index https://pypi.org/simple/ --index-strategy unsafe-best-match"
)
T3_DEMO_OK = (
    "$ corpus search 'verify an HMAC signature'\n"
    "1.000  github.com/pallets/itsdangerous  src/itsdangerous/signer.py:1-60  [P]\n"
    "$ corpus search 'walk a directory tree up to a maximum depth'\n"
    "0.951  github.com/burntsushi/walkdir  src/lib.rs:551-610  [P]\n"
)
T3_WHEEL = _wheel("0.1.0", "manylinux_2_28_x86_64")


def test_the_testpypi_install_is_checked_after_the_publish_on_manual_runs_and_nothing_waits_for_it() -> None:
    jobs = _jobs()
    job = jobs["t3"]
    assert "needs: [wheel, publish-testpypi]" in job
    # A tag run has no `publish-testpypi`, so the check is skipped there; a manual run checks what it published.
    assert "github.event_name == 'workflow_dispatch'" in job and "needs.publish-testpypi.result == 'success'" in job
    assert "runs-on: ubuntu-24.04" in job and "timeout-minutes: 30" in job
    assert "name: install from TestPyPI (T3)\n" in job  # the release runbook and the launch notes quote the check by it
    # A fresh runner and an empty cache are part of the check, on the wheel of the platform the check runs on.
    assert "enable-cache: false" in job and "name: wheel-linux-x86_64" in job
    # ... which the wheel job really uploads: its artifacts are `wheel-<matrix name>`, and the Linux entry is named so.
    linux = re.search(r"linux='(\{[^']*\})'", WORKFLOW)
    assert linux is not None and json.loads(linux.group(1))["name"] == "linux-x86_64"
    assert "name: wheel-${{ matrix.name }}" in _jobs()["wheel"]
    # It reads nothing secret and mints no token, and no job (so no publish) waits for it.
    assert "id-token" not in job and "secrets." not in job and "permissions" not in job
    for name, text in jobs.items():
        needs = re.search(r"^    needs: \[([^\]]*)\]$", text, flags=re.MULTILINE)
        assert needs is None or "t3" not in {part.strip() for part in needs.group(1).split(",")}, name


def test_the_testpypi_install_runs_the_literal_command_pinned_to_the_version_that_was_published() -> None:
    job = _jobs()["t3"]
    script = _run_block(job, T3_RUN) + _run_block(job, T3_CLOSURE)
    assert f"flags=({T3_FLAGS})" in script
    assert script.count('"engineering-corpus==$VERSION"') >= 3  # --version, demo and the closure: never the bare name
    assert "uvx engineering-corpus " not in script
    assert 'sha256sum "$wheel"' in _run_block(job, T3_WAIT)  # the served file is the built one, byte for byte


def _t3_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, version: str = "0.1.0") -> None:
    monkeypatch.setenv("GITHUB_ENV", str(tmp_path / "github.env"))
    monkeypatch.setenv("VERSION", version)
    # What setup-uv leaves on the runner: no UV_CACHE_DIR (it exports one only when its cache is on or a cache
    # directory is configured), and a default cache that its own `uv python find` has already filled
    # (src/setup-uv.ts:61 and :109 of v10.3.3, which runs whatever `enable-cache` says). The first run of this job
    # failed on that (run 44502032224).
    monkeypatch.delenv("UV_CACHE_DIR", raising=False)
    home = tmp_path / "home"
    (home / ".cache" / "uv" / "interpreter-v4").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("HOME", str(home))


# Stand-ins. `sha256sum` prints GNU's `<hash>  <file>` whatever the machine has (macOS ships a BSD one that does not).
T3_SHA256SUM = (
    "python3 -c 'import hashlib, sys; "
    'print(hashlib.sha256(open(sys.argv[1], "rb").read()).hexdigest() + "  " + sys.argv[1])\' "$1"'
)
T3_SLEEP = 'echo "$1" >> "$RUNNER_TEMP/sleeps"'


def _t3_wait(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, served: str | None, lag: int = 0
) -> subprocess.CompletedProcess[str]:
    """The wait step with a TestPyPI that answers `served` (a sha256 for the wheel's name, or no file), after `lag`
    answers that fail."""
    _t3_env(monkeypatch, tmp_path)
    (tmp_path / "wheel").mkdir()
    (tmp_path / "wheel" / T3_WHEEL).write_bytes(b"PK the wheel this run built")
    files = [] if served is None else [{"filename": T3_WHEEL, "hashes": {"sha256": served}}]
    page = json.dumps({"files": files})
    curl = (
        f'n=$(cat "$RUNNER_TEMP/n" 2>/dev/null || echo 0); n=$((n + 1)); echo $n > "$RUNNER_TEMP/n"; '
        f"[ $n -le {lag} ] && exit 22; "
        'echo "$*" >> "$RUNNER_TEMP/curl-calls"; for arg in "$@"; do url="$arg"; done; '
        '[ "$url" = https://test.pypi.org/simple/engineering-corpus/ ] || { echo "bad: $url" >&2; exit 99; }; '
        f"printf '%s' '{page}'"
    )
    stubs = {"curl": curl, "sleep": T3_SLEEP, "sha256sum": T3_SHA256SUM}
    return _step(tmp_path, _run_block(_jobs()["t3"], T3_WAIT), "", stubs, cwd=tmp_path)[0]


# The one line the wait prints in every outcome, for whoever reads the log (o45 reads it): the file's name, the digest
# of the wheel this run built, and the digest of what the simple index serves under that name, or `none`.
T3_RECORD = re.compile(
    r"^T3-RECORD file=(\S+) built_sha256=([0-9a-f]{64}) served_sha256=([0-9a-f]{64}|none)$", re.MULTILINE
)


def _t3_record(ran: subprocess.CompletedProcess[str]) -> tuple[str, str, str]:
    found = T3_RECORD.findall(ran.stdout)
    assert len(found) == 1, ran.stdout
    return found[0]


def _built_digest() -> str:
    return hashlib.sha256(b"PK the wheel this run built").hexdigest()


def test_the_wait_passes_when_testpypi_serves_the_file_this_run_built_and_hands_the_version_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran = _t3_wait(tmp_path, monkeypatch, _built_digest())
    assert ran.returncode == 0, ran.stderr
    assert f"TestPyPI serves {T3_WHEEL}, sha256 {_built_digest()}" in ran.stdout
    assert _t3_record(ran) == (T3_WHEEL, _built_digest(), _built_digest())
    assert (tmp_path / "github.env").read_text(encoding="utf-8") == "VERSION=0.1.0\n"  # read from the file name
    # The simple index is what `uvx --default-index .../simple/` resolves through, and it can lag the project's JSON.
    asked = (tmp_path / "curl-calls").read_text(encoding="utf-8")
    assert "-H Accept: application/vnd.pypi.simple.v1+json https://test.pypi.org/simple/engineering-corpus/" in asked


def test_the_wait_rides_out_the_index_lag_and_fails_only_for_a_name_that_is_not_on_the_index_at_all(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran = _t3_wait(tmp_path, monkeypatch, _built_digest(), lag=3)
    assert ran.returncode == 0, ran.stderr
    assert (tmp_path / "sleeps").read_text(encoding="utf-8").split() == ["30"] * 3
    gone = tmp_path / "gone"
    gone.mkdir()
    refused = _t3_wait(gone, monkeypatch, None)  # the upload failed, or the index is more than five minutes behind
    assert refused.returncode == 1
    assert "::error::TestPyPI does not serve the wheel this run built" in refused.stdout
    assert len((gone / "sleeps").read_text(encoding="utf-8").split()) == 10  # ten tries, thirty seconds apart
    assert _t3_record(refused) == (T3_WHEEL, _built_digest(), "none")


def test_the_wait_goes_on_with_a_file_of_the_same_name_from_an_earlier_run_and_says_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # `skip-existing` kept an earlier run's file of this name. A file name is never taken twice, so waiting changes
    # nothing: the next step installs what the index serves, and the log says which file that is.
    earlier = "0" * 64
    ran = _t3_wait(tmp_path, monkeypatch, earlier)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert not (tmp_path / "sleeps").exists()
    assert _t3_record(ran) == (T3_WHEEL, _built_digest(), earlier)
    warning = next(line for line in ran.stdout.splitlines() if line.startswith("::warning::"))
    assert "served file is from an earlier run" in warning and earlier in warning and _built_digest() in warning
    assert ran.stdout.index("T3-RECORD") < ran.stdout.index("::warning::")  # the record comes first
    # the next steps still get the version
    assert (tmp_path / "github.env").read_text(encoding="utf-8") == "VERSION=0.1.0\n"


def _t3_cache(tmp_path: Path) -> Path:
    """The cache directory the literal-command step makes its own (RUNNER_TEMP is `tmp_path` in these runs)."""
    return tmp_path / "t3-uv-cache"


def _t3_run(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    version: str = "0.1.0",
    shown: str | None = None,
    demo: str = T3_DEMO_OK,
    cache_file: bool = False,
    inherited_cache: bool = False,
) -> tuple[subprocess.CompletedProcess[str], Path]:
    """The literal-command step with a `uvx` that records its arguments and the cache it was given (and whether that
    cache was empty), prints `shown` for `--version` and `demo` for the demo."""
    _t3_env(monkeypatch, tmp_path, version)
    if cache_file:  # a warm cache in the directory the step makes its own
        (_t3_cache(tmp_path) / "wheels-v5").mkdir(parents=True)
    if inherited_cache:  # a UV_CACHE_DIR from the runner's environment that the step must not trust
        (tmp_path / "inherited" / "wheels-v5").mkdir(parents=True)
        monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "inherited"))
    expected = version.replace(".dev", "-dev.")
    (tmp_path / "demo.txt").write_text(demo, encoding="utf-8")
    uvx = (
        'echo "$*" >> "$RUNNER_TEMP/uvx-calls"; '
        'echo "$UV_CACHE_DIR $(ls -A "$UV_CACHE_DIR" 2>/dev/null | wc -l | tr -d " ")" >> "$RUNNER_TEMP/uvx-cache"; '
        f'case "$*" in *--version) echo "{shown or f"engineering-corpus {expected}"}" ;; '
        '*demo) cat "$RUNNER_TEMP/demo.txt" ;; esac'
    )
    ran = _step(tmp_path, _run_block(_jobs()["t3"], T3_RUN), "", {"uvx": uvx}, cwd=tmp_path)[0]
    return ran, tmp_path / "uvx-calls"


@pytest.mark.parametrize(("version", "printed"), [("0.1.0", "0.1.0"), ("0.1.0.dev1", "0.1.0-dev.1")])
def test_the_literal_command_runs_pinned_to_the_published_version_with_testpypi_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, version: str, printed: str
) -> None:
    ran, calls = _t3_run(tmp_path, monkeypatch, version)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert f"engineering-corpus {printed}" in ran.stdout  # PEP 440's 0.1.0.dev1 is cargo's 0.1.0-dev.1
    assert calls.read_text(encoding="utf-8").splitlines() == [
        f"{T3_FLAGS} engineering-corpus=={version} --version",
        f"{T3_FLAGS} engineering-corpus=={version} demo",
    ]


def test_the_literal_command_fails_on_a_program_that_is_not_the_published_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran, _ = _t3_run(tmp_path, monkeypatch, shown="engineering-corpus 0.0.1")  # the PyPI placeholder won the resolution
    assert ran.returncode == 1
    assert "uvx ran 'engineering-corpus 0.0.1', not engineering-corpus 0.1.0" in ran.stdout


def test_the_literal_command_fails_when_the_cache_was_not_empty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran, calls = _t3_run(tmp_path, monkeypatch, cache_file=True)
    assert ran.returncode == 1
    assert "is not empty" in ran.stdout and not calls.exists()  # nothing ran on a warm cache


def test_the_literal_command_gets_a_cache_of_its_own_because_setup_uv_has_filled_the_default_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The first run of this job failed on its own guard before uvx ran: the default cache was not empty (44502032224).
    ran, calls = _t3_run(tmp_path, monkeypatch)  # `_t3_env` leaves ~/.cache/uv as setup-uv does, and no UV_CACHE_DIR
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert len(calls.read_text(encoding="utf-8").splitlines()) == 2
    own = _t3_cache(tmp_path)
    assert (tmp_path / "uvx-cache").read_text(encoding="utf-8").splitlines() == [f"{own} 0"] * 2  # empty, both times


def test_the_literal_command_does_not_trust_a_cache_directory_it_inherited(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran, _ = _t3_run(tmp_path, monkeypatch, inherited_cache=True)  # a UV_CACHE_DIR that already holds a wheel
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert (tmp_path / "uvx-cache").read_text(encoding="utf-8").splitlines() == [f"{_t3_cache(tmp_path)} 0"] * 2


def test_the_testpypi_install_pins_uv_and_sets_the_cache_directory_after_setup_uv_ran() -> None:
    job = _jobs()["t3"]
    # The job has no checkout for setup-uv to read a version from, so without a pin it takes the latest uv: an unpinned
    # tool makes the check a different test every day.
    setup = re.search(r"- uses: astral-sh/setup-uv@\S+\n        with:\n((?:          [^\n]*\n)+)", job)
    assert setup is not None
    assert re.search(r'^          version: "\d+\.\d+\.\d+"$', setup.group(1), re.MULTILINE)
    # A job-level `env:` would hand setup-uv's own `uv python find` the directory to fill: the variable belongs to the
    # step that runs the command, after setup-uv.
    assert not re.search(r"^    env:", job, re.MULTILINE) and "UV_CACHE_DIR" not in setup.group(0)
    assert 'export UV_CACHE_DIR="$RUNNER_TEMP/t3-uv-cache"' in _run_block(job, T3_RUN)


@pytest.mark.parametrize(
    ("demo", "why"),
    [
        ("engineering-corpus is not out yet: this is the placeholder\n" + T3_DEMO_OK, "the PyPI placeholder"),
        (T3_DEMO_OK.replace("src/lib.rs", "src/other.rs"), None),
        (T3_DEMO_OK.replace("signer.py", "other.py"), None),
    ],
)
def test_the_literal_command_fails_on_a_demo_that_is_the_placeholder_or_misses_a_sample_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, demo: str, why: str | None
) -> None:
    ran, _ = _t3_run(tmp_path, monkeypatch, demo=demo)
    assert ran.returncode == 1
    assert why is None or why in ran.stdout


def _t3_closure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, closure: str
) -> tuple[subprocess.CompletedProcess[str], Path]:
    _t3_env(monkeypatch, tmp_path)
    (tmp_path / "closure.fixture").write_text(closure, encoding="utf-8")
    uv = 'echo "$*" >> "$RUNNER_TEMP/uv-calls"; cat "$RUNNER_TEMP/closure.fixture"'
    ran = _step(tmp_path, _run_block(_jobs()["t3"], T3_CLOSURE), "", {"uv": uv}, cwd=tmp_path)[0]
    return ran, tmp_path / "uv-calls"


T3_CLOSURE_OK = (
    "engineering-corpus==0.1.0\n    # via -r -\n    # from https://test.pypi.org/simple/\n"
    "idna==3.11\n    # from https://pypi.org/simple/\n"
)


def test_the_closure_check_passes_when_only_the_engine_itself_comes_from_testpypi(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ran, calls = _t3_closure(tmp_path, monkeypatch, T3_CLOSURE_OK)
    assert ran.returncode == 0, ran.stdout + ran.stderr
    assert calls.read_text(encoding="utf-8").strip() == f"pip compile - --emit-index-annotation {T3_FLAGS}"


def test_the_closure_check_fails_for_a_dependency_that_came_from_testpypi(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad = T3_CLOSURE_OK.replace(
        "idna==3.11\n    # from https://pypi.org/simple/", "idna==3.11\n    # from https://test.pypi.org/simple/"
    )
    ran, _ = _t3_closure(tmp_path, monkeypatch, bad)
    assert ran.returncode == 1
    assert "::error::idna==3.11 came from TestPyPI" in ran.stdout
