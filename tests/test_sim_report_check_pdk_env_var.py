"""``klt sim --check`` over a literal ``$PDK_ROOT/`` ``env_var`` include
(issue #9468): accepted only on a worker-observed stamp, only when the path
stays inside the root, and only when the workers agree (issue #9474)."""

from __future__ import annotations

import pytest

from helpers.sim_report_check import (
    _STAMPED_PROVENANCE,
    _WORKER_STAMP_FIELD,
    _edit_report,
    _record,
    _worker_stamped,
    _write,
)
from helpers.sim_report_check import tree as tree
from klayout_tools.cli import main
from klayout_tools.sim_report_check import check_sim_report


def _env_var_report(tree, target, *, worker=None, provenance=None):
    """A report whose only unhashed entry is an ``env_var`` include of
    ``target``, as the runner records a literal ``$PDK_ROOT/...`` (issue
    #9468), with the given stamps recorded."""
    tmp, top, inc = tree
    report = _write(tmp, top, inc, netlist_identity=None, netlist_identity_error="boom")
    _edit_report(
        report,
        lambda env: env["netlist_closure"].append(
            {"target": target, "sha256": None, "unhashed_reason": "env_var"}
        ),
    )
    if worker is not None:
        _edit_report(report, lambda env: env.update(remote=worker))
    if provenance is not None:
        _record(report, provenance=provenance)
    return report


@pytest.mark.parametrize("target", ["$PDK_ROOT/x.lib", "${PDK_ROOT}/x.lib"])
def test_literal_pdk_root_env_var_include_accepted_on_worker_stamp(
    tree, target, capsys
):
    report = _env_var_report(
        tree, target, worker={"worker_environment": _worker_stamped()}
    )
    result = check_sim_report(report)
    assert (result["status"], result["diagnosis"]) == ("match", "intact")
    assert [check["match"] for check in result["checks"][:2]] == [True, True]
    assert result["checks"][2]["status"] == "not_recorded"
    (row,) = result["skipped"]
    assert row["field"] == "environment.netlist_closure[2].sha256"
    assert row["accepted_by"] == "pdk_stamp"
    assert f"accepted on the report's PDK stamp {_WORKER_STAMP_FIELD}" in row["reason"]
    assert "not on a content hash" in row["reason"]
    assert result["pdk_stamp"] == {"field": _WORKER_STAMP_FIELD, "value": "ab" * 32}
    assert _WORKER_STAMP_FIELD in result["note"]
    assert "not on a content hash" in result["note"]

    assert main(["sim", "--check", report, "--format", "text"]) == 0
    out = capsys.readouterr().out
    assert "status: match" in out
    assert "diagnosis: intact" in out
    assert f"accepted on the report's PDK stamp {_WORKER_STAMP_FIELD}" in out


def test_literal_pdk_root_env_var_include_accepted_on_every_fleet_member(tree):
    report = _env_var_report(
        tree,
        "$PDK_ROOT/x.lib",
        worker={
            "fleet": [
                {"job_id": "a", "worker_environment": _worker_stamped()},
                {"job_id": "b", "worker_environment": _worker_stamped()},
            ]
        },
    )
    result = check_sim_report(report)
    assert (result["status"], result["diagnosis"]) == ("match", "intact")
    assert result["skipped"][0]["accepted_by"] == "pdk_stamp"
    assert result["pdk_stamp"]["field"] == (
        "environment.remote.fleet[0].worker_environment.pdk.stamp_sha256"
    )


@pytest.mark.parametrize(
    ("worker", "provenance"),
    [
        pytest.param(None, _STAMPED_PROVENANCE, id="submitter-stamp-only"),
        pytest.param(None, None, id="no-stamp"),
        pytest.param(
            {"worker_environment": {"capture": "absent", "pdk": None}},
            None,
            id="worker-capture-absent",
        ),
        pytest.param(
            {"worker_environment": {"capture": "absent", "pdk": None}},
            _STAMPED_PROVENANCE,
            id="worker-capture-absent-beside-submitter-stamp",
        ),
        pytest.param(
            {
                "worker_environment": {
                    "capture": "failed",
                    "pdk": _worker_stamped()["pdk"],
                }
            },
            _STAMPED_PROVENANCE,
            id="worker-stamp-with-capture-not-ok",
        ),
        pytest.param(
            {
                "fleet": [
                    {"job_id": "a", "worker_environment": _worker_stamped()},
                    {
                        "job_id": "b",
                        "worker_environment": {"capture": "absent", "pdk": None},
                    },
                ]
            },
            _STAMPED_PROVENANCE,
            id="fleet-member-not-ok",
        ),
    ],
)
def test_literal_pdk_root_env_var_include_needs_a_worker_observed_stamp(
    tree, worker, provenance
):
    report = _env_var_report(
        tree, "$PDK_ROOT/x.lib", worker=worker, provenance=provenance
    )
    result = check_sim_report(report)
    assert (result["status"], result["diagnosis"]) == ("drifted", "indeterminate")
    (row,) = result["skipped"]
    assert "accepted_by" not in row
    assert "env_var" in row["reason"]
    assert "no worker-observed PDK stamp" in row["reason"]
    assert "pdk_stamp" not in result
    assert "note" not in result
    assert result["checks"][-1]["status"] == "not_recorded"


