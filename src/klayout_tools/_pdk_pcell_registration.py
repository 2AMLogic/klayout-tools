"""Observe vendor package imports and avoid repeating completed PCell registrations."""

from __future__ import annotations

import getpass
import importlib
import io
import os
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from importlib.machinery import FileFinder, ModuleSpec, SourceFileLoader
from importlib.util import find_spec
from pathlib import Path
from pkgutil import get_importer
from threading import local
from types import ModuleType
from typing import Any

from ._broken_pipe import print_diagnostic
from ._c_stdout import native_stdout_to_stderr
from ._process_output import preserved_logging
from .pdk_families import pdk_variant_family

_COMPLETED_MODULES: set[ModuleType] = set()


class VendorImportConflict(ImportError):
    """Python resolved a vendor module outside the selected PDK package."""


class MissingLoginUser(LookupError):
    """A vendor package read ``USER`` while none was set and none could be supplied."""

    def __init__(self) -> None:
        super().__init__(
            "KeyError: 'USER' -- the package reads the USER environment variable "
            "when it is imported, USER is unset, and no account name could be "
            "looked up for this process to supply one; set USER to the local "
            "service account name and retry"
        )


@contextmanager
def vendor_stdout_to_stderr() -> Iterator[None]:
    """Keep vendor PCell output off stdout, which carries klt's JSON report.

    IHP's libraries warn through ``pya.Logger`` (native fd 1) and report draw
    failures with ``print()`` (issue #11790). What vendor Python writes to
    either stream is held until the call returns, so a stderr reader that has
    gone cannot raise inside registration or drawing. A ``logging`` handler the
    vendor binds to the held stream is removed with the rest of what the call
    did to ``logging``, so the caller's later records are not swallowed. Also a
    decorator.
    """
    held = io.TextIOWrapper(
        io.BytesIO(), encoding="utf-8", errors="backslashreplace", write_through=True
    )
    try:
        with native_stdout_to_stderr(), preserved_logging(held):
            with redirect_stdout(held), redirect_stderr(held):
                yield
    finally:
        # ``held`` stays open: a vendor may keep a reference to it.
        if text := held.buffer.getvalue().decode("utf-8", "replace"):
            print_diagnostic(text.removesuffix("\n"))


@contextmanager
def login_user() -> Iterator[bool]:
    """Supply the ``USER`` a login shell sets while a vendor package loads.

    open_pdks gf180mcu's ``draw_efuse`` reads ``os.environ["USER"]`` when it is
    imported, so a service environment without the variable lost the whole
    library (issue #10500). The value is this process's account name. A
    caller's own ``USER`` is never replaced, and a supplied one is removed
    again so the caller's environment is unchanged.

    Yields whether the package loads with no ``USER`` at all: the caller set
    none and no account name resolved. Only the load knows that. Once a
    supplied value is removed, the environment reads the same either way.
    """
    unset = "USER" not in os.environ
    supplied = unset
    if unset:
        try:
            os.environ["USER"] = getpass.getuser()
        except (ImportError, KeyError, OSError):  # this uid has no account entry
            supplied = False
    try:
        yield unset and not supplied
    finally:
        if supplied:
            os.environ.pop("USER", None)


def diagnosed_reason(exc: BaseException) -> str | None:
    """The ``unavailable`` reason for a load failure whose fix klt can name."""
    if isinstance(exc, (VendorImportConflict, MissingLoginUser)):
        return str(exc)
    return None


def _belongs_to_package(origin: str | None, package_dir: Path) -> bool:
    # Two installs can symlink just __init__.py but ship different siblings.
    if not origin:
        return False
    return Path(origin).parent.resolve().is_relative_to(package_dir.resolve())


