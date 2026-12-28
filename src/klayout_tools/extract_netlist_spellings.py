"""How ``NetlistSpiceWriter`` spells each net of an extracted netlist.

``klt extract`` needs the deck's node spellings before the deck is written:
to refuse a persistent deck whose nodes differ only in case (issue #9279)
and to re-key the ``parasitics`` report onto the deck's nodes (issue #9314).
A spelling is KLayout's own -- the writer's ``$<n>`` suffix on a repeated
name and its ``\\xHH`` escapes -- so it is read back from the writer itself
during a write into a scratch directory, never re-derived here.

That write runs on the extracted netlist itself, not on a ``dup()`` of it:
on KLayout 0.30.14 the copy grows faster than the design, and the two copies
an extraction made were 79 % of the run on a 102,400-instance abstract-cell
block (issue #10084). The placeholder device a circuit without any needs to
be written at all is lent for the write and taken back afterwards.

Like the modules around it this is a **private implementation module, not
part of the public API**.
"""

from __future__ import annotations

import contextlib
import os
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

from .extract_base import spice_safe_net_name
from .extract_netlist_write import (
    _NC_NET_PREFIX,
    _unused_placeholder_prefix,
    _write_nc_safe_netlist,
)
from .extract_progress import stage
from .spice_safe_names import renamed_node_spelling


@contextlib.contextmanager
def _placeholder_devices(netlist: Any) -> Iterator[None]:
    """Lend a device to every circuit of ``netlist`` that has none, under a
    placeholder device class, for the spelling write.

    ``NetlistSpiceWriter`` calls the delegate's ``write_device`` once per
    device, so a circuit without one would never spell its nets. Whatever
    happens inside the block, the placeholders and their class are gone when
    it exits: ``netlist`` is the extraction's own, and the deck is written
    from it afterwards."""
    import klayout.db as kdb

    device_class = kdb.DeviceClassResistor()
    device_class.name = "KLT_SPELLING_PROBE"
    netlist.add(device_class)
    placeholders: list[tuple[Any, Any]] = []
    try:
        for circuit in netlist.each_circuit():
            if not any(True for _ in circuit.each_device()):
                placeholders.append(
                    (circuit, circuit.create_device(device_class, "KLT_PROBE"))
                )
        yield
    finally:
        for circuit, placeholder in placeholders:
            circuit.remove_device(placeholder)
        netlist.remove(device_class)


def _record_writer_spellings(netlist: Any) -> dict[str, list[tuple[int, str, str]]]:
    """``{circuit name: [(cluster_id, name spelling, deck token), ...]}``, one
    item per net in ``circuit.each_net()`` order. The token is exactly what
    ``NetlistSpiceWriter`` writes for that net (issue #9279): its ``$<n>``
    suffix on a repeated name and its ``\\xHH`` escapes are KLayout's own, read
    back through the delegate's ``net_to_string`` during a write of
    ``netlist`` itself into a scratch directory -- never re-derived here. The
    writer hands out that suffix by a net's position among its circuit's
    same-named nets, whatever order the cards name them in, so the token read
    at the circuit's first device is the one every card carries.

    ``(cluster_id, name spelling)`` lets a caller tell one token list's nets
    apart (issue #9314): ``cluster_id`` is nonzero for an extracted net, ``0``
    for a parasitic leg/hub node minted after extraction; the spelling is
    :func:`spice_safe_net_name` of the net's name (alias included, so an
    extracted net is keyed by ``cluster_id`` alone).

    A circuit with no device never reaches ``write_device``, so each gets a
    placeholder one for the write (:func:`_placeholder_devices`). A net
    starting with ``nc_`` is written under the placeholder prefix of
    ``_write_nc_safe_netlist`` and mapped back, so it is compared under the
    spelling the finished deck carries."""
    import klayout.db as kdb

    placeholder = _unused_placeholder_prefix(netlist)
    identities: dict[str, list[tuple[int, str]]] = {
        circuit.name: [
            (net.cluster_id, spice_safe_net_name(net.expanded_name()))
            for net in circuit.each_net()
        ]
        for circuit in netlist.each_circuit()
    }
    spellings: dict[str, list[str]] = {}

    class _Recorder(kdb.NetlistSpiceWriterDelegate):
        def write_device(self, device: Any) -> None:
            circuit = device.circuit()
            if circuit.name not in spellings:
                spellings[circuit.name] = [
                    self.net_to_string(net) for net in circuit.each_net()
                ]

    writer = kdb.NetlistSpiceWriter(_Recorder())
    writer.use_net_names = True
    with (
        stage("netlist_spellings", note="no further output until it returns"),
        _placeholder_devices(netlist),
        tempfile.TemporaryDirectory(prefix="klt-spellings-") as scratch,
    ):
        _write_nc_safe_netlist(
            netlist, os.path.join(scratch, "probe.spice"), writer, "spelling probe"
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
