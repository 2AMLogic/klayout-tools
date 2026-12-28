"""The ``options.combine_devices`` retry budget: its default and what an
exhausted ``device.combine_incomplete`` warning tells the caller
(issues #1185, #1412, #8977).

Kept apart from ``tests/test_lvs.py`` by the per-file size ratchet
(``scripts/check_file_size_baseline.py``), which does not let that file
grow; the option's request-parsing tests stay there.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools import lvs, lvs_combine

_PARTIAL_MATCH_ERROR = (
    "Internal error: Terminal still connected after removing device in "
    "device combination: name=, circuit=<top>, terminal=E in "
    "Netlist.combine_devices"
)

_INVERTER_SPICE = """
.subckt inv A Y VPWR VGND
M1 Y A VGND VGND nfet W=0.65U L=0.15U
M2 Y A VPWR VPWR pfet W=1.0U L=0.15U
.ends
"""

_PATHS = ["whole-netlist", "per-circuit"]


def _remedy(budget: int) -> str:
    """The closing sentence an exhausted budget adds to the description."""
    return (
        "Raise options.combine_devices_max_attempts "
        f"(was {budget}) and re-run to give the combine more attempts "
        "(see docs/cli/lvs.md, 'device.combine_incomplete')."
    )


def _circuit_named(name: str):
    """A one-circuit netlist whose circuit carries ``name``."""
    import klayout.db as kdb

    netlist = kdb.Netlist()
    circuit = kdb.Circuit()
    circuit.name = name
    netlist.add(circuit)
    return netlist


def _exhaust(path: str, monkeypatch, budget: int) -> tuple[str, int]:
    """``(description, combine_devices() calls)`` for the warning ``path``
    emits when every one of its ``budget`` attempts raises KLayout's
    partial-match error."""
    import klayout.db as kdb

    calls = 0

    def _raise(self):
        nonlocal calls
        calls += 1
        raise RuntimeError(_PARTIAL_MATCH_ERROR)

    if path == "whole-netlist":
        monkeypatch.setattr(kdb.Netlist, "combine_devices", _raise)
        warning = lvs._combine_devices_safely(
            kdb.Netlist(), "layout", max_attempts=budget
        )
        assert warning is not None
        assert warning["category"] == lvs.CATEGORY_DEVICE_COMBINE_INCOMPLETE
        return warning["description"], calls

    monkeypatch.setattr(kdb.Circuit, "combine_devices", _raise)
    warnings, combined = lvs._combine_circuit_devices_safely(
        _circuit_named("BAD"), "layout", ["BAD"], max_attempts=budget
    )
    assert combined == []
    assert len(warnings) == 1
    assert warnings[0]["category"] == lvs.CATEGORY_DEVICE_COMBINE_INCOMPLETE
    return warnings[0]["description"], calls


def test_default_budget_is_25():
    """Issue #8977: the default is 25, the budget that combined on 6 of 6
    runs of one reported ~3,600-device block on which the former default of 5
    exhausted on 6 of 9, and an omitted option resolves to it."""
    assert lvs_combine._COMBINE_DEVICES_MAX_ATTEMPTS == 25
    assert lvs._parse_combine_devices_max_attempts({}) == 25
    assert lvs._parse_combine_devices_max_attempts({"combine_devices": True}) == 25


@pytest.mark.parametrize("path", _PATHS)
def test_exhausted_budget_spends_every_attempt_and_names_the_remedy(monkeypatch, path):
    """Issue #8977: when the budget is exhausted the warning says how many
    attempts were made and names ``options.combine_devices_max_attempts`` with
    the budget that was spent, on both combine paths. The remedy follows the
    parenthesised KLayout error text as its own sentence -- KLayout's message
    carries no trailing period, so without the separator the two run
    together."""
    description, calls = _exhaust(path, monkeypatch, budget=3)

    assert calls == 3
    assert " after 3 attempts against independent netlist copies (issue #1185): " in (
        description
    )
    assert description.endswith(f"({_PARTIAL_MATCH_ERROR}). {_remedy(3)}")


@pytest.mark.parametrize("path", _PATHS)
def test_single_attempt_warning_discloses_nothing_about_retries(monkeypatch, path):
    """``options.combine_devices_max_attempts: 1`` disables retrying, so the
    warning carries neither an attempt count nor a remedy: nothing was
    retried, and the caller set that budget explicitly."""
    description, calls = _exhaust(path, monkeypatch, budget=1)

    assert calls == 1
    assert "attempts" not in description
    assert "combine_devices_max_attempts" not in description
    assert description.endswith(f"({_PARTIAL_MATCH_ERROR})")


def test_exhausted_budget_names_the_remedy_on_a_cross_class_fold(monkeypatch):
    """Issue #3019's shape: a combine that returns normally but folded one
    device class into another is retried like the error, and an exhausted
    budget reports the same remedy for it."""
    import klayout.db as kdb

    netlist = kdb.Netlist()
    circuit = kdb.Circuit()
    circuit.name = "TOP"
    netlist.add(circuit)
    net_a = circuit.create_net("a")
    net_b = circuit.create_net("b")
    for class_name in ("cap_one", "cap_two"):
        device_class = kdb.DeviceClassCapacitor()
        device_class.name = class_name
        netlist.add(device_class)
        for _ in range(4):
            device = circuit.create_device(device_class)
            device.connect_terminal("A", net_a)
            device.connect_terminal("B", net_b)

    def _fold_second_class_into_first(self):
        for folded in self.each_circuit():
            for device in list(folded.each_device())[1:]:
                folded.remove_device(device)

    monkeypatch.setattr(kdb.Netlist, "combine_devices", _fold_second_class_into_first)

    warning = lvs._combine_devices_safely(netlist, "layout", max_attempts=2)

    assert warning is not None
    assert warning["category"] == lvs.CATEGORY_DEVICE_COMBINE_INCOMPLETE
    description = warning["description"]
    assert "different device class" in description
    assert "cap_two" in description
    assert " after 2 attempts against independent netlist copies (issue #1185): " in (
        description
    )
    assert description.endswith(f". {_remedy(2)}")


def test_default_budget_is_what_run_lvs_spends_and_reports(tmp_path, monkeypatch):
    """End to end: a request that omits the option runs at 25 attempts per
    side, echoes 25 as the resolved budget, and the ``device.combine_incomplete``
    entries in ``mismatches[]`` carry the remedy naming that option."""
    import klayout.db as kdb

    def _raise(self):
        raise RuntimeError(_PARTIAL_MATCH_ERROR)

    monkeypatch.setattr(kdb.Netlist, "combine_devices", _raise)
    netlist = tmp_path / "inv.spice"
    netlist.write_text(_INVERTER_SPICE)
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "layout": {"netlist": str(netlist), "top": "inv"},
                "reference": {"netlist": str(netlist), "top": "inv"},
                "options": {"combine_devices": True},
            }
        )
    )

    report = lvs.run_lvs(str(request))

    assert report["options"]["combine_devices_max_attempts"] == 25
    warnings = [
        m
        for m in report["mismatches"]
        if m["category"] == lvs.CATEGORY_DEVICE_COMBINE_INCOMPLETE
    ]
    assert [m["side"] for m in warnings] == ["layout", "reference"]
    for warning in warnings:
        assert (
            " after 25 attempts against independent netlist copies"
            in (warning["description"])
        )
        assert warning["description"].endswith(_remedy(25))


@pytest.mark.parametrize("path", _PATHS)
def test_clean_combine_makes_one_call_whatever_the_budget(tmp_path, monkeypatch, path):
    """The budget is spent only when an attempt raises: a combine that
    succeeds on its first attempt makes exactly one ``combine_devices()``
    call at the default budget of 25, so the larger default costs a clean run
    nothing."""
    import klayout.db as kdb

    source = tmp_path / "inv.spice"
    source.write_text(_INVERTER_SPICE)
    netlist = kdb.Netlist()
    netlist.read(str(source), kdb.NetlistSpiceReader())
    circuit_name = next(iter(netlist.each_circuit())).name
    receivers = []

    if path == "whole-netlist":
        real = kdb.Netlist.combine_devices

        def _record(self):
            receivers.append(self)
            return real(self)

        monkeypatch.setattr(kdb.Netlist, "combine_devices", _record)
        assert lvs._combine_devices_safely(netlist, "layout") is None
    else:
        real = kdb.Circuit.combine_devices

        def _record_circuit(self):
            receivers.append(self)
            return real(self)

        monkeypatch.setattr(kdb.Circuit, "combine_devices", _record_circuit)
        warnings, combined = lvs._combine_circuit_devices_safely(
            netlist, "layout", [circuit_name]
        )
        assert warnings == []
        assert combined == [circuit_name]

    assert len(receivers) == 1
