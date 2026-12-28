"""T1 item 11's gate for PDN evidence measured from a committed routed DEF
(issue #11569).

`klt place-and-route --from-def <routed.def> --gds <committed.gds>` answers
the one case a native `klt place-and-route` response cannot: an RTL-flow
digital block that a standalone OpenROAD script routed already has its routed
DEF, its merged GDS, a passing supply-ERC run and a matching gate-level LVS
with ``power_connectivity.status: "match"`` -- and must not re-route to
produce a PDN citation. Its response is a ``place-and-route`` envelope whose
``power`` block is *measured* from the DEF and whose ``from_def`` block names
the artifacts: the DEF (path and content hash) and, with ``--gds``, the GDS it
was shown to describe (``from_def.gds.matches_def``, an instance-by-instance
correspondence; ``place_and_route_def_evidence`` on the producer side).

Before reading the grid, the grader checks the artifact records, placement
and grid correspondence, layout hashes and tops against both ERC and LVS.
Each credited supply must have a verified strap and cut under its own name
or an alias. After the electrical checks, the grader rehashes readable
artifacts to detect drift. Unreadable files retain the recorded grade
(issues #9705, #10181).

A native ``place-and-route`` response (no ``from_def`` block) is untouched by
both. Stdlib plus the leaf resolvers only; nothing here imports the producer.
"""

from __future__ import annotations

import os
from typing import Any

from ._digest import normalize_sha256, sha256_file
from ._jsonnum import is_int
from ._report_verify import LIST_ITEM
from .pdk_root_token import host_pdk_roots, is_pdk_root_token, resolve_pdk_root_token
from .signoff_power_delivery_supply_pairing import _closed_over_tie_groups
from .signoff_store_pin import _checkout_root, _companion_candidates
from .signoff_unmet_reasons import _REASON_NO_PDN, _REASON_STALE_EVIDENCE

#: Issue #11569, item 11 only: the PDN evidence was measured from a routed
#: DEF that does **not** describe the GDS the cited ERC and LVS reports ran
#: on -- either the ``--from-def --gds`` comparison itself found the DEF's
#: placed components are not that GDS's instances (``detail.routed_def.
#: problem: "def_does_not_describe_gds"``, with unmatched placements under
#: ``def_only``/``gds_only``), or the GDS it did describe hashes to something
#: other than the layout the ``erc`` and/or ``lvs`` part pinned
#: (``"gds_is_not_the_cited_layout"``). Fix: re-run ``klt place-and-route
#: --from-def <def> --gds <gds>`` on the pair the ERC and LVS reports
#: actually hashed, or re-run those reports on the GDS the DEF describes.
REASON_DEF_GDS_MISMATCH = "def_gds_mismatch"

#: Issue #11569, item 11 only: the PDN evidence cannot be tied to any GDS.
#: A ``--from-def`` run without ``--gds`` measured the DEF but named no GDS
#: it describes (``"no_gds_compared"``), or a cited ``erc``/``lvs`` part pins
#: no layout hash to compare against (``"no_layout_hash"``, naming the
#: parts). Still ``unmet``: without the tie the facts describe a routing,
#: not the layout that was checked. Fix: cite a ``--gds`` run, and cite
#: ERC/LVS reports that record ``provenance.input.content_hash``.
REASON_DEF_GDS_UNVERIFIED = "def_gds_unverified"

#: ``detail.routed_def.problem`` values, one per independently-actionable
#: gap; see the two reason constants above.
_PROBLEM_NO_GDS = "no_gds_compared"
_PROBLEM_NOT_DESCRIBED = "def_does_not_describe_gds"
_PROBLEM_NO_LAYOUT_HASH = "no_layout_hash"
_PROBLEM_OTHER_LAYOUT = "gds_is_not_the_cited_layout"
_PROBLEM_NO_BLOCK = "no_from_def_block"
_PROBLEM_NO_TOP = "no_layout_top"
_PROBLEM_OTHER_TOP = "gds_cell_is_not_the_checked_top"

