"""Post-extraction device-parameter corrections shared by ``klt extract``
and ``klt lvs`` (issues #518, #521, #559, #2652 and #2905; split out of
``extract.py`` by issue #8698).

KLayout's device extractors compute only the single-term forms -- ``R = L /
W * sheet_rho_ohm_sq`` for a resistor, ``C = area_cap_f_um2 * A`` for a
capacitor. The deck's :class:`~klayout_tools.decks.ResistorDevice` and
:class:`~klayout_tools.decks.CapacitorDevice` entries refine those into the
two-term forms the real PDK models use, and the six functions here apply
that refinement to the live ``kdb.Device`` objects of an extracted
``kdb.Netlist``:

* :func:`_parameter_id` -- the guarded by-name parameter lookup every read
  and write below goes through.
* :func:`_corrected_resistor_r_ohm` -- one resistor's three corrections.
* :func:`corrected_resistor_r_ohm` -- the same arithmetic for one deck row
  and a given ``R`` and ``W``, for a caller outside this module.
* :func:`resistor_r_ohm_for_geometry` -- the same arithmetic for a drawn
  ``L`` x ``W``, so the ``klt lvs`` reference-netlist side and the layout
  side share one implementation of the formula.
* :func:`apply_resistor_fixed_offset_corrections` -- the resistor
  corrections applied once per device in a netlist.
* :func:`_apply_device_parameter_corrections` -- ``_extract_netlist``'s
  entry point: the capacitor perimeter term, then (unless the caller defers
  it past ``Netlist.combine_devices()``) the resistor corrections.

A leaf module by design: nothing here imports ``extract.py``, so a caller
that only needs the formula -- ``netlist_normalize.py``, which computes a
reference resistor's value from drawn geometry -- does not load the layout
extraction pipeline (``tests/test_extract_base_imports.py`` pins that).
``extract.py`` keeps ``apply_resistor_fixed_offset_corrections`` and
``resistor_r_ohm_for_geometry`` importable under their existing
``klayout_tools.extract`` path for their existing callers.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import klayout.db as kdb

    from .decks import ExtractionDeck


def _parameter_id(device_class: kdb.DeviceClass, name: str) -> int | None:
    """Return ``device_class``'s parameter id for ``name``, or ``None``.

    KLayout's ``Device.parameter(name)``/``set_parameter(name, value)``
    string overloads *raise* for a parameter the class does not define, so
    every read/write below is guarded by this lookup instead: a
    ``DeviceClassMOS4Transistor`` has no ``R``, a ``DeviceClassResistor`` has
    no ``P``, and both must be silently skipped rather than blow up
    extraction.
    """
    for param in device_class.parameter_definitions():
        if param.name == name:
            return param.id()
    return None


def _corrected_resistor_r_ohm(
    r_ohm: float,
    w_um: float | None,
    fixed_offset_ohm: float,
    end_term_ohm_um: float,
    width_offset_um: float,
) -> float:
    """Return ``r_ohm`` with one device's three ``ResistorDevice`` corrections
    applied, in the order the PDK models compose them (issue #518, #559,
    #2652).

    Extracted from :func:`apply_resistor_fixed_offset_corrections` purely to
    keep that function under the repository's cyclomatic-complexity ratchet
    (C901, max 10) -- the arithmetic and its ordering are unchanged:

    1. ``width_offset_um`` rescales ``R`` by ``w_um / (w_um +
       width_offset_um)``, i.e. re-evaluates the sheet-resistance term at the
       PDK's *effective* width without needing ``L`` read back separately.
       Applied first, so the two additive terms below land on the
       width-corrected value rather than being rescaled themselves.
    2. ``end_term_ohm_um`` adds the width-normalized end/contact term
       ``end_term_ohm_um / w_um``.
    3. ``fixed_offset_ohm`` adds the width-independent fixed term.

    ``w_um`` is the device's ``W`` parameter (µm), or ``None`` when the class
    defines no ``W`` -- in which case the two width-dependent corrections are
    skipped rather than guessed at. A zero ``w_um`` is likewise treated as
    unusable (same falsy guard), avoiding a divide-by-zero, and a
    ``width_offset_um`` that cancels ``w_um`` exactly leaves ``R`` untouched.
    """
    if width_offset_um and w_um:
        new_width_um = w_um + width_offset_um
        if new_width_um:
            r_ohm = r_ohm * w_um / new_width_um
    if end_term_ohm_um and w_um:
        r_ohm += end_term_ohm_um / w_um
    if fixed_offset_ohm:
        r_ohm += fixed_offset_ohm
    return r_ohm


def corrected_resistor_r_ohm(resistor: Any, r_ohm: float, w_um: float | None) -> float:
    """``r_ohm`` with the three corrections of ``resistor``
    (:class:`~klayout_tools.decks.ResistorDevice`) applied for a device of
    width ``w_um``: :func:`_corrected_resistor_r_ohm` with the deck row's
    fixed offset, end term and width offset. What
    :func:`apply_resistor_fixed_offset_corrections` writes to one device,
    for a caller that needs the value without writing it (issue #12413)."""
    return _corrected_resistor_r_ohm(
        r_ohm,
        w_um,
        resistor.fixed_offset_ohm,
        resistor.end_term_ohm_um,
        resistor.width_offset_um,
    )


def resistor_r_ohm_for_geometry(resistor: Any, l_um: float, w_um: float) -> float:
    """The ``r_ohm`` ``klt extract`` reports for a ``resistor``
    (:class:`~klayout_tools.decks.ResistorDevice`) of drawn ``l_um`` x
    ``w_um`` micrometres: ``L / W * sheet_rho_ohm_sq`` run through
    :func:`corrected_resistor_r_ohm` with the deck's fixed offset, end term
    and width offset (issue #2905). The one shared code path for the
    ``klt lvs`` ``subckt-call`` reference side, so it cannot drift from the
    layout side."""
    return corrected_resistor_r_ohm(
        resistor, l_um / w_um * resistor.sheet_rho_ohm_sq, w_um
    )


def apply_resistor_fixed_offset_corrections(
    netlist: kdb.Netlist, deck: ExtractionDeck
) -> None:
    """Add each opted-in resistor device class's
    :attr:`~klayout_tools.decks.ResistorDevice.fixed_offset_ohm`,
    :attr:`~klayout_tools.decks.ResistorDevice.end_term_ohm_um`, and
    :attr:`~klayout_tools.decks.ResistorDevice.width_offset_um` corrections to
    ``R`` -- once per ``kdb.Device`` object currently in ``netlist`` (issue
    #518, #559, #2652).

    Public (no leading underscore): shared between
    :func:`_apply_device_parameter_corrections`'s default apply-at-
    extraction-time call (``_extract_netlist``, when
    ``apply_resistor_fixed_offset=True``) and ``klt lvs``'s
    ``options.combine_devices`` path (``lvs.py``), which instead passes
    ``apply_resistor_fixed_offset=False`` to ``_extract_netlist`` and calls
    this function itself *after* ``Netlist.combine_devices()`` has folded
    series-connected primitives into one device object. Because this
    function walks whatever devices exist in ``netlist`` *at the time it
    runs*, calling it post-combine applies every correction exactly once per
    surviving (possibly-folded) logical device, regardless of how many
    drawn primitives fed into it -- fixing the over-count KLayout's native
    series fold otherwise produces by summing each primitive's
    already-corrected ``R`` (issue #559). This is still correct for
    ``end_term_ohm_um``/``width_offset_um`` (issue #2652): a uniform-width
    series string's combined ``R``/``W`` stay ``L_total / W * sheet_rho``
    (linear in the summed ``L``), so rescaling the combined ``R`` by ``W /
    (W + width_offset_um)`` reproduces ``L_total / (W + width_offset_um) *
    sheet_rho`` without reading ``L`` back separately, and only the folded
    string's two true end contacts -- not one per drawn primitive -- get an
    ``end_term_ohm_um / W`` term.

    A deck that has not opted in (the default ``fixed_offset_ohm=0.0``,
    ``end_term_ohm_um=0.0``, ``width_offset_um=0.0``) gets no write at all.
    Keyed by device-class *name* (``ResistorDevice.name`` is the string
    KLayout reports back as ``DeviceClass.name``), so this is a direct
    lookup, not a positional match. The lookup is **case-insensitive** (issue
    #585): the in-process ``kdb.Netlist`` an inline extraction builds reports
    the deck's name verbatim (lowercase, e.g. ``res_high_po``), but a
    netlist read back from a SPICE file via ``kdb.NetlistSpiceReader`` (the
    ``layout.netlist`` pre-extracted shape in ``lvs.py``) reports every
    device-class name **uppercased** (``RES_HIGH_PO``). A verbatim lookup
    would silently miss the correction for the pre-extracted shape -- no
    error, no warning. Normalizing both sides to lowercase makes the
    post-combine correction fire identically regardless of how the netlist
    was produced. Parasitic R devices (injected by ``run_extract`` *after*
    extraction returns) carry their own generated class names and are never
    reached by this function -- no double-application.
    """
    correction_lookup = {
        resistor.name.lower(): (
            resistor.fixed_offset_ohm,
            resistor.end_term_ohm_um,
            resistor.width_offset_um,
        )
        for resistor in deck.resistors
        if resistor.fixed_offset_ohm
        or resistor.end_term_ohm_um
        or resistor.width_offset_um
    }
    if not correction_lookup:
        return

    for circuit in netlist.each_circuit():
        for device in circuit.each_device():
            device_class = device.device_class()
            corrections = correction_lookup.get(device_class.name.lower())
            if not corrections:
                continue
            fixed_offset_ohm, end_term_ohm_um, width_offset_um = corrections
            r_id = _parameter_id(device_class, "R")
            if r_id is None:
                continue
            r_ohm = device.parameter(r_id)

            w_um = None
            if end_term_ohm_um or width_offset_um:
                w_id = _parameter_id(device_class, "W")
                if w_id is not None:
                    w_um = device.parameter(w_id)

            device.set_parameter(
                r_id,
                _corrected_resistor_r_ohm(
                    r_ohm,
                    w_um,
                    fixed_offset_ohm,
                    end_term_ohm_um,
                    width_offset_um,
                ),
            )


def _apply_device_parameter_corrections(
    netlist: kdb.Netlist,
    deck: ExtractionDeck,
    *,
    apply_resistor_fixed_offset: bool = True,
) -> None:
    """Apply the deck's post-extraction device-parameter corrections to the
    live ``kdb.Device`` objects in ``netlist`` (issue #521).

    KLayout's device extractors compute only the single-term forms:
    ``DeviceExtractorCapacitor`` gives ``C = area_cap_f_um2 * A`` and
    ``DeviceExtractorResistor``/``...ResistorWithBulk`` gives
    ``R = L / W * sheet_rho_ohm_sq``. Two deck fields refine those into the
    two-term forms the real PDK models use:

    * :attr:`~klayout_tools.decks.CapacitorDevice.perim_cap_f_um` (issue
      #512) adds the perimeter/fringe term, so ``C`` becomes
      ``area_cap_f_um2 * A + perim_cap_f_um * P``.
    * :attr:`~klayout_tools.decks.ResistorDevice.fixed_offset_ohm` (issue
      #518) adds the fixed head/end-effect term, so ``R`` becomes
      ``L / W * sheet_rho_ohm_sq + fixed_offset_ohm`` -- applied here via
      :func:`apply_resistor_fixed_offset_corrections`, gated by
      ``apply_resistor_fixed_offset`` (issue #559, see that function's
      docstring for why the capacitor correction below needs no equivalent
      gate).

    Both corrections originally lived in :func:`_describe_devices`, which
    builds only the JSON response's ``devices[]`` array -- so the correction
    reached the report but never the ``kdb.Netlist`` itself (issue #521).
    That left the two consumers that actually matter reading the raw
    single-term value: ``run_extract``'s ``NetlistSpiceWriter`` (and
    therefore ``klt sim``, which consumes the written ``.spice``) and
    ``klt lvs``'s inline-extraction path, whose ``kdb.NetlistComparer``
    reads ``device.parameter(...)`` directly and so reported a spurious
    parameter mismatch against a reference netlist built from the PDK's real
    two-term model.

    Correcting the device object here -- once, inside
    :func:`_extract_netlist`, after ``netlist.purge()`` and before the
    netlist is returned to either consumer -- makes every downstream reader
    agree. :func:`_describe_devices` now simply reads the corrected value
    back rather than recomputing the correction itself, so the JSON
    ``devices[].params`` output is unchanged.

    A deck that has not opted in (the default ``perim_cap_f_um=0.0`` /
    ``fixed_offset_ohm=0.0`` both features were designed around) gets no
    write at all -- the netlist, the written SPICE, and the LVS comparison
    all stay bit-for-bit what they were before this correction existed.

    Corrections are keyed by device-class *name*: ``CapacitorDevice.name`` /
    ``ResistorDevice.name`` are the same strings KLayout reports back as
    ``DeviceClass.name``, so this is a direct lookup, not a positional
    match. Parasitic R/C devices (injected by ``run_extract`` *after*
    extraction returns) carry their own generated class names and are never
    reached by this function -- no double-application.

    Why ``perim_cap_f_um`` needs no ``apply_resistor_fixed_offset``-style
    gate (issue #559 asked this question of the capacitor analogue):
    KLayout's ``combine_devices()`` combines capacitors in *parallel*
    (matching two-terminal nets) by directly summing each device's raw
    parameters -- ``C``, ``A``, *and* ``P`` are each simple per-device sums
    (``dbNetlistDeviceClasses.cc``'s ``CapacitorDeviceCombiner::parallel``).
    Because ``perim_cap_f_um`` scales *with* the per-device geometric
    quantity ``P`` (unlike the resistor's constant ``fixed_offset_ohm``),
    applying it once per primitive and then summing is algebraically
    identical to summing the raw primitives first and applying it once to
    the combined totals: ``sum_i(area_i + perim_cap_f_um * P_i) ==
    sum_i(area_i) + perim_cap_f_um * sum_i(P_i)``. So the parallel-combine
    case this repo's decks actually produce (matched capacitor arrays) is
    unaffected by extraction-time application, and needs no deferral. (A
    *series*-combined capacitor pair -- rare, and not produced by any deck
    in this repo -- combines ``C`` non-linearly (harmonic mean) while still
    summing ``A``/``P`` linearly; that mismatch is a pre-existing
    approximation in KLayout's own multi-term series-capacitor combine,
    unrelated to and unaffected by whether this correction runs before or
    after combining, so it is out of scope here.)

    **Caveat (issue #1497):** the "each simple per-device sum" claim above
    describes ``combine_devices()``'s *documented* algorithm, not an
    unconditional guarantee about every call's actual result. A reported
    observation (10/10 repeat calls against one real, large -- roughly
    1000-device/20-group -- capacitor-only extracted netlist) found the
    primary ``C`` parameter sometimes left at a single pre-combine
    instance's own value instead of the group's summed total, while the
    same group's secondary ``A``/``P`` parameters combined correctly, with
    no exception raised. Neither that report's own reduction attempt nor a
    follow-up investigation could force this from a from-scratch synthetic
    netlist built directly via the ``klayout.db`` device/circuit API at a
    comparable scale, so it remains unconfirmed against ``extract.py``'s own
    extraction path specifically. ``klt lvs``'s ``options.combine_devices``
    wrapper (``lvs.py``'s ``_correct_combine_parameters``)
    defends against it unconditionally -- by checking and, if necessary,
    correcting ``C`` against a pre-combine sum-conservation invariant after
    every combine, independent of whether the underlying KLayout behavior
    can be reproduced on demand -- rather than by patching this deferred-
    application argument, which only concerns *when* ``perim_cap_f_um`` is
    applied, not whether KLayout's own combine correctly sums the resulting
    ``C``. See ``docs/cli/lvs.md``'s "`device.combine_parameter_corrected`"
    section for the full mitigation.
    """
    perim_cap_lookup = {
        capacitor.name: capacitor.perim_cap_f_um
        for capacitor in deck.capacitors
        if capacitor.perim_cap_f_um
    }
    if perim_cap_lookup:
        for circuit in netlist.each_circuit():
            for device in circuit.each_device():
                device_class = device.device_class()
                perim_cap_f_um = perim_cap_lookup.get(device_class.name)
                if perim_cap_f_um:
                    c_id = _parameter_id(device_class, "C")
                    p_id = _parameter_id(device_class, "P")
                    if c_id is not None and p_id is not None:
                        device.set_parameter(
                            c_id,
                            device.parameter(c_id)
                            + perim_cap_f_um * device.parameter(p_id),
                        )

    if apply_resistor_fixed_offset:
        apply_resistor_fixed_offset_corrections(netlist, deck)
