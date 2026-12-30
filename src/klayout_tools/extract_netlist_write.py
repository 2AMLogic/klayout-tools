"""``klt extract`` flat netlist-write block (issue #5196, stage 6).

Moved verbatim out of ``run_extract``: writer/delegate construction, the
netlist description header, ``netlist.write`` (with scratch-dir cleanup on
failure), narrow-width substitution notes, pin ties and the hash/finish step.
Returns the reported path, digest, pin ties and rename maps for the written deck.

The writer appends its diagnostics to the supplied ``warnings`` list. Every
persistent deck is screened for case-equivalent node names before it is opened
on the writer's own spellings (#9279, #9311; a parasitic deck's card names too,
#7091) -- read by :mod:`klayout_tools.extract_netlist_spellings`, never
re-derived. Given a ``parasitics_report``,
:mod:`klayout_tools.extract_deck_net_names` re-spells the report's nets to the
deck's nodes from those tokens (#9314).
"""

from __future__ import annotations

import re
import shutil
from collections.abc import Callable, Mapping, Sequence, Set
from dataclasses import replace
from typing import Any

from .extract_base import (
    ExtractError,
    _parasitic_model_header_comment,
    spice_safe_net_name,
)
from .extract_detect_block import refuse_case_equivalent_nodes, refuse_case_fold_cards
from .extract_netlist_target import OutputPathError, _finish_netlist_write
from .extract_port_labels import append_spice_port_labels, selected_port_labels
from .extract_substrate_global import (
    GlobalPortRenames,
    global_substrate_nets,
    tied_pin_ports,
    unshadow_global_ports_in_file,
)
from .extract_top_cell_pins import spice_net_aliases, spice_port_names
from .pdk_models import create_model_binding_delegate
from .spice_safe_names import (
    SafeSpiceRenames,
    apply_name_map,
    build_name_map,
)

#: KLayout's stock ``NetlistSpiceWriter`` (``use_net_names`` on; reported on
#: 0.30.12, reproduced on 0.30.10, issue #6732) throws from inside ``Netlist.write`` --
#: before it calls any delegate hook, so no delegate can intercept it -- for a
#: net whose name *starts with* lowercase ``nc_`` unless the rest is a number
#: (``nc_a``, ``nc_ab``, ``nc_a,vss`` fail; ``nc_1``, ``NC_a``, ``nca``,
#: ``a_nc`` and ``vss,nc_a`` write fine). Only net names are scanned: a pin or
#: circuit named ``nc_a`` is accepted.
_NC_NET_PREFIX = "nc_"
_NC_WRITE_ERROR = "Unexpected text after numeric value"

#: Stem of the placeholder that stands in for ``nc_`` while the writer runs.
_NC_PLACEHOLDER_STEM = "klt_nc"


def _nc_prefixed_nets(netlist: Any) -> list[Any]:
    return [
        net
        for circuit in netlist.each_circuit()
        for net in circuit.each_net()
        if net.name.startswith(_NC_NET_PREFIX)
    ]


def _unused_placeholder_prefix(netlist: Any) -> str:
    """A ``klt_nc<n>_`` prefix no existing name in ``netlist`` starts with.

    The restore rewrites *every* token that starts with the prefix, so a net,
    pin, circuit, device or device-class name that already did would be
    corrupted along with the placeholders."""
    names = [
        name.casefold()
        for name in (
            *(cls.name for cls in netlist.each_device_class()),
            *(
                name
                for circuit in netlist.each_circuit()
                for name in (
                    circuit.name,
                    *(net.name for net in circuit.each_net()),
                    *(pin.name() for pin in circuit.each_pin()),
                    *(device.expanded_name() for device in circuit.each_device()),
                )
            ),
        )
        if name
    ]
    index = 0
    while any(name.startswith(f"{_NC_PLACEHOLDER_STEM}{index}_") for name in names):
        index += 1
    return f"{_NC_PLACEHOLDER_STEM}{index}_"


def _restore_nc_prefix(netlist_path: str, placeholder: str) -> None:
    """Rewrite the placeholder back to ``nc_`` in the written SPICE.

    Only the *prefix* was swapped, so the writer has already applied its own
    escaping to the rest of the name (``nc_a-b`` is spelled ``nc_a\\x2db``
    exactly as ``nc-a`` would be). A placeholder the pattern cannot reach (not
    at the start of a token) is an error, never a silently corrupted deck."""
    with open(netlist_path, encoding="utf-8", newline="") as handle:
        text = handle.read()
    restored = re.sub(rf"(?<!\S){re.escape(placeholder)}", _NC_NET_PREFIX, text)
    if placeholder in restored:
        raise RuntimeError(
            f"internal net-name placeholder '{placeholder}' remained in the "
            "written netlist after restoring net names that start with "
            f"'{_NC_NET_PREFIX}'"
        )
    with open(netlist_path, "w", encoding="utf-8", newline="") as handle:
        handle.write(restored)


