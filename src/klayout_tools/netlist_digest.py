"""A plain, JSON-serialisable digest of a parsed SPICE netlist (issue #1130,
Phase A of ``docs/design/netlist-driven-layout-spike.md``).

**The gap this closes.** ``klt lvs``'s ``lvs.py`` already has a real SPICE
*parser* -- ``read_reference_netlist`` constructs a ``kdb.Netlist`` via
``kdb.NetlistSpiceReader``, handling both the plain-element form and, via
:mod:`klayout_tools.netlist_normalize`, the subcircuit-call (simulation) form
real open-PDK schematic flows emit. But every consumer of that parse today
has to import ``klayout.db`` directly and walk ``kdb.Circuit``/``kdb.Device``/
``kdb.Net`` SWIG objects by hand -- correct for ``lvs.py``'s own in-process
comparison, but not a caller-facing contract (the objects are not JSON; there
is no ``docs/schemas/*netlist*`` equivalent). This module is the thin adapter
the spike proposes: walk the parsed netlist *once* into a plain Python dict
of JSON-serialisable primitives, so nothing downstream of this module needs
to import ``klayout.db`` at all to read a device/net list.

**Reuses, never reimplements, the existing parse.** :func:`build_netlist_digest`
calls ``lvs.py``'s own ``read_reference_netlist``/``select_circuit`` -- the
same helpers ``klt lvs``'s reference-side request already resolves through
(``path``/``form``/``deck``/``device_map``, the identical keyword shape) --
rather than opening a second, independent SPICE-reading code path. Both are
public names, so this import rides the declared ``netlist -> lvs`` edge in
``import-boundaries.json``'s ``allowed_group_edges`` and needs no
private-symbol grant.

**Shape.** ``devices[]``: ``{"name", "device_class", "terminals":
{<terminal-name>: <net-name-or-None>}, "params": {<param-name>: <value>}}``.
``nets[]``: ``{"name", "is_pin", "terminals": [{"device", "terminal"}, ...]}``,
plus ``"port_name"`` on a port net whose ``.subckt`` header spelling could be
read (issue #8617): ``name`` is KLayout's upper-cased canonical key, ``port_name``
is the header's spelling after SPICE quoting and escaping are decoded. It is absent for
an internal net and whenever the source header cannot be recovered or its
tokens do not line up with the circuit's pins. Header lookup follows SPICE
includes and selected library sections.
``has_declared_interface`` records whether the header could be resolved, even
when it declared zero ports. With a resolved header, only nets with a
``port_name`` are interface ports. KLayout also sets ``is_pin`` on implicit globals.
Both lists are sorted (devices by name, nets by name, and each net's own
``terminals[]`` by ``(device, terminal)``) so the digest is deterministic --
diffable and directly comparable across runs, per this issue's acceptance
criteria. Net names pass through ``extract.py``'s
:func:`~klayout_tools.extract.spice_safe_net_name` (issue #696), the same
comma-to-pipe rewrite ``klt lvs``'s own ``net_correspondence``/
``mismatches[].net`` already apply, so a label-merged net's name is
byte-identical to how the rest of this project's JSON contract spells it.

**Device ``name`` is per-class, not circuit-global.** ``KLayout``'s own
``NetlistSpiceReader`` always strips the leading SPICE element-type letter
from an instance token when it builds ``Device.expanded_name()`` (``"M1"``
-> ``"1"``, ``"R1"`` -> ``"1"``) -- confirmed against the installed
``klayout.db`` module, and already the established convention throughout
this project's own JSON contract (``docs/cli/lvs.md``'s
``mismatches[].device`` reports the same bare, letter-stripped names, e.g.
``{"layout": "2", "class": "PFET"}``). A real schematic's ordinary SPICE
naming convention (a separate ``M``/``R``/``C``/``Q`` counter per element
type) therefore makes ``"1"`` a *legitimate*, simultaneous name for one MOS
device, one resistor, and one capacitor in the same circuit -- ``name``
alone does not uniquely identify a device the way it would in the original
SPICE text; pair it with ``device_class`` (as ``klt lvs`` itself already
does) to disambiguate.

**Optional ``model_flavour`` (issue #8614).** With ``model_flavours=True`` and
``form="subckt-call"`` every ``devices[]`` entry also carries
``"model_flavour"``: the :func:`~klayout_tools.pdk_models.mos_flavour_for_subckt`
key (``"hvi"``, ``"lvt"``, ``"nvt"``, ...) of the flavoured MOS subcircuit
model, or the qualifier of a mapped MOS class such as ``NFET__HVI``.
Ordinary models, resistors and capacitors carry ``None``. The same reference
reader that ``klt lvs`` uses for ``options.compare_mos_flavour`` supplies
the ``<CLASS>__<FLAVOUR>`` class. The entry's ``device_class`` keeps the
plain reader's name (including any explicit mapping), so plan references keep
resolving. The key is absent otherwise (the default, and any form with no
subcircuit model name to read), so a caller that does not ask sees the digest
byte-for-byte as before, and a consumer must treat "absent" as "unknown",
never as "ordinary".

No CLI subcommand is added by this module (deliberately -- see the issue);
:func:`build_netlist_digest` is a library-level function only.
"""

