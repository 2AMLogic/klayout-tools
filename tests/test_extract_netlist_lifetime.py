"""Extract and LVS borrow the native netlist for one operation (#10084).
Standalone callers get an independently owned netlist. The spelling probe
writes either netlist in place and removes its temporary devices afterward.
"""

from __future__ import annotations

import gc
import io
import weakref
from unittest.mock import patch

import klayout.db as kdb
import pytest

import klayout_tools.extract_netlist_spellings as spellings
from klayout_tools.extract import extract_netlist_from_layout, run_extract
from klayout_tools.extract_netlist_spellings import _record_writer_spellings
from klayout_tools.extract_progress import StageTimer, active_timer
from test_asap7_finfet import _draw_device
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


@pytest.mark.parametrize(
    ("deck", "layout"), [("sky130", _make_inverter_layout), ("asap7", _draw_device)]
)
def test_extract_releases_the_netlist_and_extractor_without_copying(
    tmp_path, deck, layout
):
    path = _write_gds(layout(), tmp_path / "device.gds")
    refs = []
    get_netlist = kdb.LayoutToNetlist.netlist

    def observe(l2n):
        netlist = get_netlist(l2n)
        refs.append((weakref.ref(l2n), weakref.ref(netlist)))
        return netlist

    with (
        patch.object(kdb.LayoutToNetlist, "netlist", observe),
        patch.object(kdb.Netlist, "dup", _refuse),
    ):
        report = run_extract(path, deck, parasitics=True)
    assert report["netlist_sha256"]
    gc.collect()
    assert refs
    assert all(owner() is None and netlist() is None for owner, netlist in refs)


@pytest.mark.parametrize(
    ("deck", "layout"), [("sky130", _make_inverter_layout), ("asap7", _draw_device)]
)
def test_standalone_netlist_outlives_extraction(tmp_path, deck, layout):
    path = _write_gds(layout(), tmp_path / "device.gds")
    timer = StageTimer()
    with active_timer(timer):
        netlist = extract_netlist_from_layout(path, deck)[0]
    assert "netlist_copy" in timer.report()["stages"]
    gc.collect()
    assert netlist.top_circuit().name == "TOP"
    assert any(True for _ in netlist.top_circuit().each_device())
    netlist_ref = weakref.ref(netlist)
    del netlist
    gc.collect()
    assert netlist_ref() is None


def test_borrowed_netlist_lives_for_the_callers_scope(tmp_path):
    path = _write_gds(_make_inverter_layout(), tmp_path / "inv.gds")

    def use_netlist():
        extractors = []
        with patch.object(kdb.Netlist, "dup", _refuse):
            netlist = extract_netlist_from_layout(
                path, "sky130", extractor_out=extractors
            )[0]
        (owner,) = extractors
        gc.collect()
        assert netlist is owner.netlist()
        assert netlist.top_circuit().name == "TOP"
        return weakref.ref(owner), weakref.ref(netlist)

    owner_ref, netlist_ref = use_netlist()
    gc.collect()
    assert owner_ref() is None
    assert netlist_ref() is None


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