_MISMATCH_HINT = (
    "the PDN facts were measured from a routed DEF that does not describe the "
    "GDS the cited ERC and LVS reports hashed: re-run `klt place-and-route "
    "--from-def <def> --gds <gds>` on that pair, or re-run `klt erc`/`klt lvs` "
    "on the GDS the DEF describes, so every cited part names one layout"
)
_UNVERIFIED_HINT = (
    "the PDN facts name no GDS the cited ERC and LVS reports hashed: cite a "
    "`klt place-and-route --from-def <def> --gds <gds>` response, and ERC/LVS "
    "reports that record `provenance.input.content_hash`"
)
_STALE_HINT = (
    "the routed DEF or committed GDS no longer hashes to what the cited "
    "`--from-def` response recorded: re-run `klt place-and-route --from-def "
    "<def> --gds <gds>` and cite the new response"
)

#: The tier-report paths ``klt signoff --check`` drops from both diffs (the
#: ``REFERENCE_DRIFT_REPORT_PATHS`` precedent, issue #9684): the two *paths*
#: a ``routed_def`` block names, wherever a met citation, a grouped
#: ``citations[]`` entry or an unmet item's ``detail`` embeds one. A path is
#: where the artifact sat on the producing host, so comparing it would read
#: a report re-verified elsewhere as drifted; the content hashes beside it
#: stay compared, since they are the identity the verdict rests on.
ROUTED_DEF_REPORT_PATHS: frozenset[tuple[str, ...]] = frozenset(
    {
        (
            "items",
            LIST_ITEM,
            citation,
            *prefix,
            "power_delivery",
            "routed_def",
            field,
        )
        for citation, prefix in (
            ("citation", ()),
            ("citations", (LIST_ITEM,)),
        )
        for field in ("def_path", "gds_path")
    }
    | {
        ("items", LIST_ITEM, "detail", "routed_def", field)
        for field in ("def_path", "gds_path")
    }
)


def _from_def_block(envelope: dict[str, Any]) -> dict[str, Any] | None:
    """The ``from_def`` block of a ``--from-def`` ``place-and-route``
    response, else ``None`` -- the block is unique to that entry point, so
    its absence is a native response, which these gates leave alone."""
    block = envelope.get("from_def")
    return block if isinstance(block, dict) else None


def _gds_block(from_def: dict[str, Any]) -> dict[str, Any]:
    block = from_def.get("gds")
    return block if isinstance(block, dict) else {}


def _artifact_facts(from_def: dict[str, Any], gds: dict[str, Any]) -> dict[str, Any]:
    return {
        "def_path": from_def.get("def_path"),
        "def_content_hash": from_def.get("def_content_hash"),
        "gds_path": gds.get("path"),
        "gds_content_hash": gds.get("content_hash"),
    }


