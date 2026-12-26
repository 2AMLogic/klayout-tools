"""Request validation and ``subckt-call`` reference conversion for the
``klayout-runset`` LVS engine (issue #4805).

Split out of ``lvs_runset`` to keep that module under its file-size ceiling.
``lvs_runset`` imports this lazily (it needs ``RUNSET_ENGINE`` back)."""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from ._c_stdout import read_netlist
from .lvs_base import LvsError
from .lvs_runset_dropped_cards import ReferenceFilter, reference_filter
from .lvs_runset_ideal_passives import bind_ideal_passives
from .lvs_runset_label_scope import refuse_unsupported_scope
from .lvs_runset_net_ties import NetTies, refuse_unsupported_fields, request_net_ties
from .lvs_runset_passthrough import Passthrough
from .lvs_runset_sg13g2_cards import PASSIVE_CARD_SHAPES, sg13g2_model_name
from .lvs_runset_top import (
    prepare_reference_top,
    rename_top_subckt,
    resolve_relative_includes,
)
from .lvs_source_cards import filter_source_cards, parse_source_cards

if TYPE_CHECKING:
    import klayout.db as kdb

#: ``reference.form`` values the runset engine accepts.
_RUNSET_REFERENCE_FORMS = ("plain-element", "subckt-call")


def refuse_unsupported(
    request: dict[str, Any], layout_spec: dict[str, Any], ref_spec: dict[str, Any]
) -> None:
    from .lvs_runset import RUNSET_ENGINE

    refuse_unsupported_fields(request, RUNSET_ENGINE)
    # Only subckt-call conversion consumes deck and device_map.
    ref_form = ref_spec.get("form", "plain-element")
    if ref_form not in _RUNSET_REFERENCE_FORMS:
        raise LvsError(
            f"reference.form {ref_form!r} is not supported by engine "
            f"'{RUNSET_ENGINE}' (supported: "
            f"{', '.join(repr(f) for f in _RUNSET_REFERENCE_FORMS)})"
        )
    ref_allowed = ["netlist", "top", "form", "source_cards", "ideal_passives"]
    if ref_form == "subckt-call":
        ref_allowed.extend(("deck", "device_map"))
    if "device_map" in ref_spec and not isinstance(ref_spec["device_map"], dict):
        raise LvsError("request.reference.device_map must be a JSON object")
    # Issue #9316: "open" only on this engine; a malformed policy fails here too.
    parse_source_cards(ref_spec.get("source_cards"), ref_form, RUNSET_ENGINE)
    for side, spec, allowed, why in (
        (
            "layout",
            layout_spec,
            ("file", "top", "abstract_cells", "label_scope"),
            "the runset does its own extraction",
        ),
        (
            "reference",
            ref_spec,
            ref_allowed,
            "the reference must be a SPICE netlist in the runset's own dialect, "
            'or reference.form "subckt-call" to convert one',
        ),
    ):
        extra = [k for k in spec if k not in allowed]
        if extra:
            raise LvsError(
                f"{side}.{extra[0]} is not supported by engine '{RUNSET_ENGINE}' "
                f"({why}; only {side}.{', '.join(allowed)} apply)"
            )
    refuse_unsupported_scope(layout_spec)  # issue #10608
    if "file" not in layout_spec:
        raise LvsError(
            f"engine '{RUNSET_ENGINE}' requires layout.file (a GDS/OASIS stream)"
        )
    if "netlist" not in ref_spec:
        raise LvsError(f"engine '{RUNSET_ENGINE}' requires reference.netlist")


