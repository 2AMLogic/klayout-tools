"""Static guard for the `native-extraction-cross-check` job's selection of
the moscap module's native `DF.1c` cross-check (issue #11258).

`test_df1c_matches_native_deck` in tests/test_drc_gf180mcu_moscap.py is the
one test that runs the golden moscap fixtures through the foundry runset's
own `DF.1c` and holds the curated deck's `comp.width.moscap.1` to it. It
skips, green, without a standalone `klayout` at or above 0.30.9 and a
gf180mcu install shipping the `gf180mcu.drc` family main script. The `test`
matrix has neither (the wheel ships no CLI), and until #11258 no workflow
named the module, so the node was collected and skipped on every leg and a
regression in the rule's agreement with the native runset landed green. The
job that provisions the binary and the pinned PDK now selects the node under
its no-skip guard; this pins that selection the way
test_ci_native_rule_id_snapshot_node.py pins the rule-id snapshot's. It
reads the parsed workflow, never the network or an install.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from helpers.ci_run_scripts import pytest_node_ids

CI_WORKFLOW = Path(__file__).parent.parent / ".github" / "workflows" / "ci.yml"
CROSS_CHECK_JOB = "native-extraction-cross-check"
PYTEST_STEP = "Run the native-deck cross-check tests"

#: A node id, not the whole module: its other tests need no PDK and already
#: run on every leg of the `test` matrix. The bare id runs both parametrized
#: cases, `violate` and `clean`.
MOSCAP_NODE = "tests/test_drc_gf180mcu_moscap.py::test_df1c_matches_native_deck"


def _pytest_run() -> str:
    job = yaml.safe_load(CI_WORKFLOW.read_text())["jobs"][CROSS_CHECK_JOB]
    (step,) = (s for s in job["steps"] if s.get("name") == PYTEST_STEP)
    return step["run"]


def test_cross_check_job_selects_the_moscap_native_cross_check_node() -> None:
    """Compared as a whole node id: listing the module alone would not show
    the node is the one selected, and a later removal from the step must fail
    here rather than as a silently skipped cross-check. Read outside shell
    comments, so a node id left only in a ``#`` line does not count."""
    listed = pytest_node_ids(_pytest_run())
    assert MOSCAP_NODE in listed, (
        f"Add to the {CROSS_CHECK_JOB} job's `{PYTEST_STEP}` step: {MOSCAP_NODE}"
    )
