"""A preloaded PCell library must not hide its package's other libraries (#8839).

A PDK's own KLayout autoload macro (or any session that already imported a
vendor package) leaves some of that package's ``pya.Library`` classes
constructed before klt looks. klt reuses those live libraries and keeps
their handles, but it must still discover the package's *other* libraries
through the same per-class registration it uses for a package nobody loaded
first. Skipping the whole package after finding one preloaded library made
``Second/Box`` an unknown library, where base klt generated it.

Registering a ``pya.Library`` and importing a package are process-global and
permanent, so every fixture package gets unique package and library names.
"""

from __future__ import annotations

import importlib
import itertools
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor

import klayout.db as kdb
import pytest

from klayout_tools import pdk
from klayout_tools._pdk_pcell_registration import _preserve_registrations
from klayout_tools.pdk_pcell import PdkPCellError, generate_pdk_pcell, list_pdk_pcells
from test_gen_pdk_pcell import _make_install, _unique, _write_package
from test_gen_pdk_pcell_variants import (
    _SELF_REGISTERING_SUBCLASS,
    _assert_box_gds,
    _copy_variant_with_shared_package,
    _generate,
    _libraries,
    _preimport,
    _spy_on_register,
    _variants_with_registration,
)

_COUNTER = itertools.count()

_BOX = """\
import pya


class Box(pya.PCellDeclarationHelper):
    def __init__(self):
        super().__init__()
        self.param("layer", self.TypeLayer, "Layer", default=pya.LayerInfo(1, 0))

    def display_text_impl(self):
        return "Box"

    def produce_impl(self):
        index = self.cell.layout().layer(self.layer)
        self.cell.shapes(index).insert(pya.DBox(0.0, 0.0, 1.0, 1.0))
"""


# Define-only libraries that the PDK's autoload macro would construct.
_TWO_LIBRARIES = """
class First(pya.Library):
    def __init__(self):
        super().__init__()
        self.layout().register_pcell("Box", Box())
        self.register("{first}")


class Second(pya.Library):
    def __init__(self):
        super().__init__()
        self.layout().register_pcell("Box", Box())
        self.register("{second}")


class ActiveFirst(First):
    pass
"""


_SHARED_INITIALIZER = """
class Base(pya.Library):
    def __init__(self):
        super().__init__()
        self.layout().register_pcell("Box", Box())
        self.register(self.library_name)


class First(Base):
    library_name = "{first}"


class Second(Base):
    library_name = "{second}"
"""


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    """Resolution is by explicit ``root`` here; keep the host's out of it."""
    monkeypatch.delenv("PDK_ROOT", raising=False)
    monkeypatch.delenv("PDK", raising=False)
    monkeypatch.setattr(pdk, "STORE_DIRS", [])
    monkeypatch.setattr(pdk, "CONVENTIONAL_PREFIXES", [])


@pytest.fixture(params=["First", "ActiveFirst", "shared-initializer"])
def preloaded_first(tmp_path, monkeypatch, request):
    """``(root, first, second, handle)``: only the first library is constructed.

    ``handle`` is ``First``'s live library, as the vendor's autoload macro
    leaves it before klt runs.
    """
    root = tmp_path / "pdk_install"
    variant_dir = _make_install(root, "sky130A")
    n = next(_COUNTER)
    package, first, second = f"twolibs_{n}", f"two_first_{n}", f"two_second_{n}"
    if request.param == "shared-initializer":
        package_dir = _write_package(
            variant_dir, package, "from .libs import First, Second\n"
        )
        (package_dir / "libs.py").write_text(
            _BOX + _SHARED_INITIALIZER.format(first=first, second=second)
        )
        preload = "First"
    else:
        package_dir = _write_package(
            variant_dir,
            package,
            _BOX + _TWO_LIBRARIES.format(first=first, second=second),
        )
        preload = request.param
    monkeypatch.syspath_prepend(str(package_dir.parent))
    module = importlib.import_module(package)
    getattr(module, preload)()  # The autoload macro leaves Second alone.
    handle = kdb.Library.library_by_name(first)
    assert handle is not None
    assert kdb.Library.library_by_name(second) is None
    return root, first, second, handle


def test_both_libraries_are_discoverable_when_only_the_first_is_preloaded(
    preloaded_first,
):
    root, first, second, handle = preloaded_first

    report = list_pdk_pcells(variant="sky130A", root=str(root))

    assert {
        lib["library"]: [c["name"] for c in lib["cells"]] for lib in report["libraries"]
    } == {
        first: ["Box"],
        second: ["Box"],
    }
    assert report["unavailable"] == []
    assert kdb.Library.library_by_name(first) is handle


