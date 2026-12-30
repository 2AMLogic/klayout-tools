"""Composite LVS reference: a SPICE top plus gate-level Verilog module(s) it
instantiates (issue #11156).

``reference.form`` describes ``reference.netlist`` (``"plain-element"`` or
``"subckt-call"``); ``reference.gate_level_verilog`` adds the Verilog. The
Verilog is converted exactly as a ``"gate-level-verilog"`` reference is, and
read behind the SPICE netlist so its ``X`` cards resolve against the converted
``.SUBCKT`` blocks. Everything the gate-level route does with its library
(power-pin universe, ``power_connectivity`` grading, power-only pruning) is
limited here to the library cells the SPICE side does not itself define or
instantiate: an analog block is never graded or pruned.

The report, replay and batch halves live in
:mod:`klayout_tools.lvs_composite_report`.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import tempfile
from collections.abc import Iterator
from contextvars import ContextVar
from typing import Any, NamedTuple

from . import _c_stdout
from .lvs_base import CATEGORY_TOPOLOGY_FLATTENED, LvsError

#: The request field (under ``reference``) that makes a reference composite.
FIELD = "gate_level_verilog"
#: The ``reference.form`` values ``reference.netlist`` may take beside it.
SPICE_FORMS = ("plain-element", "subckt-call")
#: The one engine that carries a composite reference.
ENGINE = "klayout"


class CompositeReference(NamedTuple):
    """The converted Verilog half of a composite reference."""

    verilog_files: list[str]
    #: Converted modules plus library-cell stubs, as SPICE text.
    spice_text: str
    #: :attr:`spice_text` read on its own: the gate-level evidence (which pin
    #: names are signals) without the SPICE side's supply pins.
    netlist: Any
    #: Upper-cased module name -> its pins, in ``X``-card binding order.
    modules: dict[str, list[str]]
    #: Upper-cased names of the library cells the modules instantiate.
    cells: frozenset[str]
    #: Upper-cased names of every cell the pin-order sources declare.
    library_cells: frozenset[str]
    #: ``{"path", "sha256", "modules"}`` per Verilog file, in request order.
    sources: list[dict[str, Any]]

    @property
    def defined(self) -> frozenset[str]:
        """Every circuit name :attr:`spice_text` defines."""
        return frozenset(self.modules) | self.cells


def is_composite(reference_spec: Any) -> bool:
    """Whether ``request.reference`` names Verilog beside its SPICE netlist."""
    return isinstance(reference_spec, dict) and reference_spec.get(FIELD) is not None


def refuse_unsupported_engine(request: dict[str, Any]) -> None:
    """A clean error for a composite reference on an engine that cannot carry
    it, before that engine's own parsing."""
    engine = request.get("engine", ENGINE)
    if engine != ENGINE and is_composite(request.get("reference")):
        raise LvsError(
            f"request.reference.{FIELD} is supported by engine '{ENGINE}' only; "
            f"engine '{engine}' cannot compare a composite reference"
        )


def verilog_files(reference_spec: dict[str, Any], request_dir: str) -> list[str]:
    """``reference.gate_level_verilog`` as resolved, existing paths."""
    from ._paths import resolve_relative

    value = reference_spec.get(FIELD)
    if (
        not isinstance(value, list)
        or not value
        or not all(isinstance(entry, str) and entry.strip() for entry in value)
    ):
        raise LvsError(
            f"request.reference.{FIELD} must be a non-empty list of gate-level "
            "Verilog file paths"
        )
    paths: list[str] = []
    for entry in value:
        resolved = os.path.abspath(resolve_relative(entry.strip(), request_dir))
        if not os.path.isfile(resolved):
            raise LvsError(f"reference {FIELD} entry not found: {resolved}")
        if resolved in paths:
            raise LvsError(f"reference {FIELD} names {resolved} twice")
        paths.append(resolved)
    return paths


