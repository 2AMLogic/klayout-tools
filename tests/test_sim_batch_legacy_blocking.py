"""Resume a pre-#8390 blocking campaign with declared ngspice init lines."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from helpers.legacy_fingerprint_campaign import (
    FAILED,
    all_units,
    bytes_of,
    legacy_campaign,
    passed,
    units,
)
from klayout_tools import sim_batch_init_lines as init
from klayout_tools import sim_batch_legacy_fingerprint as legacy
from klayout_tools import sim_batch_shards
from klayout_tools.sim import SimError
from klayout_tools.sim_checkpoint_file import (
    FINGERPRINT_SCHEME,
    FINGERPRINT_SCHEME_KEY,
    INIT_KEYED,
)

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

LINES = ["set ngbehavior=hsa", "set measureprec=12"]
ADOPT = {"resume": True, "adopt_legacy_fingerprint": True}


def _edit(path, update):
    path = Path(path)
    document = json.loads(path.read_text())
    update(document)
    path.write_text(json.dumps(document))


def _campaign(
    tmp_path,
    monkeypatch,
    *,
    include=False,
    library=False,
    nested=False,
    pin=None,
    card=None,
    deck_card=None,
    param=False,
    stage=True,
):
    def prepare(directory):
        def configure(request):
            options = request.setdefault("options", {})
            options["ngspice_init"] = LINES
            if pin:
                options["threads_per_worker"] = pin
            if library:
                model = ".param k=1"
                if nested or card:
                    (directory / "nested.lib").write_text(model + "\n")
                    model = card or ".include nested.lib"
                (directory / "models.lib").write_text(f".lib tt\n{model}\n.endl tt\n")
                request["models"] = {"lib": "models.lib"}
                request["corners"] = {"process": ["tt"]}
                if param:
                    (directory / "design.spice").write_text(".param g=1\n")
                    request["models"]["param_file"] = "design.spice"
                options["stage_model_inputs"] = stage

        _edit(directory / "req.json", configure)
        if deck_card:
            body = directory / "body.spice"
            body.write_text(deck_card + "\n" + body.read_text())
        if include:
            (directory / "inc.spice").write_text("* included\n")
            body = directory / "body.spice"
            body.write_text(body.read_text() + ".include inc.spice\n")

    return legacy_campaign(
        tmp_path,
        monkeypatch,
        prepare=prepare,
        blocking=True,
        artifacts=tmp_path / "req",
    )


def _worker(
    campaign, shard, *, lines=None, source="request", digest=None, pin=None, edit=None
):
    outputs = campaign.fleet.runner.outputs_by_job[campaign.jobs[shard]]
    report = json.loads(outputs["report.json"])
    if lines is not None or source != "request":
        if digest is None and lines is not None:
            digest = (
                "sha256:"
                + hashlib.sha256("".join(x + "\n" for x in lines).encode()).hexdigest()
            )
        report["environment"].update(
            ngspice_init={"source": source, "lines": lines, "sha256": digest},
            threads_per_worker=pin,
        )
    if edit:
        edit(report["corners"])
    outputs["report.json"] = json.dumps(report)


def test_resume_reuses_only_matching_units_and_keeps_the_evidence(
    tmp_path, monkeypatch
):
    campaign = _campaign(tmp_path, monkeypatch)
    _worker(campaign, 0, lines=["set num_threads=1", *LINES], pin=1)
    _worker(campaign, 1, lines=LINES[::-1])
    _worker(campaign, 3, edit=lambda rows: rows[0].pop("monte_carlo"))
    _worker(
        campaign,
        4,
        lines=LINES,
        edit=lambda rows: rows[0]["monte_carlo"].update(seed=-1),
    )
    # Shard 5 reported seeds but no init observation, and shard 2 never finished.
    campaign.fleet.fail_uploads = {1}
    first = campaign.run(**ADOPT)

    expected = {
        **dict.fromkeys(campaign.units[1], init.OTHER_LINES),
        campaign.units[3][0]: legacy.NO_EVIDENCE,
        campaign.units[4][0]: legacy.OTHER_SEEDS,
    }
    assert sorted(campaign.fleet.uploaded_ids()) == sorted(
        [*expected, *units(campaign, FAILED)]
    )
    block = first["environment"]["remote"][init.REPORT_KEY]
    assert {r["corner_id"]: r["reason"] for r in block["unverified_units"]} == expected
    assert block["worker_verified_units"] == sorted(
        campaign.units[0] + campaign.units[4][1:]
    )
    assert block["asserted_units"] == sorted(campaign.units[3][1:] + campaign.units[5])
    assertion = block["pre_8390"]
    assert assertion == {
        "stored_fingerprint": campaign.stored,
        "ngspice_init": LINES,
        "drawn_seeds": "worker_evidence",
        "unkeyed_request_settings": "user_assertion",
        "asserted_request_sha256": sim_batch_shards.resume_request_sha256(
            json.loads(Path(campaign.path).read_text())
        ),
    }
    document = campaign.read_map()
    assert document[FINGERPRINT_SCHEME_KEY] == FINGERPRINT_SCHEME
    assert document["fingerprint"] != campaign.stored
    assert "request_sha256" not in document and INIT_KEYED not in document
    assert document[init.ADOPTED_KEY] == {
        "job_ids": list(campaign.jobs.values()),
        **block,
    }

    outstanding = set(all_units(campaign)) - set(passed(first))
    campaign.fleet.uploads.clear()
    campaign.fleet.fail_uploads.clear()
    again = campaign.run(resume=True)
    assert sorted(campaign.fleet.uploaded_ids()) == sorted(outstanding)
    assert passed(again) == all_units(campaign)
    assert again["environment"]["remote"][init.REPORT_KEY] == block
    campaign.fleet.uploads.clear()
    assert campaign.run(resume=True)["environment"]["remote"][init.REPORT_KEY] == block
    assert campaign.fleet.uploads == []


def _refused(campaign, **run):
    before = bytes_of(campaign)
    with pytest.raises(SimError) as err:
        campaign.run(**run)
    assert err.value.code == "resume_fingerprint_mismatch"
    assert bytes_of(campaign) == before
    assert campaign.fleet.uploads == [] and campaign.fleet.launches() == 0
    assert legacy.FLAG in str(err.value)
    assert "delete" not in str(err.value)
    return str(err.value)


@pytest.mark.parametrize("attach", [False, True])
def test_refusal_points_to_resume_and_preserves_the_map(tmp_path, monkeypatch, attach):
    campaign = _campaign(tmp_path, monkeypatch)
    run = (
        {"attach_job_id": str(campaign.map_path), "collect_partial": True}
        if attach
        else {"resume": True}
    )
    assert "--resume --adopt-legacy-fingerprint" in _refused(campaign, **run)


@pytest.mark.parametrize(
    "change",
    [
        "deck",
        "library",
        "measurement",
        "include",
        "request_sha256",
        "dispatch_request_sha256",
        "malformed_shards",
    ],
)
def test_assertion_cannot_override_other_identity_checks(tmp_path, monkeypatch, change):
    campaign = _campaign(
        tmp_path, monkeypatch, include=change == "include", library=change == "library"
    )
    if change == "deck":
        (tmp_path / "body.spice").write_text("* edited\nR1 a 0 2k\n.end\n")
    elif change == "library":
        (tmp_path / "models.lib").write_text("* edited models\n")
    elif change == "measurement":
        _edit(campaign.path, lambda r: r["measurements"][0].update(expr="v(out2)"))
    elif change.endswith("sha256"):
        _edit(campaign.map_path, lambda d: d.update({change: "0" * 64}))
    elif change == "malformed_shards":
        _edit(campaign.map_path, lambda d: d["shards"].append(d["shards"][0]))
    _refused(campaign, **ADOPT)


def test_staged_library_dependency_blocks_adoption_before_rewrite(
    tmp_path, monkeypatch
):
    campaign = _campaign(tmp_path, monkeypatch, library=True, nested=True)
    (tmp_path / "nested.lib").write_text(".param k=2\n")

    assert "nested.lib" in _refused(campaign, **ADOPT)


@pytest.mark.parametrize("stage", [False, True])
def test_standalone_library_can_be_adopted(tmp_path, monkeypatch, stage):
    campaign = _campaign(tmp_path, monkeypatch, library=True, stage=stage)
    report = campaign.run(**ADOPT)
    assert passed(report) == all_units(campaign)
    assert sorted(campaign.fleet.uploaded_ids()) == sorted(units(campaign, FAILED))


@pytest.mark.parametrize("interrupt", [False, True])
def test_fresh_assertion_rechecks_a_current_checkpoint(
    tmp_path, monkeypatch, interrupt
):
    from klayout_tools import sim_batch_shard_map

    campaign = _campaign(tmp_path, monkeypatch)
    old_map = campaign.map_path.read_bytes()
    campaign.fleet.fail_uploads = {1}
    campaign.run(**ADOPT)
    checkpoint = json.loads(campaign.checkpoint_path.read_text())
    assert len(checkpoint["completed"]) == 25
    assert "request_sha256" not in checkpoint

    campaign.map_path.write_bytes(old_map)
    _edit(campaign.path, lambda r: r["options"].update(retry_on_convergence_error=True))
    _worker(campaign, 0, lines=LINES[::-1])
    campaign.fleet.fail_uploads.clear()
    campaign.fleet.uploads.clear()
    if interrupt:
        publish = sim_batch_shard_map._publish_batch_json

        def stop_after_rekey(path, document):
            publish(path, document)
            if path == str(campaign.map_path) and init.ADOPTED_KEY in document:
                raise KeyboardInterrupt

        with monkeypatch.context() as stopped:
            stopped.setattr(
                sim_batch_shard_map, "_publish_batch_json", stop_after_rekey
            )
            with pytest.raises(KeyboardInterrupt):
                campaign.run(**ADOPT)
        assert campaign.fleet.uploads == []

    report = campaign.run(**({"resume": True} if interrupt else ADOPT))
    block = report["environment"]["remote"][init.REPORT_KEY]
    assert {r["corner_id"] for r in block["unverified_units"]} == set(campaign.units[0])
    assert block["asserted_units"] == sorted(units(campaign, [1, 3, 4, 5]))
    assert sorted(campaign.fleet.uploaded_ids()) == sorted(
        units(campaign, [0, *FAILED])
    )
    assert passed(report) == all_units(campaign)


@pytest.mark.parametrize("bad_row", ["missing", "duplicate", "foreign"])
def test_incomplete_worker_report_rebills_only_unverified_draws(
    tmp_path, monkeypatch, bad_row
):
    campaign = _campaign(tmp_path, monkeypatch)

    def alter(rows):
        if bad_row == "missing":
            rows.pop(0)
        elif bad_row == "duplicate":
            rows.append(rows[0])
        else:
            rows[0]["corner_id"] = "another-job"

    _worker(campaign, 0, lines=LINES, edit=alter)
    report = campaign.run(**ADOPT)
    block = report["environment"]["remote"][init.REPORT_KEY]
    if bad_row == "foreign":
        rejected = campaign.units[0]
        assert block["worker_verified_units"] == []
    else:
        rejected = campaign.units[0][:1]
        assert block["worker_verified_units"] == sorted(campaign.units[0][1:])
        assert [r["corner_id"] for r in block["unverified_units"]] == rejected
    assert sorted(campaign.fleet.uploaded_ids()) == sorted(
        [*rejected, *units(campaign, FAILED)]
    )
    assert passed(report) == all_units(campaign)


def test_conflicting_partial_and_pinned_init_observations(tmp_path, monkeypatch):
    campaign = _campaign(tmp_path, monkeypatch, pin=3)
    expected = ["set num_threads=3", *LINES]
    _worker(campaign, 0, lines=expected, pin=3)
    _worker(campaign, 1, lines=["set num_threads=2", *LINES], pin=2)
    _worker(campaign, 3, lines=expected, pin=3, digest="sha256:" + "0" * 64)
    _worker(campaign, 4, lines=LINES[::-1], digest="invalid")
    _worker(campaign, 5, source="none")

    report = campaign.run(**ADOPT)

    block = report["environment"]["remote"][init.REPORT_KEY]
    assert block["pre_8390"]["threads_per_worker"] == 3
    assert block["worker_verified_units"] == sorted(campaign.units[0])
    assert block["asserted_units"] == []
    assert {row["corner_id"]: row["reason"] for row in block["unverified_units"]} == {
        **dict.fromkeys(units(campaign, [1, 3, 5]), init.OTHER_LINES),
        **dict.fromkeys(
            campaign.units[4],
            "the worker reported an unreadable ngspice init observation",
        ),
    }
    assert sorted(campaign.fleet.uploaded_ids()) == sorted(units(campaign, range(1, 6)))


@pytest.mark.parametrize(
    "unfinished", [True, False], ids=["shard-map", "completion-record"]
)
def test_later_resume_is_bound_to_the_asserted_settings(
    tmp_path, monkeypatch, unfinished
):
    campaign = _campaign(tmp_path, monkeypatch)
    if unfinished:
        campaign.fleet.fail_uploads = {1}
    campaign.run(**ADOPT)
    _edit(campaign.path, lambda r: r["options"].update(retry_on_convergence_error=True))
    campaign.fleet.uploads.clear()

    with pytest.raises(SimError, match="use the request whose settings were asserted"):
        campaign.run(resume=True)

    assert campaign.fleet.uploads == []


def test_stop_after_checkpointing_keeps_the_units_evidence(tmp_path, monkeypatch):
    from klayout_tools import sim_batch_harvest, sim_batch_resume

    campaign = _campaign(tmp_path, monkeypatch)
    _worker(campaign, 0, lines=["set num_threads=1", *LINES])
    record = sim_batch_resume._record_collected

    def stop_after_first(*args):
        record(*args)
        raise KeyboardInterrupt

    with monkeypatch.context() as stopped:
        stopped.setattr(sim_batch_harvest, "HARVEST_MAX_CONCURRENT", 1)
        stopped.setattr(sim_batch_resume, "_record_collected", stop_after_first)
        with pytest.raises(KeyboardInterrupt):
            campaign.run(**ADOPT)

    verified = sorted(campaign.units[0])
    assert campaign.read_map()[init.ADOPTED_KEY]["worker_verified_units"] == verified
    campaign.fleet.runner.outputs_by_job[campaign.jobs[0]] = {}
    report = campaign.run(resume=True)
    assert (
        report["environment"]["remote"][init.REPORT_KEY]["worker_verified_units"]
        == verified
    )
    assert sorted(campaign.fleet.uploaded_ids()) == sorted(units(campaign, FAILED))


@pytest.mark.parametrize("write_fails", [False, True])
def test_running_job_verdict_is_saved_when_dispatch_collects_it(
    tmp_path, monkeypatch, write_fails
):
    from helpers.subprocess_fakes import fake_completed
    from klayout_tools import sim_batch_shard_map
    from test_sim_batch import _status

    campaign = _campaign(tmp_path, monkeypatch)
    job = campaign.jobs[0]
    _edit(campaign.map_path, lambda d: d["shards"][0].update(state="launched"))
    _worker(campaign, 0, lines=LINES[::-1])
    campaign.fleet.runner.queue(
        f"{job}/status.json", fake_completed(_status("running"))
    )

    if write_fails:
        publish = sim_batch_shard_map._publish_batch_json

        def fail_verdict(path, document):
            if document.get(init.ADOPTED_KEY, {}).get("unverified_units"):
                raise OSError("disk full")
            return publish(path, document)

        with monkeypatch.context() as failed:
            failed.setattr(sim_batch_shard_map, "_publish_batch_json", fail_verdict)
            with pytest.raises(SimError, match="Could not save the adoption verdict"):
                campaign.run(**ADOPT)
        assert set(campaign.units[0]).isdisjoint(
            json.loads(campaign.checkpoint_path.read_text())["completed"]
        )
        assert campaign.read_map()[init.ADOPTED_KEY]["checking_units"] == sorted(
            campaign.units[0]
        )
        outputs = campaign.fleet.runner.outputs_by_job[job]
        old = json.loads(outputs["report.json"])
        del old["environment"]["ngspice_init"]
        outputs["report.json"] = json.dumps(old)
        campaign.fleet.uploads.clear()
        resumed = campaign.run(resume=True)
        assert passed(resumed) == all_units(campaign)
        assert set(campaign.units[0]) <= set(campaign.fleet.uploaded_ids())
        return

    report = campaign.run(**ADOPT)

    block = report["environment"]["remote"][init.REPORT_KEY]
    assert {row["corner_id"] for row in block["unverified_units"]} == set(
        campaign.units[0]
    )
    assert (
        campaign.read_map()[init.ADOPTED_KEY]["unverified_units"]
        == block["unverified_units"]
    )
    assert set(campaign.units[0]).isdisjoint(passed(report))


def test_rejected_job_is_not_revived_if_its_init_observation_disappears(
    tmp_path, monkeypatch
):
    from klayout_tools import sim_batch

    campaign = _campaign(tmp_path, monkeypatch)
    _worker(campaign, 0, source="none")

    def stop_before_dispatch(**_):
        raise KeyboardInterrupt

    with monkeypatch.context() as stopped:
        stopped.setattr(sim_batch, "_run_batch_fleet", stop_before_dispatch)
        with pytest.raises(KeyboardInterrupt):
            campaign.run(**ADOPT)

    outputs = campaign.fleet.runner.outputs_by_job[campaign.jobs[0]]
    report = json.loads(outputs["report.json"])
    del report["environment"]["ngspice_init"]
    outputs["report.json"] = json.dumps(report)
    report = campaign.run(resume=True)
    assert passed(report) == all_units(campaign)
    assert sorted(campaign.fleet.uploaded_ids()) == sorted(
        campaign.units[0] + units(campaign, FAILED)
    )


def test_batch_set_cli_resumes_only_the_outstanding_draws(tmp_path, monkeypatch):
    from klayout_tools.cli import main

    campaign = _campaign(tmp_path, monkeypatch)
    status = main(
        [
            "sim",
            "--batch-set",
            campaign.path,
            "--resume",
            "--adopt-legacy-fingerprint",
            "-o",
            str(tmp_path),
            "--format",
            "json",
        ]
    )

    assert status == 0
    assert sorted(campaign.fleet.uploaded_ids()) == sorted(units(campaign, FAILED))
    report = json.loads((campaign.artifacts / "report.json").read_text())
    assert passed(report) == all_units(campaign)
    assert (
        report["environment"]["remote"][init.REPORT_KEY]["pre_8390"]["ngspice_init"]
        == LINES
    )
