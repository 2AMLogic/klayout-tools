"""``klt sim --check`` over a split batch run that only some shards finished
(issue #12399): the worker PDK stamp of the collected corners stays verifiable
while a refused shard's ``fleet[]`` slot is ``null``."""

from __future__ import annotations

import json

import pytest

from helpers.sim_report_check import (
    _STAMPED_PROVENANCE,
    _edit_report,
    _record,
    _worker_stamped,
)
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from klayout_tools.sim_report_check import check_sim_report
from test_sim_batch import _batch_request, _capture, _sim_report, _status
from test_sim_batch_capacity_retry import _NO_CAPACITY, _LaunchAwareRunner
from test_sim_report_check_pdk_stamp import pdk_tree as pdk_tree

_PDK_DESIGN = "sky130A/libs.tech/ngspice/design.ngspice"
#: A root that exists on the worker only: batch refuses one present here.
_RUNNER_PDK_ROOT = "/opt/klt-test-runner-pdk"
_STAMP_FIELD = "environment.remote.fleet[1].worker_environment.pdk.stamp_sha256"


def _interrupt_backoff(abort):
    def _sleep(_seconds):
        raise KeyboardInterrupt

    return _sleep


def _split_request(tmp_path):
    """A two-corner grid split into two jobs, whose netlist leaves one
    ``pdk_root`` include and one literal ``$PDK_ROOT`` include to the worker."""
    (tmp_path / ".git").mkdir()
    (tmp_path / "body.spice").write_text(
        f'.include "{_RUNNER_PDK_ROOT}/{_PDK_DESIGN}"\n'
        f".include $PDK_ROOT/{_PDK_DESIGN}\nR1 a 0 1k\n"
    )
    request = _batch_request(
        tmp_path,
        models={"pdk": "sky130A", "pdk_root": _RUNNER_PDK_ROOT},
        corners={"temperature_c": [-40, 125]},
    )
    request["batch"] |= {
        "max_units_per_job": 1,
        "max_concurrent_jobs": 1,
        "capacity_retries": 3,
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    return str(path)


def _report(capsys, tmp_path, name, argv):
    """Run ``klt sim`` and save the report it prints."""
    code = main([*argv, "--format", "json"])
    captured = capsys.readouterr()
    text = captured.out
    assert text, (code, captured.err)
    path = tmp_path / name
    path.write_text(text)
    return code, json.loads(text), str(path)


def _check(capsys, path):
    code = main(["sim", "--check", path, "--format", "json"])
    return code, json.loads(capsys.readouterr().out)


def _no_fleet_calls(argv, timeout_s):
    raise AssertionError(f"--check must not call the fleet: {argv}")


def test_the_collected_corner_of_an_interrupted_split_run_is_verifiable(
    tmp_path, monkeypatch, capsys
):
    request = _split_request(tmp_path)
    runner = _LaunchAwareRunner()
    runner.default = fake_completed(_status("done"))
    runner.stubborn_message = _NO_CAPACITY  # shard 0 is never admitted
    runner.outputs = {
        "report.json": _sim_report(corner_ids=("125C",)),
        "worker_environment.json": _capture(),
    }
    monkeypatch.setattr(sb, "_run_subprocess", runner)
    monkeypatch.setattr(sb, "_abortable_sleep", _interrupt_backoff)
    outdir = tmp_path / "out"

    submitted = _report(
        capsys, tmp_path, "interrupted.json", ["sim", request, "-o", str(outdir)]
    )
    launches = len(runner.argvs_matching("launch"))
    collected = _report(
        capsys,
        tmp_path,
        "partial.json",
        [
            "sim",
            request,
            "-o",
            str(outdir),
            "--attach",
            str(outdir / "batch-shards.json"),
            "--collect-partial",
        ],
    )
    assert len(runner.argvs_matching("launch")) == launches  # collection only
    # The documented form: check the report `-o` itself received.
    written = (collected[0], collected[1], str(outdir / "report.json"))

    monkeypatch.setattr(sb, "_run_subprocess", _no_fleet_calls)
    for code, report, path in (submitted, collected, written):
        assert (code, report["status"]) == (4, "error")
        lost, ran = report["corners"]
        assert [d["code"] for d in lost["diagnostics"]] == ["lost_shard"]
        assert ran["diagnostics"] == []
        assert report["environment"]["remote"]["fleet"][0] is None

        code, result = _check(capsys, path)
        assert (code, result["status"], result["diagnosis"]) == (0, "match", "intact")
        assert result["pdk_stamp"] == {
            "field": _STAMP_FIELD,
            "value": "a" * 64,
            "covers": {
                "corner_ids": [ran["corner_id"]],
                "uncovered_corner_ids": [lost["corner_id"]],
            },
        }
        assert [row["accepted_by"] for row in result["skipped"]] == [
            "pdk_stamp",
            "pdk_stamp",
        ]
        assert "covers 1 of 2 corners" in result["note"]

        assert main(["sim", "--check", path, "--format", "text"]) == 0
        assert "covers 1 of 2 corners" in capsys.readouterr().out


# --- which workers have to carry a stamp -----------------------------------

_ABSENT = {"capture": "absent", "pdk": None}


def _ran(corner_id, job_id):
    return {"corner_id": corner_id, "job_id": job_id, "diagnostics": []}


def _unrun(corner_id, code="lost_shard"):
    return {"corner_id": corner_id, "diagnostics": [{"code": code}]}


@pytest.fixture
def split_report(pdk_tree):
    """``fill(*workers, corners=...)`` turns the ``pdk_tree`` report into a
    split run with one ``fleet[]`` slot per worker (``None``: the shard never
    returned) and adds a literal ``$PDK_ROOT`` include, which only a worker
    stamp accepts. ``job-<n>`` is slot ``n``'s job."""
    report = pdk_tree[0]

    def fill(*workers, corners):
        fleet = [
            None
            if worker is None
            else {"job_id": f"job-{index}", "worker_environment": worker}
            for index, worker in enumerate(workers)
        ]

        def to_split(env):
            env["remote"] = {"fleet": fleet}
            env["netlist_closure"].append(
                {
                    "target": "$PDK_ROOT/x.lib",
                    "sha256": None,
                    "unhashed_reason": "env_var",
                }
            )

        _edit_report(report, to_split)
        _record(report, corners=corners, provenance=_STAMPED_PROVENANCE)
        return report

    return fill


def _assert_not_worker_verified(result):
    """The ``$PDK_ROOT`` include, which needs a worker stamp, stays unjudged."""
    assert (result["status"], result["diagnosis"]) == ("drifted", "indeterminate")
    assert "accepted_by" not in result["skipped"][-1]
    assert "covers" not in result.get("pdk_stamp", {})
    assert not result.get("pdk_stamp", {}).get("field", "").startswith("environment.")


@pytest.mark.parametrize(
    "unusable",
    [_ABSENT, {"capture": "malformed", "pdk": None}, {"capture": "ok", "pdk": {}}],
    ids=["absent", "malformed", "unstamped"],
)
def test_a_shard_with_results_and_no_usable_evidence_is_not_worker_verified(
    split_report, unusable
):
    report = split_report(
        None,
        _worker_stamped(),
        unusable,
        corners=[_unrun("a"), _ran("b", "job-1"), _ran("c", "job-2")],
    )
    _assert_not_worker_verified(check_sim_report(report))


def test_disagreeing_shards_beside_a_refused_one_are_not_accepted(split_report):
    report = split_report(
        None,
        _worker_stamped("ab"),
        _worker_stamped("cd"),
        corners=[_unrun("a"), _ran("b", "job-1"), _ran("c", "job-2")],
    )
    result = check_sim_report(report)
    _assert_not_worker_verified(result)
    # Nor may the submitter's stamp stand in for the disagreement.
    assert "pdk_stamp" not in result
    assert all("disagree" in row["reason"] for row in result["skipped"])


@pytest.mark.parametrize("workers", [(None, None), (None, _ABSENT)])
def test_no_collected_worker_evidence_asserts_no_worker_stamp(split_report, workers):
    report = split_report(
        *workers, corners=[_unrun("a"), _unrun("b", "batch_job_failed")]
    )
    _assert_not_worker_verified(check_sim_report(report))


@pytest.mark.parametrize("job_id", [None, "job-elsewhere"])
def test_a_result_no_recorded_job_produced_keeps_the_empty_slot(split_report, job_id):
    # Such a result could be the empty slot's, so that slot still counts.
    report = split_report(
        None,
        _worker_stamped(),
        corners=[_ran("a", job_id), _ran("b", "job-1")],
    )
    _assert_not_worker_verified(check_sim_report(report))


def test_a_failed_shard_without_results_does_not_block_the_others(split_report):
    report = split_report(
        _ABSENT,
        _worker_stamped(),
        corners=[_unrun("a", "batch_job_failed"), _ran("b", "job-1")],
    )
    result = check_sim_report(report)
    assert (result["status"], result["diagnosis"]) == ("match", "intact")
    assert result["pdk_stamp"]["field"] == _STAMP_FIELD
    assert result["pdk_stamp"]["covers"] == {
        "corner_ids": ["b"],
        "uncovered_corner_ids": ["a"],
    }


def test_a_complete_split_report_names_no_coverage(split_report):
    report = split_report(
        _worker_stamped(),
        _worker_stamped(),
        corners=[_ran("a", "job-0"), _ran("b", "job-1")],
    )
    result = check_sim_report(report)
    assert (result["status"], result["diagnosis"]) == ("match", "intact")
    assert sorted(result["pdk_stamp"]) == ["field", "value"]
    assert "partial" not in result["note"]