def _drop_capacitor_placeholder(text: str, placeholder_classes: dict[str, str]) -> str:
    """Remove the positional ``0`` value from converted capacitor cards.

    The ``"klayout"`` engine ignores the placeholder, but a PDK runset's own
    SPICE reader takes it literally: against the real sky130 ``sky130.lvs`` the
    card ``C1 a b 0 <model> A= P=`` reads ``0`` as an extra net and drops
    ``A``/``P`` (live-verified, issue #4817), while ``C1 a b <model> A= P=``
    compares ``match``."""
    classes = {
        name.lower()
        for name, kind in placeholder_classes.items()
        if kind == "capacitor"
    }
    if not classes:
        return text
    lines = []
    for line in text.split("\n"):
        tokens = line.split()
        if (
            len(tokens) > 4
            and tokens[0][:1] in "Cc"
            and tokens[3] == "0"
            and tokens[4].lower() in classes
        ):
            line = " ".join(tokens[:3] + tokens[4:])
        lines.append(line)
    return "\n".join(lines)


_SG13G2_RF_CARDS = {"INDUCTOR", "SG13_HV_SVARICAP"}


def _sg13g2_reference_cards(
    text: str, source: str, binding: Any, explicit: frozenset[str]
) -> tuple[str, set[int]]:
    """Write native element cards and preserve hierarchical or unresolved X calls
    and the ``M``/``C``/``R`` cards already native in the source."""
    from ._spice_text import fold_spice_continuations
    from .lvs_runset_sg13g2_cards import (
        native_card,
        native_primitive_names,
        native_source_cards,
        rf_card,
    )
    from .netlist_normalize import binding_known, split_params, tokenize
    from .netlist_normalize_scan import recovery_subckt_names

    primitives = _SG13G2_RF_CARDS | native_primitive_names()
    defined = recovery_subckt_names(text, source, primitives)
    lines = fold_spice_continuations(text.split("\n"))
    kept: set[int] = set()
    enclosing = ""
    for i, line in enumerate(lines):
        head = line.lstrip().split(None, 2)
        if not head:
            continue
        if head[0].lower() == ".subckt" and len(head) > 1:
            enclosing = head[1].upper()
        elif head[0].lower() == ".ends":
            enclosing = ""
        elif head[0][:1].lower() == "x":
            # The CDL pin/model separator is not a terminal of the native card.
            tokens = [token for token in tokenize(line) if token != "/"]
            positional, params = split_params(tokens[1:])
            name = positional[-1] if positional else ""
            model = name.upper()
            if model not in primitives or name in explicit:
                continue
            if model in _SG13G2_RF_CARDS and binding_known(name, binding):
                continue
            # A fixture may name its top after the primitive it contains.
            # Keep hierarchy and calls with a native-only backslash separator.
            if (model in defined and model != enclosing) or "\\" in positional:
                kept.add(i)
                continue
            card = (
                rf_card(tokens, positional)
                if model in _SG13G2_RF_CARDS
                else native_card(tokens, positional, params)
            )
            if card is not None:
                lines[i] = card
            # The card or the unconverted call is kept as written (#8981).
            kept.add(i)
    return "\n".join(lines), kept | native_source_cards(lines, explicit)


def _protect_passthrough_calls(
    text: str,
    passthrough: set[str],
    deck: str | None,
    device_map: Any,
    *,
    sg13g2_reference: str | None = None,
) -> tuple[str, dict[str, str], Passthrough]:
    """Issue #5402: hide ``X`` cards that call a ``passthrough`` subcircuit
    no curated/``device_map`` binding claims (curated wins) behind comment
    markers, so the conversion leaves them for the runset's own reader."""
    from .netlist_normalize import (
        binding_known,
        build_subckt_map,
        split_params,
        tokenize,
    )

    binding, explicit = build_subckt_map(deck, device_map)
    kept: set[int] = set()
    if sg13g2_reference is not None:
        text, kept = _sg13g2_reference_cards(text, sg13g2_reference, binding, explicit)
    saved: dict[str, str] = {}
    callees: list[str] = []
    lines = text.split("\n")
    for i, line in enumerate(lines):
        # A kept call or a written card is hidden alike and restored afterwards.
        if i not in kept:
            if line.strip()[:1] not in ("X", "x"):
                continue
            positional, _ = split_params(tokenize(line)[1:])
            name = positional[-1] if positional else ""
            if name.upper() not in passthrough or binding_known(name, binding):
                continue
            callees.append(name)
        marker = f"* __klt_passthrough_{i}__"
        saved[marker] = line
        lines[i] = marker
    return "\n".join(lines), saved, Passthrough(sorted(set(callees)), len(callees))


