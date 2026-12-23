"""The comment-aware reading of a ``run:`` script the cross-check pins share
(issue #10318): the reader itself, and the ci.yml pins that read through it,
each held to the comment-only escape on the real workflow."""

from __future__ import annotations

import pytest
import yaml

import test_ci_native_rule_id_snapshot_node as snapshot_pin
import test_ci_pdk_provisioning as provisioning
from helpers.ci_run_scripts import node_only_in_a_comment, pytest_node_ids

NODE = "tests/b.py::test_dropped"

#: ci.yml's shape: the continuation lines sit two spaces deeper than the
#: ``uv run`` line that starts the command.
WORKFLOW = """\
jobs:
  cross-check:
    steps:
      - name: Run the cross-checks
        run: |
          uv run pytest \\
            tests/a.py \\
            tests/b.py::test_kept \\
            tests/b.py::test_dropped \\
            -v -rs \\
            | tee pytest.log
"""


def _run(workflow: str) -> str:
    return yaml.safe_load(workflow)["jobs"]["cross-check"]["steps"][0]["run"]


def test_pytest_node_ids_ignore_shell_comments():
    """Each commented form of issue #10318: a standalone ``#`` line inside
    the backslash-continued command, and a ``#`` note after an argument."""
    script = (
        "uv run pytest \\\n"
        "  # tests/a.py::test_commented_line \\\n"
        "  tests/a.py::test_kept \\\n"
        "  tests/b.py::test_kept  # tests/b.py::test_trailing_comment\n"
        "-v -rs\n"
        "   # tests/c.py\n"
        "# tests/d.py::test_whole_line \\\n"
    )
    assert pytest_node_ids(script) == {"tests/a.py::test_kept", "tests/b.py::test_kept"}


def test_pytest_node_ids_keep_a_hash_that_is_not_a_comment():
    """A quote-blind strip would cut the rest of such a line and lose the
    real argument after it."""
    script = (
        'echo "a # b" ${#items[@]} $# a#b && pytest tests/a.py::test_kept\n'
        "echo ' # c'; pytest tests/b.py\n"
        "echo \\# d; pytest tests/c.py\n"
    )
    assert pytest_node_ids(script) == {
        "tests/a.py::test_kept",
        "tests/b.py",
        "tests/c.py",
    }


def test_node_only_in_a_comment_leaves_a_green_command_behind():
    """The escape: the node's line is gone from the command, which otherwise
    reads as before, and a standalone ``#`` line (no trailing backslash to
    break the continuation) names it above the ``uv run``. That parse is
    also the indentation check: a ``run: |`` block whose first line sits
    deeper than its ``uv run`` line no longer loads."""
    before = _run(WORKFLOW)
    after = _run(node_only_in_a_comment(WORKFLOW, NODE))
    lines = after.splitlines()
    assert lines[0].strip() == f"# {NODE}"
    assert lines[1:] == [line for line in before.splitlines() if NODE not in line]
    assert NODE not in pytest_node_ids(after)


def test_snapshot_pin_fails_when_the_node_is_left_only_in_a_shell_comment(
    tmp_path, monkeypatch
):
    """Issue #10318, on the real ci.yml. A node id dropped from the command
    and left in a ``#`` line of the same ``run:`` block: the job stays green
    while the node no longer runs, so the pin has to go red."""
    mutated = tmp_path / "ci.yml"
    mutated.write_text(
        node_only_in_a_comment(
            snapshot_pin.CI_WORKFLOW.read_text(), snapshot_pin.SNAPSHOT_NODE
        )
    )
    monkeypatch.setattr(snapshot_pin, "CI_WORKFLOW", mutated)
    with pytest.raises(AssertionError, match="Add to the"):
        snapshot_pin.test_cross_check_job_selects_the_installed_runset_snapshot_node()


def _provisioning_workflow_with(node: str, tmp_path) -> None:
    """A ``WORKFLOWS`` directory for the provisioning pins holding a ci.yml
    with ``node`` left only in a shell comment."""
    (tmp_path / provisioning.CROSS_CHECK_WORKFLOW).write_text(
        node_only_in_a_comment(
            (provisioning.WORKFLOWS / provisioning.CROSS_CHECK_WORKFLOW).read_text(),
            node,
        )
    )


def test_sibling_oracle_pin_fails_when_a_node_is_left_only_in_a_shell_comment(
    tmp_path, monkeypatch
):
    """Issue #10318, same escape, for the sibling native-oracle pin."""
    _provisioning_workflow_with(
        provisioning.CROSS_CHECK_SIBLING_NATIVE_ORACLES[0], tmp_path
    )
    monkeypatch.setattr(provisioning, "WORKFLOWS", tmp_path)
    with pytest.raises(AssertionError, match="Add to the"):
        provisioning.test_cross_check_job_runs_the_gf180mcu_sibling_native_oracles()


def test_runset_suites_pin_fails_when_a_file_is_left_only_in_a_shell_comment(
    tmp_path, monkeypatch
):
    """Same escape for the runset suites, read through ``_pytest_files``."""
    _provisioning_workflow_with(provisioning.CROSS_CHECK_RUNSET_SUITES[0], tmp_path)
    monkeypatch.setattr(provisioning, "WORKFLOWS", tmp_path)
    with pytest.raises(AssertionError, match="Add to the"):
        provisioning.test_cross_check_job_runs_the_klayout_runset_suites()
