"""klt's substitute for gf180mcu's 10 V asymmetric FET PCells (issue #8839).

Two fabricated installs (:mod:`helpers.gf180mcu_10v0_pcells`) stand in for
the PDK: a *stock* one whose drain COMP is one contact wide, and a *fixed*
one carrying a verbatim copy of fd_pr#59's step, standing in for a PDK
release that has merged it. The substitute must reproduce the fixed install's
geometry from the stock one exactly, and step aside for the fixed one.
"""

from __future__ import annotations

import importlib
import inspect
import logging

import klayout.db as kdb
import pytest

from helpers import gf180mcu_10v0_pcells as toy
from klayout_tools import gf180mcu_ldmos as ldmos
from klayout_tools import pdk, pdk_pcell_variant
from klayout_tools.cli import main
from klayout_tools.pdk_pcell import PdkPCellError, generate_pdk_pcell

_DBUS = (0.001, 0.0005)
_DEVICES = (("nfet", (0.6, 4.0), False), ("pfet", (0.6, 4.37), True))


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    """Resolution is by explicit ``root`` here; keep the host's out of it."""
    monkeypatch.delenv("PDK_ROOT", raising=False)
    monkeypatch.delenv("PDK", raising=False)
    monkeypatch.setattr(pdk, "STORE_DIRS", [])
    monkeypatch.setattr(pdk, "CONVENTIONAL_PREFIXES", [])


def _vendor(name, args, module, layout, dgr_en=False):
    if name == "nfet":
        return module.draw_nfet_10v0_asym(layout, *args)
    return module.draw_pfet_10v0_asym(layout, *args, dgr_en)


def _install(tmp_path, *, fixed):
    install = toy.write_install(tmp_path, fixed=fixed)
    return install, toy.load(install)[1]


def _drawn(tmp_path, *, fixed, name, args, dbu, dgr_en=False):
    """``(install, layout, cell)``: the fabricated vendor's own drawing.

    Each install gets its own root: klt memoizes library loading per PCell
    directory, so two packages under one root would be loaded once.
    """
    install, module = _install(tmp_path / ("fixed" if fixed else "stock"), fixed=fixed)
    layout = kdb.Layout()
    layout.dbu = dbu
    return install, layout, _vendor(name, args, module, layout, dgr_en)


# --------------------------------------------------------------------------- #
# Measuring the drain
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("dbu", _DBUS)
def test_drain_width_is_the_narrowest_comp_under_a_centred_contact(tmp_path, dbu):
    """The guard ring straddles x = 0 and its odd contact row puts a contact
    on the centre line -- as the real PCell's does -- so the drain cannot be
    "the COMP under a centred contact"; it is the narrowest such COMP."""
    _install, layout, cell = _drawn(
        tmp_path, fixed=False, name="nfet", args=(0.6, 4.0), dbu=dbu
    )
    comp = kdb.Region(cell.shapes(layout.layer(*toy.COMP)))
    centred = [
        shape.bbox()
        for shape in cell.shapes(layout.layer(*toy.CONTACT)).each()
        if shape.bbox().center().x == 0
    ]
    widths = sorted(comp.interacting(kdb.Region(box)).bbox().width() for box in centred)
    contact = round(0.22 / dbu)

    assert len(centred) == 4  # three drain contacts and the ring row's middle
    assert widths == [contact] * 3 + [2 * round((2.0 + 0.6) / dbu)]
    assert ldmos.drain_comp_width(cell) == (contact, contact)


@pytest.mark.parametrize(
    ("comp_boxes", "contact_boxes"),
    [
        ([], []),
        ([kdb.Box(-50, -500, 50, 500)], []),
        ([], [kdb.Box(-50, -10, 50, 10)]),
        ([kdb.Box(-50, -500, 50, 500)], [kdb.Box(60, -10, 160, 10)]),
    ],
)
def test_drain_width_is_none_without_a_centred_contact_over_comp(
    comp_boxes, contact_boxes
):
    layout = kdb.Layout()
    cell = layout.create_cell("c")
    for box in comp_boxes:
        cell.shapes(layout.layer(*toy.COMP)).insert(box)
    for box in contact_boxes:
        cell.shapes(layout.layer(*toy.CONTACT)).insert(box)

    assert ldmos.drain_comp_width(cell) == (None, None)


