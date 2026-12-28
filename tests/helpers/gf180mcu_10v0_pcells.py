"""A fabricated gf180mcu ``klayout_api_cells``-shaped vendor package (issue
#8839) for the 10 V drain-extended substitute tests.

Mirrors the real package's three moving parts at toy scale: a ``draw_fet``
module with the PDK's own signatures (``draw_nfet_10v0_asym(layout, l, w)``,
``draw_pfet_10v0_asym(layout, l, w, dgr_en)``), ``fet``-style
``PCellDeclarationHelper`` classes that call them and flatten, and a
``pya.Library`` registering both under the vendor's own cell names. The
geometry keeps only what the substitute's decision reads (issue #8839): a
centre drain COMP exactly one contact wide on x = 0 under one contact
column, source islands either side, and a guard ring straddling x = 0 whose
odd contact row puts one contact on the same line -- the real PCell's shape,
minus its 5,000 lines of offsets.

``fixed=True`` embeds a literal copy of fd_pr#59's ``_widen_ldmos_drain``
(float database units, as the upstream patch spells it) at the end of both
routines, standing in for a PDK release that has merged the fix. klt's
integer transcription must reproduce it exactly.

Registering a ``pya.Library`` and importing a package are process-global,
so installs get unique names by default.
"""

from __future__ import annotations

import itertools
from pathlib import Path
from typing import Any

_COUNTER = itertools.count()

#: gf180mcu layers the toy draws on, by name.
COMP = (22, 0)
POLY2 = (30, 0)
CONTACT = (33, 0)
METAL1 = (34, 0)
DNWELL = (12, 0)
MVSD = (210, 0)  # the NFET's drain-extension marker
MVPSD = (11, 39)  # the PFET's

#: ``draw_fet``: the vendor's two routines. ``_FIXED`` is ``""`` for a stock
#: install and the fd_pr#59 call for a fixed one.
_DRAW_FET = '''\
import pya

CONT = 0.22
CMP2CONT = 0.07


def _widen_ldmos_drain(cell, contact_layer, dx):
    # fd_pr#59's step, verbatim (float database units), as a merged PDK has it.
    def shift(x):
        return x + dx if x > 0 else (x - dx if x < 0 else x)

    layout = cell.layout()
    for li in layout.layer_indexes():
        shapes = cell.shapes(li)
        if shapes.is_empty():
            continue
        keep = pya.Shapes()
        new = []
        for s in shapes.each():
            if s.is_text():
                t = s.text
                new.append(t.moved(shift(t.x) - t.x, 0))
            elif s.is_box() or s.is_polygon() or s.is_path():
                poly = s.polygon
                if li == contact_layer:
                    cx = poly.bbox().center().x
                    new.append(poly.moved(shift(cx) - cx, 0))
                else:
                    out = pya.Polygon(
                        [pya.Point(shift(p.x), p.y) for p in poly.each_point_hull()]
                    )
                    for h in range(poly.holes()):
                        hole = poly.each_point_hole(h)
                        out.insert_hole(
                            [pya.Point(shift(p.x), p.y) for p in hole]
                        )
                    new.append(out)
            else:
                keep.insert(s)
        shapes.clear()
        shapes.insert(keep)
        for obj in new:
            shapes.insert(obj)


def _draw(layout, l, w, dgr_en, marker, name):
    """One toy 10 V device centred on x = 0, in the vendor's um-and-dbu style."""
    comp = layout.layer(22, 0)
    poly2 = layout.layer(30, 0)
    contact = layout.layer(33, 0)
    metal1 = layout.layer(34, 0)
    dnwell = layout.layer(12, 0)
    mark = layout.layer(*marker)
    k = 1 / layout.dbu
    l, w = l * k, w * k
    cont, c2c = CONT * k, CMP2CONT * k
    pitch = 0.5 * k
    cell = layout.create_cell(name)

    # Centre drain: exactly one contact wide, under one contact column on x = 0.
    cell.shapes(comp).insert(pya.Box(-cont / 2, -w / 2, cont / 2, w / 2))
    cell.shapes(mark).insert(
        pya.Box(-cont / 2 - 0.2 * k, -w / 2, cont / 2 + 0.2 * k, w / 2)
    )
    for i in range(3):
        y = -w / 2 + 0.1 * k + i * pitch
        cell.shapes(contact).insert(pya.Box(-cont / 2, y, cont / 2, y + cont))
    cell.shapes(metal1).insert(
        pya.Box(-0.19 * k, -w / 2 - 0.2 * k, 0.19 * k, w / 2 + 0.2 * k)
    )

    # Source islands and gates either side: nothing here crosses x = 0.
    for sign in (-1, 1):
        near = sign * (cont / 2 + 0.36 * k)
        far = sign * (cont / 2 + 0.36 * k + 1.0 * k + l)
        cell.shapes(comp).insert(pya.Box(min(near, far), -w / 2, max(near, far), w / 2))
        gate_near = sign * (cont / 2 + 0.16 * k)
        gate_far = sign * (cont / 2 + 0.36 * k + 0.4 * k + l)
        cell.shapes(poly2).insert(
            pya.Box(
                min(gate_near, gate_far),
                -w / 2 - 0.4 * k,
                max(gate_near, gate_far),
                w / 2 + 0.9 * k,
            )
        )
        cx = sign * (cont / 2 + 0.36 * k + 0.3 * k)
        for i in range(2):
            y = -w / 2 + 0.2 * k + i * pitch
            box = pya.Box(cx - cont / 2, y, cx + cont / 2, y + cont)
            cell.shapes(contact).insert(box)

    # Guard ring straddling x = 0, drawn with a hole, with an odd contact row
    # whose middle contact sits on the drain centre line like the real PCell's.
    outer = 2.0 * k + l
    inner = 1.6 * k + l
    top = w / 2 + 0.6 * k
    ring = pya.Polygon(
        [(-outer, -top), (-outer, top), (outer, top), (outer, -top)], True
    )
    bar = 0.2 * k
    ring.insert_hole(
        [
            (-inner, -top + bar),
            (-inner, top - bar),
            (inner, top - bar),
            (inner, -top + bar),
        ]
    )
    cell.shapes(comp).insert(ring)
    row_y = top - 0.3 * k
    for x in (-pitch, 0.0, pitch):
        cell.shapes(contact).insert(
            pya.Box(x - cont / 2, row_y, x + cont / 2, row_y + cont)
        )
    cell.shapes(metal1).insert(
        pya.Path(
            [pya.Point(-outer, top + 0.1 * k), pya.Point(outer, top + 0.1 * k)],
            0.1 * k,
        )
    )

    # Labels: one either side of the line and one on it.
    cell.shapes(metal1).insert(pya.Text("D", pya.Trans(0, 0)))
    cell.shapes(metal1).insert(pya.Text("R", pya.Trans(int(0.3 * k), 0)))
    cell.shapes(metal1).insert(pya.Text("L", pya.Trans(int(-0.3 * k), 0)))

    if dgr_en:
        pad = 0.3 * k
        cell.shapes(dnwell).insert(
            pya.Box(-outer - pad, -top - pad, outer + pad, top + pad)
        )

    cell.flatten(True)
    {fixed}
    return cell


def draw_nfet_10v0_asym(layout, l, w):
    return _draw(layout, l, w, False, (210, 0), "nfet_10v0_asym")


def draw_pfet_10v0_asym(layout, l, w, dgr_en):
    return _draw(layout, l, w, dgr_en, (11, 39), "pfet_10v0_asym")
'''

