"""The order of ``run_lvs``'s two neutral-name retries (issue #10604).

Repeated pin labels (``PAD``, ``PAD$1``) are neutralised first, with anonymous
``$n`` names left in place: equal numbers are usually right, and on a large
array the comparer is far slower without them. Anonymous nets are renamed only
when that retry did not match.
"""

from __future__ import annotations

import time

import klayout.db as kdb
import pytest

import test_lvs_anonymous_net_retry as anonymous
import test_lvs_repeated_label as repeated
from klayout_tools import lvs
from klayout_tools.lvs_base import LvsError
from klayout_tools.lvs_pin_anchors import _retry_with_neutral_family_names

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _mixed_report(tmp_path, layout_numbers, reference_numbers, *, fault=False, **opts):
    """Two units whose repeated labels are paired differently on each side,
    plus two transistors with anonymous nets."""

    def text(spice: str, numbers) -> str:
        return spice.replace(".ends", anonymous._units(numbers) + ".ends")

    reference = text(repeated._REPEATED_LABEL_REFERENCE_SPICE, reference_numbers)
    if fault:
        reference = reference.replace("W=1U", "W=2U", 1)
    return repeated._repeated_label_report(
        tmp_path,
        text(repeated._REPEATED_LABEL_LAYOUT_SPICE, layout_numbers),
        reference,
        anchor_top_level_pins=False,
        **opts,
    )


def _families(report: dict) -> list[list[str]]:
    return [
        entry["details"]["repeated_label_pin_families"]
        for entry in anonymous._entries(report, "topology.top_level_pins_anchored")
    ]


@pytest.mark.parametrize("timeout_s", [None, 77.0])
def test_anonymous_nets_are_not_renamed_when_the_repeated_label_retry_matches(
    tmp_path, monkeypatch, timeout_s
):
    """The numbers agree, so only the labels are in the way. This retry gets
    no time limit the request did not ask for."""
    compares = anonymous._count_compares(monkeypatch)
    numbers = anonymous._REFERENCE_NUMBERS

    report = _mixed_report(tmp_path, numbers, numbers, compare_timeout_s=timeout_s)

    assert report["status"] == "match"
    assert report["error_count"] == 0
    assert compares == [timeout_s, timeout_s]
    assert _families(report) == [["DOUT", "PAD"]]
    assert not anonymous._entries(report, anonymous._DISCLOSURE)
    assert not anonymous._entries(report, anonymous._INCONCLUSIVE)


def test_anonymous_nets_are_renamed_when_the_repeated_label_retry_mismatches(
    tmp_path, monkeypatch
):
    compares = anonymous._count_compares(monkeypatch)

    report = _mixed_report(
        tmp_path, anonymous._LAYOUT_NUMBERS, anonymous._REFERENCE_NUMBERS
    )

    assert report["status"] == "match"
    assert compares[:2] == [None, None]
    (limit,) = compares[2:]
    assert limit >= 30
    assert _families(report) == [["DOUT", "PAD"]]
    assert len(anonymous._entries(report, anonymous._DISCLOSURE)) == 1


@pytest.mark.parametrize("fault", [False, True])
def test_repeated_label_retry_without_a_verdict(tmp_path, monkeypatch, fault):
    """The anonymous-net retry still runs. If it matches, that is the verdict;
    if not, the report says that one retry was never finished."""
    real = lvs._guarded_compare
    calls: list[None] = []

    def fails_second(*args, **kwargs):
        calls.append(None)
        if len(calls) == 2:
            raise LvsError("internal comparer error")
        return real(*args, **kwargs)

    monkeypatch.setattr(lvs, "_guarded_compare", fails_second)

    report = _mixed_report(
        tmp_path,
        anonymous._LAYOUT_NUMBERS,
        anonymous._REFERENCE_NUMBERS,
        fault=fault,
    )

    assert len(calls) == 3
    entries = anonymous._entries(report, anonymous._INCONCLUSIVE)
    if fault:
        assert report["status"] == "mismatch"
        (entry,) = entries
        assert "internal comparer error" in entry["description"]
    else:
        assert report["status"] == "match"
        assert entries == []


def test_temporary_names_are_unique_and_the_original_ones_come_back(monkeypatch):
    """Netlists built through the API, as an in-process extraction builds
    them: names keep their case, though the comparer ignores it, and a pin's
    name can differ from its net's, so one net can be renamed both as a
    ``PAD`` pin and as a ``$n`` net."""
    names = ["$1", "$2", "__rlf_l0", "__rlf_r1"]

    def netlist() -> kdb.Netlist:
        built = kdb.Netlist()
        circuit = kdb.Circuit()
        circuit.name = "TOP"
        built.add(circuit)
        for pin_name, net_name in zip(("PAD", "PAD$1", "A", "B"), names, strict=True):
            pin = circuit.create_pin(pin_name)
            circuit.connect_pin(pin, circuit.create_net(net_name))
        return built

    def net_names(side: kdb.Netlist) -> list[str]:
        return [net.name for net in side.circuit_by_name("TOP").each_net()]

    layout, reference = netlist(), netlist()
    compared: list[list[str]] = []

    def mismatch(comparer, layout_netlist, reference_netlist, *_):
        compared.append(net_names(layout_netlist) + net_names(reference_netlist))
        return False, None

    monkeypatch.setattr(lvs, "_guarded_compare", mismatch)
    first_pass = (False, *[None] * 8)
    result = _retry_with_neutral_family_names(
        {},
        layout.circuit_by_name("TOP"),
        reference.circuit_by_name("TOP"),
        layout,
        reference,
        first_pass=first_pass,
        first_pass_timeout=None,
        anchor_top_level_pins=False,
        derive_net_anchors=False,
        compare_timeout_s=None,
        compare_started=time.monotonic(),
        compare_context={},
    )

    assert result == first_pass
    assert len(compared) == 2
    for during in compared:
        temporary = [name for name in during if name.startswith("__RLF_")]
        assert len(temporary) == 4
        assert not {"$1", "$2"} & set(during)
        # The user's two names are on both sides, everything else is unique.
        assert len({name.upper() for name in during}) == 4 + 2
    assert net_names(layout) == net_names(reference) == names