def check_request_shape(reference_spec: dict[str, Any], opts: Any) -> None:
    """Refuse the combinations a composite reference does not support."""
    form = reference_spec.get("form", "plain-element")
    if form not in SPICE_FORMS:
        raise LvsError(
            f"request.reference.{FIELD} composes Verilog with a SPICE "
            "reference.netlist, so reference.form must be one of "
            f"{', '.join(repr(f) for f in SPICE_FORMS)}; got {form!r}"
            + (
                " (with that form reference.netlist is itself the Verilog)"
                if form == "gate-level-verilog"
                else ""
            )
        )
    if opts.finfet_layout:
        raise LvsError(
            f"request.reference.{FIELD} is not supported with a FinFET "
            "layout.deck: its gate-level cells are expanded to transistor "
            'bodies (use reference.form "gate-level-verilog" alone)'
        )
    if not reference_spec.get("library") and not reference_spec.get("pin_order_files"):
        raise LvsError(
            f"request.reference.{FIELD} needs reference.library or "
            "reference.pin_order_files to resolve each library cell's pin order"
        )


def _read_verilog_files(files: list[str]) -> tuple[list[str], list[dict[str, Any]]]:
    """Each file's text and ``{"path", "sha256", "names"}``, checking that
    each parses on its own and that no module name repeats. ``names`` are the
    declared (unmapped) module names."""
    from .lvs_gate_level_preparation import (
        _decode_reference_text,
        _read_reference_bytes,
    )
    from .verilog_module_names import reference_module_names_from_text
    from .verilog_netlist import VerilogNetlistError, parse_gate_level_verilog

    texts: list[str] = []
    sources: list[dict[str, Any]] = []
    declared: dict[str, str] = {}
    for path in files:
        data = _read_reference_bytes(path)
        text = _decode_reference_text(data)
        try:
            modules = parse_gate_level_verilog(text)
            mapped = reference_module_names_from_text(text)
        except VerilogNetlistError as exc:
            raise LvsError(
                f"could not convert gate-level Verilog '{path}': {exc}"
            ) from exc
        mapping = mapped.get("reference_module_names", {})
        originals = {new: old for old, new in mapping.items()}
        names = [originals.get(m["name"], m["name"]) for m in modules]
        for name in names:
            # SPICE, which the modules are bound through, ignores case.
            other = declared.setdefault(name.upper(), path)
            if other != path or sum(n.upper() == name.upper() for n in names) > 1:
                raise LvsError(
                    f"Verilog module '{name}' is declared more than once "
                    f"(in {other} and {path}); SPICE names ignore case"
                )
        texts.append(text)
        sources.append(
            {"path": path, "sha256": hashlib.sha256(data).hexdigest(), "names": names}
        )
    return texts, sources


def _read_spice(text: str) -> Any:
    """``text`` (converted Verilog) as a netlist of its own."""
    import klayout.db as kdb

    netlist = kdb.Netlist()
    with tempfile.TemporaryDirectory(prefix="klt-lvs-composite-") as scratch:
        path = os.path.join(scratch, "verilog.spice")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(text)
        _c_stdout.read_netlist(netlist, path, kdb.NetlistSpiceReader())
    return netlist