def prepare_reference(
    reference: str, request: dict[str, Any], work_dir: str, deck_file: str
) -> tuple[str, str | None, str | None, Passthrough, ReferenceFilter, NetTies]:
    """Prepared path, scan top, source top, DEVICE_LIST passthrough, the card
    filter (source cards removed and ideal passives dropped), and the applied
    net ties."""
    from .lvs_runset import RUNSET_ENGINE
    from .lvs_runset_census import _deck_device_list
    from .netlist_normalize import NormalizeError, convert_reference_netlist

    ref_spec = request["reference"]
    layout_top = request["layout"].get("top")
    ref_top = ref_spec.get("top")
    subckt_call = ref_spec.get("form", "plain-element") == "subckt-call"
    try:
        with open(reference, encoding="utf-8", errors="replace") as handle:
            raw_text = handle.read()
    except OSError as exc:
        raise LvsError(
            f"could not read reference netlist '{reference}': {exc}"
        ) from exc
    source_cards = filter_source_cards(raw_text, ref_spec, reference, RUNSET_ENGINE)
    # Bind or drop first so net ties see a binding's substrate node.
    ideal = bind_ideal_passives(source_cards.text, request, reference, deck_file)
    filtered = reference_filter(source_cards, ideal.dropped)
    net_ties = request_net_ties(ideal.text, request, reference)
    text, effective_top, source_top, _ = prepare_reference_top(
        net_ties.text, layout_top=layout_top, ref_top=ref_top
    )
    rename = bool(layout_top and effective_top and layout_top != effective_top)
    scan_top = source_top and (layout_top or effective_top)
    passthrough = Passthrough([], 0)
    if not subckt_call and not rename and text == raw_text:
        return reference, scan_top, source_top, passthrough, filtered, net_ties
    # The converted copy lives in work_dir: keep relative .include paths valid.
    text = resolve_relative_includes(text, os.path.dirname(os.path.abspath(reference)))
    converted = text
    if subckt_call:
        deck, device_map = ref_spec.get("deck"), ref_spec.get("device_map")
        text, saved, passthrough = _protect_passthrough_calls(
            text,
            _deck_device_list(deck_file),
            deck,
            device_map,
            sg13g2_reference=reference if is_sg13g2_runset(deck_file) else None,
        )
        try:
            result = convert_reference_netlist(text, deck=deck, device_map=device_map)
            converted = _drop_capacitor_placeholder(
                result.text, result.placeholder_value_classes
            )
            for marker, original in saved.items():
                converted = converted.replace(marker, original)
        except NormalizeError as exc:
            raise LvsError(
                f"could not convert subckt-call reference netlist '{reference}' to "
                f"plain-element form: {exc}"
            ) from exc
    if rename:
        assert effective_top is not None and layout_top is not None
        # The runset pairs tops by name: give the reference top the layout's.
        converted = rename_top_subckt(converted, effective_top, layout_top)
    out = os.path.join(work_dir, "reference_converted.sp")
    with open(out, "w", encoding="utf-8") as handle:
        handle.write(converted)
    return out, scan_top, source_top, passthrough, filtered, net_ties


def convert_reference(
    reference: str, request: dict[str, Any], work_dir: str, deck_file: str
) -> str:
    """Write the prepared/converted ``reference`` into ``work_dir`` when needed
    and return its path (``reference`` itself when unchanged)."""
    return prepare_reference(reference, request, work_dir, deck_file)[0]


def is_sg13g2_runset(deck_file: str) -> bool:
    """Whether ``deck_file`` is IHP's ``sg13g2.lvs`` or ``sg13cmos5l.lvs``."""
    return os.path.basename(deck_file) in ("sg13g2.lvs", "sg13cmos5l.lvs")


