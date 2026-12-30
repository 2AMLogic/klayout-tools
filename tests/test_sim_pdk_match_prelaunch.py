"""A gated batch run that could only fail in grading is refused before
launch: with nothing to grade against (issue #11852) -- no
``models.pdk_expect`` pin and no PDK stamp on the submitting host -- or with
``options.stage_model_inputs`` (issue #11965), which makes the worker's image
stamp say nothing about the files it ran. What grading does with a job that
did launch is covered by ``test_sim_batch_pdk_match.py`` and
``test_sim_decks_pdk_match.py``."""

from __future__ import annotations

import pytest

from helpers.pdk_install_fixtures import scrub_pdk_search_space
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim, sim_batch_pdk, sim_set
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
from test_sim_decks_worker_env import (
    _CapturingFleet,
    _comparison,
    _gated_request,
    _run_gated,
)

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


# --- issue #11965: the gate cannot be combined with staged model inputs --- #

_STAGED_REFUSAL = "cannot be combined with options.stage_model_inputs"


def _staged_corner_request(tmp_path, *, gated=True, pin=None) -> str:
    _write_body(tmp_path)
    options = {"stage_model_inputs": True}
    if gated:
        options["require_pdk_match"] = True
    request = _batch_request(tmp_path, options=options)
    if pin is not None:
        request["models"]["pdk_expect"] = {"stamp_sha256": pin}
    return str(_write_request(tmp_path, request))


def _assert_not_phrased_as_a_mismatch(message: str) -> None:
    assert "options.require_pdk_match" in message
    assert "pdk_stamp_mismatch" not in message
    assert "stamp_sha256: " not in message  # no observed/expected stamp pair
    assert "(models_staged)" in message  # names the grading it pre-empts
    for remedy in ("stage_model_inputs", "staged_model_comparison"):
        assert remedy in message


@pytest.mark.parametrize("pin", [None, _WORKER_SHA], ids=["no-pin", "pin"])
@pytest.mark.parametrize("via_flag", [True, False])
@pytest.mark.parametrize(
    "run_kwargs",
    [{}, {"dry_run": True}, {"submit_only": True}, {"resume": True}],
)
def test_gated_staged_corner_run_is_refused_before_any_transport_call(
    tmp_path, monkeypatch, via_flag, pin, run_kwargs
):
    # `--submit-only` is refused too: the collector grades the same request,
    # so nothing a later invocation holds could satisfy the gate.
    runner = _fleet(monkeypatch)
    path = _staged_corner_request(tmp_path, gated=not via_flag, pin=pin)

    with pytest.raises(sim.SimError, match=_STAGED_REFUSAL) as err:
        sim.run_sim(path, require_pdk_match=True if via_flag else None, **run_kwargs)

    _assert_not_phrased_as_a_mismatch(str(err.value))
    assert runner.calls == []
    assert not (tmp_path / ".klt").exists()


def test_cli_reports_the_staged_refusal(tmp_path, monkeypatch, capsys):
    runner = _fleet(monkeypatch)
    path = _staged_corner_request(tmp_path)

    assert main(["sim", path, "--format", "json"]) == 1

    assert _STAGED_REFUSAL in capsys.readouterr().err
    assert runner.calls == []


def test_an_ungated_staged_corner_run_submits_as_before(tmp_path, monkeypatch):
    runner = _fleet(monkeypatch)

    report = sim.run_sim(_staged_corner_request(tmp_path, gated=False))

    assert runner.calls
    assert report["corners"][0]["diagnostics"] == []


def test_an_ungated_staged_corner_run_takes_the_gate_off_before_submitting(
    tmp_path, monkeypatch
):
    runner = _fleet(monkeypatch)
    path = _staged_corner_request(tmp_path, gated=False)

    report = sim.run_sim(path, require_pdk_match=False)

    assert runner.calls
    assert report["corners"][0]["diagnostics"] == []


