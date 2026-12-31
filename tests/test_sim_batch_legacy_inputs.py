"""Legacy blocking adoption: model inputs read in place, jobs the old client
left ``pending``, and verdicts a harvest could not save."""

from __future__ import annotations

import json

import pytest

from helpers.legacy_fingerprint_campaign import FAILED, all_units, passed, units
from klayout_tools import sim_batch_init_lines as init
from klayout_tools.sim import SimError
from test_sim_batch_legacy_blocking import (
    ADOPT,
    LINES,
    _campaign,
    _edit,
    _refused,
    _worker,
)

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


@pytest.mark.parametrize(
    "card",
    [
        ".include nested.lib",
        ".INC nested.lib",
        ".lib nested.lib tt",
        ".lib\n+ nested.lib tt",
        ".control\nsource nested.lib\n.endc",
        '.model src filesource (file="nested.lib")',
    ],
)
def test_unstaged_library_dependency_blocks_adoption(tmp_path, monkeypatch, card):
    campaign = _campaign(tmp_path, monkeypatch, library=True, card=card, stage=False)
    assert "models.lib: " in _refused(campaign, **ADOPT)


def test_parameter_file_blocks_adoption(tmp_path, monkeypatch):
    campaign = _campaign(tmp_path, monkeypatch, library=True, stage=False, param=True)
    assert "design.spice" in _refused(campaign, **ADOPT)


@pytest.mark.parametrize("bad", ["reversed", "unseeded"])
def test_job_left_pending_by_the_old_client_is_still_checked(
    tmp_path, monkeypatch, bad
):
    campaign = _campaign(tmp_path, monkeypatch)
    # The old client warned and continued when it could not record a launch.
    _edit(
        campaign.map_path,
        lambda d: [shard.update(state="pending") for shard in d["shards"]],
    )
    if bad == "reversed":
        _worker(campaign, 0, lines=LINES[::-1])
        rejected = campaign.units[0]
    else:
        _worker(campaign, 0, edit=lambda rows: rows[0].pop("monte_carlo"))
        rejected = campaign.units[0][:1]

    report = campaign.run(**ADOPT)

    block = report["environment"]["remote"][init.REPORT_KEY]
    assert [r["corner_id"] for r in block["unverified_units"]] == sorted(rejected)
    assert set(rejected).isdisjoint(passed(report))
    assert sorted(campaign.fleet.uploaded_ids()) == sorted(units(campaign, FAILED))

    # Dispatch read the job, so the next resume submits what it set aside.
    campaign.fleet.uploads.clear()
    assert passed(campaign.run(resume=True)) == all_units(campaign)
    assert sorted(campaign.fleet.uploaded_ids()) == sorted(rejected)


def test_harvest_rejection_survives_a_failed_map_write(tmp_path, monkeypatch):
    from klayout_tools import sim_batch_shard_map

    campaign = _campaign(tmp_path, monkeypatch)
    _worker(campaign, 0, lines=LINES[::-1])
    publish = sim_batch_shard_map._publish_batch_json

    def fail_verdict(path, document):
        if document.get(init.ADOPTED_KEY, {}).get("unverified_units"):
            raise OSError("disk full")
        return publish(path, document)

    with monkeypatch.context() as failed:
        failed.setattr(sim_batch_shard_map, "_publish_batch_json", fail_verdict)
        with pytest.raises(SimError, match="could not save"):
            campaign.run(**ADOPT)
    assert campaign.fleet.uploads == []
    checking = campaign.read_map()[init.ADOPTED_KEY]["checking_units"]
    assert set(campaign.units[0]) <= set(checking)

    # The observation has gone: the assertion alone must not revive the draws.
    outputs = campaign.fleet.runner.outputs_by_job[campaign.jobs[0]]
    old = json.loads(outputs["report.json"])
    del old["environment"]["ngspice_init"]
    outputs["report.json"] = json.dumps(old)
    report = campaign.run(resume=True)

    assert passed(report) == all_units(campaign)
    assert set(campaign.units[0]) <= set(campaign.fleet.uploaded_ids())
    assert "checking_units" not in json.dumps(report)
