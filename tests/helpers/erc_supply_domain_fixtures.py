"""Shared fixtures for the DF.15a/DF.15b supply-domain ERC tests (issue #8931).

Used by ``tests/test_erc_supply_domain.py``: gf180mcu-layered synthetic
layouts (one n+ diffusion in DNWELL per slot) plus the tiny spec builder
``run_erc`` needs. Test-scoped, not shipped (see ``helpers/__init__.py``).

Layers are real gf180mcu numbers: Comp 22/0, Nplus 32/0, Contact 33/0,
Metal1 34/0 (pin/label text 34/10), Metal2 36/0 (label text 36/10),
DNWELL 12/0, LVPWELL 204/0, Dualgate 55/0, and the 10 V LDMOS / Schottky
markers MVSD 210/0, LDMOS_XTOR 226/0, Schottky_diode 241/0.
"""

from __future__ import annotations

import json

import klayout.db as kdb

from klayout_tools.erc import run_erc

DBU = 0.001

COMP = (22, 0)
NPLUS = (32, 0)
CONTACT = (33, 0)
METAL1 = (34, 0)
METAL1_LABEL = (34, 10)
METAL2 = (36, 0)
METAL2_LABEL = (36, 10)
DNWELL = (12, 0)
LVPWELL = (204, 0)
DUALGATE = (55, 0)
MVSD = (210, 0)
LDMOS_XTOR = (226, 0)
SCHOTTKY = (241, 0)

#: One 4 um slot per n+ diffusion; ``slot * SLOT_UM`` is its left edge.
SLOT_UM = 12.0

RAILS = {"vdd_3v3": "VDD", "vdd_5v6v": "VDDX"}
_OMITTED = object()


def _um(value: float) -> int:
    return int(round(value / DBU))


def _box(top, layout, layer, x0, y0, x1, y1):
    top.shapes(layout.layer(*layer)).insert(kdb.Box(_um(x0), _um(y0), _um(x1), _um(y1)))


def _text(top, layout, layer, text, x, y):
    top.shapes(layout.layer(*layer)).insert(kdb.Text(text, kdb.Trans(_um(x), _um(y))))


def tie(
    top,
    layout,
    slot,
    net="VDD",
    *,
    dualgate=False,
    lvpwell=False,
    label=True,
    contact=True,
    markers=(),
    dualgate_box=None,
):
    """Draw one n+ diffusion in its own DNWELL at ``slot``.

    Comp + Nplus form the NCOMP; a Contact and a Metal1 landing pad carry
    the ``net`` label. ``dualgate`` covers the NCOMP with Dualgate (the
    DF.15a half) unless ``dualgate_box`` names a smaller box, ``lvpwell``
    covers it with LVPWELL (the predicate exclusion), ``label=False`` leaves
    the pad unlabelled, ``contact=False`` leaves the diffusion uncontacted,
    and ``markers`` are extra layers drawn over the NCOMP.
    """
    x0 = slot * SLOT_UM
    _box(top, layout, DNWELL, x0, -3, x0 + 10, 9)
    _box(top, layout, COMP, x0 + 3, 1, x0 + 5, 3)
    _box(top, layout, NPLUS, x0 + 2.8, 0.8, x0 + 5.2, 3.2)
    if dualgate:
        _box(top, layout, DUALGATE, *(dualgate_box or (x0 + 2.5, 0.5, x0 + 5.5, 3.5)))
    if lvpwell:
        _box(top, layout, LVPWELL, x0 + 2.5, 0.5, x0 + 5.5, 3.5)
    for marker in markers:
        _box(top, layout, marker, x0 + 2.9, 0.9, x0 + 5.1, 3.1)
    if contact:
        _box(top, layout, CONTACT, x0 + 3.8, 1.8, x0 + 4.2, 2.2)
        _box(top, layout, METAL1, x0 + 3.5, 1.5, x0 + 4.5, 2.5)
    if label:
        _text(top, layout, METAL1_LABEL, net, x0 + 4, 2)


def build(ties, stub=False):
    """A layout with one ``tie(...)`` per ``(slot, options)`` in ``ties``.

    ``options`` is the net name (``(0, "VDD")``) or keyword options
    (``(1, {"net": "PUMP"})``). ``stub`` adds a labelled ``VSS`` square on
    Metal2, far from the ties: it gives the spec's one declared net
    something that resolves, and keeps a stackup without Metal1 extractable.
    """
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("TOP")
    for slot, options in ties:
        if isinstance(options, str):
            tie(top, layout, slot, options)
        else:
            tie(top, layout, slot, **options)
    if stub:
        _box(top, layout, METAL2, 100, 100, 101, 101)
        _text(top, layout, METAL2_LABEL, "VSS", 100.5, 100.5)
    return layout


