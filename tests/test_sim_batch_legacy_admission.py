"""What ``--adopt-legacy-fingerprint`` accepts as evidence and what it checks
before writing (issue #11555): rows bound to their unit by corner id, no
client-synthesized row, every resume refusal ahead of the rewrite, and the
map-attach flag combination. The campaign fixture is
:mod:`helpers.legacy_fingerprint_campaign`.
"""

from __future__ import annotations

import json

import pytest

from helpers.legacy_fingerprint_campaign import (
    CHECKPOINTED,
    FAILED,
    RETAINED,
    all_units,
    bytes_of,
    legacy_campaign,
    passed,
    units,
)
from klayout_tools import sim_batch_legacy_fingerprint as legacy
from klayout_tools import sim_batch_resume
from klayout_tools.sim import SimError
from klayout_tools.sim_batch_contract import PROFILE_ENV

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

MISMATCH = "resume_fingerprint_mismatch"


def _unverified(report) -> dict[str, str]:
    block = report["environment"]["remote"]["legacy_fingerprint"]
    return {row["corner_id"]: row["reason"] for row in block["unverified_units"]}


def _samples(report) -> dict[str, int]:
    return {c["corner_id"]: c["monte_carlo"]["sample_index"] for c in report["corners"]}


def _drawn(campaign) -> dict[str, int]:
    """``{corner_id: sample_index}`` as the workers ran the campaign."""
    return {
        unit: sample
        for report in campaign.fleet.reports.values()
        for unit, sample in _samples(report).items()
    }


def _rewrite_rows(campaign, shard, edit):
    outputs = campaign.fleet.runner.outputs_by_job[campaign.jobs[shard]]
    report = json.loads(outputs["report.json"])
    report["corners"] = edit(report["corners"])
    outputs["report.json"] = json.dumps(report)


def _rotate_ids(rows):
    ids = [row["corner_id"] for row in rows]
    for row, other in zip(rows, ids[1:] + ids[:1], strict=True):
        row["corner_id"] = other
    return rows


def test_seeds_are_checked_against_the_row_s_corner_id(tmp_path, monkeypatch):
    campaign = legacy_campaign(tmp_path, monkeypatch)
    drawn = _drawn(campaign)
    _rewrite_rows(campaign, 0, _rotate_ids)

    report = campaign.run(resume=True, adopt_legacy_fingerprint=True)

    assert _unverified(report) == dict.fromkeys(campaign.units[0], legacy.OTHER_SEEDS)
    assert sorted(campaign.fleet.uploaded_ids()) == sorted(
        campaign.units[0] + units(campaign, FAILED)
    )
    assert passed(report) == all_units(campaign) and _samples(report) == drawn

    uploads = campaign.fleet.uploaded_ids()
    again = campaign.run(resume=True)

    assert _samples(again) == drawn and campaign.fleet.uploaded_ids() == uploads


def test_reordered_intact_rows_are_all_verified(tmp_path, monkeypatch):
    campaign = legacy_campaign(tmp_path, monkeypatch)
    drawn = _drawn(campaign)
    _rewrite_rows(campaign, 0, lambda rows: rows[::-1])

    report = campaign.run(resume=True, adopt_legacy_fingerprint=True)

    assert _unverified(report) == {}
    assert sorted(campaign.fleet.uploaded_ids()) == sorted(units(campaign, FAILED))
    samples = [c["monte_carlo"]["sample_index"] for c in report["corners"]]
    assert samples == sorted(samples) and _samples(report) == drawn  # request order


def test_a_checkpoint_row_filed_under_another_id_is_not_taken(tmp_path, monkeypatch):
    campaign = legacy_campaign(tmp_path, monkeypatch, attributed=True)
    saved = json.loads(campaign.checkpoint_path.read_text())
    rows = saved["completed"]
    first, second = campaign.units[3][:2]
    rows[first], rows[second] = rows[second], rows[first]
    for unit in (first, second):
        rows[unit]["measurements"][0]["value"] = 2.0
    campaign.checkpoint_path.write_text(json.dumps(saved))

    report = campaign.run(resume=True, adopt_legacy_fingerprint=True)

    assert _unverified(report) == dict.fromkeys((first, second), legacy.NO_EVIDENCE)
    # Read again from their shard job, not taken from the checkpoint's rows.
    assert {c["measurements"][0]["value"] for c in report["corners"]} == {1.0}
    assert passed(report) == all_units(campaign)


