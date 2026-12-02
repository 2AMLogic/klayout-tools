"""Pin a pre-extracted LVS layout netlist's ``.include`` closure (issue #8424).

``environment.layout_sha256`` (and its ``sha256:``-prefixed twin
``provenance.input.content_hash``) hash only the top-level ``layout.netlist``
file, but the reader follows that file's ``.include``/``.inc`` directives
(issue #4605). An edit inside an included file can therefore flip the verdict
while every layout hash in the report stays byte-identical, and ``klt lvs
--check`` -- which re-hashed only the top-level file -- reported ``match``.

This is the additive fix. It reuses ``klt sim``'s include-closure record
(issue #2799) and its ``--check`` reader (issue #5821) instead of adding a
second resolver, so the two verbs pin one closure by one rule:

* :func:`closure_environment` -- the report's ``environment`` fragment:
  ``layout_netlist_closure`` (:func:`~klayout_tools.sim_staging.netlist_closure`
  entries; entry 0 is the top-level file) or, when the closure cannot be
  resolved, ``layout_netlist_closure_error``. Exactly one of the two for a
  ``layout.netlist`` report, neither for ``layout.file`` (a GDS/OASIS stream
  has no includes), so a ``layout.file`` report is byte-identical to before.
* :func:`closure_check_result` -- ``klt lvs --check``: re-hash each recorded
  include beside the existing input checks.
* :func:`closure_rerun_excludes` -- ``--rerun`` treats a report predating the
  keys exactly as before.

Recording the closure never changes the compare. It runs after the verdict is
known, and every resolver failure is disclosed in
``layout_netlist_closure_error`` instead of raised. That includes the
resolver's staging quota (:data:`~klayout_tools.sim_staging.MAX_STAGED_INCLUDES`
included files / :data:`~klayout_tools.sim_staging.MAX_STAGED_BYTES` of
included bytes, the limits ``klt sim`` uses when it ships a closure off-host),
which a large pre-extracted layout split across includes can exceed.

The resolver is called with an empty request: an LVS request declares no
``models.pdk_root``, so no include is left to an executing host by
configuration. Like ``klt sim``, an include whose target is a ``$VAR`` path,
or an absolute path under this host's own ``$PDK_ROOT``, is recorded unhashed
(``{"target", "sha256": null, "unhashed_reason"}``).
"""

from __future__ import annotations

import re
from typing import Any

from ._digest import sha256_file
from ._provenance import INPUT_ROLE_NETLIST
from ._report_verify import build_input_check_result, hash_check
from .sim_report_check import entry_path
from .sim_staging import IncludeStagingError, netlist_closure

CLOSURE_KEY = "layout_netlist_closure"
CLOSURE_ERROR_KEY = "layout_netlist_closure_error"

#: The off-host staging remedy ``sim_staging`` appends to its messages
#: (either after `` -- `` or as an "An off-host backend ..." sentence). It
#: names ``klt sim``'s upload, which an LVS report never does, so it is cut.
_SIM_REMEDY = re.compile(r"(?:\s+--\s|\.?\s+An off-host backend\b).*\Z", re.DOTALL)
_SIM_LIMIT_PREFIX = "netlist include closure exceeds "


def closure_failure_reason(exc: Exception) -> str:
    """Why the shared include resolver could not resolve a closure, without
    the off-host upload remedy it appends (shared with the pin-order library
    records of :mod:`~klayout_tools.lvs_netgen_sources`)."""
    reason = _SIM_REMEDY.sub("", str(exc)).rstrip(".")
    if reason.startswith(_SIM_LIMIT_PREFIX):
        reason = (
            "it exceeds the shared include resolver's limit of "
            + reason[len(_SIM_LIMIT_PREFIX) :]
        )
    return reason


def _coverage_message(exc: Exception) -> str:
    """``layout_netlist_closure_error``: why the closure is missing, and what
    that leaves unpinned."""
    reason = closure_failure_reason(exc)
    return (
        f"include closure not recorded: {reason}. The compare read the layout "
        "netlist and its includes as usual, but environment.layout_sha256 covers "
        "only the top-level file, so `klt lvs --check` cannot detect a change "
        "inside an included file of this report"
    )


def closure_environment(
    layout_path: str, input_role: str, *, repo_root: str | None
) -> dict[str, Any]:
    """The ``environment`` fragment for ``layout_path``: ``{}`` unless the
    layout side is the pre-extracted ``layout.netlist`` shape."""
    if input_role != INPUT_ROLE_NETLIST:
        return {}
    try:
        return {CLOSURE_KEY: netlist_closure({}, layout_path, repo_root=repo_root)}
    except (IncludeStagingError, OSError, ValueError) as exc:
        return {CLOSURE_ERROR_KEY: _coverage_message(exc)}


def _unhashed_skip(field: str, entry: dict[str, Any]) -> dict[str, str]:
    return {
        "field": field,
        "reason": f"include {entry.get('target')!r} was recorded "
        f"unhashed ({entry.get('unhashed_reason')}); its content "
        "was never pinned, so it cannot be verified",
    }