@pytest.mark.parametrize("which", ["first", "second"])
def test_either_library_generates_and_the_preloaded_handle_survives(
    preloaded_first, tmp_path, which
):
    root, first, second, handle = preloaded_first
    library = {"first": first, "second": second}[which]
    output = tmp_path / f"{which}.gds"

    report = generate_pdk_pcell(
        {
            "pdk_pcell": f"{library}/Box",
            "pdk": {"variant": "sky130A", "root": str(root)},
            "options": {"cell_name": which, "output": str(output)},
        }
    )

    assert output.is_file()
    assert report["pdk_pcell"]["library"] == library
    assert kdb.Library.library_by_name(first) is handle
    assert kdb.Library.library_by_name(second) is not None
    assert handle.layout().pcell_names() == ["Box"]


def test_registration_guard_is_scoped_to_the_scan_thread_and_technology(tmp_path):
    name = f"scoped_lib_{next(_COUNTER)}"
    preloaded = kdb.Library()
    preloaded.register(name)
    original_register = kdb.Library.register
    later = kdb.Library()

    with pytest.raises(RuntimeError, match="vendor error"):
        with _preserve_registrations(kdb.Library, [preloaded], tmp_path / "vendor"):
            register_later = later.register
            specific = kdb.Library()
            specific.add_technology("test-tech")
            specific.register(name)
            assert kdb.Library.library_by_name(name, "test-tech") is specific
            assert kdb.Library.library_by_name(name) is preloaded

            external = kdb.Library()
            with ThreadPoolExecutor(max_workers=1) as worker:
                worker.submit(external.register, name).result()
            assert kdb.Library.library_by_name(name) is external
            raise RuntimeError("vendor error")

    assert kdb.Library.register is original_register
    register_later(name)
    assert kdb.Library.library_by_name(name) is later


@pytest.mark.parametrize("preimport", [True, False], ids=["preloaded", "cold"])
def test_technology_bound_library_survives_discovery_and_generation(
    tmp_path, monkeypatch, preimport
):
    root, variant, package, library = _variants_with_registration(
        tmp_path, _SELF_REGISTERING_SUBCLASS
    )
    init = variant / "libs.tech/klayout/python" / package / "__init__.py"
    init.write_text(
        init.read_text().replace(
            "        self.register(",
            "        self.add_technology('gf180mcuD')\n        self.register(",
        )
    )
    if preimport:
        _preimport(variant, package, monkeypatch)
    handle = kdb.Library.library_by_name(library, "gf180mcuD")
    calls = _spy_on_register(monkeypatch)

    assert _libraries(root, "gf180mcuD") == [(library, package)]
    _generate(root, "gf180mcuD", library, "ToyBox", tmp_path / "technology.gds")
    _assert_box_gds(tmp_path / "technology.gds", "ToyBox")
    assert calls == ([] if preimport else [("ActiveLibrary", library)])
    if preimport:
        assert handle is kdb.Library.library_by_name(library, "gf180mcuD")
        assert handle.layout().pcell_names() == ["ToyBox"]


@pytest.mark.parametrize("trace_before_import", [False, True])
def test_vendor_captured_register_preserves_handle_and_finds_missing_export(
    tmp_path, monkeypatch, trace_before_import
):
    other = _unique("second_lib")
    root, variant, package, library = _variants_with_registration(
        tmp_path,
        _SELF_REGISTERING_SUBCLASS
        + "\nclass Optional(ToyLibrary):\n    def __init__(self): super().__init__()\n"
        "\nclass Second(pya.Library):\n"
        "    def __init__(self):\n"
        "        super().__init__()\n"
        "        self.layout().register_pcell('ToyBox', ToyBox())\n"
        f"        register_library(self, {other!r})",
    )
    init = variant / "libs.tech/klayout/python" / package / "__init__.py"
    init.write_text(
        init.read_text()
        .replace("import pya", "import pya\nregister_library = pya.Library.register")
        .replace("self.register(", "register_library(self, ")
    )
    init.rename(init.with_name("libraries.py"))
    init.write_text(
        "from .libraries import ToyLibrary, ActiveLibrary, Optional, Second\n"
    )
    calls = _spy_on_register(monkeypatch) if trace_before_import else None
    _preimport(variant, package, monkeypatch)
    handle = kdb.Library.library_by_name(library)
    defining = sys.modules[f"{package}.libraries"]
    original_register = defining.register_library
    if calls is None:
        calls = _spy_on_register(monkeypatch)
    calls.clear()

    assert sorted(_libraries(root, "gf180mcuD")) == sorted(
        [(library, package), (other, package)]
    )
    for name in (library, other):
        output = tmp_path / f"{name}.gds"
        _generate(root, "gf180mcuD", name, "ToyBox", output)
        _assert_box_gds(output, "ToyBox")
    assert handle.layout().pcell_names() == ["ToyBox"]
    assert calls == ([("Second", other)] if trace_before_import else [])
    assert defining.register_library is original_register


