"""What a collected deck report says about the ``options.ngspice_init``
recording gap (issue #11353) when the evidence is awkward: an instance outside
the gap, a block too large to copy, a request file edited between submit and
attach, and a split run over mixed runner versions. The fakes are
`test_sim_deck_init_provenance`'s.
"""

from __future__ import annotations

import pytest

from klayout_tools import sim
from klayout_tools import sim_deck_init_provenance as gap
from test_sim_deck_init_provenance import (
    _codes,
    _deck_init_request,
    _install,
    _publish,
    _RunnerFleet,
    _RunnerMultiFleet,
    _unwarned,  # noqa: F401  (autouse pytest fixture)
)
from test_sim_decks import TestBatchAsync, batch_deck_request, run_local, write_request
from test_sim_decks_batch_split import _request, _run
from test_sim_decks_split_submit import (
    _no_host_fleet_config,  # noqa: F401  (pytest fixture, requested by pytestmark)
)

pytestmark = pytest.mark.usefixtures("_no_host_fleet_config")


def test_readable_instance_outside_the_gap_overrides_the_manifest(
    tmp_path, monkeypatch
):
    _publish(monkeypatch, "0.10.0")
    _install(monkeypatch, _RunnerFleet("0.10.8"))
    report = run_local(tmp_path, _deck_init_request(tmp_path), outdir="out")
    assert report["environment"]["remote"]["runner_klt_version"] == "0.10.8"
    assert "diagnostics" not in report


def test_a_block_too_large_to_copy_still_wins(tmp_path, monkeypatch):
    # 257 lines is past the bounded copy's 256, so worker_environment reads
    # null although the worker did record the block.
    _publish(monkeypatch)
    _install(monkeypatch, _RunnerFleet("0.10.6.dev160", records=True))
    request = _deck_init_request(tmp_path)
    request["options"]["ngspice_init"] = [f"set v{i}=1" for i in range(257)]
    report = run_local(tmp_path, request, outdir="out")
    assert report["status"] == "pass", report["units"]
    environment = report["environment"]
    assert environment["ngspice_init"]["source"] == "request"
    assert environment["remote"]["worker_environment"]["ngspice_init"] is None
    assert "diagnostics" not in report


@pytest.mark.parametrize(
    ("submitted_init", "local_init"),
    [(None, ["set ngbehavior=hsa"]), (["set ngbehavior=hsa"], None)],
    ids=["added-after-submit", "removed-after-submit"],
)
def test_attach_judges_the_lines_the_job_was_submitted_with(
    tmp_path, monkeypatch, submitted_init, local_init
):
    _publish(monkeypatch)
    TestBatchAsync.install(monkeypatch, _RunnerFleet("0.10.5"))

    def declare(init) -> str:
        request = batch_deck_request(tmp_path)
        if init is not None:
            request["options"]["ngspice_init"] = init
        return str(write_request(tmp_path, request))

    submitted = sim.run_sim(
        declare(submitted_init),
        backend="batch",
        submit_only=True,
        artifacts_dir=str(tmp_path / "out"),
    )
    attached = sim.run_sim(
        declare(local_init),
        backend="batch",
        attach_job_id=submitted["job_id"],
        artifacts_dir=str(tmp_path / "attached"),
    )
    ran_with_init = submitted_init is not None
    assert _codes(attached) == ([gap.CODE] if ran_with_init else [])
    features = attached["environment"]["remote"].get("runner_request_features")
    assert (gap.FEATURE in (features or {}).get("required", [])) is ran_with_init


@pytest.mark.parametrize(
    "runners",
    [("0.10.5", "0.9.3"), ("0.9.3", "0.10.5")],
    ids=["gap-first", "gap-last"],
)
def test_a_gap_only_slice_does_not_hide_another_slices_diagnostic(
    tmp_path, monkeypatch, runners
):
    _publish(monkeypatch)
    request = _request(tmp_path, count=2, max_units_per_job=1)
    request["options"]["ngspice_init"] = ["set ngbehavior=hsa"]
    request["batch"]["runner_version_check"] = "warn"
    fleet = _RunnerMultiFleet(dict(zip(("d0", "d1"), runners, strict=True)))
    _install(monkeypatch, fleet)
    report = _run(tmp_path, request)
    assert _codes(report) == ["batch_runner_request_feature_predated", gap.CODE]
    (job,) = report["diagnostics"][1]["jobs"]
    assert job["shard_index"] == runners.index("0.10.5")
