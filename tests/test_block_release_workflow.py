"""The reusable block-release workflow (issue #12407),
``.github/workflows/block-release.yml``: a block repo publishes a tagged
release from a short caller.

The manifest is parsed for what a caller relies on -- it is only callable,
an existing release is refused unless asked for, and no input is spliced
into a script. Its four ``klt release`` steps are then *executed*, in order,
under the shell GitHub runs them with, against the example block repo and a
fake ``gh`` (``tests/helpers/block_release_fixture.py``), so the orchestration is
observed rather than inferred from the YAML.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from helpers.block_release_fixture import (
    BLOCK,
    EXAMPLE,
    REPO_ROOT,
    build_block_repo,
    git,
    install_fake_gh,
)

WORKFLOW = REPO_ROOT / ".github" / "workflows" / "block-release.yml"
DOC = REPO_ROOT / "docs" / "cli" / "release.md"
REPO = "block-owner/example-block"
TAG = "v1.0.0"
#: How GitHub invokes a ``run:`` step on a Linux runner.
SHELL = ["bash", "--noprofile", "--norc", "-eo", "pipefail"]
STEPS = (
    "Pack the release",
    "Check the package",
    "Publish the release",
    "Check the published release",
)


def _workflow() -> dict:
    return yaml.safe_load(WORKFLOW.read_text())


def _steps() -> dict[str, dict]:
    steps = _workflow()["jobs"]["release"]["steps"]
    return {step["name"]: step for step in steps if "name" in step}


def test_the_workflow_is_callable_only_and_needs_no_more_than_it_says():
    workflow = _workflow()
    job = workflow["jobs"]["release"]

    # PyYAML reads the bare key ``on`` as the boolean True.
    assert list(workflow[True]) == ["workflow_call"]
    assert workflow["permissions"] == {"contents": "read"}
    assert job["permissions"] == {"contents": "write"}
    assert job["concurrency"] == {
        "group": "klt-release-${{ github.repository }}-"
        "${{ inputs.tag || github.ref_name }}",
        "cancel-in-progress": False,
    }
    inputs = workflow[True]["workflow_call"]["inputs"]
    assert inputs["replace-existing"]["default"] is False
    assert inputs["publish"]["default"] is True
    required = {name for name, spec in inputs.items() if spec["required"]}
    assert required == {"klt-requirement", "manifest", "layout", "expect-block"}


def test_the_steps_run_pack_check_publish_and_the_published_check_in_order():
    names = [step.get("name") for step in _workflow()["jobs"]["release"]["steps"]]
    positions = [names.index(name) for name in STEPS]
    steps = _steps()

    assert positions == sorted(positions)
    assert "klt release pack " in steps[STEPS[0]]["run"]
    assert "klt release check " in steps[STEPS[1]]["run"]
    assert "klt release publish " in steps[STEPS[2]]["run"]
    assert "--repo" in steps[STEPS[3]]["run"] and "--tag" in steps[STEPS[3]]["run"]
    assert steps[STEPS[2]]["if"] == steps[STEPS[3]]["if"] == "inputs.publish"
    # Replacing is one guarded line, off unless the caller's input is true.
    publish = steps[STEPS[2]]["run"]
    assert publish.count("--replace-existing") == 1
    assert (
        '[[ "$REPLACE_EXISTING" != "true" ]] || args+=(--replace-existing)' in publish
    )
    assert (
        steps[STEPS[2]]["env"]["REPLACE_EXISTING"] == "${{ inputs.replace-existing }}"
    )


def test_no_input_is_spliced_into_a_script():
    for step in _workflow()["jobs"]["release"]["steps"]:
        assert "${{" not in step.get("run", ""), step.get("name")


def test_the_docs_carry_the_caller_workflow_a_block_repo_copies():
    text = DOC.read_text()
    caller = text.split("```yaml", 1)[1].split("```", 1)[0]
    parsed = yaml.safe_load(caller)
    job = parsed["jobs"]["release"]
    inputs = _workflow()[True]["workflow_call"]["inputs"]

    assert job["uses"].startswith(
        "2AMLogic/klayout-tools/.github/workflows/block-release.yml@"
    )
    assert job["permissions"] == {"contents": "write"}
    assert set(job["with"]) <= set(inputs)
    assert {name for name, spec in inputs.items() if spec["required"]} <= set(
        job["with"]
    )


class _Run:
    """The workflow's ``klt release`` steps, run in a block checkout."""

    def __init__(self, repo: Path, tmp_path: Path, monkeypatch) -> None:
        self.repo = repo
        self.package = tmp_path / "runner-temp" / "klt-release"
        bin_dir = tmp_path / "klt-bin"
        bin_dir.mkdir()
        shim = bin_dir / "klt"
        shim.write_text(
            f'#!/bin/bash\nexec "{sys.executable}" -m klayout_tools.cli "$@"\n'
        )
        shim.chmod(0o755)
        monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
        self.env = {
            "TAG_INPUT": "",
            "GITHUB_REF_TYPE": "tag",
            "GITHUB_REF_NAME": TAG,
            "GITHUB_ENV": str(tmp_path / "github_env"),
            "PACKAGE_DIR": str(self.package),
            "RELEASE_TAG": TAG,
            "EXPECT_BLOCK": BLOCK,
            "EXPECT_PDK": "",
            "GITHUB_REPOSITORY": REPO,
            "GH_TOKEN": "unused",
            "MANIFEST": str(EXAMPLE / "manifest.json"),
            "LAYOUT": str(EXAMPLE / "block.gds"),
            "NETLIST": "",
            "EXTRACT_REPORTS": str(EXAMPLE / "extract.json"),
            "TOP": "",
            "PDK": "",
            "PDK_REVISION": "",
            "RENDER_PDK": "sky130",
            "FILL_CELLS": "FILL_* *_fill_cell",
            "FILL_DATATYPES": "4",
            "ASSET_BASE_URL": f"https://github.example/{REPO}/releases/download/{TAG}",
            "REPLACE_EXISTING": "false",
        }

    def step(self, name: str, **overrides: str) -> subprocess.CompletedProcess:
        step = _steps()[name]
        assert set(step.get("env", {})) <= set(self.env), name
        script = self.repo.parent / "step.sh"
        script.write_text(step["run"])
        return subprocess.run(
            [*SHELL, str(script)],
            cwd=self.repo,
            env={**os.environ, **self.env, **overrides},
            capture_output=True,
            text=True,
            check=False,
        )


