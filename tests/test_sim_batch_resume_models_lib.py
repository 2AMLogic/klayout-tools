"""A ``batch`` ``--resume`` says when its corners come from two versions of a
worker-read ``models.lib``, end to end (issue #10653).

The request's ``models.lib`` is read by the worker from its own PDK, so a
resume after a runner image change can put corners simulated under the old
library beside corners simulated under the new one. Every test here runs
``run_sim`` over the fake S3 transport: no cloud call and no engine run. The
fake image is a divider output and a library digest; a shard's job reports
both for the image that was current when the job was submitted. The block's
own rules are in ``test_sim_batch_models_lib_reuse.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import pdk, sim
from klayout_tools import sim_batch as sb
from test_sim_batch import (
    _batch_request,
    _capture,
    _FakeRunner,
    _install_fake_batch_transport,
    _sim_report,
    _status,
    _write_body,
    _write_request,
    uploaded_request_of,
)

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

_VARIANT = "sky130A"
_LIB = "libs.tech/ngspice/x.lib"
_OLD = "c27f79cf" + "1" * 56
_NEW = "959d8a56" + "2" * 56
_TEMPERATURES = [-40, 0, 27, 125]
_IDS = [f"tt/novdd/{temperature}C" for temperature in _TEMPERATURES]

#: The two spellings of a library the worker resolves from its own PDK.
_FORMS = {
    "pdk_relative": {"pdk": _VARIANT, "lib": _LIB},
    "pdk_root": {"lib": f"$PDK_ROOT/{_VARIANT}/{_LIB}"},
}


def _client_install(tmp_path, monkeypatch) -> None:
    """A ``sky130A`` install on the submitting host that holds the request's
    library, and no other install the PDK search could reach."""
    variant = tmp_path / "pdkroot" / _VARIANT
    (variant / _LIB).parent.mkdir(parents=True)
    (variant / _LIB).write_text(".lib tt\n.endl tt\n", encoding="utf-8")
    (variant / "SOURCES").write_text("open_pdks client\n", encoding="utf-8")
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "pdkroot"))
    monkeypatch.setattr(pdk, "STORE_DIRS", [str(tmp_path / "search")])
    monkeypatch.setattr(pdk, "SHARED_ROOTS", [])
    monkeypatch.setattr(pdk, "CONVENTIONAL_PREFIXES", [])


def _worker_report(ids, image: dict) -> str:
    """The report of a job that ran ``ids`` on ``image``: the image's library
    digest, and its divider output on every corner."""
    document = json.loads(
        _sim_report(corner_ids=tuple(ids), models_lib_sha256=image["sha"])
    )
    for corner in document["corners"]:
        corner["measurements"] = [
            {
                "name": "vout",
                "value": image["vout"],
                "unit": None,
                "status": "pass" if image["vout"] <= 0.6 else "fail",
                "margin": round(0.6 - image["vout"], 6),
            }
        ]
        corner["status"] = corner["measurements"][0]["status"]
    return json.dumps(document)


def _request(tmp_path, **overrides) -> Path:
    """A 1 V divider whose lower resistor the ``tt`` section of ``models``
    sets, at four temperatures, graded against 0.6 V."""
    _write_body(tmp_path)
    request = _batch_request(
        tmp_path,
        measurements=[
            {
                "name": "vout",
                "unit": "V",
                "limits": {"max": 0.6},
                "spice": ".meas tran vout FIND v(out) AT=1u",
            }
        ],
        **overrides,
    )
    return _write_request(tmp_path, request)


def _fake_fleet(monkeypatch, image: dict, *, whole: list[str] | None = None):
    """The fake transport under ``image``, for every run of one test. Each
    shard's job reports the image as it stands when the job is uploaded, so a
    job re-attached later still answers for the image that ran it. Returns
    the runner, what the fleet received (each job's corner ids) and
    ``control``: the first job whose corner ids ``control["fail"]`` accepts
    fails terminally and leaves its units unrun, which disarms it. A job sent
    the whole request has no explicit points; ``whole`` is its ids."""
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    _install_fake_batch_transport(monkeypatch, runner=runner)
    submitted: list[list[str]] = []
    failed: set[str] = set()
    control: dict = {"fail": None}
    inner = sb._run_subprocess

    def _status_read(argv, timeout_s):
        joined = " ".join(argv)
        if joined.endswith("status.json -") and any(job in joined for job in failed):
            return fake_completed(_status("failed", exit_code="1"))
        return inner(argv, timeout_s)

    def _run(argv, timeout_s):
        if "launch" in argv and "--apply" not in argv:
            return fake_completed("launch attempts: 0")
        captured = uploaded_request_of(argv)
        if captured is not None:
            document, job_id = captured
            ids = document.get("_explicit_points") and [
                point.corner_id
                for point in sim._corner_points_from_wire(document["_explicit_points"])
            ]
            ids = ids or whole
            runner.outputs_by_job[job_id] = {
                "report.json": _worker_report(ids, image),
                "worker_environment.json": _capture(cpu_model=job_id),
            }
            submitted.append(ids)
            if control["fail"] is not None and control["fail"](ids):
                failed.add(job_id)
                control["fail"] = None
        return _status_read(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", _run)
    return runner, submitted, control


def _cut_off_run(tmp_path, monkeypatch, *, models: dict, resume: bool = False):
    """Two shards under the old image; the second fails. ``run`` re-runs the
    request, ``image`` is the fake fleet's, ``submitted`` what it received."""
    _client_install(tmp_path, monkeypatch)
    image = {"sha": _OLD, "vout": 0.5}
    path = _request(
        tmp_path,
        models=models,
        corners={"process": ["tt"], "temperature_c": _TEMPERATURES},
    )
    artifacts = str(tmp_path / "artifacts")
    _, submitted, control = _fake_fleet(monkeypatch, image)
    control["fail"] = lambda ids: ids == _IDS[2:]
    first = sim.run_sim(str(path), artifacts_dir=artifacts, hosts=2, resume=resume)
    assert [corner["status"] for corner in first["corners"]] == [
        "pass",
        "pass",
        "error",
        "error",
    ]
    # The first run reused nothing. Under `--resume` its own two corners are
    # one library, so it says `match`; without `--resume` it says nothing.
    assert first["environment"].get("resume", {}).get("models_lib_reuse") == (
        {"status": "match", "libraries": [_library(_OLD, _IDS[:2], 0)]}
        if resume
        else None
    )
    submitted.clear()

    def run(**kwargs):
        return sim.run_sim(
            str(path), artifacts_dir=artifacts, hosts=2, resume=True, **kwargs
        )

    return run, image, submitted, tmp_path / "artifacts"


def _outputs(report: dict) -> list[float]:
    return [corner["measurements"][0]["value"] for corner in report["corners"]]


def _block(report: dict) -> dict:
    return report["environment"]["resume"]["models_lib_reuse"]


def _codes(report: dict) -> list[str]:
    return [diagnostic["code"] for diagnostic in report.get("diagnostics") or ()]


def _library(digest: str | None, ids: list[str], reused: int) -> dict:
    return {"runner_models_lib_sha256": digest, "corner_ids": ids, "reused": reused}


_MIXED = [_library(_OLD, _IDS[:2], 2), _library(_NEW, _IDS[2:], 0)]


# --- the retained shard map -----------------------------------------------


@pytest.mark.parametrize("form", sorted(_FORMS))
def test_resume_names_the_two_libraries_of_a_cut_off_run(
    tmp_path, monkeypatch, capsys, form
):
    """The run was cut off under one image and resumed under another. The two
    finished corners are reused, not re-billed, and the report says which
    corners ran under which library."""
    run, image, submitted, _ = _cut_off_run(tmp_path, monkeypatch, models=_FORMS[form])
    image.update(sha=_NEW, vout=0.75)

    report = run()

    assert sorted(sum(submitted, [])) == sorted(_IDS[2:])
    assert _outputs(report) == [0.5, 0.5, 0.75, 0.75]
    assert report["environment"]["resume"]["resumed_corners"] == 2
    assert _block(report) == {
        "status": "mismatch",
        "libraries": _MIXED,
        "warning": _block(report)["warning"],
    }
    assert "2 reused corners" in _block(report)["warning"]
    assert _OLD[:12] in _block(report)["warning"]
    assert _NEW[:12] in _block(report)["warning"]
    assert _codes(report) == ["resume_models_lib_mixed"]
    assert report["diagnostics"][0]["severity"] == "warning"
    assert "klt sim: warning: this --resume report combines corners" in (
        capsys.readouterr().err
    )


@pytest.mark.parametrize("form", sorted(_FORMS))
def test_an_unchanged_library_still_reuses_and_reports_a_match(
    tmp_path, monkeypatch, capsys, form
):
    """With the same image on both runs the two libraries are one: the corners
    are reused and the block says so, without a warning."""
    run, _, submitted, _ = _cut_off_run(tmp_path, monkeypatch, models=_FORMS[form])

    report = run()

    assert sorted(sum(submitted, [])) == sorted(_IDS[2:])
    assert _outputs(report) == [0.5] * 4
    assert report["status"] == "pass"
    assert _block(report) == {"status": "match", "libraries": [_library(_OLD, _IDS, 2)]}
    assert _codes(report) == []
    assert "models_lib" not in capsys.readouterr().err


def test_replaying_the_finished_run_keeps_saying_so(tmp_path, monkeypatch):
    """A finished run leaves a completion record. Re-reporting it reuses every
    corner and launches nothing, and still names the two libraries."""
    run, image, submitted, artifacts = _cut_off_run(
        tmp_path, monkeypatch, models=_FORMS["pdk_relative"]
    )
    image.update(sha=_NEW, vout=0.75)
    run()
    submitted.clear()
    assert (artifacts / "batch-complete.json").is_file()

    replay = run()

    assert submitted == []
    assert _outputs(replay) == [0.5, 0.5, 0.75, 0.75]
    assert replay["environment"]["resume"]["resumed_corners"] == 4
    assert _block(replay) == {
        "status": "mismatch",
        "libraries": [_library(_OLD, _IDS[:2], 2), _library(_NEW, _IDS[2:], 2)],
        "warning": _block(replay)["warning"],
    }
    assert _codes(replay) == ["resume_models_lib_mixed"]


# --- the checkpoint -------------------------------------------------------


@pytest.mark.parametrize("form", sorted(_FORMS))
def test_resume_names_the_library_only_the_checkpoint_remembered(
    tmp_path, monkeypatch, form
):
    """The interrupted run wrote a checkpoint too. On resume its two corners
    are known before the shard map is read, so no job of this run reports the
    old library: the checkpoint's own record is the only evidence."""
    run, image, submitted, artifacts = _cut_off_run(
        tmp_path, monkeypatch, models=_FORMS[form], resume=True
    )
    checkpoint = json.loads((artifacts / "checkpoint.json").read_text())
    assert checkpoint["worker_models_lib_sha256"] == dict.fromkeys(_IDS[:2], _OLD)
    image.update(sha=_NEW, vout=0.75)

    report = run()

    assert sorted(sum(submitted, [])) == sorted(_IDS[2:])
    fleet = report["environment"]["remote"]["fleet"]
    assert [entry["runner_models_lib_sha256"] for entry in fleet] == [_NEW, _NEW]
    assert _outputs(report) == [0.5, 0.5, 0.75, 0.75]
    assert _block(report) == {
        "status": "mismatch",
        "libraries": _MIXED,
        "warning": _block(report)["warning"],
    }
    assert _codes(report) == ["resume_models_lib_mixed"]


def test_a_reused_corner_with_no_recorded_library_is_reported_unverified(
    tmp_path, monkeypatch, capsys
):
    """A checkpoint written before the library was recorded says nothing about
    the old corners. They are still reused, and the report says their library
    could not be verified instead of reading as a match."""
    run, image, submitted, artifacts = _cut_off_run(
        tmp_path, monkeypatch, models=_FORMS["pdk_relative"], resume=True
    )
    path = artifacts / "checkpoint.json"
    checkpoint = json.loads(path.read_text())
    del checkpoint["worker_models_lib_sha256"]
    path.write_text(json.dumps(checkpoint))
    image.update(sha=_NEW, vout=0.75)

    report = run()

    assert sorted(sum(submitted, [])) == sorted(_IDS[2:])
    assert _outputs(report) == [0.5, 0.5, 0.75, 0.75]
    assert _block(report) == {
        "status": "not_comparable",
        "reason": "reused_identity_unavailable",
        "libraries": [_library(None, _IDS[:2], 2), _library(_NEW, _IDS[2:], 0)],
        "warning": _block(report)["warning"],
    }
    assert "could not be verified" in _block(report)["warning"]
    assert _codes(report) == ["resume_models_lib_unverified"]
    assert "klt sim: warning: --resume reused 2 corners" in capsys.readouterr().err


# --- corners the rule does not reach --------------------------------------


def test_corners_that_never_load_the_library_are_not_compared(tmp_path, monkeypatch):
    """No process axis selects a section, so no corner reads ``models.lib``
    and the worker's hash is null. A resumed report has nothing to compare."""
    path = _request(
        tmp_path,
        models={"pdk": _VARIANT},
        corners={"supply_v": {"vdd": [1.6, 1.8, 2.0, 2.2]}},
    )
    image = {"sha": None, "vout": 0.5}
    runner, submitted, control = _fake_fleet(monkeypatch, image)
    artifacts = str(tmp_path / "artifacts")
    control["fail"] = lambda ids: True
    sim.run_sim(str(path), artifacts_dir=artifacts, hosts=2)
    image.update(vout=0.75)

    report = sim.run_sim(str(path), artifacts_dir=artifacts, hosts=2, resume=True)

    assert len(submitted) == 4
    assert report["environment"]["resume"]["resumed_corners"] == 2
    assert "models_lib_reuse" not in report["environment"]["resume"]
    assert _codes(report) == []
    assert runner.argvs_matching("launch", "--apply")


def test_a_library_shipped_with_the_job_is_not_compared(tmp_path, monkeypatch):
    """``options.stage_model_inputs`` ships the library with the job, so the
    resume fingerprint already holds its bytes and no worker hash is needed."""
    path = _request(
        tmp_path,
        models={"lib": "top.lib"},
        corners={"process": ["tt"], "temperature_c": _TEMPERATURES},
        options={"stage_model_inputs": True},
    )
    (tmp_path / "top.lib").write_text(".lib tt\n.endl tt\n")
    image = {"sha": _OLD, "vout": 0.5}
    _, submitted, control = _fake_fleet(monkeypatch, image)
    artifacts = str(tmp_path / "artifacts")
    control["fail"] = lambda ids: ids == _IDS[2:]
    sim.run_sim(str(path), artifacts_dir=artifacts, hosts=2, resume=True)
    assert (tmp_path / "artifacts" / "checkpoint.json").is_file()
    image.update(sha=_NEW, vout=0.75)
    submitted.clear()

    report = sim.run_sim(str(path), artifacts_dir=artifacts, hosts=2, resume=True)

    assert report["environment"]["resume"]["resumed_corners"] == 2
    assert sorted(sum(submitted, [])) == sorted(_IDS[2:])
    assert "models_lib_reuse" not in report["environment"]["resume"]
    assert _codes(report) == []


def test_every_job_block_names_the_corners_it_returned(tmp_path, monkeypatch):
    """``corner_ids`` rides the single job's block and each ``fleet[]``
    member, in report order."""
    _client_install(tmp_path, monkeypatch)
    path = _request(
        tmp_path,
        models=_FORMS["pdk_relative"],
        corners={"process": ["tt"], "temperature_c": _TEMPERATURES},
    )
    _fake_fleet(monkeypatch, {"sha": _OLD, "vout": 0.5}, whole=_IDS)
    artifacts = str(tmp_path / "artifacts")
    single = sim.run_sim(str(path), artifacts_dir=artifacts)
    sharded = sim.run_sim(str(path), artifacts_dir=artifacts, hosts=2)

    assert single["environment"]["remote"]["corner_ids"] == _IDS
    fleet = sharded["environment"]["remote"]["fleet"]
    assert [entry["corner_ids"] for entry in fleet] == [_IDS[:2], _IDS[2:]]
