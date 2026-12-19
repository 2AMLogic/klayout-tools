"""``measurements[].noise`` -- native noise-spectrum measurements (#2938)."""

from __future__ import annotations

import builtins
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from helpers.tool_probes import SKIP_NO_NGSPICE as _SKIP_NO_NGSPICE
from klayout_tools import sim, sim_noise


def _write_request(tmp_path: Path, request: dict) -> Path:
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    return path


ARGS = "v(out) V1 dec 50 10 1e7"
ANALYSIS = {"kind": "noise", "args": ARGS}


def _noise_rawfile(tmp_path, plotname="Integrated Noise", vtype="voltage"):
    path = tmp_path / "waveform.raw"
    path.write_text(
        f"Plotname: {plotname}\nFlags: real\nNo. Variables: 1\nNo. Points: 4\n"
        f"Variables:\n0 onoise_total {vtype}\nValues:\n0 1\n1 2\n2 3\n3 4\n"
    )
    return path


@pytest.mark.parametrize(
    ("kind", "plotname", "vtype", "representation", "stride"),
    [
        ("noise", "Integrated Noise", "voltage", "amplitude", None),
        ("noise", "Integrated Noise - V^2 or A^2", "voltage", "power", None),
        ("noise", "Integrated Noise", "current^2", "power", None),
        ("noise", "Integrated Noise", "voltage", "amplitude", 2),
        ("ac", "AC Analysis", "voltage", None, None),
    ],
)
def test_waveform_conversion_uses_only_rawfile_header(
    tmp_path, monkeypatch, kind, plotname, vtype, representation, stride
):
    raw = _noise_rawfile(tmp_path, plotname, vtype)
    artifact = raw.with_suffix(".raw.json")
    expected = sim.parse_ascii_rawfile(str(raw))
    if stride == 2:
        expected["points"] = [[1.0], [3.0], [4.0]]
    original_open = builtins.open

    def reject_artifact_read(path, mode="r", *args, **kwargs):
        if path == str(artifact) or path == artifact:
            assert mode == "w", "waveform JSON reopened for reading"
        return original_open(path, mode, *args, **kwargs)

    fields = {}
    diagnostics = []
    with monkeypatch.context() as guard:
        guard.setattr(builtins, "open", reject_artifact_read)
        guard.setattr("io.open", reject_artifact_read)
        result = sim._persist_waveform_artifact(
            str(raw),
            raw.stat().st_size,
            None,
            {"kind": kind},
            diagnostics,
            fields,
            stride,
        )
    assert result == str(artifact)
    assert artifact.read_bytes() == json.dumps(expected).encode("utf-8")
    assert fields == (
        {"noise_representation": representation} if representation else {}
    )
    assert diagnostics == []


def test_skipped_and_malformed_noise_artifacts_publish_no_representation(tmp_path):
    raw = _noise_rawfile(tmp_path)
    raw.write_text(raw.read_text().replace("3 4\n", "3 malformed\n"))
    artifact = raw.with_suffix(".raw.json")
    size = raw.stat().st_size
    fields = {}
    diagnostics = []
    assert (
        sim._persist_waveform_artifact(
            str(raw), size, size - 1, ANALYSIS, diagnostics, fields
        )
        is None
    )
    assert [d["code"] for d in diagnostics] == ["waveform_too_large"]
    assert fields == {}
    assert not artifact.exists()
    with pytest.raises(ValueError, match="malformed"):
        sim._persist_waveform_artifact(str(raw), size, size, ANALYSIS, [], fields)
    assert fields == {}
    assert not artifact.exists()


def _spec(**noise):
    return {"name": "n0", "noise": {"quantity": "inoise", **noise}}


def _validate(spec, analysis=ANALYSIS):
    sim._validate_measurement_forms([spec])
    sim_noise.validate_noise_context([spec], analysis)


# ---------------------------------------------------------------- validation


@pytest.mark.parametrize(
    "spec, match",
    [
        (_spec(), "exactly one of 'at_hz'"),
        (_spec(at_hz=1e3, band_hz=[1e3, 1e4]), "exactly one of 'at_hz'"),
        (_spec(band_hz=[1e4, 1e3]), "lo < hi"),
        (_spec(band_hz=[1e3, 1e3]), "lo < hi"),
        (_spec(band_hz=[1e3]), "two positive"),
        (_spec(at_hz=-1), "positive finite"),
        (_spec(at_hz=True), "positive finite"),
        (_spec(at_hz=1e3, bogus=1), "unknown noise key"),
        ({"name": "n0", "noise": {"quantity": "vnoise", "at_hz": 1}}, "quantity"),
        (
            {"name": "n0", "noise": {"quantity": "inoise", "at_hz": 5}, "expr": "1"},
            "n0",
        ),
        ({"name": "n0", "noise": [1]}, "must be an object"),
        ({"name": "a.b", "noise": {"quantity": "inoise", "at_hz": 5}}, "a.b"),
    ],
)
def test_malformed_entries_fail_naming_the_entry(spec, match):
    with pytest.raises(sim.SimError, match=match) as exc:
        _validate(spec)
    assert spec["name"] in str(exc.value)


