"""An ``--adopt-legacy-fingerprint`` run stopped between its two writes (the
shard map's record and the checkpoint rewrite) must leave a state from which a
retry reuses, sets aside and reruns exactly what an uninterrupted run would:
for an init-line adoption (issue #11960) and a legacy-fingerprint one (issue
#11555)."""

from __future__ import annotations

import pytest

from helpers.legacy_fingerprint_campaign import (
    CHECKPOINTED,
    FAILED,
    RETAINED,
    legacy_campaign,
    units,
)
from klayout_tools import sim_batch_launch_seen, sim_batch_legacy_resume
from test_sim_batch_init_adoption import (
    ADOPT,
    LINES,
    REQUEST_LINES,
    _block,
    _edit,
    _evidence,
    _jobs,
    _old_run,
    _run,
    _samples,
    _units,
)

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

#: The two writes of an adoption, by the function that makes each.
WRITES = {
    "map": (sim_batch_launch_seen, "publish_shard_map"),
    "checkpoint": (sim_batch_legacy_resume, "_rewrite_checkpoint"),
}


class _Stop(Exception):
    pass


def _stop_at(monkeypatch, write, run):
    """Call ``run`` and stop it as it reaches ``write``, before anything of
    that write lands."""

    def stop(*_args, **_kwargs):
        raise _Stop

    with monkeypatch.context() as stopped:
        stopped.setattr(*WRITES[write], stop)
        with pytest.raises(_Stop):
            run()


@pytest.mark.parametrize("retry", [ADOPT, {"resume": True}], ids=["flag", "no-flag"])
def test_interrupted_init_line_adoption_keeps_no_contradicted_unit(
    tmp_path, monkeypatch, retry
):
    """The old checkpoint records no evidence, so the units it holds are kept
    on the assertion only until their jobs' outputs are read."""
    fleet, path, artifacts, shard_map = _old_run(tmp_path, monkeypatch, checkpoint=True)
    contradicted = _units(shard_map, 0)
    asserted = _units(shard_map, 1, 2, 3, 4)
    _evidence(fleet, _jobs(shard_map)[0], "request", LINES)
    _stop_at(monkeypatch, "checkpoint", lambda: _run(path, artifacts, **ADOPT))
    assert fleet.uploads == []

    report = _run(path, artifacts, **retry)

    assert report["status"] == "pass"
    assert _samples(fleet) == [*range(5), *range(25, 30)]
    block = _block(report)
    assert block["asserted_units"] == asserted
    assert [u["corner_id"] for u in block["unverified_units"]] == contradicted
    assert {u["reason"] for u in block["unverified_units"]} == {REQUEST_LINES}


def test_init_line_adoption_stopped_before_the_map_write_starts_over(
    tmp_path, monkeypatch
):
    fleet, path, artifacts, shard_map = _old_run(tmp_path, monkeypatch, checkpoint=True)
    checkpoint = artifacts / "checkpoint.json"
    before = shard_map.read_bytes(), checkpoint.read_bytes()
    _evidence(fleet, _jobs(shard_map)[0], "request", LINES)
    _stop_at(monkeypatch, "map", lambda: _run(path, artifacts, **ADOPT))
    assert (shard_map.read_bytes(), checkpoint.read_bytes()) == before

    report = _run(path, artifacts, **ADOPT)

    assert _samples(fleet) == [*range(5), *range(25, 30)]
    assert len(_block(report)["unverified_units"]) == 5


def test_interrupted_adoption_keeps_a_contradiction_the_checkpoint_recorded(
    tmp_path, monkeypatch
):
    """With the jobs' outputs gone, only the map's record can say why the unit
    was set aside, and only the replayed checkpoint keeps the others."""
    fleet, path, artifacts, shard_map = _old_run(tmp_path, monkeypatch, checkpoint=True)
    unit = _units(shard_map, 0)[0]
    block = {"source": "request", "lines": LINES, "sha256": "sha256:" + "0" * 64}
    _edit(
        artifacts / "checkpoint.json",
        lambda d: d.update(
            worker_ngspice_init={"observations": [block], "corners": {unit: 0}}
        ),
    )
    for job_id in _jobs(shard_map):
        fleet.runner.outputs_by_job[job_id] = {}
    _stop_at(monkeypatch, "checkpoint", lambda: _run(path, artifacts, **ADOPT))

    report = _run(path, artifacts, **ADOPT)

    assert len(_samples(fleet)) == 6  # that unit and the lost shard's five
    assert [u["corner_id"] for u in _block(report)["unverified_units"]] == [unit]
    assert len(_block(report)["asserted_units"]) == 24


@pytest.mark.parametrize("write", sorted(WRITES))
def test_interrupted_legacy_fingerprint_adoption_keeps_its_evidence(
    tmp_path, monkeypatch, write
):
    campaign = legacy_campaign(tmp_path, monkeypatch, attributed=True)
    adopt = {"resume": True, "adopt_legacy_fingerprint": True}
    _stop_at(monkeypatch, write, lambda: campaign.run(**adopt))
    # The checkpointed jobs' outputs are gone: only the checkpoint has them.
    for shard in CHECKPOINTED:
        campaign.fleet.runner.outputs_by_job[campaign.jobs[shard]] = {}

    report = campaign.run(**adopt)

    assert report["status"] == "pass"
    assert sorted(campaign.fleet.uploaded_ids()) == sorted(units(campaign, FAILED))
    block = report["environment"]["remote"]["legacy_fingerprint"]
    assert block["verified_units"] == sorted(units(campaign, CHECKPOINTED + RETAINED))
    assert block["unverified_units"] == []
