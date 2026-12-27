"""Pin an LVS netlist's ``.include`` closure on both sides of the compare
(issues #8424, #9551).

``environment.layout_sha256`` / ``environment.reference_sha256`` (and the
layout hash's ``sha256:``-prefixed twin ``provenance.input.content_hash``)
hash only the top-level ``layout.netlist`` / ``reference.netlist`` file, but
the reader follows that file's ``.include``/``.inc`` directives (issue #4605).
An edit inside an included file can therefore flip the verdict while every
top-level hash in the report stays byte-identical, and ``klt lvs --check``
-- which re-hashed only the top-level file -- reported ``match``.

This is the additive fix, one implementation for both sides. It reuses ``klt
sim``'s include-closure record (issue #2799) and its ``--check`` reader
(issue #5821) instead of adding a second resolver, so the two verbs pin one
closure by one rule:

* :func:`closure_environment` -- the report's ``environment`` fragment for
  the layout side: ``layout_netlist_closure`` (:func:`~klayout_tools
  .sim_staging.netlist_closure` entries; entry 0 is the top-level file) or,
  when the closure cannot be resolved, ``layout_netlist_closure_error``.
  Exactly one of the two for a ``layout.netlist`` report, neither for
  ``layout.file`` (a GDS/OASIS stream has no includes), so a ``layout.file``
  report is byte-identical to before.
* :func:`reference_closure` -- the same fragment for the reference side
  (issue #9551): ``reference_netlist_closure`` or
  ``reference_netlist_closure_error``, walked from the file on disk that
  ``reference_sha256`` hashes -- never a scratch copy a ``subckt-call``
  conversion reads back. Exactly one of the two for every SPICE
  ``reference.form``; neither for ``gate-level-verilog``, whose Verilog is
  converted rather than read through ``.include``, so those reports keep
  exactly their previous ``environment``.
* :func:`closure_check_result` -- ``klt lvs --check``: re-hash each recorded
  include of both sides beside the existing input checks.
* :func:`closure_rerun_excludes` -- ``--rerun`` treats a report predating
  a side's keys exactly as before; :func:`netlist_closures_rerun_excludes`
  is that for both sides, which is what ``--rerun`` passes.

Recording the closure never changes the compare. It runs after the verdict is
known, and every resolver failure is disclosed in the side's
``..._netlist_closure_error`` instead of raised. That includes the
resolver's staging quota (:data:`~klayout_tools.sim_staging
.MAX_STAGED_INCLUDES` included files / :data:`~klayout_tools
.sim_staging.MAX_STAGED_BYTES` of included bytes, the limits ``klt sim`` uses
when it ships a closure off-host), which a large netlist split across
includes can exceed.

The resolver is called with an empty request: an LVS request declares no
``models.pdk_root``, so no include is left to an executing host by
configuration. Like ``klt sim``, an include whose target is a ``$VAR`` path,
or an absolute path under this host's own ``$PDK_ROOT``, is recorded unhashed
(``{"target", "sha256": null, "unhashed_reason"}``).
"""

from __future__ import annotations

import re
from typing import Any, NamedTuple

from ._digest import sha256_file
from ._provenance import INPUT_ROLE_NETLIST
from ._report_verify import build_input_check_result, hash_check
from .lvs_composite_report import verilog_checks
from .sim_report_check import entry_path
from .sim_staging import IncludeStagingError, netlist_closure

#: The one ``reference.form`` that is not a SPICE netlist read through
#: ``.include`` (``lvs._REFERENCE_FORMS``'s third value; repeated here
#: because ``lvs`` imports this module).
GATE_LEVEL_VERILOG = "gate-level-verilog"


class ClosureSide(NamedTuple):
    """One side of the compare whose top-level netlist file pins an
    ``.include`` closure: its name, and the ``environment`` hash the closure
    extends."""

    name: str
    hash_key: str

    @property
    def key(self) -> str:
        """The ``environment`` key holding the resolved closure."""
        return f"{self.name}_netlist_closure"

    @property
    def error_key(self) -> str:
        """The ``environment`` key holding why the closure was not recorded."""
        return f"{self.name}_netlist_closure_error"


LAYOUT_CLOSURE = ClosureSide("layout", "layout_sha256")
REFERENCE_CLOSURE = ClosureSide("reference", "reference_sha256")

