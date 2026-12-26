"""``--resume`` on ``batch`` reuses nothing for a deck whose ``.lib`` the
worker reads from its own PDK (issue #10632).

The submitting host cannot see that file, so corners kept from an earlier run
may come from another version of it. Every place ``--resume`` reuses results
is covered -- shard map, completion record, checkpoint and submit receipt --
for each form of a worker-resolved library, beside two decks that must keep
resuming: one whose library ships with the job and one with no library.
``--attach`` collects all of them. Offline: the fake batch transport stands in
for the fleet.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, uploaded_request_of
from klayout_tools import sim, sim_batch_worker_library, sim_set, sim_staging
from klayout_tools import sim_batch as sb
from klayout_tools.sim import SimError
from klayout_tools.sim_batch_complete import COMPLETE_FILENAME
from klayout_tools.sim_batch_netlist import BatchNetlist
from klayout_tools.sim_checkpoint import restore_checkpoint
from test_sim_batch import _launches, _sim_report, _status
from test_sim_batch_resume_harvest_run import _harvest_run_fixture
from test_sim_set_partial_capacity_retry import _corner_fleet

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

REFUSED = "resume_fingerprint_mismatch"
CIRCUIT = "* divider\n.param vdd=1.0\nVdd vdd 0 DC {vdd}\nR1 vdd out 1k\n"
SECTION = ".lib tt\n.param rload=1k\n.endl tt\n"

#: Decks with a library only the worker reads, and what the message calls it.
WORKER = ["models_pdk_root", "client_pdk_root", "included"]
#: Decks this host can verify in full.
VERIFIED = ["shipped", "no_library"]


def _write_deck(tmp_path: Path, monkeypatch, form: str) -> tuple[dict, str | None]:
    """``body.spice`` in ``form``. Returns the request's ``models`` and the
    worker-resolved library as the message names it. The PDK directory does
    not exist on this host, as on a submitter without the worker's PDK."""
    monkeypatch.delenv("PDK_ROOT", raising=False)
    pdk = tmp_path / "worker-pdk"
    models = {"pdk": "sky130A"}
    named: str | None = f"{pdk}/x.lib"
    card = f'.lib "{pdk}/x.lib" tt\n'
    if form in ("models_pdk_root", "included"):
        models["pdk_root"] = str(pdk)
    if form == "client_pdk_root":
        monkeypatch.setenv("PDK_ROOT", str(pdk))
        named = "$PDK_ROOT/x.lib"
    elif form == "included":
        (tmp_path / "models.inc").write_text(card)
        card = '.include "models.inc"\n'
    elif form in VERIFIED:
        (tmp_path / "local.lib").write_text(SECTION)
        card = '.lib "local.lib" tt\n' if form == "shipped" else ""
        named = None
    (tmp_path / "body.spice").write_text(CIRCUIT + card)
    return models, named


def _fleet(tmp_path, monkeypatch, form, *, cut_off=False, hosts=2):
    """A four-unit run of ``form`` over the fake fleet. With ``cut_off`` the
    second shard's job fails, so two of the four units never ran."""
    runner, run, submitted, artifacts = _harvest_run_fixture(
        tmp_path, monkeypatch, fail_second_shard=cut_off, hosts=hosts
    )
    if hosts == 1:
        # One job carries the request as written, without explicit points.
        units = [f"default/{vdd:.3f}V/27C" for vdd in (1.6, 1.8, 2.0, 2.2)]
        runner.outputs = {"report.json": _sim_report(corner_ids=units)}

        def whole_request(argv, timeout_s):
            if uploaded_request_of(argv) is not None:
                submitted.append(units)
            return runner(argv, timeout_s)

        monkeypatch.setattr(sb, "_run_subprocess", whole_request)
    models, named = _write_deck(tmp_path, monkeypatch, form)
    path = tmp_path / "request.json"
    request = json.loads(path.read_text())
    request["models"] = models
    path.write_text(json.dumps(request))
    return runner, run, submitted, artifacts, named


