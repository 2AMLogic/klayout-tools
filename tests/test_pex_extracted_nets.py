"""PEX compares a DUT-internal net under its extracted name (`extracted_nets`)."""

import json
import shutil
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools import pex, pex_runset
from klayout_tools.pex import PexError, run_pex
from klayout_tools.pex_dry_run import run_pex_dry_run
from test_pex import _make_sky130_poly_resistor_layout, _write_gds, _write_testbench

MID_CARD = ".meas tran vmid FIND v(xres.mid) AT=1u"
OUT_CARD = ".meas tran vout FIND v(RB) AT=1u"


def _inputs(tmp_path, measurements, layout=None, **fields):
    dut = tmp_path / "dut.spice"
    dut.write_text(".SUBCKT RES RA RB\nR1 RA vref 144.6\nR2 vref RB 144.6\n.ENDS RES\n")
    bench = _write_testbench(tmp_path / "bench.spice", dut)
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "netlist": str(bench),
                "analysis": {"kind": "tran", "args": "1n 1u"},
                "measurements": measurements,
                **fields,
            }
        )
    )
    if layout is None:
        layout = _make_sky130_poly_resistor_layout()
    return _write_gds(layout, tmp_path / "res.gds"), request


INTERNAL_CARD = ".meas tran internal FIND v(xres.vref) AT=1u"
INTERNAL_EXPR = "v(xres.vref)"


def _probes(field="spice", **fields):
    return [
        {"name": "vout", "spice": OUT_CARD},
        {
            "name": "internal",
            field: INTERNAL_CARD if field == "spice" else INTERNAL_EXPR,
            **fields,
        },
    ]


def _measurement_names(request):
    names = [m["name"] for m in request.get("measurements", []) if isinstance(m, dict)]
    for step in request.get("analysis_steps") or []:
        names += [f"{step['name']}.{m['name']}" for m in step["measurements"]]
    return names


def _fake_legs(monkeypatch, value=0.5):
    """Every leg answers ``value`` for each measurement it was asked for; the
    requests the legs received are returned, keyed by file name."""
    seen = {}

    def run_leg(path, **kwargs):
        request = json.loads(Path(path).read_text())
        seen[Path(path).name] = request
        measurements = [
            {"name": name, "value": value, "status": "pass"}
            for name in _measurement_names(request)
        ]
        return {
            "corners": [{"corner_id": "tt", "measurements": measurements}],
            "corner_count": 1,
            "measurements": measurements,
        }

    monkeypatch.setattr(pex, "run_sim", run_leg)
    return seen


@pytest.mark.parametrize(
    ("field", "schematic", "extracted"),
    [
        ("spice", INTERNAL_CARD, ".meas tran internal FIND v(xres.RB) AT=1u"),
        ("expr", INTERNAL_EXPR, "v(xres.RB)"),
    ],
)
def test_mapped_text_reaches_the_extracted_legs_only(
    tmp_path, monkeypatch, field, schematic, extracted
):
    layout, request = _inputs(tmp_path, _probes(field, extracted_nets={"vref": "RB"}))
    saved = request.read_bytes()
    seen = _fake_legs(monkeypatch)
    report = run_pex(layout, [str(request)], "sky130", device_only_leg=True)
    assert request.read_bytes() == saved
    (internal,) = [
        m for m in seen["request.json"]["measurements"] if m["name"] == "internal"
    ]
    assert internal[field] == schematic
    for name in (
        "00-request.extracted-request.json",
        "00-request.device-only-request.json",
    ):
        (leg,) = [m for m in seen[name]["measurements"] if m["name"] == "internal"]
        assert leg[field] == extracted
    (row,) = [r for r in report["delta"] if r["measurement"] == "internal"]
    assert row["status"] == "pass" and row["extracted_value"] == 0.5
    assert row["device_only_value"] == 0.5 and row["delta_pct"] == 0.0
    assert row["extracted_nets"] == {
        "nets": {"vref": "RB"},
        "schematic": schematic,
        "extracted": extracted,
    }
    assert "extracted_nets" not in report["delta"][0]


