"""``klt extract`` flat netlist-write block (issue #5196, stage 6).

Moved verbatim out of ``run_extract``: writer/delegate construction, the
netlist description header, ``netlist.write`` (with scratch-dir cleanup on
failure), narrow-width substitution notes, pin ties and the hash/finish step.
Returns ``(reported_netlist_path, netlist_sha256, pin_ties, safe_spice_renames)``
-- the last ``None`` unless ``--safe-spice-names`` (issue #9207) renamed the deck.

The writer appends its diagnostics to the supplied ``warnings`` list. Every
persistent deck is screened for case-equivalent node names before it is opened
on the writer's own spellings (#9279, #9311; a parasitic deck's card names too,
#7091). Given a ``parasitics_report``, :mod:`klayout_tools.extract_deck_net_names`
re-spells the report's nets to the deck's nodes from tokens probed beforehand (#9314).
"""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from collections.abc import Callable, Mapping, Sequence, Set
from dataclasses import replace
from typing import Any

from .extract_base import (
    ExtractError,
    _parasitic_model_header_comment,
    spice_safe_net_name,
)
from .extract_detect_block import refuse_case_equivalent_nodes, refuse_case_fold_cards
from .extract_netlist_target import _finish_netlist_write
from .extract_top_cell_pins import spice_net_aliases, spice_port_names
from .pdk_models import create_model_binding_delegate
from .spice_safe_names import (
    SafeSpiceRenames,
    apply_name_map,
    build_name_map,
    renamed_node_spelling,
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
) -> None:
    """Serialize SPICE while keeping physical ports and internal labels distinct."""
    with spice_port_names(netlist, aliases=aliases):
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


def _record_writer_spellings(netlist: Any) -> dict[str, list[tuple[int, str, str]]]:
    """``{circuit name: [(cluster_id, name spelling, deck token), ...]}``, one
    item per net in ``circuit.each_net()`` order. The token is exactly what
    ``NetlistSpiceWriter`` writes for that net (issue #9279): its ``$<n>``
    suffix on a repeated name and its ``\\xHH`` escapes are KLayout's own, read
    back through the delegate's ``net_to_string`` during a write of a *copy*
    of ``netlist`` into a scratch directory -- never re-derived here. The
    writer hands out that suffix by a net's position among its circuit's
    same-named nets, whatever order the cards name them in, so the token read
    at the circuit's first device is the one every card carries.

    ``(cluster_id, name spelling)`` lets a caller tell one token list's nets
    apart (issue #9314): ``cluster_id`` is nonzero for an extracted net, ``0``
    for a parasitic leg/hub node minted after extraction; the spelling is
    :func:`spice_safe_net_name` of the net's name as the copy received it
    (alias included, so an extracted net is keyed by ``cluster_id`` alone).

    A circuit with no device never reaches ``write_device``, so each gets a
    placeholder one in the copy. A net starting with ``nc_`` is written under
    the placeholder prefix of :func:`_write_nc_safe_netlist` and mapped back,
    so it is compared under the spelling the finished deck carries."""
    import klayout.db as kdb

    probe = netlist.dup()
    placeholder = _unused_placeholder_prefix(probe)
    device_class = kdb.DeviceClassResistor()
    device_class.name = "KLT_SPELLING_PROBE"
    probe.add(device_class)
    identities: dict[str, list[tuple[int, str]]] = {}
    for circuit in probe.each_circuit():
        identities[circuit.name] = [
            (net.cluster_id, spice_safe_net_name(net.expanded_name()))
            for net in circuit.each_net()
        ]
        if not any(True for _ in circuit.each_device()):
            circuit.create_device(device_class, "KLT_PROBE")

    spellings: dict[str, list[str]] = {}

    class _Recorder(kdb.NetlistSpiceWriterDelegate):
        def write_device(self, device: Any) -> None:
            circuit = device.circuit()
            if circuit.name not in spellings:
                spellings[circuit.name] = [
                    self.net_to_string(net) for net in circuit.each_net()
                ]

    recorder = _Recorder()
    writer = kdb.NetlistSpiceWriter(recorder)
    writer.use_net_names = True
    with tempfile.TemporaryDirectory(prefix="klt-spellings-") as scratch:
        _write_nc_safe_netlist(
            probe, os.path.join(scratch, "probe.spice"), writer, "spelling probe"
        )
    return {
        name: [
            (
                net_id,
                spelling,
                _NC_NET_PREFIX + token[len(placeholder) :]
                if token.startswith(placeholder)
                else token,
            )
            for (net_id, spelling), token in zip(identities[name], tokens, strict=True)
        ]
        for name, tokens in spellings.items()
    }