def test_frequency_outside_swept_range_is_refused():
    with pytest.raises(sim.SimError, match=r"n0.*outside the swept range"):
        _validate(_spec(at_hz=1e9))
    with pytest.raises(sim.SimError, match=r"n0.*outside the swept range"):
        _validate(_spec(band_hz=[1.0, 1e3]))


def test_noise_under_a_non_noise_analysis_is_refused():
    with pytest.raises(sim.SimError, match=r"n0.*analysis.kind \"noise\""):
        _validate(_spec(at_hz=1e3), {"kind": "ac", "args": "dec 5 1 1e6"})


def test_duplicate_name_is_refused():
    specs = [_spec(at_hz=1e3), {"name": "N0", "expr": "1"}]
    with pytest.raises(sim.SimError, match="more than once"):
        sim._validate_measurement_forms(specs)


def _step_doc(meas, *, name="n", analysis=ANALYSIS, top=None):
    doc = {
        "analysis_steps": [{"name": name, "analysis": analysis, "measurements": meas}]
    }
    if top is not None:
        doc["measurements"] = top
    return doc


@pytest.mark.parametrize(
    ("request_doc", "meas_name", "match"),
    [
        (_step_doc([], top=[_spec(at_hz=1e3)]), "n0", r"derived expression"),
        (
            _step_doc(
                [_spec(at_hz=1e3)],
                name="ac1",
                analysis={"kind": "ac", "args": "dec 5 10 1e5"},
            ),
            "ac1.n0",
            r'analysis.kind "noise"',
        ),
        (_step_doc([_spec(at_hz=1e9)]), "n.n0", "outside the swept range"),
        (_step_doc([_spec(band_hz=[1.0, 1e3])]), "n.n0", "outside the swept range"),
        (
            _step_doc(
                [
                    {
                        "name": "n0",
                        "noise": {
                            "quantity": "onoise",
                            "at_hz": 1e3,
                            "mechanism": "thermal",
                        },
                    }
                ],
                analysis={"kind": "noise", "args": ARGS + " 1"},
            ),
            "n.n0",
            r"noise\.mechanism.*analysis_steps",
        ),
        (
            _step_doc(
                [
                    {
                        "name": "n0",
                        "noise": {
                            "quantity": "onoise",
                            "band_hz": [100, 1e5],
                            "top_n": 2,
                        },
                    }
                ]
            ),
            "n.n0",
            r"noise\.top_n.*analysis_steps",
        ),
        (
            {
                "analysis_steps": [
                    {
                        "name": "a",
                        "analysis": ANALYSIS,
                        "measurements": [{"name": "fwd", "expr": "b.n0"}],
                    },
                    {
                        "name": "b",
                        "analysis": ANALYSIS,
                        "measurements": [_spec(at_hz=1e3)],
                    },
                ]
            },
            "a.fwd",
            "not an earlier step",
        ),
    ],
)
def test_step_noise_validation_refuses_bad_scopes_naming_measurement(
    request_doc, meas_name, match
):
    from klayout_tools import sim_steps

    with pytest.raises(sim.SimError, match=match) as exc:
        sim_steps.resolve_analysis_steps(request_doc)
    assert meas_name in str(exc.value)


def test_suffixed_sweep_args_are_parsed():
    swept = sim_noise.swept_range({"args": "v(out) V1 dec 10 1k 10meg 1"})
    assert swept == ("dec", 1e3, 1e7)


# ------------------------------------------------------------------ emission


def _control(spec, analysis=ANALYSIS):
    lowered = sim_noise.lower_measurements([spec], analysis)
    return sim._corner_deck_control_lines(
        point=SimpleNamespace(supply_v={}, params={}),
        analysis=analysis,
        measurements_spec=lowered,
        raw_path=None,
        osdi_preload=(),
    )


def test_emission_has_helpers_before_the_named_let_and_hides_nothing_else():
    lines = _control(_spec(band_hz=[1e3, 1e5]))
    final = next(i for i, ln in enumerate(lines) if ln.startswith("let n0 = "))
    assert lines[final + 1] == "print n0"
    assert any("__klt_nz_n0_" in ln for ln in lines[:final])
    assert lines.index("noise " + ARGS) < final
    assert "noise1.inoise_spectrum" in "\n".join(lines)


