"""A retained legacy job's result is verified on every route into a report or
checkpoint, and ``--adopt-legacy-fingerprint`` writes only what it has
validated (issue #11555). The campaign fixture is
:mod:`helpers.legacy_fingerprint_campaign`.
"""

from __future__ import annotations

import json

import pytest

from helpers.legacy_fingerprint_campaign import (
    FAILED,
    all_units,
    bytes_of,
    legacy_campaign,
    passed,
    units,
)
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim_batch as sb
from klayout_tools import (
    sim_batch_complete,
    sim_batch_launch_seen,
    sim_batch_resume,
)
from klayout_tools import sim_batch_legacy_fingerprint as legacy
from klayout_tools.sim import SimError
from klayout_tools.sim_checkpoint_file import FINGERPRINT_SCHEME_KEY
from test_sim_batch import _status

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

MISMATCH = "resume_fingerprint_mismatch"


def _shift_process_seed(sample):
    def mutate(corner, point):
        if point.sample_index == sample:
            corner["monte_carlo"]["process_seed"] += 1

    return mutate


def _unverified(report) -> dict[str, str]:
    block = report["environment"]["remote"]["legacy_fingerprint"]
    assert not {r["corner_id"] for r in block["unverified_units"]} & set(
        block["verified_units"]
    )
    return {row["corner_id"]: row["reason"] for row in block["unverified_units"]}


