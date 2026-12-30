"""Drivers for the ``klt gen cmos_row`` tests.

``CORPUS`` holds the source SPICE of both families and one ``--params`` file per
corpus case. ``run_row`` runs the CLI in process, ``write_params`` derives a
case with other options and ``corpus_row`` normalizes the same input through
the library.
"""

import json
from pathlib import Path

import klayout.db as kdb

from klayout_tools.cli import main
from klayout_tools.cmos_row import normalize_spice_row

CORPUS = Path(__file__).parent / "data" / "cmos_row" / "corpus"
VARIANTS = {"sky130": "sky130A", "gf180mcu": "gf180mcuD"}
CELLS = ("inv", "nand2", "nor2", "mux2", "dlatch")
ROLES = {
    "rails": {"vdd": "VPWR", "vss": "VGND"},
    "bodies": {"n": "VGND", "p": "VPWR"},
}
#: ``(diffusion, poly, n-well)`` GDS layers of each family.
ACTIVE_LAYERS = {
    "sky130": ((65, 20), (66, 20), (64, 20)),
    "gf180mcu": ((22, 0), (30, 0), (21, 0)),
}


def run_row(capsys, *argv):
    """``klt gen cmos_row ... --format json``: ``(exit code, captured)``."""
    code = main(["gen", "cmos_row", *map(str, argv), "--format", "json"])
    return code, capsys.readouterr()


def write_params(directory, pdk, cell, name="params.json", **extra):
    """A ``--params`` file for one corpus cell, plus ``extra`` params."""
    params = {"netlist": str(CORPUS / f"{pdk}.spice"), "top": cell, **ROLES, **extra}
    path = directory / name
    path.write_text(json.dumps(params))
    return path


def snapshot(directory):
    """Every entry of ``directory``; ``None`` for one that is not a file."""
    return {
        path.name: path.read_bytes() if path.is_file() else None
        for path in directory.iterdir()
    }


def corpus_row(pdk, cell, **options):
    return normalize_spice_row(
        CORPUS / f"{pdk}.spice", top=cell, pdk=pdk, dbu_um=0.001, **ROLES, **options
    )


def read_top(path):
    """The stream as ``(layout, top cell)``; the layout owns the cell."""
    loaded = kdb.Layout()
    loaded.read(str(path))
    return loaded, loaded.top_cell()


def merged(loaded, top, pair):
    return kdb.Region(top.shapes(loaded.layer(*pair))).merged()
