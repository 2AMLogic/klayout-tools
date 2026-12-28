"""A cross-class device fold that the ``#3019`` net-signature check cannot
see: KLayout's ``combine_devices()`` folding a device of one class into a
survivor of another through a *series* connection on a retry copy (issue
#9223).

Kept apart from ``tests/test_lvs.py`` by the per-file size ratchet
(``scripts/check_file_size_baseline.py``), which does not let that file grow;
the ``#3019`` parallel-fold tests it complements stay there.
"""

from __future__ import annotations

from klayout_tools import lvs, lvs_combine, lvs_combine_cross_class
from klayout_tools.lvs import run_lvs
from test_lvs import (
    _COMBINE_DEVICES_PARTIAL_MATCH_ERROR,
    _read_netlist,
    _write,
    _write_request,
)

# The issue's reproducer: `CAP` and `IND` share no net pair, so neither the
# #3019 class renewal nor its signature check has a grip on the circuit.
# KLayout's `combine_devices()` on a `Netlist.dup()` copy folded `C3` and then
# the inductor `L4` into `C2` (a series chain through N1 and N2), leaving one
# capacitor on N0-N4 and only the two `N6`/`N7` inductors -- address-dependent,
# so the tests below force that outcome instead of waiting for it.
_SERIES_FOLD_SPICE = """\
.subckt top
L1 n6 n7 2n
C2 n1 n2 1p
C3 n0 n1 2p
L4 n2 n4 2n
L5 n6 n7 2n
.ends top
"""

# The same circuit after a legitimate combine: `L1 || L5`, `C2` in series with
# `C3`, `L4` untouched.
_SERIES_FOLD_COMBINED_SPICE = """\
.subckt top
L1 n6 n7 4n
C2 n0 n2 0.6666666666667p
L4 n2 n4 2n
.ends top
"""

_CAPACITOR_CHAIN_SPICE = """\
.subckt top
C2 n1 n2 1p
C3 n0 n1 2p
C4 n2 n3 3p
C5 n3 n5 4p
.ends top
"""

_CIRCUIT = "TOP"
_CROSS_CLASS_EXPLANATION = "folded devices of one class into a different device class"


def _device_terminals(device):
    """``device``'s nets by expanded name, sorted -- the identity a surviving
    device keeps across KLayout's address-dependent choice of survivor."""
    return sorted(
        device.net_for_terminal(terminal.name).expanded_name()
        for terminal in device.device_class().terminal_definitions()
    )


def _circuit_topology(netlist):
    """``[(device class name, terminal nets)]`` for every device of the one
    circuit, sorted."""
    return sorted(
        (device.device_class().name, _device_terminals(device))
        for device in netlist.circuit_by_name(_CIRCUIT).each_device()
    )


def _fold_capacitor_through(netlist, *absorbed_names):
    """The reported `CAP`/`IND` fold, forced deterministically on ``netlist``:
    capacitor `2` absorbs each named device in series (its terminal on the
    shared net moves to the absorbed device's other net, one combined-abstract
    entry is recorded, the absorbed device is removed). Names absent from the
    circuit are skipped, so the same fold applies to the combined reference."""
    import klayout.db as kdb

    circuit = netlist.circuit_by_name(_CIRCUIT)
    survivor = circuit.device_by_name("2")
    for name in absorbed_names:
        absorbed = circuit.device_by_name(name)
        if absorbed is None:
            continue
        absorbed_nets = set(_device_terminals(absorbed))
        for terminal in survivor.device_class().terminal_definitions():
            net = survivor.net_for_terminal(terminal.name)
            if net is not None and net.expanded_name() in absorbed_nets:
                other = (absorbed_nets - {net.expanded_name()}).pop()
                survivor.connect_terminal(terminal.name, circuit.net_by_name(other))
        survivor.add_combined_abstract(kdb.DeviceAbstractRef())
        circuit.remove_device(absorbed)


def _device_class_names(netlist):
    return sorted(
        device.device_class().name
        for device in netlist.circuit_by_name(_CIRCUIT).each_device()
    )


def _read(tmp_path, name, text):
    return _read_netlist(_write(tmp_path / name, text))


