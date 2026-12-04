"""PCell library registration across variants of the same PDK (issue #8846)."""

import shutil
import sys

import klayout.db as kdb
import pytest

from klayout_tools.pdk_pcell import PdkPCellError, generate_pdk_pcell, list_pdk_pcells
from test_gen_pdk_pcell import (
    _TOY_PACKAGE,
    _make_install,
    _toy_pdk,
    _unique,
    _write_package,
)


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


def _copy_variant_with_shared_package(variant_d, package):
    """Both variants can retry this package's constructor from its actual directory."""
    variant_a = shutil.copytree(
        variant_d,
        variant_d.parent / "gf180mcuA",
        ignore=shutil.ignore_patterns(package),
    )
    relative = f"libs.tech/klayout/python/{package}"
    (variant_a / relative).symlink_to(variant_d / relative, target_is_directory=True)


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
    unavailable = {u["package"]: u for u in report["unavailable"]}
    assert set(unavailable) == {broken, package}
    assert unavailable[broken]["missing_dependency"] == missing
    assert "selected PDK" in unavailable[package]["reason"]

    report = _generate(root, "gf180mcuD", library, cell, tmp_path / "d_second.gds")

    assert report["pdk_pcell"] == {"library": library, "cell": cell, "package": package}
    _assert_box_gds(tmp_path / "d_second.gds", cell)

    listing = list_pdk_pcells(variant="gf180mcuD", root=str(root))
    assert [lib["library"] for lib in listing["libraries"]] == [library]
    assert [c["name"] for c in listing["libraries"][0]["cells"]] == [cell]
    assert listing["unavailable"] == []


def test_failed_constructor_retries_when_next_variant_supplies_dependency(tmp_path):
    root, package, library, cell = _toy_pdk(
        tmp_path, variant="gf180mcuD", self_registering=False
    )
    python_dir = "libs.tech/klayout/python"
    d_python = root / "gf180mcuD" / python_dir
    a_python = _make_install(root, "gf180mcuA") / python_dir
    a_python.mkdir()
    (a_python / package).symlink_to(d_python / package, target_is_directory=True)

    helper = _unique("variant_helper")
    (d_python / f"{helper}.py").touch()
    init = d_python / package / "__init__.py"
    init.write_text(
        init.read_text().replace(
            "        self.layout().register_pcell",
            f"        import {helper}\n        self.layout().register_pcell",
        )
    )

    a = list_pdk_pcells(variant="gf180mcuA", root=str(root))
    assert a["libraries"] == []
    assert [(u["package"], u["missing_dependency"]) for u in a["unavailable"]] == [
        (package, helper)
    ]

    d = list_pdk_pcells(variant="gf180mcuD", root=str(root))
    assert [entry["library"] for entry in d["libraries"]] == [library]
    assert d["unavailable"] == []
    output = tmp_path / "d.gds"
    _generate(root, "gf180mcuD", library, cell, output)
    _assert_box_gds(output, cell)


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
        "    attempts = 0\n"
        "    def __init__(self):\n"
        "        type(self).attempts += 1\n"
        f"        import {missing}\n"
    )
    if wrapper_imports_registered:
        body = f"import {package}\n" + body
    else:
        init = variant_d / "libs.tech/klayout/python" / package / "__init__.py"
        init.write_text(f"import {optional}\n" + init.read_text())
    _write_package(variant_d, optional, body)
    _copy_variant_with_shared_package(variant_d, optional)

    _generate(root, "gf180mcuD", library, cell, tmp_path / "first.gds")
    assert sys.modules[optional].OptionalLibrary.attempts == 1
    with pytest.raises(PdkPCellError, match=missing) as excinfo:
        _generate(root, "gf180mcuA", library, cell, tmp_path / "a.gds")
    assert optional in str(excinfo.value)
    listing = list_pdk_pcells(variant="gf180mcuA", root=str(root))
    assert listing["libraries"] == []
    assert {u["package"]: u["missing_dependency"] for u in listing["unavailable"]} == {
        optional: missing,
        package: None,
    }
    assert sys.modules[optional].OptionalLibrary.attempts == 2  # Once per directory.
    _generate(root, "gf180mcuD", library, cell, tmp_path / "second.gds")
    _assert_box_gds(tmp_path / "second.gds", cell)


