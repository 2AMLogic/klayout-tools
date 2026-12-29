"""Capture-only DC needs the original, complete sweep grid to recover (#11271)."""

import json
import re
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_NGSPICE as real_ngspice
from klayout_tools import sim, sim_dc_waveform

CAPACITIVE = "Vdrive in 0 DC 0\nC1 in out 1n\nC2 out 0 1n\n"
#: A second, independent floating capacitor so a nested sweep still steps.
NESTED = "Vdrive in 0 DC 0\nVbias b 0 DC 0\nC1 in out 1n\nC2 out 0 1n\nC3 b out 1n\n"
#: A resistor whose sweep still steps: `out` floats behind `C1`.
RESISTOR = "Vdrive in 0 DC 0\nR1 in 0 1k\nC1 in out 1n\nC2 out 0 1n\n"
CURRENT = "Idrive 0 out DC 0\nC1 out 0 1n\n"
STEPPING = {"singular_matrix", "nonconvergence"}

#: Rows observed with ngspice 47 (2026-12-25), as the issue's table records
#: them. The 0.1-step axis is ngspice's own accumulated rounding.
_TENTHS = [
    "0.000000000000000e+00",
    "1.000000000000000e-01",
    "2.000000000000000e-01",
    "3.000000000000000e-01",
    "4.000000000000000e-01",
    "5.000000000000000e-01",
    "6.000000000000000e-01",
    "7.000000000000000e-01",
    "7.999999999999999e-01",
    "8.999999999999999e-01",
    "9.999999999999999e-01",
]
_GRIDS = [
    ("V1 0 1 0.3", "v(v-sweep)", ["0", "0.3", "0.6", "0.9"]),
    ("V1 1 0 -0.25", "v(v-sweep)", ["1", "0.75", "0.5", "0.25", "0"]),
    ("V1 0 1 0.1", "v(v-sweep)", _TENTHS),
    ("V1 0.5 0.5 0.1", "v(v-sweep)", ["0.5"]),
    ("V1 0.5 0.5 -0.1", "v(v-sweep)", ["0.5"]),
    ("V1 -1 1 0.5", "v(v-sweep)", ["-1", "-0.5", "0", "0.5", "1"]),
    ("V1 0 1k 100", "v(v-sweep)", [str(v) for v in range(0, 1001, 100)]),
    ("Idrive 0 1m 0.1m", "i(i-sweep)", [str(v / 10000) for v in range(11)]),
    ("R1 1k 10k 3k", "res-sweep", ["1000", "4000", "7000", "10000"]),
    ("temp -40 125 10", "temp-sweep", [str(v) for v in range(-40, 121, 10)]),
    ("TEMP 0 100 50", "temp-sweep", ["0", "50", "100"]),
    ("V1 0 1 0.5 V2 0 1 0.5", "v(v-sweep)", ["0", "0.5", "1"] * 3),
    ("V1 0 100m 40m V2 0 1 0.5", "v(v-sweep)", ["0", "0.04", "0.08"] * 3),
    ("V1 0.5 0.5 0.1 V2 0 1 0.25", "v(v-sweep)", ["0.5"] * 5),
]


def _rawfile(path, axis, plot="DC transfer characteristic", variable="v(v-sweep)"):
    header = [
        f"Plotname: {plot}",
        "Flags: real",
        "No. Variables: 2",
        f"No. Points: {len(axis)}",
        "Variables:",
        f"0\t{variable}\tvoltage",
        "1\tv(out)\tvoltage",
        "Values:",
    ]
    rows = [f"{i}\t{value}\n\t0" for i, value in enumerate(axis)]
    path.write_text("\n".join(header + rows) + "\n")


@pytest.mark.parametrize(("args", "variable", "axis"), _GRIDS)
def test_sweep_grid(tmp_path, args, variable, axis):
    path = tmp_path / "waveform.raw"
    _rawfile(path, axis, variable=variable)
    rows = f"No. of Data Rows : {len(axis)}"
    for log in ("", rows):
        assert sim_dc_waveform.complete(str(path), args, log)
    for short in (axis[:-1], axis[1:], axis[:-2] + axis[-1:], axis * 2):
        if short == axis:
            continue
        _rawfile(path, short, variable=variable)
        for log in ("", rows):
            assert not sim_dc_waveform.complete(str(path), args, log)


@pytest.mark.parametrize(
    ("keep", "complete"),
    [(9, True), (8, False), (7, False), (6, False), (3, False), (0, False)],
)
def test_nested_sweep_needs_every_inner_pass(tmp_path, keep, complete):
    path = tmp_path / "waveform.raw"
    args = "V1 0 100m 40m V2 0 1 0.5"
    _rawfile(path, (["0", "0.04", "0.08"] * 3)[:keep])
    assert sim_dc_waveform.complete(str(path), args, "") is complete


