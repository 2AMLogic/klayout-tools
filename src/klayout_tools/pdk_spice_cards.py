"""SPICE card rewrites for the devices *no curated binding owns*: ``klt
extract``'s fix-ups of KLayout's own default primitive cards.

Split out of :mod:`klayout_tools.pdk_models` with the rest of the delegate
plumbing (issue #8231), and kept in a module of its own beside
:mod:`klayout_tools.pdk_spice_writer` (the delegate and the bound ``X``-card
path) because these three rewrites carry most of the subsystem's provenance
prose and the writer must stay under the 500-line file-size ratchet. Import
direction is acyclic: this module imports the formatter from ``pdk_models``,
and ``pdk_spice_writer`` imports this module.

Each rewrite reports ``True`` after writing its card, or ``False`` (writing
nothing) for any device it does not own, so the caller can hand that device
on to the next rewrite or to KLayout's default writer:

- an unbound capacitor gets the bare, value-only ``C`` card (issue #1558):
  :func:`_write_bare_capacitor_card`;
- an unbound, *named* resistor keeps KLayout's ``R`` card but regains the
  ``L=``/``W=`` suffix KLayout's writer drops (issue #1927), a bulk-bearing
  class becoming an ``X`` call instead (issue #1157); a class the PDK ships
  as a bare ``.model`` keeps that card under the model's name (issue #10380)
  and in its library's geometry style (issue #10429):
  :func:`_write_resistor_card_with_geometry`;
- an unbound MoM capacitor gets a ``PARAMS:``-free, unit-suffixed ``X`` card
  (issue #2355): :func:`_write_mom_capacitor_card_with_geometry`.

:func:`_device_param` and :func:`_name_and_pins` are the per-device lookups
the bound path in ``pdk_spice_writer`` shares with these rewrites.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from .extract_base import MOM_FEED_TOKENS
from .pdk_models import GEOMETRY_STYLE_UNIT_SUFFIX, format_um

if TYPE_CHECKING:
    import klayout.db as kdb


def _unbound_resistor_card(
    name: str,
    pins: str,
    class_name: str,
    resistance: float,
    length_um: float,
    width_um: float,
    model: str | None = None,
    style: str = GEOMETRY_STYLE_UNIT_SUFFIX,
) -> str:
    """The plain-element card for one *unbound* (no curated model binding)
    named resistor device, with its measured geometry carried (issue #1927).

    Two-terminal classes get the KLayout-shaped ``R`` card (value + trailing
    model-name token + the ``L=``/``W=`` suffix KLayout's own writer omits);
    ``model`` (issue #10380) is that token when the resolved PDK defines a
    bare ``.model`` for the class, else the class name, and ``style`` (issue
    #10429) the geometry style of that model's card. A **three-terminal**
    (bulk-bearing) class instead gets the issue #1157
    ``X`` subcircuit-call form -- ngspice's native ``R`` element accepts
    exactly two nodes, so a 3-net ``R`` card is not a parseable deck at all
    -- with the resistance on a declared ``r=`` parameter so the extracted,
    offset-corrected value (issues #521/#588) stays on the written card.
    See :func:`_write_resistor_card_with_geometry` for the full contract.
    """
    if len(pins.split()) > 2:
        return (
            f"X{name} {pins} {class_name} "
            f"r={resistance:.12g} "
            f"L={format_um(length_um)} W={format_um(width_um)}"
        )
    return (
        f"R{name} {pins} {resistance:.12g} {model or class_name} "
        f"L={format_um(length_um, style)} W={format_um(width_um, style)}"
    )


#: Terminal/parameter name shape :func:`~klayout_tools.extract
#: .mom_capacitor_device_class` registers for every MoM-capacitor device
#: class (``cap_cmomi``/``cap_cmomf``) -- two equivalent terminals named
#: ``A``/``B``, geometry parameters named ``W``/``L`` and the finger stack's
#: metal-index range ``MMIN``/``MMAX`` (deliberately no ``C``/``R`` value
#: parameter -- the real device's capacitance is supplied
#: by the model library, not computed here), on a non-empty class name that
#: already equals the real upstream ``.subckt`` name. Verified unique among
#: KLayout's own built-in ``kdb.DeviceClass*`` shapes (``DeviceClassResistor``
#: has terminals ``A``/``B`` too, but a superset of parameter names
#: including ``R``; ``DeviceClassInductor`` has terminals ``A``/``B`` but
#: only parameter ``L``) -- confirmed against the installed ``klayout.db``
#: module, issue #2355. ``_write_mom_capacitor_card_with_geometry`` below
#: matches a device class against this shape structurally rather than via
#: ``isinstance`` against a KLayout built-in class, because there is none
#: for this shape (see that function's own docstring).
#:
#: ``MMIN``/``MMAX`` joined the set in issue #2435, when the recognition
#: step started measuring the finger stack instead of leaving it to the
#: ``.subckt`` defaults. This set must stay **exactly** what
#: ``mom_capacitor_device_class`` registers: the match below is an equality
#: test, so a parameter added on one side and not here silently stops every
#: MoM-capacitor card being rewritten at all (it falls through to KLayout's
#: own ``PARAMS:`` default writer -- the #2355 bug).
_MOM_CAPACITOR_TERMINAL_NAMES = frozenset({"A", "B"})
_MOM_CAPACITOR_PARAMETER_NAMES = frozenset({"W", "L", "MMIN", "MMAX"})
#: ``cap_cmomi``'s parameter set: the shared one plus ``FEED`` (issue #2445).
#: ``cap_cmomf`` keeps :data:`_MOM_CAPACITOR_PARAMETER_NAMES` -- its upstream
#: ``.subckt`` declares no ``feed``, so its class never registers it.
_MOM_CAPACITOR_FEED_PARAMETER_NAMES = _MOM_CAPACITOR_PARAMETER_NAMES | {"FEED"}


def _unbound_mom_capacitor_card(
    name: str,
    pins: str,
    class_name: str,
    width_um: float,
    length_um: float,
    mmin: int | None = None,
    mmax: int | None = None,
    feed: str | None = None,
) -> str:
    """The plain-element ``X`` card for one *unbound* MoM-capacitor device
    (``cap_cmomi``/``cap_cmomf``), with its measured ``W``/``L`` geometry
    carried in the same unit-suffix style :func:`_unbound_resistor_card`
    uses (issue #2355), plus its measured finger-stack metal range
    ``MMIN``/``MMAX`` (issue #2435).

    KLayout's own default primitive writer emits this device's generic,
    two-terminal, no-computed-value ``kdb.DeviceClass()`` shape (see
    ``mom_capacitor_device_class`` in ``extract.py``) as a
    ``PARAMS:``-keyword card carrying bare-micron numbers -- e.g.
    ``XD_$1 a b cap_cmomi PARAMS: W=40 L=40`` -- which a SPICE parser under
    ``.option scale=1`` reads as 40 *metres*, not 40 microns (a ~1e6x
    oversize that silently models a near-short capacitor in AC analysis).
    This rewrite keeps the same ``X``-prefixed subcircuit-call shape (the
    real upstream ``.subckt cap_cmomi ... w=... l=...`` interface needs
    keyword parameters to bind onto, and this device's own trailing
    class-name token already *is* that real subckt name -- unlike
    :func:`_write_bare_capacitor_card`'s unbound-capacitor rewrite, nothing
    here strips it) but drops the non-standard ``PARAMS:`` keyword and
    formats ``W=``/``L=`` with the same unit-suffix style
    :data:`~klayout_tools.pdk_models.GEOMETRY_STYLE_UNIT_SUFFIX` produces for
    this family's resistor cards, so both geometry parameters parse as
    microns regardless of the caller's ``.option scale``.

    **Issue #2445 -- ``feed`` is written when measured.** ``feed`` (``cap_cmomi``
    only) is the token ``none``/``same``/``double`` the extractor recovered
    from the drawn port placement
    (``extract_mom_capacitor_class._mom_feed_variant``); it is
    written as ``FEED=<token>`` after ``MMAX=`` and omitted entirely when
    ``None`` (a layout matching no PCell signature, or a ``cap_cmomf``), so an
    unmeasured feed still falls to the ``.subckt`` default instead of being
    guessed. See ``extract_mom_capacitor_class._mom_feed_variant`` for the settled
    mapping.

    **Four of the upstream subcircuit's parameters are always written, plus
    ``feed`` when measured; ``subblock``/``mm_ok`` are never.** The
    subcircuit this card's trailing class-name token binds onto
    declares (archived ``IHP-GmbH/ihp-sg13cmos5l``,
    now IHP-Open-PDK ``ihp-sg13cmos5l/``, at
    ``607e18d4bd9214a52575c194b4181ef449f9252f``,
    ``libs.tech/ngspice/models/cap_cmomi.lib:60`` /
    ``cap_cmomf.lib:53``)::

        .subckt cap_cmomi PLUS MINUS w=5e-6 l=5e-6 mmin=1 mmax=4
                                     feed=double subblock=0 mm_ok=1
        .subckt cap_cmomf PLUS MINUS w=5e-6 l=5e-6 mmin=1 mmax=4
                                     subblock=0 mm_ok=1

    (each is one line in the source, soft-wrapped here for width.)

    ``mmin``/``mmax`` **are** written as of issue #2435, because they are
    now measured: ``_build_mom_capacitor_extractor`` (``extract.py``) reads
    the drawn per-metal conductor geometry enclosed by the recognition
    marker and reports the inclusive 1-based index range it spans. That
    closes the #2408 gap in the direction #2408 itself named as the real
    fix -- measure them, never default them. They are written uppercase
    (``MMIN=``/``MMAX=``) purely for consistency with the ``W=``/``L=``
    already on this card; SPICE subcircuit parameter names are
    case-insensitive, so they bind onto the lowercase ``mmin``/``mmax`` the
    ``.subckt`` declares exactly as ``W=``/``L=`` already bind onto its
    ``w``/``l``. ``mmin``/``mmax`` of ``None`` (or any non-positive value --
    a device read back from a card that never carried them) omits both
    tokens rather than writing a fabricated ``0``: the #2408 rule still
    holds for a value that was not measured.

    ``subblock``/``mm_ok`` are still left off, taking those ``.subckt``
    defaults:

    - ``subblock`` is a PCell layout switch (substrate isolation block) with
      no counterpart in the recognition geometry at all.
    - ``mm_ok`` is a documented no-op in this release ("accepted for
      interface parity ... but a NO-OP", same ``.lib`` headers), so omitting
      it costs nothing.

    Documented for consumers in ``docs/cli/extract.md``'s "MoM capacitor
    devices" section; pinned by ``tests/test_sg13cmos5l_deck.py``'s own
    ``test_sg13cmos5l_mom_capacitor_card_writes_measured_metal_range`` and
    ``test_sg13cmos5l_mom_capacitor_card_omits_unmeasured_pdk_subckt_params``.
    """
    card = (
        f"X{name} {pins} {class_name} W={format_um(width_um)} L={format_um(length_um)}"
    )
    if mmin is not None and mmax is not None and mmin >= 1 and mmax >= 1:
        card += f" MMIN={mmin} MMAX={mmax}"
    if feed is not None:
        card += f" FEED={feed}"
    return card


def _device_param(device: kdb.Device, name: str) -> float | None:
    """The value of the device parameter called ``name``, or ``None`` when
    the device class does not define it."""
    for param in device.device_class().parameter_definitions():
        if param.name == name:
            return device.parameter(param.id())
    return None


def _name_and_pins(
    delegate: kdb.NetlistSpiceWriterDelegate,
    device: kdb.Device,
    nets: Sequence[kdb.Net],
) -> tuple[str, str]:
    """``(expanded instance name, space-joined nets)`` in KLayout's own
    ``format_name``/``net_to_string`` spellings -- the card's ``<name>`` and
    ``<pins>`` tokens."""
    name = delegate.format_name(device.expanded_name())
    return name, " ".join(delegate.net_to_string(net) for net in nets)


def _connected_name_and_pins(
    delegate: kdb.NetlistSpiceWriterDelegate,
    device: kdb.Device,
    terminal_defs: Sequence[kdb.DeviceTerminalDefinition] | None = None,
) -> tuple[str, str] | None:
    """``(name, pins)`` for a device whose class defines terminals and has
    every one of them connected, in the class's own terminal order; ``None``
    otherwise -- the terminal walk all three unbound rewrites share.

    ``terminal_defs`` may pass a list the caller already walked (the MoM
    rewriter's structural match). ``None`` -- a class with no terminals, or
    a dangling terminal -- is not a shape these rewrites model: the rewriter
    reports "not mine" and KLayout's own writer produces the card (a named
    capacitor keeps its class-name token, a named resistor keeps its value
    and class name but loses the ``L=``/``W=`` suffix). The *bound* path
    deliberately has no such guard: ``pdk_spice_writer._bound_name_and_pins``
    resolves nets by ``DeviceBinding.terminals`` instead and still emits the
    ``X`` call, with KLayout's own ``nc_<n>`` placeholder for a dangling pin.
    """
    if terminal_defs is None:
        terminal_defs = device.device_class().terminal_definitions()
    terminal_ids = [terminal.id() for terminal in terminal_defs]
    nets = [device.net_for_terminal(tid) for tid in terminal_ids]
    if not terminal_ids or any(net is None for net in nets):
        return None
    return _name_and_pins(delegate, device, nets)


def _write_bare_capacitor_card(
    delegate: kdb.NetlistSpiceWriterDelegate, device: kdb.Device
) -> bool:
    """Write an unbound capacitor device as a bare, value-only ``C`` card
    (``C$1 a b 1.119e-13``) and report ``True``; report ``False`` (writing
    nothing) for any device this rewrite does not own.

    Issue #1558: KLayout's default primitive writer appends a non-empty
    device-class name to the primitive ``C`` card as a trailing 4th token
    (``C$1 a b 1.119e-13 cap_mim_1f0_m4m5_noshield``), and ngspice's native
    ``C`` element parser reads any non-numeric trailing token there as a
    required capacitor ``.model`` reference. No deck's capacitor class name is
    a real ``.model`` in the PDK's own model library -- gf180mcu's
    ``cap_mim_*_m4m5_noshield``, sky130's ``sky130_fd_pr__model__cap_mim*``
    and sg13g2's ``cap_cmim``/``rfcmim`` are all ``klt``-internal class
    labels (or, at best, a *subcircuit* name, which a ``C`` card cannot
    reference either) -- so that card is unsimulatable as written: ngspice
    fails with ``could not find a valid modelname``. This rewrite therefore
    writes the bare card, byte-identical to KLayout's own minus that one
    token: the same ``format_name``/``net_to_string`` spellings, the same
    terminal order, and the same ``%.12g`` value formatting ``tl::to_string``
    produces (verified against ``NetlistSpiceWriter``'s own output across
    magnitudes). Reachable both with ``--pdk`` (a recognised flavour with no
    curated ``_CAPACITOR_MODEL_TABLE`` row, e.g. gf180mcu's non-default
    ``cap_mim_1f0``/``1f5`` densities) and without it (no bindings at all).
    The flavour identity is not lost: the writer's own preceding ``* device
    instance ... <class>`` comment still records it, and ``devices[].class``
    in the JSON report is unaffected.

    The value-only rewrite is deliberately scoped to capacitors -- an unbound
    ``R`` card's trailing token is a *documented, load-bearing*
    consumer-supplied-``.model`` reference for sg13g2's ``res_metal1``/
    ``res_metal2`` (see ``_RESISTOR_MODEL_TABLE``'s own carve-out note in
    ``pdk_models``), and a bipolar ``Q`` card's is likewise the gf180mcu
    ``bjt`` carve-out's model name -- so those are left to KLayout's default
    writer unchanged. An anonymous class is already written bare by KLayout
    (nothing to strip) -- notably every ``--parasitics`` ground/coupling
    capacitor, which ``extract.py`` creates from an unnamed
    ``kdb.DeviceClassCapacitor`` -- so those are left to ``super()`` too,
    byte-identical rather than round-tripped through this branch.
    """
    import klayout.db as kdb

    device_class = device.device_class()
    if not device_class.name:
        return False
    if not isinstance(device_class, kdb.DeviceClassCapacitor):
        return False
    connected = _connected_name_and_pins(delegate, device)
    if connected is None:
        return False
    capacitance = _device_param(device, "C")
    if capacitance is None:
        return False
    name, pins = connected
    delegate.emit_line(f"C{name} {pins} {capacitance:.12g}")
    return True


def _write_resistor_card_with_geometry(
    delegate: kdb.NetlistSpiceWriterDelegate,
    device: kdb.Device,
    model: str | None = None,
    style: str = GEOMETRY_STYLE_UNIT_SUFFIX,
) -> bool:
    """Write a *named* (deck-declared) unbound resistor device's plain ``R``
    card with its own `` L=...U W=...U`` geometry suffix appended, and report
    ``True``; report ``False`` (writing nothing) for any device this rewrite
    does not own.

    ``model`` (issue #10380) is the ``.model`` name a ``resistor_model``
    binding carries (:func:`pdk_resistor_models.primitive_resistor_bindings`):
    the card is written under it instead of the class name, so sky130's
    ``res_generic_m1`` becomes ``sky130_fd_pr__res_generic_m1``, with
    ``L=``/``W=`` in the binding's ``style`` (issue #10429): bare micrometres
    under sky130's ``.option scale=1.0u``. ``None`` leaves every token as
    before. Value, nodes and ``devices[].class`` never change, and a
    bulk-bearing class still gets the unit-suffixed ``X`` call.

    Issue #1927: KLayout's own default writer emits the plain ``R`` card with
    only the resistance value (``R$1 a b 120000 my_resistor``), dropping the
    ``L``/``W`` geometry ``DeviceExtractorResistor``/``WithBulk`` always
    measures and populates -- unlike the MOS path, whose own default ``M``
    card natively carries ``L=``/``W=`` (confirmed against the installed
    ``klayout.db`` module). The card text is otherwise byte-identical to
    KLayout's own (the same ``format_name``/``net_to_string`` spellings, the
    same terminal order, the same ``%.12g`` value formatting, and the same
    trailing class-name token -- that token stays for the reasons
    :func:`_write_bare_capacitor_card` gives); the appended suffix is the
    ``GEOMETRY_STYLE_UNIT_SUFFIX`` style the MOS path and
    ``netlist_normalize._convert_geometry_card`` (the reference-side
    equivalent) both default to, so a pre-extracted ``layout.netlist`` stops
    losing the geometry its own JSON report already carries in
    ``devices[].params.l_um``/``w_um``.

    Scoped to a *named* class only, mirroring the capacitor rewrite's
    anonymous-class carve-out: every ``--parasitics`` shunt/leg/DC-tie
    resistor ``extract_parasitics.py`` creates uses an anonymous
    ``kdb.DeviceClassResistor()`` with ``L``/``W`` never set (always
    ``0.0``, not a real measurement), so those are left to ``super()``
    unchanged rather than gaining a meaningless ``L=0U W=0U``.

    A **three-terminal** (bulk-bearing) resistor class instead gets an
    ``X``-prefixed subcircuit call (issue #1157): ngspice's native ``R``
    element accepts exactly two nodes, so the KLayout-shaped ``R<name> a b
    w <value> <class>`` card is not a valid deck for it at all -- ngspice
    consumes the third net and the resistance value as ``<value>``/
    ``<model>`` positions and aborts with ``unknown parameter (...)``. The
    ``X`` card keeps the same terminal order and class-name token -- the
    class name becomes a *caller-suppliable subcircuit name*: the simulating
    testbench declares ``.subckt <class> <a> <b> <w> r=... l=... w=...``
    and ngspice binds the written literals onto those declared parameters
    (case-insensitively). The extracted resistance rides a declared ``r=``
    parameter -- not dropped: the written card's value is load-bearing
    (issue #521's two-term `res_high_po` correction reaches ``klt sim`` and
    ``klt lvs`` through the written netlist, and issue #588's
    deferred-offset contract reads it back), so losing it would trade one
    silent fidelity loss for another. ``L``/``W`` keep the #1927 suffix
    spelling. This is a documented caller contract, not a resolvable
    binding -- ``klt extract`` cannot know the caller's model, it only stops
    writing a card no simulator can parse. Two-terminal classes keep the
    ``R`` card: ngspice's semiconductor-resistor primitive handles that
    shape natively (see ``docs/cli/extract.md``'s "Verified compatible with
    ``klt sim``'s netlist convention" section).
    """
    import klayout.db as kdb

    device_class = device.device_class()
    if not device_class.name:
        return False
    if not isinstance(device_class, kdb.DeviceClassResistor):
        return False
    connected = _connected_name_and_pins(delegate, device)
    if connected is None:
        return False
    resistance = _device_param(device, "R")
    length_um = _device_param(device, "L")
    width_um = _device_param(device, "W")
    if resistance is None or length_um is None or width_um is None:
        return False
    name, pins = connected
    delegate.emit_line(
        _unbound_resistor_card(
            name, pins, device_class.name, resistance, length_um, width_um, model, style
        )
    )
    return True


def _write_mom_capacitor_card_with_geometry(
    delegate: kdb.NetlistSpiceWriterDelegate, device: kdb.Device
) -> bool:
    """Write an unbound MoM-capacitor device's ``X`` card in the issue #2355
    ``PARAMS:``-free, unit-suffixed form, and report ``True``; report
    ``False`` (writing nothing) for any device this rewrite does not own.

    Matches the device class structurally -- non-empty name, terminal names
    exactly ``{"A", "B"}``, parameter names exactly ``{"W", "L", "MMIN",
    "MMAX"}`` (plus ``FEED`` for ``cap_cmomi``) -- rather than by
    ``isinstance`` against a KLayout built-in class, because
    ``mom_capacitor_device_class`` (``extract.py``) registers a plain
    ``kdb.DeviceClass()``, not a ``kdb.DeviceClassCapacitor``/
    ``DeviceClassResistor`` subclass; there is no built-in class to
    ``isinstance``-check against. See :data:`_MOM_CAPACITOR_TERMINAL_NAMES`/
    :data:`_MOM_CAPACITOR_PARAMETER_NAMES` and
    :func:`_unbound_mom_capacitor_card`'s own docstrings for the full
    rationale and uniqueness verification.
    """
    device_class = device.device_class()
    if not device_class.name:
        return False

    terminal_defs = list(device_class.terminal_definitions())
    terminal_names = {terminal.name for terminal in terminal_defs}
    if terminal_names != _MOM_CAPACITOR_TERMINAL_NAMES:
        return False

    parameter_names = {param.name for param in device_class.parameter_definitions()}
    if parameter_names not in (
        _MOM_CAPACITOR_PARAMETER_NAMES,
        _MOM_CAPACITOR_FEED_PARAMETER_NAMES,
    ):
        return False

    connected = _connected_name_and_pins(delegate, device, terminal_defs)
    if connected is None:
        return False

    width_um = _device_param(device, "W")
    length_um = _device_param(device, "L")
    if width_um is None or length_um is None:
        return False

    # Issue #2435: the measured finger-stack metal range. Read through the
    # same `_device_param` helper, and passed on as `None` when absent/non-
    # positive so `_unbound_mom_capacitor_card` omits the tokens rather than
    # writing a fabricated `0` (see its own docstring) -- the case for a
    # device recovered from a pre-#2435 card.
    mmin = _device_param(device, "MMIN")
    mmax = _device_param(device, "MMAX")

    # Issue #2445: `cap_cmomi`'s measured feed variant. The class carries an
    # integer enum (`extract.MOM_FEED_*`); only a measured code (1..3) is
    # mapped back to the `.subckt`'s string token, and `0`/absent
    # (`cap_cmomf`, an unmeasured or pre-#2445 device) writes nothing.
    feed_code = _device_param(device, "FEED")
    feed_token = (
        MOM_FEED_TOKENS.get(int(round(feed_code))) if feed_code is not None else None
    )

    name, pins = connected
    delegate.emit_line(
        _unbound_mom_capacitor_card(
            name,
            pins,
            device_class.name,
            width_um,
            length_um,
            int(round(mmin)) if mmin is not None else None,
            int(round(mmax)) if mmax is not None else None,
            feed_token,
        )
    )
    return True


def _write_unbound_device(
    delegate: kdb.NetlistSpiceWriterDelegate, device: kdb.Device
) -> bool:
    """Try the three unbound-device card rewrites in a fixed order -- the bare
    ``C`` card (issue #1558), the geometry-suffixed ``R``/``X`` card (issues
    #1927/#1157), the ``PARAMS:``-free MoM ``X`` card (issue #2355), each
    documented on the rewrite itself -- and report whether one of them wrote
    the card. Every other unbound class (gf180mcu's ``bjt``, an anonymous
    parasitic, a future deck's new class) is left to KLayout's default
    primitive-card writer by the caller."""
    if _write_bare_capacitor_card(delegate, device):
        return True
    if _write_resistor_card_with_geometry(delegate, device):
        return True
    return _write_mom_capacitor_card_with_geometry(delegate, device)
