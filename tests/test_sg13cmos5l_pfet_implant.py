"""SG13CMOS5L ``mos_array`` PMOS source/drain implant (issue #12103)."""

import klayout.db as kdb
import pytest

from klayout_tools.drc import run_drc
from klayout_tools.extract import run_extract
from klayout_tools.gen import generate

_VARIANT = "ihp-sg13cmos5l"


def _generate(tmp_path, params):
    root = tmp_path / "pdk"
    (root / _VARIANT / "libs.tech").mkdir(parents=True)
    path = tmp_path / "mos.gds"
    report = generate(
        {
            "generator": "mos_array",
            "pdk": {"variant": _VARIANT, "root": str(root)},
            "params": {"w_um": 4.0, "l_um": 1.0, "gate_contact": True, **params},
            "options": {"output": str(path)},
        }
    )
    layout = kdb.Layout()
    layout.read(str(path))

    def region(layer):
        index = layout.layer(layer, 0)
        return kdb.Region(layout.top_cell().begin_shapes_rec(index)).merged()

    return report, path, layout, region


@pytest.mark.parametrize("voltage_flavor", ["", "hv"])
@pytest.mark.parametrize(
    "params",
    [
        {"rows": 1, "cols": 1, "dummy": 0},
        {"rows": 2, "cols": 3, "dummy": 1},
        {"rows": 2, "cols": 2, "dummy": 1, "dummy_rows": 1},
        # Unit pSD boxes that would sit closer than pSD.b without merging.
        {"rows": 2, "cols": 2, "interior_channel_um": 0.3},
        {"rows": 2, "cols": 2, "interior_channel_um": 0.55},
        {"rows": 1, "cols": 3, "topology": "array", "share_sd": True, "mirror": True},
        {"rows": 1, "cols": 2, "fingers": 3, "l_um": 0.4},
    ],
)
def test_pfet_active_has_psd_and_well(tmp_path, params, voltage_flavor):
    report, path, layout, region = _generate(
        tmp_path,
        {"flavor": "pfet", "voltage_flavor": voltage_flavor, **params},
    )
    hints = report["drc_hints"]
    assert hints["sd_implant_present"] is True
    assert not any("no implant mask was drawn" in note for note in hints["notes"])

    def dbu(um):
        return round(um / layout.dbu)

    active, gatpoly, nwell, psd, nsd = (region(n) for n in (1, 5, 31, 14, 7))
    device = active.overlapping(gatpoly)
    tap = active - device
    assert not device.is_empty()
    assert tap.count() == 1

    # Coverage of every unit and dummy: pSD.c on the active, pSD.i/pSD.i1 on
    # the gate, and no sub-pSD.b gap or notch.
    hv = voltage_flavor == "hv"
    assert (device.sized(dbu(0.18)) - psd).is_empty()
    assert ((device & gatpoly).sized(dbu(0.40 if hv else 0.30)) - psd).is_empty()
    assert psd.space_check(dbu(0.31)).is_empty()
    assert (device.sized(dbu(0.62 if hv else 0.31)) - nwell).is_empty()

    # The well tie stays n+: under nSD, and pSD.d1 clear of pSD.
    assert (tap - nsd).is_empty()
    assert (tap.sized(dbu(0.03)) & psd).is_empty()

    # The reported port still lands on the (possibly moved) tap pad.
    port = next(p for p in report["ports"] if p["name"] == "WELL_TAP")
    centre = kdb.Point(dbu(port["x_um"]), dbu(port["y_um"]))
    assert not (tap & kdb.Region(kdb.Box(centre, centre).enlarged(1, 1))).is_empty()

    drc = run_drc(str(path), "sg13cmos5l")
    assert drc["status"] == "clean", drc["violations"]
    assert "implant_warnings" not in drc["coverage"]

    extraction = run_extract(str(path), "sg13cmos5l")
    assert extraction["device_counts"].get("pfet", 0) > 0
    assert extraction["device_counts"].get("nfet", 0) == 0
    assert extraction["unbiased_pmos_body_nets"] == []


@pytest.mark.parametrize("voltage_flavor", ["", "hv"])
def test_nfet_draws_no_psd_or_well(tmp_path, voltage_flavor):
    report, _, _, region = _generate(
        tmp_path, {"flavor": "nfet", "voltage_flavor": voltage_flavor}
    )
    assert report["drc_hints"]["sd_implant_present"] is False
    assert region(14).is_empty()
    assert region(31).is_empty()