# --------------------------------------------------------------------------- #
# Applying the fix
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("dbu", _DBUS)
@pytest.mark.parametrize(("name, args, dgr_en"), _DEVICES)
def test_fix_reproduces_fd_pr_59_exactly(tmp_path, dbu, name, args, dgr_en):
    """klt's integer transcription equals the upstream step, spelled in
    float database units, shape for shape -- the holed guard ring, the
    metal path and the labels included."""
    stock, layout, cell = _drawn(
        tmp_path, fixed=False, name=name, args=args, dbu=dbu, dgr_en=dgr_en
    )
    fixed, reference, expected = _drawn(
        tmp_path, fixed=True, name=name, args=args, dbu=dbu, dgr_en=dgr_en
    )
    contact, shift = round(0.22 / dbu), round(0.07 / dbu)

    fix = ldmos.fix_ldmos_drain(cell)

    assert fix.source == ldmos.SOURCE_SUBSTITUTE
    assert fix.warning is None
    assert ldmos.drain_comp_width(cell) == (contact + 2 * shift, contact)
    assert toy.same_cell(layout, cell, reference, expected)
    assert fix.details == {
        "summary": fix.summary,
        "drain_comp_width_um": pytest.approx(0.22),
        "required_drain_comp_width_um": pytest.approx(0.36),
        "contact_width_um": pytest.approx(0.22),
        "shift_um": pytest.approx(0.07),
        "upstream": ldmos.UPSTREAM_PR,
        "upstream_url": ldmos.UPSTREAM_URL,
    }
    assert stock["library"] != fixed["library"]  # fixture sanity: two installs


def test_fix_moves_each_vertex_by_cmp2cont_and_keeps_contact_sizes(tmp_path):
    """A shape's x coordinates move out by ``cmp2cont`` by the sign of each
    (``l == 0`` stays); a contact moves by the sign of its centre and keeps
    its size; nothing moves in y. Shapes keep their order on a layer."""
    _install, layout, cell = _drawn(
        tmp_path, fixed=False, name="pfet", args=(0.6, 4.0), dbu=0.001, dgr_en=True
    )
    contact_layer = layout.layer(*toy.CONTACT)

    def snapshot():
        # Plain values: a Shape handle aliases its slot, which the fix rewrites.
        return {
            layer: [
                (s.text.x, s.text.y) if s.is_text() else s.bbox()
                for s in cell.shapes(layer).each()
            ]
            for layer in layout.layer_indexes()
        }

    before = snapshot()

    ldmos.fix_ldmos_drain(cell)

    def shift(x):
        return x + 70 if x > 0 else (x - 70 if x < 0 else x)

    for layer, shapes in before.items():
        for old, new in zip(shapes, snapshot()[layer], strict=True):
            if isinstance(old, tuple):  # a label: (x, y)
                assert new == (shift(old[0]), old[1])
            elif layer == contact_layer:
                assert new == old.moved(shift(old.center().x) - old.center().x, 0)
            else:
                assert new == kdb.Box(
                    shift(old.left), old.bottom, shift(old.right), old.top
                )


def test_fix_leaves_an_already_fixed_vendor_cell_untouched(tmp_path):
    """The fall-through: a drain that already provides the enclosure -- what
    a PDK release with fd_pr#59 merged draws -- goes through as stock, so a
    fixed cell is never widened a second time."""
    _install, layout, cell = _drawn(
        tmp_path, fixed=True, name="pfet", args=(0.6, 4.0), dbu=0.001, dgr_en=True
    )
    snapshot = toy.regions(layout, cell)
    snapshot_texts = toy.texts(layout, cell)

    fix = ldmos.fix_ldmos_drain(cell)

    assert fix.source == ldmos.SOURCE_STOCK
    assert fix.warning is None
    assert fix.details["drain_comp_width_um"] == pytest.approx(0.36)
    assert fix.details["required_drain_comp_width_um"] == pytest.approx(0.36)
    assert "fd_pr#59 substitute was not applied" in fix.summary
    assert all(toy.same(r, toy.regions(layout, cell)[k]) for k, r in snapshot.items())
    assert toy.texts(layout, cell) == snapshot_texts
    assert ldmos.drain_comp_width(cell)[0] == 360


