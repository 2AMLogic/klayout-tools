"""The cheap-mode ``netlist_sha256`` entry of ``klt synthesize --check``.

Issues #4313 and #10946. :func:`netlist_sha256_check` builds the one
:func:`klayout_tools._report_verify.hash_check` entry that re-hashes the
committed gate-level netlist;
:func:`klayout_tools.synthesize.check_synthesize_report` assembles it with
the request-side entries and settles the verdict. Split out of
:mod:`klayout_tools.synthesize`, which sits at its per-file line-size
ratchet -- the same shape as that module's other ``synthesize_*`` splits.
Nothing here resolves the request or the PDK.
"""

from __future__ import annotations

import os
from typing import Any

from ._provenance import sha256_file
from ._report_verify import get_path, hash_check, resolve_committed_path


def unavailable_reason(committed: dict[str, Any], path: str | None) -> str:
    """Why a recorded ``netlist_sha256`` could not be re-hashed (issue #10946):
    the file that was looked for and is not on disk, or that the report's
    ``netlist_path`` names no location this checkout can resolve. A plain run
    writes the netlist and ``--netlist FILE`` names one; ``--rerun`` does
    neither, since it synthesizes into a scratch directory.
    """
    if path:
        return (
            f"netlist not on disk: {path}; a plain klt synthesize run writes "
            "it, or pass --netlist FILE"
        )
    relative = get_path(committed, ("netlist_path", "path"))
    scope = get_path(committed, ("netlist_path", "scope"))
    if relative:
        where = f"'{relative}' is repo-relative, but the report is outside any checkout"
    elif scope:
        where = f"scope: {scope}"
    else:
        where = "no path recorded"
    return (
        f"report's netlist_path cannot be resolved from here ({where}); "
        "pass --netlist FILE"
    )


def netlist_sha256_check(
    committed: dict[str, Any], report_path: str, netlist_override: str | None
) -> dict[str, Any]:
    """Cheap-mode ``netlist_sha256`` entry (issue #4313): does the committed
    gate-level netlist re-hash to the ``netlist_sha256`` the report recorded?

    The file is ``netlist_override`` when given (it always wins), otherwise
    the report's own ``netlist_path`` resolved from this checkout
    (``scope: "repo"`` only). A netlist that cannot be located here, or a file
    that does not exist, yields ``actual: null`` -- ``match: false``, never a
    silent skip -- plus a ``reason`` naming what was looked for and how to
    supply it (issue #10946);
    :func:`klayout_tools._report_verify.build_input_check_result` then reports
    that entry as ``unverifiable`` rather than leaving it to read as drift.
    The hash is :func:`sha256_file` of the file as it sits on disk; the report
    hashed it after signed-qualifier stripping, which is what was written, so
    no re-stripping is applied.
    """
    recorded = get_path(committed, ("netlist_sha256",))
    path = resolve_committed_path(
        get_path(committed, ("netlist_path",)),
        report_path=report_path,
        override=netlist_override,
    )
    actual = sha256_file(path) if path and os.path.isfile(path) else None
    check = hash_check("netlist_sha256", recorded, actual)
    if recorded is not None and actual is None:
        check["reason"] = unavailable_reason(committed, path)
    return check
