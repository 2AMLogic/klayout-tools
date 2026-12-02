"""Layout fixtures for the gf180mcu DNWELL poly-resistor tests (issue #8355).

Shared by `test_gf180mcu_ppolyf_dw.py` (extraction) and
`test_gf180mcu_ppolyf_dw_lvs.py` (LVS and native cross-checks). Each layout
reuses the 4 um x 4 um body of `test_gf180mcu_ppolyf_6p0.py`.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import klayout.db as kdb

from klayout_tools import pdk
from klayout_tools.extract import run_extract

DBU_UM = 0.001
SIDE_UM = 4.0  # 4 um x 4 um body -> 1 square, R == sheet rho
RHO = {"1k": 1000.0, "2k": 2000.0, "3k": 3000.0}
FLAVOURS = ("1k", "2k", "3k")
DNWELL = (12, 0)
PITCH_UM = 12.0  # vertical spacing between resistors (and their wells)

#: Right edge of the DNWELL relative to the 4 um body at x = 4..8 um, for the
#: boundary sweep: outside (left of the left head), just touching the body's
#: left edge, 1 um and 2 um into the body (full enclosure: `enclosed_gds`).
EDGES = {"outside": 2.0, "touching": 4.0, "in_1um": 5.0, "in_2um": 6.0}


def box(x0: float, y0: float, x1: float, y1: float) -> kdb.Box:
    return kdb.Box(*(round(v / DBU_UM) for v in (x0, y0, x1, y1)))


class Cell:
    def __init__(self) -> None:
        self.layout = kdb.Layout()
        self.layout.dbu = DBU_UM
        self.top = self.layout.create_cell("RES")

    def draw(self, layer: tuple[int, int], box: kdb.Box) -> None:
        self.top.shapes(self.layout.layer(*layer)).insert(box)

    def contact(self, x: float, y: float, name: str | None) -> None:
        """A contact under a Metal1 pad, optionally labelled `name`."""
        self.draw((33, 0), box(x - 0.11, y - 0.11, x + 0.11, y + 0.11))
        self.draw((34, 0), box(x - 0.4, y - 0.4, x + 0.4, y + 0.4))
        if name is not None:
            text = kdb.Text(name, kdb.Trans(round(x / DBU_UM), round(y / DBU_UM)))
            self.top.shapes(self.layout.layer(34, 10)).insert(text)

    def resistor(
        self, y0: float, pins: tuple[str, str], dualgate: bool, sab: bool = True
    ) -> None:
        """One 4x4 um high-sheet-rho body at height `y0` with contacted,
        labelled poly heads, as in `test_gf180mcu_ppolyf_6p0.py`."""
        self.draw((30, 0), box(0, y0, 12, y0 + SIDE_UM))  # Poly2 bar
        self.draw((110, 5), box(4, y0, 8, y0 + SIDE_UM))  # RES_MK -> L = 4 um
        marked = box(3.8, y0 - 0.2, 8.2, y0 + SIDE_UM + 0.2)
        layers = ((49, 0),) * sab + ((62, 0),) + ((55, 0),) * dualgate
        for layer in layers:
            self.draw(layer, marked)  # SAB, Resistor[, Dualgate]
        self.contact(1.0, y0 + 2.0, pins[0])
        self.contact(11.0, y0 + 2.0, pins[1])

    def enclosing_well(
        self, y0: float, tap: str | None, mask: tuple[int, int] | None = None
    ) -> None:
        """A DNWELL enclosing the resistor at `y0`, with a contacted N+ tap at
        x = 14 um labelled `tap` (no tap when `None`). `mask` covers only the
        tap with one extra layer."""
        self.draw(DNWELL, box(-2, y0 - 2, 16, y0 + SIDE_UM + 2))
        if tap is None:
            return
        tap_box = box(13.5, y0 + 1.5, 14.5, y0 + 2.5)
        self.draw((22, 0), tap_box)  # Comp
        self.draw((32, 0), box(13.3, y0 + 1.3, 14.7, y0 + 2.7))  # Nplus
        if mask is not None:
            self.draw(mask, box(13.2, y0 + 1.2, 14.8, y0 + 2.8))
        self.contact(14.0, y0 + 2.0, tap)

    def write(self, path: Path) -> str:
        self.layout.write(str(path))
        return str(path)


def pins(index: int) -> tuple[str, str]:
    return f"R{chr(65 + 2 * index)}", f"R{chr(66 + 2 * index)}"


def enclosed_gds(
    path: Path,
    dualgates: tuple[bool, ...],
    bridge: bool = False,
    sab: bool = True,
    mask: tuple[int, int] | None = None,
) -> str:
    """One fully enclosed resistor per `dualgates` entry, each in its own
    DNWELL island with a tap labelled W1, W2, ...; `bridge` joins the
    islands with one more DNWELL rectangle and nothing else."""
    cell = Cell()
    for index, dualgate in enumerate(dualgates):
        y0 = index * PITCH_UM
        cell.resistor(y0, pins(index), dualgate, sab=sab)
        cell.enclosing_well(y0, f"W{index + 1}", mask=mask)
    if bridge:
        cell.draw(DNWELL, box(14, 5, 16, PITCH_UM * (len(dualgates) - 1) - 1))
    return cell.write(path)


def boundary_gds(path: Path, edge: str, dualgate: bool) -> str:
    """The resistor with a DNWELL whose right edge sits at `EDGES[edge]`."""
    cell = Cell()
    cell.resistor(0.0, pins(0), dualgate)
    cell.draw(DNWELL, box(-6, -2, EDGES[edge], SIDE_UM + 2))
    return cell.write(path)


def dw_class(flavour: str, dualgate: bool, inside: bool) -> str:
    return f"ppolyf_u_{flavour}" + "_6p0" * dualgate + "_dw" * inside


def extract(gds: str, tmp_path: Path, poly_res: str = "1k") -> dict:
    return run_extract(
        gds,
        "gf180mcu",
        output=str(tmp_path / f"out_{poly_res}.spice"),
        deck_options={"poly_res": poly_res},
    )


def resistors(report: dict) -> list[dict]:
    return [d for d in report["devices"] if d["class"].startswith("ppolyf_u")]


def native_deck() -> str | None:
    if shutil.which("klayout") is None:
        return None
    try:
        return pdk.lvs_deck_file(variant="gf180mcuD")
    except pdk.PdkNotFoundError:
        return None


NATIVE_DECK = native_deck()


def run_native(gds: str, poly_res: str = "1k") -> dict:
    from helpers.extract_klayout_oracle import run_extract_klayout_engine

    return run_extract_klayout_engine(
        gds,
        NATIVE_DECK,
        timeout_s=180.0,
        extra_rd={"poly_res": poly_res, "consider_dn_dw_features": "true"},
        bare_length_area_units=False,
    )
