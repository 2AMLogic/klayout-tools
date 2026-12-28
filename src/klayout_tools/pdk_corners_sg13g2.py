"""SG13G2's per-device-family corner decks for ``klt pdk corners`` (issue #10180).

sky130 and gf180mcu keep every process corner in one golden deck, which
:mod:`klayout_tools.pdk` scans directly. IHP-Open-PDK's SG13G2 ships one
corner deck per device family under ``libs.tech/ngspice/models/``
(``cornerMOSlv.lib``, ``cornerMOShv.lib``, ``cornerRES.lib``, ...), and a
section name only means something together with the deck it is read from:
both MOS decks declare ``mos_ss``, while ``cornerRES.lib`` declares
``res_wcs`` and no ``mos_*`` section at all. Selecting ``mos_ss`` therefore
binds the two MOS families and leaves every other family unbound -- the
silent-typical gap ``klt pdk corners`` exists to surface.

The report keeps the shape the other families use. A corner is one section
name; its ``sections`` list has one entry per curated family, each naming the
installed deck (``model_lib``) that family's section is read from, so a
caller can write ``.lib '<model_lib>' <section>`` for exactly the families a
name binds and see which ones it does not.

This lives outside ``pdk.py`` because that file is at its
``file-size-baseline.json`` ceiling; ``pdk.py`` imports the scanner back, the
same shared-utility carve-out as :mod:`klayout_tools.pdk_corner_skew`.
"""

from __future__ import annotations

import os
from typing import Any

from ._text import read_text
from .pdk_corner_skew import _finish_corner, _param_lines, _parse_named_lib_blocks

#: Where the per-family corner decks sit, relative to the variant's
#: ``ngspice`` asset directory.
_MODELS_SUBDIR = "models"

#: The curated grouping: ``(family, deck filename, typical section)`` per
#: device family, checked against IHP-Open-PDK v0.3.0 (2026-12-21). Which
#: deck holds which family, and which of its sections is the typical
#: baseline, is PDK convention that no shipped file states as data
#: (docs/design/pdk-device-corner-metadata-spike.md section 3). Every other
#: section name is read from the installed deck at call time. Family tokens
#: follow the spike's ``device_class`` taxonomy: ``mos`` is split by voltage
#: class because the two MOS decks are selected independently (the HV deck
#: also carries the HV varicap), and ``bjt`` is the HBT deck.
_FAMILY_DECKS: tuple[tuple[str, str, str], ...] = (
    ("mos_lv", "cornerMOSlv.lib", "mos_tt"),
    ("mos_hv", "cornerMOShv.lib", "mos_tt"),
    ("resistor", "cornerRES.lib", "res_typ"),
    ("mim_cap", "cornerCAP.lib", "cap_typ"),
    ("bjt", "cornerHBT.lib", "hbt_typ"),
    ("diode", "cornerDIO.lib", "dio_tt"),
)

#: Section-name suffixes that select a model *variant* of a process corner
#: rather than another corner: ``<section>_mismatch`` adds per-instance
#: mismatch and ``<section>_stat`` global process statistics (see
#: :mod:`klayout_tools.sim_mismatch_sg13g2`). A variant is compared with the
#: same variant of the typical section (``mos_ss_mismatch`` with
#: ``mos_tt_mismatch``), so swapping in the mismatch model alone does not
#: read as a process skew.
_VARIANT_SUFFIXES: tuple[str, ...] = ("_mismatch", "_stat")

#: Cards inside a section that pull a model in: ``.include <file>`` (what
#: v0.3.0's decks use, bare or quoted) and a nested ``.lib <file> <section>``.
_REFERENCE_CARDS = {".include": 1, ".inc": 1, ".lib": 2}


def _model_references(body: str) -> frozenset[tuple[str, ...]]:
    """The model files (and nested sections) a section body pulls in."""
    references = set()
    for line in body.splitlines():
        tokens = line.split()
        operands = _REFERENCE_CARDS.get(tokens[0].lower()) if tokens else None
        if operands is not None:
            references.add(
                tuple(token.strip("\"'") for token in tokens[1 : 1 + operands])
            )
    return frozenset(references)


def _classify(
    name: str, blocks: dict[str, str], typical: str
) -> tuple[str | None, bool]:
    """``(skew, is_baseline)`` for section ``name`` of one family's deck.

    ``skew`` is ``"typical"`` for the family's typical section (or the
    typical section of the same model variant) and for an unchanged copy of
    it, ``"skewed"`` when the section pulls in different models, ``"param"``
    when it pulls in the same models under different ``.param`` values, and
    ``None`` when the deck has no typical section to compare with.
    ``is_baseline`` says whether ``name`` *is* that typical section, which
    is what makes a corner the typical one.
    """
    variant = next((s for s in _VARIANT_SUFFIXES if name.endswith(s)), "")
    baseline = typical + variant if typical + variant in blocks else typical
    if baseline not in blocks:
        return None, False
    if name == baseline:
        return "typical", True
    body, reference = blocks[name], blocks[baseline]
    if _model_references(body) != _model_references(reference):
        return "skewed", False
    if _param_lines(body) != _param_lines(reference):
        return "param", False
    return "typical", False


def scan_sg13g2_corners(ngspice_dir: str) -> tuple[str, list[dict[str, Any]], str]:
    """Scan the installed per-family corner decks under ``ngspice_dir``.

    Returns ``(status, corners, resolved_via)`` in
    :func:`klayout_tools.pdk.list_corners`' vocabulary. ``status`` is
    ``"no_model_deck"`` when none of the curated decks is installed and
    ``"ok"`` otherwise, including when the decks that are installed declare
    no section.

    ``corners`` has one entry per distinct section name, in deck order. Each
    carries one ``{family, section, skew, model_lib}`` per curated family:
    ``model_lib`` is the family's installed deck (``None`` when the install
    lacks it), and ``section``/``skew`` are ``None`` when that deck does not
    declare the name, which is how every other family reads at ``mos_ss``.
    """
    models_dir = os.path.join(ngspice_dir, _MODELS_SUBDIR)
    decks: list[tuple[str, str | None, dict[str, str], str]] = []
    found: list[str] = []
    missing: list[str] = []
    for family, filename, typical in _FAMILY_DECKS:
        deck_path = os.path.join(models_dir, filename)
        text = read_text(deck_path)
        if text is None:
            missing.append(filename)
            decks.append((family, None, {}, typical))
        else:
            found.append(filename)
            decks.append((family, deck_path, _parse_named_lib_blocks(text), typical))
    if not found:
        return (
            "no_model_deck",
            [],
            f"no per-family corner deck ({', '.join(missing)}) found under "
            f"{models_dir}",
        )

    names = dict.fromkeys(name for _, _, blocks, _ in decks for name in blocks)
    corners: list[dict[str, Any]] = []
    for name in names:
        sections: list[dict[str, Any]] = []
        baselines: list[bool] = []
        for family, path, blocks, typical in decks:
            entry: dict[str, Any] = {
                "family": family,
                "section": None,
                "skew": None,
                "model_lib": path,
            }
            if name in blocks:
                skew, is_baseline = _classify(name, blocks, typical)
                entry.update(section=name, skew=skew)
                baselines.append(is_baseline)
            sections.append(entry)
        corners.append(_finish_corner(name, sections, all(baselines)))

    families = "/".join(family for family, _, _ in _FAMILY_DECKS)
    resolved_via = (
        f"curated per-family deck grouping ({families}) + live scan of "
        f"{', '.join(found)} under {models_dir}"
    )
    if missing:
        resolved_via += f"; not installed: {', '.join(missing)}"
    return "ok", corners, resolved_via
