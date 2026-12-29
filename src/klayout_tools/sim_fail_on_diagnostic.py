"""Which ``diagnostics[].code`` values ``options.fail_on_diagnostic`` may name.

``options.fail_on_diagnostic`` (issue #2492) makes a caller's distrust of a
diagnostic code mechanically binding: a corner carrying a listed code grades
``inconclusive`` rather than ``pass``. ``sim._run_corner`` samples a corner's
diagnostics for that match *before* ``sim._grade_corner`` runs, so a code can
only matter if the corner already carries it by then. Two vocabularies follow
(split out of ``sim_validate.py``, which sits at its file-size cap):

* ``sim.DIAGNOSTIC_CODES`` lists the codes callers may select. An unknown
  code raises an application error so a typo cannot silently defeat grading.
* ``sim._GRADING_MARKER_CODES`` lists emitted codes that cannot be selected.
  The four grading markers describe an inconclusive result. The recovery,
  retry and waveform records arrive after the corner has been graded.

``_GRADING_MARKER_CODES`` is **hand-declared**. The drift guard
(``test_diagnostic_codes_is_a_superset_of_every_emittable_code``) asserts it
is disjoint from ``DIAGNOSTIC_CODES`` and that every member is really
emitted; it does not derive emission *order* from emission sites, so a new
post-grading code must be added to the set by hand.
"""

from __future__ import annotations

from .sim_errors import SimError

#: Corner marker naming the fail_on_diagnostic codes that disqualified the solve.
INCONCLUSIVE_DIAGNOSTIC_CODE = "inconclusive"


def require_selectable_code(code: str) -> None:
    """Raise :class:`SimError` unless ``code`` can ever match ``fail_on_diagnostic``.

    A code is selectable when it is in ``sim.DIAGNOSTIC_CODES``. A *valid*
    code that simply never occurs in a given run is fine and stays a no-op --
    a legitimate standing policy, not a mistake.
    """
    # Defined in sim.py, which imports sim_validate (and so this module).
    from .sim import _GRADING_MARKER_CODES, DIAGNOSTIC_CODES

    if code in _GRADING_MARKER_CODES:
        markers = ", ".join(sorted(_GRADING_MARKER_CODES))
        raise SimError(
            f"options.fail_on_diagnostic cannot select {code!r} "
            f"(emitted, never selectable codes: {markers})"
        )
    if code not in DIAGNOSTIC_CODES:
        raise SimError(
            f"options.fail_on_diagnostic names an unknown diagnostic code "
            f"{code!r} (known codes: {', '.join(sorted(DIAGNOSTIC_CODES))})"
        )