def bind_compat_shim(name: str, shim_dir: Path) -> None:
    """Make ``name`` resolve from ``shim_dir`` alone, or refuse it.

    A shim already imported wins over ``sys.path``, whichever install it came
    from. IHP's ``cni`` has no ``__init__.py``, and such a namespace package has
    no origin of its own: check the directory it searches first, and every part
    of it already imported. It also searches every ``sys.path`` entry, again
    whenever ``sys.path`` changes, so it is then limited to that first directory:
    neither a later install nor a module missing here can bring in another's.
    """
    spec = None
    shim = sys.modules.get(name)
    if shim is not None:
        found = list(getattr(shim, "__path__", ()))[:1]
    elif (spec := find_spec(name)) is not None:
        parts = spec.submodule_search_locations
        found = list(parts)[:1] if parts else [str(spec.origin)]
    else:
        return  # the package import reports it missing
    found += [
        file
        for key, module in sys.modules.copy().items()
        if key == name or key.startswith(name + ".")
        if (file := getattr(module, "__file__", None))
    ]
    root = shim_dir.resolve()
    for origin in found:
        # A directory is judged by itself, a file by the directory holding it.
        path = Path(origin)
        if not (path if path.is_dir() else path.parent).resolve().is_relative_to(root):
            raise VendorImportConflict(
                f"compat shim {name!r} resolves to {origin!r}, but the selected PDK "
                f"requires '{shim_dir}'. Use a fresh Python process with that PDK."
            )
    if spec is None or not spec.has_location:
        shim = importlib.import_module(name)  # a namespace package runs no code
        first = list(getattr(shim, "__path__", ()))[:1]
        if first and getattr(shim, "__file__", None) is None:
            shim.__path__ = first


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


def _owns_class(package_dir: Path, cls: type) -> bool:
    # A package attribute can shadow its submodule or re-export a class from a
    # different install. Check the module that actually defines the live class.
    origin = cls.__module__
    if origin != package_dir.name and not origin.startswith(package_dir.name + "."):
        return False
    module = sys.modules.get(origin)
    return (
        module is not None
        and _belongs_to_package(getattr(module, "__file__", None), package_dir)
        and any(value is cls for value in vars(module).values())
    )


def live_libraries(kdb: Any) -> dict[int, Any]:
    """Snapshot the native registry, retaining the handle at each reusable ID."""
    return {
        lib_id: kdb.Library.library_by_id(lib_id)
        for lib_id in kdb.Library.library_ids()
    }


def preloaded_libraries(directory: str, kdb: Any) -> dict[str, list[Any]]:
    """Group live vendor library handles by their owning package in this install."""
    loaded: dict[str, list[Any]] = {}
    for handle in live_libraries(kdb).values():
        cls = type(handle)
        package = cls.__module__.split(".", 1)[0]
        package_dir = Path(directory, package)
        module = sys.modules.get(package)
        if (
            module is not None
            and _belongs_to_package(getattr(module, "__file__", None), package_dir)
            and _owns_class(package_dir, cls)
        ):
            loaded.setdefault(package, []).append(handle)
    return loaded


def libraries_for_technology(
    loaded: list[tuple[str, Any]], variant: str, kdb: Any
) -> list[dict[str, Any]]:
    """Select live libraries from this install for the requested PDK variant.

    A vendor binds a library to its KLayout *technology* name, which need not be
    the install's variant name: ``ihp-sg13g2`` ships technology ``sg13g2``. So
    a library bound to the variant or to its family name matches (issue #11790).
    Under one library name the variant wins over the family, and either wins
    over an unbound library.
    """
    family = pdk_variant_family(variant)
    selected: dict[str, dict[str, Any]] = {}
    ranks: dict[str, int] = {}
    for package, handle in loaded:
        if handle._destroyed() or kdb.Library.library_by_id(handle.id()) is not handle:
            continue
        name = handle.name()
        technologies = handle.technologies()
        if variant in technologies:
            rank = 2
        elif family in technologies:
            rank = 1
        elif not technologies:
            rank = 0
        else:
            continue
        # Among equals, the last technology match and the first unbound one win.
        best = ranks.get(name, -1)
        if rank > best or (rank and rank == best):
            ranks[name] = rank
            selected[name] = {"library": name, "package": package, "handle": handle}
    return [selected[name] for name in sorted(selected)]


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


def _reads_user(failure: BaseException | None) -> bool:
    return isinstance(failure, KeyError) and failure.args == ("USER",)