def reference_spice_reader(deck_file: str | None, card_names: bool = False) -> Any:
    """Use the SG13G2-family reader for its census and unresolved-call scan.
    All other decks use the plain SPICE reader, whatever ``card_names``."""
    import klayout.db as kdb

    if deck_file and is_sg13g2_runset(deck_file):
        return tolerant_spice_reader(card_names)
    return kdb.NetlistSpiceReader()


_VALUE_ELEMENTS = ("C", "R", "L")
_CDL_SUBSTRATE = re.compile(r"(?<!\S)\$?SUB\s*=\s*", re.IGNORECASE)


def _sg13g2_card_fields(
    reader: kdb.NetlistSpiceReaderDelegate, s: str, element: str
) -> tuple[str, kdb.ParseElementComponentsData]:
    """Apply IHP's resistor field separator after identifying a poly model."""
    parts = reader.parse_element_components(s, reader.variables())
    if element == "R" and "\\" in parts.strings:
        model = sg13g2_model_name(parts.strings[-1], element)
        if PASSIVE_CARD_SHAPES.get(model) == ("R", 3):
            s = re.sub(r"\s+\\\s+", " ", s)
            parts = reader.parse_element_components(s, reader.variables())
    return s, parts


def _restore_poly_card(
    reader: kdb.NetlistSpiceReaderDelegate, s: str, card: kdb.ParseElementData
) -> None:
    """Keep KLayout's parsed resistance and recover the IHP model and substrate."""
    model = sg13g2_model_name(card.model_name, "R")
    if PASSIVE_CARD_SHAPES.get(model) != ("R", 3):
        return
    card.model_name = model
    if (
        len(card.net_names) == 2
        and {"$SUB", "SUB"}.intersection(card.parameters)
        and (substrate := _CDL_SUBSTRATE.search(s))
    ):
        # Read the RHS as a net token so e.g. 007 keeps its spelling.
        tail = reader.parse_element_components(s[substrate.end() :], reader.variables())
        card.net_names = [*card.net_names, tail.strings[0]]


def _create_generic_device(
    circuit: Any,
    name: str,
    model: str,
    nets: Sequence[Any],
    registry: dict[str, Any],
) -> None:
    """Add ``name`` to ``circuit`` as a device of a class named ``model`` with
    one terminal per net: the shape KLayout's own ``C``/``R``/``L`` handler
    refuses (a three-net ``L``, a four-net ``C``). One class object per
    ``model`` (``registry``); a card with another net count than the class's
    first card raises, so the reference stays unreadable rather than guessed."""
    import klayout.db as kdb

    from .netlist_class_registry import shared_device_class

    def make_class() -> kdb.DeviceClass:
        device_class = kdb.DeviceClass()
        device_class.name = model
        for i in range(len(nets)):
            device_class.add_terminal(
                kdb.DeviceTerminalDefinition(f"T{i + 1}", f"Terminal {i + 1}")
            )
        return device_class

    device_class = shared_device_class(circuit.netlist(), model, make_class, registry)
    terminals = device_class.terminal_definitions()
    if len(terminals) != len(nets):
        raise RuntimeError(
            f"'{model}' is used with {len(nets)} nets after a "
            f"{len(terminals)}-net card of the same class"
        )
    device = circuit.create_device(device_class, name)
    for net, terminal in zip(nets, terminals, strict=True):
        device.connect_terminal(terminal.name, net)