from __future__ import annotations

import re
from base64 import b64encode
from collections.abc import Collection, Iterable
from typing import TYPE_CHECKING, Any

from ._spice_tokens import split_spice_tokens
from .extract_base import spice_safe_net_name
from .netlist_normalize_scan import spice_name_key

if TYPE_CHECKING:
    import klayout.db as kdb

#: KLayout appends (PARAM=value,...) to a specialized circuit's source name.
_PARAMETER_SUFFIX = re.compile(r"\([^(),=]+=.*\)")
_ASSIGNMENT = re.compile(r"\w+\s*=", re.ASCII)


def _circuit_header_name(token: str, reader: kdb.NetlistSpiceReaderDelegate) -> str:
    if not token.startswith(('"', "'")):
        return spice_name_key(reader.translate_net_name(token))

    # KLayout decodes a quoted word before unescaping the circuit name.
    # Its public SPICE reader can read just that declaration from memory.
    import klayout.db as kdb

    declaration = f".subckt {token}\n.ends\n".encode()
    netlist = kdb.Netlist()
    netlist.read(
        "data:" + b64encode(declaration).decode("ascii"), kdb.NetlistSpiceReader()
    )
    return netlist.top_circuit().name


def header_circuit_names(tokens: Iterable[str]) -> set[str]:
    """The circuit name keys KLayout reads from ``.subckt`` header words."""
    import klayout.db as kdb

    reader = kdb.NetlistSpiceReaderDelegate()
    return {_circuit_header_name(token, reader) for token in tokens}


def declaration_name(name: str, declared: Collection[str]) -> str:
    """The declaration behind the circuit name key ``name``. KLayout suffixes a
    specialized circuit, while a declared name may itself be parenthesized."""
    if name in declared:
        return name
    bases = (
        base
        for base in declared
        if name.startswith(base) and _PARAMETER_SUFFIX.fullmatch(name[len(base) :])
    )
    return max(bases, key=len, default=name)


def header_port_tokens(
    headers: Iterable[tuple[str, str]],
    circuit_name: str,
    reader: kdb.NetlistSpiceReaderDelegate,
) -> list[str] | None:
    """Return port tokens in their original case, or None if no header matches."""
    wanted = spice_name_key(circuit_name)
    # An exact declaration can itself look like a parameter specialization.
    # Defer prefix matches until the includes and active library sections
    # have been searched. Keep the longest literal name before a suffix.
    specialized: dict[str, str] = {}
    for token, fields in headers:
        name = _circuit_header_name(token, reader)
        if name == wanted:
            return _source_port_tokens(fields, reader)
        if wanted.startswith(name) and _PARAMETER_SUFFIX.fullmatch(wanted[len(name) :]):
            specialized[name] = fields
    if specialized:
        return _source_port_tokens(specialized[max(specialized, key=len)], reader)
    return None


def _source_port_tokens(
    fields: str, reader: kdb.NetlistSpiceReaderDelegate
) -> list[str]:
    """KLayout parses header arguments just like element components. Its tokens
    retain quotes and escapes but are upper-cased. Take the corresponding span
    of source for each positional argument before the parameter tail.
    """
    ports = []
    pos = 0
    positional = reader.parse_element_components(fields, {}).strings
    for field in positional:
        while pos < len(fields) and fields[pos].isspace():
            pos += 1
        token = fields[pos : pos + len(field)]
        if _ASSIGNMENT.match(fields, pos) or spice_name_key(token) != field:
            # With assignments between ports the positional fields are no
            # longer a prefix. Even the assignment's name can match a later
            # port. Recover exact token spellings where available,
            # keeping KLayout's positional list as the interface in all cases.
            source = {
                spice_name_key(t): t for t in reversed(split_spice_tokens(fields))
            }
            return [source.get(name, name) for name in positional]
        ports.append(token)
        pos += len(field)
    return ports


