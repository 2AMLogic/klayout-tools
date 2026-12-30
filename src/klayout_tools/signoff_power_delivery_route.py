"""T1 item 11's route branch: the cited ``klt place-and-route`` response.

The PDN conditions that response brings with it (:func:`_pdn_branch_reason`,
issue #2025) and the verdict on its own ``status`` (:func:`route_verdict`).

**Skipped technology-LEF rules** (issue #11758). OpenROAD does not implement
``LEF58_EOLENCLOSURE``, so every gf180mcu route reports ``status:
"ok_partial"`` naming it on ``Via1``-``Via4`` (issue #10982), and nothing in
the route request can change that. The resolving input is separate evidence
cited in the same item-11 group: a ``klt drc --engine klayout`` report of the
PDK's own ``gf180mcu.drc`` runset, in which the foundry rules behind that LEF
statement -- ``Vn.3c`` (metal below) and ``Vn.4b`` (metal above) -- ran on the
graded layout and reported nothing.

"The PDK's own" is decided by content, not by file name: a project's
``--deck-file`` can be called ``gf180mcu.drc`` and run under the right
``--pdk``. Both the entry script's digest and the digest of the tree it loads
(``rule_decks/via.rb`` holds the via checks) must be in
:data:`PINNED_DRC_RUNSETS`, for the reason
:mod:`klayout_tools.signoff_runset` pins LVS runsets on the signoff side.

Resolution is per ``(layer, property)`` and fails closed: one rule without
evidence leaves the route unpassed. The evidence covers the foundry rules,
which condition on a 0.28 um line-end protrusion that the tech-LEF statement
ignores; it is not a check of the stricter LEF statement, and the report says
so. The route's own ``status`` and ``lef_rule_coverage`` are never rewritten.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, cast

from . import signoff_power_delivery_routed_def as _routed_def
from .place_and_route_lef_warnings import (
    KIND_UNSUPPORTED,
    LEF_RULE_COVERAGE_SCOPE,
    STATUS_OK,
    STATUS_OK_PARTIAL,
    lef_rule_id,
)
from .signoff_power_delivery_supply_pairing import _REASON_LVS_SUPPLY_UNPROVEN
from .signoff_unmet_reasons import (
    _REASON_CHECK_FAILED,
    _REASON_LAYOUT_STREAM_MISMATCH,
    _REASON_NO_PDN,
    _REASON_UNVERIFIABLE_PROVENANCE,
    _REASON_WRONG_KIND,
)

#: The report key this module adds, under ``power_delivery`` on a met citation
#: and under ``detail`` on an unmet item.
_BLOCK_KEY = "lef_rule_skips"

#: The one PDK family and runset this build can resolve a skipped rule with.
_PDK_PREFIX = "gf180mcu"
_RUNSET_DECK_NAME = "gf180mcu.drc"

#: ``provenance.deck.content_hash`` of a PDK-published ``gf180mcu.drc`` -> the
#: ``provenance.deck.tree.content_hash`` of the files it loads, and where both
#: were fetched from. Add an entry only after fetching the runset at a named
#: commit and hashing it (one entry, one reviewed commit). The open_pdks pin
#: (:data:`klayout_tools.pdk_compat.OPEN_PDKS_PIN`) installs this revision's
#: ``.drc``/``.rb`` files byte-identically into the gf180mcuA-D trees.
PINNED_DRC_RUNSETS: dict[str, dict[str, str]] = {
    "sha256:e7c7d2597890cfcb4cf0e5312f5652051a119fb3e1cc1772a6e5c04594bc65d8": {
        "tree": (
            "sha256:4d148ddb63b7906fe26c993ef41b839b620ab8ab9f036cb74a6198f99635cd63"
        ),
        "revision": "fd_pv@b99297b",
        "repo": "fossi-foundation/globalfoundries-pdk-libs-gf180mcu_fd_pv",
        "commit": "b99297baec815312f0a05ab9433b20b34d4c0c4c",
        "path": "klayout/drc/gf180mcu.drc",
    },
}

#: ``(layer, property)`` the engine skips -> the runset categories that check
#: it: ``Vn.3c`` (metal below the cut) and ``Vn.4b`` (metal above it).
_FOUNDRY_RULES: dict[tuple[str, str], tuple[str, str]] = {
    (f"Via{n}", "LEF58_EOLENCLOSURE"): (f"V{n}.3c", f"V{n}.4b") for n in (1, 2, 3, 4)
}

_CHECKED = "foundry_rules_checked"
_VIOLATED = "violated"
_UNRESOLVED = "unresolved"

_EVIDENCE_SCOPE = (
    "foundry rules Vn.3c/Vn.4b, which apply past a 0.28 um line-end protrusion; "
    "the stricter tech-LEF EOLENCLOSURE statement itself was not checked"
)
_HINT = (
    "cite, beside the route, a `klt drc --engine klayout` report of the PDK's "
    "gf180mcu.drc runset run on the graded layout with its via rule categories "
    "asserted (--expect-rule-categories-file); see docs/cli/signoff.md"
)


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _pdk_name(envelope: Mapping[str, Any]) -> Any:
    return _as_dict(_as_dict(envelope.get("provenance")).get("pdk")).get("name")


def _violated_rules(report: Mapping[str, Any]) -> set[str]:
    """The line-end via categories the report has any finding in."""
    counts = _as_dict(report.get("rule_counts"))
    found = {rule for rule, count in counts.items() if count}
    found.update(
        str(v.get("rule")) for v in _as_list(report.get("violations")) if _as_dict(v)
    )
    return found.intersection(r for rules in _FOUNDRY_RULES.values() for r in rules)


def _layout_refusal(
    drc: Mapping[str, Any], erc: Mapping[str, Any]
) -> tuple[str, str] | None:
    """``(reason, problem)`` unless the DRC report ran on the very layout the
    ERC part grades."""
    # Deferred: signoff_layout_stream -> signoff_details -> signoff_power_delivery.
    from .signoff_layout_stream import layout_input_digest

    graded = layout_input_digest("erc", erc["envelope"])
    checked = layout_input_digest("drc", drc["envelope"])
    if graded is None or checked is None:
        return (
            _REASON_UNVERIFIABLE_PROVENANCE,
            "the erc and drc parts do not both record a layout content_hash",
        )
    if graded != checked:
        return (
            _REASON_LAYOUT_STREAM_MISMATCH,
            f"the drc report checked layout {checked}, not the graded {graded}",
        )
    return None


def _runset_problem(deck: Mapping[str, Any]) -> str | None:
    """Why the recorded deck is not a pinned PDK runset run as published, or
    ``None``."""
    pin = PINNED_DRC_RUNSETS.get(str(deck.get("content_hash")))
    if pin is None or _as_dict(deck.get("tree")).get("content_hash") != pin["tree"]:
        return (
            "the drc report's runset is not a pinned PDK revision: the digests "
            "of the entry script and the rule files it loads do not match one"
        )
    # Both change what runs while leaving the two digests above untouched.
    if "defines" in deck or "preludes" in deck:
        return "a deck define or a preloaded macro altered the pinned runset"
    return None


def _report_problem(
    report: Mapping[str, Any], erc: Mapping[str, Any], route_pdk: Any
) -> str | None:
    """Why this DRC report is not evidence for any skipped rule, or ``None``."""
    deck = _as_dict(_as_dict(report.get("provenance")).get("deck"))
    options = _as_dict(deck.get("options"))
    if report.get("engine") != "klayout" or deck.get("name") != _RUNSET_DECK_NAME:
        return (
            "the cited drc report is not a `klt drc --engine klayout` run of "
            f"the PDK's {_RUNSET_DECK_NAME}"
        )
    if _pdk_name(report) != route_pdk:
        return (
            f"the drc report ran under PDK {_pdk_name(report)!r}, the route "
            f"under {route_pdk!r}"
        )
    unpinned = _runset_problem(deck)
    if unpinned is not None:
        return unpinned
    if "engine_deck_errors" in report:
        return "the runset reported errors that --allow-deck-errors tolerated"
    if "input" in options:
        return "a --deck-var input= pointed the runset at another stream"
    top = erc["envelope"].get("top")
    for scoped in (report.get("top"), options.get("topcell")):
        if scoped is not None and scoped != top:
            return f"the drc report checked top cell {scoped!r}, not {top!r}"
    return None


def _skipped_rules(envelope: Mapping[str, Any]) -> list[dict[str, Any]] | None:
    """The route's skipped rules, or ``None`` when its ``lef_rule_coverage``
    does not list each ``skipped`` identity exactly once in ``skipped_rules``
    -- an unlisted skip could never be resolved rule by rule."""
    block = _as_dict(envelope.get("lef_rule_coverage"))
    rules = _as_list(block.get("skipped_rules"))
    if block.get("scope") != LEF_RULE_COVERAGE_SCOPE or not rules:
        return None
    fields = ("layer", "property", "code")
    if not all(isinstance(r, dict) and all(f in r for f in fields) for r in rules):
        return None
    listed = sorted(lef_rule_id(rule) for rule in rules)
    skipped = sorted(str(_as_dict(s).get("id")) for s in _as_list(block.get("skipped")))
    return rules if listed == skipped else None


def _rule_outcome(
    rule: Mapping[str, Any],
    report: Mapping[str, Any] | None,
    problem: str | None,
    gf180: bool,
) -> dict[str, Any]:
    """How one skipped rule stands against the cited report."""
    entry = {key: rule[key] for key in ("layer", "property", "code")}
    foundry = _FOUNDRY_RULES.get((str(rule["layer"]), str(rule["property"])))
    if foundry is None or not gf180 or rule.get("kind") != KIND_UNSUPPORTED:
        return {
            **entry,
            "resolution": _UNRESOLVED,
            "problem": "no evidence this build reads can resolve this skip",
        }
    entry["foundry_rules"] = list(foundry)
    if report is None or problem is not None:
        return {
            **entry,
            "resolution": _UNRESOLVED,
            "problem": problem or "no drc report is cited",
        }
    violated = sorted(_violated_rules(report).intersection(foundry))
    if violated:
        return {
            **entry,
            "resolution": _VIOLATED,
            "problem": f"violations of {', '.join(violated)}",
        }
    checked = _as_list(_as_dict(report.get("coverage")).get("checked"))
    missing = [name for name in foundry if name not in checked]
    if missing:
        return {
            **entry,
            "resolution": _UNRESOLVED,
            "problem": f"the drc report did not evaluate {', '.join(missing)}",
        }
    return {**entry, "resolution": _CHECKED}


def _require_route_for_drc(
    by_kind: dict[str, dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]] | None, str | None]:
    """``(by_kind, None)``, or ``wrong_kind`` for a ``drc`` part cited with no
    ``place-and-route`` part: it is read only as evidence about a route."""
    if "drc" in by_kind and "place-and-route" not in by_kind:
        return None, _REASON_WRONG_KIND
    return by_kind, None


def _resolve_skips(
    route: Mapping[str, Any],
    erc: Mapping[str, Any],
    drc: Mapping[str, Any] | None,
) -> tuple[bool, dict[str, Any]]:
    """``(resolved, block)`` for an ``ok_partial`` route: ``resolved`` only
    when every skipped rule is checked."""
    block: dict[str, Any] = {"route_status": STATUS_OK_PARTIAL}
    rules = _skipped_rules(route)
    if rules is None:
        block["problem"] = "the route's lef_rule_coverage does not list its skips"
        return False, block
    report = None if drc is None else drc["envelope"]
    problem = None
    if report is not None:
        problem = _report_problem(report, erc, _pdk_name(route))
    gf180 = str(_pdk_name(route)).startswith(_PDK_PREFIX)
    outcomes = [_rule_outcome(rule, report, problem, gf180) for rule in rules]
    block["skipped_rules"] = outcomes
    resolved = all(o["resolution"] == _CHECKED for o in outcomes)
    if resolved:
        block["evidence_scope"] = _EVIDENCE_SCOPE
    else:
        block["hint"] = _HINT
    return resolved, block


def route_verdict(
    par: Mapping[str, Any],
    erc: Mapping[str, Any],
    drc: Mapping[str, Any] | None,
) -> tuple[str | None, dict[str, Any]]:
    """Item 11's verdict on the cited route's own status: ``(reason, extra)``.

    ``reason`` is ``None`` when the route passes -- ``status: "ok"``, or
    ``"ok_partial"`` with every skipped rule resolved by ``drc``. A ``failed``
    route is never rescued. A cited ``drc`` part must be of the graded layout
    and free of line-end via violations whatever the route reports.

    ``extra`` is ``{}`` or ``{"lef_rule_skips": {...}}``, reported as the
    item's ``detail`` when unmet and inside ``power_delivery`` when met.
    """
    from .signoff import _check_passed, _critical_metric_detail

    envelope = par["envelope"]
    status = envelope.get("status")
    if status not in (STATUS_OK, STATUS_OK_PARTIAL):
        return _REASON_CHECK_FAILED, {}
    extra: dict[str, Any] = {}
    resolved = True
    if status == STATUS_OK_PARTIAL:
        resolved, block = _resolve_skips(envelope, erc, drc)
        extra = {_BLOCK_KEY: block}
    if drc is not None:
        refusal = _layout_refusal(drc, erc)
        if refusal is not None:
            reason, problem = refusal
            block = {"route_status": status, "problem": problem}
            return reason, {_BLOCK_KEY: block}
        violated = sorted(_violated_rules(drc["envelope"]))
        if violated and status == STATUS_OK:
            problem = f"the cited drc report has violations of {', '.join(violated)}"
            block = {"route_status": status, "problem": problem}
            return _REASON_CHECK_FAILED, {_BLOCK_KEY: block}
        critical = _critical_metric_detail(drc["envelope"])
        if critical:
            return _REASON_CHECK_FAILED, critical
        resolved = resolved and not violated
    if not resolved:
        return _REASON_CHECK_FAILED, extra
    # A grading copy only: every other place-and-route gate still applies.
    graded = cast(Any, {**envelope, "status": STATUS_OK})
    if not _check_passed("place-and-route", graded):
        return _REASON_CHECK_FAILED, extra
    return None, extra


def _strap_layers(envelope: dict[str, Any]) -> list[str]:
    """Every ``power.straps[].layer`` a `klt place-and-route` response
    reports, in the response's own bottom-to-top order -- ``[]`` when the
    request carried no ``power`` block (``docs/cli/place-and-route.md``)."""
    power = envelope.get("power") or {}
    straps = power.get("straps")
    if not isinstance(straps, list):
        return []
    return [
        strap["layer"]
        for strap in straps
        if isinstance(strap, dict) and isinstance(strap.get("layer"), str)
    ]


def _pdn_branch_reason(
    by_kind: Mapping[str, dict[str, Any]], supply_spec: dict[str, Any]
) -> tuple[str | None, dict[str, Any]]:
    """T1 item 11's **PDN branch** (issue #2025) -- the extra conditions a
    cited `klt place-and-route` response brings with it. ``(reason, detail)``:
    ``reason`` is ``None`` when they all hold, else the one that does not;
    ``detail`` is :func:`route_verdict`'s skipped-rule report plus whatever
    names the failed condition.

    Four conditions, in the order a reader would debug them: the response
    itself must pass (a P&R run that errored proves nothing), per
    :func:`route_verdict`, so an ``ok_partial`` route passes only with every
    skipped rule resolved (issue #11758); it must report
    ``power.pdn: true`` (:data:`_REASON_NO_PDN`) with a
    ``power.tapcell_master`` named, or ``power.tapless: true`` for a library
    documented tapless (:data:`_REASON_NO_TAPCELL_MASTER`); every
    ``power.straps[].layer`` it reports must be covered by the ERC spec's own
    stackup, a ``--from-def`` part's by drawn GDS layer too
    (:data:`_REASON_SUPPLY_SPEC_INCOMPLETE` -- an ERC run that never
    looked at the layers the supply is routed on says nothing about the grid
    this response built); and the LVS half tightens: with a PDN in play the
    same report's ``power_connectivity.status`` must be ``"match"``, and
    ``"unchecked"`` does **not** satisfy item 11 even though it satisfies
    item 4.

    A ``--from-def`` response (issue #11569) is first tied to the layout the
    cited ``erc``/``lvs`` parts hashed, and last re-hashed, by
    :mod:`.signoff_power_delivery_routed_def`.
    """
    from .signoff_power_delivery import (
        _REASON_NO_TAPCELL_MASTER,
        _REASON_SUPPLY_SPEC_INCOMPLETE,
    )

    par, erc, lvs = (by_kind[kind] for kind in ("place-and-route", "erc", "lvs"))
    reason, extra = route_verdict(par, erc, by_kind.get("drc"))
    if reason is not None:
        return reason, extra
    refusal = _routed_def.routed_def_correspondence_refusal(par, erc, lvs, supply_spec)
    if refusal is not None:
        return refusal[0], {**extra, **refusal[1]}
    power = par["envelope"].get("power") or {}
    if power.get("pdn") is not True:
        return _REASON_NO_PDN, extra
    if not power.get("tapcell_master") and power.get("tapless") is not True:
        return _REASON_NO_TAPCELL_MASTER, extra
    layers, stackup = _strap_layers(par["envelope"]), supply_spec["stackup"]
    outside = _routed_def.stackup_refusal(par, layers, stackup)
    if outside is not None:
        return _REASON_SUPPLY_SPEC_INCOMPLETE, {**extra, **outside}
    power_connectivity = lvs["envelope"].get("power_connectivity") or {}
    if power_connectivity.get("status") != "match":
        return _REASON_LVS_SUPPLY_UNPROVEN, extra
    reason, detail = _routed_def.late_refusal(par, erc, supply_spec)
    return reason, {**extra, **detail}
