"""Replay of a committed DRC report's own recorded run choices, for
``klt drc --check --rerun``.

The ``--top`` cell (issue #7000), selectors for a ``--rules`` subset (issue
#2768), abutment ``tile`` context (issue #4226), ``--max-violations`` cap
(issue #8226), negative control (issue #8217), and PDK variant the
report resolved into ``provenance.pdk`` are all choices the *committed
report itself* carries, replayed by
:func:`klayout_tools.drc.rerun_drc_report` so the fresh run reproduces the
original invocation instead of re-deriving a different one. Split out of
:mod:`klayout_tools.drc` (joining :mod:`.drc_report_check`) so that module
stays under its per-file size ceiling; imported function-level there, the
same deferred-import relation ``drc`` already has with
:mod:`.drc_klayout_engine`.
"""

from __future__ import annotations

from typing import Any

from ._report_verify import get_path
from .drc import DrcError, parse_rule_selectors
from .drc_report_check import recorded_negative_control_kwargs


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


def _recorded_max_violations(committed: dict[str, Any]) -> int | None:
    """Recover the ``--max-violations`` cap a truncated report was run with.

    Both engines record the cap only when it bit (issues #4464/#8215):
    ``violations_truncated: true`` plus ``violations_serialized == N``, so
    the serialized count *is* the requested cap, ``0`` included (issue
    #8226). A report without either field -- uncapped, or capped at or above
    its own count, which is byte-identical to uncapped -- replays uncapped.
    A half-present or mistyped pair raises :class:`DrcError` rather than
    silently replaying uncapped.
    """
    if (
        "violations_truncated" not in committed
        and "violations_serialized" not in committed
    ):
        return None
    truncated = committed.get("violations_truncated")
    if truncated is not True:
        raise DrcError(
            "committed report's 'violations_truncated' must be true whenever "
            "it or 'violations_serialized' is present, to replay the recorded "
            f"--max-violations cap, got {truncated!r}"
        )
    cap = committed.get("violations_serialized")
    if type(cap) is not int or cap < 0:
        raise DrcError(
            "committed report's 'violations_serialized' must be a non-negative "
            f"integer to replay the recorded --max-violations cap, got {cap!r}"
        )
    return cap


def shared_rerun_kwargs(committed: dict[str, Any]) -> dict[str, Any]:
    """The recorded replay options common to both engines' rerun branches:
    the ``--top`` scope (issue #7000), the ``--max-violations`` cap (issue
    #8226) and the negative control (issue #8217), unpacked once into
    ``run_drc`` and ``run_drc_klayout_engine`` alike."""
    return {
        "top": _recorded_top(committed),
        "max_violations": _recorded_max_violations(committed),
        **recorded_negative_control_kwargs(committed),
    }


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