def _port_spellings(
    circuit: kdb.Circuit, headers: Iterable[tuple[str, str]]
) -> dict[str, str] | None:
    """Map declared pins to their nets. None means the header was unavailable
    or could not be reconciled with the reader. An empty mapping is a known
    interface with no connected ports.
    """
    import klayout.db as kdb

    reader = kdb.NetlistSpiceReaderDelegate()
    tokens = header_port_tokens(headers, circuit.name, reader)
    if tokens is None:
        return None
    # A .global can add pins in KLayout. Resolve the declared tokens by pin
    # name, then follow each pin to its net (its identity before canonicalization).
    pins = {pin.name(): pin for pin in circuit.each_pin()}
    spellings: dict[str, str] = {}
    for token in tokens:
        pin = pins.get(reader.translate_net_name(spice_name_key(token)))
        if pin is None:
            return None
        net = circuit.net_for_pin(pin.id())
        if net is not None:
            spellings.setdefault(net.expanded_name(), reader.translate_net_name(token))
    return spellings


def _device_digest(device: kdb.Device) -> dict[str, Any]:
    device_class = device.device_class()

    terminals: dict[str, str | None] = {}
    for terminal_def in device_class.terminal_definitions():
        net = device.net_for_terminal(terminal_def.id())
        terminals[terminal_def.name] = (
            spice_safe_net_name(net.expanded_name()) if net is not None else None
        )

    params: dict[str, float] = {}
    for param_def in device_class.parameter_definitions():
        params[param_def.name] = device.parameter(param_def.id())

    return {
        "name": device.expanded_name(),
        "device_class": device_class.name,
        "terminals": terminals,
        "params": params,
    }


def _net_digest(net: kdb.Net, port_spellings: dict[str, str]) -> dict[str, Any]:
    terminals = [
        {
            "device": terminal_ref.device().expanded_name(),
            "terminal": terminal_ref.terminal_def().name,
        }
        for terminal_ref in net.each_terminal()
    ]
    terminals.sort(key=lambda entry: (entry["device"], entry["terminal"]))

    reader_name = net.expanded_name()
    entry: dict[str, Any] = {
        "name": spice_safe_net_name(reader_name),
        "is_pin": net.pin_count() > 0,
        "terminals": terminals,
    }
    # Additive (#8617): only a port whose header spelling was recovered.
    if reader_name in port_spellings:
        entry["port_name"] = port_spellings[reader_name]
    return entry


def _model_flavour(base: str, device_class: kdb.DeviceClass) -> str | None:
    """Read the flavour added by the reader or already present in a mapped MOS class."""
    import klayout.db as kdb

    if device_class.name != base:
        return device_class.name[len(base) + 2 :].lower()
    if isinstance(device_class, kdb.DeviceClassMOS3Transistor) and base.startswith(
        ("NFET__", "PFET__")
    ):
        return base.partition("__")[2].lower() or None
    return None


def _attach_model_flavours(
    devices: list[dict[str, Any]], flavoured_circuit: kdb.Circuit
) -> None:
    """Set ``entry["model_flavour"]`` on every digest entry (issue #8614).

    ``devices`` are the base read's entries in the circuit's own device order;
    ``flavoured_circuit`` is the same circuit read with ``mos_flavour_classes``,
    where a flavoured MOS device's class is ``<base>__<FLAVOUR>``. Both reads
    convert the same netlist text and differ only in those class names, so the
    ``i``-th device of one is the ``i``-th device of the other, and the pairing
    is by that position. Neither a name nor a class prefix identifies a device:
    ``1`` is a legitimate MOS, resistor and capacitor name at once (see the
    module docstring), and a class such as ``NFET__HVI`` can exist before any
    flavour is added (a ``device_map`` entry can name one), so a prefix match
    would hand an ordinary ``NFET`` another device's flavour. A pair that does
    not line up is an :class:`~klayout_tools.lvs.LvsError`, never a guess."""
    from .lvs import LvsError

    flavoured = list(flavoured_circuit.each_device())
    if len(flavoured) != len(devices):
        raise LvsError(
            f"model_flavours: the flavoured read of circuit "
            f"'{flavoured_circuit.name}' has {len(flavoured)} devices, the plain "
            f"read {len(devices)}; cannot pair them to read each model flavour"
        )
    for entry, device in zip(devices, flavoured, strict=True):
        base = entry["device_class"]
        device_class = device.device_class()
        flavoured_class = device_class.name
        if device.expanded_name() != entry["name"] or not (
            flavoured_class == base or flavoured_class.startswith(f"{base}__")
        ):
            raise LvsError(
                f"model_flavours: device '{entry['name']}' ({base}) of circuit "
                f"'{flavoured_circuit.name}' reads back as "
                f"'{device.expanded_name()}' ({flavoured_class}) in the flavoured "
                "read; cannot pair them to read its model flavour"
            )
        entry["model_flavour"] = _model_flavour(base, device_class)


