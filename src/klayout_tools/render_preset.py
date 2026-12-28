"""Built-in ``--preset`` palettes for ``klt render``.

``klt render --preset showcase --pdk <deck>`` (issue #9383) styles a render
with a curated, packaged KLayout ``.lyp`` for one open-PDK deck, so a
community-shareable top-level image needs no hand-written palette. This
module is only the vocabulary and the lookup:

* :data:`PRESETS` and :data:`PRESET_DECKS` are the accepted values;
* :func:`resolve_preset` checks the ``--preset``/``--pdk``/``--lyp``
  combination and returns the :class:`PresetPalette` selected, with the
  path of its packaged ``.lyp`` (``render_presets/<preset>_<deck>.lyp``,
  shipped as package data).

The caller then hands that path through the ordinary ``lyp`` path
(``check_layer_props_path`` / ``LayoutView.load_layer_props``), so a preset
is loaded exactly like a user's own file and no second palette-loading
code exists.

Each packaged ``.lyp`` names, in its header comment, the open-PDK source
files and release its layer numbers were cross-checked against. Only layer
numbers and names come from the PDKs; the colors are klayout-tools' own.
"""

from __future__ import annotations

import os
from typing import NamedTuple

#: Built-in palettes ``--preset`` accepts. ``showcase``: a distinct I/O
#: padring, core substrate and metal stack, with the deck's marker layers
#: hidden (``docs/cli/render.md``, "Built-in palettes").
PRESETS = ("showcase",)

#: Open-PDK decks that ship a palette for every entry of :data:`PRESETS`
#: (``--pdk``).
PRESET_DECKS = ("sky130", "gf180mcu", "ihp-sg13g2")

#: Directory holding the packaged palettes, next to this module, so a wheel
#: install finds it without a source checkout (the ``decks/`` convention).
_PRESET_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "render_presets")


class PresetPalette(NamedTuple):
    """A built-in palette selected by ``--preset``/``--pdk``."""

    name: str
    pdk: str
    path: str


def preset_path(preset: str, pdk: str) -> str:
    """The packaged ``.lyp`` of *preset* for *pdk* (not checked to exist)."""
    return os.path.join(_PRESET_DIR, f"{preset}_{pdk}.lyp")


def resolve_preset(
    preset: str | None,
    pdk: str | None,
    lyp: str | None,
    error_cls: type[Exception],
) -> PresetPalette | None:
    """Return the built-in palette the three palette options select, or
    ``None`` when no preset was asked for.

    ``preset`` and ``pdk`` are the ``--preset``/``--pdk`` values and ``lyp``
    the ``--lyp`` value. ``None`` comes back when both ``preset`` and
    ``pdk`` are ``None``, whatever ``lyp`` is, so a call without the preset
    options behaves exactly as before they existed.

    Otherwise the combination is checked and every violation raises
    ``error_cls`` with a message naming the flag, which the CLI turns into
    exit ``1`` with a clean error:

    * ``preset`` must be one of :data:`PRESETS` and ``pdk`` one of
      :data:`PRESET_DECKS` (the CLI's ``choices`` already stop an unknown
      value at exit ``2``; this is for library callers);
    * ``pdk`` without ``preset`` is an error, not a silent no-op;
    * ``preset`` cannot be combined with ``lyp``: one palette source;
    * ``preset`` requires ``pdk``, since a palette is per deck.

    A preset whose packaged ``.lyp`` is missing from the install is an
    error too, rather than a fallback to KLayout's default styles.
    """
    if preset is None and pdk is None:
        return None
    if preset is not None and preset not in PRESETS:
        raise error_cls(
            f"invalid --preset {preset!r} (expected one of: {', '.join(PRESETS)})"
        )
    if pdk is not None and pdk not in PRESET_DECKS:
        raise error_cls(
            f"invalid --pdk {pdk!r} (expected one of: {', '.join(PRESET_DECKS)})"
        )
    if preset is None:
        raise error_cls(f"--pdk requires --preset (one of: {', '.join(PRESETS)})")
    if lyp is not None:
        raise error_cls("--preset cannot be combined with --lyp (one palette source)")
    if pdk is None:
        raise error_cls(f"--preset requires --pdk (one of: {', '.join(PRESET_DECKS)})")
    path = preset_path(preset, pdk)
    if not os.path.isfile(path):
        raise error_cls(f"built-in palette not installed: {path}")
    return PresetPalette(preset, pdk, path)
