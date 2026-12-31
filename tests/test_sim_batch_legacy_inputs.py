"""Legacy blocking adoption: model inputs read in place, jobs the old client
left ``pending``, and verdicts a harvest could not save."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from helpers.legacy_fingerprint_campaign import FAILED, all_units, passed, units
from klayout_tools import sim_batch_complete
from klayout_tools import sim_batch_init_lines as init
from klayout_tools.sim import SimError
from klayout_tools.sim_batch_content_identity import unkeyed_legacy_models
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
        ".lib nested.lib\n* device section\n+ tt",
        ".lib nested.lib\n\n$ device section\n+ tt",
        ".lib nested.lib \\\\\ntt",
        ".library nested.lib tt",
        '.model t table2d (file="nested.lib")',
        ".control\nsource nested.lib\n.endc",
        '.model src filesource (file="nested.lib")',
    ],
)
def test_unstaged_library_dependency_blocks_adoption(tmp_path, monkeypatch, card):
    campaign = _campaign(tmp_path, monkeypatch, library=True, card=card, stage=False)
    assert "models.lib: " in _refused(campaign, **ADOPT)


@pytest.mark.parametrize(("mode", "refused"), [("hsa", 0), ("psa", 1), ("lt", 1)])
def test_inline_library_modes_read_any_lib_card(tmp_path, mode, refused):
    library = tmp_path / "models.lib"
    library.write_text(".lib tt\n.param k=1\n.endl tt\n")
    resolved = SimpleNamespace(
        param_file=None,
        models_lib=str(library),
        corner_section_libs=(),
        request={"options": {"ngspice_init": [f"set ngbehavior={mode}"]}},
    )
    assert len(unkeyed_legacy_models(resolved)) == refused


def test_completion_record_blocks_a_fresh_adoption(tmp_path, monkeypatch):
    campaign = _campaign(tmp_path, monkeypatch)
    old_map = campaign.map_path.read_bytes()
    campaign.run(**ADOPT)
    record = Path(sim_batch_complete.record_path(str(campaign.artifacts)))
    saved = record.read_bytes()
    # The record now belongs to a run other than the restored map's.
    campaign.map_path.write_bytes(old_map)
    _edit(campaign.path, lambda r: r["options"].update(retry_on_convergence_error=True))
    _worker(campaign, 0, lines=LINES[::-1])
    campaign.fleet.uploads.clear()

    with pytest.raises(SimError, match="cannot be tied"):
        campaign.run(**ADOPT)

    assert campaign.map_path.read_bytes() == old_map
    assert record.read_bytes() == saved
    assert campaign.fleet.uploads == []
    record.unlink()
    report = campaign.run(**ADOPT)
    block = report["environment"]["remote"][init.REPORT_KEY]
    assert {r["corner_id"] for r in block["unverified_units"]} == set(campaign.units[0])


@pytest.mark.parametrize("expired", [True, False], ids=["outputs-gone", "readable"])
def test_interrupted_harvest_does_not_reuse_reserved_draws(
    tmp_path, monkeypatch, expired
):
    from klayout_tools import sim_batch_harvest

    campaign = _campaign(tmp_path, monkeypatch)

    def stop(*args, **kwargs):
        raise KeyboardInterrupt

    # The failed shard's replacement fails too, so the campaign stays open.
    campaign.fleet.fail_uploads = {1}
    campaign.run(**ADOPT)
    campaign.fleet.fail_uploads.clear()
    saved = json.loads(campaign.checkpoint_path.read_text())["completed"]
    assert set(campaign.units[0]) <= set(saved)

    # Stop with the reservation on disk and its checkpoint rows still there.
    _worker(campaign, 0, lines=LINES[::-1])
    with monkeypatch.context() as stopped:
        stopped.setattr(sim_batch_harvest, "HARVEST_MAX_CONCURRENT", 1)
        stopped.setattr(init.InitAdoption, "merge", stop)
        with pytest.raises(KeyboardInterrupt):
            campaign.run(resume=True)
    # The pool may have started another shard before it cancelled the rest.
    checking = set(campaign.read_map()[init.ADOPTED_KEY]["checking_units"])
    assert set(campaign.units[0]) <= checking
    if expired:
        campaign.fleet.runner.outputs_by_job[campaign.jobs[0]] = {}
    campaign.fleet.uploads.clear()

    report = campaign.run(resume=True)

    block = report["environment"]["remote"][init.REPORT_KEY]
    assert {r["corner_id"] for r in block["unverified_units"]} == checking
    assert sorted(campaign.fleet.uploaded_ids()) == sorted(
        checking.union(units(campaign, FAILED))
    )
    assert passed(report) == all_units(campaign)
    assert "checking_units" not in json.dumps(report)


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