def build_netlist_digest(
    path: str,
    *,
    top: str | None = None,
    form: str = "plain-element",
    deck: str | None = None,
    device_map: dict[str, object] | None = None,
    model_flavours: bool = False,
) -> dict[str, Any]:
    """Parse the SPICE netlist at ``path`` and return a plain,
    JSON-serialisable digest of one circuit's devices and nets.

    ``top``/``form``/``deck``/``device_map`` are exactly the fields ``klt
    lvs``'s ``request.reference`` shape already accepts
    (``docs/cli/lvs.md``): ``form="plain-element"`` (default) reads the file
    as-is; ``form="subckt-call"`` first converts a real PDK schematic flow's
    simulation-form SPICE (MOS *and*, per issue #1130,
    resistor/capacitor/bipolar) to the plain-element form via
    :mod:`klayout_tools.netlist_normalize`, resolving device names through
    ``deck``/``device_map`` the same way ``klt lvs`` does. ``top`` selects
    the circuit to digest by name; omitted, the netlist's sole top circuit
    is used (an ambiguous or missing top circuit is an
    :class:`~klayout_tools.lvs.LvsError`, the same error ``klt lvs`` itself
    raises for this case -- this module reuses that check rather than
    reimplementing it).

    ``model_flavours`` (issue #8614), ``form="subckt-call"`` only, adds each
    device's ``model_flavour`` -- see the module docstring. It costs a second
    read of the file; every other form ignores it.

    Returns the circuit name, devices, nets and ``has_declared_interface``. See
    the module docstring for the exact per-entry shape. A circuit with zero
    devices of a given family (or zero devices/nets at all) digests to an
    empty list for that field, never an error; an unresolvable device name
    in a ``form="subckt-call"`` netlist raises the same
    :class:`~klayout_tools.netlist_normalize.NormalizeError`-wrapped
    :class:`~klayout_tools.lvs.LvsError` ``read_reference_netlist`` itself
    raises for that case -- no separate, weaker error handling here.
    """
    from .lvs import read_reference_netlist, select_circuit

    headers: list[tuple[str, str]] = []
    netlist = read_reference_netlist(
        path, form=form, deck=deck, device_map=device_map, subckt_headers=headers
    )
    circuit = select_circuit(netlist, top, "netlist")

    # In the circuit's own device order: `_attach_model_flavours` pairs the
    # flavoured read's devices with these by position, so sort afterwards.
    devices = [_device_digest(device) for device in circuit.each_device()]
    if model_flavours and form == "subckt-call":
        flavoured = read_reference_netlist(
            path,
            form=form,
            deck=deck,
            device_map=device_map,
            mos_flavour_classes=True,
        )
        _attach_model_flavours(devices, select_circuit(flavoured, top, "netlist"))
    # `(name, device_class)`, not `name` alone -- a device's bare
    # `name` is only unique *within* its own class (see the module
    # docstring's "Device `name` is per-class" note), so the class is
    # part of the sort key too, for a fully deterministic order even
    # when two different-class devices share a name.
    devices.sort(key=lambda entry: (entry["name"], entry["device_class"]))
    port_spellings = _port_spellings(circuit, headers)
    spellings = port_spellings or {}
    nets = sorted(
        (_net_digest(net, spellings) for net in circuit.each_net()),
        key=lambda entry: entry["name"],
    )

    return {
        "circuit": circuit.name,
        "devices": devices,
        "nets": nets,
        "has_declared_interface": port_spellings is not None,
    }
