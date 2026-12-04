"""Observe vendor package imports and avoid repeating completed PCell registrations."""

from __future__ import annotations

import importlib
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from importlib.machinery import FileFinder, ModuleSpec, SourceFileLoader
from importlib.util import find_spec
from pathlib import Path
from pkgutil import get_importer
from types import ModuleType
from typing import Any

_COMPLETED_MODULES: set[ModuleType] = set()


class VendorImportConflict(ImportError):
    """Python resolved a vendor module outside the selected PDK package."""


def _belongs_to_package(origin: str | None, package_dir: Path) -> bool:
    # Two installs can symlink just __init__.py but ship different siblings.
    if not origin:
        return False
    return Path(origin).parent.resolve().is_relative_to(package_dir.resolve())


def import_vendor_module(name: str, package_dir: Path) -> ModuleType:
    """Verify Python's import target before running vendor registration or drawing."""

    def check_origin(origin: str | None) -> None:
        if not _belongs_to_package(origin, package_dir):
            raise VendorImportConflict(
                f"vendor module {name!r} resolves to {origin!r}, but the selected PDK "
                f"requires '{package_dir}'. Use a fresh Python process with that PDK."
            )

    if name not in sys.modules:
        # A package can register a KLayout library as soon as its initializer runs.
        spec = find_spec(name)
        if spec is None:
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)
        check_origin(spec.origin)
    module = importlib.import_module(name)
    check_origin(getattr(module, "__file__", None))
    return module


def preloaded_libraries(directory: str, kdb: Any) -> dict[str, list[dict[str, Any]]]:
    """Group live vendor libraries whose Python package belongs to this install."""
    loaded: dict[str, list[dict[str, Any]]] = {}
    for name in kdb.Library.library_names():
        handle = kdb.Library.library_by_name(name)
        if handle is None:
            continue
        package = type(handle).__module__.split(".", 1)[0]
        origin = getattr(sys.modules.get(package), "__file__", None)
        # Different PDK variants can ship identically named Python packages.
        if _belongs_to_package(origin, Path(directory, package)):
            loaded.setdefault(package, []).append(
                {"library": name, "package": package, "handle": handle}
            )
    return loaded


@contextmanager
def observe_package_imports(directory: str, kdb: Any) -> Iterator[set[int]]:
    """Observe each top-level vendor package while its initializer is executing.

    Nested imports finish first and claim their own IDs. This works even when
    the vendor registers a bare Library in a function and retains no reference.
    """
    imported_ids: set[int] = set()
    importer = get_importer(directory)
    if not isinstance(importer, FileFinder):
        yield imported_ids
        return
    finder: FileFinder = importer

    class PackageLoader(SourceFileLoader):
        def exec_module(self, module: ModuleType) -> None:
            before = set(kdb.Library.library_ids())
            super().exec_module(module)
            added = set(kdb.Library.library_ids()) - before - imported_ids
            if added:
                _COMPLETED_MODULES.add(module)
                imported_ids.update(added)

    class PackageFinder(FileFinder):
        def find_spec(
            self, fullname: str, target: ModuleType | None = None
        ) -> ModuleSpec | None:
            spec = finder.find_spec(fullname, target)
            if (
                spec is not None
                and spec.submodule_search_locations is not None
                and type(spec.loader) is SourceFileLoader
            ):
                spec.loader = PackageLoader(fullname, spec.loader.path)
            return spec

        def invalidate_caches(self) -> None:
            finder.invalidate_caches()

    sys.path_importer_cache[directory] = PackageFinder(directory)
    try:
        yield imported_ids
    finally:
        sys.path_importer_cache[directory] = finder


def load_package(
    package: str, directory: str, kdb: Any, imported_ids: set[int]
) -> BaseException | None:
    before = set(kdb.Library.library_ids())
    module = import_vendor_module(package, Path(directory, package))
    after = set(kdb.Library.library_ids())
    # A custom loader can bypass our finder.
    if after - before - imported_ids:
        _COMPLETED_MODULES.add(module)
    if module in _COMPLETED_MODULES:
        return None

    failure = _instantiate_library_classes(module, package, kdb)
    registered = set(kdb.Library.library_ids()) - after - imported_ids
    if failure is not None and not registered:
        # This directory keeps its diagnostic. Another may supply the dependency.
        return failure
    _COMPLETED_MODULES.add(module)
    return None


def _instantiate_library_classes(
    module: Any, package: str, kdb: Any
) -> BaseException | None:
    """Instantiate the package's ``pya.Library`` subclasses that have yet to register.

    Only called when importing the package registered nothing by itself. The
    vendor's own ``__init__`` does the registering -- klt just constructs the
    class the vendor exported, exactly as the PDK's own autoload macro does
    (sky130A's ``sky130_pcells.lym``: ``from cells import sky130`` then
    ``sky130()``).

    Restricted to classes *defined by* this package (``__module__`` inside it)
    so a class merely re-exported from a sibling package is not registered
    twice under two different owners. Returns the first exception raised by a
    vendor constructor, or ``None``; a failure never aborts the remaining
    classes.
    """
    prefix = f"{package}."
    failure: BaseException | None = None
    for value in list(vars(module).values()):
        if not isinstance(value, type) or not issubclass(value, kdb.Library):
            continue
        if value is kdb.Library:
            continue
        origin = getattr(value, "__module__", "")
        if origin != package and not origin.startswith(prefix):
            continue
        # Reconstructing a sibling's or another variant's live library destroys
        # its handle. KLayout retains the concrete Python class on that handle.
        if any(
            type(kdb.Library.library_by_id(lib_id)) is value
            for lib_id in kdb.Library.library_ids()
        ):
            continue
        try:
            value()
        except Exception as exc:  # - reported, never re-raised
            failure = failure or exc
    return failure
