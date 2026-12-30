"""What a direct attach needs beyond a row's coordinates and ID (#11633)."""

import json
import shutil

import pytest

from helpers.sim_reports import sim_report
from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_batch_attach_process as process
from klayout_tools.sim_batch_contract import BatchError
from klayout_tools.sim_corner_point import CornerPoint
from klayout_tools.sim_corners import _corner_points_to_wire
from test_sim_batch import (
    _batch_request,
    _FakeRunner,
    _install_fake_batch_transport,
    _status,
    _write_body,
    _write_request,
)

_needs_ngspice = pytest.mark.skipif(
    shutil.which("ngspice") is None, reason="ngspice required"
)


def _attach(tmp_path, monkeypatch, request, report, submitted=None):
    """Attach ``job-1``, whose report is ``report``, from a fresh directory."""
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    runner.outputs = {"report.json": json.dumps(report)}
    if submitted is not None:
        runner.queue(
            "job-1/inputs/request.json -", fake_completed(json.dumps(submitted))
        )
    _install_fake_batch_transport(monkeypatch, runner=runner)
    path = _write_request(tmp_path, request)
    try:
        return sim.run_sim(
            str(path), attach_job_id="job-1", artifacts_dir=str(tmp_path / "fresh")
        )
    finally:
        assert runner.argvs_matching("launch") == []


def test_an_empty_request_refuses_a_job_that_ran_a_corner(tmp_path, monkeypatch):
    _write_body(tmp_path)
    request = _batch_request(
        tmp_path,
        models={},
        corners={"temperature_c": [27]},
        exclude=[{"temperature_c": 27}],
    )

    with pytest.raises(sim.SimError) as error:
        _attach(
            tmp_path,
            monkeypatch,
            request,
            json.loads(sim_report(["default/novdd/27C"])),
        )

    assert error.value.code == "batch_report_invalid"
    assert "1 corner rows for 0 requested" in str(error.value)
    empty = _attach(tmp_path, monkeypatch, request, json.loads(sim_report([])))
    assert (empty["status"], empty["corners"]) == ("not_checked", [])


def _verify(monkeypatch, submitted, request, points, *, environment=None, tied=False):
    monkeypatch.setattr(process, "_read_document", lambda *args: submitted)
    process.verify_unit_evidence(
        None, "job-1", request, "body.spice", None, None, points, environment, tied=tied
    )


@pytest.mark.parametrize(
    ("ran_models", "requested_models"),
    [
        ({"pdk": "gf180mcuC"}, {"pdk": "gf180mcuD"}),
        ({"pdk_root": "/pdks/a"}, {"pdk_root": "/pdks/b"}),
        (
            {"pdk": "same", "pdk_root": "/pdks/a"},
            {"pdk": "same", "pdk_root": "/pdks/b"},
        ),
    ],
    ids=["variant", "root-without-variant", "root-with-variant"],
)
def test_a_relative_library_is_compared_with_the_pdk_it_resolves_under(
    monkeypatch, ran_models, requested_models
):
    lib = {"lib": "libs.tech/ngspice/device.lib"}
    points = [CornerPoint("tt", {}, 27.0)]
    submitted = {"models": {**lib, **ran_models}, "corners": {"process": ["tt"]}}

    _verify(monkeypatch, submitted, {"models": {**lib, **ran_models}}, points)
    with pytest.raises(BatchError):
        _verify(monkeypatch, submitted, {"models": {**lib, **requested_models}}, points)


def _injected_point(scale, sigma):
    return CornerPoint(
        None,
        {},
        27.0,
        sample_index=0,
        mc_seed={"rndseed": 1, "process_seed": 2, "mismatch_seed": 3},
        mc_injected=[
            {
                "instance": "rload",
                "parameter": "m",
                "param": "mc_inj_rload_m",
                "scale": scale,
                "draw": 1.0,
                "relative_delta": scale * sigma,
                "value": 1 + scale * sigma,
            }
        ],
    )


@pytest.mark.parametrize("wire", ["axis", "explicit-points"])
def test_the_injection_scale_is_read_from_the_submitted_job(monkeypatch, wire):
    ran, requested = _injected_point(1.0, 0.25), _injected_point(2.0, 0.125)
    submitted = (
        {"_explicit_points": _corner_points_to_wire([ran])}
        if wire == "explicit-points"
        else {
            "monte_carlo": {
                "injected_scale": 1,
                "injected": [
                    {"instance": "rload", "parameter": "m", "relative_sigma": 0.25}
                ],
            }
        }
    )

    _verify(monkeypatch, submitted, {}, [ran])
    with pytest.raises(BatchError):
        _verify(monkeypatch, submitted, {}, [requested])


@pytest.mark.parametrize("source", ["report-with-receipt", "explicit-points"])
def test_attach_compares_scanned_parameter_values(monkeypatch, source):
    def point(value):
        return CornerPoint(
            None,
            {},
            27,
            sample_index=0,
            mc_seed={
                "rndseed": 1,
                "process_seed": 2,
                "mismatch_seed": 3,
                "mismatch_scale": 2,
                "mismatch_params": {"sg13g2_lv_nmos_delvto_mm": value},
            },
        )

    requested = point(0.0078)

    def verify(ran):
        if source == "report-with-receipt":
            return _verify(
                monkeypatch,
                None,
                {},
                [requested],
                environment={"monte_carlo": ran.mc_seed},
                tied=True,
            )
        submitted = {"_explicit_points": _corner_points_to_wire([ran])}
        return _verify(monkeypatch, submitted, {}, [requested])

    with pytest.raises(BatchError, match="mismatch parameter assignments") as error:
        verify(point(0.008))
    assert error.value.code == "batch_report_invalid"
    verify(requested)


