"""``klt sim --check`` over a PDK-root include and an unrecorded identity
(issue #9462)."""

from __future__ import annotations

import json

import pytest

from helpers.sim_report_check import _edit_report, _write
from helpers.sim_report_check import tree as tree
from klayout_tools.cli import main
from klayout_tools.sim_report_check import check_sim_report
from klayout_tools.sim_staging import netlist_closure, netlist_identity

_PDK_DESIGN = "sky130A/libs.tech/ngspice/design.ngspice"
_IDENTITY_FIELD = "environment.netlist_identity"
_PDK_ENTRY = "environment.netlist_closure[2].sha256"

_STAMPED_PROVENANCE = {
    "pdk": {"name": "sky130A", "source": "pdk_root", "version": "open_pdks 1a2b3c4d"}
}


@pytest.fixture
def pdk_tree(tmp_path):
    """``tree`` plus a deck include under the request's forwarded
    ``models.pdk_root``, recorded by the real writer exactly as a runner's
    report records it: the entry carries no hash and the run records no
    ``netlist_identity``, only the error saying why."""
    (tmp_path / ".git").mkdir()
    design = tmp_path / "pdk" / _PDK_DESIGN
    design.parent.mkdir(parents=True)
    design.write_text(".param pq=1e-9\n")
    top = tmp_path / "top.cir"
    inc = tmp_path / "models_a.spice"
    inc.write_text(".model d d\n")
    top.write_text(f'.include "{design}"\n.include models_a.spice\nr1 n1 0 1k\n')
    request = {"models": {"pdk_root": str(tmp_path / "pdk")}}
    closure = netlist_closure(request, str(top))
    identity, error = netlist_identity(request, str(top))
    assert identity is None and "not hashable" in error
    report = tmp_path / "report.json"
    report.write_text(
        json.dumps(
            {
                "environment": {
                    "netlist_closure": closure,
                    "netlist_identity": identity,
                    "netlist_identity_error": error,
                }
            }
        )
    )
    return str(report), top, inc, closure


def _record(report, **blocks):
    """Add top-level blocks (``provenance``, ...) to a written report."""
    data = json.loads(open(report).read())
    data.update(blocks)
    open(report, "w").write(json.dumps(data))


def _worker_stamped():
    return {
        "capture": "ok",
        "pdk": {
            "variant": "sky130A",
            "stamp_scheme": "sources-sha256",
            "stamp_sha256": "ab" * 32,
        },
    }


def test_pdk_root_include_accepted_on_recorded_pdk_stamp(pdk_tree, capsys):
    report, top, inc, closure = pdk_tree
    assert [entry.get("unhashed_reason") for entry in closure] == [
        None,
        None,
        "pdk_root",
    ]
    _record(report, provenance=_STAMPED_PROVENANCE)
    result = check_sim_report(report)
    assert (result["status"], result["diagnosis"]) == ("match", "intact")
    assert [check["match"] for check in result["checks"][:2]] == [True, True]
    identity = result["checks"][2]
    assert identity["field"] == _IDENTITY_FIELD
    assert (identity["expected"], identity["actual"], identity["match"]) == (
        None,
        None,
        False,
    )
    assert identity["status"] == "not_recorded"
    skipped = result["skipped"]
    assert [row["field"] for row in skipped] == [_PDK_ENTRY]
    assert skipped[0]["accepted_by"] == "pdk_stamp"
    assert "PDK stamp provenance.pdk.version" in skipped[0]["reason"]
    assert "not on a content hash" in skipped[0]["reason"]
    assert result["pdk_stamp"] == {
        "field": "provenance.pdk.version",
        "value": "open_pdks 1a2b3c4d",
    }
    assert "provenance.pdk.version" in result["note"]
    assert "not on a content hash" in result["note"]

    assert main(["sim", "--check", report, "--format", "text"]) == 0
    out = capsys.readouterr().out
    assert "status: match" in out
    assert "diagnosis: intact" in out
    assert "[NOT RECORDED] environment.netlist_identity" in out
    assert "[DRIFTED] environment.netlist_identity" not in out
    assert "accepted on the report's PDK stamp provenance.pdk.version" in out


@pytest.mark.parametrize(
    "provenance",
    [
        None,
        {"pdk": None},
        {"pdk": {"name": "sky130A", "version": None}},
    ],
)
def test_pdk_root_include_without_pdk_stamp_stays_indeterminate(pdk_tree, provenance):
    report, top, inc, closure = pdk_tree
    assert closure[-1]["unhashed_reason"] == "pdk_root"
    if provenance is not None:
        _record(report, provenance=provenance)
    result = check_sim_report(report)
    assert (result["status"], result["diagnosis"]) == ("drifted", "indeterminate")
    assert "accepted_by" not in result["skipped"][0]
    assert "no PDK revision stamp" in result["skipped"][0]["reason"]
    assert "pdk_stamp" not in result
    assert result["checks"][-1]["status"] == "not_recorded"