def _finished(report: dict) -> bool:
    return [corner["status"] for corner in report["corners"]] == ["pass"] * 4


def _reused(report: dict) -> int:
    return report["environment"]["resume"]["resumed_corners"]


def _refused_resume(run, runner, submitted) -> str:
    """The message of a ``--resume`` refused before it touched the fleet."""
    runner.calls.clear()
    submitted.clear()
    with pytest.raises(SimError) as error:
        run(resume=True)
    assert error.value.code == REFUSED
    assert runner.calls == [] and submitted == []
    return str(error.value)


# --------------------------------------------------------------------------- #
# Sharded runs: the shard map and the completion record.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("form", WORKER)
def test_resume_refuses_the_shard_map_of_a_cut_off_run(
    tmp_path, monkeypatch, capsys, form
):
    runner, run, submitted, artifacts, named = _fleet(
        tmp_path, monkeypatch, form, cut_off=True
    )
    first = run()
    assert first["environment"]["remote"]["unrun_units"] == 2
    shard_map = artifacts / sb.BATCH_SHARDS_FILENAME
    recorded = shard_map.read_bytes()
    assert f"--attach {shard_map} --collect-partial" in capsys.readouterr().err

    message = _refused_resume(run, runner, submitted)

    assert named in message and str(shard_map) in message
    assert shard_map.read_bytes() == recorded

    # The remedy the message names collects what finished and launches nothing.
    assert f"--attach {shard_map} --collect-partial" in message
    partial = run(attach_job_id=str(shard_map), collect_partial=True)
    assert [c["status"] for c in partial["corners"]].count("pass") == 2
    assert _launches(runner) == []


@pytest.mark.parametrize("form", WORKER)
def test_resume_refuses_the_record_of_a_finished_run(tmp_path, monkeypatch, form):
    runner, run, submitted, artifacts, named = _fleet(tmp_path, monkeypatch, form)
    assert _finished(run())
    record = artifacts / COMPLETE_FILENAME
    assert record.is_file()

    message = _refused_resume(run, runner, submitted)

    assert named in message and str(record) in message
    assert "--attach" not in message  # a finished run keeps no shard map

    # Without --resume the request runs again in the same directory.
    assert _finished(run())
    assert len(_launches(runner)) == 2


@pytest.mark.parametrize("form", VERIFIED)
def test_a_verified_deck_still_resumes_a_sharded_run(tmp_path, monkeypatch, form):
    runner, run, submitted, artifacts, _ = _fleet(
        tmp_path, monkeypatch, form, cut_off=True
    )
    run()
    submitted.clear()

    resumed = run(resume=True)

    assert _reused(resumed) == 2 and len(submitted) == 2
    assert (artifacts / COMPLETE_FILENAME).is_file()
    submitted.clear()
    replayed = run(resume=True)
    assert _reused(replayed) == 4 and submitted == []


def test_a_map_of_another_request_keeps_its_own_refusal(tmp_path, monkeypatch):
    runner, run, submitted, artifacts, named = _fleet(
        tmp_path, monkeypatch, WORKER[0], cut_off=True
    )
    run()
    with (tmp_path / "body.spice").open("a") as deck:
        deck.write("R9 out 0 1k\n")

    message = _refused_resume(run, runner, submitted)

    assert "different request" in message and named not in message


def test_a_map_listing_no_shards_holds_nothing_to_refuse(tmp_path, monkeypatch):
    runner, run, submitted, artifacts, _ = _fleet(
        tmp_path, monkeypatch, WORKER[0], cut_off=True
    )
    run()
    shard_map = artifacts / sb.BATCH_SHARDS_FILENAME
    document = json.loads(shard_map.read_text())
    shard_map.write_text(json.dumps({**document, "shards": []}))
    submitted.clear()

    report = run(resume=True)

    assert _reused(report) == 0 and sum(map(len, submitted)) == 4


