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
from typing import Any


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
        shape_error = _fv.FunctionalVerificationError(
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
    raise _fv.FunctionalVerificationError(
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
        raise _fv.FunctionalVerificationError(
            f"{where} cannot set PYTHONPATH -- cocotb overwrites it from the "
            "calling process's sys.path, so it would silently do nothing; list "
            "the directories in request.testbench.search_path instead"
        )


from . import functional_verification as _fv  # noqa: E402
