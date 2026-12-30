"""Replay of a committed DRC report's own recorded run choices, for
``klt drc --check --rerun``.

The ``--top`` cell (issue #7000), selectors for a ``--rules`` subset (issue
#2768), abutment ``tile`` context (issue #4226), ``--max-violations`` cap
(issue #8226) or ``--max-violations-per-rule`` cap (issue #12294), negative
control (issue #8217), waivers file (issue #3483) and PDK variant the report
resolved into ``provenance.pdk`` are all choices the *committed report itself*
carries, replayed by
:func:`klayout_tools.drc.rerun_drc_report` so the fresh run reproduces the
original invocation instead of re-deriving a different one. It also resolves
the recorded input ``file`` on this host before either engine runs
(:func:`rerun_input_path`, issue #11361). Split out of
:mod:`klayout_tools.drc` (joining :mod:`.drc_report_check`) so that module
stays under its per-file size ceiling; imported function-level there, the
same deferred-import relation ``drc`` already has with
:mod:`.drc_klayout_engine`.
"""

from __future__ import annotations

from typing import Any

from ._report_verify import get_path, resolve_committed_path
from ._report_verify_hints import unplaced_repo_path_rerun_message
from .drc import DrcError, parse_rule_selectors
from .drc_portable import PORTABLE_PATHS_KEY, portable_report
from .drc_report_check import drc_rerun_result, recorded_negative_control_kwargs


def recorded_native_deck_vars(committed: dict[str, Any]) -> dict[str, str] | None:
    """Restore the native script globals, leaving the launcher's paths to it."""
    options = get_path(committed, ("provenance", "deck", "options"))
    if options is None:
        return None
    if not isinstance(options, dict):
        raise DrcError("provenance.deck.options must be a mapping of names to strings")
    for name, value in options.items():
        if name in {"input", "report"}:
            raise DrcError(f"provenance.deck.options cannot override the {name} path")
        if not name or name != name.strip() or "=" in name:
            raise DrcError("provenance.deck.options contains an invalid variable name")
        if not isinstance(value, str) or "\x00" in name or "\x00" in value:
            raise DrcError("provenance.deck.options must contain string arguments")
    return options


def recorded_deck_defines(committed: dict[str, Any]) -> dict[str, str] | None:
    """The ``--deck-define`` overrides a committed native report ran with
    (issue #11721), read back off ``provenance.deck.defines.changes`` as the
    ``{name: to}`` mapping the rerun re-derives the deck from, or ``None``
    for a report that ran the installed deck as it is.

    A present but malformed block raises :class:`DrcError` rather than
    replaying the run *without* its overrides, which would surface as drift
    on rules the committed run never reached.
    """
    block = get_path(committed, ("provenance", "deck", "defines"))
    if block is None:
        return None
    changes = block.get("changes") if isinstance(block, dict) else None
    if (
        not isinstance(changes, list)
        or not changes
        or not all(
            isinstance(change, dict)
            and isinstance(change.get("name"), str)
            and change.get("to") in ("true", "false")
            for change in changes
        )
    ):
        raise DrcError(
            "committed report's provenance.deck.defines.changes must be a "
            "non-empty list of {name, from, to} records to replay the "
            "recorded --deck-define overrides"
        )
    return {change["name"]: change["to"] for change in changes}


def recorded_native_options(committed: dict[str, Any]) -> dict[str, Any]:
    """The native deck options a rerun replays as recorded: the ``-rd`` globals
    and the ``--deck-define`` overrides a committed report ran with, plus the
    control's top-cell variable when the control ran with its own value of it
    (issue #11765): ``negative_control.deck_vars`` holds that one variable.
    """
    options: dict[str, Any] = {
        "deck_vars": recorded_native_deck_vars(committed),
        "deck_defines": recorded_deck_defines(committed),
    }
    changed = get_path(committed, ("negative_control", "deck_vars"))
    if changed is None:
        return options
    if not isinstance(changed, dict) or len(changed) != 1:
        raise DrcError(
            "committed report's 'negative_control.deck_vars' must hold exactly "
            "the one top-cell variable to replay the recorded control"
        )
    return {**options, "negative_control_top_var": next(iter(changed))}