def test_missing_mapped_net_is_an_error_row_naming_the_net(tmp_path, monkeypatch):
    layout, request = _inputs(
        tmp_path,
        [
            {"name": "vout", "spice": OUT_CARD},
            {
                "name": "internal",
                "spice": ".meas tran internal FIND v(xres.vref) - v(xres.vref2) AT=1u",
                "extracted_nets": {"vref": "NOWHERE", "vref2": "RB"},
            },
        ],
    )
    seen = _fake_legs(monkeypatch)
    report = run_pex(layout, [str(request)], "sky130", device_only_leg=True)
    extracted = seen["00-request.extracted-request.json"]["measurements"]
    assert [m["name"] for m in extracted] == ["vout"]
    assert [
        m["name"] for m in seen["00-request.device-only-request.json"]["measurements"]
    ] == ["vout"]
    rows = {r["measurement"]: r for r in report["delta"]}
    assert rows["vout"]["status"] == "pass" and report["status"] == "error"
    row = rows["internal"]
    assert row["status"] == "error" and row["extracted_value"] is None
    assert row["schematic_value"] == 0.5 and row["schematic_status"] == "pass"
    assert row["extracted_status"] == "error" and row["device_only_status"] == "error"
    assert row["error"] == {
        "side": "extracted",
        "stage": "execute",
        "code": "extracted_net_missing",
        "message": (
            "extracted_nets maps 'vref' to 'NOWHERE', which is not a net of the "
            "extracted netlist"
        ),
    }
    assert row["extracted_nets"]["extracted"].endswith("v(xres.RB) AT=1u")
    assert report["testbenches"][0]["measurement_names"] == ["vout", "internal"]
    assert report["errored"] == 1 and report["coverage"]["checked"]


def test_a_run_without_maps_carries_no_extracted_nets_field(tmp_path, monkeypatch):
    layout, request = _inputs(tmp_path, _probes())
    _fake_legs(monkeypatch)
    report = run_pex(layout, [str(request)], "sky130")
    assert report["status"] == "pass" and "extracted_nets" not in json.dumps(report)


def test_a_skipped_extracted_leg_still_discloses_the_map(tmp_path, monkeypatch):
    taps = _make_sky130_poly_resistor_layout(extra_tap_labels=("VSUB", "VNW"))
    layout, request = _inputs(
        tmp_path, _probes(extracted_nets={"vref": "RB"}), layout=taps
    )
    _fake_legs(monkeypatch)
    report = run_pex(layout, [str(request)], "sky130")
    assert report["pin_count_mismatch"] is not None
    (row,) = [r for r in report["delta"] if r["measurement"] == "internal"]
    assert row["status"] == "error" and row["error"]["code"] == "pin_count_mismatch"
    assert row["extracted_nets"]["extracted"] == (
        ".meas tran internal FIND v(xres.RB) AT=1u"
    )


@pytest.mark.parametrize("dry_run", [False, True])
@pytest.mark.parametrize(
    "fields",
    [
        {"extracted_nets": {"vref": "$3"}},
        {"extracted_nets": "vref=RB"},
        {"extracted_nets": {"nope": "RB"}},
        {"extracted_nets": {"vref": "RB"}, "sides": "schematic"},
    ],
)
def test_bad_maps_are_refused_before_extraction(tmp_path, monkeypatch, dry_run, fields):
    layout, request = _inputs(tmp_path, _probes(**fields))
    monkeypatch.setattr(
        pex_runset,
        "run_extract_leg",
        lambda *a, **kw: pytest.fail("extraction started"),
    )
    run = run_pex_dry_run if dry_run else run_pex
    with pytest.raises(PexError, match="internal.*extracted_nets"):
        run(layout, [str(request)], "sky130")


@pytest.mark.parametrize("dry_run", [False, True])
def test_an_unreadable_testbench_is_reported_as_such_not_as_a_map_error(
    tmp_path, dry_run
):
    layout, request = _inputs(tmp_path, _probes(extracted_nets={"vref": "RB"}))
    content = json.loads(request.read_text())
    content["netlist"] = "missing.spice"
    request.write_text(json.dumps(content))
    run = run_pex_dry_run if dry_run else run_pex
    with pytest.raises(PexError, match=r"netlist not found: .*missing\.spice"):
        run(layout, [str(request)], "sky130")


@pytest.mark.parametrize("dry_run", [False, True])
def test_a_map_on_an_intermediate_is_refused_before_extraction(
    tmp_path, monkeypatch, dry_run
):
    layout, request = _inputs(
        tmp_path,
        [],
        analysis_steps=[
            {
                "name": "pulse",
                "analysis": {"kind": "tran", "args": "1n 1u"},
                "measurements": [
                    {
                        "name": "raw",
                        "expr": "v(xres.vref)",
                        "intermediate": True,
                        "extracted_nets": {"vref": "RB"},
                    }
                ],
            }
        ],
    )
    monkeypatch.setattr(
        pex_runset,
        "run_extract_leg",
        lambda *a, **kw: pytest.fail("extraction started"),
    )
    run = run_pex_dry_run if dry_run else run_pex
    with pytest.raises(PexError, match=r"pulse\.raw.*intermediate.*no row to error"):
        run(layout, [str(request)], "sky130")


