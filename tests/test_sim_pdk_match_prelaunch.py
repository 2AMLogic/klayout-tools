"""A gated batch run with nothing to grade against is refused before launch
(issue #11852): no ``models.pdk_expect`` pin and no PDK stamp on the
submitting host. What grading does with a job that did launch is covered by
``test_sim_batch_pdk_match.py`` and ``test_sim_decks_pdk_match.py``."""

from __future__ import annotations

import pytest

from helpers.pdk_install_fixtures import scrub_pdk_search_space
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_set
from klayout_tools.cli import main
from test_sim_batch import (
    _batch_request,
    _capture,
    _FakeRunner,
    _install_fake_batch_transport,
    _local_pdk,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)
from test_sim_batch_set_forwarding import _patch_set_run
from test_sim_decks import TestBatchAsync, _FakeFleet, batch_deck_request
from test_sim_decks import write_request as write_deck_request
from test_sim_decks_worker_env import _capture as _deck_capture
from test_sim_decks_worker_env import _CapturingFleet, _gated_request

_WORKER_SHA = "a" * 64  # what `_capture()`'s worker stamp reports
_REFUSAL = "no expected PDK stamp"


@pytest.fixture(autouse=True)
def _no_local_pdk(monkeypatch):
    scrub_pdk_search_space(monkeypatch)


def _fleet(monkeypatch) -> _FakeRunner:
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {
        "report.json": _sim_report(["default/novdd/27C"]),
        "worker_environment.json": _capture(),
    }
    return _install_fake_batch_transport(monkeypatch, runner=runner)


def _corner_request(tmp_path, *, enabled=True, pin=None) -> str:
    _write_body(tmp_path)
    request = _batch_request(tmp_path)
    if enabled:
        request["options"] = {"require_pdk_match": True}
    if pin is not None:
        request["models"]["pdk_expect"] = {"stamp_sha256": pin}
    return str(_write_request(tmp_path, request))


def _assert_names_both_remedies(message: str) -> None:
    for name in (
        "models.pdk_expect.stamp_sha256",
        "models.pdk",
        "SOURCES",
        ".pdk-store.json",
    ):
        assert name in message


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("via_flag", [True, False])
def test_deck_run_is_refused_before_any_transport_call(
    tmp_path, monkeypatch, via_flag, dry_run
):
    calls = TestBatchAsync.install(monkeypatch, _FakeFleet({"state": "done"}))
    request = batch_deck_request(tmp_path)
    if not via_flag:
        request["options"]["require_pdk_match"] = True
    path = str(write_deck_request(tmp_path, request))

    with pytest.raises(sim.SimError, match=_REFUSAL) as err:
        sim.run_sim(path, require_pdk_match=True if via_flag else None, dry_run=dry_run)

    _assert_names_both_remedies(str(err.value))
    assert calls == []
    assert not (tmp_path / ".klt").exists()


@pytest.mark.parametrize(
    "run_kwargs", [{}, {"dry_run": True}, {"resume": True}, {"hosts": 2}]
)
@pytest.mark.parametrize("via_flag", [True, False])
def test_corner_run_is_refused_before_any_transport_call(
    tmp_path, monkeypatch, via_flag, run_kwargs
):
    runner = _fleet(monkeypatch)
    path = _corner_request(tmp_path, enabled=not via_flag)

    with pytest.raises(sim.SimError, match=_REFUSAL) as err:
        sim.run_sim(path, require_pdk_match=True if via_flag else None, **run_kwargs)

    _assert_names_both_remedies(str(err.value))
    assert runner.calls == []
    assert not (tmp_path / ".klt").exists()


def test_cli_reports_the_refusal(tmp_path, monkeypatch, capsys):
    runner = _fleet(monkeypatch)
    path = _corner_request(tmp_path, enabled=False)

    assert main(["sim", path, "--require-pdk-match", "--format", "json"]) == 1

    assert _REFUSAL in capsys.readouterr().err
    assert runner.calls == []


def test_a_pin_submits_without_a_local_pdk(tmp_path, monkeypatch):
    runner = _fleet(monkeypatch)

    report = sim.run_sim(_corner_request(tmp_path, pin=_WORKER_SHA))

    assert runner.calls
    worker = report["environment"]["remote"]["worker_environment"]
    assert worker["pdk_stamp_comparison"]["status"] == "match"


def test_a_computable_client_stamp_still_submits_and_grades(tmp_path, monkeypatch):
    runner = _fleet(monkeypatch)
    _local_pdk(tmp_path, monkeypatch, "open_pdks other")

    report = sim.run_sim(_corner_request(tmp_path))

    assert runner.calls
    (diagnostic,) = report["corners"][0]["diagnostics"]
    assert diagnostic["code"] == "pdk_stamp_mismatch"


def test_an_ungated_run_needs_no_stamp(tmp_path, monkeypatch):
    runner = _fleet(monkeypatch)

    report = sim.run_sim(_corner_request(tmp_path, enabled=False))

    assert runner.calls
    assert report["corners"][0]["diagnostics"] == []


def test_corner_submit_only_is_accepted_and_attach_fails_in_grading(
    tmp_path, monkeypatch
):
    # The collector may hold a pin or an install, so submit-only is accepted;
    # an attach is never refused, it collects and fails closed.
    runner = _fleet(monkeypatch)
    path = _corner_request(tmp_path)

    submitted = sim.run_sim(path, submit_only=True)
    assert submitted["status"] == "submitted"
    assert runner.calls
    attached = sim.run_sim(path, attach_job_id=submitted["job_id"])

    (diagnostic,) = attached["corners"][0]["diagnostics"]
    assert diagnostic["code"] == "pdk_stamp_not_comparable"


def test_deck_submit_only_is_accepted_and_attach_fails_in_grading(
    tmp_path, monkeypatch
):
    fleet = _CapturingFleet({"state": "done", "exit_code": "0"}, _deck_capture())
    TestBatchAsync.install(monkeypatch, fleet)
    request = _gated_request(tmp_path, pin=None)

    submitted = TestBatchAsync.run(tmp_path, request, submit_only=True)
    assert submitted["status"] == "submitted"
    attached = TestBatchAsync.run(tmp_path, request, attach_job_id=submitted["job_id"])

    (diagnostic,) = attached["units"][0]["diagnostics"]
    assert diagnostic["code"] == "pdk_stamp_not_comparable"
    assert "expected stamp_sha256: none available" in diagnostic["message"]


@pytest.mark.parametrize("kind", ["corner", "decks"])
def test_batch_set_refuses_before_any_member_runs(tmp_path, monkeypatch, kind):
    calls: list[str] = []
    _patch_set_run(monkeypatch, lambda path, **kw: calls.append(path))
    if kind == "corner":
        path = _corner_request(tmp_path)
    else:
        request = batch_deck_request(tmp_path)
        request["options"]["require_pdk_match"] = True
        path = str(write_deck_request(tmp_path, request))

    with pytest.raises(sim.SimError, match=_REFUSAL) as err:
        sim_set.run_sim_set(
            [path],
            outdir=str(tmp_path / "out"),
            preflight=sim_set.preflight_batch_request,
        )

    assert err.value.code == sim_set.SET_PREFLIGHT_CODE
    assert calls == []
