"""``$KLT_SIM_RUN_CONTEXT``: the caller's job label on a ``klt sim`` corner
report as ``environment.run_context`` (issue #12426).

The unit cases pin the parsing contract of
:mod:`klayout_tools.sim_run_context`; the real-``ngspice`` cases run a
two-corner ramp on both local backends and check the field against JSON stdout
and the ``--report-out`` copy; the fake-fleet cases keep it apart from the
batch fleet's own job attribution and from ``--submit-token``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.batch_submit_fakes import FakeBucket, corner_case, install
from helpers.subprocess_fakes import fake_completed
from helpers.tool_probes import SKIP_NO_NGSPICE as _SKIP_NO_NGSPICE
from klayout_tools import sim
from klayout_tools import sim_batch_async as sba
from klayout_tools.cli import main
from klayout_tools.sim_errors import SimError
from klayout_tools.sim_run_context import (
    MAX_RUN_CONTEXT_CHARS,
    RUN_CONTEXT_ENV,
    run_context_environment,
)
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)
from test_sim_decks import deck_request, run_local
from test_sim_reassess_ngspice import _BODY

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

LABEL = {"job_id": "ci-12426", "attempt": "002"}
TOKEN = "nightly-42.attempt_1"


@pytest.fixture(autouse=True)
def _no_label_from_the_host(monkeypatch):
    monkeypatch.delenv(RUN_CONTEXT_ENV, raising=False)


# --------------------------------------------------------------------------- #
# The fragment: parsing $KLT_SIM_RUN_CONTEXT
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "blank", [None, "", " ", "\n\t "], ids=["unset", "empty", "space", "blanks"]
)
def test_unset_or_blank_supplies_no_field(monkeypatch, blank):
    if blank is not None:
        monkeypatch.setenv(RUN_CONTEXT_ENV, blank)
    assert run_context_environment() == {}


def test_the_object_is_echoed_verbatim_in_the_callers_key_order(monkeypatch):
    monkeypatch.setenv(
        RUN_CONTEXT_ENV, ' { "attempt" : "002" , "job_id": "ci-12426" } '
    )
    context = run_context_environment()["run_context"]
    assert list(context) == ["attempt", "job_id"]
    assert context == {"attempt": "002", "job_id": "ci-12426"}
    assert context["attempt"] == "002"


def test_scalar_values_are_kept_as_parsed(monkeypatch):
    scalars = {"s": "x", "i": 7, "f": 1.5, "t": True, "n": None}
    monkeypatch.setenv(RUN_CONTEXT_ENV, json.dumps(scalars))
    assert run_context_environment() == {"run_context": scalars}


def test_the_variable_is_read_on_every_call_never_cached(monkeypatch):
    assert run_context_environment() == {}
    monkeypatch.setenv(RUN_CONTEXT_ENV, '{"job_id": "a"}')
    assert run_context_environment() == {"run_context": {"job_id": "a"}}
    monkeypatch.setenv(RUN_CONTEXT_ENV, '{"job_id": "b"}')
    assert run_context_environment() == {"run_context": {"job_id": "b"}}
    monkeypatch.delenv(RUN_CONTEXT_ENV)
    assert run_context_environment() == {}


def _padded(padding: int) -> str:
    return '{"k": "' + "x" * padding + '"}'


def test_the_length_bound_counts_the_stripped_value(monkeypatch):
    pad = MAX_RUN_CONTEXT_CHARS - len(_padded(0))
    monkeypatch.setenv(RUN_CONTEXT_ENV, "  " + _padded(pad) + "  ")
    assert run_context_environment() == {"run_context": {"k": "x" * pad}}
    monkeypatch.setenv(RUN_CONTEXT_ENV, _padded(pad + 1))
    with pytest.raises(SimError, match="must be at most") as refused:
        run_context_environment()
    assert f"(got {MAX_RUN_CONTEXT_CHARS + 1})" in str(refused.value)


_REFUSED = {
    "not-json": ('{"job_id": ', "must be a JSON object"),
    "trailing-garbage": ('{"job_id": "a"} trailing', "must be a JSON object"),
    "array": ("[1]", r"must be a JSON object \(got list\)"),
    "string": ('"ci-12426"', r"must be a JSON object \(got str\)"),
    "number": ("2", r"must be a JSON object \(got int\)"),
    "null": ("null", r"must be a JSON object \(got NoneType\)"),
    "nan": ('{"x": NaN}', "must be a JSON object"),
    "infinity": ('{"x": Infinity}', "must be a JSON object"),
    "negative-infinity": ('{"x": -Infinity}', "must be a JSON object"),
    "overflowing-literal": ('{"x": 1e400}', r"values must be .* \('x' is not\)"),
    "duplicate-key": ('{"job_id":"a","job_id":"b"}', "duplicate key"),
    "escaped-duplicate": (r'{"x":1,"\u0078":2}', "duplicate key"),
    "nested-object": ('{"x": {"y": 1}}', r"values must be .* \('x' is not\)"),
    "nested-array": ('{"x": [1]}', r"values must be .* \('x' is not\)"),
}


@pytest.mark.parametrize("refusal", sorted(_REFUSED), ids=str)
def test_anything_but_a_flat_json_object_is_refused_by_name(monkeypatch, refusal):
    raw, clause = _REFUSED[refusal]
    monkeypatch.setenv(RUN_CONTEXT_ENV, raw)
    with pytest.raises(SimError, match=clause) as refused:
        run_context_environment()
    assert str(refused.value).startswith(RUN_CONTEXT_ENV)
    assert refused.value.code is None


def test_a_refusal_names_the_fault_not_the_value(monkeypatch):
    monkeypatch.setenv(RUN_CONTEXT_ENV, "hunter2")
    with pytest.raises(SimError, match="must be a JSON object") as refused:
        run_context_environment()
    assert "hunter2" not in str(refused.value)


# --------------------------------------------------------------------------- #
# A two-corner ramp through the CLI
# --------------------------------------------------------------------------- #


def _ramp_request(tmp_path: Path) -> Path:
    (tmp_path / "body.spice").write_text(_BODY)
    return _write_request(
        tmp_path,
        {
            "netlist": "body.spice",
            "corners": {"temperature_c": [0, 27]},
            "analysis": {"kind": "tran", "args": "0.1n 20n"},
            "measurements": [
                {
                    "name": "vout",
                    "spice": ".meas tran vout FIND v(out) AT=19n",
                    "unit": "V",
                    "limits": {"min": 0, "max": 2},
                }
            ],
        },
    )


def _cli(capsys, path: Path, outdir: Path, *extra: str) -> tuple[int, str, str]:
    argv = [
        "sim",
        str(path),
        "-o",
        str(outdir),
        "--format",
        "json",
        "--backend",
        "local",
    ]
    code = main([*argv, *extra])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _same_run(report: dict) -> dict:
    """The parts of a corner report the request alone decides."""
    return {
        "request_identity": report["environment"]["request_identity"],
        "corner_ids": [corner["corner_id"] for corner in report["corners"]],
        "measurements": [corner["measurements"] for corner in report["corners"]],
        "verdicts": [corner["status"] for corner in report["corners"]],
        "status": report["status"],
    }


def _assert_local_without_job_attribution(report: dict, backend: str) -> None:
    environment = report["environment"]
    assert environment["backend"] == {
        "resolved": backend,
        "source": "flag",
        "requested": backend,
    }
    assert environment["engine_host"] == "local"
    assert "remote" not in environment
    assert all("job_id" not in corner for corner in report["corners"])


@_SKIP_NO_NGSPICE
@pytest.mark.parametrize("backend", ["local", "local-parallel"])
def test_both_local_backends_carry_the_label_on_stdout_and_the_saved_report(
    tmp_path, monkeypatch, capsys, backend
):
    monkeypatch.setenv(RUN_CONTEXT_ENV, json.dumps(LABEL))
    saved = tmp_path / "sweep.report.json"

    code, out, _ = _cli(
        capsys,
        _ramp_request(tmp_path),
        tmp_path / "out",
        "--backend",
        backend,
        "--report-out",
        str(saved),
    )

    assert code == 0
    assert saved.read_text() == out
    report = json.loads(out)
    assert report["environment"]["run_context"] == LABEL
    assert report["environment"]["run_context"]["attempt"] == "002"
    assert '"attempt": "002"' in out
    _assert_local_without_job_attribution(report, backend)


@_SKIP_NO_NGSPICE
def test_no_label_and_two_job_labels_leave_the_run_identical(
    tmp_path, monkeypatch, capsys
):
    path = _ramp_request(tmp_path)
    runs = []
    for label in (None, {"job_id": "nightly-1"}, {"job_id": "release", "attempt": "7"}):
        if label is None:
            monkeypatch.delenv(RUN_CONTEXT_ENV, raising=False)
        else:
            monkeypatch.setenv(RUN_CONTEXT_ENV, json.dumps(label))
        code, out, _ = _cli(capsys, path, tmp_path / f"out-{len(runs)}")
        assert code == 0
        report = json.loads(out)
        runs.append(_same_run(report))
        assert report["environment"].get("run_context") == label
    assert runs[0] == runs[1] == runs[2]
    assert runs[0]["status"] == "pass"
    assert len(runs[0]["corner_ids"]) == 2


@_SKIP_NO_NGSPICE
def test_a_job_id_stays_inside_the_label(tmp_path, monkeypatch, capsys):
    claim = {"job_id": "ci-12426", "backend": "batch", "engine_host": "worker"}
    monkeypatch.setenv(RUN_CONTEXT_ENV, json.dumps(claim))

    code, out, _ = _cli(capsys, _ramp_request(tmp_path), tmp_path / "out")

    assert code == 0
    report = json.loads(out)
    assert report["environment"]["run_context"] == claim
    _assert_local_without_job_attribution(report, "local")


# --------------------------------------------------------------------------- #
# Refused before any corner is dispatched
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "raw",
    [
        "[1]",
        '{"job_id":["ignored"],"job_id":"job-b"}',
        '{"job_id":1e400,"job_id":"job-b"}',
    ],
)
def test_a_malformed_label_fails_before_any_corner_is_dispatched(
    tmp_path, monkeypatch, raw
):
    dispatched: list[list[str]] = []

    def record(cmd, **kwargs):
        if "-b" in cmd:
            dispatched.append(cmd)
        return fake_completed("** ngspice-99\n")

    monkeypatch.setattr(sim.subprocess, "run", record)
    monkeypatch.setenv(RUN_CONTEXT_ENV, raw)
    with pytest.raises(SimError, match=RUN_CONTEXT_ENV):
        sim.run_sim(
            str(_ramp_request(tmp_path)),
            artifacts_dir=str(tmp_path / "out"),
            backend="local",
        )
    assert dispatched == []


@pytest.mark.parametrize(
    ("raw", "extra"),
    [
        pytest.param("[1]", [], id="array"),
        # Within the size limit, but exceeds the JSON decoder's depth on 3.11.
        pytest.param('{"x":' + "[" * 1200 + "]" * 1200 + "}", ["--dry-run"], id="deep"),
    ],
)
def test_the_cli_refuses_a_malformed_label_as_an_error_envelope(
    tmp_path, monkeypatch, capsys, raw, extra
):
    monkeypatch.setenv(RUN_CONTEXT_ENV, raw)
    code, out, err = _cli(capsys, _ramp_request(tmp_path), tmp_path / "out", *extra)
    assert code == 1
    assert out == ""
    error = json.loads(err)["error"]
    assert error["command"] == "sim"
    assert RUN_CONTEXT_ENV in error["message"]
    assert raw not in error["message"]
    assert not (tmp_path / "out" / "report.json").exists()


def test_a_dry_run_refuses_a_malformed_label_and_its_plan_carries_none(
    tmp_path, monkeypatch, capsys
):
    path = _ramp_request(tmp_path)
    monkeypatch.setenv(RUN_CONTEXT_ENV, json.dumps(LABEL))
    code, out, _ = _cli(capsys, path, tmp_path / "plan", "--dry-run")
    assert code == 0
    assert "run_context" not in out
    monkeypatch.setenv(RUN_CONTEXT_ENV, "[1]")
    code, out, err = _cli(capsys, path, tmp_path / "plan", "--dry-run")
    assert code == 1
    assert out == "" and RUN_CONTEXT_ENV in err


def test_a_deck_report_carries_no_label(tmp_path, monkeypatch):
    monkeypatch.setenv(RUN_CONTEXT_ENV, json.dumps(LABEL))
    report = run_local(tmp_path, deck_request(tmp_path))
    assert "run_context" not in report["environment"]


# --------------------------------------------------------------------------- #
# Batch: the fleet's own attribution is untouched
# --------------------------------------------------------------------------- #


def test_a_batch_report_carries_the_label_beside_the_fleets_job_attribution(
    tmp_path, monkeypatch
):
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": _sim_report()}
    _install_fake_batch_transport(monkeypatch, runner=runner)
    monkeypatch.setenv(RUN_CONTEXT_ENV, json.dumps(LABEL))
    _write_body(tmp_path)
    path = _write_request(tmp_path, _batch_request(tmp_path))

    report = sim.run_sim(str(path), artifacts_dir=str(tmp_path / "artifacts"))

    environment = report["environment"]
    assert environment["run_context"] == LABEL
    assert environment["backend"]["resolved"] == "batch"
    assert environment["engine_host"] == "worker"
    fleet_job = environment["remote"]["job_id"]
    assert fleet_job.startswith("klt-sim-")
    assert [corner["job_id"] for corner in report["corners"]] == [fleet_job]


def test_a_submit_token_round_trips_under_a_label(tmp_path, monkeypatch):
    bucket = install(monkeypatch, FakeBucket())
    monkeypatch.setenv(RUN_CONTEXT_ENV, json.dumps(LABEL))
    path = corner_case(tmp_path)

    receipt = sim.run_sim(
        str(path),
        submit_only=True,
        artifacts_dir=str(tmp_path / "out"),
        submit_token=TOKEN,
    )
    bucket.status = _status("running")

    assert receipt["job_id"].startswith("klt-sim-")
    status = sba.read_job_status(json.loads(path.read_text()), receipt["job_id"])
    assert status["submit_token"] == TOKEN
    assert status["state"] == "running"
