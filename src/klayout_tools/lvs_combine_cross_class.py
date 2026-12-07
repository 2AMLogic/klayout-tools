"""Cross-class fold detection for the ``options.combine_devices`` wrapper
(issues #3019, #9223).

KLayout tells device classes apart by an internal id that *copied* classes
carry uninitialised -- the device extractors' classes, and every
``Netlist.dup()`` clone. Two such classes can therefore compare equal, and
``Netlist.combine_devices()`` folds the devices of one class into a survivor
of the other without raising: a wrong combined netlist that would be compared
as if it were right. :func:`klayout_tools.lvs_combine._combine_devices_safely`
runs both checks here on every attempt's result and discards the attempt when
either one fires:

* :func:`_cross_class_folds` reads the classes sitting on each circuit's net
  signatures before and after (a *parallel* fold leaves the victim's nets
  occupied by the survivor);
* :func:`_cross_class_membership_fold` reads the devices accounted for by each
  class (a *series* fold can empty the victim's own nets, leaving no signature
  to compare).

Split out of ``lvs_combine.py`` (the same decomposition as
``lvs_combine_attempts.py``/``lvs_power.py``/``lvs_mismatch.py``).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import klayout.db as kdb


def _cross_class_folds(
    pre_combine: Mapping[tuple[Any, ...], set[str]],
    post_combine: Mapping[tuple[Any, ...], set[str]],
) -> list[tuple[str, tuple[str, ...], list[str]]]:
    """Every signature where a device class present before combining is gone
    afterwards while another class's device still sits on the same nets, as
    ``(circuit, nets, lost class names)``.

    A parallel fold always leaves one survivor of the *same* class on the
    group's nets, and a series fold only removes a class from a signature whose
    interior net carried nothing else -- so a class that vanishes from a
    signature that is still occupied can only have been absorbed by a device of
    a different class. KLayout's ``Netlist.combine_devices()`` does exactly
    that, intermittently, on the netlist the device extractors built in place
    (two capacitor classes in parallel, ``tl::id_of`` of the classes
    apparently colliding): the lost class's devices are summed into the other
    class's survivor. See
    :func:`klayout_tools.lvs_combine._combine_devices_safely`.

    Blind to a fold that empties the absorbed class's whole signature (issue
    #9223): an inductor absorbed through a series capacitor leaves no inductor
    on its former nets, so there is no occupied signature to vanish from.
    :func:`_cross_class_membership_fold` covers that case.
    """
    found: list[tuple[str, tuple[str, ...], list[str]]] = []
    for key, classes in pre_combine.items():
        remaining = post_combine.get(key)
        if not remaining:
            continue
        lost = sorted(classes - remaining)
        if lost:
            found.append((key[0], key[1], lost))
    return found


def _device_class_membership(netlist: kdb.Netlist) -> dict[tuple[str, str], int]:
    """How many devices each (circuit name, device class name) of ``netlist``
    accounts for: one per surviving device plus one per device it absorbed.

    KLayout records one ``Device.each_combined_abstract()`` entry per absorbed
    device and carries an absorbed device's own entries over to its survivor,
    so a same-class series or parallel fold leaves every total unchanged
    however it rewires the survivor's terminals. The entries are counted, never
    inspected: on a SPICE-loaded netlist each one is null. See
    :func:`_cross_class_membership_fold`.
    """
    membership: dict[tuple[str, str], int] = {}
    for circuit in netlist.each_circuit():
        for device in circuit.each_device():
            key = (circuit.name, device.device_class().name)
            absorbed = sum(1 for _ in device.each_combined_abstract())
            membership[key] = membership.get(key, 0) + 1 + absorbed
    return membership


def _cross_class_membership_fold(
    before: Mapping[tuple[str, str], int],
    after: Mapping[tuple[str, str], int],
) -> str | None:
    """The diagnostic for the first circuit whose devices-per-class totals
    (:func:`_device_class_membership`) differ between ``before`` and ``after``,
    or ``None`` when every circuit kept its totals.

    An absorbed device is credited to its survivor's class, so a device folded
    into a survivor of another class moves one count between the two totals --
    the fold :func:`_cross_class_folds` misses when the absorbed class's own
    net signature vanishes (issue #9223: on a retry copy KLayout folded a
    capacitor, then an inductor, into a capacitor sitting on neither of the
    inductor's nets, and the wrapper adopted the result). The totals also
    expose devices the combine dropped or duplicated without recording an
    entry. An exchange between two classes that keeps every total unchanged is
    not detected.
    """
    circuits: dict[str, set[str]] = {}
    for circuit_name, class_name in (*before, *after):
        circuits.setdefault(circuit_name, set()).add(class_name)
    moved_by_circuit: dict[str, list[str]] = {}
    for circuit_name in sorted(circuits):
        moved = []
        for class_name in sorted(circuits[circuit_name]):
            count_before = before.get((circuit_name, class_name), 0)
            count_after = after.get((circuit_name, class_name), 0)
            if count_before != count_after:
                moved.append(f"{class_name} {count_before} -> {count_after}")
        if moved:
            moved_by_circuit[circuit_name] = moved
    if not moved_by_circuit:
        return None
    circuit_name, moved = next(iter(moved_by_circuit.items()))
    return (
        "devices were folded into a different device class in circuit "
        f"{circuit_name!r} (devices per class before -> after: "
        f"{', '.join(moved)}; {len(moved_by_circuit)} circuit(s) affected)"
    )


def _cross_class_rejection(
    pre_combine: Mapping[tuple[Any, ...], set[str]],
    post_combine: Mapping[tuple[Any, ...], set[str]],
    membership_before: Mapping[tuple[str, str], int],
    candidate: kdb.Netlist,
) -> str | None:
    """Why ``candidate``'s combine must be discarded as a cross-class fold, or
    ``None`` when neither check fires.

    The net-signature check (:func:`_cross_class_folds`, issue #3019) runs
    first; only when it finds nothing is ``candidate``'s own devices-per-class
    total (:func:`_device_class_membership`) compared with ``membership_before``
    (:func:`_cross_class_membership_fold`, issue #9223). Either finding is
    treated like KLayout's partial-match ``RuntimeError``.
    """
    folds = _cross_class_folds(pre_combine, post_combine)
    if folds:
        circuit_name, _nets, lost = folds[0]
        return (
            f"device class(es) {', '.join(lost)} were folded into a "
            f"different device class in circuit {circuit_name!r} "
            f"({len(folds)} net group(s) affected)"
        )
    return _cross_class_membership_fold(
        membership_before, _device_class_membership(candidate)
    )