def _variants_with_registration(tmp_path, registration):
    root = tmp_path / "pdk_install"
    variant_d = _make_install(root, "gf180mcuD")
    package = _unique("toy")
    library = _unique("toy_lib")
    body = _TOY_PACKAGE.format(
        klass="ToyBox",
        libklass="ToyLibrary",
        library=library,
        cell="ToyBox",
        registration=registration,
    )
    _write_package(variant_d, package, body)
    return root, variant_d, package, library


@pytest.fixture
def native_siblings(tmp_path):
    library = _unique("native_library")
    root, variant_d, package, unused = _variants_with_registration(
        tmp_path,
        "def register_native():\n"
        "    lib = pya.Library()\n"
        "    lib.layout().register_pcell('ToyBox', ToyBox())\n"
        f"    lib.register({library!r})\n"
        "register_native()",
    )
    wrapper = _unique("aaa_wrapper")
    missing = _unique("missing_dependency")
    _write_package(
        variant_d,
        wrapper,
        f"import {package}\n"
        "import pya\n\n"
        "class WrapperLibrary(pya.Library):\n"
        "    def __init__(self):\n"
        f"        import {missing}\n",
    )
    _copy_variant_with_shared_package(variant_d, wrapper)
    return root, library, unused, wrapper, missing


def test_native_sibling_keeps_wrapper_diagnostic_and_live_handle(
    tmp_path, native_siblings
):
    root, library, _, wrapper, missing = native_siblings
    _generate(root, "gf180mcuD", library, "ToyBox", tmp_path / "first.gds")
    with pytest.raises(PdkPCellError, match=missing) as excinfo:
        _generate(root, "gf180mcuA", library, "ToyBox", tmp_path / "a.gds")
    assert wrapper in str(excinfo.value)
    listing = list_pdk_pcells(variant="gf180mcuA", root=str(root))
    assert listing["libraries"] == []
    assert [u["missing_dependency"] for u in listing["unavailable"]] == [missing, None]
    _generate(root, "gf180mcuD", library, "ToyBox", tmp_path / "second.gds")
    _assert_box_gds(tmp_path / "second.gds", "ToyBox")


def test_native_sibling_leaves_its_unused_library_unregistered(native_siblings):
    root, library, unused, _, _ = native_siblings
    listing = list_pdk_pcells(variant="gf180mcuD", root=str(root))
    assert [entry["library"] for entry in listing["libraries"]] == [library]
    assert unused not in kdb.Library.library_names()


@pytest.mark.parametrize(
    "imported_by_sibling", [False, True], ids=["direct", "sibling"]
)
def test_registered_subclass_keeps_its_inherited_library_handle(
    tmp_path, monkeypatch, imported_by_sibling
):
    root, variant_d, package, library = _variants_with_registration(
        tmp_path, "class ActiveLibrary(ToyLibrary):\n    pass\n\nActiveLibrary()"
    )
    if imported_by_sibling:
        _write_package(variant_d, _unique("aaa_importer"), f"import {package}\n")
    shutil.copytree(variant_d, root / "gf180mcuA")

    calls = []
    register = kdb.Library.register

    def spy(instance, name):
        calls.append((type(instance).__name__, name))
        return register(instance, name)

    monkeypatch.setattr(kdb.Library, "register", spy)
    _generate(root, "gf180mcuD", library, "ToyBox", tmp_path / "first.gds")
    assert list_pdk_pcells(variant="gf180mcuA", root=str(root))["libraries"] == []
    _generate(root, "gf180mcuD", library, "ToyBox", tmp_path / "second.gds")
    _assert_box_gds(tmp_path / "second.gds", "ToyBox")
    assert calls == [("ActiveLibrary", library)]


def test_cached_self_registering_package_keeps_its_define_only_export_unconstructed(
    tmp_path,
):
    optional = _unique("toy_optional")
    root, variant_d, _, library = _variants_with_registration(
        tmp_path,
        "ToyLibrary()\n\n"
        "class OptionalLibrary(pya.Library):\n"
        "    def __init__(self):\n"
        "        super().__init__()\n"
        f"        self.register({optional!r})",
    )
    shutil.copytree(variant_d, root / "gf180mcuA")
    first = list_pdk_pcells(variant="gf180mcuD", root=str(root))
    assert [entry["library"] for entry in first["libraries"]] == [library]
    assert list_pdk_pcells(variant="gf180mcuA", root=str(root))["libraries"] == []
    assert optional not in kdb.Library.library_names()
