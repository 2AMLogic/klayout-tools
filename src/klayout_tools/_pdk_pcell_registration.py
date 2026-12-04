"""Observe vendor package imports and avoid repeating completed PCell registrations."""

from __future__ import annotations

import importlib
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from importlib.machinery import FileFinder, ModuleSpec, SourceFileLoader
from pkgutil import get_importer
from types import ModuleType
from typing import Any, NamedTuple

_COMPLETED_MODULES: set[ModuleType] = set()


class PackageLoad(NamedTuple):
    """How one directory's scan of a vendor package ended.

    ``failure`` is the first vendor constructor exception this directory is
    to report, or ``None``. ``adopted`` names the live libraries the package
    registered before any scan, which the caller's name diff cannot see.
    """

    failure: BaseException | None
    adopted: set[str]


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
    package: str, lib_dir: str, kdb: Any, imported_ids: set[int]
) -> PackageLoad:
    """Import ``package`` from ``lib_dir`` and report how the load ended.

    An embedding script may have imported the package before any scan. That
    import ran outside :func:`observe_package_imports`, so the directory the
    module was resolved from adopts the live libraries of its own classes
    instead of constructing them again.
    """
    before = set(kdb.Library.library_ids())
    module = importlib.import_module(package)
    after = set(kdb.Library.library_ids())
    # A custom loader or a package found on another path bypasses our finder.
    if after - before - imported_ids:
        _COMPLETED_MODULES.add(module)
        return PackageLoad(None, set())
    if module in _COMPLETED_MODULES:
        return PackageLoad(None, set())

    own_module = _resolved_from(module, package, lib_dir)
    registered_names = _registered_libraries(module, kdb)
    if registered_names:
        # Even when a copy is scanned first, the cached module has already
        # registered. Leave its names for the owning directory to adopt.
        if own_module:
            _COMPLETED_MODULES.add(module)
            return PackageLoad(None, registered_names)
        return PackageLoad(None, set())

    failure = _instantiate_library_classes(module, package, kdb)
    registered = set(kdb.Library.library_ids()) - after - imported_ids
    if failure is not None and not registered:
        # This directory keeps its diagnostic. Another may supply the dependency.
        return PackageLoad(failure, set())
    # Another directory's module stays uncompleted for its owner's first scan.
    if own_module:
        _COMPLETED_MODULES.add(module)
    return PackageLoad(None, set())


def _resolved_from(module: Any, package: str, lib_dir: str) -> bool:
    """Whether ``module`` is the package under ``lib_dir``, not a module of
    the same name that another path supplied."""
    origin = getattr(module, "__file__", None)
    if not origin:
        return False
    expected = os.path.join(lib_dir, package, "__init__.py")
    return os.path.realpath(origin) == os.path.realpath(expected)


def _registered_libraries(module: ModuleType, kdb: Any) -> set[str]:
    """Find live registrations belonging to this particular package object."""
    adopted: set[str] = set()
    for name in kdb.Library.library_names():
        library = kdb.Library.library_by_name(name)
        if library is not None and _owns_class(module, type(library)):
            adopted.add(name)
    return adopted


def _owns_class(module: ModuleType, cls: type) -> bool:
    package, *submodules = cls.__module__.split(".")
    if package != module.__name__:
        return False
    # Follow the imported package's own submodules. A previous import can
    # leave a registered class with the very same module and class names.
    for part in submodules:
        child = vars(module).get(part)
        if not isinstance(child, ModuleType):
            return False
        module = child
    return any(value is cls for value in vars(module).values())


def _defined_by(value: Any, package: str) -> bool:
    """Whether ``package`` or one of its submodules defines the class ``value``."""
    origin = getattr(value, "__module__", "")
    return origin == package or origin.startswith(f"{package}.")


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
    failure: BaseException | None = None
    for value in list(vars(module).values()):
        if not isinstance(value, type) or not issubclass(value, kdb.Library):
            continue
        if value is kdb.Library:
            continue
        if not _defined_by(value, package):
            continue
        # Two exports can alias one class, but a base and its subclass can
        # register distinct libraries even when the subclass is exported first.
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
