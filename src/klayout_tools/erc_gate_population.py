"""The ``gate_population`` disclosure of a ``klt erc`` report (issue #10423).

``gate_count`` -- and with it the ``erc.floating_gate`` findings graded over
the same entries -- counts *extracted nets*, not drawn gate shapes and not
logical instances: one ``gates[]`` entry per net that owns qualifying
gate-role geometry (see ``erc._accumulate_gates``). Geometry that joins two
such nets therefore lowers the count while every placed gate stays where it
was: a filler whose gate stripes bridge two rows turns six gate nets into
four. Nothing in the report said so, which left a reader comparing counts
across two layouts without the denominator.

This block states the unit and the membership rule the run applied. It is
derived from the spec alone, so it is never an input to a count, a finding,
a roll-up or an exit code.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ._report_verify import get_path
from .erc_antenna_gate import UNEVALUATED_KEY

#: The report key, beside ``gate_role``/``gate_count``.
FIELD = "gate_population"

#: ``gate_population.unit``: what one ``gates[]`` entry, and so one unit of
#: ``gate_count``, is.
UNIT_EXTRACTED_NET = "extracted_net"

#: ``gate_population.membership`` without ``stackup[0].active_layer``: a net
#: qualifies on any positive area on the gate layer.
MEMBERSHIP_GATE_LAYER_AREA = "positive_gate_layer_area"

#: ``gate_population.membership`` with ``stackup[0].active_layer`` (issue
#: #1979): a net qualifies only where its gate-layer geometry overlaps the
#: active layer by a positive area.
MEMBERSHIP_GATE_ACTIVE_OVERLAP = "positive_gate_active_overlap_area"

#: Top-level fields added to the report after it was first committed as
#: evidence, in the order they arrived (``top``: issue #7022;
#: ``same_net_groups``: issue #11204; ``antenna_rules_not_evaluated``: issue
#: #11774).
_LATER_TOP_LEVEL_FIELDS = ("top", FIELD, "same_net_groups", UNEVALUATED_KEY)

#: The later field nested below the top level.
_CANONICAL_SPEC_HASH = ("provenance", "spec", "canonical_content_hash")


def _layer_text(layer: tuple[int, int]) -> str:
    return f"{layer[0]}/{layer[1]}"


def gate_population(gate_entry: Mapping[str, Any]) -> dict[str, Any]:
    """The ``gate_population`` block for a validated ``stackup[0]`` entry.

    ``gate_layer`` and ``active_layer`` are ``"<layer>/<datatype>"`` strings,
    the spelling the spec itself uses; ``active_layer`` is ``None`` when the
    spec omits it, and ``membership`` names the rule that follows from that.
    The area is measured on the gate role as the connectivity graph holds
    it, after any ``devices[]``/``--deck`` body carve-out on that role
    (``provenance.devices``).
    """
    active_layer = gate_entry["active_layer"]
    return {
        "unit": UNIT_EXTRACTED_NET,
        "membership": (
            MEMBERSHIP_GATE_LAYER_AREA
            if active_layer is None
            else MEMBERSHIP_GATE_ACTIVE_OVERLAP
        ),
        "gate_layer": _layer_text(gate_entry["layer"]),
        "active_layer": None if active_layer is None else _layer_text(active_layer),
    }


def fields_predating(committed: Mapping[str, Any]) -> tuple[tuple[str, ...], ...]:
    """The ``--rerun`` diff paths of the fields ``committed`` was written
    before -- the later top-level ones and
    ``provenance.spec.canonical_content_hash`` (issue #12244): a field an
    earlier build never emitted is not a field whose value changed, so the
    fresh report carrying it is not drift. A report that does carry one is
    diffed on it like any other field.
    """
    paths: list[tuple[str, ...]] = [
        (key,) for key in _LATER_TOP_LEVEL_FIELDS if key not in committed
    ]
    spec = get_path(committed, _CANONICAL_SPEC_HASH[:-1])
    if isinstance(spec, dict) and _CANONICAL_SPEC_HASH[-1] not in spec:
        paths.append(_CANONICAL_SPEC_HASH)
    return tuple(paths)