@pytest.mark.parametrize(
    "target",
    [
        "$HOME/x.lib",
        "$PDK_ROOTX/x.lib",
        "${PDK_ROOTX}/x.lib",
        "$PDK_ROOT",
        "${PDK_ROOT}",
        "/data/$PDK_ROOT/x.lib",
        None,
        # Leaves the root, or is the root: outside the tree a stamp describes.
        "$PDK_ROOT/../outside/models.lib",
        "${PDK_ROOT}/../../etc/foo.lib",
        "$PDK_ROOT/sky130A/../../outside/models.lib",
        "$PDK_ROOT//../x.lib",
        "$PDK_ROOT/",
        "${PDK_ROOT}/",
        "$PDK_ROOT/.",
        "$PDK_ROOT/a/..",
        # A second variable is expanded by the executing host to anything.
        "$PDK_ROOT/$OTHER/x.lib",
        "${PDK_ROOT}/${OTHER}/../x.lib",
    ],
)
def test_other_env_var_include_stays_indeterminate_beside_worker_stamp(tree, target):
    report = _env_var_report(
        tree,
        target,
        worker={"worker_environment": _worker_stamped()},
        provenance=_STAMPED_PROVENANCE,
    )
    result = check_sim_report(report)
    assert (result["status"], result["diagnosis"]) == ("drifted", "indeterminate")
    (row,) = result["skipped"]
    assert "accepted_by" not in row
    assert "env_var" in row["reason"]
    assert "worker-observed" not in row["reason"]
    assert "pdk_stamp" not in result


@pytest.mark.parametrize(
    "target",
    [
        "$PDK_ROOT/sky130A/libs.tech/ngspice/design.ngspice",
        "${PDK_ROOT}/x.lib",
        # Normalizing keeps these inside the root, so they stay accepted.
        "$PDK_ROOT//x.lib",
        "$PDK_ROOT/a/../x.lib",
        "${PDK_ROOT}/..x/y.lib",
    ],
)
def test_literal_pdk_root_include_that_stays_inside_the_root_is_accepted(tree, target):
    report = _env_var_report(
        tree, target, worker={"worker_environment": _worker_stamped()}
    )
    result = check_sim_report(report)
    assert (result["status"], result["diagnosis"]) == ("match", "intact")
    assert result["skipped"][0]["accepted_by"] == "pdk_stamp"


def test_env_var_acceptance_does_not_cover_a_changed_repo_file(tree):
    report = _env_var_report(
        tree,
        "$PDK_ROOT/x.lib",
        worker={"worker_environment": _worker_stamped()},
    )
    tmp, top, inc = tree
    top.write_text(top.read_text().replace("1k", "2k"))
    result = check_sim_report(report)
    assert (result["status"], result["diagnosis"]) == ("drifted", "indeterminate")
    assert result["skipped"][0]["accepted_by"] == "pdk_stamp"
    assert result["checks"][0]["match"] is False
    assert "note" not in result


def test_literal_pdk_root_env_var_include_is_not_accepted_when_workers_disagree(tree):
    """A fleet whose members stamped different revisions leaves no stamp to
    accept on (issue #9474), the submitter's own stamp does not stand in for
    it, and the reason names the disagreement, not a missing worker stamp."""
    report = _env_var_report(
        tree,
        "$PDK_ROOT/x.lib",
        worker={
            "fleet": [
                {"job_id": "a", "worker_environment": _worker_stamped("ab")},
                {"job_id": "b", "worker_environment": _worker_stamped("cd")},
            ]
        },
        provenance=_STAMPED_PROVENANCE,
    )
    result = check_sim_report(report)
    assert (result["status"], result["diagnosis"]) == ("drifted", "indeterminate")
    (row,) = result["skipped"]
    assert "accepted_by" not in row
    assert "disagree" in row["reason"]
    assert "worker-observed" not in row["reason"]
    assert "ab" * 32 in row["reason"] and "cd" * 32 in row["reason"]
    assert "pdk_stamp" not in result
    assert "note" not in result