#: The off-host staging remedy ``sim_staging`` appends to its messages
#: (either after `` -- `` or as an "An off-host backend ..." sentence). It
#: names ``klt sim``'s upload, which an LVS report never does, so it is cut.
_SIM_REMEDY = re.compile(r"(?:\s+--\s|\.?\s+An off-host backend\b).*\Z", re.DOTALL)
_SIM_LIMIT_PREFIX = "netlist include closure exceeds "


def _coverage_message(exc: Exception, side: ClosureSide) -> str:
    """``<side>_netlist_closure_error``: why the closure is missing, and what
    that leaves unpinned."""
    reason = _SIM_REMEDY.sub("", str(exc)).rstrip(".")
    if reason.startswith(_SIM_LIMIT_PREFIX):
        reason = (
            "it exceeds the shared include resolver's limit of "
            + reason[len(_SIM_LIMIT_PREFIX) :]
        )
    return (
        f"include closure not recorded: {reason}. The compare read the {side.name} "
        f"netlist and its includes as usual, but environment.{side.hash_key} covers "
        "only the top-level file, so `klt lvs --check` cannot detect a change "
        "inside an included file of this report"
    )


def _recorded_closure(
    netlist_path: str, side: ClosureSide, repo_root: str | None
) -> dict[str, Any]:
    """The side's ``environment`` fragment: the resolved closure, or why it
    could not be recorded (never raised -- the verdict is already known)."""
    try:
        return {side.key: netlist_closure({}, netlist_path, repo_root=repo_root)}
    except (IncludeStagingError, OSError, ValueError) as exc:
        return {side.error_key: _coverage_message(exc, side)}


def closure_environment(
    layout_path: str, input_role: str, *, repo_root: str | None
) -> dict[str, Any]:
    """The ``environment`` fragment for ``layout_path``: ``{}`` unless the
    layout side is the pre-extracted ``layout.netlist`` shape."""
    if input_role != INPUT_ROLE_NETLIST:
        return {}
    return _recorded_closure(layout_path, LAYOUT_CLOSURE, repo_root)


def reference_closure(
    reference_path: str, reference_form: str, repo_root: str | None
) -> dict[str, Any]:
    """The ``environment`` fragment for the reference side (issue #9551):
    ``reference_netlist_closure`` or ``reference_netlist_closure_error`` for
    a SPICE reference, ``{}`` for ``gate-level-verilog``."""
    if reference_form == GATE_LEVEL_VERILOG:
        return {}
    return _recorded_closure(reference_path, REFERENCE_CLOSURE, repo_root)


def _unhashed_skip(field: str, entry: dict[str, Any]) -> dict[str, str]:
    return {
        "field": field,
        "reason": f"include {entry.get('target')!r} was recorded "
        f"unhashed ({entry.get('unhashed_reason')}); its content "
        "was never pinned, so it cannot be verified",
    }