def write_spice_netlist(
    netlist: Any,
    netlist_path: str,
    writer: Any,
    description: str,
    *,
    aliases: list[tuple[Any, str]] | None = None,
    top_pin_names: bool = False,
) -> None:
    with spice_port_names(netlist, aliases=aliases, top_pin_names=top_pin_names):
        _write_nc_safe_netlist(netlist, netlist_path, writer, description)


def _write_nc_safe_netlist(
    netlist: Any, netlist_path: str, writer: Any, description: str
) -> None:
    """``netlist.write(netlist_path, writer, description)``, tolerating the
    stock writer's rejection of a net name starting with lowercase ``nc_``
    (issue #6732).

    The plain write is tried first, so every netlist that wrote before is
    written exactly as before. Only that one confirmed error -- with a net
    whose name starts with ``nc_`` present -- takes the fallback: those nets are
    renamed to an unused placeholder prefix, written, and the placeholder is put
    back in the written text. The real net names are restored in ``netlist``
    whether or not the write succeeds, so the report and every later pass still
    see the layout's own label. Any other write error propagates unchanged."""
    try:
        netlist.write(netlist_path, writer, description)
        return
    except Exception as exc:
        nc_nets = _nc_prefixed_nets(netlist)
        if _NC_WRITE_ERROR not in str(exc) or not nc_nets:
            raise

    placeholder = _unused_placeholder_prefix(netlist)
    originals = [(net, net.name) for net in nc_nets]
    for net, name in originals:
        net.name = placeholder + name[len(_NC_NET_PREFIX) :]
    try:
        netlist.write(netlist_path, writer, description)
    finally:
        for net, name in originals:
            net.name = name
    _restore_nc_prefix(netlist_path, placeholder)


def netlist_deck_description(deck_name: Any, coefficient_file: Any) -> str:
    """The written deck's first line: the invocation that produced it (issue
    #11236 names a ``--parasitics-file`` deck-less run by its file, since no
    ``--deck`` was given)."""
    parts = ["extracted by klt extract"]
    if deck_name is not None:
        parts.append(f"--deck {deck_name}")
    if coefficient_file is not None:
        # The file's basename, never its path: the header is inside the
        # bytes `netlist_sha256` covers, and a host path would make the same
        # extraction hash differently in every checkout. The digest on the
        # next line is what identifies the coefficients.
        parts.append(f"--parasitics-file {coefficient_file.comment_name}")
    return " ".join(parts)