def _divider_layout():
    """`RES` as two series sky130 poly resistors between `RA` and `RB`. Only
    pin labels of two placed child cells name the middle net, so with
    `--pins RA RB` it stays internal and extracts as `INB|OUTA` -- the
    shape issue #9560 reports, where the schematic calls the net `mid`."""
    poly, marker, contact, metal, pin = (66, 20), (66, 13), (66, 44), (67, 20), (67, 5)
    layout = kdb.Layout()
    top = layout.create_cell("RES")

    def draw(layer, box):
        top.shapes(layout.layer(*layer)).insert(box)

    for x0 in (0, 14000):
        draw(poly, kdb.Box(x0, 0, x0 + 12000, 1000))
        draw(marker, kdb.Box(x0 + 3000, 0, x0 + 9000, 1000))
    for x in (1500, 10500, 15500, 24500):
        draw(contact, kdb.Box(x - 100, 400, x + 100, 600))
        draw(metal, kdb.Box(x - 400, 200, x + 400, 800))
    draw(metal, kdb.Box(10100, 300, 15900, 700))
    for text, x in (("RA", 1500), ("RB", 24500)):
        top.shapes(layout.layer(*pin)).insert(kdb.Text(text, kdb.Trans(x, 500)))
    for cell_name, text, x in (("OUTCELL", "OUTA", 10500), ("INCELL", "INB", 15500)):
        cell = layout.create_cell(cell_name)
        cell.shapes(layout.layer(*pin)).insert(kdb.Text(text, kdb.Trans(0, 0)))
        top.insert(kdb.CellInstArray(cell.cell_index(), kdb.Trans(x, 500)))
    return layout


def test_a_step_scoped_map_keeps_its_reported_name(tmp_path, monkeypatch):
    layout, request = _inputs(
        tmp_path,
        [],
        analysis_steps=[
            {
                "name": "pulse",
                "analysis": {"kind": "tran", "args": "1n 1u"},
                "measurements": [
                    {
                        "name": "internal",
                        "spice": INTERNAL_CARD,
                        "extracted_nets": {"vref": "RB"},
                    }
                ],
            }
        ],
    )
    seen = _fake_legs(monkeypatch)
    report = run_pex(layout, [str(request)], "sky130")
    leg = seen["00-request.extracted-request.json"]["analysis_steps"][0]["measurements"]
    assert leg[0]["spice"] == ".meas tran internal FIND v(xres.RB) AT=1u"
    (row,) = report["delta"]
    assert (row["measurement"], row["status"]) == ("pulse.internal", "pass")
    assert row["extracted_nets"]["nets"] == {"vref": "RB"}
    assert report["testbenches"][0]["measurement_names"] == ["pulse.internal"]


@pytest.mark.skipif(shutil.which("ngspice") is None, reason="needs ngspice")
def test_internal_net_compares_under_its_extracted_name(tmp_path):
    gds = _write_gds(_divider_layout(), tmp_path / "res.gds")
    dut = tmp_path / "dut.spice"
    dut.write_text(".SUBCKT RES RA RB\nR1 RA mid 289.2\nR2 mid RB 289.2\n.ENDS RES\n")
    bench = _write_testbench(tmp_path / "bench.spice", dut)
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "netlist": str(bench),
                "analysis": {"kind": "tran", "args": "1n 1u"},
                "measurements": [
                    {"name": "vout", "spice": OUT_CARD},
                    {
                        "name": "vmid",
                        "spice": MID_CARD,
                        "extracted_nets": {"mid": "INB|OUTA"},
                    },
                ],
            }
        )
    )
    saved = request.read_bytes()
    report = run_pex(
        gds,
        [str(request)],
        "sky130",
        declared_pins=frozenset({"RA", "RB"}),
        device_only_leg=True,
    )
    assert request.read_bytes() == saved
    rows = {(r["measurement"], r["corner_id"]): r for r in report["delta"]}
    assert report["status"] == "pass" and len(rows) == 2 * report["corner_count"]
    load = 1000.0
    for corner in {corner for _, corner in rows}:
        out, mid = rows["vout", corner], rows["vmid", corner]
        assert mid["status"] == "pass" and mid["delta_pct"] is not None
        assert out["extracted_value"] < out["schematic_value"]
        assert mid["device_only_status"] == "pass"
        assert mid["device_only_value"] == pytest.approx(
            mid["schematic_value"], rel=1e-3
        )
        schematic_r = load * (1.8 / out["schematic_value"] - 1) / 2
        assert schematic_r == pytest.approx(289.2, rel=1e-3)
        assert mid["schematic_value"] == pytest.approx(
            out["schematic_value"] * (1 + schematic_r / load), rel=1e-3
        )
        extracted_r = load * (1.8 / out["extracted_value"] - 1) / 2
        assert mid["extracted_value"] == pytest.approx(
            out["extracted_value"] * (1 + extracted_r / load), rel=1e-3
        )
        assert mid["extracted_nets"] == {
            "nets": {"mid": "INB|OUTA"},
            "schematic": MID_CARD,
            "extracted": ".meas tran vmid FIND v(xres.INB|OUTA) AT=1u",
        }