def test_reexport_from_cached_foreign_submodule_keeps_original_owner(
    tmp_path, monkeypatch
):
    root, owner, package, library = _variants_with_registration(
        tmp_path, _SELF_REGISTERING_SUBCLASS
    )
    relative = f"libs.tech/klayout/python/{package}/__init__.py"
    init = owner / relative
    init.rename(init.with_name("cells.py"))
    init.write_text("from .cells import ActiveLibrary, ToyLibrary\n")
    copy = shutil.copytree(owner, root / "gf180mcuA")
    copy_cells = (copy / relative).with_name("cells.py")
    copy_cells.write_text(copy_cells.read_text().replace(library, _unique("copy_lib")))
    original = _preimport(owner, package, monkeypatch)
    handle = kdb.Library.library_by_name(library)
    monkeypatch.delitem(sys.modules, package)
    assert (
        _preimport(copy, package, monkeypatch).ActiveLibrary is original.ActiveLibrary
    )
    calls = _spy_on_register(monkeypatch)

    assert _libraries(root, "gf180mcuA") == []
    with pytest.raises(PdkPCellError, match=library):
        _generate(root, "gf180mcuA", library, "ToyBox", tmp_path / "foreign.gds")
    assert not (tmp_path / "foreign.gds").exists()
    monkeypatch.setitem(sys.modules, package, original)
    assert _libraries(root, "gf180mcuD") == [(library, package)]
    _generate(root, "gf180mcuD", library, "ToyBox", tmp_path / "owner.gds")
    _assert_box_gds(tmp_path / "owner.gds", "ToyBox")
    assert handle.layout().pcell_names() == ["ToyBox"]
    assert calls == []


def test_same_name_libraries_select_the_variant_then_the_generic_fallback(
    tmp_path, monkeypatch
):
    root, variant, package, library = _variants_with_registration(
        tmp_path,
        "generic = ToyLibrary()\n"
        "class Specific(pya.Library):\n"
        "    def __init__(self):\n"
        "        super().__init__()\n"
        "        self.add_technology('gf180mcuD')\n"
        "        self.layout().register_pcell('Specific', ToyBox())\n"
        "        self.register(generic.name())\n",
    )
    _copy_variant_with_shared_package(variant, package)
    _preimport(variant, package, monkeypatch)
    generic = kdb.Library.library_by_name(library)
    calls = _spy_on_register(monkeypatch)

    for variant_name, cell in [("gf180mcuD", "Specific"), ("gf180mcuA", "ToyBox")]:
        report = list_pdk_pcells(variant=variant_name, root=str(root))
        assert report["unavailable"] == []
        assert [lib["library"] for lib in report["libraries"]] == [library]
        assert [c["name"] for c in report["libraries"][0]["cells"]] == [cell]
        output = tmp_path / f"{variant_name}.gds"
        _generate(root, variant_name, library, cell, output)
        _assert_box_gds(output, cell)
    assert calls == [("Specific", library)]
    assert generic.layout().pcell_names() == ["ToyBox"]


@pytest.mark.parametrize("remove", ["delete", "unregister"])
def test_cached_directory_does_not_adopt_a_recycled_library_id(
    tmp_path, monkeypatch, remove
):
    if not hasattr(kdb.Library, remove):
        pytest.skip("unregister requires KLayout 0.30.5")
    root, variant, package, library = _variants_with_registration(
        tmp_path, _SELF_REGISTERING_SUBCLASS
    )
    _preimport(variant, package, monkeypatch)
    handle = kdb.Library.library_by_name(library)
    assert _libraries(root, "gf180mcuD") == [(library, package)]
    original_id = handle.id()
    getattr(handle, remove)()
    replacement = kdb.Library()
    replacement.register(library)
    assert replacement.id() == original_id

    assert _libraries(root, "gf180mcuD") == []
    with pytest.raises(PdkPCellError, match=library):
        _generate(root, "gf180mcuD", library, "ToyBox", tmp_path / "recycled.gds")
