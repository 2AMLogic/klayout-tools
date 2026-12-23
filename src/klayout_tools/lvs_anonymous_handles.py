"""Anonymous layout device handles in the LVS comparison view.

KLayout names a device it extracted without a name by its per-circuit
counter (``$9``), and :func:`klayout_tools.extract_base.net_attachment_id`
spells a layout net's attachment list with those names: ``$2.g,$9.d``. The
counter is allocated per run, so an unchanged compare can renumber the
devices and the ``--rerun`` / ``klt evidence canonicalize --kind lvs`` view
of two equal compares differed (issue #10819) -- the instance issue #8736
left open, which covers ``device.layout`` of the two parameter disclosures.

:func:`canonicalize_device_handles` gives every anonymous handle a name
derived from what the report says the device touches, so a renumbering reads
the same while a change in wiring still differs.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

#: KLayout's anonymous device handle: ``$<n>`` raw (``layout_structural_id``),
#: or ``\\$<n>`` once passed through ``spice_safe_net_name`` (``device.layout``).
_ANONYMOUS_HANDLE = re.compile(r"\\?\$[1-9][0-9]*")

_DeviceKey = tuple[str | None, str]
_Names = Mapping[_DeviceKey, str]


def _scope(row: Mapping[str, Any]) -> str | None:
    """The circuit a row's layout net belongs to (``layout_circuit``) -- the
    scope a device handle is unique in; every row that does not spell one
    shares a single scope."""
    circuit = row.get("layout_circuit")
    return circuit if isinstance(circuit, str) else None


def _items(structural_id: str) -> list[tuple[str, str, str]]:
    """``structural_id`` as ``str.rpartition`` reads each comma-separated
    item: ``[(handle, dot, terminal), ...]``. An item with no dot is its own
    handle with an empty dot and terminal; ``handle + dot + terminal`` is the
    item again."""
    return [item.rpartition(".") for item in structural_id.split(",")]


def _net(row: Mapping[str, Any]) -> str:
    """The row's layout net as a device name spells it: the per-report
    ``layout_id``, or for a row that carries none its display name as a JSON
    string."""
    net = row.get("layout_id")
    return str(net) if isinstance(net, int) else json.dumps(row.get("layout"))


def _shared_nets(rows: Sequence[Mapping[Any, Any]]) -> set[tuple[str | None, str]]:
    """``{(circuit, net)}`` for every :func:`_net` spelling that stands for
    more than one net -- its rows name different attachment lists. Same-named
    nets of one circuit (every copy of an instanced sub-circuit's ``y``) share
    one ``layout_id``."""
    lists: dict[tuple[str | None, str], set[str]] = {}
    for row in rows:
        structural_id = row.get("layout_structural_id")
        if isinstance(structural_id, str):
            lists.setdefault((_scope(row), _net(row)), set()).add(structural_id)
    return {net for net, values in lists.items() if len(values) > 1}


def _device_names(rows: Sequence[Mapping[Any, Any]]) -> dict[_DeviceKey, str]:
    """``{(circuit, handle): canonical name}`` for every anonymous handle a
    ``layout_structural_id`` of ``rows`` names.

    The name is the device's own sorted ``<terminal>@<net>`` list, ``<net>``
    being :func:`_net`. Neither spells a layout device, so the name does not
    move when the devices are renumbered. Devices with one name are wired
    alike as far as the report says and are not told apart.

    The reference side is left out, since the device is a layout object and a
    changed pairing shows on the ``reference`` fields themselves, except
    where one ``<net>`` stands for several nets (:func:`_shared_nets`). There
    the row's ``reference`` follows it (``d@5="OUT1"``), so a terminal moved
    between two same-named nets still differs. Such nets with no reference
    (unpaired, in a mismatching report) are not told apart.
    """
    shared = _shared_nets(rows)
    attachments: dict[_DeviceKey, set[str]] = {}
    for row in rows:
        structural_id = row.get("layout_structural_id")
        if not isinstance(structural_id, str):
            continue
        net = _net(row)
        reference = row.get("reference")
        if (_scope(row), net) in shared and isinstance(reference, str):
            net = f"{net}={json.dumps(reference)}"
        for handle, dot, terminal in _items(structural_id):
            if dot and _ANONYMOUS_HANDLE.fullmatch(handle):
                attachments.setdefault((_scope(row), handle), set()).add(
                    f"{terminal}@{net}"
                )
    return {
        device: "$anon<" + "+".join(sorted(terminals)) + ">"
        for device, terminals in attachments.items()
    }


def _renamed_row(row: Any, names: _Names) -> dict[str, Any] | None:
    """A net row with its ``layout_structural_id`` read through ``names``:
    each anonymous handle replaced by its name and the list sorted again,
    since the names do not sort where the handles did. ``None`` for anything
    that is not a row naming an anonymous handle; explicit device names stay
    as they are."""
    structural_id = row.get("layout_structural_id") if isinstance(row, dict) else None
    if not isinstance(structural_id, str):
        return None
    scope = _scope(row)
    items = []
    renamed = False
    for handle, dot, terminal in _items(structural_id):
        name = names.get((scope, handle)) if dot else None
        if name is None:
            items.append(handle + dot + terminal)
        else:
            items.append(f"{name}.{terminal}")
            renamed = True
    if not renamed:
        return None
    return {**row, "layout_structural_id": ",".join(sorted(items))}


def _with_renamed_net(entry: Any, names: _Names) -> Any:
    """A ``mismatches[]`` entry whose ``net`` row names an anonymous handle,
    with that row renamed; any other entry as it is."""
    net = entry.get("net") if isinstance(entry, dict) else None
    renamed = _renamed_row(net, names)
    return {**entry, "net": renamed} if renamed is not None else entry


def _list(report: Mapping[str, Any], key: str) -> tuple[bool, list[Any]]:
    """``(carried, value)``: whether ``report`` carries ``key`` as a list,
    and that list -- empty when it does not."""
    value = report.get(key)
    return isinstance(value, list), value if isinstance(value, list) else []


def canonicalize_device_handles(report: dict[str, Any]) -> dict[str, Any]:
    """``report`` with every anonymous layout device handle replaced by its
    canonical name in ``net_correspondence[]`` and ``mismatches[].net``
    (issue #10819), as a copy -- ``report`` keeps its handles, so the raw
    report still names the device the writer diagnosed.

    Both lists are read together, so one device has one name in every row
    it appears in. Rows that name no anonymous handle are returned as they
    are, and a list the report does not carry is not added. Reapplying the
    view changes nothing: a canonical name is not an anonymous handle.
    """
    has_mismatches, mismatches = _list(report, "mismatches")
    has_correspondence, correspondence = _list(report, "net_correspondence")
    rows = [
        row
        for row in (
            *(entry.get("net") for entry in mismatches if isinstance(entry, dict)),
            *correspondence,
        )
        if isinstance(row, dict)
    ]
    names = _device_names(rows)
    if not names:
        return report
    result = dict(report)
    if has_mismatches:
        result["mismatches"] = [_with_renamed_net(entry, names) for entry in mismatches]
    if has_correspondence:
        result["net_correspondence"] = [
            _renamed_row(row, names) or row for row in correspondence
        ]
    return result