@pytest.fixture
def run(tmp_path, monkeypatch):
    repo = build_block_repo(tmp_path / "repo")
    return _Run(repo, tmp_path, monkeypatch)


@pytest.mark.parametrize(
    ("ref_type", "ref_name", "tag", "expected"),
    [
        ("branch", "main", "", None),
        ("branch", "main", TAG, TAG),
        ("tag", TAG, "", TAG),
        ("tag", TAG, "v2", "v2"),
        ("branch", "main", "v1\nUNRELATED=value", None),
    ],
)
def test_only_a_tag_ref_or_an_explicit_tag_can_select_the_release(
    run, ref_type, ref_name, tag, expected
):
    job = _workflow()["jobs"]["release"]
    first = job["steps"][0]
    assert first["name"] == "Resolve the release tag"
    assert first["env"]["TAG_INPUT"] == "${{ inputs.tag }}"
    assert "RELEASE_TAG" not in job["env"]
    assert _steps()[STEPS[0]]["env"]["ASSET_BASE_URL"].endswith(
        "/${{ env.RELEASE_TAG }}"
    )
    result = run.step(
        first["name"], GITHUB_REF_TYPE=ref_type, GITHUB_REF_NAME=ref_name, TAG_INPUT=tag
    )
    env_file = Path(run.env["GITHUB_ENV"])
    if expected is None:
        assert result.returncode != 0 and not env_file.exists()
    else:
        assert result.returncode == 0
        assert env_file.read_text() == f"RELEASE_TAG={expected}\n"


def test_the_steps_publish_a_prerelease_that_verifies(run, tmp_path, monkeypatch):
    forge = install_fake_gh(tmp_path, monkeypatch)

    for name in STEPS:
        result = run.step(name)
        assert result.returncode == 0, (name, result.stdout, result.stderr)

    package = {path.name: path.read_bytes() for path in run.package.iterdir()}
    assert forge.assets == package
    assert forge.release["isPrerelease"] is True and forge.release["tagName"] == TAG
    assert (
        f"]({run.env['ASSET_BASE_URL']}/render-overview.png)" in forge.release["notes"]
    )
    created = next(line for line in forge.log if line.startswith("release create"))
    assert f"--target {git(run.repo, 'rev-parse', 'HEAD')}" in created
    assert "status: pass" in result.stdout and f"package: {REPO}@{TAG}" in result.stdout


def test_an_existing_release_fails_the_publish_step_and_is_left_intact(
    run, tmp_path, monkeypatch
):
    forge = install_fake_gh(tmp_path, monkeypatch)
    existing = {"layout.oas": b"the earlier release's layout"}
    forge.seed_release(TAG, git(run.repo, "rev-parse", "HEAD"), existing)
    assert run.step(STEPS[0]).returncode == 0

    refused = run.step(STEPS[2])

    assert refused.returncode == 3 and "reason: release_exists" in refused.stdout
    assert forge.assets == existing
    assert not any(line.startswith("release upload") for line in forge.log)

    replaced = run.step(STEPS[2], REPLACE_EXISTING="true")
    assert replaced.returncode == 0, replaced.stderr
    assert forge.assets == {p.name: p.read_bytes() for p in run.package.iterdir()}
    assert run.step(STEPS[3]).returncode == 0


def test_a_package_for_another_block_fails_the_check_step(run):
    assert run.step(STEPS[0]).returncode == 0

    result = run.step(STEPS[1], EXPECT_BLOCK="another-block")

    assert result.returncode == 3 and "block_mismatch" in result.stdout