def load_package(
    package: str,
    directory: str,
    kdb: Any,
    imported_ids: set[int],
    preloaded: Sequence[Any],
) -> BaseException | None:
    """Load a vendor package under :func:`login_user`.

    A failed import raises; a failed library constructor is returned. Either
    becomes :class:`MissingLoginUser` when it is a ``USER`` read made with no
    ``USER`` in the environment. With one in place, the caller's or the
    supplied one, ``KeyError('USER')`` comes from some other mapping of the
    vendor's and is reported as it is.
    """
    with login_user() as without_user:
        try:
            failure = _load_package(package, directory, kdb, imported_ids, preloaded)
        except KeyError as exc:
            if without_user and _reads_user(exc):
                raise MissingLoginUser from exc
            raise
    if without_user and _reads_user(failure):
        return MissingLoginUser()
    return failure


def _load_package(
    package: str,
    directory: str,
    kdb: Any,
    imported_ids: set[int],
    preloaded: Sequence[Any],
) -> BaseException | None:
    before = set(kdb.Library.library_ids())
    package_dir = Path(directory, package)
    module = import_vendor_module(package, package_dir)
    after = set(kdb.Library.library_ids())
    # A custom loader can bypass our finder.
    if after - before - imported_ids:
        _COMPLETED_MODULES.add(module)
    if module in _COMPLETED_MODULES:
        return None

    with _preserve_registrations(kdb.Library, preloaded, package_dir):
        failure = _instantiate_library_classes(module, package_dir, kdb)
    registered = set(kdb.Library.library_ids()) - after - imported_ids
    if failure is not None and not registered:
        # This directory keeps its diagnostic. Another may supply the dependency.
        return failure
    _COMPLETED_MODULES.add(module)
    return None


@contextmanager
def _preserve_registrations(
    library_class: Any, preloaded: Sequence[Any], package_dir: Path
) -> Iterator[None]:
    """Keep a fallback constructor from replacing an adopted library.

    Only the vendor knows the name it will pass to register. Two subclasses
    can share an initializer yet choose different names, or delegate through
    different initializers and choose the same name.
    """
    if not preloaded:
        yield
        return
    scan = local()
    scan.protected = {(lib.name(), frozenset(lib.technologies())) for lib in preloaded}

    def guarded(register: Any) -> Any:
        def register_missing(library: Any, name: str) -> None:
            protected = getattr(scan, "protected", None)
            if protected and (name, frozenset(library.technologies())) in protected:
                return
            register(library, name)

        return register_missing

    # Each alias forwards to its own original method, including on other threads.
    patched = []
    try:
        for owner, attr, original in _registration_bindings(package_dir, library_class):
            wrapper = guarded(original)
            setattr(owner, attr, wrapper)
            patched.append((owner, attr, original, wrapper))
        yield
    finally:
        del scan.protected  # A vendor may retain the wrapper.
        for owner, attr, original, wrapper in reversed(patched):
            if vars(owner).get(attr) is wrapper:
                setattr(owner, attr, original)


def _registration_bindings(
    package_dir: Path, library_class: Any
) -> Iterator[tuple[Any, str, Any]]:
    """The register method and unbound aliases saved in vendor module globals."""
    owners = [cls for cls in library_class.__mro__ if "register" in vars(cls)]
    methods = tuple(vars(cls)["register"] for cls in owners)
    yield owners[0], "register", methods[0]
    package = package_dir.name
    prefix = package + "."
    for name, module in sys.modules.copy().items():
        if name != package and not name.startswith(prefix):
            continue
        if module is None or not _belongs_to_package(
            getattr(module, "__file__", None), package_dir
        ):
            continue
        for attr, value in vars(module).copy().items():
            if any(value is method for method in methods):
                yield module, attr, value


def _instantiate_library_classes(
    module: ModuleType, package_dir: Path, kdb: Any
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
        if not _owns_class(package_dir, value):
            continue
        # A base and a derived export can register distinct names through the
        # same constructor. Only an exact class match identifies a live export.
        if any(
            type(kdb.Library.library_by_id(lib_id)) is value
            for lib_id in kdb.Library.library_ids()
        ):
            continue
        try:
            value()
        except Exception as exc:  # - reported, never re-raised
            if failure is None:
                # Keep the diagnostic without retaining the constructor's
                # frames (and their caller's layout) through a traceback.
                exc.__context__ = exc.__cause__ = None
                failure = exc.with_traceback(None)
    return failure