def test_fix_is_idempotent_on_a_cell_it_just_fixed(tmp_path):
    _install, layout, cell = _drawn(
        tmp_path, fixed=False, name="nfet", args=(0.6, 4.0), dbu=0.001
    )
    assert ldmos.fix_ldmos_drain(cell).source == ldmos.SOURCE_SUBSTITUTE
    snapshot = toy.regions(layout, cell)

    again = ldmos.fix_ldmos_drain(cell)

    assert again.source == ldmos.SOURCE_STOCK
    assert ldmos.drain_comp_width(cell)[0] == 360
    assert all(toy.same(r, toy.regions(layout, cell)[k]) for k, r in snapshot.items())


@pytest.mark.parametrize(
    ("width", "contact", "x"),
    [(220, 220, 120), (300, 220, 0), (180, 220, 0), (300, 300, 0)],
)
def test_fix_passes_unrecognised_geometry_through_with_a_warning(width, contact, x):
    layout = kdb.Layout()
    layout.dbu = 0.001
    cell = layout.create_cell("odd")
    drain = kdb.Box(-width // 2, -500, width // 2, 500)
    cell.shapes(layout.layer(*toy.COMP)).insert(drain)
    cut = kdb.Box(-contact // 2, -contact // 2, contact // 2, contact // 2)
    cell.shapes(layout.layer(*toy.CONTACT)).insert(cut.moved(x, 0))
    snapshot = toy.regions(layout, cell)

    fix = ldmos.fix_ldmos_drain(cell)

    assert fix.source == ldmos.SOURCE_STOCK
    expected = None if x else pytest.approx(width * layout.dbu)
    assert fix.details["drain_comp_width_um"] == expected
    message = "could not find the centre drain COMP" if x else "Check CO.4"
    assert message in fix.warning
    assert all(toy.same(r, toy.regions(layout, cell)[k]) for k, r in snapshot.items())


def test_fix_touches_only_its_own_cell_and_no_vendor_library(tmp_path):
    install, layout, cell = _drawn(
        tmp_path, fixed=False, name="nfet", args=(0.6, 4.0), dbu=0.001
    )
    bystander = layout.create_cell("bystander")
    bystander.shapes(layout.layer(*toy.COMP)).insert(kdb.Box(-110, -10, 110, 10))

    ldmos.fix_ldmos_drain(cell)
    fresh_cell = toy.load(install)[1].draw_nfet_10v0_asym(layout, 0.6, 4.0)

    assert [s.bbox() for s in bystander.shapes(layout.layer(*toy.COMP)).each()] == [
        kdb.Box(-110, -10, 110, 10)
    ]
    assert ldmos.drain_comp_width(fresh_cell)[0] == 220  # the vendor draws stock


# --------------------------------------------------------------------------- #
# The importable functions
# --------------------------------------------------------------------------- #


def test_draw_functions_keep_the_pdk_signatures():
    assert list(inspect.signature(ldmos.draw_nfet_10v0_asym).parameters)[:3] == [
        "layout",
        "l",
        "w",
    ]
    assert list(inspect.signature(ldmos.draw_pfet_10v0_asym).parameters)[:4] == [
        "layout",
        "l",
        "w",
        "dgr_en",
    ]
    for name in ("draw_nfet_10v0_asym", "draw_pfet_10v0_asym"):
        parameters = inspect.signature(getattr(ldmos, name)).parameters.values()
        assert all(p.kind != inspect.Parameter.POSITIONAL_ONLY for p in parameters)


def _klt_draw(name, args, layout, install, dgr_en=False):
    if name == "nfet":
        return ldmos.draw_nfet_10v0_asym(layout, *args, root=install["root"])
    return ldmos.draw_pfet_10v0_asym(layout, *args, dgr_en, root=install["root"])


@pytest.mark.parametrize(("name, args, dgr_en"), _DEVICES)
def test_draw_functions_return_the_widened_vendor_cell(
    tmp_path, monkeypatch, caplog, name, args, dgr_en
):
    stock = toy.write_install(tmp_path)
    macros = tmp_path / stock["variant"] / "libs.tech/klayout/tech/pymacros"
    monkeypatch.syspath_prepend(str(macros))
    importlib.import_module(stock["package"])  # vendor autoload before klt
    handle = kdb.Library.library_by_name(stock["library"])
    assert handle is not None
    monkeypatch.setattr(ldmos, "LIBRARY", stock["library"])
    fixed, reference, expected = _drawn(
        tmp_path, fixed=True, name=name, args=args, dbu=0.001, dgr_en=dgr_en
    )
    layout = kdb.Layout()
    layout.dbu = 0.001

    with caplog.at_level(logging.INFO, logger=ldmos.logger.name):
        cell = _klt_draw(name, args, layout, stock, dgr_en)

    assert kdb.Library.library_by_name(stock["library"]) is handle
    assert isinstance(cell, kdb.Cell) and cell.name == f"{name}_10v0_asym"
    assert toy.same_cell(layout, cell, reference, expected)
    # The PFET's ``double_gr`` reaches the vendor routine: the toy draws its
    # DNWELL ring only when it is set.
    assert toy.has_ring(cell) is dgr_en
    (record,) = [r for r in caplog.records if r.name == ldmos.logger.name]
    assert record.levelno == logging.INFO
    assert "klt substitute" in record.getMessage()
    assert ldmos.UPSTREAM_URL in record.getMessage()


def test_draw_functions_log_when_the_pdk_already_ships_the_fix(
    tmp_path, monkeypatch, caplog
):
    fixed, _reference, _expected = _drawn(
        tmp_path, fixed=True, name="nfet", args=(0.6, 4.0), dbu=0.001
    )
    monkeypatch.setattr(ldmos, "LIBRARY", fixed["library"])
    layout = kdb.Layout()
    layout.dbu = 0.001

    with caplog.at_level(logging.INFO, logger=ldmos.logger.name):
        cell = _klt_draw("nfet", (0.6, 4.0), layout, fixed)

    assert ldmos.drain_comp_width(cell)[0] == 360
    assert "stock PDK PCell" in caplog.text
    assert "substitute was not applied" in caplog.text


def test_resolution_skips_an_install_whose_library_does_not_load(
    tmp_path, monkeypatch, caplog
):
    """klt resolves a family to its lowest variant, which need not be the one
    that ships a loadable library: take the first that does."""
    with_library = toy.write_install(tmp_path, fixed=False, variant="gf180mcuD")
    (tmp_path / "gf180mcuC" / "libs.tech" / "klayout" / "tech" / "pymacros").mkdir(
        parents=True
    )
    monkeypatch.setattr(ldmos, "LIBRARY", with_library["library"])

    installs = ldmos._gf180mcu_installs(None, str(tmp_path))

    assert [info["variant"] for info in installs] == ["gf180mcuC", "gf180mcuD"]
    with caplog.at_level(logging.INFO, logger=ldmos.logger.name):
        draw = ldmos._vendor_draw(ldmos.DRAWS[ldmos.NFET], None, str(tmp_path))
    assert callable(draw)
    assert with_library["library"]  # fixture sanity
    assert "gf180mcuC" in caplog.text and "trying the next one" in caplog.text
    with pytest.raises(PdkPCellError, match="gf180mcuC.*unknown PDK PCell library"):
        ldmos._vendor_draw(ldmos.DRAWS[ldmos.NFET], "gf180mcuC", str(tmp_path))


def test_draw_functions_report_an_unresolvable_pdk_as_an_application_error(
    tmp_path, monkeypatch
):
    install, _module = _install(tmp_path, fixed=False)
    monkeypatch.setattr(ldmos, "LIBRARY", install["library"])
    layout = kdb.Layout()
    layout.dbu = 0.001

    with pytest.raises(PdkPCellError, match="no supported-layout PDK install"):
        ldmos.draw_nfet_10v0_asym(layout, 0.6, 4.0, root=str(tmp_path / "nope"))
    with pytest.raises(PdkPCellError, match="does not define draw_nfet_06v0_nvt"):
        ldmos._vendor_draw("draw_nfet_06v0_nvt", None, install["root"])


# --------------------------------------------------------------------------- #
# The CLI path
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(("name, args, dgr_en"), _DEVICES)
def test_cli_marks_the_substitute_and_writes_the_widened_cell(
    tmp_path, monkeypatch, name, args, dgr_en
):
    install = toy.write_install(tmp_path, fixed=False)
    toy.register_correction(monkeypatch, install, f"{name}_10v0_asym")
    output = tmp_path / "out.gds"
    params = {"w": args[1], "l": args[0]}
    if name == "pfet":
        params["double_gr"] = dgr_en

    report = generate_pdk_pcell(
        toy.request(install, f"{name}_10v0_asym", output, params)
    )

    assert report["pdk_pcell"] == {
        "library": install["library"],
        "cell": f"{name}_10v0_asym",
        "package": install["package"],
        "source": ldmos.SOURCE_SUBSTITUTE,
        "substitute": {
            "summary": report["drc_hints"]["notes"][-1],
            "drain_comp_width_um": pytest.approx(0.22),
            "required_drain_comp_width_um": pytest.approx(0.36),
            "contact_width_um": pytest.approx(0.22),
            "shift_um": pytest.approx(0.07),
            "upstream": ldmos.UPSTREAM_PR,
            "upstream_url": ldmos.UPSTREAM_URL,
        },
    }
    assert ldmos.UPSTREAM_URL in report["drc_hints"]["notes"][-1]
    assert report["warnings"] == []
    layout, cell = toy.variant_cell(output)
    assert ldmos.drain_comp_width(cell) == (360, 220)
    assert toy.has_ring(cell) is dgr_en


def test_cli_falls_through_to_an_already_fixed_vendor_cell(tmp_path, monkeypatch):
    install, module = _install(tmp_path, fixed=True)
    toy.register_correction(monkeypatch, install, "nfet_10v0_asym")
    direct = kdb.Layout()
    direct.dbu = 0.001
    expected = module.draw_nfet_10v0_asym(direct, 0.6, 4.0)
    output = tmp_path / "out.gds"

    report = generate_pdk_pcell(toy.request(install, "nfet_10v0_asym", output))

    assert report["pdk_pcell"]["source"] == ldmos.SOURCE_STOCK
    assert report["pdk_pcell"]["substitute"]["drain_comp_width_um"] == pytest.approx(
        0.36
    )
    assert report["warnings"] == []
    layout, cell = toy.variant_cell(output)
    assert toy.same_cell(layout, cell, direct, expected)  # no second widening


def test_cli_leaves_cells_without_a_registered_correction_alone(tmp_path, monkeypatch):
    """A sibling cell in the same library is opaque stock geometry, exactly as
    before; so is every other library's cell (test_gen_pdk_pcell.py)."""
    install = toy.write_install(tmp_path, fixed=False)
    toy.register_correction(monkeypatch, install, "nfet_10v0_asym")
    output = tmp_path / "out.gds"

    report = generate_pdk_pcell(toy.request(install, "pfet_10v0_asym", output))

    assert set(report["pdk_pcell"]) == {"library", "cell", "package"}
    assert len(report["drc_hints"]["notes"]) == 1
    layout, cell = toy.variant_cell(output)
    assert ldmos.drain_comp_width(cell) == (220, 220)


def test_cli_text_names_the_source_and_the_upstream_fix(tmp_path, monkeypatch, capsys):
    install = toy.write_install(tmp_path, fixed=False)
    toy.register_correction(monkeypatch, install, "nfet_10v0_asym")

    exit_code = main(
        [
            "gen",
            "--pdk-pcell",
            f"{install['library']}/nfet_10v0_asym",
            "--pdk",
            install["variant"],
            "--pdk-root",
            install["root"],
            "-o",
            str(tmp_path / "out.gds"),
        ]
    )

    assert exit_code == 0
    out = capsys.readouterr().out
    assert f"source: {ldmos.SOURCE_SUBSTITUTE}" in out
    assert ldmos.UPSTREAM_URL in out


def test_default_registry_covers_exactly_the_two_gf180mcu_cells():
    assert pdk_pcell_variant._POST_DRAWS == {
        ("gf180mcu_klayoutapi", "nfet_10v0_asym"): ldmos.fix_ldmos_drain,
        ("gf180mcu_klayoutapi", "pfet_10v0_asym"): ldmos.fix_ldmos_drain,
    }
    report = {"pdk_pcell": {"library": "L", "cell": "C", "package": "P"}}
    assert pdk_pcell_variant.with_post_draw(report, None) is report


def test_a_failing_correction_is_an_application_error(tmp_path, monkeypatch):
    install = toy.write_install(tmp_path, fixed=False)

    def explode(_cell):
        raise RuntimeError("klt bug")

    monkeypatch.setitem(
        pdk_pcell_variant._POST_DRAWS, (install["library"], "nfet_10v0_asym"), explode
    )
    output = tmp_path / "out.gds"

    with pytest.raises(
        PdkPCellError, match="post-draw correction.*nfet_10v0_asym.*klt bug"
    ):
        generate_pdk_pcell(toy.request(install, "nfet_10v0_asym", output))
    assert not output.exists()
