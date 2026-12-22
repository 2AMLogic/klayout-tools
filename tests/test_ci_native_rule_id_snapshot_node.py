"""Static guard for the `native-extraction-cross-check` job's selection of the
gf180mcu rule-id snapshot's installed-runset check (issue #10208).

tests/fixtures/gf180mcu_native_rule_ids.txt is a checked-in snapshot of every
rule id the gf180mcu native runset emits, and the drift test beside it diffs
the curated deck against that file offline. Only one test compares the file
with a real runset -- `test_installed_runset_matches_the_snapshot`, which
regenerates the snapshot from the gf180mcuD install -- and it skips, green,
when the runset directory is absent. The `test` matrix has no such install,
so unless the job that provisions the pinned PDK selects that node under its
no-skip guard, an open_pdks pin bump that adds or renames a rule id passes CI
and the stale snapshot keeps vouching for an id set the new runset no longer
emits. This pins the node's selection the way test_ci_pdk_provisioning.py
pins the sibling modules' native-oracle node ids. It reads the parsed
workflow, never the network or an install.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from helpers.ci_run_scripts import pytest_node_ids

CI_WORKFLOW = Path(__file__).parent.parent / ".github" / "workflows" / "ci.yml"
CROSS_CHECK_JOB = "native-extraction-cross-check"
PYTEST_STEP = "Run the native-deck cross-check tests"

#: A node id, not the whole module: its other tests need no PDK and already
#: run on every leg of the `test` matrix.
SNAPSHOT_NODE = (
    "tests/test_drc_gf180mcu_unmodeled_vs_native.py::"
    "test_installed_runset_matches_the_snapshot"
)


def _pytest_run() -> str:
    job = yaml.safe_load(CI_WORKFLOW.read_text())["jobs"][CROSS_CHECK_JOB]
    (step,) = (s for s in job["steps"] if s.get("name") == PYTEST_STEP)
    return step["run"]


def test_cross_check_job_selects_the_installed_runset_snapshot_node() -> None:
    """Compared as a whole node id: listing the module alone would not show
    the node is the one selected, and a later removal from the step must fail
    here rather than as a silently stale snapshot. Read outside shell
    comments, so a node id left only in a ``#`` line does not count."""
    listed = pytest_node_ids(_pytest_run())
    assert SNAPSHOT_NODE in listed, (
        f"Add to the {CROSS_CHECK_JOB} job's `{PYTEST_STEP}` step: {SNAPSHOT_NODE}"
    )
