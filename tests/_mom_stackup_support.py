"""Shared fixtures for the `klt mom` `stackup_from_pdk` tests (issues #1617, #10063).

Fabricated hermetic PDK installs (the same pattern as
`tests/test_pdk_stackup.py`) and a minimal GDS layout writer, shared by
`tests/test_mom_stackup_from_pdk.py` and
`tests/test_mom_stackup_from_pdk_variants.py`. Nothing here is a test.
"""

from functools import partial

import klayout.db as kdb

from helpers.pdk_install_fixtures import make_install

_make_install = partial(make_install, assets=("libs_ref",))


def _write_tech_lef(variant_dir, cell_library, corner, layers_text):
    techlef_dir = variant_dir / "libs.ref" / cell_library / "techlef"
    techlef_dir.mkdir(parents=True, exist_ok=True)
    (techlef_dir / f"{cell_library}__{corner}.tlef").write_text(
        layers_text, encoding="utf-8"
    )


#: Per-corner `met1` sheet resistance, verbatim from a real sky130A install --
#: same figures `tests/test_pdk_stackup.py` uses, so `corner` selection is
#: checked against a real published spread, not an invented one.
_MET1_RPERSQ = {"min": 0.105, "nom": 0.125, "max": 0.145}


def _sky130_layers(corner):
    return f"""\
LAYER met1
  TYPE ROUTING ;
  THICKNESS 0.35 ;
  RESISTANCE RPERSQ {_MET1_RPERSQ[corner]} ;
END met1

LAYER via
  TYPE CUT ;
  WIDTH 0.15 ;
  RESISTANCE 4.50 ;
END via
"""


def _sky130_install(root, corners=("min", "nom", "max"), library="sky130_fd_sc_hd"):
    variant_dir = _make_install(root, "sky130A")
    for corner in corners:
        _write_tech_lef(variant_dir, library, corner, _sky130_layers(corner))
    return variant_dir


def _um(v: float) -> int:
    return int(round(v / 0.001))


def _write_layout(path, layers):
    """A minimal GDS with one box per (layer, datatype) in ``layers``."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    for layer, datatype in layers:
        top.shapes(layout.layer(layer, datatype)).insert(
            kdb.Box.new(_um(0), _um(0), _um(2), _um(2))
        )
    layout.write(str(path))