def _recorded_rule_selectors(committed: dict[str, Any]) -> list[str] | None:
    """The ``--rules`` selectors a committed curated report was run with
    (issue #2768), or ``None`` for a full-deck report (no ``rule_selection``
    key -- including every report predating the flag).

    Raises :class:`DrcError` for a present but malformed block rather than
    silently replaying it as a full run, which would turn a recorded subset
    into a full-deck claim.
    """
    selection = committed.get("rule_selection")
    if selection is None:
        return None
    selectors = selection.get("selectors") if isinstance(selection, dict) else None
    if (
        not isinstance(selectors, list)
        or not selectors
        or not all(isinstance(token, str) and token.strip() for token in selectors)
    ):
        raise DrcError(
            "committed report's 'rule_selection.selectors' must be a non-empty "
            "list of rule selector strings to replay the selection"
        )
    return parse_rule_selectors(selectors)


def _recorded_tile(committed: dict[str, Any]) -> tuple[int, int] | None:
    """The ``(columns, rows)`` a committed report's ``tile`` echo records
    (issue #4226), or ``None`` for a report that carries none."""
    recorded = committed.get("tile")
    if not isinstance(recorded, dict):
        return None
    cols, rows = recorded.get("columns"), recorded.get("rows")
    if isinstance(cols, int) and isinstance(rows, int):
        return cols, rows
    return None


def _recorded_top(committed: dict[str, Any]) -> str | None:
    """Read the requested cell scope. Only an omitted field uses the engine default."""
    if "top" not in committed:
        return None
    top = committed["top"]
    if not isinstance(top, str) or not top.strip():
        raise DrcError(
            "committed report's 'top' must be a non-empty cell name string "
            "to replay the recorded scope"
        )
    return top


def _recorded_violation_caps(committed: dict[str, Any]) -> dict[str, int | None]:
    """Recover the ``--max-violations`` or ``--max-violations-per-rule`` cap a
    truncated report was run with, as the engines' two keyword arguments.

    Both engines record a cap only when it bit (issues #4464/#8215/#12294):
    ``violations_truncated: true`` plus ``violations_serialized``. A report
    that also carries ``max_violations_per_rule: N`` was capped per rule at
    ``N`` (its serialized count is not ``N``); otherwise the serialized count
    *is* the requested ``--max-violations`` cap, ``0`` included (issue
    #8226). A report without any of these fields -- uncapped, or with a cap
    that omitted nothing, which is byte-identical to uncapped -- replays
    uncapped. A half-present or mistyped set raises :class:`DrcError` rather
    than silently replaying uncapped.
    """
    caps: dict[str, int | None] = {
        "max_violations": None,
        "max_violations_per_rule": None,
    }
    fields = ("violations_truncated", "violations_serialized")
    per_rule = "max_violations_per_rule"
    if not any(key in committed for key in (*fields, per_rule)):
        return caps
    truncated = committed.get("violations_truncated")
    if truncated is not True:
        raise DrcError(
            "committed report's 'violations_truncated' must be true whenever "
            "it, 'violations_serialized' or 'max_violations_per_rule' is "
            "present, to replay the recorded violation cap, got "
            f"{truncated!r}"
        )
    serialized = _recorded_count(committed, "violations_serialized")
    if per_rule in committed:
        caps[per_rule] = _recorded_count(committed, per_rule)
    else:
        caps["max_violations"] = serialized
    return caps


def _recorded_count(committed: dict[str, Any], key: str) -> int:
    value = committed.get(key)
    if type(value) is not int or value < 0:
        raise DrcError(
            f"committed report's '{key}' must be a non-negative integer to "
            f"replay the recorded violation cap, got {value!r}"
        )
    return value


def shared_rerun_kwargs(
    committed: dict[str, Any], report_path: str | None = None
) -> dict[str, Any]:
    """The recorded replay options common to both engines' rerun branches:
    the ``--top`` scope (issue #7000), the ``--max-violations`` /
    ``--max-violations-per-rule`` cap (issues #8226, #12294) and the negative
    control (issue #8217), unpacked once into ``run_drc`` and
    ``run_drc_klayout_engine`` alike.

    ``report_path`` (the committed report's own location) is where a
    ``portable_paths`` report's ``negative_control.file`` envelope resolves
    (issue #8986)."""
    return {
        "top": _recorded_top(committed),
        **_recorded_violation_caps(committed),
        **recorded_negative_control_kwargs(committed, report_path),
    }


def rerun_input_path(
    committed: dict[str, Any], report_path: str, override: str | None = None
) -> str:
    """The committed report's own recorded ``file``, resolved on this host
    for the fresh run (issue #11361), or :class:`DrcError`.

    The error names what is actually missing. An echo that records no path
    -- no ``file`` field, or ``scope: "external"``/``"absent"`` -- is the
    report's "no ``file`` field to rerun". A ``scope: "repo"`` echo *with* a
    path that resolved to nothing is another failure: the path joins to the
    root discovered from the report's own directory, so it is the checkout
    that is missing, and the error names the recorded path and says so
    (:func:`~klayout_tools._report_verify_hints.unplaced_repo_path_rerun_message`).
    ``override`` (the positional ``<file>``) is returned verbatim, as ever.
    """
    path = resolve_committed_path(
        committed.get("file"), report_path=report_path, override=override
    )
    if path:
        return path
    raise DrcError(
        unplaced_repo_path_rerun_message(committed.get("file"), report_path)
        or f"committed report has no 'file' field to rerun: {report_path}"
    )


