"""The synthetic deck of ``tests/test_lvs_runset_layout_ties*.py`` (issue
#11557): one NMOS over a labelled well and a two-terminal resistor-class tap
from the rail to the well, the shape IHP's ``ptap1``/``ntap1`` extract to.

Shared by the hermetic module and the real-binary module so neither carries
a copy of the other's preamble.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers import lvs_runset_fixtures as fx

CATEGORY = "hints.layout_short_nets_applied"

#: One NMOS whose body is the labelled well ``sub``, one tap from ``vss`` to
#: ``sub``, and -- unless omitted -- a second tap from ``vss`` to an isolated
#: well ``sub2``. The tap is a two-terminal resistor-class device, the way
#: IHP's ``ptap1``/``ntap1`` extract.
DECK = """source($input, $topcell)
schematic($schematic)
report_lvs($report)
active = input(1, 0)
poly = input(2, 0)
cont = input(6, 0)
metal = input(8, 0)
bulk = input(9, 0)
tie = input(10, 0)
gate = active & poly
sd = active - poly
class TapClass < RBA::DeviceClassResistor
  def initialize
    super
    clear_terminals
    clear_parameters
    add_terminal(RBA::DeviceTerminalDefinition.new("TIE"))
    add_terminal(RBA::DeviceTerminalDefinition.new("WELL"))
  end
end
extract_devices(mos4("NMOS"), {"SD"=>sd,"G"=>gate,"tG"=>poly,"W"=>bulk})
extract_devices(diode("ptap1", TapClass), {"P"=>tie,"N"=>bulk})
connect(sd, cont)
connect(poly, cont)
connect(tie, cont)
connect(cont, metal)
connect(metal, metal)
connect(metal, labels(8, 25))
connect(bulk, labels(9, 25))
align
netlist.make_top_level_pins
schematic.make_top_level_pins
compare && flag_missing_ports
"""

REFERENCE = ".subckt TOP d g vss\nM1 d g vss vss NMOS L=0.2u W=0.4u\n.ends\n"

#: A body net the schematic names but does not tie, for the reference-side
#: join of ``hints.short_nets.nets`` (issue #9731) beside the layout-side tie.
BODY_REFERENCE = ".subckt TOP d g vss\nM1 d g vss body NMOS L=0.2u W=0.4u\n.ends\n"

TIE = {"layout_short_nets": {"nets": [["vss", "sub"]]}}
#: A selected abstract cell, for composing the wrapper with the name binding.
CELL = "gf180mcu_fd_io__asig_5p0"
OPTION = "abstract_cell_name_binding"


def _two_class_deck() -> str:
    """:data:`DECK` with a second tap class, ``ntap1``, drawn on layer 11."""
    deck = DECK
    for line, added in (
        ("tie = input(10, 0)\n", "tie2 = input(11, 0)\n"),
        ("connect(tie, cont)\n", "connect(tie2, cont)\n"),
        (
            'extract_devices(diode("ptap1", TapClass), {"P"=>tie,"N"=>bulk})\n',
            'extract_devices(diode("ntap1", TapClass), {"P"=>tie2,"N"=>bulk})\n',
        ),
    ):
        deck = deck.replace(line, line + added)
    return deck


def _layout(
    path: Path,
    *,
    second_tap: bool = True,
    second_name: str | None = "sub2",
    sub_label: bool = True,
    second_layer: int = 10,
) -> None:
    """``sub_label=False`` / ``second_name=None`` leave that well unlabelled."""
    ly = kdb.Layout()
    ly.dbu = 0.001
    top = ly.create_cell("TOP")

    def box(layer: int, *coords: int) -> None:
        top.shapes(ly.layer(layer, 0)).insert(kdb.Box(*coords))

    def text(layer: int, name: str, x: int, y: int) -> None:
        top.shapes(ly.layer(layer, 25)).insert(kdb.Text(name, x, y))

    def tap(x: int, layer: int = 10) -> None:
        box(layer, x, -1700, x + 500, -1200)
        box(6, x + 150, -1550, x + 350, -1350)
        box(8, x, -1700, x + 500, -1200)

    box(9, -1000, -2500, 8000, 4000)
    if sub_label:
        text(9, "sub", 7000, 3500)
    box(1, 0, 0, 1000, 400)
    box(2, 400, -100, 600, 500)
    for left in (100, 700):
        box(6, left, 100, left + 200, 300)
    box(6, 450, 150, 550, 250)
    box(8, 100, -1700, 300, 300)  # source, down to the tap rail
    box(8, 100, -1700, 5500, -1200)
    tap(5000)
    text(8, "vss", 2500, -1450)
    box(8, 700, 100, 2000, 300)
    text(8, "d", 1500, 200)
    box(8, 450, 150, 550, 700)
    box(8, 550, 600, 2000, 700)
    text(8, "g", 1500, 650)
    if second_tap:
        box(9, 10000, -2500, 14000, 4000)
        if second_name is not None:
            text(9, second_name, 13000, 3500)
        box(8, 5500, -1700, 11500, -1200)
        tap(11000, second_layer)
    ly.write(str(path))


def request(
    tmp_path: Path,
    *,
    hints: dict | None = None,
    reference: str = REFERENCE,
    second_tap: bool = True,
    second_name: str | None = "sub2",
    sub_label: bool = True,
    second_class: str = "ptap1",
) -> dict:
    request = json.loads(fx.request(tmp_path, 1))
    gds = tmp_path / "tie.gds"
    _layout(
        gds,
        second_tap=second_tap,
        second_name=second_name,
        sub_label=sub_label,
        second_layer=10 if second_class == "ptap1" else 11,
    )
    (tmp_path / "ref.sp").write_text(reference)
    (tmp_path / "pdk.lvs").write_text(
        DECK if second_class == "ptap1" else _two_class_deck()
    )
    request["layout"] = {"file": str(gds), "top": "TOP"}
    request["reference"] = {"netlist": str(tmp_path / "ref.sp")}
    if hints is not None:
        request["hints"] = hints
    return request


def warnings(report: dict) -> list[dict]:
    return [m for m in report["mismatches"] if m["category"] == CATEGORY]


needs_klayout = pytest.mark.skipif(
    shutil.which("klayout") is None, reason="klayout binary absent"
)
