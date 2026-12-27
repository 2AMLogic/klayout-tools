"""The edit-set document of ``klt place-and-route --eco`` (issue #11364).

The ECO document names the routed database to repair (an ODB, or a DEF plus
its route-guide file), the SPEF the caller's violator list was measured
against, and the edits to apply -- a driver resize (swap an instance's master
for a port-equivalent library cell) or a buffer insertion (a new buffer
instance driving the listed loads of a net, or all of them). Validation
lives here so the orchestrator (:mod:`klayout_tools.place_and_route_eco`)
and the Tcl emitter (:mod:`klayout_tools.place_and_route_eco_script`) read
one validated record. Names are never checked against the design here; the
engine session does that, before applying any edit.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

from ._jsonnum import is_finite_number
from ._paths import load_request_json, reject_unknown_keys
from .place_and_route_base import PlaceAndRouteError

#: Every key the ECO document accepts.
ECO_REQUEST_KEYS = frozenset({"odb", "def", "guides", "spef", "edits"})

RESIZE = "resize"
INSERT_BUFFER = "insert_buffer"

_RESIZE_KEYS = frozenset({"op", "instance", "cell"})
_BUFFER_KEYS = frozenset({"op", "cell", "net", "load_pins", "location", "name"})


@dataclass(frozen=True)
class ResizeEdit:
    """Swap ``instance``'s master for the library cell ``cell``."""

    index: int
    instance: str
    cell: str

    @property
    def op(self) -> str:
        return RESIZE


@dataclass(frozen=True)
class BufferEdit:
    """Insert one ``cell`` buffer on ``net``.

    ``load_pins`` are the loads that move behind the buffer; empty means
    every load (the buffer sits right after the driver). ``location`` is an
    optional ``(x_um, y_um)`` placement hint the legalizer then snaps.
    ``name`` is an optional base name for the inserted instance -- the
    engine makes it unique, so the as-built name is read back.
    """

    index: int
    cell: str
    net: str
    load_pins: tuple[str, ...]
    location: tuple[float, float] | None
    name: str | None

    @property
    def op(self) -> str:
        return INSERT_BUFFER


Edit = ResizeEdit | BufferEdit


@dataclass(frozen=True)
class EcoRequest:
    """One validated ECO document; every path is absolute."""

    odb_path: str | None
    def_path: str | None
    guides_path: str | None
    spef_path: str | None
    edits: tuple[Edit, ...]

    @property
    def input_path(self) -> str:
        """The routed database: the ODB, else the DEF."""
        if self.odb_path is not None:
            return self.odb_path
        assert self.def_path is not None
        return self.def_path

    @property
    def inserts_buffer(self) -> bool:
        """Whether any edit inserts a buffer (it needs the legalizer
        initialized before the incremental session opens)."""
        return any(isinstance(edit, BufferEdit) for edit in self.edits)

    @property
    def apply_order(self) -> tuple[Edit, ...]:
        """The edits in the order the session applies them: every buffer
        insertion first, then every resize, each in document order. The
        engine's ``insert_buffer`` requires parasitics consistent with the
        netlist, which a master swap upends (``EST-0104``) until the next
        estimate; applying the buffers first needs no extra estimate pass,
        and the physical result is order-independent because legalization
        and routing follow every edit."""
        buffers = tuple(e for e in self.edits if isinstance(e, BufferEdit))
        resizes = tuple(e for e in self.edits if isinstance(e, ResizeEdit))
        return buffers + resizes

    def targeted_nets(self) -> frozenset[str]:
        """The nets the edit set names: every buffered net."""
        return frozenset(
            edit.net for edit in self.edits if isinstance(edit, BufferEdit)
        )


#: Characters a name cannot carry: the generated Tcl quotes every name in
#: braces, so an unbalanced brace or a newline would break the script before
#: the session could name the entry it belongs to.
_NAME_LINE_BREAKS = "{}\n\r"