def prepare_composite_reference(
    reference_spec: dict[str, Any], request_dir: str, opts: Any
) -> Any:
    """Validate and convert the Verilog half of a composite reference, before
    layout extraction, into a ``_GateLevelPreparation``. Its
    ``converted_text``/``source_sha256`` stay ``None``: ``reference.netlist``
    is still read, and hashed, as the SPICE it is."""
    from . import lvs as _lvs
    from .lvs_gate_level_preparation import (
        _convert_reference_text,
        _GateLevelPreparation,
    )
    from .verilog_module_names import reference_module_names_from_text

    check_request_shape(reference_spec, opts)
    _lvs._require_path(reference_spec, "netlist", "reference", request_dir)
    files = verilog_files(reference_spec, request_dir)
    pin_order_files = _lvs._resolve_reference_pin_order_files(
        reference_spec, request_dir
    )
    resolved = _lvs._resolve_gate_level_pin_orders(
        reference_spec.get("library"),
        reference_spec.get("pdk"),
        reference_spec.get("pdk_root"),
        pin_order_files=pin_order_files,
    )
    texts, sources = _read_verilog_files(files)
    # Converted as one source, so a module may instantiate another file's.
    combined = "\n".join(texts)
    port_aliases: dict[str, dict[str, str]] = {}
    case_folds: list[dict[str, str]] = []
    master_pin_orders: dict[str, list[str]] = {}
    converted = _convert_reference_text(
        ", ".join(files),
        combined,
        resolved.pin_orders,
        False,
        case_folds,
        port_aliases,
        master_pin_orders=master_pin_orders,
    )
    netlist = _read_spice(converted)
    module_names = reference_module_names_from_text(combined)
    mapping = module_names.get("reference_module_names", {})
    modules: dict[str, list[str]] = {}
    for source in sources:
        ports: dict[str, list[str]] = {}
        for name in source.pop("names"):
            circuit = netlist.circuit_by_name(mapping.get(name, name))
            ports[circuit.name.upper()] = [pin.name() for pin in circuit.each_pin()]
        source["modules"] = ports
        modules.update(ports)
    composite = CompositeReference(
        verilog_files=files,
        spice_text=converted,
        netlist=netlist,
        modules=modules,
        cells=frozenset(c.name.upper() for c in netlist.each_circuit()) - set(modules),
        library_cells=frozenset(str(cell).upper() for cell in resolved.pin_orders),
        sources=sources,
    )
    return _GateLevelPreparation(
        pin_order_files=pin_order_files,
        pin_orders=resolved.pin_orders,
        pdk_info=resolved.pdk_info,
        sources=resolved.sources,
        port_aliases=port_aliases,
        case_folds=case_folds,
        converted_text=None,
        source_sha256=None,
        module_names=module_names,
        master_pin_orders=master_pin_orders,
        composite=composite,
    )


# --------------------------------------------------------------------------- #
# Reading the SPICE netlist with the Verilog behind it
# --------------------------------------------------------------------------- #

_APPENDED: ContextVar[CompositeReference | None] = ContextVar(
    "klt_lvs_composite", default=None
)


@contextlib.contextmanager
def appending(composite: CompositeReference | None) -> Iterator[None]:
    """Read every netlist inside this block with ``composite``'s converted
    Verilog appended (:func:`read_netlist`). ``None`` changes nothing."""
    token = _APPENDED.set(composite)
    try:
        yield
    finally:
        _APPENDED.reset(token)


def _read_hint(message: str, composite: CompositeReference) -> str:
    """What a reader error on a composite reference most likely means."""
    if "Pin count mismatch" in message:
        orders = "; ".join(
            f"{name}({' '.join(pins)})" for name, pins in composite.modules.items()
        )
        return (
            f" (an 'X' card calling a reference.{FIELD} module binds by position "
            f"to the module's ports, bus bits expanded: {orders}; a library cell "
            "those modules instantiate is a signal-only stub here, so "
            "reference.netlist cannot instantiate it itself)"
        )
    if "Redefinition of circuit" in message:
        return (
            " (reference.netlist must not define a '.subckt' named like a "
            f"reference.{FIELD} module or a library cell those modules "
            "instantiate -- remove the hand-written stub)"
        )
    return ""


def read_netlist(netlist: Any, path: str, reader: Any) -> None:
    """:func:`klayout_tools._c_stdout.read_netlist`; inside :func:`appending`,
    of a wrapper that includes ``path`` and then the converted Verilog. The
    file at ``path`` is untouched, so its own ``.include`` lines and every
    conversion already applied to it keep working."""
    composite = _APPENDED.get()
    if composite is None:
        _c_stdout.read_netlist(netlist, path, reader)
        return
    with tempfile.TemporaryDirectory(prefix="klt-lvs-composite-") as scratch:
        wrapper = os.path.join(scratch, "reference.spice")
        with open(wrapper, "w", encoding="utf-8") as handle:
            handle.write(f'.include "{os.path.abspath(path)}"\n{composite.spice_text}')
        try:
            _c_stdout.read_netlist(netlist, wrapper, reader)
        except Exception as exc:
            hint = _read_hint(str(exc), composite)
            if not hint:
                raise
            raise RuntimeError(f"{exc}{hint}") from exc


