"""Real-``ngspice`` integration tests for ``klt sim-reassess`` (issue #11395).

The grading tests in ``test_sim_reassess.py`` stub ``subprocess.run`` with
tidied log text; these run the real ``ngspice -b`` on the issue's own
reproduction -- a PWL ramp whose one ``WHEN`` target is reached and another
never is -- and skip without the binary. What they guard is the evidence
match on ngspice's *own* log formatting (it pads the measurement name:
``measure  thigh  when(WHEN) : out of interval``), which the stubs spell with
single spaces.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from helpers.sim_reassess_bench import grade_view
from helpers.tool_probes import SKIP_NO_NGSPICE as _SKIP_NO_NGSPICE
from klayout_tools import sim
from klayout_tools.cli import main
from klayout_tools.sim_errors import SimError
from klayout_tools.sim_reassess import reassess_report

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

_BODY = "V1 out 0 PWL(0 0 10n 1)\nR1 out 0 1k\n"
_REACHED = {"name": "thalf", "spice": ".meas tran thalf when v(out)=0.5 rise=1"}
#: v(out) tops out at 1 V, so the 2 V crossing never happens.
_MISSED = {
    "name": "thigh",
    "spice": ".meas tran thigh when v(out)=2 rise=1",
    "limits": {"max": 1e-8},
}


def _run(directory: Path, measurements: list[dict], *, body: str = _BODY) -> dict:
    """A real local run of ``measurements`` over the ramp, in its own
    directory so one run's retained log never covers another's."""
    directory.mkdir(exist_ok=True)
    (directory / "body.spice").write_text(body)
    request = directory / "request.json"
    request.write_text(
        json.dumps(
            {
                "netlist": "body.spice",
                "analysis": {"kind": "tran", "args": "0.1n 20n"},
                "measurements": measurements,
                "options": {"keep_artifacts": True},
            }
        )
    )
    return sim.run_sim(str(request), backend="local")


def _archive(tmp_path: Path, reached_limits: dict) -> tuple[str, Path]:
    """``(request, report)`` of a default-policy run whose miss graded
    ``error``, the report committed beside the request."""
    report = _run(tmp_path, [{**_REACHED, "limits": reached_limits}, _MISSED])
    assert report["status"] == "error" and report["errored"] == 1
    assert report["coverage"]["skipped"] == [
        {"id": _LIMIT_ID, "reason": "unavailable_measurement"}
    ]
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report))
    return str(tmp_path / "request.json"), path


_LIMIT_ID = 'limit:[0,"default/novdd/27C","thigh","max"]'


@_SKIP_NO_NGSPICE
@pytest.mark.parametrize(
    "reached_limits, status", [({"max": 9e-9}, "pass_partial"), ({"max": 1e-9}, "fail")]
)
def test_real_ngspice_reassessed_miss_matches_the_null_run(
    tmp_path, reached_limits, status
):
    request, report = _archive(tmp_path, reached_limits)

    derived = reassess_report(request, str(report), ["thigh"])

    oracle = _run(
        tmp_path / "oracle",
        [{**_REACHED, "limits": reached_limits}, {**_MISSED, "on_unreached": "null"}],
    )
    assert grade_view(derived) == grade_view(oracle)
    corner = derived["corners"][0]
    miss = next(m for m in corner["measurements"] if m["name"] == "thigh")
    assert (miss["status"], miss["value"], miss["margin"]) == (
        "not_reached",
        None,
        None,
    )
    assert derived["coverage"]["skipped"] == [
        {"id": _LIMIT_ID, "reason": "not_reached"}
    ]
    assert derived["status"] == status and derived["not_reached"] == 1
    (row,) = derived["reassess"]["candidates"]
    assert row["outcome"] == "regraded"
    assert row["corner_status"] == {"from": "error", "to": corner["status"]}


@_SKIP_NO_NGSPICE
def test_real_ngspice_retained_log_is_the_evidence_and_stays_untouched(tmp_path):
    request, report = _archive(tmp_path, {"max": 9e-9})
    log = Path(json.loads(report.read_text())["corners"][0]["artifacts"]["log"])
    before = log.read_bytes()
    assert b"measure  thigh  when(WHEN) : out of interval" in before
    assert b" .meas tran thigh when v(out)=2 rise=1 failed!" in before
    report_before = report.read_bytes()

    reassess_report(request, str(report), ["thigh"])

    assert log.read_bytes() == before and report.read_bytes() == report_before
    assert "reassess" not in json.loads(report.read_text())


@_SKIP_NO_NGSPICE
def test_dc_lint_remains_outside_fail_on_diagnostic(tmp_path):
    (tmp_path / "body.spice").write_text("V1 out 0 0\nR1 out 0 1k\n")
    request = tmp_path / "dc.json"
    document = {
        "netlist": "body.spice",
        "analysis": {"kind": "dc", "args": "V1 0 1 0.1"},
        "measurements": [
            {
                "name": "mid",
                "spice": ".meas dc mid find v(out) at=0.5",
                "limits": {"max": 1},
            },
            {
                "name": "high",
                "spice": ".meas dc high find v(out) at=2",
                "limits": {"max": 1},
            },
        ],
        "options": {"keep_artifacts": True, "fail_on_diagnostic": ["measurement"]},
    }
    request.write_text(json.dumps(document))
    report = tmp_path / "dc-report.json"
    report.write_text(json.dumps(sim.run_sim(str(request), backend="local")))

    derived = reassess_report(str(request), str(report), ["high"])

    document["measurements"][1]["on_unreached"] = "null"
    request.write_text(json.dumps(document))
    oracle = sim.run_sim(str(request), backend="local")
    assert oracle["status"] == "pass_partial"
    assert oracle["corners"][0]["diagnostics"][-1]["code"] == "measurement"
    assert grade_view(derived) == grade_view(oracle)


@_SKIP_NO_NGSPICE
def test_expanded_card_echo_needs_its_original_declaration(tmp_path):
    # ngspice echoes the evaluated number, not the expression written here.
    miss = {**_MISSED, "spice": ".meas tran thigh when v(out)={1+1} rise=1"}
    report = _run(tmp_path, [_REACHED, miss])
    request = str(tmp_path / "request.json")
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report))
    derived = reassess_report(request, str(path), ["thigh"])
    oracle = _run(tmp_path / "oracle", [_REACHED, {**miss, "on_unreached": "null"}])
    assert grade_view(derived) == grade_view(oracle)

    # The request identity and the log digest settle the card without a deck.
    report["corners"][0]["artifacts"]["deck"] = None
    path.write_text(json.dumps(report))
    derived = reassess_report(request, str(path), ["thigh"])
    assert grade_view(derived) == grade_view(oracle)

    # A legacy report has only the deck to say what the number stood for.
    del report["environment"]["request_identity"]
    path.write_text(json.dumps(report))
    derived = reassess_report(request, str(path), ["thigh"])
    assert derived["reassess"]["candidates"][0]["reason"] == "card_identity_unconfirmed"
    assert derived["corners"][0]["status"] == "error"


@_SKIP_NO_NGSPICE
def test_bare_parameter_substitution_matches_retained_deck(tmp_path):
    body = _BODY + ".param vlimit=2\n"
    miss = {**_MISSED, "spice": ".meas tran thigh when v(out)=vlimit rise=1"}
    measurements = [{**_REACHED, "limits": {"max": 9e-9}}, miss]
    archive = _run(tmp_path, measurements, body=body)
    report = tmp_path / "report.json"
    report.write_text(json.dumps(archive))
    log = Path(archive["corners"][0]["artifacts"]["log"]).read_text()
    echo = next(line for line in log.splitlines() if "rise=1 failed!" in line)
    assert float(echo.partition("v(out)=")[2].split()[0]) == 2

    derived = reassess_report(str(tmp_path / "request.json"), str(report), ["thigh"])
    oracle = _run(
        tmp_path / "oracle",
        [measurements[0], {**miss, "on_unreached": "null"}],
        body=body,
    )

    assert derived["not_reached"] == 1
    assert grade_view(derived) == grade_view(oracle)

    # In a legacy archive the declaration still verifies the unsubstituted
    # parts of the echo, including which crossing the card requested.
    archive["corners"][0].pop("log_sha256")
    report.write_text(json.dumps(archive))
    log_path = Path(archive["corners"][0]["artifacts"]["log"])
    log_path.write_text(log.replace("rise=1 failed!", "rise=2 failed!"))
    with pytest.raises(SimError, match="failed card"):
        reassess_report(str(tmp_path / "request.json"), str(report), ["thigh"])


def _cli_sim(capsys, *, out: str, extra: tuple[str, ...] = ()) -> tuple[int, dict]:
    code = main(
        [
            "sim",
            "request.json",
            "--format",
            "json",
            "--backend",
            "local",
            "-o",
            out,
            *extra,
        ]
    )
    captured = capsys.readouterr()
    return code, json.loads(captured.out)


def _cli_reassess(capsys, report: str, *extra: str) -> tuple[int, dict]:
    code = main(
        [
            "sim-reassess",
            "request.json",
            report,
            "--format",
            "json",
            "--on-unreached-null",
            "thigh",
            *extra,
        ]
    )
    captured = capsys.readouterr()
    return code, json.loads(captured.out or captured.err)


def _cli_request(
    directory: Path, measurements: list[dict], *, analysis_args: str = "0.1n 20n"
) -> dict:
    document = {
        "netlist": "body.spice",
        "analysis": {"kind": "tran", "args": analysis_args},
        "measurements": copy.deepcopy(measurements),
        "options": {"keep_artifacts": True},
    }
    (directory / "body.spice").write_text(_BODY)
    (directory / "request.json").write_text(json.dumps(document))
    return document


@_SKIP_NO_NGSPICE
@pytest.mark.parametrize("legacy", [True, False])
def test_reused_output_directory_cannot_change_archived_failure(
    tmp_path, monkeypatch, capsys, legacy
):
    monkeypatch.chdir(tmp_path)
    miss = {**_MISSED, "spice": ".meas tran thigh when v(probe)=2 rise=1"}
    _cli_request(tmp_path, [{**_REACHED, "limits": {"max": 9e-9}}, miss])
    code, archived = _cli_sim(capsys, out="run")
    assert code == 4
    corner = archived["corners"][0]
    assert any("no such vector" in d["message"] for d in corner["diagnostics"])
    if legacy:
        corner.pop("log_sha256")
    source = tmp_path / "archived.json"
    source.write_text(json.dumps(archived))
    log = Path(corner["artifacts"]["log"])
    old_log = log.read_bytes()

    body = tmp_path / "body.spice"
    body.write_text(_BODY + "Vprobe probe 0 1\n")
    assert _cli_sim(capsys, out="run")[0] == 4
    assert log.read_bytes() != old_log
    assert "out of interval" in log.read_text()
    body.write_text(_BODY)

    code, derived = _cli_reassess(capsys, "archived.json")

    assert code == 4
    assert grade_view(derived) == grade_view(archived) | {"not_reached": 0}
    (row,) = derived["reassess"]["candidates"]
    assert row["reason"] == "archive_observation_mismatch"
    assert ("different engine failure" if legacy else "digest") in row["detail"]


@_SKIP_NO_NGSPICE
@pytest.mark.parametrize("change", ["window", "grid", "expression"])
def test_detectable_request_drift_is_refused(tmp_path, monkeypatch, capsys, change):
    monkeypatch.chdir(tmp_path)
    reach = {"name": "swing", "expr": "vecmax(v(out))", "limits": {"max": 1.1}}
    earlier_miss = {**_MISSED, "spice": _REACHED["spice"].replace("thalf", "thigh")}
    original_args = "0.1n 4n" if change == "window" else "0.1n 20n"
    request = _cli_request(
        tmp_path,
        [reach, earlier_miss if change == "window" else _MISSED],
        analysis_args=original_args,
    )
    assert _cli_sim(capsys, out="run")[0] == 4
    if change == "window":
        request["analysis"]["args"] = "0.1n 20n"
    elif change == "grid":
        request["corners"] = {"temperature_c": [27, 85]}
    else:
        request["measurements"][0]["expr"] = "2 * vecmax(v(out))"
    (tmp_path / "request.json").write_text(json.dumps(request))

    code, response = _cli_reassess(capsys, "run/report.json")

    assert code == 1
    message = response["error"]["message"]
    assert {"window": "analysis", "grid": "corner grid", "expression": "swing"}[
        change
    ] in message


@_SKIP_NO_NGSPICE
def test_relative_plot_is_protected_and_linked_to_derived_worst_case(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    request = _cli_request(
        tmp_path, [{**_REACHED, "limits": {"max": 9e-9}}, {**_MISSED, "optional": True}]
    )
    code, archive = _cli_sim(capsys, out="run", extra=("--plot", "plots"))
    assert code == 0 and archive["measurements"][1]["plot"] is None
    plot = next(plot for plot in archive["plots"] if plot["signal"] == "v(out)")
    target = Path(plot["path"])
    assert target.parent == Path("plots")
    before = target.read_bytes()

    code, response = _cli_reassess(
        capsys, "run/report.json", "--report-out", str(target)
    )
    assert code == 2 and "existing path" in response["error"]["message"]
    assert target.read_bytes() == before

    code, derived = _cli_reassess(capsys, "run/report.json")
    assert code == 0
    request["measurements"][1]["on_unreached"] = "null"
    (tmp_path / "request.json").write_text(json.dumps(request))
    _, oracle = _cli_sim(capsys, out="oracle", extra=("--plot", "plots"))
    assert derived["measurements"][1]["plot"] == str(target)
    assert grade_view(derived) == grade_view(oracle)


@_SKIP_NO_NGSPICE
@pytest.mark.parametrize("legacy", [True, False])
def test_cli_policy_keeps_independent_optional_miss_inconclusive(
    tmp_path, monkeypatch, capsys, legacy
):
    monkeypatch.chdir(tmp_path)
    independent = {
        "name": "other",
        "spice": ".meas tran other when v(out)=3 rise=1",
        "optional": True,
    }
    request = _cli_request(
        tmp_path,
        [
            {**_REACHED, "limits": {"max": 9e-9}},
            {**_MISSED, "optional": True},
            independent,
        ],
    )
    policy = ("--fail-on-diagnostic", "measurement_absent")
    code, archive = _cli_sim(capsys, out="run", extra=policy)
    assert code == 4 and archive["status"] == "inconclusive"
    if legacy:
        archive["corners"][0].pop("fail_on_diagnostic")
        Path("run/report.json").write_text(json.dumps(archive))

    code, derived = _cli_reassess(capsys, "run/report.json")
    assert code == 4 and derived["status"] == "inconclusive"

    request["measurements"][1]["on_unreached"] = "null"
    Path("request.json").write_text(json.dumps(request))
    oracle_code, oracle = _cli_sim(capsys, out="oracle", extra=policy)
    assert oracle_code == 4
    assert grade_view(derived) == grade_view(oracle)


@_SKIP_NO_NGSPICE
def test_cli_policy_is_recorded_even_if_source_status_hides_it(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.chdir(tmp_path)
    request = _cli_request(tmp_path, [{**_REACHED, "limits": {"max": 9e-9}}, _MISSED])
    policy = ("--fail-on-diagnostic", "measurement_not_reached")
    code, archive = _cli_sim(capsys, out="run", extra=policy)
    assert code == 4 and archive["status"] == "error"
    assert archive["corners"][0]["fail_on_diagnostic"] == ["measurement_not_reached"]

    code, derived = _cli_reassess(capsys, "run/report.json")
    assert code == 4 and derived["status"] == "inconclusive"

    request["measurements"][1] = {**_MISSED, "on_unreached": "null"}
    Path("request.json").write_text(json.dumps(request))
    oracle_code, oracle = _cli_sim(capsys, out="oracle", extra=policy)
    assert oracle_code == 4
    assert grade_view(derived) == grade_view(oracle)