def _override_checks(
    closure: list[Any], netlist_path: str, side: ClosureSide
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """``--layout`` (issue #8424) / ``--reference`` (issue #9551): re-walk
    the includes from the *selected* file with the producer's own resolver
    (relative includes resolve from the selected file, absolute ones as
    written), then compare the walked hashed includes to the recorded ones by
    position. A differing include count is drift; a closure that cannot be
    walked leaves every recorded include ``unverifiable``."""
    recorded = [(i, e) for i, e in enumerate(closure) if i > 0 and isinstance(e, dict)]
    checks: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    hashed = []
    for index, entry in recorded:
        if entry.get("sha256") is None:
            field = f"environment.{side.key}[{index}].sha256"
            skipped.append(_unhashed_skip(field, entry))
        else:
            hashed.append((index, entry))
    try:
        walked = [
            e
            for e in netlist_closure({}, netlist_path, repo_root=None)[1:]
            if e.get("sha256") is not None
        ]
    except (IncludeStagingError, OSError, ValueError) as exc:
        for index, entry in hashed:
            check = hash_check(
                f"environment.{side.key}[{index}].sha256", entry["sha256"], None
            )
            check["reason"] = (
                f"the include closure of {netlist_path!r} could not be walked: {exc}"
            )
            checks.append(check)
        return checks, skipped
    if len(walked) != len(hashed):
        checks.append(
            hash_check(
                f"environment.{side.key}.count",
                str(len(hashed)),
                str(len(walked)),
            )
        )
    for (index, entry), now in zip(hashed, walked, strict=False):
        check = hash_check(
            f"environment.{side.key}[{index}].sha256",
            entry["sha256"],
            now["sha256"],
        )
        check["file"] = now.get("path")
        checks.append(check)
    return checks, skipped


def _closure_checks(
    environment: dict[str, Any],
    report_path: str,
    side: ClosureSide,
    override_path: str | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Hash checks for every include the ``side``'s report recorded (entry 0,
    the top-level file, is already its ``<side>_sha256`` check), plus
    ``skipped`` entries for coverage the report could not pin.

    A hashed include whose recorded path does not resolve here (``scope:
    "external"``, issue #8547) is a check with ``actual: None`` -- the reader
    marks it ``unverifiable`` -- never a ``skipped`` entry: its content *was*
    pinned, so ``--check`` must not report the report as covered."""
    checks: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    error = environment.get(side.error_key)
    if isinstance(error, str):
        skipped.append({"field": f"environment.{side.key}", "reason": error})
    closure = environment.get(side.key)
    if not isinstance(closure, list):
        return checks, skipped
    if override_path is not None:
        return _override_checks(closure, override_path, side)
    for index, entry in enumerate(closure[1:], start=1):
        field = f"environment.{side.key}[{index}].sha256"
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
    overrides: tuple[str | None, str | None] | None = None,
    extra_skipped: list[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """``klt lvs --check``'s result: ``checks`` plus one check per recorded
    include of either side -- the layout's, then the reference's (issue
    #9551) -- each naming its ``file``. An include that moved drifts the
    report; one that is missing, or that was hashed but recorded with no
    path resolvable here (``scope: "external"``, issue #8547), is
    ``unverifiable`` (like any other missing input, with a ``reason``).
    Coverage the report never pinned -- a recorded ``..._netlist_closure_error``,
    an unhashed ``$VAR`` include -- is listed under ``skipped`` (the issue
    #4315 convention) and leaves ``status`` to the checks that did run, which
    is exactly the top-level-only check such a report always had. A side
    with neither key (``layout.file``, a ``gate-level-verilog`` reference, or
    a report written before the side's keys existed) yields the same payload
    as before.

    ``overrides`` is the ``(--layout <path>, --reference <path>)`` pair
    (issues #2699, #5845; either may be ``None``). A given path replaces its
    side's whole closure anchor, not just the top-level file: the includes
    are re-walked from it (:func:`_override_checks`), never read from the
    recorded paths.
    ``extra_skipped`` appends coverage a caller's own checks never pinned (the
    pin-order libraries' unhashed includes, issue #8306)."""
    layout_path, reference_path = overrides or (None, None)
    environment = committed.get("environment")
    environment = environment if isinstance(environment, dict) else {}
    layout_checks, layout_skipped = _closure_checks(
        environment, report_path, LAYOUT_CLOSURE, layout_path
    )
    reference_checks, reference_skipped = _closure_checks(
        environment, report_path, REFERENCE_CLOSURE, reference_path
    )
    # Issue #11156: a composite reference pins its Verilog files too.
    reference_checks += verilog_checks(environment, report_path)
    skipped = [*layout_skipped, *reference_skipped, *(extra_skipped or [])]
    result = build_input_check_result(
        report_path=report_path,
        checks=[*checks, *layout_checks, *reference_checks],
    )
    if skipped:
        result["skipped"] = skipped
    return result


def has_netlist_closure(
    committed: dict[str, Any], side: ClosureSide = LAYOUT_CLOSURE
) -> bool:
    """Both the closure and its recording-error field identify ``side``'s
    input as a netlist."""
    environment = committed.get("environment")
    return isinstance(environment, dict) and (
        side.key in environment or side.error_key in environment
    )


def closure_rerun_excludes(
    committed: dict[str, Any], side: ClosureSide = LAYOUT_CLOSURE
) -> set[tuple[str, ...]]:
    """``--rerun`` drift paths to ignore for ``side``: a report written
    before its keys (issue #8424 for the layout, #9551 for the reference)
    carries neither of them, and the fresh report's added closure is not
    drift."""
    if has_netlist_closure(committed, side):
        return set()
    return {("environment", side.key), ("environment", side.error_key)}


def netlist_closures_rerun_excludes(committed: dict[str, Any]) -> set[tuple[str, ...]]:
    """:func:`closure_rerun_excludes` for both sides -- what ``klt lvs
    --rerun`` excludes, so a report written before either issue is not
    drift."""
    return closure_rerun_excludes(committed) | closure_rerun_excludes(
        committed, REFERENCE_CLOSURE
    )