def both_predicates():
    """The baseline layout: NCOMP in DNWELL outside LVPWELL, one outside
    Dualgate (DF.15b) and one inside it (DF.15a)."""
    return build([(0, "VDD"), (1, {"net": "VDDX", "dualgate": True})])


def cathode_array(placements):
    """A child cell holding one Schottky-cathode tie labelled ``PUMP``,
    placed ``placements`` times 20 um apart, plus a ``VDD`` tie in the top
    cell: every placement is its own instance, labelled from inside the
    cell."""
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("TOP")
    child = layout.create_cell("CATHODE")
    tie(child, layout, 0, "PUMP", markers=[SCHOTTKY])
    for index in range(placements):
        top.insert(kdb.CellInstArray(child.cell_index(), kdb.Trans(0, index * 20000)))
    tie(top, layout, 5, "VDD")
    return layout


def spec(
    tmp_path,
    *,
    bindings=_OMITTED,
    metal1=True,
    metal2_label=False,
    name="t",
    nets=("VDD", "VDDX"),
):
    """Write an ERC spec: the poly gate, Metal1 (``metal1=False`` drops the
    layer that contacts NCOMP), Metal2, the supply nets, and the
    ``rail_bindings`` fragment when given."""
    stackup = [{"name": "poly", "layer": "30/0", "role": "gate"}]
    vias = []
    if metal1:
        stackup.append({"name": "metal1", "layer": "34/0", "label_layer": "34/10"})
        vias.append({"name": "contact", "layer": "33/0", "between": ["poly", "metal1"]})
        vias.append({"name": "via1", "layer": "35/0", "between": ["metal1", "metal2"]})
    document = {
        "stackup": stackup + [{"name": "metal2", "layer": "36/0"}],
        "vias": vias,
    }
    if nets:
        document["nets"] = [{"name": n, "kind": "supply"} for n in nets]
    if metal2_label:
        document["stackup"][-1]["label_layer"] = "36/10"
    if bindings is not _OMITTED:
        document["rail_bindings"] = bindings
    path = tmp_path / f"{name}.erc.json"
    path.write_text(json.dumps(document))
    return str(path)


def write_layout(tmp_path, layout, name="t"):
    gds = tmp_path / f"{name}.gds"
    layout.write(str(gds))
    return str(gds)


def run(tmp_path, ties, bindings=RAILS, *, deck="gf180mcu", **spec_options):
    """``run_erc`` over ``build(ties, stub=True)`` (or an already built
    layout) and a spec declaring the ``VSS`` the stub carries."""
    if isinstance(ties, kdb.Layout):
        layout = ties
    else:
        layout = build(ties, stub=True)
        spec_options = {"nets": ("VSS",), "metal2_label": True, **spec_options}
    return run_erc(
        write_layout(tmp_path, layout),
        spec(tmp_path, bindings=bindings, **spec_options),
        deck=deck,
    )


def supply_findings(report):
    return [f for f in report["erc_findings"] if f["rule"] == "erc.supply_domain"]


def supply_records(report, category):
    """The ``erc_coverage`` entries of one category -- ids for ``checked``,
    records otherwise -- that belong to the rule."""
    return [
        entry
        for entry in report["erc_coverage"][category]
        if "supply_domain" in (entry if isinstance(entry, str) else entry["id"])
    ]


#: ``provenance`` keys that name the producing build rather than the inputs.
_BUILD_KEYS = ("klt_version", "klt_git_commit", "klt_reinstall_spec", "klayout_version")


def normalise(text, tmp_path):
    """A CLI JSON report with run-specific values replaced by placeholders,
    re-serialised exactly as ``klt erc --format json`` prints it.

    Only the spec path, the build identity, the deck source hash and the
    layout hash are replaced (a written GDS carries a timestamp); every
    other byte -- the spec hash included, which pins the spec content --
    is the report's own, so a comparison against a stored baseline is
    byte-for-byte.
    """
    assert json.dumps(json.loads(text), indent=2) + "\n" == text
    assert text.count(str(tmp_path)) == 1
    report = json.loads(text.replace(str(tmp_path), "<TMP>"))
    provenance = report["provenance"]
    for key in _BUILD_KEYS:
        provenance[key] = f"<{key}>"
    provenance["input"]["content_hash"] = "<layout hash>"
    if provenance["deck"] is not None:
        provenance["deck"]["content_hash"] = "<deck hash>"
    return json.dumps(report, indent=2) + "\n"
