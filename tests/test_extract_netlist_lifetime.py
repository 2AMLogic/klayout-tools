"""The extracted netlist outlives its extractor without a whole-netlist copy
(issue #10084).

``Netlist.dup()`` on KLayout 0.30.14 grows faster than the design: on the
102,400-instance abstract-cell block it was 66.8 s of an 84.6 s run, called
twice -- at the end of ``_extract_netlist`` to detach the netlist from the
``LayoutToNetlist`` that owns it, and again in ``_record_writer_spellings`` to
probe the SPICE writer's node spellings on a copy. The netlist now keeps its
extractor alive instead of being copied, and the spelling probe writes the
netlist itself, adding and removing its placeholder devices around the write.
"""

from __future__ import annotations

import gc
import io
from unittest.mock import patch

import klayout.db as kdb
import pytest

import klayout_tools.extract_netlist_spellings as spellings
from klayout_tools.extract import _extract_netlist, get_extraction_deck, run_extract
from klayout_tools.extract_net_locations import netlist_outliving_extractor
from klayout_tools.extract_netlist_spellings import _record_writer_spellings
from klayout_tools.extract_progress import StageTimer, active_timer
from test_extract import _make_inverter_layout, _write_gds

#: What ``_record_writer_spellings`` writes for :func:`_netlist`: a repeated
#: name suffixed ``$1``, an ``nc_`` net under its own spelling and an escaped
#: one -- pinned so the in-place probe spells exactly what the copy did.
_SPELLINGS = {
    "EMPTY": [(0, "z", "z"), (0, "z", "z$1"), (0, "nc_q", "nc_q")],
    "TOP": [
        (0, "a", "a"),
        (0, "a", "a$1"),
        (0, "nc_x", "nc_x"),
        (0, "a-b", "a\\x2db"),
    ],
}


def _netlist() -> kdb.Netlist:
    """A circuit with a device and awkward net names, and one without a
    device -- the two shapes the spelling probe treats differently."""
    netlist = kdb.Netlist()
    resistor = kdb.DeviceClassResistor()
    resistor.name = "R"
    netlist.add(resistor)
    top = kdb.Circuit()
    top.name = "TOP"
    netlist.add(top)
    for name in ("a", "a", "nc_x", "a-b"):
        top.create_net(name)
    top.create_device(resistor, "R1")
    empty = kdb.Circuit()
    empty.name = "EMPTY"
    netlist.add(empty)
    for name in ("z", "z", "nc_q"):
        empty.create_net(name)
    return netlist


def _shape(netlist: kdb.Netlist) -> tuple:
    """Everything the spelling probe must leave as it found it."""
    return (
        sorted(device_class.name for device_class in netlist.each_device_class()),
        sorted(
            (
                circuit.name,
                sorted(net.name for net in circuit.each_net()),
                sorted(device.name for device in circuit.each_device()),
            )
            for circuit in netlist.each_circuit()
        ),
    )


def _refuse(netlist: kdb.Netlist) -> kdb.Netlist:
    raise AssertionError("a whole-netlist dup() on the extraction path")


def test_extract_never_copies_the_whole_netlist(tmp_path):
    path = _write_gds(_make_inverter_layout(), tmp_path / "inv.gds")
    with patch.object(kdb.Netlist, "dup", _refuse):
        report = run_extract(path, "sky130", parasitics=True)
    assert report["netlist_sha256"]


def test_netlist_stays_valid_once_its_extractor_is_gone():
    layout = _make_inverter_layout()
    netlist = _extract_netlist(
        layout, layout.top_cell(), get_extraction_deck("sky130"), None
    )[0]
    gc.collect()
    circuits = [circuit.name for circuit in netlist.each_circuit()]
    assert circuits == ["TOP"]
    assert any(
        True for circuit in netlist.each_circuit() for _ in circuit.each_device()
    )


def test_netlist_outliving_extractor_keeps_the_netlist_valid():
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("top")
    top.shapes(layout.layer(1, 0)).insert(kdb.Box(0, 0, 100, 100))
    l2n = kdb.LayoutToNetlist("top", layout.dbu)
    l2n.connect(kdb.Region(top.begin_shapes_rec(layout.layer(1, 0))))
    l2n.extract_netlist()

    netlist = netlist_outliving_extractor(l2n)
    del l2n
    gc.collect()
    assert [circuit.name for circuit in netlist.each_circuit()] == ["top"]


def test_writer_spellings_are_probed_without_copying_the_netlist():
    with patch.object(kdb.Netlist, "dup", _refuse):
        spellings = _record_writer_spellings(_netlist())
    assert spellings == _SPELLINGS


def test_writer_spellings_leave_the_netlist_as_they_found_it():
    netlist = _netlist()
    before = _shape(netlist)
    assert _record_writer_spellings(netlist) == _SPELLINGS
    assert _shape(netlist) == before
    assert not any(
        device.name == "KLT_PROBE"
        for circuit in netlist.each_circuit()
        for device in circuit.each_device()
    )


def test_writer_spellings_remove_their_probe_when_the_write_fails():
    netlist = _netlist()
    before = _shape(netlist)
    with (
        patch.object(
            spellings,
            "_write_nc_safe_netlist",
            side_effect=RuntimeError("write failed"),
        ),
        pytest.raises(RuntimeError, match="write failed"),
    ):
        _record_writer_spellings(netlist)
    assert _shape(netlist) == before


def test_spelling_probe_is_its_own_timing_stage(tmp_path):
    path = _write_gds(_make_inverter_layout(), tmp_path / "inv.gds")
    stages = run_extract(path, "sky130")["timing"]["stages"]
    assert "netlist_spellings" in stages
    # `Netlist.write` holds the interpreter lock, so `--progress` says so.
    lines = io.StringIO()
    with active_timer(StageTimer(progress=True, stream=lines)):
        _record_writer_spellings(_netlist())
    assert (
        "klt extract: netlist_spellings started (0s total) -- no further output "
        "until it returns"
    ) in lines.getvalue().splitlines()
    assert any(
        line.startswith("klt extract: netlist_spellings finished in ")
        for line in lines.getvalue().splitlines()
    )
