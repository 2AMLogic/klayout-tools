"""FinFET (ASAP7) support for ``klt lvs`` (issue #2813, part of #2761).

``klt extract --deck asap7`` reports geometry-counted ``NFIN`` per device
(:mod:`klayout_tools.extract_finfet`). A FinFET compare that silently dropped
``NFIN`` would degrade into a planar ``W``/``L`` compare, so the pieces below
exist to make that impossible:

* :func:`validate_finfet_request` -- refuses every request shape/option that
  would relax, remove or bypass the exact ``NFIN`` comparison;
* :func:`make_finfet_reference_reader` -- a ``NetlistSpiceReader`` whose ``M``
  cards build the *same* device classes the extractor builds
  (``extract_finfet.finfet_device_class``), carrying a validated ``NFIN``;
* :func:`configure_finfet_comparison` -- ``NFIN`` compared exactly, ``L`` to
  an absolute :data:`L_TOLERANCE_UM`, on both sides;
* ``apply_finfet_bulk`` -- the opt-in, disclosed comparison-side bulk
  policy (``options.finfet_bulk``; :mod:`klayout_tools.lvs_finfet_bulk`,
  re-exported here): ASAP7 standard cells draw no taps while the reference
  CDL ties NMOS bulk to ``VSS`` and PMOS bulk to ``VDD``.

Series-order and parallel-stack normalisation is likewise opt-in
(``options.normalize_stacks``, issue #8191, :mod:`lvs_stack_normalise`).
``NetlistComparer.join_symmetric_nets`` is never used -- it over-merges ICG
cells and segfaulted KLayout 0.30.12.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from .lvs_base import LvsError
from .lvs_finfet_bulk import (
    BULK_POLARITIES,  # noqa: F401
    apply_finfet_bulk,  # noqa: F401
    apply_finfet_bulk_hierarchy,  # noqa: F401
    bulk_disclosures,  # noqa: F401
    finfet_bulk_replay_options,  # noqa: F401
    parse_finfet_bulk,
)
from .lvs_stack_normalise import parse_normalize_stacks
from .netlist_card_log import CardLog, logged_delegate

if TYPE_CHECKING:
    import klayout.db as kdb

#: Absolute tolerance (um) on ``L``. Reference ``l=20n`` is parsed to metres
#: and rescaled to um, which differs from the extractor's value only by float
#: noise; 1e-5 um (0.01 nm) is far below any real gate-length difference.
L_TOLERANCE_UM = 1e-5

#: Options that would relax/remove the exact NFIN compare, or that rewrite the
#: devices on one side only.
_REFUSED_OPTIONS = (
    ("compare_parameters", "can disable the NFIN comparison"),
    (
        "parameter_tolerance",
        "snaps parameters, which would relax the exact NFIN comparison",
    ),
    (
        "combine_devices",
        "re-combines devices; FinFET fingers are always merged by the extractor",
    ),
    (
        "combine_devices_per_circuit",
        "re-combines devices; FinFET fingers are always merged by the extractor",
    ),
)


def is_finfet_layout(layout_spec: Mapping[str, Any]) -> bool:
    from .extract_finfet import is_finfet_deck_name

    return is_finfet_deck_name(layout_spec.get("deck"))


def validate_finfet_request(
    layout_spec: Mapping[str, Any],
    reference_spec: Mapping[str, Any],
    options: Mapping[str, Any],
    engine: str,
) -> None:
    """Refuse every request that would compare a FinFET layout without the
    exact ``NFIN`` compare. Called only for a FinFET ``layout.deck``."""
    deck = layout_spec.get("deck")
    if engine != "klayout":
        raise LvsError(
            f"layout.deck '{deck}' is a FinFET extraction deck; only "
            "engine 'klayout' compares NFIN exactly (the netgen engine would "
            "compare planar W/L)"
        )
    if "netlist" in layout_spec:
        raise LvsError(
            f"layout.deck '{deck}' is a FinFET extraction deck; klt lvs "
            "supports it only with inline extraction (layout.file) -- a "
            "pre-extracted layout.netlist is read by the planar reader, which "
            "would drop NFIN"
        )
    form = reference_spec.get("form", "plain-element")
    if form not in ("plain-element", "gate-level-verilog"):
        raise LvsError(
            f"layout.deck '{deck}' is a FinFET extraction deck; "
            f"reference.form {form!r} is not supported (use 'plain-element' "
            "CDL/SPICE M cards carrying nfin=, or 'gate-level-verilog' with "
            "reference.library to expand library cells from the PDK CDL)"
        )
    for key in ("device_map", "device_bulk"):
        if reference_spec.get(key):
            raise LvsError(
                f"layout.deck '{deck}' is a FinFET extraction deck; "
                f"reference.{key} is not supported"
            )
    for name, why in _REFUSED_OPTIONS:
        if options.get(name):
            raise LvsError(
                f"layout.deck '{deck}' is a FinFET extraction deck; "
                f"options.{name} is not supported because it {why}"
            )


def _checked_nfin(value: Any, card: str) -> float:
    if value is None:
        raise LvsError(f"FinFET device card {card} has no nfin= parameter")
    try:
        nfin = float(value)
    except (TypeError, ValueError):
        raise LvsError(
            f"FinFET device card {card}: nfin={value!r} is not a number"
        ) from None
    if not math.isfinite(nfin) or nfin <= 0 or nfin != int(nfin):
        raise LvsError(
            f"FinFET device card {card}: nfin={value!r} must be a positive "
            "integer fin count"
        )
    return nfin


def _checked_positive(params: Mapping[str, Any], key: str, card: str) -> float:
    invalid = f"FinFET device card {card} has no valid {key.lower()}= parameter"
    value = params.get(key)
    if value is None:
        raise LvsError(invalid)
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise LvsError(invalid) from None
    if not math.isfinite(number) or number <= 0:
        raise LvsError(
            f"FinFET device card {card}: {key.lower()}={value!r} must be positive"
        )
    return number


def make_finfet_reference_reader(
    card_log: CardLog | None = None,
) -> kdb.NetlistSpiceReader:
    """A ``NetlistSpiceReader`` that builds FinFET device classes for ``M``
    cards. ``L``/``W`` arrive SI-scaled (metres) and are converted to um, the
    unit the extractor reports; ``NFIN`` is validated, never defaulted or
    rounded; ``FINGERS`` is 1 per card (extraction metadata, not a fin-count
    multiplier). Model identity is preserved (lower-cased, like the
    extractor's class names). ``card_log`` collects the cards read as
    devices."""
    import klayout.db as kdb

    from .extract_finfet import finfet_device_class

    # One class object per model for the whole read: Netlist.combine_devices
    # groups by class identity, and device_class_by_name is a slow linear
    # lookup on a large library netlist.
    registry: dict[str, Any] = {}

    class _FinFETReferenceDelegate(kdb.NetlistSpiceReaderDelegate):
        def element(self, circuit, element, name, model, value, nets, params):
            if element != "M":
                return super().element(
                    circuit, element, name, model, value, nets, params
                )
            card = f"M{name} (model {model!r}) in circuit {circuit.name!r}"
            if not model:
                raise LvsError(f"FinFET device card {card} names no model")
            if len(nets) != 4:
                raise LvsError(
                    f"FinFET device card {card} has {len(nets)} nets; "
                    "a 4-terminal d g s b MOSFET is required"
                )
            length = _checked_positive(params, "L", card)
            width = _checked_positive(params, "W", card)
            nfin = _checked_nfin(params.get("NFIN"), card)
            netlist = circuit.netlist()
            cls = registry.get(model.lower())
            if cls is None:
                cls = finfet_device_class(model.lower())
                netlist.add(cls)
                registry[model.lower()] = cls
            device = circuit.create_device(cls, name)
            for terminal, net in zip(("D", "G", "S", "B"), nets, strict=True):
                device.connect_terminal(cls.terminal_id(terminal), net)
            device.set_parameter("L", length * 1e6)
            device.set_parameter("W", width * 1e6)
            device.set_parameter("NFIN", nfin)
            device.set_parameter("FINGERS", 1.0)
            return True

    return kdb.NetlistSpiceReader(logged_delegate(_FinFETReferenceDelegate, card_log))


def combine_reference_fingers(netlist: kdb.Netlist) -> None:
    """Merge exactly-parallel reference devices with the extractor's own
    combiner, so both sides count fins the same way."""
    from .lvs_fold_members import combine_netlist_devices

    combine_netlist_devices(netlist)


def configure_finfet_comparison(*netlists: kdb.Netlist) -> list[str]:
    """Compare ``NFIN`` exactly and ``L`` to :data:`L_TOLERANCE_UM` for every
    FinFET device class on every given netlist. Returns the configured class
    names; raises when a class named like a FinFET model lacks ``NFIN`` on any
    side (which would make the compare planar)."""
    import klayout.db as kdb

    configured: set[str] = set()
    for netlist in netlists:
        for device_class in netlist.each_device_class():
            if not isinstance(device_class, kdb.DeviceClassMOS4Transistor):
                continue
            if not device_class.has_parameter("NFIN"):
                raise LvsError(
                    f"device class '{device_class.name}' carries no NFIN "
                    "parameter; refusing a planar W/L compare of a FinFET layout"
                )
            # W is derived from NFIN for a FinFET (nfin x fin pitch) and is not
            # an independent size: only NFIN and L are compared. Clearing the
            # primary flag keeps the comparer's device ordering consistent
            # with the explicit comparison below.
            for name in ("W", "AS", "AD", "PS", "PD"):
                if device_class.has_parameter(name):
                    device_class.enable_parameter(name, False)
            device_class.equal_parameters = kdb.EqualDeviceParameters(
                device_class.parameter_id("NFIN"), 0.0, 0.0
            ) + kdb.EqualDeviceParameters(
                device_class.parameter_id("L"), L_TOLERANCE_UM, 0.0
            )
            configured.add(device_class.name)
    return sorted(configured)


def slice_spice_to_top(text: str, top: str | None) -> str:
    """Restrict a multi-cell SPICE/CDL library to ``top`` and the subcircuits
    it (transitively) names, dropping every other ``.SUBCKT`` block.

    A standard-cell library holds hundreds of cells, and reading all of them
    through the Python reader delegate costs tens of seconds per run for a
    compare that looks at one. Lines outside ``.SUBCKT``/``.ENDS`` (comments,
    ``.GLOBAL``, ...) are kept verbatim. The text is returned unchanged when
    ``top`` is absent or not defined in ``text`` (so the normal "top circuit
    not found" error path still applies), or when the blocks are not
    well-formed.
    """
    if not top:
        return text
    lines = text.splitlines(keepends=True)
    blocks: dict[str, list[str]] = {}
    order: list[tuple[str, list[str]]] = []  # (name or "", lines)
    current: list[str] | None = None
    current_name = ""
    outside: list[str] = []
    for line in lines:
        stripped = line.strip()
        upper = stripped.upper()
        if current is None:
            if upper.startswith(".SUBCKT"):
                parts = stripped.split()
                if len(parts) < 2:
                    return text
                current_name = parts[1].upper()
                current = [line]
            else:
                outside.append(line)
        else:
            current.append(line)
            if upper.startswith(".ENDS"):
                blocks[current_name] = current
                order.append((current_name, current))
                current = None
    if current is not None or top.upper() not in blocks:
        return text
    wanted: set[str] = set()
    pending = [top.upper()]
    while pending:
        name = pending.pop()
        if name in wanted:
            continue
        wanted.add(name)
        tokens = {tok.upper() for line in blocks[name][1:] for tok in line.split()}
        pending.extend(other for other in blocks if other in tokens and other != name)
    kept = [line for name, block in order if name in wanted for line in block]
    return "".join(outside + kept)


def prepare_finfet_request(
    layout_spec: Mapping[str, Any],
    reference_spec: Mapping[str, Any],
    options: Mapping[str, Any],
    engine: str,
) -> tuple[bool, dict[str, str] | None, bool]:
    """Request-time FinFET handling for ``run_lvs``: returns ``(is_finfet,
    bulk policy, normalize_stacks)``. Refuses every unsupported shape/option
    for a FinFET deck and ``finfet_bulk``/``normalize_stacks`` on a planar deck."""
    finfet = is_finfet_layout(layout_spec)
    if finfet:
        validate_finfet_request(layout_spec, reference_spec, options, engine)
    bulk = parse_finfet_bulk(options)
    if bulk is not None and not finfet:
        raise LvsError("options.finfet_bulk requires a FinFET layout.deck (e.g. asap7)")
    return finfet, bulk, parse_normalize_stacks(options, finfet)


def prepare_finfet_comparison(
    finfet: bool,
    layout_netlist: kdb.Netlist,
    reference_netlist: kdb.Netlist,
) -> None:
    """Comparison-time FinFET setup (a no-op for a planar deck): merge
    reference fingers with the extractor's combiner and configure exact
    ``NFIN`` on both sides. The opt-in bulk policy is applied earlier, before
    ``flatten_layout`` (see :func:`apply_finfet_bulk_hierarchy`)."""
    if not finfet:
        return
    combine_reference_fingers(reference_netlist)
    configure_finfet_comparison(layout_netlist, reference_netlist)


def sliced_reference_file(
    finfet: bool,
    top: str | None,
    read_path: str,
    read_text: str,
    tmp_path: str | None,
) -> tuple[str, str, str | None]:
    """For a FinFET reference, write ``read_text`` restricted to ``top`` (see
    :func:`slice_spice_to_top`) to a temporary file; otherwise return the
    inputs unchanged. Returns ``(read_path, read_text, tmp_path)``."""
    if not finfet:
        return read_path, read_text, tmp_path
    sliced = slice_spice_to_top(read_text, top)
    if sliced is read_text:
        return read_path, read_text, tmp_path
    import tempfile

    with tempfile.NamedTemporaryFile(
        mode="w", suffix=".spice", delete=False, encoding="utf-8"
    ) as tmp:
        tmp.write(sliced)
    return tmp.name, sliced, tmp.name


def reference_reader(
    finfet: bool, default_factory: Any, card_log: CardLog
) -> kdb.NetlistSpiceReader:
    """The FinFET (nfin-preserving) reader logging its cards to ``card_log``,
    else ``default_factory()``."""
    return make_finfet_reference_reader(card_log) if finfet else default_factory()