def test_spot_form_uses_log_interpolation_on_dec_and_linear_on_lin():
    dec = "\n".join(_control(_spec(at_hz=1e3)))
    assert "ln(" in dec
    lin_analysis = {"kind": "noise", "args": "v(out) V1 lin 100 10 1e5"}
    lin = "\n".join(_control(_spec(at_hz=1e3), lin_analysis))
    assert "ln(" not in lin


def test_other_forms_are_untouched():
    spec = {"name": "m", "expr": "v(out)"}
    assert sim_noise.lower_measurements([spec], ANALYSIS) == [spec]


# --------------------------------------------------------------- integration


def _write_rc(tmp_path: Path) -> None:
    (tmp_path / "rc.spice").write_text(
        "V1 in 0 DC 0 AC 1\nR1 in out 10k\nC1 out 0 1n\n"
    )


def _run(tmp_path, analysis, measurements):
    request = _write_request(
        tmp_path,
        {"netlist": "rc.spice", "analysis": analysis, "measurements": measurements},
    )
    report = sim.run_sim(str(request))
    (corner,) = report["corners"]
    assert corner["diagnostics"] == [], corner["diagnostics"]
    return {m["name"]: m["value"] for m in corner["measurements"]}


@_SKIP_NO_NGSPICE
def test_band_value_matches_ngspice_total_on_a_band_limited_rerun(tmp_path):
    _write_rc(tmp_path)
    full = _run(
        tmp_path,
        {"kind": "noise", "args": "v(out) V1 dec 50 10 1e7"},
        [
            {"name": "band", "noise": {"quantity": "onoise", "band_hz": [1e3, 1e5]}},
            {"name": "total", "expr": "onoise_total"},
        ],
    )
    limited = _run(
        tmp_path,
        {"kind": "noise", "args": "v(out) V1 dec 50 1e3 1e5"},
        [{"name": "total", "expr": "onoise_total"}],
    )
    assert full["band"] == pytest.approx(limited["total"], rel=1e-3)
    assert full["band"] < full["total"]


@_SKIP_NO_NGSPICE
def test_band_edges_between_grid_points_stay_close_to_the_dense_answer(tmp_path):
    _write_rc(tmp_path)
    off_grid = [1234.0, 56789.0]
    coarse = _run(
        tmp_path,
        {"kind": "noise", "args": "v(out) V1 dec 50 10 1e7"},
        [{"name": "b", "noise": {"quantity": "onoise", "band_hz": off_grid}}],
    )
    limited = _run(
        tmp_path,
        {"kind": "noise", "args": f"v(out) V1 lin 20000 {off_grid[0]} {off_grid[1]}"},
        [{"name": "t", "expr": "onoise_total"}],
    )
    assert coarse["b"] == pytest.approx(limited["t"], rel=2e-3)


@_SKIP_NO_NGSPICE
def test_spot_density_matches_the_analytic_rc_spectrum(tmp_path):
    import math

    _write_rc(tmp_path)
    r, c, kt4 = 10e3, 1e-9, 4 * 1.380649e-23 * 300.15

    def analytic(f):
        return math.sqrt(kt4 * r) / math.sqrt(1 + (2 * math.pi * f * r * c) ** 2)

    vals = _run(
        tmp_path,
        {"kind": "noise", "args": "v(out) V1 dec 50 10 1e7"},
        [
            {"name": "on_grid", "noise": {"quantity": "onoise", "at_hz": 1e3}},
            {"name": "between", "noise": {"quantity": "onoise", "at_hz": 12345.0}},
            {"name": "top", "noise": {"quantity": "onoise", "at_hz": 1e7}},
            {"name": "inp", "noise": {"quantity": "inoise", "at_hz": 1e3}},
        ],
    )
    assert vals["on_grid"] == pytest.approx(analytic(1e3), rel=5e-3)
    assert vals["between"] == pytest.approx(analytic(12345.0), rel=5e-3)
    assert vals["top"] == pytest.approx(analytic(1e7), rel=5e-3)
    assert vals["inp"] == pytest.approx(analytic(1e3), rel=5e-3)  # V1 gain is 1 at 1k
    assert json.dumps(vals)