def test_outer_grid_is_counted_even_with_one_point_passes(tmp_path):
    path = tmp_path / "waveform.raw"
    _rawfile(path, ["0.5"] * 11)
    assert sim_dc_waveform.complete(str(path), "V1 0.5 0.5 0.1 V2 0 1 0.1", "")
    assert not sim_dc_waveform.complete(str(path), "V1 0.5 0.5 0.1 V2 0 1.1 0.1", "")


def test_rounding_is_tolerated_but_not_a_neighbor(tmp_path):
    path = tmp_path / "waveform.raw"
    args = "V1 0 1 0.1"
    for axis in (_TENTHS, _TENTHS[:4] + ["4.000000000001000e-01"] + _TENTHS[5:]):
        _rawfile(path, axis)
        assert sim_dc_waveform.complete(str(path), args, "")
    for value in ("4.5e-01", "3e-01", "nan", "inf", "-0.4"):
        _rawfile(path, _TENTHS[:4] + [value] + _TENTHS[5:])
        assert not sim_dc_waveform.complete(str(path), args, "")


@pytest.mark.parametrize(
    "args",
    [
        "",
        "op",
        "V1 0 1",
        "V1 0 1 0.5 V2 0 1",
        "V1 0 1 0.5 V2 0 1 0.5 V3 0 1 0.5",
        "V1 x 1 0.5",
        "V1 0 'r*2' 0.5",
        "V1 0 {1+1} 0.5",
        "V1 0 1 0",
        "V1 0 1 -0.5",
        "V1 1 0 0.5",
        "V1 0 1e999 0.5",
        "V1 0 1 nan",
        "X1 0 1 0.5",
        "V1 0 1 0.5 V2 0 1 0",
        "V1 0 1 0.5 X2 0 1 0.5",
        "V1 0 1 0.5 V2 0 1 x",
    ],
)
def test_unknown_extent(tmp_path, args):
    path = tmp_path / "waveform.raw"
    _rawfile(path, _TENTHS)
    assert not sim_dc_waveform.complete(str(path), args, "")


def test_requires_readable_dc_plot_and_intact_axis(tmp_path):
    path = tmp_path / "waveform.raw"
    args = "V1 0 1 0.1"
    assert not sim_dc_waveform.complete(str(path), args, "")
    path.write_bytes(b"invalid")
    assert not sim_dc_waveform.complete(str(path), args, "")
    for axis, plot, variable in (
        (_TENTHS, "constants", "yes"),
        (_TENTHS, "AC Analysis", "frequency"),
        (_TENTHS, "Transient Analysis", "time"),
        (_TENTHS, "DC transfer characteristic", "i(i-sweep)"),
        (_TENTHS, "DC transfer characteristic", "res-sweep"),
        (_TENTHS, "DC transfer characteristic", "temp-sweep"),
        (_TENTHS, "DC transfer characteristic", "v(out)"),
        ([], "DC transfer characteristic", "v(v-sweep)"),
    ):
        _rawfile(path, axis, plot, variable)
        assert not sim_dc_waveform.complete(str(path), args, "")
    _rawfile(path, _TENTHS)
    intact = path.read_text()
    for text in (
        intact.replace("No. Points: 11", "No. Points: 12"),
        intact[: -len("\t0\n")],
        intact.replace("Flags: real", "Flags: complex").replace(
            "4\t4.000000000000000e-01", "4\t4.000000000000000e-01,1"
        ),
    ):
        path.write_text(text)
        assert not sim_dc_waveform.complete(str(path), args, "")


def test_log_rows_must_agree_with_the_axis_when_reported(tmp_path):
    path = tmp_path / "waveform.raw"
    args = "V1 0 1 0.1"
    _rawfile(path, _TENTHS)
    for log in (
        None,
        "",
        "No. of Data Rows : 11\nNo. of Data Rows : 11",
        "ngspice-47 done",
    ):
        assert sim_dc_waveform.complete(str(path), args, log)
    for log in (
        "No. of Data Rows : 10",
        "No. of Data Rows : 11\nNo. of Data Rows : 10",
    ):
        assert not sim_dc_waveform.complete(str(path), args, log)


def test_downgrade_message_names_the_completed_analysis():
    def message(kind):
        (diagnostic,) = [
            {"code": "singular_matrix", "severity": "error", "message": "m"}
        ]
        sim._downgrade_stepping_diagnostics([diagnostic], False, kind)
        return diagnostic["message"]

    assert message("dc").endswith("the captured waveform completed the DC sweep)")
    assert message("ac").endswith("the captured waveform completed the AC sweep)")
    assert message("tran").endswith(
        "the captured waveform reached the transient stop time)"
    )


