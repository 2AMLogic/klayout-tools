"""Observe vendor package imports and run their PCell registration fallback once."""

from __future__ import annotations

import importlib
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from importlib.machinery import FileFinder, ModuleSpec, SourceFileLoader
from pkgutil import get_importer
from types import ModuleType
from typing import Any

# Retain constructor errors so a later variant can render its own diagnostic.
_REGISTRATION: dict[ModuleType, BaseException | None] = {}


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
                _REGISTRATION[module] = None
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
    package: str, kdb: Any, imported_ids: set[int]
) -> BaseException | None:
    before = set(kdb.Library.library_ids())
    module = importlib.import_module(package)
    after = set(kdb.Library.library_ids())
    # A custom loader or a package found on another path bypasses our finder.
    if after - before - imported_ids:
        _REGISTRATION[module] = None
    if module not in _REGISTRATION:
        failure = _instantiate_library_classes(module, package, kdb)
        registered = set(kdb.Library.library_ids()) - after - imported_ids
        _REGISTRATION[module] = (
            failure.with_traceback(None)
            if failure is not None and not registered
            else None
        )
    return _REGISTRATION[module]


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