def write_flat_netlist(
    *,
    kdb: Any,
    netlist: Any,
    circuit: Any,
    deck_name: Any,
    model_bindings: Any,
    substrate_tied_nets: Any,
    parasitics_report: Any,
    substrate_tie_requested: Any,
    fixed_value_capacitor_note: Any,
    physical_nets: Any,
    netlist_path: Any,
    scratch_dir: Any,
    pin_renames: Any,
    warnings: Any,
    pin_order: Any = (),
    nwell_body_binding_lines: list[str] | None = None,
    safe_spice_names: bool = False,
    coefficient_file: Any = None,
) -> tuple[Any, Any, Any, SafeSpiceRenames | None, GlobalPortRenames]:
    """Write the deck and return ``(reported_netlist_path, netlist_sha256,
    pin_ties, safe_spice_renames, global_port_renames)``. ``safe_spice_renames``
    is ``None`` unless ``safe_spice_names`` was given (issue #9207).
    ``physical_nets`` is the pre-injection ``nets[]``.

    ``coefficient_file`` (issue #11236) is the loaded ``--parasitics-file``,
    whose path and digest the header names so the written R/C cards trace
    back to their coefficients; ``None`` writes the header as before."""

    # Issue #2761: a FinFET deck gets its own card writer (`L`/`W`/`NFIN`,
    # the PDK reference CDL's parameter set); every other deck keeps the
    # model-binding delegate exactly as before.
    from .extract_netlist_spellings import written_node_spellings
    from .extract_pin_order import _apply_pin_order_to_spice
    from .extract_progress import stage

    pin_ties = (pin_renames or {}).get("ties") or []
    # Issue #11838: `.GLOBAL` only for a tied substrate net that is no port.
    global_nets = global_substrate_nets(
        substrate_tied_nets, circuit, tied_pin_ports(pin_renames)
    )
    # The model-binding delegate records any narrow-width fallback
    # substitution it makes (issue #4575); keep a handle to surface it below.
    model_delegates: list[Any] = []
    writer = kdb.NetlistSpiceWriter(
        _spice_writer_delegate_for(
            deck_name,
            _model_delegate_factory(model_bindings, global_nets, model_delegates),
            global_nets,
        )
    )
    writer.use_net_names = True
    netlist_description = netlist_deck_description(deck_name, coefficient_file)
    # Issue #8319: per-(master, pin) provenance a two-step `klt lvs` reads to
    # trust exactly the n-well body pins this extraction bound.
    netlist_description += "".join(
        "\n* " + line for line in nwell_body_binding_lines or ()
    )
    if coefficient_file is not None:
        netlist_description += (
            "\n* parasitic coefficients from --parasitics-file "
            f"{coefficient_file.comment_name} (sha256 {coefficient_file.sha256})"
        )
    if parasitics_report is not None:
        netlist_description += "\n" + _parasitic_model_header_comment(
            substrate_tie_requested
        )
        netlist_description += "".join(
            "\n* " + note for note in fixed_value_capacitor_note
        )
    tied_ports = (
        {pin for tie in pin_ties for pin in tie["tied_pins"]}
        if safe_spice_names
        else set()
    )
    aliases = spice_net_aliases(
        netlist, all_duplicates=safe_spice_names, reserved_ports=tied_ports
    )
    net_map = (
        _safe_spice_net_map(netlist, aliases, tied_ports) if safe_spice_names else None
    )
    # Screen a persistent deck before its path is opened, on the node spellings
    # it will carry (#9279, #9311) and, for parasitics, the card names (#7091).
    if scratch_dir is None:
        with spice_port_names(netlist, aliases=aliases):
            spellings = written_node_spellings(
                netlist,
                top_name=None if circuit is None else circuit.name,
                tie_pins=[pin for tie in pin_ties for pin in tie["tied_pins"]],
                net_map=net_map,
            )
        refuse_case_equivalent_nodes(spellings.values())
        if parasitics_report is not None:
            refuse_case_fold_cards(physical_nets)
    deck_names = None
    if parasitics_report is not None and parasitics_report["nets"]:
        # Issue #9314: the report names its nets as the deck does (`NAME`,
        # `NAME$1`, ...). Probed before the deck is opened, so a failure
        # leaves no output file; resolved once --safe-spice-names has run.
        from .extract_deck_net_names import deck_net_spellings

        deck_names = deck_net_spellings(netlist, circuit, aliases)
    try:
        with stage("netlist_write"):
            write_spice_netlist(
                netlist, netlist_path, writer, netlist_description, aliases=aliases
            )
    except Exception as exc:
        if scratch_dir is not None:
            shutil.rmtree(scratch_dir, ignore_errors=True)
        raise OutputPathError(
            f"could not write netlist '{netlist_path}': {exc}", netlist_path, str(exc)
        ) from exc

    warnings.extend(_substitution_notes(model_delegates))

    _apply_pin_ties_if_circuit(netlist_path, circuit, pin_ties)

    # Issue #5255: `--pins` order defines the top `.SUBCKT` pin order.
    pin_permutation = (
        _apply_pin_order_to_spice(netlist_path, circuit.name, pin_order)
        if circuit is not None
        else None
    )

    # Issue #9207: strictly last, after every other post-pass (pin ties, pin
    # order) and before the hash, so `netlist_sha256` covers the renamed deck.
    safe_spice_renames = (
        _apply_safe_spice_names(netlist_path, netlist, circuit, aliases, net_map)
        if net_map is not None
        else None
    )
    # Issue #11838: a child or stub port must not be spelled like a global.
    global_port_renames = unshadow_global_ports_in_file(netlist_path)

    if circuit is not None and (labels := selected_port_labels(circuit)):
        append_spice_port_labels(
            netlist_path,
            circuit.name,
            labels,
            pin_permutation,
            [pin for tie in pin_ties for pin in tie["tied_pins"]],
        )

    if deck_names is not None:
        from .extract_deck_net_names import resolve_deck_net_names

        resolve_deck_net_names(deck_names, safe_spice_renames, parasitics_report)

    with stage("netlist_hash"):
        reported_netlist_path, netlist_sha256 = _finish_netlist_write(
            netlist_path, scratch_dir
        )
    return (
        reported_netlist_path,
        netlist_sha256,
        pin_ties,
        safe_spice_renames,
        global_port_renames,
    )


def _safe_spice_net_map(
    netlist: Any,
    aliases: list[tuple[Any, str]],
    tied_ports: Set[str],
) -> dict[str, str]:
    """Allocate safe spellings for all physical nodes and added tie ports together."""
    names = {
        spice_safe_net_name(net.expanded_name())
        for circuit in netlist.each_circuit()
        for net in circuit.each_net()
    }
    names.update(tied_ports)
    names.update(spice_safe_net_name(alias) for _, alias in aliases)
    return build_name_map(names)