def test_cross_class_membership_fold_catches_a_vanishing_signature_fold(tmp_path):
    """Issue #9223: the #3019 signature check reports nothing for the reported
    fold -- the inductor's `(TOP, {N2, N4})` signature disappears outright
    while another `IND` survives elsewhere -- but the devices-per-class totals
    show one count moving from `IND` to `CAP`."""
    netlist = _read(tmp_path, "layout.spice", _SERIES_FOLD_SPICE)
    signatures = lvs_combine._device_class_net_signatures(netlist)
    membership = lvs_combine_cross_class._device_class_membership(netlist)
    assert membership == {("TOP", "IND"): 3, ("TOP", "CAP"): 2}

    _fold_capacitor_through(netlist, "3", "4")

    assert (
        lvs_combine_cross_class._cross_class_folds(
            signatures, lvs_combine._device_class_net_signatures(netlist)
        )
        == []
    )
    assert lvs_combine_cross_class._cross_class_membership_fold(
        membership, lvs_combine_cross_class._device_class_membership(netlist)
    ) == (
        "devices were folded into a different device class in circuit 'TOP' "
        "(devices per class before -> after: CAP 2 -> 3, IND 3 -> 2; "
        "1 circuit(s) affected)"
    )


def test_cross_class_membership_fold_ignores_a_same_class_series_fold(tmp_path):
    """A genuine series chain keeps its class total: KLayout's own fold leaves
    the survivor with one combined-abstract entry per absorbed device, so
    nothing moved and no fold is reported."""
    netlist = _read(tmp_path, "layout.spice", _CAPACITOR_CHAIN_SPICE)
    membership = lvs_combine_cross_class._device_class_membership(netlist)
    assert membership == {("TOP", "CAP"): 4}

    netlist.combine_devices()

    assert _circuit_topology(netlist) == [("CAP", ["N0", "N5"])]
    assert (
        lvs_combine_cross_class._cross_class_membership_fold(
            membership, lvs_combine_cross_class._device_class_membership(netlist)
        )
        is None
    )


def test_combine_devices_safely_retries_a_cross_class_series_fold(
    tmp_path, monkeypatch
):
    """Issue #9223: attempt 0 raises the partial-match error and the first
    retry copy carries the reported `CAP`/`IND` fold. That copy is discarded
    even though no signature stayed occupied, and the next, clean retry is the
    one adopted."""
    import klayout.db as kdb

    real_combine_devices = kdb.Netlist.combine_devices
    call_count = 0

    def _raise_fold_then_combine(self):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise RuntimeError(_COMBINE_DEVICES_PARTIAL_MATCH_ERROR)
        if call_count == 2:
            return _fold_capacitor_through(self, "3", "4")
        # A clean retry whose outcome does not depend on KLayout's heap
        # ordering: only the inductors' parallel combination stays enabled,
        # so `L1 || L5` folds and no capacitor can absorb an inductor.
        for device_class in self.each_device_class():
            device_class.supports_parallel_combination = device_class.name == "IND"
            device_class.supports_serial_combination = False
        return real_combine_devices(self)

    monkeypatch.setattr(kdb.Netlist, "combine_devices", _raise_fold_then_combine)

    netlist = _read(tmp_path, "layout.spice", _SERIES_FOLD_SPICE)
    assert lvs._combine_devices_safely(netlist, "layout") is None

    assert call_count == 3
    # Four devices, each on its original nets: the original five minus `L5`,
    # folded into the other `N6`/`N7` inductor by the clean third attempt --
    # neither the mixed copy's three (a capacitor on `N0`-`N4`) nor the
    # untouched original.
    assert _circuit_topology(netlist) == [
        ("CAP", ["N0", "N1"]),
        ("CAP", ["N1", "N2"]),
        ("IND", ["N2", "N4"]),
        ("IND", ["N6", "N7"]),
    ]


