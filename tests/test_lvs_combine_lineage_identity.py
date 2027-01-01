"""Which devices a fold's lineage names, and how (issue #9208 review fixes).

Three ways ``details.constituents`` could name the wrong devices: an anonymous
device renumbered by a class re-creation before the lineage was captured; two
SPICE instance names collapsing to one spelling; and fold history already on a
device at capture time hiding a real fold (or turning it into a singleton).
A fourth left them out: distinct nets of one name read as one net (#12413).
Kept apart from ``tests/test_lvs_combine_lineage.py`` by the per-file size
ratchet.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import klayout.db as kdb
import pytest

from klayout_tools.lvs import run_lvs
from klayout_tools.lvs_combine import _combine_devices_safely
from klayout_tools.lvs_combine_evidence import _spelling, combine_evidence
from klayout_tools.lvs_combine_lineage import FoldLineage, SideLineage
from klayout_tools.lvs_combine_origin import ORIGIN_PROPERTY, origin_of
from klayout_tools.lvs_mos_options import split_layout_mos_flavours
from klayout_tools.pdk_models import MOS_FLAVOUR_PROPERTY

_PARTIAL_MATCH_ERROR = (
    "Internal error: Terminal still connected after removing device in "
    "device combination: name=, circuit=TOP, terminal=E in "
    "Netlist.combine_devices"
)


class _Builder:
    """A one-circuit netlist of MOS4 devices on the nets ``d g s b``, plus a
    second drain net ``d2`` to keep a separate parallel group apart."""

    def __init__(self, *class_names: str) -> None:
        self.netlist = kdb.Netlist()
        self.circuit = kdb.Circuit()
        self.circuit.name = "TOP"
        self.netlist.add(self.circuit)
        self.classes = {}
        for name in class_names:
            device_class = kdb.DeviceClassMOS4Transistor()
            device_class.name = name
            self.netlist.add(device_class)
            self.classes[name] = device_class
        self.nets = {n: self.circuit.create_net(n) for n in ("d", "d2", "g", "s", "b")}

    def add(self, class_name: str, name: str = "", drain: str = "d") -> Any:
        device = self.circuit.create_device(self.classes[class_name], name)
        for terminal, net in (("S", "s"), ("G", "g"), ("D", drain), ("B", "b")):
            device.connect_terminal(terminal, self.nets[net])
        device.set_parameter("W", 1.0)
        device.set_parameter("L", 0.15)
        return device


def _device(netlist: kdb.Netlist, name: str) -> Any:
    return next(
        d
        for d in netlist.circuit_by_name("TOP").each_device()
        if d.expanded_name() == name
    )


def _cards(netlist: kdb.Netlist, path: Path, class_name: str) -> list[str]:
    """The instance names of ``class_name``'s cards in the netlist as written."""
    netlist.write(str(path), kdb.NetlistSpiceWriter())
    cards = (ln.split() for ln in path.read_text().splitlines() if ln[:1] == "M")
    return sorted(parts[0] for parts in cards if parts[5] == class_name)


@pytest.mark.parametrize("retry", [False, True], ids=["in_place", "retry_copy"])
def test_anonymous_devices_keep_the_names_the_retained_netlist_gives_them(
    tmp_path, monkeypatch, retry
):
    """Class renewal re-creates the devices of all but one class on the same
    nets, and a nameless device is named after its id: ``$2``/``$3`` become
    ``$4``/``$5``. The members must stay the cards of the netlist as it was
    before the combine, on the in-place attempt and on a retry's ``dup()``."""
    built = _Builder("A", "Z")
    for class_name in ("A", "Z", "Z"):
        built.add(class_name)
    cards = _cards(built.netlist, tmp_path / "pre.cir", "Z")
    assert len(cards) == 2

    if retry:
        real = kdb.Netlist.combine_devices
        calls: list[Any] = []

        def _fail_once(self: kdb.Netlist) -> None:
            calls.append(self)
            if len(calls) == 1:
                raise RuntimeError(_PARTIAL_MATCH_ERROR)
            real(self)

        monkeypatch.setattr(kdb.Netlist, "combine_devices", _fail_once)
    lineage = FoldLineage()
    assert _combine_devices_safely(built.netlist, "layout", 3, lineage=lineage) is None

    (survivor,) = (
        d
        for d in built.netlist.circuit_by_name("TOP").each_device()
        if d.device_class().name == "Z"
    )
    evidence = combine_evidence(lineage, survivor, None)
    assert evidence is not None
    members = [m["device"].lstrip("\\") for m in evidence["constituents"]["layout"]]
    assert ["M" + member for member in members] == cards


