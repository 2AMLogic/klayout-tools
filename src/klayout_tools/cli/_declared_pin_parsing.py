"""Value parsers for the declared-pin *source* flags ``klt extract`` and
``klt pex`` share (issue #9556): ``--pin-source-cells`` and ``--def-pins``.

Each ``klt`` command binds them to its own exception class through
``error_cls`` -- the convention of :mod:`klayout_tools.cli._parsing` -- so the
two verbs cannot drift on what they accept or on the message a malformed value
produces, and a bad value is each command's own clean exit-1 error envelope,
never a traceback. They live beside that module rather than inside it only
because it sits at the 500-line size ratchet (issue #5464).

``--top-cell-pins``, the third control issue #9556 forwards, is a plain
boolean and needs no parser here.

Private to the :mod:`klayout_tools.cli` package -- not part of the public
``klayout_tools`` API.
"""

from __future__ import annotations

from ._parsing import ErrorFactory


def parse_pin_source_cells(
    raw: str | None, error_cls: ErrorFactory
) -> frozenset[str] | None:
    """``--pin-source-cells`` (issue #1513) as a ``frozenset`` of cell names,
    or ``None`` when the flag was omitted entirely (which skips the
    probe-based declared-pin reconciliation).

    Mirrors :func:`klayout_tools.cli._parsing.parse_declared_pins`'s own
    comma-separated convention and blank-token rejection -- these are cell
    *names* rather than net names, but the "flag given with nothing usable in
    it" mistake is the same shape either way: an empty set would demote every
    promoted pin.
    """
    if raw is None:
        return None
    names = frozenset(name.strip() for name in raw.split(",") if name.strip())
    if not names:
        raise error_cls(
            "--pin-source-cells was given but contains no non-empty name "
            f"(got {raw!r}) -- pass a comma-separated list of cell names, "
            "e.g. --pin-source-cells routing__interconnect_top"
        )
    return names


def parse_def_pins(raw: str | None, error_cls: ErrorFactory) -> frozenset[str] | None:
    """``--def-pins`` (issue #1390) -- a routed DEF path, read from the
    process working directory like any other file argument -- as the
    declared-port-name set ``run_extract``'s ``def_pins`` parameter takes, or
    ``None`` when the flag was omitted entirely.

    Reuses ``place_and_route.def_pin_names`` -- the exact same DEF ``PINS``-
    section scan ``klt place-and-route``'s own internal SPEF pipeline already
    relies on (issue #961) -- imported locally so a run that never touches
    this flag never pays ``place_and_route.py``'s own import cost.

    Raises ``error_cls`` when the given path carries no parseable DEF ``PINS``
    section: a caller passing ``--def-pins`` has explicitly asked for its
    declared-pin-set reconciliation to run -- silently skipping it would
    demote *every* promoted pin instead of the intended subset, the exact
    silent-zero-pins failure mode issue #1385 already treats as a hard
    warning elsewhere.
    """
    if raw is None:
        return None
    from ..place_and_route import def_pin_names

    names = def_pin_names(raw)
    if names is None:
        raise error_cls(
            f"--def-pins {raw!r} has no parseable DEF `PINS` section -- pass "
            "the routed DEF `klt place-and-route` wrote for this layout "
            "(its own response.def_path), or use --pins to declare pin "
            "names by hand instead"
        )
    return names