def tolerant_spice_reader(card_names: bool = False) -> Any:
    """A ``NetlistSpiceReader`` that keeps the valueless ``R``/``C``/``L``
    cards ``sg13g2.lvs``'s own reader keeps (issue #7855).

    Read model-last terminals as net names, including numeric substrates.
    Valued poly resistors take their substrate from the CDL SUB parameter.
    Other valueless cards use the deck's stand-in value. RF inductor and
    varactor cards that KLayout still refuses use a generic device class, as
    do the native three-terminal ESD clamp ``D`` cards (issue #9814).

    ``card_names`` names each device after its whole card (``M1``, not ``1``),
    for the source census (issue #11168)."""
    import klayout.db as kdb

    from .lvs_runset_sg13g2_cards import stand_in_card, with_card_names, with_esd_clamps

    registry: dict[str, kdb.DeviceClass] = {}

    class _Delegate(kdb.NetlistSpiceReaderDelegate):
        def parse_element(self, s: str, element: str) -> Any:
            # IHP CDL permits a standalone slash between the pins and model.
            s = re.sub(r"\s+/\s+", " ", s)
            if element not in _VALUE_ELEMENTS:
                return super().parse_element(s, element)
            s, parts = _sg13g2_card_fields(self, s, element)
            if parts.strings:
                *nets, model = parts.strings
                model = sg13g2_model_name(model, element)
                params = parts.parameters
                value = params.get(element, 0.0)
                # CDL can put a resistance in the third field. Let KLayout
                # parse that value before connecting a named substrate below.
                if (
                    PASSIVE_CARD_SHAPES.get(model) == (element, len(nets))
                    and not {"$SUB", "SUB", "MODEL"}.intersection(params)
                    and isinstance(value, (int, float))
                ):
                    card = kdb.ParseElementData()
                    card.net_names, card.model_name = nets, model
                    card.parameters, card.value = params, value
                    return card
            try:
                card = super().parse_element(s, element)
            except RuntimeError:
                card = super().parse_element(*stand_in_card(s, element))

            if element == "R":
                _restore_poly_card(self, s, card)
            return card

        def element(
            self,
            circuit: kdb.Circuit,
            element: str,
            name: str,
            model: str,
            value: float,
            nets: Sequence[kdb.Net],
            params: dict,
        ) -> bool:
            try:
                return super().element(
                    circuit, element, name, model, value, nets, params
                )
            except RuntimeError:
                if element not in _VALUE_ELEMENTS or not model:
                    raise
            _create_generic_device(circuit, name, model, nets, registry)
            return True

    clamps = with_esd_clamps(_Delegate, _create_generic_device, registry)
    delegate = with_card_names(clamps) if card_names else clamps
    return kdb.NetlistSpiceReader(delegate())


def _converted_call_names(declared: dict[str, Any], deck_file: str) -> set[str]:
    """Upper-cased callees the runset's own reader is known to turn into
    devices, which the unresolved-call scan therefore must not report: the
    classes either side declares plus the deck's ``DEVICE_LIST``.

    The IHP readers convert no ``X`` card (issues #7836, #9437): declaring a
    class cannot prove a call to it survived, so nothing is exempt."""
    if is_sg13g2_runset(deck_file):
        return set()
    from .lvs_runset_census import _deck_device_list

    return {
        str(n).upper() for side in declared.values() for n in side or []
    } | _deck_device_list(deck_file)


def _unresolved_reference_calls(
    reference_path: str,
    top: str | None,
    declared: dict[str, Any],
    deck_file: str,
    find_unresolved: Callable[..., list[dict[str, Any]]],
) -> list[dict[str, Any]]:
    """Issue #4519: ``reference.unresolved_subckt_call`` findings for ``X``
    calls the runset neither converted nor could resolve.

    The reference is re-read with the plain SPICE reader (hierarchy intact);
    for ``sg13g2.lvs`` one that also keeps the valueless native ``R``/``C``/
    ``L`` cards the runset's own reader keeps (:func:`reference_spice_reader`,
    issue #7855: a raise on one used to hide every unresolved call in the
    file). A callee the runset itself converts
    (:func:`_converted_call_names`: its ``declared`` device classes plus the
    deck's ``DEVICE_LIST``) is not reported. ``[]`` when the reference cannot
    be re-read: the runset's own verdict stands."""
    import klayout.db as kdb

    netlist = kdb.Netlist()
    try:
        read_netlist(netlist, reference_path, reference_spice_reader(deck_file))
    except Exception:
        return []
    return find_unresolved(
        netlist,
        _converted_call_names(declared, deck_file),
        form="spice",
        top=top,
        reference_path=reference_path,
    )
