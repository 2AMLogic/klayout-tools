"""Stream, extraction and maximal-deck regressions for IHP MOS arrays (#12127)."""

import json
import shutil
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import make_install
from klayout_tools.cli import main
from klayout_tools.drc import run_drc
from klayout_tools.extract import run_extract
from klayout_tools.gen import generate
from klayout_tools.pdk import PdkNotFoundError, find_pdk


@pytest.fixture(params=["sg13g2", "sg13cmos5l"])
def family(request):
    return request.param


@pytest.fixture(params=["nfet", "pfet"])
def flavor(request):
    return request.param


@pytest.fixture(params=[False, True], ids=["lv", "hv"])
def hv(request):
    return request.param


@pytest.fixture(params=[False, True], ids=["default", "contacted"])
def single(request):
    return request.param


def _generate(tmp_path, root, family, flavor, hv, single):
    params = {"flavor": flavor}
    if hv:
        params["voltage_flavor"] = "hv"
    if single:
        params.update(w_um=4, l_um=1, rows=1, cols=1, dummy=0, gate_contact=True)
    path = tmp_path / "mos.gds"
    report = generate(
        {
            "generator": "mos_array",
            "pdk": {"variant": f"ihp-{family}", "root": str(root)},
            "params": params,
            "options": {"output": str(path)},
        }
    )
    return path, report


def _check_ports(layout, report, matched, has_tap, gate_contact):
    ports = {p["name"]: p for p in report["ports"]}
    expected = {f"U{i}_{pin}" for i in range(matched) for pin in "SDG"}
    assert set(ports) == expected | ({"WELL_TAP"} if has_tap else set())
    top = layout.top_cell()
    for name, port in ports.items():
        x, y = (round(port[k] / layout.dbu) for k in ("x_um", "y_um"))
        probe = kdb.Region(kdb.Box(x, y, x + 1, y + 1))
        bare_gate = name.endswith("_G") and not gate_contact
        layer = 5 if bare_gate else 8  # GatPoly or Metal1
        assert (port["layer"]["layer"], port["layer"]["datatype"]) == (layer, 0)
        assert (
            probe - kdb.Region(top.begin_shapes_rec(layout.layer(layer, 0)))
        ).is_empty()
        if not bare_gate:
            cuts = kdb.Region(top.begin_shapes_rec(layout.layer(6, 0)))
            assert (probe - cuts).is_empty(), name


def _check_extraction(path, family, flavor, matched, width, length, has_tap):
    report = run_extract(str(path), family)
    assert report["device_counts"] == {flavor: matched}
    signal_nets = []
    bodies = set()
    for device in report["devices"]:
        assert device["params"]["w_um"] == pytest.approx(width)
        assert device["params"]["l_um"] == pytest.approx(length)
        signal_nets.extend(device["nets"][pin] for pin in ("g", "s", "d"))
        bodies.add(device["nets"]["b"])
    assert len(set(signal_nets)) == 3 * matched
    assert len(bodies) == 1 and bodies.isdisjoint(signal_nets)
    if has_tap:
        assert bodies == {"WELL_TAP"}


def test_streamed_geometry_and_connectivity(tmp_path, family, flavor, hv, single):
    make_install(tmp_path, f"ihp-{family}", assets=())
    path, report = _generate(tmp_path, tmp_path, family, flavor, hv, single)
    layout = kdb.Layout()
    layout.read(str(path))

    def region(layer):
        return kdb.Region(
            layout.top_cell().begin_shapes_rec(layout.layer(layer, 0))
        ).merged()

    active, poly, cuts, oxide = (region(layer) for layer in (1, 5, 6, 44))
    gates = active & poly
    matched, drawn = (1, 1) if single else (4, 8)  # default draws four dummies
    has_tap = family == "sg13cmos5l" and flavor == "pfet"
    width, length = (4.0, 1.0) if single else (0.42, 0.28)
    assert layout.dbu == pytest.approx(0.001)
    assert report["device_count"] == matched
    assert gates.count() == drawn
    assert (gates.sized(230, 0, 2) - active).is_empty()  # Act.c
    assert (gates.sized(0, 180, 2) - poly).is_empty()  # Gat.c, full gate width
    assert cuts.count() == drawn * (3 if single else 2) + int(has_tap)
    assert all(
        p.is_box() and p.bbox().width() == p.bbox().height() == 160 for p in cuts
    )
    if hv:
        assert (active.interacting(poly).sized(270) - oxide).is_empty()  # TGO.a
        assert (oxide.sized(270) & (active - oxide)).is_empty()  # TGO.b
    else:
        assert oxide.is_empty()
    _check_ports(layout, report, matched, has_tap, single)
    _check_extraction(path, family, flavor, matched, width, length, has_tap)
    assert run_drc(str(path), family)["status"] == "clean"
    assert any("LU.a" in w for w in report["warnings"]) == (
        family == "sg13g2" and flavor == "pfet"
    )


def test_targeted_rules_on_maximal_deck(tmp_path, family, flavor, hv, single, capsys):
    if shutil.which("klayout") is None:
        pytest.skip("KLayout binary absent")
    fetched = Path(__file__).resolve().parents[1] / "pdks" / "ihp-open-pdk"
    for root in (str(fetched), None):
        try:
            info = find_pdk(variant=f"ihp-{family}", root=root)
        except PdkNotFoundError:
            continue
        if info["assets"]["klayout"]:
            deck = (
                Path(info["assets"]["klayout"])
                / f"tech/drc/rule_decks/{family}_maximal.drc"
            )
            if deck.is_file():
                break
    else:
        pytest.skip(f"{family} maximal deck absent")

    path, report = _generate(tmp_path, info["root"], family, flavor, hv, single)
    main(
        [
            "drc",
            str(path),
            "--engine",
            "klayout",
            "--deck-file",
            str(deck),
            "--deck-var",
            "threads=1",
            "--deck-var",
            "run_mode=flat",
            "--deck-var",
            "latchUpRules=true",
            "--format",
            "json",
        ]
    )
    drc = json.loads(capsys.readouterr().out)
    checked = {
        "Act.c",
        "Gat.c",
        "CntB.a",
        "CntB.a1",
        "CntB.f",
        "Cnt.f",
        "TGO.a",
        "TGO.b",
    }
    assert checked | {"LU.a"} <= set(drc["coverage"]["rule_categories"])
    assert checked.isdisjoint(drc["rule_counts"]), drc["rule_counts"]
    if drc["rule_counts"].get("LU.a"):
        assert any("LU.a" in w for w in report["warnings"])


def test_latchup_warning_in_default_text_and_json(tmp_path, capsys):
    make_install(tmp_path, "ihp-sg13g2", assets=())
    args = [
        "gen",
        "mos_array",
        "--pdk",
        "ihp-sg13g2",
        "--pdk-root",
        str(tmp_path),
        "--params",
        '{"flavor":"pfet"}',
        "-o",
        str(tmp_path / "pfet.gds"),
    ]
    assert main(args) == 0
    output = capsys.readouterr().out
    assert main([*args, "--format", "json"]) == 0
    (warning,) = [
        w for w in json.loads(capsys.readouterr().out)["warnings"] if "LU.a" in w
    ]
    assert warning in output
    assert "within 20 µm of a contacted nSD/NWell tie" in warning