@_SKIP_NO_NGSPICE
def test_stepped_noise_matches_scalar_parity_across_resistors_and_grids(tmp_path):
    divider = "V1 in 0 DC 0 AC 1\nR1 in out 1k\nR2 out 0 {r2}\nC1 out 0 1n\n"
    (tmp_path / "div.spice").write_text(divider.format(r2="2k"))
    meas = [
        {"name": "in_spot", "noise": {"quantity": "inoise", "at_hz": 1234.0}},
        {"name": "on_spot", "noise": {"quantity": "onoise", "at_hz": 1234.0}},
        {
            "name": "in_band",
            "noise": {"quantity": "inoise", "band_hz": [137.0, 4321.0]},
        },
        {
            "name": "on_band",
            "noise": {"quantity": "onoise", "band_hz": [137.0, 4321.0]},
        },
        {"name": "itot", "expr": "inoise_total"},
        {"name": "otot", "expr": "onoise_total"},
    ]
    grid_a = "v(out) V1 dec 15 10 1e5"
    grid_b = "v(out) V1 lin 41 50 10050"
    stepped = _write_request(
        tmp_path,
        {
            "netlist": "div.spice",
            "analysis_steps": [
                {
                    "name": "a",
                    "alter": {"R2": 2000},
                    "analysis": {"kind": "noise", "args": grid_a},
                    "measurements": meas,
                },
                {
                    "name": "b",
                    "alter": {"R2": 8000},
                    "analysis": {"kind": "noise", "args": grid_b},
                    "measurements": meas,
                },
                {
                    "name": "post",
                    "analysis": {"kind": "op", "args": ""},
                    "measurements": [
                        {"name": "ratio", "expr": "b.on_band / a.on_band"},
                        {"name": "fa", "expr": "a.spectrum.frequency[15]"},
                    ],
                },
            ],
            "measurements": [{"name": "fb", "expr": "b.spectrum.frequency[2]"}],
        },
    )
    corner = sim.run_sim(str(stepped))["corners"][0]
    assert corner["status"] == "pass", corner["diagnostics"]
    got = {m["name"]: m["value"] for m in corner["measurements"]}
    for step_name, r2, args in (("a", 2000, grid_a), ("b", 8000, grid_b)):
        (tmp_path / f"s_{step_name}.spice").write_text(divider.format(r2=r2))
        ref_req = _write_request(
            tmp_path,
            {
                "netlist": f"s_{step_name}.spice",
                "analysis": {"kind": "noise", "args": args},
                "measurements": meas,
            },
        )
        ref_corner = sim.run_sim(str(ref_req))["corners"][0]
        ref = {m["name"]: m["value"] for m in ref_corner["measurements"]}
        for entry in meas:
            k = entry["name"]
            assert got[f"{step_name}.{k}"] == pytest.approx(ref[k], rel=1e-9)
    # `post.ratio` divides the full-precision plot scalars before printing.
    assert got["post.ratio"] == pytest.approx(
        got["b.on_band"] / got["a.on_band"], rel=1e-5
    )
    assert got["post.fa"] == pytest.approx(100.0)
    assert got["fb"] == pytest.approx(550.0)


@_SKIP_NO_NGSPICE
def test_failed_second_noise_solve_supplies_no_stale_values(tmp_path):
    _write_rc(tmp_path)
    req = _write_request(
        tmp_path,
        {
            "netlist": "rc.spice",
            "analysis_steps": [
                {
                    "name": "ok",
                    "analysis": {"kind": "noise", "args": "v(out) V1 dec 10 10 1e5"},
                    "measurements": [_spec(band_hz=[100, 1e4])],
                },
                {
                    "name": "bad",
                    "analysis": {"kind": "noise", "args": "v(out) VNOPE dec 10 10 1e5"},
                    "measurements": [_spec(band_hz=[100, 1e4])],
                },
                {
                    "name": "post",
                    "analysis": {"kind": "op", "args": ""},
                    "measurements": [
                        {"name": "from_ok", "expr": "ok.n0"},
                        {"name": "from_bad", "expr": "bad.n0"},
                    ],
                },
            ],
            "measurements": [
                {"name": "f_ok", "expr": "ok.spectrum.frequency[10]"},
                {"name": "f_bad", "expr": "bad.spectrum.frequency[1]"},
            ],
        },
    )
    corner = sim.run_sim(str(req))["corners"][0]
    assert [s["status"] for s in corner["steps"]] == ["ok", "error", "ok"]
    by = {m["name"]: m for m in corner["measurements"]}
    assert by["ok.n0"]["status"] == "pass" and by["ok.n0"]["value"] > 0
    assert by["post.from_ok"]["value"] == pytest.approx(by["ok.n0"]["value"])
    assert by["f_ok"]["value"] == pytest.approx(100.0)
    for stale in ("bad.n0", "post.from_bad", "f_bad"):
        assert by[stale]["value"] is None and by[stale]["status"] == "error"