# --------------------------------------------------------------------------- #
# The checkpoint a `--resume` run leaves, once its shard map is gone.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("form", WORKER + VERIFIED)
def test_resume_sets_aside_a_checkpoint_it_cannot_verify(
    tmp_path, monkeypatch, capsys, form
):
    runner, run, submitted, artifacts, named = _fleet(
        tmp_path, monkeypatch, form, cut_off=True
    )
    run(resume=True)
    (artifacts / sb.BATCH_SHARDS_FILENAME).unlink()
    checkpoint = json.loads((artifacts / "checkpoint.json").read_text())
    assert len(checkpoint["completed"]) == 2
    submitted.clear()
    capsys.readouterr()

    report = run(resume=True)

    assert _finished(report)
    notice = capsys.readouterr().err
    if named is None:
        assert _reused(report) == 2 and sum(map(len, submitted)) == 2
        assert "does not reuse" not in notice
    else:
        assert _reused(report) == 0 and sum(map(len, submitted)) == 4
        assert "does not reuse 2 checkpointed corner(s)" in notice
        assert named in notice


# --------------------------------------------------------------------------- #
# Unsharded runs: the submit receipt.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("form", WORKER + VERIFIED)
def test_resume_of_a_finished_single_job(tmp_path, monkeypatch, capsys, form):
    runner, run, submitted, artifacts, named = _fleet(
        tmp_path, monkeypatch, form, hosts=1
    )
    old_job = run()["environment"]["remote"]["job_id"]
    runner.calls.clear()
    capsys.readouterr()

    if named is None:
        report = run(resume=True)
        assert report["environment"]["remote"]["job_id"] == old_job
        assert _launches(runner) == []
        assert f"re-attaching to batch job {old_job}" in capsys.readouterr().err
        return

    message = _refused_resume(run, runner, submitted)
    assert named in message and f"--attach {old_job}" in message
    old = run(attach_job_id=old_job)
    assert old["environment"]["remote"]["job_id"] == old_job
    assert _launches(runner) == []

    assert run()["environment"]["remote"]["job_id"] != old_job
    assert len(_launches(runner)) == 1


@pytest.mark.parametrize("state", ["running", "interrupted"])
@pytest.mark.parametrize("batch_set", [False, True], ids=["single", "set"])
def test_repeated_resume_leaves_the_original_job_alone(
    tmp_path, monkeypatch, state, batch_set
):
    runner, run, submitted, artifacts, named = _fleet(
        tmp_path, monkeypatch, WORKER[0], hosts=1
    )
    path = tmp_path / "request.json"
    request = json.loads(path.read_text())
    request["batch"].update(poll_timeout_s=0.1, interrupted_grace_s=0.001)
    path.write_text(json.dumps(request))
    runner.default = fake_completed(_status(state))

    def member(**kwargs):
        return sim_set.run_sim_set(
            [str(path)], outdir=str(tmp_path / "set"), hosts=1, **kwargs
        )["requests"][0]

    if batch_set:
        entry = member()
        report = json.loads(Path(entry["report"]).read_text())
        artifacts = Path(entry["report"]).parent
    else:
        report = run()
    code = "batch_poll_timeout" if state == "running" else "batch_job_interrupted"
    assert report["corners"][0]["diagnostics"][0]["code"] == code
    job = report["environment"]["remote"]["job_id"]
    receipt = artifacts / sb.BATCH_RECEIPT_FILENAME
    saved = receipt.read_bytes()
    assert len(_launches(runner)) == 1
    for _ in range(2):
        if batch_set:
            error = member(resume=True)["error"]
            assert error["code"] == REFUSED
            message = error["message"]
        else:
            with pytest.raises(SimError) as exc:
                run(resume=True)
            assert exc.value.code == REFUSED
            message = str(exc.value)
        assert named in message and f"--attach {job}" in message
        assert len(_launches(runner)) == len(submitted) == 1
        assert receipt.read_bytes() == saved