def _override_checks(
    closure: list[Any], layout_path: str
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """``--layout`` (issue #8424): re-walk the includes from the *selected*
    file with the producer's own resolver (relative includes resolve from the
    selected file, absolute ones as written), then compare the walked hashed
    includes to the recorded ones by position. A differing include count is
    drift; a closure that cannot be walked leaves every recorded include
    ``unverifiable``."""
    recorded = [(i, e) for i, e in enumerate(closure) if i > 0 and isinstance(e, dict)]
    checks: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    hashed = []
    for index, entry in recorded:
        if entry.get("sha256") is None:
            field = f"environment.{CLOSURE_KEY}[{index}].sha256"
            skipped.append(_unhashed_skip(field, entry))
        else:
            hashed.append((index, entry))
    try:
        walked = [
            e
            for e in netlist_closure({}, layout_path, repo_root=None)[1:]
            if e.get("sha256") is not None
        ]
    except (IncludeStagingError, OSError, ValueError) as exc:
        for index, entry in hashed:
            check = hash_check(
                f"environment.{CLOSURE_KEY}[{index}].sha256", entry["sha256"], None
            )
            check["reason"] = (
                f"the include closure of {layout_path!r} could not be walked: {exc}"
            )
            checks.append(check)
        return checks, skipped
    if len(walked) != len(hashed):
        checks.append(
            hash_check(
                f"environment.{CLOSURE_KEY}.count",
                str(len(hashed)),
                str(len(walked)),
            )
        )
    for (index, entry), now in zip(hashed, walked, strict=False):
        check = hash_check(
            f"environment.{CLOSURE_KEY}[{index}].sha256",
            entry["sha256"],
            now["sha256"],
        )
        check["file"] = now.get("path")
        checks.append(check)
    return checks, skipped


def _closure_checks(
    environment: dict[str, Any], report_path: str, layout_path: str | None = None
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Hash checks for every recorded include (entry 0, the top-level file, is
    already ``environment.layout_sha256``'s check), plus ``skipped`` entries
    for coverage the report could not pin.

    A hashed include whose recorded path does not resolve here (``scope:
    "external"``, issue #8547) is a check with ``actual: None`` -- the reader
    marks it ``unverifiable`` -- never a ``skipped`` entry: its content *was*
    pinned, so ``--check`` must not report the report as covered."""
    checks: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    error = environment.get(CLOSURE_ERROR_KEY)
    if isinstance(error, str):
        skipped.append({"field": f"environment.{CLOSURE_KEY}", "reason": error})
    closure = environment.get(CLOSURE_KEY)
    if not isinstance(closure, list):
        return checks, skipped
    if layout_path is not None:
        return _override_checks(closure, layout_path)
    for index, entry in enumerate(closure[1:], start=1):
        field = f"environment.{CLOSURE_KEY}[{index}].sha256"
        entry = entry if isinstance(entry, dict) else {}
        if entry.get("sha256") is None:
            skipped.append(_unhashed_skip(field, entry))
            continue
        path = entry_path(entry, report_path=report_path, root=None)
        if path is None:
            check = hash_check(field, entry["sha256"], None)
            check["reason"] = (
                f"include recorded with scope {entry.get('scope')!r} "
                "names no path resolvable from this checkout; cannot verify it"
            )
            checks.append(check)
            continue
        check = hash_check(field, entry["sha256"], sha256_file(path))
        check["file"] = entry.get("path")
        checks.append(check)
    return checks, skipped


def closure_check_result(
    committed: dict[str, Any],
    report_path: str,
    checks: list[dict[str, Any]],
    layout_path: str | None = None,
    extra_skipped: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """``klt lvs --check``'s result: ``checks`` plus one check per recorded
    include, each naming its ``file``. An include that moved drifts the
    report; one that is missing, or that was hashed but recorded with no
    path resolvable here (``scope: "external"``, issue #8547), is
    ``unverifiable`` (like any other missing input, with a ``reason``).
    Coverage the report never pinned -- a recorded
    ``layout_netlist_closure_error``, an unhashed ``$VAR`` include -- is
    listed under ``skipped`` (the issue #4315 convention) and leaves
    ``status`` to the checks that did run, which is exactly the top-level-only
    check such a report always had. A report with neither key
    (``layout.file``, or written before issue #8424) yields the same payload
    as before, without a ``skipped`` key.

    ``layout_path`` (``--layout``) replaces the whole closure's anchor, not just
    the top-level file: the includes are re-walked from it
    (:func:`_override_checks`), never read from the recorded paths.
    ``extra_skipped`` appends coverage a caller's own checks never pinned (the
    pin-order libraries' unhashed includes, issue #8306)."""
    environment = committed.get("environment")
    environment = environment if isinstance(environment, dict) else {}
    include_checks, skipped = _closure_checks(environment, report_path, layout_path)
    skipped = [*skipped, *(extra_skipped or [])]
    result = build_input_check_result(
        report_path=report_path, checks=[*checks, *include_checks]
    )
    if skipped:
        result["skipped"] = skipped
    return result


def closure_rerun_excludes(committed: dict[str, Any]) -> set[tuple[str, ...]]:
    """``--rerun`` drift paths to ignore: a report written before issue #8424
    carries neither key, and the fresh report's added closure is not drift."""
    environment = committed.get("environment")
    environment = environment if isinstance(environment, dict) else {}
    if CLOSURE_KEY in environment or CLOSURE_ERROR_KEY in environment:
        return set()
    return {("environment", CLOSURE_KEY), ("environment", CLOSURE_ERROR_KEY)}
