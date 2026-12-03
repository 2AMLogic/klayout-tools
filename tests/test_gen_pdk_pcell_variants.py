"""PCell library registration across variants of the same PDK (issue #8846)."""

import shutil

import klayout.db as kdb
import pytest

from klayout_tools.pdk_pcell import PdkPCellError, generate_pdk_pcell, list_pdk_pcells
from test_gen_pdk_pcell import _toy_pdk, _unique, _write_package


def _generate(root, variant, library, cell, path):
    return generate_pdk_pcell(
        {
            "pdk_pcell": f"{library}/{cell}",
            "pdk": {"variant": variant, "root": str(root)},
            "params": {"w_um": 3.0, "h_um": 1.5},
            "options": {"cell_name": path.stem, "output": str(path)},
        }
    )


def _assert_box_gds(path, cell):
    layout = kdb.Layout()
    layout.read(str(path))
    top = layout.top_cell()
    assert top.name == path.stem
    assert top.bbox() == kdb.Box(0, 0, 3000, 1500)
    vendor = layout.cell(cell)
    assert [
        shape.box
        for shape in vendor.shapes(layout.find_layer(kdb.LayerInfo(1, 0))).each()
    ] == [kdb.Box(0, 0, 3000, 1500)]


@pytest.mark.parametrize("self_registering", [True, False])
def test_second_variant_shipping_same_package_keeps_first_library_handle(
    tmp_path, self_registering
):
    """The second variant's load gets the first's module back from
    ``sys.modules`` and registers nothing new; constructing its library class
    again would replace the registered library and destroy the first
    variant's memoized handle (issue #8846)."""
    root, package, library, cell = _toy_pdk(
        tmp_path, variant="gf180mcuD", self_registering=self_registering
    )
    variant_a = shutil.copytree(root / "gf180mcuD", root / "gf180mcuA")
    broken = _unique("toybroken")
    missing = _unique("no_such_module")
    _write_package(variant_a, broken, f"import {missing}\n")

    _generate(root, "gf180mcuD", library, cell, tmp_path / "d_first.gds")

    # A keeps its own missing-dependency diagnostic, and D's cached module is
    # not credited to A merely because the package and library names match.
    with pytest.raises(PdkPCellError, match=missing) as excinfo:
        _generate(root, "gf180mcuA", library, cell, tmp_path / "a_cell.gds")
    assert broken in str(excinfo.value)
    report = list_pdk_pcells(variant="gf180mcuA", root=str(root))
    assert report["libraries"] == []
    assert [(u["package"], u["missing_dependency"]) for u in report["unavailable"]] == [
        (broken, missing)
    ]

    report = _generate(root, "gf180mcuD", library, cell, tmp_path / "d_second.gds")

    assert report["pdk_pcell"] == {"library": library, "cell": cell, "package": package}
    _assert_box_gds(tmp_path / "d_second.gds", cell)

    listing = list_pdk_pcells(variant="gf180mcuD", root=str(root))
    assert [lib["library"] for lib in listing["libraries"]] == [library]
    assert [c["name"] for c in listing["libraries"][0]["cells"]] == [cell]
    assert listing["unavailable"] == []


@pytest.mark.parametrize(
    "wrapper_imports_registered",
    [False, True],
    ids=["registering-importer", "define-only-importer"],
)
def test_importing_a_sibling_preserves_constructor_diagnostics(
    tmp_path, wrapper_imports_registered
):
    root, package, library, cell = _toy_pdk(tmp_path, variant="gf180mcuD")
    variant_d = root / "gf180mcuD"
    missing = _unique("missing_constructor_dependency")
    # The importer must sort first for its sibling to load as an import side effect.
    optional = _unique("aaa_optional" if wrapper_imports_registered else "zzz_optional")
    body = (
        "import pya\n\n"
        "class OptionalLibrary(pya.Library):\n"
        "    def __init__(self):\n"
        f"        import {missing}\n"
    )
    if wrapper_imports_registered:
        body = f"import {package}\n" + body
    else:
        init = variant_d / "libs.tech/klayout/python" / package / "__init__.py"
        init.write_text(f"import {optional}\n" + init.read_text())
    _write_package(variant_d, optional, body)
    shutil.copytree(variant_d, root / "gf180mcuA")

    _generate(root, "gf180mcuD", library, cell, tmp_path / "first.gds")
    with pytest.raises(PdkPCellError, match=missing) as excinfo:
        _generate(root, "gf180mcuA", library, cell, tmp_path / "a.gds")
    assert optional in str(excinfo.value)
    listing = list_pdk_pcells(variant="gf180mcuA", root=str(root))
    assert listing["libraries"] == []
    assert [
        (u["package"], u["missing_dependency"]) for u in listing["unavailable"]
    ] == [(optional, missing)]
    _generate(root, "gf180mcuD", library, cell, tmp_path / "second.gds")
    _assert_box_gds(tmp_path / "second.gds", cell)