def test_rows_the_pdk_gate_synthesized_are_no_evidence(tmp_path, monkeypatch):
    def require_a_pin(directory):
        path = directory / "req.json"
        request = json.loads(path.read_text())
        request["models"]["pdk_expect"] = {"stamp_sha256": "a" * 64}
        request.setdefault("options", {})["require_pdk_match"] = True
        path.write_text(json.dumps(request))

    campaign = legacy_campaign(
        tmp_path,
        monkeypatch,
        prepare=require_a_pin,
        mutate=lambda corner, _: corner.pop("monte_carlo"),
    )

    report = campaign.run(
        attach_job_id=str(campaign.map_path),
        collect_partial=True,
        adopt_legacy_fingerprint=True,
    )

    finished = units(campaign, CHECKPOINTED + RETAINED)
    block = report["environment"]["remote"]["legacy_fingerprint"]
    assert block["verified_units"] == []
    assert _unverified(report) == dict.fromkeys(finished, legacy.NO_EVIDENCE)
    withheld = {
        c["corner_id"]
        for c in report["corners"]
        if any(d["code"] == "pdk_stamp_not_comparable" for d in c["diagnostics"])
    }
    assert withheld == set(finished)  # the gate's reason is still reported


def _refused_before_any_write(campaign, expected):
    before = bytes_of(campaign)

    with pytest.raises(SimError) as err:
        campaign.run(resume=True, adopt_legacy_fingerprint=True)

    assert err.value.code == MISMATCH and expected in str(err.value)
    assert campaign.fleet.uploads == [] and bytes_of(campaign) == before


def test_a_resume_at_another_location_rewrites_neither_file(tmp_path, monkeypatch):
    campaign = legacy_campaign(tmp_path, monkeypatch, attributed=True)
    monkeypatch.setenv(PROFILE_ENV, "another-profile")

    _refused_before_any_write(campaign, "location differs from the map")


def test_a_worker_read_library_refusal_rewrites_neither_file(tmp_path, monkeypatch):
    monkeypatch.delenv("PDK_ROOT", raising=False)

    def load_a_worker_library(directory):
        pdk = directory / "worker-pdk"
        body = directory / "body.spice"
        body.write_text(body.read_text() + f'.lib "{pdk}/x.lib" tt\n')
        path = directory / "req.json"
        request = json.loads(path.read_text())
        request["models"]["pdk_root"] = str(pdk)
        path.write_text(json.dumps(request))

    campaign = legacy_campaign(
        tmp_path, monkeypatch, prepare=load_a_worker_library, attributed=True
    )

    _refused_before_any_write(campaign, ".lib dependencies used by the worker")


def test_a_map_attach_needs_collect_partial_after_migration_too(tmp_path, monkeypatch):
    campaign = legacy_campaign(tmp_path, monkeypatch)

    def interrupted(**_):
        raise KeyboardInterrupt

    with monkeypatch.context() as patched:
        patched.setattr(sim_batch_resume, "harvest_resume_shard_map", interrupted)
        with pytest.raises(KeyboardInterrupt):
            campaign.run(resume=True, adopt_legacy_fingerprint=True)
    document = campaign.read_map()
    assert legacy.ADOPTED_KEY in document
    before = bytes_of(campaign)
    launches = campaign.fleet.launches()

    with pytest.raises(SimError) as err:
        campaign.run(
            attach_job_id=str(campaign.map_path), adopt_legacy_fingerprint=True
        )

    assert "needs --collect-partial" in str(err.value)
    assert bytes_of(campaign) == before and campaign.fleet.launches() == launches