def _hash(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _is_recorded_path(value: Any) -> bool:
    """Accept only the path forms the producer writes, including redaction."""
    if isinstance(value, str):
        return bool(value.strip()) and "\0" not in value
    if not isinstance(value, dict) or "path" not in value:
        return False
    path = value["path"]
    if value.get("scope") == "external":
        return path is None
    return (
        value.get("scope") == "repo"
        and isinstance(path, str)
        and _is_recorded_path(path)
        and not os.path.isabs(path)
        and ".." not in path.split(os.sep)
    )


def _is_digest(value: Any) -> bool:
    return (
        isinstance(value, str)
        and value.startswith("sha256:")
        and normalize_sha256(value[7:]) is not None
    )


def _names(value: Any) -> bool:
    return isinstance(value, list) and all(
        isinstance(name, str) and name.strip() for name in value
    )


def _valid_net(net: Any) -> bool:
    return (
        isinstance(net, dict)
        and isinstance(net.get("name"), str)
        and bool(net["name"].strip())
        and all(
            is_int(net.get(field)) and net[field] >= 0
            for field in ("stripe_segments", "vias")
        )
    )


def _valid_straps(value: Any) -> bool:
    return isinstance(value, list) and all(
        isinstance(strap, dict)
        and isinstance(strap.get("layer"), str)
        and strap["layer"].strip()
        for strap in value
    )


def _measurement_error(power: dict[str, Any], gds: dict[str, Any]) -> str | None:
    """Validate the fields item 11 consumes before it reads any counts."""
    placed = power.get("placed")
    if not isinstance(placed, dict):
        return "power.placed"
    nets = placed.get("special_nets")
    if not isinstance(nets, list) or not all(_valid_net(net) for net in nets):
        return "power.placed.special_nets"
    if not _names(gds.get("verified_grid_nets")):
        return "from_def.gds.verified_grid_nets"
    if not isinstance(power.get("pdn"), bool):
        return "power.pdn"
    if power.get("pdn") and (
        power.get("evidence") != "def" or placed.get("evidence") != "def"
    ):
        return "power.placed.evidence"
    if power.get("pdn") and not _valid_straps(power.get("straps")):
        return "power.straps"
    return _tap_error(power, placed)


def _tap_error(power: dict[str, Any], placed: dict[str, Any]) -> str | None:
    if power.get("tapcell_master") is not None and not (
        isinstance(power["tapcell_master"], str)
        and power["tapcell_master"].strip()
        and is_int(placed.get("tapcells"))
        and placed["tapcells"] > 0
    ):
        return "power.placed.tapcells"
    return None


def _unverified(facts: dict[str, Any], field: str) -> tuple[str, dict[str, Any]]:
    return REASON_DEF_GDS_UNVERIFIED, {
        "routed_def": {**facts, "problem": f"invalid or missing {field}"},
        "hint": _UNVERIFIED_HINT,
    }


def _supplies_without_grid(
    power: dict[str, Any], verified: list[str], supply_spec: dict[str, Any]
) -> tuple[list[str], list[str]]:
    """``(uncovered, gridded)``: the ERC-declared supplies for which no
    special net of the measured DEF -- under the supply's own name or one it
    declares ``same_net_as`` -- carries both a stripe and a via, and the
    special nets that do."""
    gridded = {
        net["name"]
        for net in power["placed"]["special_nets"]
        if net["stripe_segments"] > 0 and net["vias"] > 0
    }.intersection(verified)
    uncovered = [
        name
        for name in supply_spec["supply_nets"]
        if not _closed_over_tie_groups({name}, supply_spec["same_net_as"]) & gridded
    ]
    return uncovered, sorted(gridded)


def _artifact_refusal(
    facts: dict[str, Any], gds: dict[str, Any]
) -> tuple[str, dict[str, Any]] | None:
    if not gds:
        return REASON_DEF_GDS_UNVERIFIED, {
            "routed_def": {**facts, "problem": _PROBLEM_NO_GDS},
            "hint": _UNVERIFIED_HINT,
        }
    for field in ("def_path", "gds_path"):
        if not _is_recorded_path(facts[field]):
            return _unverified(facts, field)
    for field in ("def_content_hash", "gds_content_hash"):
        if not _is_digest(facts[field]):
            return _unverified(facts, field)
    for field in ("def_only", "gds_only", "pdn_missing_layers"):
        if not _names(gds.get(field, [])):
            return _unverified(facts, f"from_def.gds.{field}")
    if not isinstance(gds.get("matches_def"), bool):
        return _unverified(facts, "from_def.gds.matches_def")
    if gds.get("matches_def") is not True:
        return REASON_DEF_GDS_MISMATCH, {
            "routed_def": {
                **facts,
                "problem": _PROBLEM_NOT_DESCRIBED,
                "def_only": list(gds.get("def_only") or []),
                "gds_only": list(gds.get("gds_only") or []),
                "pdn_missing_layers": list(gds.get("pdn_missing_layers") or []),
            },
            "hint": _MISMATCH_HINT,
        }
    return _matched_artifact_refusal(facts, gds)


def _matched_artifact_refusal(
    facts: dict[str, Any], gds: dict[str, Any]
) -> tuple[str, dict[str, Any]] | None:
    if any(gds.get(field) for field in ("def_only", "gds_only", "pdn_missing_layers")):
        return _unverified(facts, "from_def.gds.matches_def")
    counts = [gds.get("def_instances"), gds.get("gds_instances")]
    if (
        not all(is_int(count) and count > 0 for count in counts)
        or counts[0] != counts[1]
    ):
        return _unverified(facts, "from_def.gds instance counts")
    return None


def _checked_cell_refusal(
    facts: dict[str, Any],
    cell: str | None,
    erc: dict[str, Any],
    lvs: dict[str, Any],
) -> tuple[str, dict[str, Any]] | None:
    """Refuse unless the GDS cell the grid was compared in is the ``top`` both
    the cited ``erc`` and ``lvs`` reports checked: one file, and so one
    digest, can hold several."""
    tops = {
        "erc": _hash(erc["envelope"].get("top")),
        "lvs": _hash(lvs["envelope"].get("top")),
    }
    seen = {"gds_top_cell": cell, "cited_tops": tops}
    if cell is None or any(value is None for value in tops.values()):
        return REASON_DEF_GDS_UNVERIFIED, {
            "routed_def": {**facts, "problem": _PROBLEM_NO_TOP, **seen},
            "hint": _UNVERIFIED_HINT,
        }
    if any(value != cell for value in tops.values()):
        return REASON_DEF_GDS_MISMATCH, {
            "routed_def": {**facts, "problem": _PROBLEM_OTHER_TOP, **seen},
            "hint": _MISMATCH_HINT,
        }
    return None


def routed_def_correspondence_refusal(
    par: dict[str, Any],
    erc: dict[str, Any],
    lvs: dict[str, Any],
    supply_spec: dict[str, Any],
) -> tuple[str, dict[str, Any]] | None:
    """``(reason, detail)`` when a ``--from-def`` PDN part cannot be tied to
    the layout the cited ``erc`` and ``lvs`` parts ran on, else ``None``
    (which is also the answer for every native ``place-and-route`` part).

    ``layout_input_digest`` is imported in the body: ``signoff_details``
    imports this subsystem's parent, and ``signoff_layout_stream`` imports
    ``signoff_details``, so a module-level import would close a cycle."""
    from .signoff_layout_stream import layout_input_digest

    from_def = _from_def_block(par["envelope"])
    if from_def is None:
        if par["envelope"].get("stage_reached") != "merge":
            return None
        return REASON_DEF_GDS_UNVERIFIED, {
            "routed_def": {"problem": _PROBLEM_NO_BLOCK},
            "hint": _UNVERIFIED_HINT,
        }
    gds = _gds_block(from_def)
    facts = _artifact_facts(from_def, gds)
    refusal = _artifact_refusal(facts, gds)
    if refusal is not None:
        return refusal
    refusal = _checked_cell_refusal(facts, _hash(gds.get("top_cell")), erc, lvs)
    if refusal is not None:
        return refusal
    hashes = {
        "erc": layout_input_digest("erc", erc["envelope"]),
        "lvs": layout_input_digest("lvs", lvs["envelope"]),
    }
    if any(value is None for value in hashes.values()):
        return REASON_DEF_GDS_UNVERIFIED, {
            "routed_def": {
                **facts,
                "problem": _PROBLEM_NO_LAYOUT_HASH,
                "parts_without_layout_hash": [
                    kind for kind, value in hashes.items() if value is None
                ],
            },
            "hint": _UNVERIFIED_HINT,
        }
    if any(value != facts["gds_content_hash"] for value in hashes.values()):
        return REASON_DEF_GDS_MISMATCH, {
            "routed_def": {
                **facts,
                "problem": _PROBLEM_OTHER_LAYOUT,
                "cited_layout_hashes": hashes,
            },
            "hint": _MISMATCH_HINT,
        }
    power = par["envelope"]["power"]
    error = _measurement_error(power, gds)
    if error:
        return _unverified(facts, error)
    if power.get("pdn") is True:
        uncovered, gridded = _supplies_without_grid(
            power, gds["verified_grid_nets"], supply_spec
        )
        if uncovered:
            return _REASON_NO_PDN, {
                "supplies_without_grid": uncovered,
                "gridded_special_nets": gridded,
            }
    return None


def _artifact_candidates(value: Any, spec: dict[str, Any]) -> list[str]:
    """Where a recorded artifact path could be from this grading context;
    ``scope: "external"`` carries no path, so nothing. A ``$PDK_ROOT/`` token
    (the producer's ``portable_paths``) is placed on this host's install."""
    if isinstance(value, str):
        if is_pdk_root_token(value):
            return [resolve_pdk_root_token(value, host_pdk_roots(value))]
        return _companion_candidates(value, spec)
    if not isinstance(value, dict) or value.get("scope") != "repo":
        return []
    path, root = value.get("path"), _checkout_root(spec)
    if not isinstance(path, str) or root is None:
        return []
    return [os.path.join(root, path)]


def _drifted(value: Any, recorded: Any, spec: dict[str, Any]) -> bool:
    """Whether the artifact was read and no candidate matches ``recorded``."""
    if _hash(recorded) is None:
        return False
    read_any = False
    for candidate in _artifact_candidates(value, spec):
        try:
            digest = sha256_file(candidate)
        except OSError:
            continue
        if digest is None:
            continue
        if f"sha256:{digest}" == recorded:
            return False
        read_any = True
    return read_any


def routed_def_drift_refusal(
    par: dict[str, Any],
) -> tuple[str, dict[str, Any]] | None:
    """``(stale_evidence, detail)`` when the DEF or the committed GDS a
    ``--from-def`` response recorded was re-read from this grading context and
    no longer hashes to its recorded value; ``None`` when both match, when
    nothing could be read (unverifiable keeps the grade), and for every native
    part. ``detail.routed_def.problem`` names which changed.

    A string path is resolved exactly like the `klt erc` spec document
    (:func:`~klayout_tools.signoff_store_pin._companion_candidates`: beside
    the evidence file first, then its checkout root, then the producing
    run's own directory), and a candidate that matches wins over one that
    does not, so a coincidentally same-named file can never turn a fresh
    citation stale."""
    from_def = _from_def_block(par["envelope"])
    if from_def is None:
        return None
    facts = _artifact_facts(from_def, _gds_block(from_def))
    for artifact in ("def", "gds"):
        if _drifted(
            facts[f"{artifact}_path"], facts[f"{artifact}_content_hash"], par["spec"]
        ):
            return _REASON_STALE_EVIDENCE, {
                "routed_def": {**facts, "problem": f"{artifact}_changed"},
                "hint": _STALE_HINT,
            }
    return None


def pdn_part_citation_fields(par: dict[str, Any] | None) -> dict[str, Any]:
    """The ``citation.power_delivery`` fields read off item 11's cited
    ``place-and-route`` part, for a met item: ``{"tapless": True}`` when the
    part states ``power.tapless`` (issue #4199, so a ``null``
    ``tapcell_master`` reads as by-design), plus ``{"routed_def": {...}}``
    for a ``--from-def`` part (issue #11569) -- the DEF its PDN facts were
    measured from and the GDS they were tied to, by path and content hash,
    so the report of record identifies them without re-opening the envelope.
    ``{}`` with no P&R part cited.

    """
    if par is None:
        return {}
    fields: dict[str, Any] = {}
    if (par["envelope"].get("power") or {}).get("tapless") is True:
        fields["tapless"] = True
    from_def = _from_def_block(par["envelope"])
    if from_def is not None:
        fields["routed_def"] = _artifact_facts(from_def, _gds_block(from_def))
    return fields
