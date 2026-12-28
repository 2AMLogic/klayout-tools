"""One staged netlist per batch fleet request (issue #8947).

The whole-request preflight stages the netlist once and hands the snapshot to
every fresh shard's job builder, on both fleet submission paths: the blocking
fleet (:func:`sim_batch._run_batch_fleet`) and the sharded ``--submit-only``
(:func:`sim_batch_async.submit_only`).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.batch_status_fakes import missing_until_launched
from helpers.subprocess_fakes import (
    fake_completed,
    uploaded_input_bytes,
    uploaded_request_of,
)
from klayout_tools import sim, sim_staging
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_async as sba
from klayout_tools.cli import main
from klayout_tools.sim_batch_netlist import BatchNetlist
from klayout_tools.sim_checkpoint_file import INIT_KEYED
from test_sim_batch import (
    FAKE_BUCKET,
    _ceiling_request,
    _corner_points,
    _FakeRunner,
    _install_fake_batch_transport,
    _measurements_spec,
    _provision_script,
    _sim_report,
    _status,
    _write_body,
    _write_staged_models,
)
from test_sim_batch_async_hosts import _cli_error, _cli_request

#: What each shard uploads for the nested deck below: the deck and the
#: intermediate under their rewritten flat directives, the leaf byte-for-byte.
STAGED = {
    "netlist.cir": b'* nested\n.include "parts.inc"\n',
    "parts.inc": b'.include "load.inc"\n',
    "load.inc": b"R2 out 0 1000\n",
}

#: The corner points of each shard, in shard order, per submission path.
SHARD_POINTS = {
    "blocking": [[0.0, 1.0], [2.0]],
    "submit_only": [[0.0, 1.0, 2.0, 3.0], [4.0, 5.0, 6.0], [7.0, 8.0, 9.0]],
}

PATHS = ("blocking", "submit_only")


def _write_nested_body(tmp_path: Path) -> Path:
    """``body.spice`` -> ``parts.inc`` -> ``sub/load.inc``: a two-level
    include closure whose leaf is unmodified (so it uploads from captured
    bytes) and whose intermediate is rewritten on staging."""
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "load.inc").write_text("R2 out 0 1000\n")
    (tmp_path / "parts.inc").write_text('.include "sub/load.inc"\n')
    path = tmp_path / "body.spice"
    path.write_text('* nested\n.include "parts.inc"\n')
    return path


def _count_netlist_walks(monkeypatch) -> list[str]:
    """Every real netlist walk (``sim_staging._stage_netlist_with``) made
    while the patch is in force, as the netlist each one walked."""
    walks: list[str] = []
    real = sim_staging._stage_netlist_with

    def _counting(stager, netlist_path, netlist_staged_name):
        walks.append(netlist_path)
        return real(stager, netlist_path, netlist_staged_name)

    monkeypatch.setattr(sim_staging, "_stage_netlist_with", _counting)
    return walks


def _shard_transport(monkeypatch) -> tuple[_FakeRunner, dict[str, tuple[dict, dict]]]:
    """A fake fleet that answers each shard with the report for its own
    units and records, per job id, the worker request it was uploaded with
    and the bytes of every uploaded input."""
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    uploads: dict[str, tuple[dict, dict]] = {}

    def _answer_own_shard(argv, timeout_s):
        captured = uploaded_request_of(argv)
        if captured is not None:
            document, job_id = captured
            uploads[job_id] = (document, uploaded_input_bytes(argv))
            runner.outputs_by_job[job_id] = {
                "report.json": _sim_report(
                    corner_ids=tuple(
                        f"tt_1.800_{int(point['temperature_c'])}"
                        for point in document["_explicit_points"]
                    )
                )
            }
        return runner(argv, timeout_s)

    _install_fake_batch_transport(monkeypatch, runner=runner)
    monkeypatch.setattr(
        sb, "_run_subprocess", missing_until_launched(_answer_own_shard)
    )
    return runner, uploads


def _writes(runner: _FakeRunner, since: int) -> list[list[str]]:
    """The uploads and paid launches made after call ``since``."""
    return [
        argv
        for argv in runner.calls[since:]
        if "--apply" in argv or argv[-1] == "--only-show-errors"
    ]


def _shard_points(uploads: dict[str, tuple[dict, dict]]) -> dict[str, list[float]]:
    """Per job id, the temperatures of the corner points its request carried."""
    return {
        job_id: [point["temperature_c"] for point in document["_explicit_points"]]
        for job_id, (document, _) in uploads.items()
    }


def _request(tmp_path: Path, path: str) -> dict:
    if path == "blocking":
        return {
            "netlist": "body.spice",
            "batch": {
                "bucket": FAKE_BUCKET,
                "provision_script_path": str(_provision_script(tmp_path)),
                "poll_interval_s": 0.0,
            },
        }
    return _ceiling_request(tmp_path, max_units_per_job=4)


def _submit(tmp_path: Path, monkeypatch, path: str, netlist: Path, **kwargs) -> list:
    """Submit a request down one fleet path -- the blocking two-shard fleet,
    or three shards of ``--submit-only`` -- and return its shards in shard
    order, each naming its job."""
    request = kwargs.pop("request", _request(tmp_path, path))
    if path == "blocking":
        _, _, environment = sb._run_batch_fleet(
            corner_points=_corner_points(3),
            netlist_path=str(netlist),
            timeout_s=30.0,
            keep_artifacts=False,
            want_waveforms=False,
            artifacts_dir=str(tmp_path / "artifacts"),
            request=request,
            hosts=2,
            measurements_spec=_measurements_spec(),
            **kwargs,
        )
        return environment["fleet"]
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    return sba.submit_only(
        request=request,
        corner_points=_corner_points(10),
        netlist_path=str(netlist),
        timeout_s=120.0,
        keep_artifacts=False,
        want_waveforms=False,
        artifacts_dir=str(tmp_path / "artifacts"),
        shard_fingerprint="fp-fleet-netlist",
        **kwargs,
    )["shards"]


@pytest.mark.parametrize("path", PATHS)
def test_fleet_walks_the_netlist_once_and_each_shard_keeps_its_points(
    tmp_path, monkeypatch, path
):
    """Issue #8947: the whole-request preflight's walk is the only one a
    fleet makes -- every fresh shard's job is built from what it staged --
    and each shard still carries its own corner points."""
    _, uploads = _shard_transport(monkeypatch)
    walks = _count_netlist_walks(monkeypatch)
    netlist = _write_nested_body(tmp_path)

    submitted = _submit(tmp_path, monkeypatch, path, netlist)

    assert walks == [str(netlist)]
    points = _shard_points(uploads)
    assert [points[entry["job_id"]] for entry in submitted] == SHARD_POINTS[path]


@pytest.mark.parametrize("path", PATHS)
def test_fleet_shards_upload_the_bytes_staged_before_submit(
    tmp_path, monkeypatch, path
):
    """Issue #8947: an include edited after the preflight never reaches the
    fleet -- every fresh shard ships the bytes that one walk captured."""
    _, uploads = _shard_transport(monkeypatch)
    netlist = _write_nested_body(tmp_path)
    leaf = tmp_path / "sub" / "load.inc"
    prerecord = sb._prerecord_shards

    def _edit_after_preflight(*args, **kwargs):
        leaf.write_text("R2 out 0 900\n")
        return prerecord(*args, **kwargs)

    monkeypatch.setattr(sb, "_prerecord_shards", _edit_after_preflight)

    _submit(tmp_path, monkeypatch, path, netlist)

    assert leaf.read_text() == "R2 out 0 900\n"
    assert len(uploads) == len(SHARD_POINTS[path])
    for _document, staged in uploads.values():
        assert {name: staged[name] for name in STAGED} == STAGED


def test_fleet_ships_the_callers_snapshot_without_walking(tmp_path, monkeypatch):
    """A caller's snapshot replaces the walk: the shards ship the bytes it
    captured even though the source has since changed (issue #8947)."""
    _, uploads = _shard_transport(monkeypatch)
    netlist = _write_nested_body(tmp_path)
    request = _request(tmp_path, "blocking")
    snapshot = BatchNetlist.capture(request, str(netlist))
    walks = _count_netlist_walks(monkeypatch)
    (tmp_path / "sub" / "load.inc").write_text("R2 out 0 900\n")

    _submit(tmp_path, monkeypatch, "blocking", netlist, batch_netlist=snapshot)

    assert walks == []
    assert {staged["load.inc"] for _, staged in uploads.values()} == {
        b"R2 out 0 1000\n"
    }


@pytest.mark.parametrize("supplied", [False, True], ids=["direct", "snapshot"])
@pytest.mark.parametrize("broken", ["include", "model"])
@pytest.mark.parametrize("path", PATHS)
def test_fleet_unstageable_input_refuses_before_any_s3_write(
    tmp_path, monkeypatch, path, broken, supplied
):
    """The whole-request preflight still refuses the submit -- nothing is
    uploaded or launched -- whether it stages the netlist itself or is handed
    the caller's snapshot (issue #8947)."""
    runner = _FakeRunner()
    monkeypatch.setattr(sb, "_run_subprocess", runner)
    netlist = _write_body(tmp_path)
    request = _request(tmp_path, path)
    if broken == "include":
        netlist.write_text('.include "no-such-dut.spice"\n')
    else:
        _write_staged_models(tmp_path)
        (tmp_path / "models" / "top.lib").write_text('.lib "missing.lib" tt\n')
        request.update(
            models={"lib": "models/top.lib"}, options={"stage_model_inputs": True}
        )
    snapshot = None
    if supplied:
        snapshot = BatchNetlist.capture(request, str(netlist))

    with pytest.raises(sim.SimError) as excinfo:
        _submit(
            tmp_path,
            monkeypatch,
            path,
            netlist,
            request=request,
            request_dir=str(tmp_path),
            batch_netlist=snapshot,
        )

    message = str(excinfo.value)
    if broken == "include":
        assert message.startswith("backend 'batch': netlist '")
        assert "no-such-dut.spice" in message
    else:
        assert message.startswith("backend 'batch': models.lib:")
        assert "missing.lib" in message
    assert runner.calls == []  # nothing uploaded, nothing launched


@pytest.mark.parametrize("edit_during_submit", [False, True])
def test_submit_retry_verifies_the_staged_model_closure(
    tmp_path, monkeypatch, capsys, edit_during_submit
):
    runner, uploads = _shard_transport(monkeypatch)
    request, cli = _cli_request(tmp_path, split=True)
    _write_staged_models(tmp_path)
    request["models"] = {"lib": "models/top.lib"}
    request["corners"]["process"] = ["tt"]
    request["options"]["stage_model_inputs"] = True
    Path(cli[1]).write_text(json.dumps(request))
    submit = [*cli, "--submit-only", "--max-concurrent-jobs", "2"]
    monkeypatch.setenv(sb.MAX_JOB_SECONDS_ENV, "360")
    monkeypatch.setattr(sb, "job_exists", lambda config, job, **kwargs: job in uploads)
    model = tmp_path / "models" / "shared.spice"
    model_bytes = model.read_bytes()
    submit_job = sb.submit_job

    def first_upload(*args, **kwargs):
        if not edit_during_submit and uploads:
            raise sb.BatchError("interrupted before second upload")
        submit_job(*args, **kwargs)
        if edit_during_submit and len(uploads) == 1:
            model.write_bytes(b".param shared=2\n")

    with monkeypatch.context() as interrupted:
        interrupted.setattr(sb, "submit_job", first_upload)
        if edit_during_submit:
            assert main(submit) == 0
            receipt = json.loads(capsys.readouterr().out)
            jobs = [shard["job_id"] for shard in receipt["shards"]]
            assert [uploads[job][1]["shared.spice"] for job in jobs] == [
                model_bytes
            ] * 2
            assert len(runner.argvs_matching("launch", "--apply")) == 2
            return
        assert main(submit) == 1
    error = _cli_error(capsys)
    assert "interrupted before second upload" in error["message"]
    path = tmp_path / "out" / sb.BATCH_SHARDS_FILENAME
    before = path.read_bytes()
    entries = json.loads(before)["shards"]
    assert [s["state"] for s in entries] == ["launched", "pending"]
    original, pending = [s["job_id"] for s in entries]
    assert uploads[original][1]["shared.spice"] == model_bytes

    monkeypatch.setenv(sb.MAX_JOB_SECONDS_ENV, "600")
    model.write_bytes(b".param shared=2\n")
    calls = len(runner.calls)
    assert main(submit) == 1
    error = _cli_error(capsys)
    assert error["code"] == sb.BATCH_SHARD_MANIFEST_CODE
    assert "staged inputs" in error["message"]
    assert path.read_bytes() == before
    assert _writes(runner, calls) == []

    model.write_bytes(model_bytes)
    assert main(submit) == 0
    assert [s["job_id"] for s in json.loads(capsys.readouterr().out)["shards"]] == [
        original,
        pending,
    ]
    assert uploads[pending][1]["shared.spice"] == model_bytes
    assert len(runner.argvs_matching("launch", "--apply")) == 2

    legacy = json.loads(path.read_bytes())
    for entry in legacy["shards"]:
        del entry["inputs_sha256"]
    path.write_text(json.dumps(legacy))
    before, calls = path.read_bytes(), len(runner.calls)
    assert main(submit) == 1
    assert "cannot verify the staged inputs" in _cli_error(capsys)["message"]
    assert path.read_bytes() == before
    assert all("get-object" in argv for argv in runner.calls[calls:])


@pytest.mark.parametrize(
    "init_keyed", [True, False], ids=["current", "dispatch-digest"]
)
def test_submit_retry_reuses_blocking_shards_with_verified_model_inputs(
    tmp_path, monkeypatch, init_keyed
):
    runner, _ = _shard_transport(monkeypatch)
    netlist = _write_body(tmp_path)
    _write_staged_models(tmp_path)
    request = _request(tmp_path, "blocking")
    request["models"] = {"lib": "models/top.lib"}
    request["options"] = {"stage_model_inputs": True}
    fields = dict(
        request=request,
        request_dir=str(tmp_path),
        shard_fingerprint="fp-staged-models",
    )
    blocking = _submit(tmp_path, monkeypatch, "blocking", netlist, **fields)
    path = tmp_path / "artifacts" / sb.BATCH_SHARDS_FILENAME
    if not init_keyed:
        document = json.loads(path.read_text())
        assert (
            "dispatch_request_sha256" in document and "request_sha256" not in document
        )
        del document[INIT_KEYED]
        path.write_text(json.dumps(document))
    calls = len(runner.calls)

    retry = sba.submit_only(
        corner_points=_corner_points(3),
        netlist_path=str(netlist),
        timeout_s=30.0,
        keep_artifacts=False,
        want_waveforms=False,
        artifacts_dir=str(tmp_path / "artifacts"),
        **fields,
    )

    assert [e["job_id"] for e in retry["shards"]] == [e["job_id"] for e in blocking]
    assert all("get-object" in argv for argv in runner.calls[calls:])
    assert (INIT_KEYED in json.loads(path.read_text())) == init_keyed


@pytest.mark.parametrize("edit_model", [False, True], ids=["unchanged", "edited"])
def test_submit_retry_uploads_a_staged_shard_that_never_uploaded(
    tmp_path, monkeypatch, edit_model
):
    """A pending row with no job needs no recorded input digest; the job that
    does exist still pins the model files."""
    runner, uploads = _shard_transport(monkeypatch)
    netlist = _write_body(tmp_path)
    _write_staged_models(tmp_path)
    request = _request(tmp_path, "blocking")
    request["batch"]["max_concurrent_jobs"] = 1
    request["models"] = {"lib": "models/top.lib"}
    request["options"] = {"stage_model_inputs": True}
    fields = dict(
        request=request,
        request_dir=str(tmp_path),
        shard_fingerprint="fp-never-uploaded",
    )
    monkeypatch.setattr(sb, "job_exists", lambda config, job, **kwargs: job in uploads)
    prepare, prepared = sb._prepare_batch_job_spec, []

    def fail_second(*args, **kwargs):
        prepared.append(kwargs["job_id"])
        if len(prepared) == 2:
            raise sb.BatchError("interrupted while preparing the second shard")
        return prepare(*args, **kwargs)

    with monkeypatch.context() as interrupted:
        interrupted.setattr(sb, "_prepare_batch_job_spec", fail_second)
        _submit(tmp_path, monkeypatch, "blocking", netlist, **fields)
    path = tmp_path / "artifacts" / sb.BATCH_SHARDS_FILENAME
    before = path.read_bytes()
    first, second = json.loads(before)["shards"]
    assert [first["state"], second["state"]] == ["collected", "pending"]
    assert "inputs_sha256" not in second and second["job_id"] not in uploads
    if edit_model:
        (tmp_path / "models" / "shared.spice").write_bytes(b".param shared=2\n")
    request["batch"]["max_concurrent_jobs"] = 2
    calls = len(runner.calls)

    def retry():
        return sba.submit_only(
            corner_points=_corner_points(3),
            netlist_path=str(netlist),
            timeout_s=30.0,
            keep_artifacts=False,
            want_waveforms=False,
            artifacts_dir=str(tmp_path / "artifacts"),
            **fields,
        )

    if edit_model:
        with pytest.raises(sim.SimError, match="staged inputs for shard 0"):
            retry()
        assert path.read_bytes() == before and _writes(runner, calls) == []
        return
    shards = retry()["shards"]
    assert [s["job_id"] for s in shards] == [first["job_id"], second["job_id"]]
    assert second["job_id"] in uploads
    assert json.loads(path.read_text())["shards"][1]["inputs_sha256"]