def test_env_var_include_stays_indeterminate_beside_pdk_stamp(tree):
    tmp, top, inc = tree
    report = _write(tmp, top, inc, netlist_identity=None, netlist_identity_error="boom")
    _edit_report(
        report,
        lambda env: env["netlist_closure"].append(
            {"target": "$PDK_ROOT/x.lib", "sha256": None, "unhashed_reason": "env_var"}
        ),
    )
    _record(report, provenance=_STAMPED_PROVENANCE)
    result = check_sim_report(report)
    assert (result["status"], result["diagnosis"]) == ("drifted", "indeterminate")
    assert "accepted_by" not in result["skipped"][0]
    assert "env_var" in result["skipped"][0]["reason"]
    assert result["checks"][-1]["status"] == "not_recorded"


def test_worker_stamp_is_preferred_and_fleet_needs_every_member(pdk_tree):
    report, top, inc, closure = pdk_tree
    _record(report, provenance=_STAMPED_PROVENANCE)
    _edit_report(
        report,
        lambda env: env.update(remote={"worker_environment": _worker_stamped()}),
    )
    assert check_sim_report(report)["pdk_stamp"] == {
        "field": "environment.remote.worker_environment.pdk.stamp_sha256",
        "value": "ab" * 32,
    }

    # A capture that is not ok carries no observation: provenance stands in.
    _edit_report(
        report,
        lambda env: env["remote"]["worker_environment"].update(
            capture="absent", pdk=None
        ),
    )
    assert check_sim_report(report)["pdk_stamp"]["field"] == "provenance.pdk.version"

    def to_fleet(env):
        remote = env.pop("remote")
        remote.pop("worker_environment")
        remote["fleet"] = [
            {"job_id": "a", "worker_environment": _worker_stamped()},
            {"job_id": "b", "worker_environment": {"capture": "absent", "pdk": None}},
        ]
        env["remote"] = remote

    _edit_report(report, to_fleet)
    assert check_sim_report(report)["pdk_stamp"]["field"] == "provenance.pdk.version"
    _edit_report(
        report,
        lambda env: env["remote"]["fleet"][1].update(
            worker_environment=_worker_stamped()
        ),
    )
    assert check_sim_report(report)["pdk_stamp"]["field"] == (
        "environment.remote.fleet[0].worker_environment.pdk.stamp_sha256"
    )


def test_pdk_stamp_does_not_cover_a_changed_repo_file(pdk_tree):
    report, top, inc, closure = pdk_tree
    _record(report, provenance=_STAMPED_PROVENANCE)
    top.write_text(top.read_text().replace("1k", "2k"))
    result = check_sim_report(report)
    assert (result["status"], result["diagnosis"]) == ("drifted", "indeterminate")
    assert result["skipped"][0]["accepted_by"] == "pdk_stamp"
    assert result["checks"][0]["match"] is False
    assert "note" not in result


def test_stamp_alone_judges_nothing(pdk_tree):
    report, top, inc, closure = pdk_tree
    _record(report, provenance=_STAMPED_PROVENANCE)
    _edit_report(
        report, lambda env: env.update(netlist_closure=env["netlist_closure"][2:])
    )
    result = check_sim_report(report)
    assert (result["status"], result["diagnosis"]) == ("drifted", "indeterminate")


def test_unrecorded_identity_is_not_drift(tree, capsys):
    tmp, top, inc = tree
    report = _write(tmp, top, inc, netlist_identity=None, netlist_identity_error="boom")
    _edit_report(
        report,
        lambda env: env["netlist_closure"].append(
            {"target": "$PDK_ROOT/x.lib", "sha256": None, "unhashed_reason": "env_var"}
        ),
    )
    result = check_sim_report(report)
    identity = result["checks"][-1]
    assert (identity["expected"], identity["actual"], identity["match"]) == (
        None,
        None,
        False,
    )
    assert identity["status"] == "not_recorded"
    assert identity["error"] == "boom"
    assert main(["sim", "--check", report, "--format", "text"]) == 3
    out = capsys.readouterr().out
    assert "[NOT RECORDED] environment.netlist_identity" in out
    assert "[DRIFTED] environment.netlist_identity" not in out


def test_unrecorded_identity_with_a_computed_one_still_does_not_match(tree):
    tmp, top, inc = tree
    report = _write(tmp, top, inc, netlist_identity=None, netlist_identity_error="boom")
    result = check_sim_report(report)
    identity = result["checks"][-1]
    assert identity["expected"] is None
    assert identity["actual"].startswith("sha256:")
    assert identity["match"] is False
    assert "status" not in identity
    assert result["status"] == "drifted"
    assert result["diagnosis"] == "indeterminate"
