"""Small SKY130 switch layouts and the measurement call shared by the
``--on-resistance-*`` test modules (issue #12011)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import klayout.db as kdb

from klayout_tools.extract import run_extract

_EXAMPLE = Path(__file__).parents[1] / "examples" / "on-resistance" / "switch_array.py"
_SPEC = importlib.util.spec_from_file_location("switch_array", _EXAMPLE)
assert _SPEC is not None and _SPEC.loader is not None
switch_array = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(switch_array)

DIFF, NSDM, POLY, LICON = (65, 20), (93, 44), (66, 20), (66, 44)
LI1, MCON, MET1, LVTN = (67, 20), (67, 44), (68, 20), (125, 44)
NWELL, PSDM = (64, 20), (94, 20)
CHANNEL = "class=nfet,ohm_um=1000,contact_ohm=100"


class _Draw:
    def __init__(self) -> None:
        self.layout = kdb.Layout()
        self.layout.dbu = 0.001
        self.top = self.layout.create_cell("TOP")

    def rect(self, layer, x0, y0, x1, y1) -> None:
        self.top.shapes(self.layout.layer(*layer)).insert(kdb.Box(x0, y0, x1, y1))

    def label(self, layer, name, x, y) -> None:
        self.top.shapes(self.layout.layer(layer, 5)).insert(kdb.Text(name, x, y))

    def cut(self, layer, x, y) -> None:
        self.rect(layer, x - 85, y - 85, x + 85, y + 85)

    def finger(self, y=0, width=1000, contacts=(500,)) -> None:
        """One nfet: source region left of the gate, drain region right."""
        self.rect(DIFF, 0, y, 1600, y + width)
        self.rect(NSDM, -150, y - 150, 1750, y + width + 150)
        self.rect(POLY, 700, y - 200, 900, y + width + 200)
        for x in (250, 1350):
            for offset in contacts:
                self.cut(LICON, x, y + offset)


def _pads(draw: _Draw, height=900) -> None:
    draw.rect(LI1, 100, 100, 400, height)
    draw.rect(LI1, 1200, 100, 1500, height)
    draw.label(67, "S", 250, 200)
    draw.label(67, "D", 1350, 200)
    draw.label(66, "G", 800, -100)


PAD_PORTS = (
    "name=A,net=S,layer=metal0,box=0.1:0.1:0.4:0.9",
    "name=B,net=D,layer=metal0,box=1.2:0.1:1.5:0.9",
)


def _measure(
    tmp_path,
    layout,
    ports=PAD_PORTS,
    channels=(CHANNEL,),
    parasitics_file=None,
    **extra,
):
    path = tmp_path / "switch.gds"
    layout.write(str(path))
    request = {"ports": list(ports), "channels": list(channels), "current_a": 0.01}
    request.update(extra)
    report = run_extract(
        str(path),
        "sky130",
        output=str(tmp_path / "switch.spice"),
        parasitics=True,
        parasitics_file=parasitics_file,
        on_resistance=request,
    )
    return report["on_resistance"]


def _codes(block):
    return [d["code"] for d in block["diagnostics"]]


def _one_finger():
    draw = _Draw()
    draw.finger()
    _pads(draw)
    return draw


def _array(tmp_path, fingers, **extra):
    return _measure(
        tmp_path,
        switch_array.switch_array(fingers),
        ports=switch_array.ports(fingers),
        channels=("class=nfet,ohm_um=2000,contact_ohm=150",),
        **extra,
    )


def _by(entries, key):
    return {entry[key]: entry for entry in entries}


def _refused(block, code):
    assert block["status"] == "unsupported"
    assert block["resistance_ohm"] is None
    assert code in _codes(block), block["diagnostics"]
