"""Anonymous ``$n`` net names in the ``klayout`` engine's neutral-name retry
(issue #10604).

A net no label reached is written as ``$1``, ``$2``, ... in extraction order,
so the number says nothing about the design. ``NetlistComparer`` still takes
equal names as a tie-break between symmetric nets and does not backtrack, so
two extractions of one circuit can mismatch only because they number their
nets differently. :func:`~klayout_tools.lvs_pin_anchors.\
_retry_with_neutral_family_names` renames these nets for its one retry; this
module finds them, puts the compare logger's records back under the original
names, and builds the retry's report entries.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, NamedTuple

from ._warn import warn
from .lvs_base import (
    CATEGORY_COMPARE_RETRY_INCONCLUSIVE,
    CATEGORY_TOPOLOGY_ANONYMOUS_NET_NAMES_IGNORED,
    LvsError,
)
from .lvs_mismatch import _mismatch
from .lvs_timeout import CompareTimeout, deadline_fork_context

#: ``$12``, or ``1.$12`` once a flatten has prefixed the instance path. The
#: stored name (``Net.name``), not the escaped ``expanded_name()`` spelling.
_ANONYMOUS_NET_NAME = re.compile(r"(?:.*\.)?\$\d+")

#: The retry's own time limit when ``options.compare_timeout_s`` is not set:
#: this many times what the run has already spent comparing, and never less
#: than the floor. The comparer is slow on symmetric circuits that differ once
#: names give it no help (hundreds of times the first compare). A retry that
#: matches is much faster than that, but on a large array it can still take
#: tens of times a first compare that failed early, hence the high floor.
RETRY_LIMIT_FACTOR = 5.0
RETRY_LIMIT_FLOOR_S = 30.0


def default_retry_limit_s(compared_for_s: float) -> float:
    """The limit of a retry that renames anonymous nets, given how long the
    run has compared so far."""
    return max(RETRY_LIMIT_FLOOR_S, RETRY_LIMIT_FACTOR * compared_for_s)


class AnonymousNets(NamedTuple):
    """Every anonymous net of each netlist, all circuits included, and how
    many distinct names the two sides have in common."""

    layout: list[Any]
    reference: list[Any]
    shared_name_count: int


def _anonymous_nets(netlist: Any) -> list[Any]:
    return [
        net
        for circuit in netlist.each_circuit()
        for net in circuit.each_net()
        if _ANONYMOUS_NET_NAME.fullmatch(net.name or "")
    ]


def shared_anonymous_nets(
    layout_netlist: Any, reference_netlist: Any
) -> AnonymousNets | None:
    """Both netlists' anonymous nets, or ``None`` when no anonymous name
    occurs on both sides.

    Only a name present on both sides can act as a tie-break. An extracted
    layout nearly always has ``$n`` nets and a schematic nearly never does,
    so ``None`` is what spares that ordinary mismatch a second compare.
    """
    layout = _anonymous_nets(layout_netlist)
    if not layout:
        return None
    reference = _anonymous_nets(reference_netlist)
    shared = {net.name.upper() for net in layout} & {
        net.name.upper() for net in reference
    }
    if not shared:
        return None
    return AnonymousNets(layout, reference, len(shared))


def anonymous_retry_options(
    nets: AnonymousNets | None, timeout_s: float | None, compared_for_s: float
) -> tuple[AnonymousNets | None, float | None, LvsError | None]:
    """If the implicit deadline is unavailable, keep the original unbounded
    repeated-label retry and leave anonymous names alone. Only a mismatch
    from that fallback needs to disclose the skipped anonymous retry."""
    if nets is None or timeout_s is not None:
        return nets, timeout_s, None
    try:
        deadline_fork_context()
    except LvsError as exc:
        return None, None, exc
    return nets, default_retry_limit_s(compared_for_s), None


def restore_logger_net_names(logger: Any, original: Mapping[str, str]) -> None:
    """Re-key ``logger``'s name-based records from the temporary net names to
    the original ones (``original`` maps one ``expanded_name()`` to the
    other).

    The logger stores names while the compare runs, and the report looks nets
    up by the names they have afterwards: without this a confirmed
    ``hints.same_nets`` pair is reported as ``hints.rejected``, and a renamed
    net has no ``layout_id``/``reference_id``. Where nets of one circuit share
    a name, the first id wins, as in ``record_circuit_nets``.
    """

    def key(net_key: tuple[int, str] | None) -> tuple[int, str] | None:
        if net_key is None:
            return None
        return net_key[0], original.get(net_key[1], net_key[1])

    for records in (logger.matched_net_keys, logger.net_mismatch_keys):
        records[:] = [(key(a), key(b)) for a, b in records]
    ids = list(logger.net_ids.items())
    logger.net_ids.clear()
    for (side, scope, name), net_id in ids:
        logger.net_ids.setdefault((side, scope, original.get(name, name)), net_id)


def anonymous_nets_disclosure(nets: AnonymousNets) -> dict[str, Any]:
    """The ``severity: "warning"`` entry of a match the retry reached."""
    return _mismatch(
        CATEGORY_TOPOLOGY_ANONYMOUS_NET_NAMES_IGNORED,
        "warning",
        "anonymous net names ($1, $2, ...) occur on both sides: the first "
        "compare mismatched, and a single retry with those nets renamed to "
        "neutral unique names matched. The numbers are extraction order, not "
        "design intent, so they do not decide this match (see "
        'docs/cli/lvs.md, "topology.anonymous_net_names_ignored")',
        "both",
        details={
            "layout_net_count": len(nets.layout),
            "reference_net_count": len(nets.reference),
            "shared_name_count": nets.shared_name_count,
        },
    )


def retry_inconclusive(reason: Exception) -> dict[str, Any]:
    """The ``severity: "warning"`` entry of a retry that reached no verdict,
    also announced on stderr.

    The report is then the first compare's ``mismatch``, which the names alone
    may have caused, so it must not read like a confirmed one. The entry
    leaves out the limit and the time spent: both depend on the machine, and a
    rerun would report them as drift. The stderr line has them.
    """
    warn(
        "klt: warning: the netlist compare's retry with neutral net names "
        f"reached no verdict ({reason}); reporting the first compare's mismatch"
    )
    if isinstance(reason, CompareTimeout):
        code = "time_limit"
        cause = "ran out of time"
        advice = "; set or raise options.compare_timeout_s to let it finish"
    else:
        code = "compare_failed"
        cause = f"failed ({reason})"
        advice = ""
    return _mismatch(
        CATEGORY_COMPARE_RETRY_INCONCLUSIVE,
        "warning",
        "the first compare mismatched, and the retry with repeated-label and "
        f"anonymous net names neutralised {cause}. This mismatch may come from "
        "the numbering of those nets alone, not from a real difference" + advice,
        "both",
        details={"reason": code},
    )


def first_pass_after_retry(
    first_pass: tuple[Any, ...], reason: Exception | None
) -> tuple[Any, ...]:
    """Keep the original mismatch, disclosing an unfinished retry in its warnings."""
    if reason is None:
        return first_pass
    warnings = [*first_pass[7], retry_inconclusive(reason)]
    return (*first_pass[:7], warnings, *first_pass[8:])
