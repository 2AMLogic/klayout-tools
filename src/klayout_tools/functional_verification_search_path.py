"""``testbench.search_path`` resolution and the ``env.PYTHONPATH``
rejection of the cocotb functional-verification flow.

Split out of ``functional_verification.py`` (the #1909 SDF-split
precedent, for headroom under the per-file size ratchet) when issue #5797
widened ``search_path`` from a single directory to an ordered list.
Names that stay in ``functional_verification.py`` are reached as
``_fv.<name>`` at call time, so monkeypatching them on
``klayout_tools.functional_verification`` still takes effect; every name
is re-exported from there.
"""

from __future__ import annotations

import os
from importlib.machinery import PathFinder
from typing import Any, NamedTuple

from . import _verilog_top
from ._provenance import sha256_file_required
from .functional_verification_base import FunctionalVerificationError
from .functional_verification_initial_state import resolve_module_plusargs


class _TestbenchTarget(NamedTuple):
    module: str
    module_dirs: list[str]
    testcase: str | list[str] | None
    plusargs: list[str]
    module_path: str | None  # Only resolved for a cocotb run or a pinned check.

    def verify_import(self, test_dir: str | None) -> None:
        """Check Python's file selection without executing the bench.

        Cocotb prepends its working directory to the path passed by
        ``_run_test``. The declared directories come next and already contain
        the entry file. Startup hooks can change this order, so a run
        also verifies the actual import inside each simulator.
        Offline checks only consider the request's directories.
        """
        assert self.module_path is not None
        # Cocotb strips and splits COCOTB_TEST_MODULES on commas. Python
        # treats dots as package boundaries and splits PYTHONPATH itself.
        name = self.module
        if name != name.strip() or "," in name or "." in name:
            raise FunctionalVerificationError(
                f"request.testbench.module must name one top-level Python module "
                f"without surrounding whitespace: {name!r}"
            )
        for directory in self.module_dirs:
            if os.pathsep in directory:
                raise FunctionalVerificationError(
                    f"testbench directory {directory!r} contains the PYTHONPATH "
                    f"separator {os.pathsep!r}"
                )
        dirs = self.module_dirs if test_dir is None else [test_dir, *self.module_dirs]
        # A package can appear beside the file between checks in one process.
        PathFinder.invalidate_caches()
        spec = PathFinder.find_spec(name, dirs)
        origin = spec.origin if spec else None
        expected = os.path.realpath(self.module_path)
        if origin is None or os.path.realpath(origin) != expected:
            raise FunctionalVerificationError(
                f"testbench module {name!r} resolves to {origin!r}, "
                f"expected {self.module_path!r}"
            )

    def module_sha256(self) -> str:
        assert self.module_path is not None
        try:
            return sha256_file_required(self.module_path)
        except OSError as exc:
            raise FunctionalVerificationError(
                f"Cannot read testbench module {self.module_path!r}: {exc}"
            ) from exc


def _resolve_testbench(
    testbench: Any, request_dir: str, *, require_module: bool = True
) -> _TestbenchTarget:
    """Resolve a cocotb testbench without importing it.

    Runs and pinned checks need the first matching file on ``testbench.search_path``
    (defaulting to the request directory). Legacy checks validate only the declaration.
    During execution this check catches a missing module before cocotb imports
    it inside the simulator. In that case cocotb can exit zero and write no
    ``results.xml``, leaving no test results to grade.
    """
    if not isinstance(testbench, dict):
        raise FunctionalVerificationError("request.testbench must be a JSON object")

    module = testbench.get("module")
    if not isinstance(module, str) or not module:
        raise FunctionalVerificationError(
            "request.testbench.module must be a non-empty string"
        )
    if module.endswith(".py") or os.sep in module or "/" in module:
        raise FunctionalVerificationError(
            f"request.testbench.module must be a Python module name, not a "
            f"path: {module!r}"
        )

    module_dirs, module_path = _resolve_testbench_module(
        testbench.get("search_path"), request_dir, module, require_module=require_module
    )

    testcase = _verilog_top.testcase(
        testbench.get("testcase"),
        "request.testbench.testcase",
        FunctionalVerificationError,
    )
    plusargs = resolve_module_plusargs(testbench, FunctionalVerificationError)
    return _TestbenchTarget(module, module_dirs, testcase, plusargs, module_path)


def resolve_testbench_search_dirs(
    search_path: Any, request_dir: str, module: str, *, require_module: bool = True
) -> list[str]:
    """Return just the ordered import directories for callers of the original API."""
    dirs, _ = _resolve_testbench_module(
        search_path, request_dir, module, require_module=require_module
    )
    return dirs


def _resolve_testbench_module(
    search_path: Any, request_dir: str, module: str, *, require_module: bool
) -> tuple[list[str], str | None]:
    """Validate ``testbench.search_path`` -- a string, or a non-empty array
    of non-empty strings -- resolve every entry
    absolute-or-relative-to-``request_dir`` (the same convention
    ``_resolve_sources()`` applies to each ``request.sources`` entry),
    collapse resolved duplicates to their first occurrence (order-stable),
    and require ``<module>.py`` to exist in at least one entry.

    Return all directories for the import path (helpers can live in later
    entries) and the first matching module file. A legacy report without a
    module pin only needs shape validation, so skip expansion and lookup.
    """
    if search_path is not None:
        shape_error = FunctionalVerificationError(
            "request.testbench.search_path must be a non-empty string or a "
            "non-empty array of non-empty strings when given"
        )
        entries = [search_path] if isinstance(search_path, str) else search_path
        if (
            not isinstance(entries, list)
            or not entries
            or not all(isinstance(e, str) and e for e in entries)
        ):
            raise shape_error
        if not require_module:
            return list(dict.fromkeys(entries)), None
        search_dirs = [
            os.path.abspath(_fv._rpath(e, request_dir, "request.testbench.search_path"))
            for e in entries
        ]
    else:
        search_dirs = [os.path.abspath(request_dir)]
    # Collapse resolved duplicates to their first occurrence (order-stable).
    search_dirs = list(dict.fromkeys(search_dirs))

    if not require_module:
        return search_dirs, None
    candidates = [os.path.join(d, f"{module}.py") for d in search_dirs]
    for path in candidates:
        if os.path.isfile(path):
            return search_dirs, path
    location = (
        "request.testbench.search_path"
        if search_path is not None
        else "next to the request"
    )
    expected = ", ".join(f"'{path}'" for path in candidates)
    raise FunctionalVerificationError(
        f"testbench module not found: expected {expected} "
        f"(request.testbench.module names a Python module resolved via {location})",
        carried=(module,),
    )


def _reject_env_pythonpath(env: dict[str, str], where: str = "request.env") -> None:
    """Reject ``env.PYTHONPATH``: cocotb's ``Runner._set_env`` propagates the
    calling process's ``sys.path`` as ``PYTHONPATH`` (verified live), so a
    caller-supplied value would silently do nothing -- listing the
    directories in ``testbench.search_path`` is the supported way to put
    them on the bench's import path. ``where`` names the env field."""
    if "PYTHONPATH" in env:
        raise FunctionalVerificationError(
            f"{where} cannot set PYTHONPATH -- cocotb overwrites it from the "
            "calling process's sys.path, so it would silently do nothing; list "
            "the directories in request.testbench.search_path instead"
        )


from . import functional_verification as _fv  # noqa: E402