@pytest.mark.parametrize("receipt", [None, {"job_id": 12}])
def test_resume_without_a_recorded_job_submits_once(
    tmp_path, monkeypatch, capsys, receipt
):
    _, run, submitted, artifacts, _ = _fleet(tmp_path, monkeypatch, WORKER[0], hosts=1)
    if receipt is not None:
        artifacts.mkdir()
        (artifacts / sb.BATCH_RECEIPT_FILENAME).write_text(json.dumps(receipt))

    assert _finished(run(resume=True))

    assert len(submitted) == 1
    assert ".lib" not in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# `--attach` collects a submission of an unchanged deck, whatever its library.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("form", WORKER + VERIFIED)
@pytest.mark.parametrize("hosts", [1, 2], ids=["single", "sharded"])
def test_attach_collects_an_unchanged_submission(tmp_path, monkeypatch, form, hosts):
    runner, run, submitted, artifacts, _ = _fleet(
        tmp_path, monkeypatch, form, hosts=hosts
    )
    submission = run(submit_only=True)
    target = submission["job_id"] if hosts == 1 else submission["manifest_path"]
    runner.calls.clear()

    report = run(attach_job_id=target)

    assert _finished(report)
    assert _launches(runner) == []


# --------------------------------------------------------------------------- #
# What staging records, and what it leaves alone.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("form", WORKER + VERIFIED)
def test_the_shared_resume_key_does_not_move(tmp_path, monkeypatch, form):
    models, named = _write_deck(tmp_path, monkeypatch, form)

    def capture():
        return BatchNetlist.capture({"models": models}, str(tmp_path / "body.spice"))

    netlist = capture()
    assert netlist.require_staged().worker_libraries == ((named,) if named else ())
    key = netlist.closure_key()
    assert key == capture().closure_key()
    # Only files that ship with the job are keyed: models.inc or local.lib.
    assert [set(entry) for entry in key] == (
        [{"sha256"}] if form in ("included", "shipped") else []
    )


def test_every_worker_resolved_library_is_recorded_once(tmp_path, monkeypatch):
    """A shipped library's selected section can call the worker's too, and a
    ``$VAR`` path is the worker's to expand. Another section's calls are not
    read, and an instance scan follows no library."""
    monkeypatch.delenv("PDK_ROOT", raising=False)
    pdk = tmp_path / "worker-pdk"
    (tmp_path / "local.lib").write_text(
        f'.lib tt\n.lib "{pdk}/x.lib" tt\n.endl tt\n'
        f'.lib ff\n.lib "{pdk}/unused.lib" ff\n.endl ff\n'
    )
    deck = tmp_path / "body.spice"
    deck.write_text(
        '* t\n.lib "local.lib" tt\n.lib $MODELS/y.lib tt\n'
        f'.lib "{pdk}/x.lib" tt\n.lib "{pdk}/x.lib" ff\n'
    )

    def stage(**kwargs):
        return sim_staging.stage_netlist(
            str(deck), netlist_staged_name="netlist.cir", roots=(str(pdk),), **kwargs
        )

    assert sorted(stage().worker_libraries) == ["$MODELS/y.lib", f"{pdk}/x.lib"]
    assert stage(design_only=True).worker_libraries == ()


