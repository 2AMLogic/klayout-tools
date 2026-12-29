"""The ``--negative-control`` run both ``klt drc`` engines share (issues
#3076, #4320, #8218, #11765).

A known-bad fixture the same deck must flag is proof the deck actually
executed, so a vacuously clean verdict cannot pass for a real one. Both
engines used to replay the recorded ``--top`` verbatim on that fixture, but
``top`` describes the layout *under test*: a generic fixture drawn under
its own top cell name therefore failed the whole run with ``top cell not
found in stream: <TOP>`` -- an error naming the real input's cell, with
nothing to say the control was what failed. :func:`resolve_control_top`
falls back to the fixture's sole top cell and :func:`naming_control_errors`
names the fixture in every other error its run raises. A native deck can also
read the top cell's name from a ``-rd`` global of its own; the caller names it
(``--negative-control-top-var``) and only that variable is re-pointed at the
fixture's cell (:func:`repointed_top_var`). Grading the findings
(:func:`_grade_negative_control`) lives here too. Split out of ``drc.py``
and ``drc_klayout_engine.py`` because both sit just under their per-file
size ceiling (``scripts/check_file_size_baseline.py``).
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from . import drc_checkpoint
from ._layout import load_layout
from .drc import CODE_NEGATIVE_CONTROL_FAILED, DrcError, run_drc


def resolve_control_top(control_path: str, top: str | None) -> str | None:
    """The ``top`` the negative control at ``control_path`` is checked on.

    ``top`` is the recorded ``--top`` of the layout *under test*. It is
    returned unchanged when unset, or when the control layout has that cell
    (the two runs then share a scope, as before). When the control does not
    have it and has exactly one top cell of its own, that cell is returned
    instead: a generic known-bad fixture should not have to be redrawn with
    every block's top cell name to be reused. A control with several top
    cells, or none, cannot pick one for the caller, so ``top`` is returned
    unchanged and the control run raises its usual ``top cell not found in
    stream`` error -- which :func:`naming_control_errors` then attributes to
    the control.

    The control is read here and again by its own run; a known-bad fixture
    is small by nature, so the second read is the price of leaving each
    engine's run signature unchanged. An unreadable control raises
    :class:`~klayout_tools.drc.DrcError` here, before anything runs.
    """
    if top is None:
        return None
    control = load_layout(control_path, DrcError)
    if control.cell(top) is not None:
        return top
    control_tops = control.top_cells()
    return control_tops[0].name if len(control_tops) == 1 else top


@contextmanager
def naming_control_errors(control_path: str) -> Iterator[None]:
    """Attribute every :class:`~klayout_tools.drc.DrcError` raised inside the
    block to the negative control at ``control_path``.

    The message is prefixed ``negative control '<path>': `` and the error is
    re-raised otherwise unchanged -- same class, same ``code`` and, for a
    native deck that aborted, the same ``details`` -- so ``error.code`` stays
    machine-readable and no diagnostic is lost. ``negative_control_failed``
    already names the control and passes through untouched.
    """
    try:
        yield
    except DrcError as exc:
        if exc.code != CODE_NEGATIVE_CONTROL_FAILED:
            exc.args = (f"negative control {control_path!r}: {exc}",)
        raise


def repointed_top_var(
    control_path: str,
    layout_path: str,
    deck_vars: dict[str, str] | None,
    top_var: str,
) -> dict[str, str]:
    """The ``{top_var: cell}`` the control runs with in place of the real
    run's value, or ``{}`` when the two agree (issue #11765).

    ``top_var`` names the deck global that carries the top cell's name.
    ``klt`` passes deck vars through as opaque ``-rd`` pairs and the name of
    that global differs from deck to deck, so it is never guessed. It must be
    one of the run's deck vars and its value a cell of ``layout_path``, the
    layout under test: a rule switch such as ``feol=true`` is refused, never
    rewritten, because the control's findings count as execution evidence for
    the real run (issue #8979). The control's cell is chosen by
    :func:`resolve_control_top`, as for ``--top``.
    """
    selected = (deck_vars or {}).get(top_var)
    if selected is None:
        raise DrcError(
            f"--negative-control-top-var {top_var!r} is not one of this run's "
            "deck vars -- pass --deck-var (request field 'deck_vars') with the "
            "layout under test's top cell"
        )
    if load_layout(layout_path, DrcError).cell(selected) is None:
        raise DrcError(
            f"--negative-control-top-var {top_var!r} does not select a top "
            f"cell: its value {selected!r} is not a cell of {layout_path!r}"
        )
    with naming_control_errors(control_path):
        cell = resolve_control_top(control_path, selected)
    return {} if cell is None or cell == selected else {top_var: cell}


def run_negative_control(
    engine: Callable[..., dict[str, Any]],
    control_path: str,
    top: str | None,
    categories: list[str] | None,
    *,
    top_var: str | None = None,
    layout_path: str | None = None,
    **engine_kwargs: Any,
) -> dict[str, Any]:
    """Run ``engine`` over the known-bad fixture at ``control_path`` and
    grade its findings into the report's ``negative_control`` block.

    ``engine`` is an engine's own entry point; it is called as
    ``engine(control_path, top=<resolved>, **engine_kwargs)`` with the real
    run's options, so the fixture is checked exactly like the layout under
    test. The block gains ``"top": <cell>`` only when
    :func:`resolve_control_top` substituted the fixture's own top cell for
    the recorded ``--top``; otherwise it is exactly the block every report
    before #8218 carried, so existing reports and their ``--check --rerun``
    do not drift.

    ``top_var`` (issue #11765, ``klayout`` engine only) names the deck var
    that selects the top cell of ``layout_path``; :func:`repointed_top_var`
    re-points that one variable for the control and leaves every other deck
    var as it is. The block gains ``"deck_vars"`` only when the control ran
    with a different value.
    """
    changed: dict[str, str] = {}
    if top_var is not None:
        assert layout_path is not None
        deck_vars = engine_kwargs["deck_vars"]
        changed = repointed_top_var(control_path, layout_path, deck_vars, top_var)
        engine_kwargs["deck_vars"] = {**deck_vars, **changed}
    with naming_control_errors(control_path):
        control_top = resolve_control_top(control_path, top)
        control = engine(control_path, top=control_top, **engine_kwargs)
    block = _grade_negative_control(control, control_path, categories)
    if control_top != top:
        block["top"] = control_top
    if changed:
        block["deck_vars"] = changed
    return block


def run_curated_control(
    control_path: str,
    deck_name: str,
    top: str | None,
    pdk_variant: str | None,
    pdk_root: str | None,
    rules: list[str] | None,
    categories: list[str] | None,
) -> dict[str, Any]:
    """:func:`klayout_tools.drc.run_drc` over the fixture with the real
    run's deck, ``rules`` and pdk options -- and no waivers, which must not
    hide the control's violations (issue #4320). It never writes the batch
    run's rule checkpoint (issue #9786): that belongs to the real layout."""
    with drc_checkpoint.suppressed():
        return run_negative_control(
            run_drc,
            control_path,
            top,
            categories,
            deck_name=deck_name,
            pdk_variant=pdk_variant,
            pdk_root=pdk_root,
            rules=rules,
        )


def _grade_negative_control(
    control: dict[str, Any],
    control_path: str,
    categories: list[str] | None,
) -> dict[str, Any]:
    """Require a known-bad fixture to trigger the specified categories on this deck."""
    found = sorted({v["rule"] for v in control["violations"]})
    missing = sorted(set(categories or []) - set(found))
    if control["violation_count"] < 1 or missing:
        detail = (
            f"missing expected categories {missing}"
            if control["violation_count"] and missing
            else "no violations reported"
        )
        raise DrcError(
            f"negative control {control_path!r} failed on the same deck: "
            f"{detail} -- the deck may not have executed its rules, so a "
            "clean verdict on the real layout cannot be trusted",
            code=CODE_NEGATIVE_CONTROL_FAILED,
        )
    return {
        "file": control_path,
        "status": "passed",
        "violation_count": control["violation_count"],
        "rules_found": found,
        "expected_categories": sorted(categories or []),
    }
