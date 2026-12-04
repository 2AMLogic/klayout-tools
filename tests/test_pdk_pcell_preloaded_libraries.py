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
from concurrent.futures import ThreadPoolExecutor

import klayout.db as kdb
import pytest

from klayout_tools import pdk
from klayout_tools._pdk_pcell_registration import _preserve_registrations
from klayout_tools.pdk_pcell import generate_pdk_pcell, list_pdk_pcells
from test_gen_pdk_pcell import _make_install, _write_package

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


def test_registration_guard_is_scoped_to_the_scan_thread_and_technology():
    name = f"scoped_lib_{next(_COUNTER)}"
    preloaded = kdb.Library()
    preloaded.register(name)
    original_register = kdb.Library.register
    later = kdb.Library()

    with pytest.raises(RuntimeError, match="vendor error"):
        with _preserve_registrations(kdb.Library, {name: preloaded}):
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