def _non_empty_string(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value:
        raise PlaceAndRouteError(f"eco {field} must be a non-empty string")
    if any(char in value for char in _NAME_LINE_BREAKS):
        raise PlaceAndRouteError(
            f"eco {field} must not contain a brace or a line break: {value!r}"
        )
    return value


def _existing_file(value: Any, field: str, document_dir: str) -> str:
    path = os.path.abspath(os.path.join(document_dir, _non_empty_string(value, field)))
    if not os.path.isfile(path):
        raise PlaceAndRouteError(f"eco {field} file not found: {path}")
    return path


def _resize(raw: dict[str, Any], index: int) -> ResizeEdit:
    where = f"edits[{index}]"
    reject_unknown_keys(raw, _RESIZE_KEYS, "eco document", where, PlaceAndRouteError)
    missing = sorted({"instance", "cell"} - raw.keys())
    if missing:
        raise PlaceAndRouteError(
            f"eco {where} is missing required field(s): {', '.join(missing)}"
        )
    return ResizeEdit(
        index=index,
        instance=_non_empty_string(raw["instance"], f"{where}.instance"),
        cell=_non_empty_string(raw["cell"], f"{where}.cell"),
    )


def _load_pins(raw: dict[str, Any], where: str) -> tuple[str, ...]:
    if "load_pins" not in raw:
        return ()
    value = raw["load_pins"]
    if not isinstance(value, list):
        raise PlaceAndRouteError(f"eco {where}.load_pins must be a list of pin names")
    pins = tuple(
        _non_empty_string(pin, f"{where}.load_pins[{i}]") for i, pin in enumerate(value)
    )
    if len(set(pins)) != len(pins):
        raise PlaceAndRouteError(f"eco {where}.load_pins names a pin twice")
    return pins


def _location(raw: dict[str, Any], where: str) -> tuple[float, float] | None:
    if "location" not in raw:
        return None
    value = raw["location"]
    if (
        not isinstance(value, list)
        or len(value) != 2
        or not all(is_finite_number(coordinate) for coordinate in value)
    ):
        raise PlaceAndRouteError(
            f"eco {where}.location must be a list of two finite numbers {{x y}} in um"
        )
    return float(value[0]), float(value[1])


def _insert_buffer(raw: dict[str, Any], index: int) -> BufferEdit:
    where = f"edits[{index}]"
    reject_unknown_keys(raw, _BUFFER_KEYS, "eco document", where, PlaceAndRouteError)
    missing = sorted({"cell", "net"} - raw.keys())
    if missing:
        raise PlaceAndRouteError(
            f"eco {where} is missing required field(s): {', '.join(missing)}"
        )
    name = raw.get("name")
    if name is not None and (not isinstance(name, str) or not name):
        raise PlaceAndRouteError(f"eco {where}.name must be a non-empty string")
    return BufferEdit(
        index=index,
        cell=_non_empty_string(raw["cell"], f"{where}.cell"),
        net=_non_empty_string(raw["net"], f"{where}.net"),
        load_pins=_load_pins(raw, where),
        location=_location(raw, where),
        name=name,
    )


def _edit(raw: Any, index: int) -> Edit:
    where = f"edits[{index}]"
    if not isinstance(raw, dict):
        raise PlaceAndRouteError(f"eco {where} must be a JSON object")
    op = raw.get("op")
    if op == RESIZE:
        return _resize(raw, index)
    if op == INSERT_BUFFER:
        return _insert_buffer(raw, index)
    raise PlaceAndRouteError(
        f"eco {where}.op must be one of: {RESIZE}, {INSERT_BUFFER}"
    )


def parse_eco_request(document: Any, document_dir: str) -> EcoRequest:
    """Validate a decoded ECO document; ``document_dir`` resolves its
    relative paths."""
    if not isinstance(document, dict):
        raise PlaceAndRouteError("eco document must contain a JSON object")
    reject_unknown_keys(
        document, ECO_REQUEST_KEYS, "eco document", "", PlaceAndRouteError
    )
    has_odb = "odb" in document
    has_def = "def" in document
    if has_odb and has_def:
        raise PlaceAndRouteError(
            "eco document must not include both 'odb' and 'def' -- provide "
            "exactly one routed database"
        )
    if not has_odb and not has_def:
        raise PlaceAndRouteError("eco document must include one of 'odb' or 'def'")
    odb_path = _existing_file(document["odb"], "odb", document_dir) if has_odb else None
    def_path = _existing_file(document["def"], "def", document_dir) if has_def else None
    if "guides" in document and not has_def:
        raise PlaceAndRouteError(
            "eco document 'guides' is read only with 'def': an odb carries "
            "its own route guides"
        )
    if has_def and "guides" not in document:
        raise PlaceAndRouteError(
            "eco document 'def' requires 'guides': a DEF carries no global-route "
            "guides, and without the originals the incremental session has no "
            "routing to preserve (pass the route stage's <top>_route.guide, "
            "or use 'odb')"
        )
    guides_path = (
        _existing_file(document["guides"], "guides", document_dir)
        if "guides" in document
        else None
    )
    spef_path = (
        _existing_file(document["spef"], "spef", document_dir)
        if "spef" in document
        else None
    )
    raw_edits = document.get("edits")
    if not isinstance(raw_edits, list):
        raise PlaceAndRouteError("eco document 'edits' must be a list")
    if not raw_edits:
        raise PlaceAndRouteError("eco document 'edits' must list at least one edit")
    edits = tuple(_edit(raw, index) for index, raw in enumerate(raw_edits))
    resized = [edit.instance for edit in edits if isinstance(edit, ResizeEdit)]
    if len(set(resized)) != len(resized):
        raise PlaceAndRouteError("eco document 'edits' resizes one instance twice")
    return EcoRequest(
        odb_path=odb_path,
        def_path=def_path,
        guides_path=guides_path,
        spef_path=spef_path,
        edits=edits,
    )


def load_eco_request(path: str) -> EcoRequest:
    """Read and validate the ECO document at ``path``."""
    document_dir = os.path.dirname(os.path.abspath(path))
    return parse_eco_request(load_request_json(path, PlaceAndRouteError), document_dir)
