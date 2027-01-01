"""Where ``--check --rerun`` re-runs a committed report's primary inputs from.

Issue #12427. ``klt erc``, ``klt extract`` and ``klt lvs`` resolve those
inputs the same way and fail the same two ways, so the resolution and its
errors live here once. Kept out of :mod:`klayout_tools._report_verify_hints`
and the three verb modules because those files are under the per-file size
ratchet. (``klt drc`` has its own copy of the single-input case,
:func:`klayout_tools.drc_rerun_replay.rerun_input_path`, issue #11361.)
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ._report_verify import resolve_committed_path
from ._report_verify_hints import unplaced_repo_path_rerun_diagnostic


def rerun_input_paths(
    committed: Mapping[str, Any],
    report_path: str,
    error: type[Exception],
    overrides: Mapping[str, str | None],
) -> list[str]:
    """The path ``--check --rerun`` re-runs each primary input from (issue
    #12427): ``klt erc``/``klt extract``'s ``file``, ``klt lvs``'s ``layout``
    and ``reference``. ``overrides`` maps each report field to the explicit
    path that wins over it, or ``None``, so each is tested after its own.

    Raises ``error`` for the first field left unresolved:
    :func:`unplaced_repo_path_rerun_diagnostic` (naming the field when there are
    several) for a recorded path no checkout places, else the verb's "no
    ... field to rerun", as for any echo that names no path.
    """
    several = len(overrides) > 1
    paths = []
    for field, override in overrides.items():
        echoed = committed.get(field)
        path = resolve_committed_path(
            echoed, report_path=report_path, override=override
        )
        if path:
            paths.append(path)
            continue
        diagnostic = unplaced_repo_path_rerun_diagnostic(
            echoed, report_path, field if several else None
        )
        if diagnostic is None:
            fields = "/".join(repr(name) for name in overrides)
            raise error(
                f"committed report has no {fields} field to rerun: {report_path}"
            )
        message, carried = diagnostic
        exc = error(message)
        if hasattr(exc, "carried"):
            exc.carried = carried
        raise exc
    return paths