def test_attach_requires_mismatch_evidence_without_a_receipt_or_map(monkeypatch):
    point = CornerPoint(
        None,
        {},
        27,
        sample_index=0,
        mc_seed={"mismatch_scale": 0, "mismatch_param": "mc_mm_switch"},
    )
    with pytest.raises(BatchError, match="mismatch parameter assignments") as error:
        _verify(monkeypatch, {}, {}, [point])
    assert error.value.code == "batch_report_invalid"


@_needs_ngspice
def test_attach_refuses_equal_draws_from_another_injection_scale(tmp_path, monkeypatch):
    (tmp_path / "body.spice").write_text(
        "Vbias out 0 {mc_inj_scale}\nRload out 0 1k m='mc_inj_rload_m'\n"
    )

    def request(scale, sigma):
        return _batch_request(
            tmp_path,
            models={},
            analysis={"kind": "op", "args": ""},
            measurements=[{"name": "out", "expr": "v(out)", "limits": {"max": 1.5}}],
            monte_carlo={
                "n": 1,
                "seed": 11,
                "vary": "mismatch",
                "injected_scale": scale,
                "injected": [
                    {"instance": "rload", "parameter": "m", "relative_sigma": sigma}
                ],
            },
        )

    ran, requested = request(1, 0.25), request(2, 0.125)
    reports = [
        sim.run_sim(str(_write_request(tmp_path, doc)), backend="local")
        for doc in (ran, requested)
    ]
    assert [r["status"] for r in reports] == ["pass", "fail"]
    draws = [r["corners"][0]["monte_carlo"]["injected"] for r in reports]
    assert [d["value"] for d in draws[0]] == [d["value"] for d in draws[1]]

    with pytest.raises(sim.SimError) as error:
        _attach(tmp_path, monkeypatch, requested, reports[0], submitted=ran)

    assert error.value.code == "batch_report_invalid"
    matching = _attach(
        tmp_path, monkeypatch, requested, reports[1], submitted=requested
    )
    assert matching["status"] == "fail"


@_needs_ngspice
def test_attach_refuses_other_pdk_mismatch_cards_with_the_same_scale(
    tmp_path, monkeypatch
):
    (tmp_path / "body.spice").write_text(
        ".param mc_mm_switch=0\nVbias out 0 {mc_mm_switch}\nRload out 0 1k\n"
    )
    request = _batch_request(
        tmp_path,
        models={"pdk": "sky130A"},
        analysis={"kind": "op", "args": ""},
        measurements=[{"name": "out", "expr": "v(out)", "limits": {"max": 1}}],
        monte_carlo={"n": 1, "seed": 11, "vary": "mismatch", "mismatch_scale": 2},
    )
    other_pdk = {**request, "models": {"pdk": "gf180mcuD"}}
    other, expected = [
        sim.run_sim(
            str(_write_request(tmp_path, doc)),
            backend="local",
            artifacts_dir=str(tmp_path / doc["models"]["pdk"]),
        )
        for doc in (other_pdk, request)
    ]
    assert (other["status"], expected["status"]) == ("pass", "fail")
    assert other["corners"][0]["monte_carlo"] == expected["corners"][0]["monte_carlo"]

    with pytest.raises(sim.SimError, match="mismatch parameter assignments") as error:
        _attach(tmp_path, monkeypatch, request, other)

    assert error.value.code == "batch_report_invalid"
    collected = _attach(tmp_path, monkeypatch, request, expected)
    assert collected["status"] == "fail"
    assert collected["corners"][0]["measurements"][0]["value"] == 2


@_needs_ngspice
def test_a_workers_own_id_grades_like_the_unit_it_names(tmp_path, monkeypatch):
    (tmp_path / "body.spice").write_text(
        "Blo lo 0 V={mc_sample_index < (temper < 50 ? 1 : 4)}\n"
        "Bhi hi 0 V={mc_sample_index < (temper < 50 ? 9 : 6)}\n"
        "Rlo lo 0 1k\nRhi hi 0 1k\n"
    )
    request = _batch_request(
        tmp_path,
        models={},
        monte_carlo={
            "n": 10,
            "seed": 37,
            "vary": "mismatch",
            "probit_sigma": {
                "name": "noise_sigma",
                "sources": [
                    {"measurement": "lo", "stimulus": -1},
                    {"measurement": "hi", "stimulus": 1},
                ],
                "unit": "mV",
                "limits": {"max": 2.5},
                "grid": "mean",
                "spec_row": "noise",
            },
        },
        corners={"temperature_c": [27, 85]},
        analysis={"kind": "tran", "args": "0.1n 2n"},
        measurements=[
            {"name": name, "spice": f".meas tran {name} FIND v({name}) AT=1n"}
            for name in ("lo", "hi")
        ],
    )
    ran = sim.run_sim(str(_write_request(tmp_path, request)), backend="local")
    respelled = json.loads(json.dumps(ran))
    requested_id = respelled["corners"][0]["corner_id"]
    respelled["corners"][0]["corner_id"] = "worker-row-0"

    exact, aliased = (
        _attach(tmp_path, monkeypatch, request, report) for report in (ran, respelled)
    )

    assert aliased["corners"][0]["corner_id"] == "worker-row-0"
    assert requested_id not in [c["corner_id"] for c in aliased["corners"]]
    assert aliased["status"] == exact["status"] == "pass"
    assert aliased["measurements"][-1] == exact["measurements"][-1]
    assert aliased["measurements"][-1]["status"] == "pass"
    for mine, theirs in zip(
        aliased["measurements"][:-1], exact["measurements"][:-1], strict=True
    ):
        assert [g["corner_id"] for g in mine["monte_carlo"]["by_corner"]] == [
            g["corner_id"] for g in theirs["monte_carlo"]["by_corner"]
        ]