def test_attach_of_a_submitted_staged_job_is_not_newly_refused(tmp_path, monkeypatch):
    # The job was submitted by a client before #11965 refused the combination,
    # so the submission alone is made with that refusal lifted. The attach is
    # never refused: it collects the job and grading fails closed exactly as
    # the issue reported -- the same stamp printed as both observed and expected.
    _fleet(monkeypatch)
    path = _staged_corner_request(tmp_path, pin=_WORKER_SHA)
    with monkeypatch.context() as older_client:
        older_client.setattr(
            sim_batch_pdk, "_refuse_staged_model_inputs", lambda _: None
        )
        submitted = sim.run_sim(path, submit_only=True)
    assert submitted["status"] == "submitted"

    attached = sim.run_sim(path, attach_job_id=submitted["job_id"])

    (diagnostic,) = attached["corners"][0]["diagnostics"]
    assert diagnostic["code"] == "pdk_stamp_not_comparable"
    assert f"worker stamp_sha256: {_WORKER_SHA}, " in diagnostic["message"]
    assert f"expected stamp_sha256: {_WORKER_SHA}, " in diagnostic["message"]
    assert "(models_staged)" in diagnostic["message"]


def test_a_gated_staged_deck_run_is_not_refused(tmp_path, monkeypatch):
    # Deck grading never stages: the option is neither forwarded to the worker
    # nor read by the deck collector, which grades the image stamp as before.
    request = _gated_request(tmp_path)
    request["options"]["stage_model_inputs"] = True

    report, _ = _run_gated(tmp_path, monkeypatch, request)

    assert _comparison(report)["status"] == "match"
    assert report["units"][0]["diagnostics"] == []


def test_a_gated_staged_deck_dry_run_is_not_refused(tmp_path, monkeypatch):
    TestBatchAsync.install(monkeypatch, _FakeFleet({"state": "done"}))
    request = _gated_request(tmp_path)
    request["options"]["stage_model_inputs"] = True
    path = str(write_deck_request(tmp_path, request))

    report = sim.run_sim(path, dry_run=True)

    assert report["mode"] == "decks"


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize("override", [None, True], ids=["file-gate", "set-gate"])
def test_batch_set_refuses_a_staged_gated_corner_member_before_any_member_runs(
    tmp_path, monkeypatch, dry_run, override
):
    runner = _fleet(monkeypatch)
    first = _corner_request(tmp_path, enabled=False, pin=_WORKER_SHA)
    staged = tmp_path / "staged"
    staged.mkdir()
    second = _staged_corner_request(staged, gated=override is None, pin=_WORKER_SHA)
    outdir = tmp_path / "out"

    with pytest.raises(sim.SimError, match=_STAGED_REFUSAL) as err:
        sim_set.run_sim_set(
            [first, second],
            outdir=str(outdir),
            max_in_flight=1,
            require_pdk_match=override,
            dry_run=dry_run,
        )

    assert err.value.code == sim_set.SET_PREFLIGHT_CODE
    assert err.value.carried == (second,)
    _assert_not_phrased_as_a_mismatch(str(err.value))
    assert runner.calls == []
    assert not outdir.exists()


def test_batch_set_can_disable_a_staged_members_gate(tmp_path, monkeypatch):
    runner = _fleet(monkeypatch)
    path = _staged_corner_request(tmp_path, pin=_WORKER_SHA)

    report = sim_set.run_sim_set(
        [path], outdir=str(tmp_path / "out"), require_pdk_match=False
    )

    assert report["refused"] == 0
    assert report["submitted"] == 1
    assert len(runner.argvs_matching("launch", "--apply")) == 1


def test_batch_set_does_not_refuse_a_staged_gated_deck_member(tmp_path, monkeypatch):
    calls: list[str] = []
    _patch_set_run(monkeypatch, lambda path, **kw: calls.append(path))
    request = _gated_request(tmp_path)
    request["options"]["stage_model_inputs"] = True
    path = str(write_deck_request(tmp_path, request))

    sim_set.run_sim_set(
        [path],
        outdir=str(tmp_path / "out"),
        preflight=sim_set.preflight_batch_request,
    )

    assert calls == [path]
