"""PCell library registration across variants of the same PDK (issue #8846)
and packages imported before klt's first scan (issue #8883)."""

import importlib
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


_SELF_REGISTERING_SUBCLASS = (
    "class ActiveLibrary(ToyLibrary):\n    pass\n\nActiveLibrary()"
)


def _preimport(variant, package, monkeypatch):
    """Import a variant's package directly, as an embedding script would."""
    monkeypatch.syspath_prepend(str(variant / "libs.tech/klayout/python"))
    return importlib.import_module(package)


def _spy_on_register(monkeypatch):
    calls = []
    register = kdb.Library.register

    def spy(instance, name):
        calls.append((type(instance).__name__, name))
        return register(instance, name)

    monkeypatch.setattr(kdb.Library, "register", spy)
    return calls


def _libraries(root, variant):
    report = list_pdk_pcells(variant=variant, root=str(root))
    return [(entry["library"], entry["package"]) for entry in report["libraries"]]


@pytest.mark.parametrize("in_submodule", [False, True], ids=["package", "submodule"])
def test_preimported_subclass_registration_is_listed_by_its_owning_variant(
    tmp_path, monkeypatch, in_submodule
):
    """A package imported before klt's first scan registered outside the
    import observer, so its name is already present when the scan starts. The
    scan lists that live registration instead of constructing the base class,
    whose ``register()`` destroys the handle the earlier import took."""
    root, variant_d, package, library = _variants_with_registration(
        tmp_path, _SELF_REGISTERING_SUBCLASS
    )
    if in_submodule:
        init = variant_d / "libs.tech/klayout/python" / package / "__init__.py"
        init.rename(init.with_name("libraries.py"))
        init.write_text("from . import libraries\n")
    _preimport(variant_d, package, monkeypatch)
    handle = kdb.Library.library_by_name(library)
    assert handle.layout().pcell_names() == ["ToyBox"]
    calls = _spy_on_register(monkeypatch)

    listing = list_pdk_pcells(variant="gf180mcuD", root=str(root))
    assert [(entry["library"], entry["package"]) for entry in listing["libraries"]] == [
        (library, package)
    ]
    assert [cell["name"] for cell in listing["libraries"][0]["cells"]] == ["ToyBox"]
    assert listing["unavailable"] == []
    _generate(root, "gf180mcuD", library, "ToyBox", tmp_path / "d.gds")
    _assert_box_gds(tmp_path / "d.gds", "ToyBox")

    assert calls == []
    assert handle.layout().pcell_names() == ["ToyBox"]


@pytest.mark.parametrize("owner_scans_first", [True, False])
@pytest.mark.parametrize(
    "optional_body",
    ["pass", "def __init__(self): super().__init__()"],
    ids=["inherited", "delegating"],
)
def test_second_variant_does_not_claim_a_preimported_registration(
    tmp_path, monkeypatch, owner_scans_first, optional_body
):
    """The copy's scan gets the owner's module back from ``sys.modules``. The
    live registration is not its to list, whichever variant is scanned first,
    and the owner can still use it afterwards."""
    root, variant_d, package, library = _variants_with_registration(
        tmp_path,
        _SELF_REGISTERING_SUBCLASS
        + f"\nclass OptionalLibrary(ToyLibrary):\n    {optional_body}",
    )
    shutil.copytree(variant_d, root / "gf180mcuA")
    _preimport(variant_d, package, monkeypatch)
    handle = kdb.Library.library_by_name(library)
    calls = _spy_on_register(monkeypatch)
    if owner_scans_first:
        assert _libraries(root, "gf180mcuD") == [(library, package)]

    assert _libraries(root, "gf180mcuA") == []
    assert handle.layout().pcell_names() == ["ToyBox"]

    assert _libraries(root, "gf180mcuD") == [(library, package)]
    _generate(root, "gf180mcuD", library, "ToyBox", tmp_path / "d.gds")
    _assert_box_gds(tmp_path / "d.gds", "ToyBox")
    assert calls == []
    assert handle.layout().pcell_names() == ["ToyBox"]


@pytest.mark.parametrize("export_is_class", [True, False], ids=["class", "function"])
def test_preloaded_export_shadows_its_defining_submodule(
    tmp_path, monkeypatch, export_is_class
):
    registration = (
        "class cells(ToyLibrary): pass"
        if export_is_class
        else _SELF_REGISTERING_SUBCLASS + "\ndef cells(): pass"
    )
    root, variant, package, library = _variants_with_registration(
        tmp_path, registration
    )
    init = variant / "libs.tech/klayout/python" / package / "__init__.py"
    init.rename(init.with_name("cells.py"))
    init.write_text("from .cells import cells\n")
    module = _preimport(variant, package, monkeypatch)
    handle = module.cells() if export_is_class else kdb.Library.library_by_name(library)
    calls = _spy_on_register(monkeypatch)

    assert _libraries(root, "gf180mcuD") == [(library, package)]
    _generate(root, "gf180mcuD", library, "ToyBox", tmp_path / "exported.gds")
    _assert_box_gds(tmp_path / "exported.gds", "ToyBox")
    assert calls == []
    assert handle.layout().pcell_names() == ["ToyBox"]


def test_preimported_define_only_package_still_constructs_its_library(
    tmp_path, monkeypatch
):
    """Nothing is live for a package that only defines its library class, so
    the owning scan still constructs it, exactly once."""
    root, variant_d, package, library = _variants_with_registration(tmp_path, "")
    _preimport(variant_d, package, monkeypatch)
    assert kdb.Library.library_by_name(library) is None
    calls = _spy_on_register(monkeypatch)

    assert _libraries(root, "gf180mcuD") == [(library, package)]
    _generate(root, "gf180mcuD", library, "ToyBox", tmp_path / "d.gds")
    _assert_box_gds(tmp_path / "d.gds", "ToyBox")
    assert calls == [("ToyLibrary", library)]


def test_define_only_package_exports_derived_before_base(tmp_path):
    root = tmp_path / "pdk_install"
    variant = _make_install(root, "gf180mcuD")
    package = _unique("toy")
    directory = _write_package(
        variant, package, "from .libraries import Derived, Base\n"
    )
    (directory / "libraries.py").write_text(
        "import pya\n"
        "class Base(pya.Library):\n"
        "    def __init__(self):\n"
        "        super().__init__()\n"
        f"        self.register({package!r} + type(self).__name__)\n"
        "class Derived(Base): pass\n"
    )

    assert _libraries(root, "gf180mcuD") == [
        (package + "Base", package),
        (package + "Derived", package),
    ]


@pytest.mark.parametrize("preimport_copy", [False, True])
def test_reimported_package_only_adopts_its_own_classes(
    tmp_path, monkeypatch, preimport_copy
):
    root, variant_d, package, library = _variants_with_registration(
        tmp_path, "ToyLibrary()"
    )
    variant_a = _make_install(root, "gf180mcuA")
    other_library = _unique("other_lib")
    _write_package(
        variant_a,
        package,
        "import pya\n"
        "class ToyLibrary(pya.Library):\n"
        "    def __init__(self):\n"
        "        super().__init__()\n"
        f"        self.register({other_library!r})\n",
    )
    _preimport(variant_d, package, monkeypatch)
    handle = kdb.Library.library_by_name(library)
    monkeypatch.delitem(sys.modules, package)
    if preimport_copy:
        _preimport(variant_a, package, monkeypatch)
    calls = _spy_on_register(monkeypatch)

    assert _libraries(root, "gf180mcuA") == [(other_library, package)]
    assert calls == [("ToyLibrary", other_library)]
    assert handle.layout().pcell_names() == ["ToyBox"]
