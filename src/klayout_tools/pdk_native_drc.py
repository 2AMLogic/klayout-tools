"""PDK-native DRC *family main script* resolution (issue #4002).

Split out of :mod:`klayout_tools.pdk` to keep that module under its per-file
size ceiling; :func:`pdk.drc_deck_file` keeps the variant-named-deck contract.
:func:`native_drc_sibling_deck` (issue #9294) locates a named sibling deck in
the same directory and :data:`OPT_IN_SIBLING_DECKS` declares which ``-rd``
global opts into it; ``cli/_drc_native`` owns the selection itself.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from . import pdk

#: Family main scripts that need ``-rd`` globals to select a variant
#: (issue #4002): script name -> (minimum standalone KLayout version, name of
#: the ``-rd`` global that selects the variant). The floor is the PDK's own
#: README note (parallel runners need 0.30.9); KLayout 0.28.16 was observed
#: aborting this deck with "Heap lost: the DeepShapeStore container no longer
#: exists".
_NATIVE_MAIN_SCRIPTS: dict[str, tuple[str, str]] = {
    "gf180mcu.drc": ("0.30.9", "variant"),
}

#: Sibling decks a truthy ``--deck-var`` opts into (issue #9294), keyed by the
#: PDK variant. sky130A's variant-named ``sky130A.lydrc`` sets its section
#: switches as Ruby constants (``FEOL = false``), so a ``feol`` ``-rd`` global
#: reaches a deck that never reads it and the MiM ``capm.*`` rules, which sit
#: in the FEOL section, cannot run through it. The sibling ``sky130A_mr.drc``
#: reads ``$feol``/``$beol``/``$offgrid`` but defaults each to false, so
#: ``deck_vars_defaulted`` names the sections the default deck keeps on and an
#: opt-in run supplies unless the caller set them. Never selected on its own:
#: the two decks differ in rule inventory and implementation.
#:
#: ``since`` is the first klt release whose ``klt drc`` makes the selection
#: (issue #11421): a klt older than that has no entry to consult, ignores the
#: global and runs the variant-named deck, so a request using the opt-in is
#: refused on a runner below it rather than silently run another deck.
OPT_IN_SIBLING_DECKS: dict[str, dict[str, Any]] = {
    "sky130A": {
        "global": "feol",
        "sibling": "sky130A_mr.drc",
        "deck_vars_defaulted": {"beol": "true", "offgrid": "true"},
        "since": "0.10.1",
    },
}

#: Values that leave an opt-in global off -- the sibling's own
#: ``$feol == "0" || $feol == "false"`` test, matched without regard to case.
OPT_IN_OFF_VALUES = ("0", "false")


def native_drc_sibling_deck(
    name: str, variant: str | None = None, root: str | None = None
) -> str | None:
    """Resolve the named sibling deck ``name`` in the deck directory
    :func:`.pdk.drc_deck_file` resolves for ``variant``/``root`` (issue #9294).

    open_pdks stages sky130's decks side by side in
    ``libs.tech/klayout/drc/``: the variant-named ``<variant>.lydrc`` and
    siblings such as ``sky130A_mr.drc``. This returns the absolute path of a
    *readable* ``name`` in that one directory -- the same
    :func:`.pdk.find_pdk` root precedence and the same ``drc/``-then-
    ``tech/drc/`` lookup as the variant-named deck, so a sibling is never
    taken from an install other than the one that deck resolves in.

    Returns ``None`` when the resolved variant ships no ``klayout`` asset
    directory, no deck directory, or no readable file of that name -- never
    a path ``klayout -r`` could not read. Raises
    :class:`.pdk.PdkNotFoundError` as :func:`.pdk.find_pdk` does.
    """
    info = pdk.find_pdk(variant=variant, root=root)
    klayout_dir = info["assets"]["klayout"]
    if klayout_dir is None:
        return None
    drc_dir = pdk._klayout_drc_dir(klayout_dir)
    if drc_dir is None:
        return None
    candidate = os.path.join(drc_dir, name)
    if os.path.isfile(candidate) and os.access(candidate, os.R_OK):
        return candidate
    return None


def gf180_main_path(deck_file: str) -> str | None:
    """Resolve a GF180 main runner in an installed PDK or a copied rule framework."""
    deck = Path(deck_file).resolve()
    if deck.name == "gf180mcu.drc" and (
        deck.match("gf180mcu*/libs.tech/klayout/tech/drc/gf180mcu.drc")
        or deck.match("gf180mcu*/libs.tech/klayout/drc/gf180mcu.drc")
        or (
            deck.with_name("rule_framework.rb").is_file()
            and deck.with_name("options.rb").is_file()
        )
    ):
        return str(deck)
    return None


def native_drc_main_script(
    variant: str | None = None, root: str | None = None
) -> dict[str, Any] | None:
    """Resolve a PDK-native DRC *family main script* that
    :func:`.pdk.drc_deck_file` does not find (issue #4002).

    gf180mcu ships ``tech/drc/gf180mcu.drc``: one ready-to-run script for all
    metal stacks, which reads a ``variant`` ``-rd`` global (``gf180mcuD``,
    ...). Returns ``{"deck_file", "deck_vars", "min_klayout_version",
    "kind", "variant"}`` -- ``deck_vars`` being the defaults the caller must
    pass as ``-rd`` -- or ``None`` when the variant ships no such script.
    Raises :class:`.pdk.PdkNotFoundError` as :func:`.pdk.find_pdk` does.
    """
    info = pdk.find_pdk(variant=variant, root=root)
    klayout_dir = info["assets"]["klayout"]
    if klayout_dir is None:
        return None
    drc_dir = pdk._klayout_drc_dir(klayout_dir)
    if drc_dir is None:
        return None
    for name, (min_version, var_name) in _NATIVE_MAIN_SCRIPTS.items():
        candidate = os.path.join(drc_dir, name)
        if os.path.isfile(candidate) and str(info["variant"]).startswith(
            name.removesuffix(".drc")
        ):
            return {
                "kind": "pdk_main_script",
                "deck_file": candidate,
                "deck_vars": {var_name: str(info["variant"])},
                "min_klayout_version": min_version,
                "variant": info["variant"],
            }
    return None
