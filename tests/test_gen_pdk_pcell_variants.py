"""PCell library registration across variants of the same PDK (issue #8846)."""

import shutil

import pytest

from klayout_tools.pdk_pcell import PdkPCellError, generate_pdk_pcell, list_pdk_pcells
from test_gen_pdk_pcell import _toy_pdk, _unique, _write_package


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

    def generate(variant, cell_name):
        return generate_pdk_pcell(
            {
                "pdk_pcell": f"{library}/{cell}",
                "pdk": {"variant": variant, "root": str(root)},
                "params": {"w_um": 3.0, "h_um": 1.5},
                "options": {
                    "cell_name": cell_name,
                    "output": str(tmp_path / f"{cell_name}.gds"),
                },
            }
        )

    generate("gf180mcuD", "d_first")

    # A keeps its own missing-dependency diagnostic, and D's cached module is
    # not credited to A merely because the package and library names match.
    with pytest.raises(PdkPCellError, match=missing) as excinfo:
        generate("gf180mcuA", "a_cell")
    assert broken in str(excinfo.value)
    report = list_pdk_pcells(variant="gf180mcuA", root=str(root))
    assert report["libraries"] == []
    assert [(u["package"], u["missing_dependency"]) for u in report["unavailable"]] == [
        (broken, missing)
    ]

    report = generate("gf180mcuD", "d_second")

    assert report["pdk_pcell"] == {"library": library, "cell": cell, "package": package}
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.read(str(tmp_path / "d_second.gds"))
    top = layout.top_cell()
    assert top.name == "d_second"
    assert top.bbox() == kdb.Box(0, 0, 3000, 1500)
    vendor = layout.cell(cell)
    assert [
        shape.box
        for shape in vendor.shapes(layout.find_layer(kdb.LayerInfo(1, 0))).each()
    ] == [kdb.Box(0, 0, 3000, 1500)]

    listing = list_pdk_pcells(variant="gf180mcuD", root=str(root))
    assert [lib["library"] for lib in listing["libraries"]] == [library]
    assert [c["name"] for c in listing["libraries"][0]["cells"]] == [cell]
    assert listing["unavailable"] == []