def _apply_safe_spice_names(
    netlist_path: str,
    netlist: Any,
    top: Any,
    aliases: list[tuple[Any, str]],
    net_map: Mapping[str, str],
) -> SafeSpiceRenames:
    circuit_names = [circuit.name for circuit in netlist.each_circuit()]
    with open(netlist_path, encoding="utf-8", newline="") as handle:
        text = handle.read()
    renamed, renames = apply_name_map(text, net_map, circuit_names=circuit_names)
    with open(netlist_path, "w", encoding="utf-8", newline="") as handle:
        handle.write(renamed)
    return replace(
        renames,
        top_net_aliases={
            (
                net.cluster_id,
                spice_safe_net_name(net.expanded_name()),
            ): spice_safe_net_name(alias)
            for net, alias in aliases
            if net.circuit() == top
        },
    )


#: Resistance of the ties ``--tie-declared-pins`` writes (issue #4383): a
#: micro-ohm rather than a literal ``0``, which ngspice warns about and clamps.
PIN_TIE_RESISTANCE = "1u"


def _apply_pin_ties_if_circuit(
    netlist_path: str, circuit: Any, ties: Sequence[Mapping[str, Any]]
) -> None:
    """Issue #4383: :func:`_apply_pin_ties_to_spice` on the extracted top
    circuit; a device-free layout has none (and no ``.SUBCKT``), so skip."""
    if circuit is not None:
        _apply_pin_ties_to_spice(netlist_path, circuit.name, ties)


def _apply_pin_ties_to_spice(
    netlist_path: str, top_name: str, ties: Sequence[Mapping[str, Any]]
) -> None:
    """Issue #4383: rewrite the written deck so ``top_name``'s ``.SUBCKT``
    header also lists every tied declared pin (appended after the existing
    ports, in tie order) and the body gains one ``Rtie_<pin> <pin> <canonical>
    1u`` per tied pin, just before the matching ``.ENDS``."""
    if not ties:
        return
    with open(netlist_path, encoding="utf-8") as handle:
        lines = handle.read().split("\n")
    header_re = re.compile(rf"^\.subckt\s+{re.escape(top_name)}(\s|$)", re.IGNORECASE)
    start = next((i for i, line in enumerate(lines) if header_re.match(line)), None)
    if start is None:
        raise ExtractError(
            f"--tie-declared-pins: no `.SUBCKT {top_name}` header in '{netlist_path}'"
        )
    last_header = start
    while last_header + 1 < len(lines) and lines[last_header + 1].startswith("+"):
        last_header += 1
    end = next(
        (
            i
            for i in range(last_header + 1, len(lines))
            if lines[i].lower().startswith(".ends")
        ),
        None,
    )
    if end is None:
        raise ExtractError(f"--tie-declared-pins: no `.ENDS` in '{netlist_path}'")
    extra = [pin for tie in ties for pin in tie["tied_pins"]]
    cards = [
        f"Rtie_{pin} {pin} {tie['pin']} {PIN_TIE_RESISTANCE}"
        for tie in ties
        for pin in tie["tied_pins"]
    ]
    lines[last_header] += " " + " ".join(extra)
    lines[end:end] = cards
    with open(netlist_path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines))


def _spice_writer_delegate_for(
    deck_name: Any, fallback: Callable[[], Any], global_nets: Sequence[str]
) -> Any:
    """The SPICE writer delegate for ``deck_name``: a FinFET-card writer for a
    FinFET deck (no ``--pdk`` binding applies to one), which writes the
    ``.GLOBAL`` card itself (issue #11838), else ``fallback()`` -- the planar
    model-binding delegate."""
    from .extract_finfet import finfet_card, is_finfet_deck_name

    if not is_finfet_deck_name(deck_name):
        return fallback()
    import klayout.db as kdb

    class _FinFETSpiceWriterDelegate(kdb.NetlistSpiceWriterDelegate):
        def write_header(self) -> None:
            if global_nets:
                self.emit_line(".GLOBAL " + " ".join(global_nets))

        def write_device(self, device: kdb.Device) -> None:
            card = finfet_card(device, self.format_name, self.net_to_string)
            if card is None:
                super().write_device(device)
            else:
                self.emit_line(card)

    return _FinFETSpiceWriterDelegate()


def _model_delegate_factory(
    model_bindings: Any, global_nets: Any, sink: list[Any]
) -> Callable[[], Any]:
    """Factory building the model-binding delegate and recording it in ``sink``."""

    def make() -> Any:
        delegate = create_model_binding_delegate(
            model_bindings if model_bindings is not None else {},
            global_nets=global_nets,
        )
        sink.append(delegate)
        return delegate

    return make


def _substitution_notes(delegates: list[Any]) -> list[str]:
    """Narrow-width fallback notes (issue #4575) recorded by ``delegates``."""
    return [n for d in delegates for n in getattr(d, "substitution_notes", ())]
