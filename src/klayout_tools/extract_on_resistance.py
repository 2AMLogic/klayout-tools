"""``klt extract --on-resistance-*`` (issue #12011): the linear DC
on-resistance between two layout ports with the selected MOS channels
conducting.

This module owns the request (parsing and validation) and the hook
``run_extract`` calls. The geometry-to-network step is
:mod:`klayout_tools.extract_on_resistance_network`, the solve is
:mod:`klayout_tools.extract_on_resistance_solve` and the dissipation split and
peak loads are :mod:`klayout_tools.extract_on_resistance_report`.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ._jsonnum import is_finite_number, is_int
from .extract_base import ExtractError
from .extract_declared_ports import ResistancePort, _parse_entry
from .extract_on_resistance_devices import ChannelModel, Refusal
from .extract_on_resistance_network import build_network, routing_layers
from .extract_on_resistance_report import report_solution, unsupported_report

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck, ParasiticsDeck

PORT_FLAG = "--on-resistance-port"
CHANNEL_FLAG = "--on-resistance-channel"
CURRENT_FLAG = "--on-resistance-current"
NODES_FLAG = "--on-resistance-max-nodes"

#: Mesh nodes a network may take. Mesh cells per polygon share the value and
#: edges get four times it. Over a cap the measurement is ``graph_too_large``.
DEFAULT_MAX_NODES = 500_000

_REQUEST_KEYS = ("ports", "channels", "current_a", "max_nodes")
_CHANNEL_KEYS = ("class", "ohm_um", "contact_ohm")
_CHANNEL_FORM = "class=<mos class>,ohm_um=<ohm*um>[,contact_ohm=<ohm per cut>]"


@dataclass(frozen=True)
class OnResistanceRequest:
    """A validated request. ``ports`` are the source and sink, in order, and
    ``deck`` supplies the sheet and cut resistances."""

    ports: tuple[ResistancePort, ResistancePort]
    channels: tuple[ChannelModel, ...]
    current_a: float
    deck: ParasiticsDeck
    max_nodes: int = DEFAULT_MAX_NODES


def on_resistance_option(
    ports: Any, channels: Any, current_a: Any, max_nodes: Any
) -> dict[str, Any] | None:
    """``run_extract``'s ``on_resistance`` value from the four flags or request
    fields, ``None`` when none of them was given."""
    values = (ports, channels, current_a, max_nodes)
    if all(value is None for value in values):
        return None
    return dict(zip(_REQUEST_KEYS, values, strict=True))


def _entries(value: Any, flag: str) -> Sequence[Any]:
    if value is None:
        return ()
    if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
        raise ExtractError(
            f"{flag} entries must be given as an array of objects or spec "
            f"strings (got {type(value).__name__})"
        )
    return value


def _port(entry: Any) -> ResistancePort:
    """One port, in the grammar of ``--resistance-port`` without terminals."""
    try:
        port = _parse_entry(entry)
    except ExtractError as exc:
        message = str(exc).replace("--resistance-port", PORT_FLAG)
        raise ExtractError(message) from exc
    if port.terminals is not None:
        raise ExtractError(
            f"{PORT_FLAG} {port.name!r}: a physical port is layer plus box or "
            "edge; terminals= is not supported"
        )
    return port


def _channel_fields(entry: Any) -> dict[str, Any]:
    if isinstance(entry, Mapping):
        return {key: value for key, value in entry.items() if value is not None}
    if not isinstance(entry, str):
        raise ExtractError(f"{CHANNEL_FLAG} entry {entry!r} is not {_CHANNEL_FORM}")
    fields: dict[str, Any] = {}
    for part in entry.split(","):
        key, sep, value = part.partition("=")
        key, value = key.strip(), value.strip()
        if not sep or key in fields:
            raise ExtractError(f"{CHANNEL_FLAG} entry {entry!r} is not {_CHANNEL_FORM}")
        if key != "class":
            try:
                fields[key] = float(value)
            except ValueError:
                raise ExtractError(
                    f"{CHANNEL_FLAG} entry {entry!r}: {key} must be a number"
                ) from None
        else:
            fields[key] = value
    return fields


def _channel(entry: Any) -> ChannelModel:
    fields = _channel_fields(entry)
    unknown = sorted(str(key) for key in fields if key not in _CHANNEL_KEYS)
    name = fields.get("class")
    if unknown or not isinstance(name, str) or not name:
        raise ExtractError(f"{CHANNEL_FLAG} entry {entry!r} is not {_CHANNEL_FORM}")
    ohm_um = fields.get("ohm_um")
    if not is_finite_number(ohm_um) or ohm_um <= 0:
        raise ExtractError(
            f"{CHANNEL_FLAG} {name!r}: ohm_um must be a positive finite number "
            f"(got {ohm_um!r})"
        )
    contact = fields.get("contact_ohm")
    if contact is not None and (not is_finite_number(contact) or contact < 0):
        raise ExtractError(
            f"{CHANNEL_FLAG} {name!r}: contact_ohm must be a finite number >= 0 "
            f"(got {contact!r})"
        )
    return ChannelModel(
        name, float(ohm_um), None if contact is None else float(contact)
    )


def resolve_on_resistance(
    raw: Mapping[str, Any] | None, deck: ParasiticsDeck | None
) -> OnResistanceRequest | None:
    """Validate ``run_extract``'s ``on_resistance`` value before any geometry
    is read. ``None`` in, ``None`` out."""
    if raw is None:
        return None
    unknown = sorted(str(key) for key in raw if key not in _REQUEST_KEYS)
    if unknown:
        raise ExtractError(f"on_resistance has unknown key(s) {', '.join(unknown)}")
    if deck is None:
        raise ExtractError("--on-resistance-* requires --parasitics")
    ports = _entries(raw.get("ports"), PORT_FLAG)
    channels = _entries(raw.get("channels"), CHANNEL_FLAG)
    current = raw.get("current_a")
    if len(ports) != 2 or not channels or current is None:
        raise ExtractError(
            f"an on-resistance measurement needs exactly two {PORT_FLAG} (got "
            f"{len(ports)}), at least one {CHANNEL_FLAG} and {CURRENT_FLAG}"
        )
    if not is_finite_number(current) or current <= 0:
        raise ExtractError(
            f"{CURRENT_FLAG} must be a positive finite number of amperes "
            f"(got {current!r})"
        )
    max_nodes = raw.get("max_nodes")
    if max_nodes is None:
        max_nodes = DEFAULT_MAX_NODES
    if not is_int(max_nodes) or max_nodes <= 0:
        raise ExtractError(f"{NODES_FLAG} must be a positive integer")

    source, sink = map(_port, ports)
    if source.name == sink.name or source.net == sink.net:
        raise ExtractError(
            f"{PORT_FLAG}: the two ports need distinct names on distinct nets "
            f"(got {source.name!r} on {source.net!r} and {sink.name!r} on "
            f"{sink.net!r})"
        )
    models = tuple(_channel(entry) for entry in channels)
    if len({model.device_class for model in models}) != len(models):
        raise ExtractError(f"{CHANNEL_FLAG}: each class may be given once")
    return OnResistanceRequest((source, sink), models, float(current), deck, max_nodes)


def measure_on_resistance(
    request: OnResistanceRequest | None,
    netlist: kdb.Netlist,
    extractors: Sequence[kdb.LayoutToNetlist],
    deck: ExtractionDeck,
    top_cell_name: str,
    dbu: float,
) -> dict[str, Any]:
    """The report's ``{"on_resistance": {...}}``, or ``{}`` without a request.

    Call it on the extracted netlist before parasitic elements are injected.
    ``extractors`` holds the live ``LayoutToNetlist`` the netlist came from."""
    if request is None:
        return {}
    conductors = routing_layers(deck, request.deck)
    roles = [role for role, _, rc in conductors if rc is not None]
    for port in request.ports:
        if port.layer not in roles:
            raise ExtractError(
                f"{PORT_FLAG} {port.name!r}: unsupported measurement port layer "
                f"{port.layer!r} (available: {', '.join(roles)})"
            )
    circuit = netlist.circuit_by_name(top_cell_name)
    try:
        if circuit is None or not extractors:
            raise Refusal("no_selected_channels", "the extraction has no devices")
        network = build_network(request, circuit, extractors[0], deck, conductors, dbu)
        report = report_solution(request, network, dbu)
    except Refusal as refusal:
        report = unsupported_report(request, refusal.diagnostics)
    return {"on_resistance": report}
