"""``--wait-for-capacity`` on a one-unit run under a host default (issue #11793).

``$KLT_SIM_BACKEND=batch`` keeps a single corner or a single deck on this
host. The caller did not choose ``local``, so a harness that always passes
``--wait-for-capacity`` must not fail there: the flag is ignored, with a note.
Every other way of reaching ``local`` still refuses it.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import _stub_subprocess_run
from klayout_tools import sim
from klayout_tools.cli import main
from klayout_tools.sim import SimError
from klayout_tools.sim_request_overrides import CAPACITY_WAIT_IGNORED_CODE
from test_sim_batch import _write_body, _write_request
from test_sim_decks import deck_request, write_request
from test_sim_subckt_override import _request as _override_request

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

_REFUSED = r"--wait-for-capacity requires backend 'batch' \(got 'local'\)"
_NOTE = "--wait-for-capacity ignored: the single-unit rule"


@pytest.fixture(autouse=True)
def _batch_host_default(monkeypatch):
    monkeypatch.setenv(sim.BACKEND_ENV, "batch")


def _corner_request(tmp_path: Path, temperatures=(27,), **extra) -> str:
    _write_body(tmp_path)
    request = {
        "netlist": "body.spice",
        "corners": {"temperature_c": list(temperatures)},
        "analysis": {"kind": "tran", "args": "1n 1u"},
        "measurements": [{"name": "v", "spice": ".meas tran v FIND v(out) AT=1u"}],
        **extra,
    }
    return str(_write_request(tmp_path, request))


def _deck_request(tmp_path: Path, **extra) -> str:
    request = deck_request(tmp_path)
    del request["backend"]
    request["decks"] = request["decks"][:1]
    return str(write_request(tmp_path, {**request, **extra}))


_REQUESTS = pytest.mark.parametrize(
    "make", [_corner_request, _deck_request], ids=["corner", "deck"]
)


def _notes(report: dict) -> list[dict]:
    return [
        diagnostic
        for diagnostic in report.get("diagnostics", [])
        if diagnostic["code"] == CAPACITY_WAIT_IGNORED_CODE
    ]


def _cli(capsys, path: str, outdir: Path, *extra: str):
    code = main(["sim", path, "-o", str(outdir), "--format", "json", *extra])
    captured = capsys.readouterr()
    return code, json.loads(captured.out), captured.err


@_REQUESTS
def test_one_unit_run_ignores_the_wait_and_exits_as_without_it(
    tmp_path, monkeypatch, capsys, make
):
    path = make(tmp_path)
    if make is _corner_request:
        _stub_subprocess_run(monkeypatch, log_text="v = 1.0\n")

    plain_code, plain, plain_err = _cli(capsys, path, tmp_path / "plain")
    code, report, err = _cli(
        capsys, path, tmp_path / "waited", "--wait-for-capacity", "600"
    )

    assert code == plain_code != 1, err
    assert report["status"] == plain["status"]
    (note,) = _notes(report)
    assert note["severity"] == "info"
    assert "--backend batch" in note["message"]
    assert _NOTE in err
    assert _notes(plain) == []
    assert _NOTE not in plain_err


@_REQUESTS
def test_one_unit_dry_run_ignores_the_wait(tmp_path, make):
    report = sim.run_sim(make(tmp_path), dry_run=True, capacity_wait_s=600)

    assert report["backend"] == "local"
    assert len(_notes(report)) == 1


@pytest.mark.parametrize("via", ["option", "argument"])
def test_first_resumable_one_corner_run_ignores_the_wait(tmp_path, monkeypatch, via):
    """``--resume`` settles a lone corner on ``local`` before the harvest, at
    an earlier step than a fresh run does; it is the same single-unit rule."""
    options = {"resume": True} if via == "option" else {}
    path = _corner_request(tmp_path, options=options)
    _stub_subprocess_run(monkeypatch, log_text="v = 1.0\n")

    report = sim.run_sim(
        path,
        resume=True if via == "argument" else None,
        capacity_wait_s=600,
        artifacts_dir=str(tmp_path / "out"),
    )

    assert report["environment"]["backend"]["resolved"] == "local"
    assert len(_notes(report)) == 1


@_REQUESTS
@pytest.mark.parametrize("via", ["flag", "request"])
def test_an_explicit_local_still_refuses_the_wait(tmp_path, make, via):
    path = make(tmp_path, **({"backend": "local"} if via == "request" else {}))

    with pytest.raises(SimError, match=_REFUSED):
        sim.run_sim(
            path,
            backend="local" if via == "flag" else None,
            capacity_wait_s=600,
        )


@_REQUESTS
@pytest.mark.parametrize("value", [-1.0, float("nan"), float("inf")])
def test_a_bad_wait_is_still_refused_on_a_stepped_back_run(
    tmp_path, capsys, make, value
):
    with pytest.raises(SimError, match="capacity_wait_s"):
        sim.run_sim(make(tmp_path), dry_run=True, capacity_wait_s=value)

    assert _NOTE not in capsys.readouterr().err


@_REQUESTS
def test_attach_with_the_wait_is_still_refused(tmp_path, make):
    with pytest.raises(SimError, match="--attach"):
        sim.run_sim(make(tmp_path), attach_job_id="job-1", capacity_wait_s=600)


def test_multi_unit_and_explicit_batch_runs_keep_the_wait(tmp_path):
    multi = sim.run_sim(
        _corner_request(tmp_path, (27, 85)), dry_run=True, capacity_wait_s=600
    )
    explicit = sim.run_sim(
        _corner_request(tmp_path), backend="batch", dry_run=True, capacity_wait_s=600
    )

    for report in (multi, explicit):
        assert report["backend"] == "batch"
        assert _notes(report) == []


@_REQUESTS
def test_a_remote_host_default_still_refuses_the_wait(tmp_path, monkeypatch, make):
    """A ``remote`` default has no capacity wait with any number of units."""
    monkeypatch.setenv(sim.BACKEND_ENV, "remote")

    with pytest.raises(SimError, match=_REFUSED):
        sim.run_sim(make(tmp_path), dry_run=True, capacity_wait_s=600)


def test_the_xyce_step_back_still_refuses_the_wait(tmp_path):
    path = _corner_request(tmp_path, engine="xyce")

    with pytest.raises(SimError, match=_REFUSED):
        sim.run_sim(path, dry_run=True, capacity_wait_s=600)


def test_a_netlist_override_step_back_still_refuses_the_wait(tmp_path):
    """The override keeps the run here even as ``--backend batch``, so the
    note's advice would be wrong for it."""
    path = _override_request(tmp_path)

    with pytest.raises(SimError, match=_REFUSED):
        sim.run_sim(path, dry_run=True, capacity_wait_s=600)


def test_a_resumed_local_checkpoint_grid_still_refuses_the_wait(tmp_path):
    """A multi-unit grid stepped back for its local checkpoint."""
    artifacts = tmp_path / "out"
    artifacts.mkdir()
    (artifacts / "checkpoint.json").write_text("{}")

    with pytest.raises(SimError, match=_REFUSED):
        sim.run_sim(
            _corner_request(tmp_path, (27, 85)),
            resume=True,
            capacity_wait_s=600,
            artifacts_dir=str(artifacts),
        )


@pytest.mark.parametrize(
    "extra", [{"submit_only": True}, {"attach_job_id": "job-1"}], ids=["submit", "att"]
)
def test_a_deck_dry_run_still_refuses_submit_and_attach(tmp_path, extra):
    """That refusal moved beside the ``--hosts`` one to make room in ``sim``."""
    with pytest.raises(SimError, match="--dry-run cannot be combined"):
        sim.run_sim(_deck_request(tmp_path), backend="batch", dry_run=True, **extra)