#: ``fet``: the PCell declarations, as the vendor spells them.
_FET = """\
import pya

from .draw_fet import draw_nfet_10v0_asym, draw_pfet_10v0_asym


class {klass_n}(pya.PCellDeclarationHelper):
    def __init__(self):
        super().__init__()
        self.param("w", self.TypeDouble, "Width", default=4.0, unit="um")
        self.param("l", self.TypeDouble, "Length", default=0.6, unit="um")

    def display_text_impl(self):
        return "nfet_10v0_asym"

    def produce_impl(self):
        instance = draw_nfet_10v0_asym(self.layout, self.l, self.w)
        self.cell.insert(pya.CellInstArray(instance.cell_index(), pya.Trans()))
        self.cell.flatten(1)


class {klass_p}(pya.PCellDeclarationHelper):
    def __init__(self):
        super().__init__()
        self.param("w", self.TypeDouble, "Width", default=4.0, unit="um")
        self.param("l", self.TypeDouble, "Length", default=0.6, unit="um")
        self.param("double_gr", self.TypeBoolean, "Double Guard Ring", default=1)

    def display_text_impl(self):
        return "pfet_10v0_asym"

    def produce_impl(self):
        instance = draw_pfet_10v0_asym(self.layout, self.l, self.w, self.double_gr)
        self.cell.insert(pya.CellInstArray(instance.cell_index(), pya.Trans()))
        self.cell.flatten(1)
"""

_INIT = """\
import pya

from . import fet


class {libklass}(pya.Library):
    def __init__(self):
        super().__init__()
        self.description = "toy gf180mcu klayout_api_cells"
        self.layout().register_pcell("nfet_10v0_asym", fet.{klass_n}())
        self.layout().register_pcell("pfet_10v0_asym", fet.{klass_p}())
        self.register("{library}")


{registration}
"""

NFET = "nfet_10v0_asym"
PFET = "pfet_10v0_asym"