def test_a_shard_the_dispatch_reattaches_is_verified_too(tmp_path, monkeypatch):
    campaign = legacy_campaign(tmp_path, monkeypatch, mutate=_shift_process_seed(0))
    running = [campaign.jobs[0]]  # the harvest sees it at work; the poll, done

    def transport(argv, timeout_s):
        joined = " ".join(argv)
        if running and joined.endswith("status.json -") and running[0] in joined:
            running.pop()
            return fake_completed(_status("running"))
        return campaign.fleet(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", transport)

    report = campaign.run(resume=True, adopt_legacy_fingerprint=True)

    bad = campaign.units[0][0]
    assert not running and report["status"] != "pass"
    assert bad not in passed(report)
    assert _unverified(report) == {bad: legacy.OTHER_SEEDS}


@pytest.mark.parametrize("flag", [False, True])
def test_an_attach_after_an_unfinished_adoption_still_verifies(
    tmp_path, monkeypatch, flag
):
    campaign = legacy_campaign(tmp_path, monkeypatch, mutate=_shift_process_seed(15))

    def interrupted(**_):
        raise KeyboardInterrupt

    with monkeypatch.context() as patched:
        patched.setattr(sim_batch_resume, "harvest_resume_shard_map", interrupted)
        with pytest.raises(KeyboardInterrupt):
            campaign.run(resume=True, adopt_legacy_fingerprint=True)
    assert legacy.ADOPTED_KEY in campaign.read_map()
    before = bytes_of(campaign)

    report = campaign.run(
        attach_job_id=str(campaign.map_path),
        collect_partial=True,
        adopt_legacy_fingerprint=flag,
    )

    bad = campaign.units[3][0]
    assert bad not in passed(report)
    assert _unverified(report) == {bad: legacy.OTHER_SEEDS}
    if flag:
        assert bytes_of(campaign) == before

    one_job = campaign.run(attach_job_id=campaign.jobs[3])

    assert bad not in passed(one_job)
    assert _unverified(one_job) == {bad: legacy.OTHER_SEEDS}


def test_a_job_attach_without_an_adoption_refuses_other_seeds(tmp_path, monkeypatch):
    """Other seeds are left to the legacy check only beside an adopted map."""
    campaign = legacy_campaign(tmp_path, monkeypatch, mutate=_shift_process_seed(15))
    assert legacy.ADOPTED_KEY not in campaign.read_map()

    with pytest.raises(SimError) as err:
        campaign.run(attach_job_id=campaign.jobs[3])

    assert err.value.code == "batch_report_invalid"
    assert "does not match its requested unit's coordinates" in str(err.value)
    assert repr(campaign.units[3][0]) in str(err.value)


@pytest.mark.parametrize("digest", [None, "0" * 64])
def test_a_checkpoint_not_recording_this_request_is_not_adopted(
    tmp_path, monkeypatch, digest
):
    campaign = legacy_campaign(tmp_path, monkeypatch)
    saved = json.loads(campaign.checkpoint_path.read_text())
    for corner in saved["completed"].values():
        corner["measurements"][0]["value"] = 2.0  # another campaign's numbers
    if digest is not None:
        saved["request_sha256"] = digest
    campaign.checkpoint_path.write_text(json.dumps(saved))

    report = campaign.run(resume=True, adopt_legacy_fingerprint=True)

    assert passed(report) == all_units(campaign)
    assert {c["measurements"][0]["value"] for c in report["corners"]} == {1.0}
    assert sorted(campaign.fleet.uploaded_ids()) == sorted(units(campaign, FAILED))


@pytest.mark.parametrize("damage", ["a shard without a job id", "another scheme"])
def test_a_refused_adoption_rewrites_neither_file(tmp_path, monkeypatch, damage):
    campaign = legacy_campaign(tmp_path, monkeypatch, attributed=True)
    document = campaign.read_map()
    if damage == "another scheme":
        document[FINGERPRINT_SCHEME_KEY] = 99
    else:
        del document["shards"][-1]["job_id"]
    campaign.map_path.write_text(json.dumps(document))
    before = bytes_of(campaign)

    with pytest.raises(SimError) as err:
        campaign.run(resume=True, adopt_legacy_fingerprint=True)

    assert err.value.code == MISMATCH
    assert campaign.fleet.uploads == [] and bytes_of(campaign) == before


def test_an_adoption_interrupted_between_its_writes_can_be_repeated(
    tmp_path, monkeypatch
):
    campaign = legacy_campaign(tmp_path, monkeypatch, attributed=True)
    before = campaign.map_path.read_bytes()

    def interrupted(*_):
        raise KeyboardInterrupt

    with monkeypatch.context() as patched:
        patched.setattr(sim_batch_launch_seen, "publish_shard_map", interrupted)
        with pytest.raises(KeyboardInterrupt):
            campaign.run(resume=True, adopt_legacy_fingerprint=True)
    assert campaign.map_path.read_bytes() == before

    report = campaign.run(resume=True, adopt_legacy_fingerprint=True)

    assert passed(report) == all_units(campaign)
    assert sorted(campaign.fleet.uploaded_ids()) == sorted(units(campaign, FAILED))


def test_a_checkpoint_only_completion_keeps_the_adoption_record(tmp_path, monkeypatch):
    campaign = legacy_campaign(
        tmp_path, monkeypatch, checkpointed=range(6), attributed=True
    )

    report = campaign.run(resume=True, adopt_legacy_fingerprint=True)

    assert passed(report) == all_units(campaign) and campaign.fleet.uploads == []
    block = report["environment"]["remote"]["legacy_fingerprint"]
    assert block["stored_fingerprint"] == campaign.stored
    assert block["verified_units"] == all_units(campaign)
    assert not campaign.map_path.exists()
    record = sim_batch_complete.record_path(str(campaign.artifacts))
    with open(record, encoding="utf-8") as handle:
        assert json.load(handle)["remote"]["legacy_fingerprint"] == block


def test_a_worker_skip_is_retried_without_counting_as_unverified(tmp_path, monkeypatch):
    """A skipped unit of an adopted shard never ran, so it is no evidence
    either way (#10610): it is verified as such before the harvest drops it."""
    pending = [True]

    def skip_once(corner, point):
        if point.sample_index == 0 and pending:
            pending.clear()
            corner["status"] = "error"
            corner["diagnostics"] = [
                dict(code="budget_exceeded", severity="error", message="skipped")
            ]

    campaign = legacy_campaign(tmp_path, monkeypatch, mutate=skip_once)
    skipped = campaign.units[0][0]

    report = campaign.run(resume=True, adopt_legacy_fingerprint=True)

    assert passed(report) == all_units(campaign)
    assert sorted(campaign.fleet.uploaded_ids()) == sorted(
        [*units(campaign, FAILED), skipped]
    )
    assert _unverified(report) == {}