def test_a_flavour_split_keeps_the_names_the_retained_netlist_gives_them():
    built = _Builder("NFET")
    for _ in range(3):
        built.add("NFET").set_property(MOS_FLAVOUR_PROPERTY, "nvt")
    before = [d.expanded_name() for d in built.circuit.each_device()]

    split_layout_mos_flavours(built.netlist, True)

    after = list(built.circuit.each_device())
    assert [origin_of(d) for d in after] == before
    assert all(d.property(ORIGIN_PROPERTY) for d in after)


def test_distinct_spice_names_stay_distinct_constituents(tmp_path):
    """``Mfoo.bar`` and ``Mfoo_bar`` are two cards; the net-name rewrite the
    display ids use would spell both ``FOO_BAR``."""
    layout = tmp_path / "layout.spice"
    layout.write_text(
        ".subckt top d g s b\n"
        "Mfoo.bar d g s b nfet W=5u L=0.15u\n"
        "Mfoo_bar d g s b nfet W=5u L=0.15u\n"
        ".ends top\n"
    )
    reference = tmp_path / "ref.spice"
    reference.write_text(
        ".subckt top d g s b\nMMIRROR d g s b nfet W=5u L=0.15u\n.ends top\n"
    )
    request = {
        "layout": {"netlist": str(layout), "top": "top"},
        "reference": {"netlist": str(reference), "top": "top"},
        "options": {"combine_devices": True},
    }
    report = run_lvs(json.dumps(request))

    (finding,) = [m for m in report["mismatches"] if m["category"] == "device.property"]
    constituents = finding["details"]["constituents"]
    assert [m["device"] for m in constituents["layout"]] == ["FOO.BAR", "FOO_BAR"]
    assert [m["device"] for m in constituents["reference"]] == ["MIRROR"]


@pytest.mark.parametrize(
    ("name", "spelled"),
    [
        ("6", "6"),
        ("$6", "\\$6"),
        ("\\$6", "\\\\$6"),
        ("FOO.BAR", "FOO.BAR"),
        ("A,B", "A,B"),
    ],
)
def test_a_device_spelling_is_reversible(name, spelled):
    assert _spelling(name) == spelled
    assert (spelled[1:] if spelled[:1] == "\\" else spelled) == name


def _two_sided(history_on: str | None) -> tuple[Any, Any, Any]:
    """Parallel ``B1``/``B2`` on both sides; ``history_on`` also holds a pair
    ``A1``/``A2`` already folded natively before the capture."""
    sides = []
    for side in ("layout", "reference"):
        built = _Builder("NFET")
        if side == history_on:
            built.add("NFET", "A1", drain="d2")
            built.add("NFET", "A2", drain="d2")
            built.netlist.combine_devices()
            assert len(list(_device(built.netlist, "A1").each_combined_abstract())) == 1
        built.add("NFET", "B1")
        built.add("NFET", "B2")
        sides.append(built.netlist)
    return sides[0], sides[1], FoldLineage()


def test_fold_history_already_on_a_device_does_not_hide_a_fold():
    """The reference side's ``A1`` carries one absorbed device into the
    capture, so a count that ignored it read the replay as wrong and the side
    as an unfolded singleton while KLayout had folded ``B2`` into ``B1`` on
    both sides."""
    layout, reference, lineage = _two_sided("reference")
    for side, netlist in (("layout", layout), ("reference", reference)):
        assert _combine_devices_safely(netlist, side, 1, lineage=lineage) is None
        assert len(list(_device(netlist, "B1").each_combined_abstract())) == 1

    evidence = combine_evidence(
        lineage, _device(layout, "B1"), _device(reference, "B1")
    )
    assert evidence is not None
    constituents = evidence["constituents"]
    names = {side: [m["device"] for m in constituents[side]] for side in constituents}
    assert names == {"layout": ["B1", "B2"], "reference": ["B1", "B2"]}


def test_a_side_that_was_not_verified_is_left_out_not_made_a_singleton():
    layout, reference, lineage = _two_sided(None)
    for side, netlist in (("layout", layout), ("reference", reference)):
        lineage.before(netlist, None)
        netlist.combine_devices()
        if side == "reference":  # a survivor the replay did not predict
            survivor = _device(netlist, "B1")
            survivor.connect_terminal(
                "S", netlist.circuit_by_name("TOP").create_net("x")
            )
        lineage.after(side, netlist)

    evidence = combine_evidence(
        lineage, _device(layout, "B1"), _device(reference, "B1")
    )

    assert evidence is not None
    assert list(evidence["constituents"]) == ["layout"]
    assert [m["device"] for m in evidence["constituents"]["layout"]] == ["B1", "B2"]
    assert set(evidence["combined_parameters"]) == {"layout", "reference"}
    assert combine_evidence(lineage, None, _device(reference, "B1")) is None


