"""The selected gf180mcu install owns both the PCell and its draw routine."""

import importlib
import logging
import sys
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers import gf180mcu_10v0_pcells as toy
from klayout_tools import gf180mcu_ldmos as ldmos
from klayout_tools.pdk_pcell import PdkPCellError, generate_pdk_pcell


@pytest.fixture(params=[False, True], ids=["stock", "upstream-fixed"])
def roots(tmp_path, monkeypatch, request):
    fixed = request.param
    selected = toy.write_install(
        tmp_path / "selected", fixed=fixed, self_registering=False
    )
    other = toy.write_install(
        tmp_path / "other",
        fixed=not fixed,
        package=selected["package"],
        library=selected["library"],
        self_registering=False,
    )
    monkeypatch.setattr(ldmos, "LIBRARY", selected["library"])
    for cell in ldmos.CELLS:
        toy.register_correction(monkeypatch, selected, cell)
    return selected, other, fixed


def _preimport(install, monkeypatch):
    macros = _macros(install)
    monkeypatch.syspath_prepend(str(macros))
    module = importlib.import_module(f"{install['package']}.draw_fet")
    assert Path(module.__file__) == macros / install["package"] / "draw_fet.py"
    assert kdb.Library.library_by_name(install["library"]) is None
    return module


def _macros(install):
    return Path(install["root"], install["variant"], "libs.tech/klayout/tech/pymacros")


def _draw(install, cell, layout):
    args = (0.6, 4.0, True) if cell == ldmos.PFET else (0.6, 4.0)
    return getattr(ldmos, ldmos.DRAWS[cell])(
        layout, *args, variant=install["variant"], root=install["root"]
    )


@pytest.mark.parametrize("cell", ldmos.CELLS)
def test_foreign_import_stops_registration_and_drawing(
    roots, tmp_path, monkeypatch, caplog, cell
):
    selected, other, _ = roots
    # An empty vendor subdirectory should not mask the known import collision.
    (_macros(selected) / selected["package"] / "optional").mkdir()
    module = _preimport(other, monkeypatch)
    output = tmp_path / "out.gds"
    layout = kdb.Layout()

    with pytest.raises(PdkPCellError, match="selected PDK") as gen_error:
        generate_pdk_pcell(toy.request(selected, cell, output))
    with caplog.at_level(logging.INFO, logger=ldmos.logger.name):
        with pytest.raises(PdkPCellError, match="selected PDK") as draw_error:
            _draw(selected, cell, layout)

    for error in (gen_error, draw_error):
        assert selected["root"] in str(error.value)
        assert other["root"] in str(error.value)
    assert not output.exists()
    assert layout.cells() == 0
    assert ldmos.UPSTREAM_PR not in caplog.text
    assert sys.modules[module.__name__] is module
    assert kdb.Library.library_by_name(selected["library"]) is None


def test_draw_rechecks_module_origin_after_library_discovery(roots, monkeypatch):
    selected, other, _ = roots
    _, original = toy.load(selected)
    handle = kdb.Library.library_by_name(selected["library"])
    # Simulate an interactive session re-importing just the draw module.
    package = sys.modules[selected["package"]]
    other_dir = _macros(other) / other["package"]
    monkeypatch.setattr(package, "__path__", [str(other_dir)])
    monkeypatch.delattr(package, "draw_fet")
    monkeypatch.delitem(sys.modules, original.__name__)
    foreign = importlib.import_module(original.__name__)
    assert Path(foreign.__file__).parent == other_dir

    layout = kdb.Layout()
    with pytest.raises(PdkPCellError, match="draw_fet.*selected PDK"):
        _draw(selected, ldmos.NFET, layout)
    assert layout.cells() == 0
    assert kdb.Library.library_by_name(selected["library"]) is handle


@pytest.mark.parametrize("preimport", [False, True], ids=["fresh", "matching-import"])
def test_selected_install_supplies_draw_and_provenance(
    roots, tmp_path, monkeypatch, caplog, preimport
):
    selected, other, fixed = roots
    # Python's initial search order can prefer the other PDK even before an import.
    monkeypatch.syspath_prepend(str(_macros(selected)))
    monkeypatch.syspath_prepend(str(_macros(other)))
    if preimport:
        _preimport(selected, monkeypatch)
    for cell in ldmos.CELLS:
        output = tmp_path / f"{cell}.gds"
        report = generate_pdk_pcell(toy.request(selected, cell, output))["pdk_pcell"]
        assert report["source"] == (
            ldmos.SOURCE_STOCK if fixed else ldmos.SOURCE_SUBSTITUTE
        )
        assert report["substitute"]["drain_comp_width_um"] == pytest.approx(
            0.36 if fixed else 0.22
        )
        layout, written = toy.variant_cell(output)
        assert ldmos.drain_comp_width(written)[0] == round(0.36 / layout.dbu)
        direct = kdb.Layout()
        with caplog.at_level(logging.INFO, logger=ldmos.logger.name):
            drawn = _draw(selected, cell, direct)
        assert ldmos.drain_comp_width(drawn)[0] == round(0.36 / direct.dbu)
        assert report["substitute"]["summary"] in caplog.messages