def write_install(
    root: Path,
    *,
    fixed: bool = False,
    variant: str = "gf180mcuC",
    package: str | None = None,
    library: str | None = None,
    self_registering: bool = True,
) -> dict:
    """Fabricate a gf180mcu-shaped install under ``root`` shipping one toy
    ``klayout_api_cells``-shaped package under ``tech/pymacros/``.

    Returns ``{"root", "variant", "package", "library"}``; ``root`` is the
    string to pass as a ``--pdk-root``.
    """
    suffix = next(_COUNTER)
    package = package or f"toy_api_cells_{suffix}"
    library = library or f"toy_gf180mcu_klayoutapi_{suffix}"
    package_dir = (
        root / variant / "libs.tech" / "klayout" / "tech" / "pymacros" / package
    )
    package_dir.mkdir(parents=True)
    call = "_widen_ldmos_drain(cell, contact, c2c)" if fixed else "pass"
    (package_dir / "__init__.py").write_text(
        _INIT.format(
            libklass=f"ToyGf180Library{suffix}",
            registration=f"ToyGf180Library{suffix}()" if self_registering else "",
            library=library,
            klass_n=f"ToyNfet10v0Asym{suffix}",
            klass_p=f"ToyPfet10v0Asym{suffix}",
        )
    )
    (package_dir / "fet.py").write_text(
        _FET.format(
            klass_n=f"ToyNfet10v0Asym{suffix}", klass_p=f"ToyPfet10v0Asym{suffix}"
        )
    )
    (package_dir / "draw_fet.py").write_text(_DRAW_FET.replace("{fixed}", call))
    return {
        "root": str(root),
        "variant": variant,
        "package": package,
        "library": library,
    }


def load(install: dict) -> tuple[dict, Any]:
    """``(pdk_info, vendor draw_fet module)`` for a fabricated ``install``."""
    import importlib

    from klayout_tools.pdk import find_pdk
    from klayout_tools.pdk_pcell import _resolve_library

    pdk_info = find_pdk(variant=install["variant"], root=install["root"])
    entry = _resolve_library(pdk_info, install["library"])
    return pdk_info, importlib.import_module(f"{entry['package']}.draw_fet")


def regions(layout, cell) -> dict:
    """``{layer: Region}`` of every non-text shape ``cell`` holds.

    ``Region`` equality is handle identity in KLayout's Python API, so
    compare two of these with :func:`same`, not ``==``.
    """
    import klayout.db as kdb

    out: dict = {}
    for layer in layout.layer_indexes():
        region = kdb.Region()
        for shape in cell.shapes(layer).each():
            if not shape.is_text():
                region.insert(shape.polygon)
        if not region.is_empty():
            out[layout.get_info(layer).to_s()] = region
    return out


def texts(layout, cell) -> list:
    """``[(layer, string, x, y)]`` for every text ``cell`` holds, sorted."""
    return sorted(
        (layout.get_info(layer).to_s(), s.text.string, s.text.x, s.text.y)
        for layer in layout.layer_indexes()
        for s in cell.shapes(layer).each()
        if s.is_text()
    )


def same(left, right) -> bool:
    """Geometric equality of two ``Region``s."""
    return (left - right).is_empty() and (right - left).is_empty()


def same_cell(layout, cell, other_layout, other_cell) -> bool:
    """Whether two cells hold identical geometry and texts, layer by layer."""
    here, there = regions(layout, cell), regions(other_layout, other_cell)
    return (
        here.keys() == there.keys()
        and all(same(here[k], there[k]) for k in here)
        and texts(layout, cell) == texts(other_layout, other_cell)
    )


def has_ring(cell) -> bool:
    """Whether the toy drew its ``dgr_en``-only DNWELL ring."""
    return bool(cell.shapes(cell.layout().layer(*DNWELL)).size())


def register_correction(monkeypatch, install: dict, cell: str) -> None:
    """Point klt's post-draw registry at ``install``'s ``cell``."""
    from klayout_tools import gf180mcu_ldmos, pdk_pcell_variant

    monkeypatch.setitem(
        pdk_pcell_variant._POST_DRAWS,
        (install["library"], cell),
        gf180mcu_ldmos.fix_ldmos_drain,
    )


def request(install: dict, cell: str, output, params=None) -> dict:
    """A ``generate_pdk_pcell`` request for ``install``'s ``cell``."""
    return {
        "pdk_pcell": f"{install['library']}/{cell}",
        "pdk": {"variant": install["variant"], "root": install["root"]},
        "params": params or {},
        "options": {"cell_name": "top", "output": str(output)},
    }


def variant_cell(path) -> tuple:
    """``(layout, cell)`` read back from a written ``request()`` output: the
    single vendor child under ``top``."""
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.read(str(path))
    (instance,) = list(layout.cell("top").each_inst())
    return layout, layout.cell(instance.cell_index)