def _resistors(*legs: tuple[int, int], names: str, pins: tuple[int, ...]) -> Any:
    """``TOP`` with one net per letter of ``names`` (a ``-`` is anonymous) and
    resistors ``R0``, ``R1``... between the net positions in ``legs``. Every
    ``cluster_id`` stays 0, as ``Netlist.flatten()`` leaves it."""
    netlist = kdb.Netlist()
    device_class = kdb.DeviceClassResistor()
    device_class.name = "RES"
    netlist.add(device_class)
    circuit = kdb.Circuit()
    circuit.name = "TOP"
    netlist.add(circuit)
    nets = [circuit.create_net(name.strip("-")) for name in names]
    for index in pins:
        circuit.connect_pin(circuit.create_pin(f"p{index}"), nets[index])
    for index, (first, second) in enumerate(legs):
        device = circuit.create_device(device_class, f"R{index}")
        device.connect_terminal("A", nets[first])
        device.connect_terminal("B", nets[second])
        device.set_parameter("R", 1.0)
    return netlist


def _layout_lineage(netlist: Any) -> SideLineage:
    lineage = FoldLineage()
    assert _combine_devices_safely(netlist, "layout", 1, lineage=lineage) is None
    return lineage.sides["layout"]


def _groups(folds: dict) -> list[list[str]]:
    return sorted(sorted(key[2] for key in members) for members in folds.values())


@pytest.mark.parametrize("names", ["ABAB", "----"], ids=["labelled", "anonymous"])
def test_folds_between_same_named_nets_stay_apart(names):
    """Two parallel pairs on four nets that share two names (or none): KLayout
    folds each pair on its own, and so does the replay."""
    netlist = _resistors((0, 1), (0, 1), (2, 3), (3, 2), names=names, pins=(0, 1, 2, 3))
    side = _layout_lineage(netlist)
    assert side.verified == {"TOP"}
    assert _groups(side.folds) == [["R0", "R1"], ["R2", "R3"]]
    assert side.parallel_resistors.keys() == side.folds.keys()
    for units in side.parallel_resistors.values():
        assert [unit.r_ohm for unit in units] == [1.0, 1.0]
    assert side.series_resistors == {}


def test_a_chain_through_same_named_nets_is_not_a_parallel_group():
    """``A-B-A-B`` in series: by name all three sit on the survivor's nets.
    It is one series chain of three (issue #12456)."""
    side = _layout_lineage(
        _resistors((0, 1), (1, 2), (2, 3), names="ABAB", pins=(0, 3))
    )
    assert _groups(side.folds) == [["R0", "R1", "R2"]]
    assert side.parallel_resistors == {}
    assert side.series_resistors == dict.fromkeys(side.folds, 3)


@pytest.mark.parametrize("names", ["AMBAMB", "------"], ids=["labelled", "anonymous"])
def test_chains_between_same_named_nets_are_counted_apart(names):
    """Two chains whose ends and middles share their names (or have none):
    each survivor stands for its own two resistors (issue #12456)."""
    netlist = _resistors((0, 1), (1, 2), (3, 4), (4, 5), names=names, pins=(0, 2, 3, 5))
    side = _layout_lineage(netlist)
    assert _groups(side.folds) == [["R0", "R1"], ["R2", "R3"]]
    assert side.series_resistors == dict.fromkeys(side.folds, 2)
    assert side.parallel_resistors == {}


def test_a_parallel_group_between_two_nets_of_one_name_is_parallel():
    side = _layout_lineage(_resistors((0, 1), (1, 0), names="AA", pins=(0, 1)))
    assert _groups(side.folds) == [["R0", "R1"]]
    assert side.parallel_resistors.keys() == side.folds.keys()


def test_a_parallel_group_inside_a_series_fold_is_not_pure():
    """``R0``/``R1`` fold in parallel, then in series with ``R2``, whichever
    of them survives."""
    for legs in (((0, 1), (0, 1), (1, 2)), ((1, 2), (0, 1), (0, 1))):
        side = _layout_lineage(_resistors(*legs, names="AMB", pins=(0, 2)))
        assert _groups(side.folds) == [["R0", "R1", "R2"]]
        assert side.parallel_resistors == {}
        assert side.series_resistors == {}


def test_a_chain_folded_in_parallel_with_a_resistor_is_not_a_series_chain():
    """``R0``-``R1`` fold in series and the result folds with ``R2`` across
    the same two ends: no N describes the survivor (issue #12456)."""
    side = _layout_lineage(_resistors((0, 1), (1, 2), (0, 2), names="AMB", pins=(0, 2)))
    assert _groups(side.folds) == [["R0", "R1", "R2"]]
    assert side.series_resistors == {}
    assert side.parallel_resistors == {}