def test_combine_devices_safely_reports_a_persistent_cross_class_series_fold(
    tmp_path, monkeypatch
):
    """Issue #9223: when every retry carries the mixed fold the side is
    reported as `device.combine_incomplete` naming the circuit and the class
    counts that moved, and no mixed copy is ever adopted."""
    import klayout.db as kdb

    call_count = 0

    def _raise_then_fold(self):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise RuntimeError(_COMBINE_DEVICES_PARTIAL_MATCH_ERROR)
        return _fold_capacitor_through(self, "3", "4")

    monkeypatch.setattr(kdb.Netlist, "combine_devices", _raise_then_fold)

    netlist = _read(tmp_path, "layout.spice", _SERIES_FOLD_SPICE)
    warning = lvs._combine_devices_safely(netlist, "layout", max_attempts=4)

    assert call_count == 4
    assert warning is not None
    assert warning["category"] == lvs.CATEGORY_DEVICE_COMBINE_INCOMPLETE
    assert warning["severity"] == "warning"
    assert _CROSS_CLASS_EXPLANATION in warning["description"]
    assert "circuit 'TOP'" in warning["description"]
    assert "CAP 2 -> 3" in warning["description"]
    assert "IND 3 -> 2" in warning["description"]
    # Attempt 0 raised before merging anything, so the caller's netlist is
    # still the unfolded original -- not the capacitor on N0-N4.
    assert _device_class_names(netlist) == ["CAP", "CAP", "IND", "IND", "IND"]


def test_combine_devices_safely_accepts_a_same_class_series_fold_on_a_retry_copy(
    tmp_path, monkeypatch
):
    """A clean retry that folds a same-class series chain of more than two
    devices is adopted: the survivor spans the chain's end nets, and on the
    retry copy it carried one combined-abstract entry per absorbed device
    (`Netlist.assign()` does not carry the entries over to the adopted
    netlist, so they are read on the copy itself)."""
    import klayout.db as kdb

    real_combine_devices = kdb.Netlist.combine_devices
    call_count = 0
    absorbed_on_the_copy = []

    def _fail_once(self):
        nonlocal call_count
        call_count += 1
        if call_count == 1:
            raise RuntimeError(_COMBINE_DEVICES_PARTIAL_MATCH_ERROR)
        real_combine_devices(self)
        absorbed_on_the_copy.extend(
            sum(1 for _ in device.each_combined_abstract())
            for circuit in self.each_circuit()
            for device in circuit.each_device()
        )

    monkeypatch.setattr(kdb.Netlist, "combine_devices", _fail_once)

    netlist = _read(tmp_path, "layout.spice", _CAPACITOR_CHAIN_SPICE)
    assert lvs._combine_devices_safely(netlist, "layout") is None

    assert call_count == 2
    assert absorbed_on_the_copy == [3]
    assert _circuit_topology(netlist) == [("CAP", ["N0", "N5"])]


def test_lvs_cross_class_series_fold_on_every_attempt_degrades_to_inconclusive(
    tmp_path, monkeypatch
):
    """Issue #9223 end-to-end: with the mixed fold on every attempt of both
    sides, `klt lvs` never compares a wrongly folded netlist -- both sides are
    rolled back to their pre-combine snapshots and the verdict is
    `"inconclusive"`, with the cross-class explanation on each side's
    `device.combine_incomplete` entry."""
    import klayout.db as kdb

    def _fold(self):
        return _fold_capacitor_through(self, "3", "4")

    monkeypatch.setattr(kdb.Netlist, "combine_devices", _fold)

    path = _write_request(
        tmp_path / "request.json",
        {
            "layout": {
                "netlist": _write(tmp_path / "layout.spice", _SERIES_FOLD_SPICE),
                "top": "top",
            },
            "reference": {
                "netlist": _write(tmp_path / "ref.spice", _SERIES_FOLD_COMBINED_SPICE),
                "top": "top",
            },
            "options": {"combine_devices": True},
        },
    )

    report = run_lvs(path)

    assert report["status"] == lvs.STATUS_INCONCLUSIVE
    warnings = [
        m for m in report["mismatches"] if m["category"] == "device.combine_incomplete"
    ]
    assert {m["side"] for m in warnings} == {"layout", "reference"}
    for warning in warnings:
        assert _CROSS_CLASS_EXPLANATION in warning["description"]
        assert "circuit 'TOP'" in warning["description"]
    # Both sides restored to their unfolded device counts.
    assert report["counts"]["devices"]["layout"] == 5
    assert report["counts"]["devices"]["reference"] == 3
