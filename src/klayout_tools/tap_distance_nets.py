"""The optional net filter of ``klt tap-distance`` (``--tap-net`` with
``--net-spec``): the spec reader, the connectivity extraction and the account
of what the filter did to the taps.

Split out of :mod:`klayout_tools.tap_distance`, which imports these names
back, so ``from klayout_tools.tap_distance import TapDistanceError`` keeps
working.

Which conductor the taps are connected to (issue #12510)
--------------------------------------------------------
The filter connects the ``--taps`` geometry to exactly one ``stackup`` role
and keeps the taps whose net carries a requested label. That role is, in
order: ``--tap-connect-to``, the spec's ``tap_connect_to``, then
``stackup[0]``. Nothing else in the file selects it. A ``klt erc`` spec is
accepted as it stands, but its ``nets``, ``ties`` (including
``ties[].connect_to``) and ``stackup[].role`` are not read, and its
``stackup[0]`` is the gate role, which a tap does not touch. So the default
loses every tap on such a file, and :meth:`Taps.why_none` says so in the
``no_tap`` violation instead of leaving a bare count of zero.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from ._layout import region
from ._paths import load_request_json, parse_layer_datatype
from .build_identity import require_supported_klayout

#: ``tap_connect_to_source`` values: where the connection role came from.
SOURCE_OPTION = "option"
SOURCE_NET_SPEC = "net_spec"
SOURCE_DEFAULT = "default"

_SOURCE_TEXT = {
    SOURCE_OPTION: "--tap-connect-to",
    SOURCE_NET_SPEC: "the spec's tap_connect_to",
    SOURCE_DEFAULT: "the default, stackup[0]",
}


class TapDistanceError(Exception):
    """Raised when the check cannot be attempted: a missing/unreadable layout, a
    malformed layer expression, option or net spec, an unknown ``top`` cell, or a
    ``klayout`` module below the supported floor. Exit 1 at the CLI, unlike the
    ``"unsupported"`` status: a *verdict* on a rule that parsed but could not be
    evaluated."""


@dataclass(frozen=True)
class Taps:
    """The taps one check counts.

    ``drawn`` is what ``--taps`` selects and ``qualifying`` the part of it that
    counts. They differ only under a net filter, which also records ``on_role``
    (the drawn taps that touch or overlap the connection role), the ``role``,
    its ``source`` and the requested ``nets``.
    """

    qualifying: Any
    drawn: Any
    on_role: Any | None = None
    role: str | None = None
    source: str | None = None
    nets: tuple[str, ...] = ()

    def within(self, window: Any) -> Taps:
        """The taps that touch or overlap ``window`` (one island)."""
        return replace(
            self,
            qualifying=self.qualifying.interacting(window),
            drawn=self.drawn.interacting(window),
            on_role=None if self.on_role is None else self.on_role.interacting(window),
        )

    def counts(self) -> dict[str, int | None]:
        """The ``islands[]`` tap counts."""
        return {
            "tap_count": self.qualifying.count(),
            "unfiltered_tap_count": self.drawn.count(),
            "role_touching_tap_count": None
            if self.on_role is None
            else self.on_role.count(),
        }

    def why_none(self) -> str:
        """What to append to a ``no_tap`` description: empty unless the net
        filter removed taps that are drawn here."""
        if self.on_role is None or self.drawn.is_empty():
            return ""
        nets = ("net " if len(self.nets) == 1 else "any of nets ") + ", ".join(
            self.nets
        )
        role = f"stackup role {self.role!r} ({_SOURCE_TEXT[str(self.source)]})"
        drawn = self.drawn.count()
        touching = self.on_role.count()
        if touching:
            return (
                f": {touching} of the {drawn} tap shape(s) drawn here touch {role}, "
                f"but none is wired to {nets}"
            )
        return (
            f": the net filter connects taps through {role}, which none of the "
            f"{drawn} tap shape(s) drawn here touches, so none reaches {nets}; "
            "name the conductor that contacts the tap with --tap-connect-to or "
            "the spec's tap_connect_to"
        )


def _parse_vias(
    spec: dict[str, Any], path: str, stackup_names: list[str]
) -> list[dict[str, Any]]:
    raw = spec.get("vias") or []
    if not isinstance(raw, list):
        raise TapDistanceError(f"--net-spec '{path}': 'vias' must be an array")
    vias: list[dict[str, Any]] = []
    for i, entry in enumerate(raw):
        between = entry.get("between") if isinstance(entry, dict) else None
        if (
            not isinstance(entry, dict)
            or not {"name", "layer", "between"} <= entry.keys()
            or not isinstance(between, list)
            or len(between) != 2
            or between[0] == between[1]
            or any(n not in stackup_names for n in between)
        ):
            raise TapDistanceError(
                f"--net-spec '{path}': vias[{i}] must have 'name', 'layer' and "
                "'between' naming two distinct stackup entries"
            )
        name = str(entry["name"])
        if name in stackup_names or any(name == v["name"] for v in vias):
            raise TapDistanceError(f"--net-spec '{path}': duplicate name {name!r}")
        vias.append(
            {
                "name": name,
                "layer": parse_layer_datatype(
                    entry["layer"], path, f"vias[{i}].layer", TapDistanceError
                ),
                "between": (between[0], between[1]),
            }
        )
    return vias


def load_net_spec(path: str, connect_to: str | None = None) -> dict[str, Any]:
    """Validate a ``--net-spec`` file: ``stackup`` (name/layer/label_layer),
    optional ``vias`` and ``tap_connect_to`` (a stackup name). ``connect_to``
    is ``--tap-connect-to`` and wins over the file's ``tap_connect_to``; every
    other key, ``nets`` and ``ties`` included, is ignored."""
    spec = load_request_json(path, TapDistanceError)
    if not isinstance(spec, dict):
        raise TapDistanceError(f"--net-spec '{path}' must be a JSON object")

    raw = spec.get("stackup")
    if not isinstance(raw, list) or not raw:
        raise TapDistanceError(
            f"--net-spec '{path}' must have a non-empty 'stackup' array"
        )
    stackup: list[dict[str, Any]] = []
    for i, entry in enumerate(raw):
        if not isinstance(entry, dict) or "name" not in entry or "layer" not in entry:
            raise TapDistanceError(
                f"--net-spec '{path}': stackup[{i}] must be an object with "
                "'name' and 'layer'"
            )
        name = str(entry["name"])
        if any(name == s["name"] for s in stackup):
            raise TapDistanceError(
                f"--net-spec '{path}': duplicate stackup name {name!r}"
            )
        label = entry.get("label_layer")
        stackup.append(
            {
                "name": name,
                "layer": parse_layer_datatype(
                    entry["layer"], path, f"stackup[{i}].layer", TapDistanceError
                ),
                "label_layer": None
                if label is None
                else parse_layer_datatype(
                    label, path, f"stackup[{i}].label_layer", TapDistanceError
                ),
            }
        )
    names = [s["name"] for s in stackup]
    vias = _parse_vias(spec, path, names)
    source = SOURCE_OPTION
    if connect_to is None:
        connect_to, source = spec.get("tap_connect_to"), SOURCE_NET_SPEC
    if connect_to is None:
        connect_to, source = names[0], SOURCE_DEFAULT
    if connect_to not in names:
        flag = "--tap-connect-to" if source == SOURCE_OPTION else "tap_connect_to"
        raise TapDistanceError(
            f"--net-spec '{path}': {flag} {connect_to!r} is not a stackup name "
            f"(stackup: {', '.join(names)})"
        )
    return {
        "stackup": stackup,
        "vias": vias,
        "tap_connect_to": connect_to,
        "tap_connect_to_source": source,
    }


def tied_taps(
    layout: Any, top_cell: Any, tap_region: Any, nets: list[str], spec: dict[str, Any]
) -> tuple[Taps, list[str]]:
    """The :class:`Taps` left of ``tap_region`` by keeping what is electrically
    wired to any of ``nets`` through the ``spec`` stackup, and the requested
    names no net carried."""
    import klayout.db as kdb

    from .erc import match_net_clusters, register_label_layer

    require_supported_klayout(TapDistanceError)
    l2n = kdb.LayoutToNetlist(top_cell.name, layout.dbu)
    regions: dict[str, Any] = {}
    for entry in spec["stackup"]:
        conductor = region(layout, top_cell, entry["layer"])
        regions[entry["name"]] = conductor
        l2n.register(conductor, entry["name"])
        l2n.connect(conductor)
        register_label_layer(l2n, layout, top_cell, entry, conductor, None)
    for via in spec["vias"]:
        via_region = region(layout, top_cell, via["layer"])
        l2n.register(via_region, via["name"])
        l2n.connect(via_region)
        role_a, role_b = via["between"]
        l2n.connect(regions[role_a], via_region)
        l2n.connect(via_region, regions[role_b])
    role_region = regions[spec["tap_connect_to"]]
    tap_index = l2n.register(tap_region, "tap")
    l2n.connect(tap_region)
    l2n.connect(tap_region, role_region)
    try:
        l2n.extract_netlist()
    except Exception as exc:  # KLayout raises a bare RuntimeError
        raise TapDistanceError(f"connectivity extraction failed: {exc}") from exc
    circuit = l2n.netlist().circuit_by_name(top_cell.name)
    if circuit is None:
        raise TapDistanceError(
            f"no circuit named '{top_cell.name}' in the extracted connectivity graph"
        )

    tied = kdb.Region()
    missing: list[str] = []
    for name in nets:
        clusters = match_net_clusters(circuit, name)
        if not clusters:
            missing.append(name)
        for net in clusters:
            tied += l2n.polygons_of_net(net, tap_index)
    taps = Taps(
        qualifying=tied.merged(),
        drawn=tap_region,
        on_role=tap_region.interacting(role_region),
        role=spec["tap_connect_to"],
        source=spec["tap_connect_to_source"],
        nets=tuple(nets),
    )
    return taps, missing