def test_only_a_stepping_dc_corner_on_ngspice_reads_the_dc_grid(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(
        sim.sim_dc_waveform,
        "complete",
        lambda raw, args, log: seen.append((args, log)) or True,
    )
    raw = tmp_path / "waveform.raw"
    raw.write_text("")
    analysis = {"kind": "dc", "args": "V1 0 1 0.5"}

    def complete(kind="dc", engine="ngspice", diagnostics=None, path=raw, spec=()):
        return sim._capture_only_waveform_complete(
            list(spec),
            str(path) if path else None,
            [{"code": "singular_matrix"}] if diagnostics is None else diagnostics,
            {**analysis, "kind": kind},
            engine,
            "rows",
        )

    assert complete()
    assert complete(kind="DC")
    assert seen == [("V1 0 1 0.5", "rows")] * 2
    assert not complete(engine="xyce")
    assert not complete(diagnostics=[])
    assert not complete(path=None)
    assert not complete(path=tmp_path / "missing.raw")
    assert not complete(spec=[{"name": "m"}])
    for kind in ("ac", "tran", "op"):
        assert not complete(kind=kind)
    assert len(seen) == 2


def _run(tmp_path, args, body=CAPACITIVE, options=None):
    (tmp_path / "body.spice").write_text(body)
    path = tmp_path / "request.json"
    path.write_text(
        json.dumps(
            {
                "netlist": "body.spice",
                "analysis": {"kind": "dc", "args": args},
                "options": {
                    "waveforms": True,
                    "capture_only": True,
                    "keep_artifacts": True,
                    "ngspice_init": [],
                    **(options or {}),
                },
            }
        )
    )
    return sim.run_sim(str(path), backend="local")


@real_ngspice
@pytest.mark.parametrize(
    ("args", "samples", "options", "status"),
    [
        ("Vdrive 0 1 0.1", 11, {}, "pass"),
        ("Vdrive 0 1 0.3", 4, {}, "pass"),
        ("Vdrive 1 0 -0.25", 5, {}, "pass"),
        ("Vdrive 1 0 -0.1", 11, {}, "pass"),
        ("Vdrive 0.5 0.5 0.1", 1, {}, "pass"),
        ("temp -40 125 10", 17, {}, "pass"),
        ("R1 1k 10k 3k", 4, {}, "pass"),
        ("Idrive 0 1m 0.1m", 11, {}, "pass"),
        ("Vdrive 0 1 0.5 Vbias 0 100m 40m", 9, {}, "pass"),
        (
            "Vdrive 0 1 0.1",
            11,
            {"fail_on_diagnostic": ["singular_matrix"]},
            "inconclusive",
        ),
    ],
)
def test_real_capture_only_corner(tmp_path, args, samples, options, status):
    first = args.split()[0]
    body = (
        NESTED
        if "Vbias" in args
        else {"R1": RESISTOR, "Idrive": CURRENT}.get(first, CAPACITIVE)
    )
    report = _run(tmp_path, args, body, options)
    (corner,) = report["corners"]
    assert corner["status"] == report["status"] == status
    waveform = json.loads(Path(corner["artifacts"]["waveform"]).read_text())
    assert len(waveform["points"]) == samples
    diagnostics = {d["code"]: d for d in corner["diagnostics"]}
    assert STEPPING <= set(diagnostics)
    assert diagnostics["singular_matrix"]["severity"] == "warning"
    assert diagnostics["nonconvergence"]["severity"] == "warning"
    for code in STEPPING:
        assert diagnostics[code]["message"].endswith(
            "the captured waveform completed the DC sweep)"
        )
    assert diagnostics["transient_op_recovery"]["severity"] == "info"
    if status == "pass":
        assert set(diagnostics) == STEPPING | {"transient_op_recovery"}


@real_ngspice
@pytest.mark.parametrize("fault", ["abort", "missing", "truncated"])
def test_incomplete_artifacts_stay_fatal(tmp_path, monkeypatch, fault):
    original_run = sim.subprocess.run

    def inject_fault(cmd, *args, **kwargs):
        result = original_run(cmd, *args, **kwargs)
        if "-o" in cmd and "-b" in cmd:
            log = Path(cmd[cmd.index("-o") + 1])
            raw = log.parent / "waveform.raw"
            if fault == "abort":
                with log.open("a") as handle:
                    handle.write("dc simulation(s) aborted\n")
            elif fault == "missing":
                raw.unlink()
            else:
                head, tail = raw.read_text().split("Values:\n")
                head = re.sub(r"No\. Points: \d+", "No. Points: 10", head)
                tail = re.split(r"^ *10\t", tail, flags=re.MULTILINE)[0]
                raw.write_text(head + "Values:\n" + tail)
        return result

    monkeypatch.setattr(sim.subprocess, "run", inject_fault)
    report = _run(tmp_path, "Vdrive 0 1 0.1")
    (corner,) = report["corners"]
    assert report["status"] == corner["status"] == "error"
    diagnostics = {d["code"]: d for d in corner["diagnostics"]}
    assert diagnostics["singular_matrix"]["severity"] == "error"
    assert diagnostics["nonconvergence"]["severity"] == "error"


@real_ngspice
def test_engine_abort_is_not_rescued_by_the_axis(tmp_path):
    report = _run(tmp_path, "Vdrive 0 1 0.5 V9 0 1 0.5", NESTED)
    (corner,) = report["corners"]
    assert report["status"] == corner["status"] == "error"
    assert {d["code"] for d in corner["diagnostics"]} >= {"analysis_aborted"}
