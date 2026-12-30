"""``klt drc --engine both`` (issue #3973): run the curated and PDK-native DRC
engines against one layout and report where they differ.

This is a comparison/reporting surface over the two existing engines
(:func:`~klayout_tools.drc.run_drc`, :func:`~klayout_tools.drc.run_drc_klayout_engine`),
not a third verification engine. The two raw reports are embedded verbatim
and their own ``status`` / exit semantics are never rewritten; the
``comparison`` block is additive.

Comparison semantics follow ``docs/design/magic-oracle.md``: zero vs non-zero
plus *location*, never rule-id equality or marker counts (the two engines
report at different granularity). Only rules an explicit
:data:`RULE_MAPPING` group pairs up are comparable; every other rule that ran
on either side is listed as ``unmapped`` and can never produce an
``agree_*`` state. An absent or failed native run is ``not_checked`` -- never
a pass.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from . import decks
from .drc import (
    CODE_KLAYOUT_UNAVAILABLE,
    DrcError,
    drc_exit_code,
    run_drc,
)
from .drc_klayout_repeat import run_drc_klayout_engine_repeated, validated_repeat

#: Comparison states, worst-to-best precedence in :func:`_overall_state`.
STATE_AGREE_CLEAN = "agree_clean"
STATE_AGREE_VIOLATIONS = "agree_violations"
STATE_DISAGREEMENT = "disagreement"
STATE_NOT_COMPARABLE = "not_comparable"
STATE_NATIVE_UNAVAILABLE = "native_unavailable"
STATE_ENGINE_FAILED = "engine_failed"

#: Per-group states.
GROUP_AGREE_CLEAN = "agree_clean"
GROUP_AGREE_VIOLATIONS = "agree_violations"
GROUP_DISAGREEMENT = "disagreement"
GROUP_NOT_COVERED = "not_covered"

#: Why a run is ``not_comparable`` (issue #5720). Emitted as
#: ``comparison.reason``, on ``state == "not_comparable"`` only -- the other
#: five states already say (or visibly lack) their cause on their own, and a
#: second error-style channel would duplicate ``comparison.error``.
#: Precedence is most-fundamental first: no group defined at all beats a
#: defined-but-uncovered group, which beats covered groups shadowed by rules
#: outside the mapping.
REASON_MAPPING_EMPTY = "mapping_empty"
REASON_GROUP_NOT_COVERED = "group_not_covered"
REASON_UNMAPPED_RULES_RAN = "unmapped_rules_ran"

#: The deliberately-minimal rule mapping, keyed by curated deck name. Each
#: group pairs curated rule ids with the native RDB categories that check the
#: same thing in the same region; ``{"id", "curated_rules", "native_categories"}``.
#: A wrong pairing manufactures false agreement or false disagreement, so a
#: group is added only with a documented, verified equivalence
#: (docs/cli/drc.md, "Cross-check"). Any rule outside these groups is
#: ``unmapped`` and can never produce an ``agree_*`` state.
#: ``run_drc_crosscheck(rule_mapping=...)`` accepts a caller mapping for tests
#: and for a verified project-local table.
#:
#: The one shipped group (issue #5720) is the first verified equivalence:
#: curated ``comp.enclosing.contact.1`` ↔ native ``CO.4``. Verified on a live
#: ``gf180mcuA`` run (2026-11-16): both engines flagged exactly the same 16
#: contact-enclosure markers in the same cell, overlapping exactly; the
#: pairing is corroborated in-repo by docs/cli/drc.md ("``comp.enclosing.contact.1``
#: (``CO.4``)") and docs/cli/gen.md (``CO.1``-``CO.4`` as the rule's DRM source).
#:
#: Deliberately *not* mapped: curated ``comp.width.mv.1`` ↔ native
#: ``DF.1a_MV``. That pair is a known, documented modelling divergence, not a
#: verified equivalence -- since #5719 both sides exclude the ``mvsd``/
#: ``mvpsd``-marked LDMOS drains, but by different mechanisms: the PDK deck
#: by boolean clip (``comp_56v.not(mvsd.or(mvpsd))``), the curated rule by
#: ``DerivedLayer``'s whole-polygon context stage. The two therefore diverge
#: on a polygon straddling a marker boundary (dropped whole here, clipped
#: remainder there -- see the ``comp.width.mv.1`` entry in
#: ``decks/gf180mcu.py``). That residual divergence is documented but
#: unverified as an equivalence, and mapping an unverified pair is the exact
#: hazard the mapping's minimality exists to prevent.
RULE_MAPPING: dict[str, list[dict[str, Any]]] = {
    "gf180mcu": [
        {
            "id": "contact.enclosure",
            "curated_rules": ["comp.enclosing.contact.1"],
            "native_categories": ["CO.4"],
        }
    ],
}


# Native category -> curated rule citing the DRM's family or LV spelling.
# metal.rb and via.rb index the individual layers; the top metal has separate
# checks. These citations describe findings outside the comparison groups.
GF180MCU_NATIVE_SPELLINGS = {
    **{f"M{i}.1": f"metal{i}.width.1" for i in range(1, 6)},
    **{f"M{i}.2a": f"metal{i}.space.1" for i in range(1, 6)},
    **{f"V{i}.1": f"via{i}.width.1" for i in range(1, 5)},
    **{f"V{i}.2a": f"via{i}.space.1" for i in range(1, 5)},
    "DF.4d_LV": "nwell.enclosing.comp.1",
    "NW.2a_LV": "nwell.space.1",
    "PL.1_LV": "poly2.width.1",
    # Same statement as `PL.5a`, which these two rules cite (issue #12046).
    "PL.5b_LV": "poly2.separation.comp.1",
    "PL.5b_MV": "poly2.separation.comp.mv.1",
}


def _ids(report: dict[str, Any], key: str) -> set[str]:
    return set((report.get("coverage") or {}).get(key) or [])


def _bboxes(report: dict[str, Any], rules: set[str]) -> list[dict[str, int]]:
    return [v["bbox"] for v in report["violations"] if v["rule"] in rules]


def _touch(a: dict[str, int], b: dict[str, int]) -> bool:
    return (
        a["left"] <= b["right"]
        and b["left"] <= a["right"]
        and a["bottom"] <= b["top"]
        and b["bottom"] <= a["top"]
    )


def _unmatched(
    boxes: list[dict[str, int]], others: list[dict[str, int]]
) -> list[dict[str, int]]:
    return [box for box in boxes if not any(_touch(box, other) for other in others)]


def _check_identity(curated: dict[str, Any], native: dict[str, Any]) -> dict[str, Any]:
    """The shared identity of the two runs, or :class:`DrcError` if the
    embedded reports do not describe the same layout / PDK."""
    c_prov, n_prov = curated["provenance"], native["provenance"]
    c_in, n_in = c_prov.get("input"), n_prov.get("input")
    c_hash = (c_in or {}).get("content_hash")
    n_hash = (n_in or {}).get("content_hash")
    if c_hash != n_hash:
        raise DrcError(
            "cross-check refused: the curated and native runs hashed different "
            f"layouts ({c_hash} vs {n_hash}); the layout changed between runs"
        )
    c_pdk = (c_prov.get("pdk") or {}).get("name")
    n_pdk = (n_prov.get("pdk") or {}).get("name")
    if c_pdk != n_pdk:
        raise DrcError(
            "cross-check refused: the curated and native runs resolved "
            f"different PDK variants ({c_pdk!r} vs {n_pdk!r})"
        )
    return {
        "layout_content_hash": c_hash,
        "pdk": c_prov.get("pdk"),
        "klt_version": c_prov.get("klt_version"),
        # The curated engine is the pip wheel; the native engine is the
        # standalone binary, whose own `-v` version can differ (#5660).
        "klayout_version": c_prov.get("klayout_version"),
        "native_klayout_version": n_prov.get("klayout_version"),
        "curated_deck": c_prov.get("deck"),
        "native_deck": n_prov.get("deck"),
    }


def _compare_group(
    group: dict[str, Any], curated: dict[str, Any], native: dict[str, Any]
) -> dict[str, Any]:
    c_rules = set(group["curated_rules"])
    n_cats = set(group["native_categories"])
    uncovered = {
        "curated": sorted(c_rules - _ids(curated, "rules_checked")),
        "native": sorted(n_cats - _ids(native, "rule_categories")),
    }
    result: dict[str, Any] = {
        "id": group["id"],
        "curated_rules": sorted(c_rules),
        "native_categories": sorted(n_cats),
    }
    if uncovered["curated"] or uncovered["native"]:
        return {**result, "state": GROUP_NOT_COVERED, "uncovered": uncovered}
    c_boxes = _bboxes(curated, c_rules)
    n_boxes = _bboxes(native, n_cats)
    result["curated_markers"] = len(c_boxes)
    result["native_markers"] = len(n_boxes)
    if not c_boxes and not n_boxes:
        return {**result, "state": GROUP_AGREE_CLEAN}
    only_curated = _unmatched(c_boxes, n_boxes)
    only_native = _unmatched(n_boxes, c_boxes)
    if only_curated or only_native:
        return {
            **result,
            "state": GROUP_DISAGREEMENT,
            "only_curated": only_curated,
            "only_native": only_native,
        }
    return {**result, "state": GROUP_AGREE_VIOLATIONS}


def _overall_state(groups: list[dict[str, Any]], unmapped: dict[str, list[str]]) -> str:
    states = {g["state"] for g in groups}
    if GROUP_DISAGREEMENT in states:
        return STATE_DISAGREEMENT
    if (
        not groups
        or GROUP_NOT_COVERED in states
        or unmapped["curated"]
        or unmapped["native"]
    ):
        return STATE_NOT_COMPARABLE
    if GROUP_AGREE_VIOLATIONS in states:
        return STATE_AGREE_VIOLATIONS
    return STATE_AGREE_CLEAN


def _not_comparable_reason(groups: list[dict[str, Any]]) -> str:
    """Which of the three ``not_comparable`` causes applies (issue #5720).
    Called only for a ``not_comparable`` state; precedence
    ``mapping_empty`` -> ``group_not_covered`` -> ``unmapped_rules_ran``."""
    if not groups:
        return REASON_MAPPING_EMPTY
    if any(g["state"] == GROUP_NOT_COVERED for g in groups):
        return REASON_GROUP_NOT_COVERED
    return REASON_UNMAPPED_RULES_RAN


def _native_fired(
    curated: dict[str, Any],
    counts: dict[str, int],
    mapped_native: set[str],
    deck_rules: list[decks.DrcRule] | None,
) -> list[dict[str, Any]]:
    """Annotate unmapped positive totals using the curated deck's citations."""
    cited = {r.id: r.provenance.rule_id for r in deck_rules or [] if r.provenance}
    exact: dict[str, list[str]] = defaultdict(list)
    for rule_id, citation in cited.items():
        exact[citation].append(rule_id)

    coverage = curated.get("coverage") or {}
    disclosed = _ids(curated, "unmodeled_rules")
    disclosed.update(row["rule"] for row in coverage.get("unchecked_rules", []))
    checked = _ids(curated, "rules_checked")
    complete = deck_rules is not None and len(cited) == len(deck_rules)
    spellings = GF180MCU_NATIVE_SPELLINGS if curated.get("deck") == "gf180mcu" else {}
    # Exact citations win even over a disclosure. Spelling matches only fill
    # gaps where the deck hasn't already disclosed the native id.
    matches = {
        category: [rule]
        for category, rule in spellings.items()
        if rule in cited and category not in disclosed
    }
    matches.update(exact)

    fired = []
    for category, count in sorted(counts.items()):
        if count < 1 or category in mapped_native:
            continue
        entry: dict[str, Any] = {"id": category, "markers": count}
        if category in matches:
            entry["curated"] = "transcribed"
            entry["curated_rules"] = [
                {"rule": rule, "checked": rule in checked}
                for rule in sorted(matches[category])
            ]
        elif category in disclosed:
            entry["curated"] = "unmodeled"
        else:
            entry["curated"] = "undisclosed" if complete else "unknown"
        fired.append(entry)
    return fired


def compare_reports(
    curated: dict[str, Any],
    native: dict[str, Any],
    rule_mapping: list[dict[str, Any]],
    *,
    deck_rules: list[decks.DrcRule] | None = None,
) -> dict[str, Any]:
    """The ``comparison`` block for two finished reports on the same layout."""
    groups = [_compare_group(g, curated, native) for g in rule_mapping]
    mapped_curated = {r for g in rule_mapping for r in g["curated_rules"]}
    mapped_native = {c for g in rule_mapping for c in g["native_categories"]}
    unmapped = {
        "curated": sorted(_ids(curated, "rules_checked") - mapped_curated),
        "native": sorted(
            (_ids(native, "rule_categories") | _ids(native, "rules_checked"))
            - mapped_native
        ),
    }
    state = _overall_state(groups, unmapped)
    comparison: dict[str, Any] = {
        "state": state,
        "granularity": (
            "region: zero vs non-zero plus bbox overlap, "
            "never rule-id equality or counts"
        ),
        "groups": groups,
        "unmapped": unmapped,
        "native_fired": _native_fired(
            curated, native.get("rule_counts", {}), mapped_native, deck_rules
        ),
    }
    if state == STATE_NOT_COMPARABLE:
        # Issue #5720: say *which* not_comparable cause applies. Absent on
        # every other state -- those states already carry their own cause
        # (agreement/disagreement) or error message (native-side failures).
        comparison["reason"] = _not_comparable_reason(groups)
    return comparison


def _native_failure_state(exc: DrcError) -> str:
    """``native_unavailable`` for a missing prerequisite (binary, deck, host
    tools); ``engine_failed`` for any other native-side error."""
    if exc.code == CODE_KLAYOUT_UNAVAILABLE:
        return STATE_NATIVE_UNAVAILABLE
    if exc.code is None:
        # Keep the legacy fallback for uncoded errors. A coded failure's
        # message can quote deck output that happens to mention host tools.
        message = str(exc)
        if "host command" in message or "host tool" in message:
            return STATE_NATIVE_UNAVAILABLE
    return STATE_ENGINE_FAILED


def run_drc_crosscheck(
    path: str,
    deck_name: str,
    native_deck_file: str | None,
    *,
    top: str | None = None,
    pdk_variant: str | None = None,
    pdk_root: str | None = None,
    repeat: int | str | None = None,
    native_kwargs: dict[str, Any] | None = None,
    native_unavailable_reason: str | None = None,
    rule_mapping: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Run both engines on ``path`` and return the cross-check envelope.

    A curated-side :class:`DrcError` (bad file, unknown deck) propagates: the
    layout cannot be checked at all. A native-side failure is *reported* as
    ``comparison.state`` ``native_unavailable`` / ``engine_failed`` with the
    native report ``null``. With ``repeat``, only the native deck repeats.
    An invalid count is an input error before either engine runs.
    """
    repeat = validated_repeat(repeat)
    curated = run_drc(
        path, deck_name, top=top, pdk_variant=pdk_variant, pdk_root=pdk_root
    )
    mapping = RULE_MAPPING.get(deck_name, []) if rule_mapping is None else rule_mapping

    native: dict[str, Any] | None = None
    failure: dict[str, Any] | None = None
    if native_deck_file is None:
        message = (
            "no PDK-native klayout DRC deck script found for this PDK "
            "variant (pass --deck-file)"
        )
        if native_unavailable_reason:
            message = f"{message}: {native_unavailable_reason}"
        failure = {"state": STATE_NATIVE_UNAVAILABLE, "message": message}
    else:
        try:
            native = run_drc_klayout_engine_repeated(
                path,
                native_deck_file,
                top=top,
                pdk_variant=pdk_variant,
                pdk_root=pdk_root,
                deck_name=deck_name,
                repeat=repeat,
                repeat_path="reports.native.repeat",
                **(native_kwargs or {}),
            )
        except DrcError as exc:
            failure = {"state": _native_failure_state(exc), "message": str(exc)}

    if native is None:
        assert failure is not None
        comparison: dict[str, Any] = {
            "state": failure["state"],
            "error": {"message": failure["message"]},
            "groups": [],
            "unmapped": {"curated": [], "native": []},
        }
        identity = None
    else:
        identity = _check_identity(curated, native)
        comparison = compare_reports(
            curated, native, mapping, deck_rules=decks.get_deck(deck_name)
        )

    return {
        "schema_version": 2,
        "mode": "crosscheck",
        "file": path,
        "status": _verdict_status(curated, native),
        "identity": identity,
        "comparison": comparison,
        "reports": {"curated": curated, "native": native},
    }


def _side_codes(curated: dict[str, Any], native: dict[str, Any] | None) -> list[int]:
    """Each side's own rollup exit code. A native run that did not complete
    is exit 4 (no verdict) -- never 0."""
    return [drc_exit_code(curated), 4 if native is None else drc_exit_code(native)]


def _verdict_status(curated: dict[str, Any], native: dict[str, Any] | None) -> str:
    """Envelope ``status``: ``violations`` if either side found some, else the
    first side's no-verdict token (``not_checked`` for a native run that never
    completed), else ``clean_partial``/``clean``. The embedded reports keep
    their own ``status`` untouched."""
    codes = _side_codes(curated, native)
    if 3 in codes:
        return "violations"
    if 4 in codes:
        for code, report in zip(codes, (curated, native), strict=True):
            if code == 4 and report is not None:
                return report["status"]
        return "not_checked"
    statuses = [curated["status"], native["status"]]  # type: ignore[index]
    return "clean_partial" if "clean_partial" in statuses else "clean"


def crosscheck_exit_code(report: dict[str, Any]) -> int:
    """Exit code of a cross-check envelope: 3 if either engine found
    violations, else 4 if either reached no verdict (including a native run
    that was unavailable or failed), else 0. Derived from each embedded
    report's own rollup code (:func:`~klayout_tools.drc.drc_exit_code`)."""
    codes = _side_codes(report["reports"]["curated"], report["reports"]["native"])
    return 3 if 3 in codes else 4 if 4 in codes else 0