def written_node_spellings(
    netlist: Any,
    *,
    top_name: str | None,
    tie_pins: Sequence[str] = (),
    net_map: Mapping[str, str] | None = None,
) -> dict[str, list[str]]:
    """Per circuit, the spelling of every node as the *finished* deck will
    carry it (issue #9279): the writer's own (:func:`_record_writer_spellings`,
    taken inside the port-alias context the real write runs in), the
    ``--tie-declared-pins`` ports :func:`_apply_pin_ties_to_spice` appends to
    the ``top_name`` header afterwards, and -- with ``net_map`` -- the rename
    ``--safe-spice-names`` applies last."""
    spellings = {
        name: [token for _, _, token in nets]
        for name, nets in _record_writer_spellings(netlist).items()
    }
    if top_name in spellings:
        spellings[top_name].extend(tie_pins)
    if net_map is None:
        return spellings
    return {
        name: [renamed_node_spelling(token, net_map) for token in tokens]
        for name, tokens in spellings.items()
    }


def write_flat_netlist(
    *,
    kdb: Any,
    netlist: Any,
    circuit: Any,
    deck_name: Any,
    model_bindings: Any,
    substrate_global_nets: Any,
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
) -> tuple[Any, Any, Any, SafeSpiceRenames | None]:
    """Write the deck and return ``(reported_netlist_path, netlist_sha256,
    pin_ties, safe_spice_renames)`` -- the last ``None`` unless ``safe_spice_names``
    was given (issue #9207). ``physical_nets``: the pre-injection ``nets[]``."""

    # Issue #2761: a FinFET deck gets its own card writer (`L`/`W`/`NFIN`,
    # the PDK reference CDL's parameter set); every other deck keeps the
    # model-binding delegate exactly as before.
    from .extract_finfet import spice_writer_delegate_for
    from .extract_pin_order import _apply_pin_order_to_spice
    from .extract_progress import stage

    # The model-binding delegate records any narrow-width fallback
    # substitution it makes (issue #4575); keep a handle to surface it below.
    model_delegates: list[Any] = []
    writer = kdb.NetlistSpiceWriter(
        spice_writer_delegate_for(
            deck_name,
            _model_delegate_factory(
                model_bindings, substrate_global_nets, model_delegates
            ),
        )
    )
    writer.use_net_names = True
    netlist_description = f"extracted by klt extract --deck {deck_name}"
    # Issue #8319: per-(master, pin) provenance a two-step `klt lvs` reads to
    # trust exactly the n-well body pins this extraction bound.
    netlist_description += "".join(
        "\n* " + line for line in nwell_body_binding_lines or ()
    )
    if parasitics_report is not None:
        netlist_description += "\n" + _parasitic_model_header_comment(
            substrate_tie_requested
        )
        netlist_description += "".join(
            "\n* " + note for note in fixed_value_capacitor_note
        )
    pin_ties = (pin_renames or {}).get("ties") or []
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
        raise ExtractError(f"could not write netlist '{netlist_path}': {exc}") from exc

    warnings.extend(_substitution_notes(model_delegates))

    _apply_pin_ties_if_circuit(netlist_path, circuit, pin_ties)

    # Issue #5255: `--pins` order defines the top `.SUBCKT` pin order.
    if circuit is not None:
        _apply_pin_order_to_spice(netlist_path, circuit.name, pin_order)

    # Issue #9207: strictly last, after every other post-pass (pin ties, pin
    # order) and before the hash, so `netlist_sha256` covers the renamed deck.
    safe_spice_renames = (
        _apply_safe_spice_names(netlist_path, netlist, circuit, aliases, net_map)
        if net_map is not None
        else None
    )

    if deck_names is not None:
        from .extract_deck_net_names import resolve_deck_net_names

        resolve_deck_net_names(deck_names, safe_spice_renames, parasitics_report)

    with stage("netlist_hash"):
        reported_netlist_path, netlist_sha256 = _finish_netlist_write(
            netlist_path, scratch_dir
        )
    return reported_netlist_path, netlist_sha256, pin_ties, safe_spice_renames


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