# --------------------------------------------------------------------------- #
# A retry inside one batch set continues its own run.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("resume", [False, True])
def test_retry_interrupted_keeps_the_units_its_own_run_finished(
    tmp_path, monkeypatch, resume
):
    runner, _, submitted, _, _ = _fleet(tmp_path, monkeypatch, WORKER[0], cut_off=True)
    path = tmp_path / "request.json"
    out = tmp_path / "set"
    real_run = sim.run_sim
    attempts = []

    def first_attempt_is_interrupted(*args, **kwargs):
        report = real_run(*args, **kwargs)
        attempts.append(kwargs.get("resume"))
        if len(attempts) == 1:
            if resume:
                # Require checkpoint reuse without a shard map to harvest.
                (Path(kwargs["artifacts_dir"]) / sb.BATCH_SHARDS_FILENAME).unlink()
            for corner in report["corners"]:
                for diagnostic in corner["diagnostics"]:
                    diagnostic["code"] = sb.BATCH_JOB_INTERRUPTED_CODE
        return report

    def run_set(**kwargs):
        return sim_set.run_sim_set(
            [str(path)],
            outdir=str(out),
            run=first_attempt_is_interrupted,
            hosts=2,
            sleep=lambda _: None,
            **kwargs,
        )

    entry = run_set(retry_interrupted=1, resume=resume)["requests"][0]

    assert entry["error"] is None and entry["interrupted_retries"] == 1
    assert attempts == [resume, True]
    report = json.loads(Path(entry["report"]).read_text())
    assert _finished(report) and _reused(report) == 2

    # A later `--resume` of the same set is not that run any more.
    submitted.clear()
    entry = run_set(resume=True)["requests"][0]
    assert entry["error"]["code"] == REFUSED and submitted == []


def test_fresh_checkpoint_write_excludes_discarded_units(tmp_path, monkeypatch):
    models, _ = _write_deck(tmp_path, monkeypatch, WORKER[0])
    netlist = BatchNetlist.capture({"models": models}, str(tmp_path / "body.spice"))
    path = tmp_path / "checkpoint.json"
    _, _, checkpoint = restore_checkpoint(str(path), "fingerprint")
    checkpoint.record("old", {"status": "pass"}, "46")
    restored = sim_batch_worker_library.open_worker_checkpoint(
        str(path), "fingerprint", netlist
    )
    restored.record("fresh", {"status": "pass"}, None)

    saved = json.loads(path.read_text())
    assert set(saved["completed"]) == {"fresh"}
    assert saved["engine_version"] is None


def test_a_set_aside_corner_keeps_no_library_hash(tmp_path, monkeypatch):
    """A rerun corner must not inherit the set-aside run's ``models.lib``."""
    models, _ = _write_deck(tmp_path, monkeypatch, WORKER[0])
    netlist = BatchNetlist.capture({"models": models}, str(tmp_path / "body.spice"))
    path = tmp_path / "checkpoint.json"
    _, _, checkpoint = restore_checkpoint(str(path), "fingerprint")
    checkpoint.record_many([("unit", {"status": "pass"})], "46", {"unit": "a" * 64})
    restored = sim_batch_worker_library.open_worker_checkpoint(
        str(path), "fingerprint", netlist
    )
    assert restored.worker_models_lib == {}
    restored.record("unit", {"status": "pass"}, None)

    assert "worker_models_lib_sha256" not in json.loads(path.read_text())


def test_capacity_retry_preserves_its_checkpoint_and_collected_shard(
    tmp_path, monkeypatch, capsys
):
    path, submitted, jobs, cancelled = _corner_fleet(tmp_path, monkeypatch, retries=1)
    models, _ = _write_deck(tmp_path, monkeypatch, WORKER[0])
    request = json.loads(path.read_text())
    path.write_text(json.dumps({**request, "models": models}))

    entry = sim_set.run_sim_set(
        [str(path)],
        outdir=str(tmp_path / "set"),
        capacity_wait_s=0,
        capacity_retries=1,
        member_capacity_retries=0,
        resume=True,
        sleep=lambda _: None,
    )["requests"][0]

    assert entry["error"] is None and entry["capacity_retries"] == 1
    assert json.loads(Path(entry["report"]).read_text())["errored"] == 0
    assert len(jobs) == 3 and cancelled == jobs[1:2]
    assert submitted[jobs[2]] == submitted[jobs[1]] != submitted[jobs[0]]
    assert "does not reuse" not in capsys.readouterr().err