def recorded_waivers_file(
    committed: dict[str, Any], report_path: str | None = None
) -> str | None:
    """The waivers file a committed curated report applied, placed on this
    host (issue #3483), or ``None`` when it applied none.

    ``provenance.waivers.file`` is read in both shapes a report carries
    (issue #8986): a path string, as every default report writes it; or the
    ``{path, scope}`` envelope of a ``portable_paths`` report, which
    ``report_path`` (the committed report's own location) resolves against
    that report's repository exactly as ``file`` is. An envelope naming no
    path raises :class:`klayout_tools.drc.DrcError` rather than replaying the
    run *without* its waivers, which would surface as drift on violations
    that never moved.
    """
    recorded = get_path(committed, ("provenance", "waivers", "file"))
    if recorded is None:
        return None
    path = resolve_committed_path(recorded, report_path=report_path)
    if not path:
        raise DrcError(
            "recorded provenance.waivers.file names no path on this host: the "
            f"report records {recorded}, and a waivers file outside every "
            "repository is not locatable from a committed report"
        )
    return path


def rerun_result(
    report_path: str,
    committed: dict[str, Any],
    fresh: dict[str, Any],
    input_path: str,
    pdk_root: str | None = None,
) -> dict[str, Any]:
    """``klt drc --check --rerun``'s payload (:func:`drc_rerun_result`), with
    the fresh report first brought into the committed report's own path
    convention (issue #8986).

    A committed report written with ``portable_paths`` carries
    ``portable_paths: true`` and portable forms where a default one has host
    paths: ``deck`` as a packaged-deck reference, a repo-relative path or a
    basename, and a ``{path, scope}`` ``negative_control.file`` or
    ``provenance.waivers.file``. Diffing the raw fresh report against it would
    report every one of those as drift for differing in *form*, so the fresh
    report gets the same rewrite
    (:func:`klayout_tools.drc_portable.portable_report`, anchored on the
    resolved input and the ``--pdk-root`` this invocation passes). A
    default-mode committed report is compared raw, as before. ``input_path``
    is the resolved layout a rerun already derives from the committed report.
    """
    if committed.get(PORTABLE_PATHS_KEY) is True:
        fresh = portable_report(fresh, input_path=input_path, pdk_root=pdk_root)
    return drc_rerun_result(report_path=report_path, committed=committed, fresh=fresh)


def _rerun_pdk_selection(
    committed: dict[str, Any],
    pdk_variant: str | None,
    pdk_root: str | None,
) -> tuple[str | None, str | None]:
    """The PDK selection a ``--rerun`` resolves ``provenance.pdk`` with
    (issue #6986): the explicit ``--pdk``/``--pdk-root`` flags first, then
    the variant name the committed report itself recorded -- or
    ``(None, None)`` when the report records no PDK and no flag was given,
    so a null-PDK report re-runs with ``provenance.pdk: null`` exactly as it
    was produced (even on a host with ``$PDK`` set).

    ``$PDK`` is deliberately *not* a tier. A fresh run resolves a PDK only
    when ``--pdk``/``--pdk-root`` is given (``$PDK`` alone leaves
    ``provenance.pdk`` ``null``), so honouring it here would reproduce
    neither the committed run nor a fresh one: a same-family ``$PDK`` would
    drift ``provenance.pdk.name`` and a cross-family one would fail the
    resolver's family check, both on a perfectly reproducible report.

    Materialising the recorded variant here is what lets a report that
    records a PDK re-resolve it at all: the engine runners skip PDK
    resolution entirely when both selection args are ``None``. The root is
    left to the resolver's own ``--pdk-root``/``$PDK_ROOT``/search-order
    handling in every case.

    ``provenance`` comes from a user-supplied report file, so it is read
    through :func:`get_path` -- a non-dict value reads as "records no PDK"
    rather than raising.
    """
    recorded = get_path(committed, ("provenance", "pdk"))
    recorded_name = recorded.get("name") if isinstance(recorded, dict) else None
    if pdk_variant is None and pdk_root is None and recorded_name is None:
        return None, None
    if pdk_variant is not None:
        return pdk_variant, pdk_root
    return recorded_name, pdk_root
