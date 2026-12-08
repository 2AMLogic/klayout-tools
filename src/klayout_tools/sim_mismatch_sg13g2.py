"""ihp-sg13g2 section-selected mismatch families: table and section resolver.

ihp-sg13g2 selects per-instance mismatch with a process-corner *section* of
each device family's own corner library (``mos_tt_mismatch``,
``res_typ_mismatch``, ``cap_typ_mismatch``, ``hbt_typ_mismatch``, ...), so
:func:`_sg13g2_section_activity` judges each family in
:data:`_SG13G2_SECTION_FAMILIES` from its own sections only. The rest of the
issue #355 machinery behind the ``family_mismatch`` report -- the static
per-``(pdk_family, device_family)`` table, device-family detection, the
``.include`` scan and the report -- stays in ``sim_mismatch_activity``.

Moved verbatim out of ``sim_mismatch_activity`` (issue #9494) so that module
stays under its per-file size ratchet; re-exported there, so
``klayout_tools.sim_mismatch_activity.<name>`` keeps working. A strict leaf:
nothing here imports another ``klayout_tools`` module.
"""

from __future__ import annotations

from typing import Any

#: ihp-sg13g2 device families whose per-instance mismatch a process-corner
#: *section* selects, each from that family's own corner library -- MOS in
#: ``cornerMOSlv/hv.lib`` (``mos_<c>`` / ``mos_<c>_mismatch``), resistors in
#: ``cornerRES.lib`` (``res_<c>`` / ``res_<c>_mismatch``), MIM capacitors in
#: ``cornerCAP.lib`` (``cap_<c>`` / ``cap_<c>_mismatch``) and HBTs in
#: ``cornerHBT.lib`` (``hbt_<c>`` / ``hbt_<c>_mismatch``). ``prefix`` picks
#: the family's sections out of a request that names sections of several
#: families (:func:`_sg13g2_section_activity`); the other keys are note text.
_SG13G2_SECTION_FAMILIES: dict[str, dict[str, str]] = {
    "mosfet": {
        "prefix": "mos_",
        "label": "MOS",
        "mechanism": "which includes the agauss() mismatch subcircuits",
        "plain": (
            "plain mos_<corner> and mos_tt_stat sections carry no per-instance mismatch"
        ),
        "example": "mos_tt_mismatch",
    },
    "resistor": {
        "prefix": "res_",
        "label": "resistor",
        "mechanism": (
            "which includes resistors_mod_mismatch.lib, whose nsmm_* terms "
            "are per-instance gauss() draws gated on mm_ok"
        ),
        "plain": (
            "plain res_<corner> and res_typ_stat sections carry no "
            "per-instance mismatch (their nsmm_* terms are the constant 1)"
        ),
        "example": "res_typ_mismatch",
    },
    "capacitor": {
        "prefix": "cap_",
        "label": "capacitor",
        "mechanism": (
            "which includes capacitors_mod_mismatch.lib, whose cap_carea_mm "
            "term is a per-instance agauss() draw gated on mm_ok"
        ),
        "plain": (
            "plain cap_<corner> and cap_typ_stat sections carry no "
            "per-instance mismatch (their cap_cmim/cap_rfcmim subcircuits "
            "use a constant scale)"
        ),
        "example": "cap_typ_mismatch",
    },
    "bipolar": {
        "prefix": "hbt_",
        "label": "HBT",
        "mechanism": (
            "which includes sg13g2_hbt_mod_mismatch.lib, whose npn13G2* "
            "subcircuits draw a per-instance qarea agauss() gated on mm_ok"
        ),
        "plain": (
            "plain hbt_<corner> and hbt_typ_stat sections carry no "
            "per-instance mismatch (their npn13G2* subcircuits set no qarea)"
        ),
        "example": "hbt_typ_mismatch",
    },
}


def _sg13g2_section_activity(
    family: str, sections: list[str] | None
) -> dict[str, Any] | None:
    """Section-dependent sg13g2 activity for ``family`` (``"mosfet"`` /
    ``"resistor"`` / ``"capacitor"`` / ``"bipolar"``, the keys of
    :data:`_SG13G2_SECTION_FAMILIES`), or ``None`` to keep the static table
    entry (issues #2961, #9479, #9494).

    A request names process sections of several device families at once
    (``mos_tt_mismatch``, ``res_typ_mismatch``, ``cap_typ_mismatch``,
    ``hbt_typ_mismatch``, ``dio_tt``, ...), so only the
    sections carrying the family's own prefix decide its answer: every one a
    ``*_mismatch`` section -> active, none -> inactive, no section of the
    family at all -> ``None`` (the static "section unknown" entry). A mix of
    the family's own sections also reports ``active: None`` -- mismatch is
    live at some selected corners and not others -- but with its own note
    naming the sections on each side (issue #9495): they were read and
    understood, so the static entry's "set corners.process" would mislead.
    IHP's corner libraries include the per-instance mismatch models only in
    ``<prefix><corner>_mismatch`` sections; the plain and ``*_stat``
    sections carry none."""
    spec = _SG13G2_SECTION_FAMILIES[family]
    own = [name for name in sections or () if name.lower().startswith(spec["prefix"])]
    if not own:
        return None
    names = sorted(set(own))
    mismatch_names = [name for name in names if name.lower().endswith("_mismatch")]
    plain_names = [name for name in names if not name.lower().endswith("_mismatch")]
    listed = ", ".join(names)
    label = spec["label"]
    headline = f"{label[:1].upper()}{label[1:]} per-instance mismatch"
    if not plain_names:
        return {
            "active": True,
            "note": (
                f"{headline} is active: every selected {spec['prefix']}* "
                f"process section is a *_mismatch section ({listed}), "
                f"{spec['mechanism']} "
                "(see docs/cli/sim.md's 'Known-good mismatch mechanisms')."
            ),
        }
    if not mismatch_names:
        return {
            "active": False,
            "note": (
                f"No selected {spec['prefix']}* process section ({listed}) "
                f"is a *_mismatch section; {spec['plain']}, so no {label} "
                f"mismatch is sampled -- select e.g. {spec['example']} via "
                "corners.process."
            ),
        }
    return {
        "active": None,
        "note": (
            f"{headline} is active at some selected corners and not others: "
            f"the selected {spec['prefix']}* process sections disagree "
            f"(*_mismatch sections: {', '.join(mismatch_names)}; "
            f"plain: {', '.join(plain_names)}). A request that mixes them has "
            "no single answer; selecting *_mismatch sections at every corner, "
            "or at none, gives one (see docs/cli/sim.md's 'Known-good mismatch "
            "mechanisms')."
        ),
    }