# --------------------------------------------------------------------------- #
# Binding checks, scope and flattening
# --------------------------------------------------------------------------- #


def check_binding(
    composite: CompositeReference | None, netlist: Any, top: str | None
) -> None:
    """Refuse a composite reference whose parts do not fit together: a module
    the compared top never instantiates, a module named as that top, or a
    library cell shared by the SPICE and Verilog sides."""
    if composite is None:
        return
    from .lvs import _reachable_circuits

    if top is not None and top.upper() in composite.modules:
        raise LvsError(
            f"reference.top '{top}' is a reference.{FIELD} module; it must be a "
            "circuit of reference.netlist that instantiates the module"
        )
    for circuit in netlist.each_circuit():
        if circuit.name.upper() in composite.defined:
            continue
        for sub in circuit.each_subcircuit():
            callee = sub.circuit_ref().name.upper()
            if callee in composite.cells:
                raise LvsError(
                    f"reference circuit '{circuit.name}' instantiates library "
                    f"cell '{callee}', which the reference.{FIELD} modules also "
                    "use as a signal-only stub; the two cannot share one "
                    "definition -- instantiate it from the Verilog"
                )
    reachable = {c.name.upper() for c in _reachable_circuits(netlist, top, "reference")}
    unused = [
        name
        for name in composite.modules
        if (
            name not in reachable
            if reachable
            # No single top (`select_circuit` reports that): uncalled only.
            else not any(True for _ in netlist.circuit_by_name(name).each_ref())
        )
    ]
    if unused:
        raise LvsError(
            f"reference.{FIELD} module(s) {', '.join(unused)} are never "
            "instantiated by the compared reference top; instantiate each with "
            "an 'X' card in reference.netlist (directly or through another "
            "module), or drop its file"
        )


def eligible_cells(composite: CompositeReference, netlist: Any) -> frozenset[str]:
    """The library cells the gate-level steps may grade and prune: every one
    the SPICE side neither defines nor instantiates."""
    spice_side = {c.name.upper() for c in netlist.each_circuit()} - composite.defined
    return composite.library_cells - spice_side


def digital_view(layout_netlist: Any, eligible: frozenset[str]) -> Any:
    """A copy of ``layout_netlist`` holding only the instances of ``eligible``
    cells, for the power report: analog blocks are never graded."""
    view = layout_netlist.dup()
    for circuit in view.each_circuit():
        for sub in list(circuit.each_subcircuit()):
            if sub.circuit_ref().name.upper() not in eligible:
                circuit.remove_subcircuit(sub)
    return view


def inline_modules(
    composite: CompositeReference, netlist: Any, layout_netlist: Any
) -> dict[str, Any] | None:
    """Inline, in the reference ``netlist``, every module the layout holds no
    same-named circuit for (an extracted layout is flat), and return the
    ``topology.flattened`` disclosure, or ``None``."""
    from .lvs_combine import _purge_emptied_nets
    from .lvs_mismatch import _mismatch

    held = {circuit.name.upper() for circuit in layout_netlist.each_circuit()}
    inlined = []
    for name in composite.modules:
        circuit = netlist.circuit_by_name(name)
        if circuit is not None and name not in held:
            netlist.flatten_circuit(circuit)
            inlined.append(name)
    if not inlined:
        return None
    _purge_emptied_nets(netlist)
    return _mismatch(
        CATEGORY_TOPOLOGY_FLATTENED,
        "warning",
        f"reference.{FIELD} module(s) {', '.join(inlined)} were inlined into the "
        "circuit(s) that instantiate them, the layout holding no circuit of "
        'those names (see docs/cli/lvs.md, "Composite reference")',
        "reference",
        details={"inlined_modules": inlined},
    )
