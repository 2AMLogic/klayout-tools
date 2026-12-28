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

A recorded DEF hash alone would not tie those PDN facts to the GDS the cited
ERC and LVS reports ran on, so this module is the item's strictness kept for
that evidence form, in two steps applied inside the item's PDN branch:

- :func:`routed_def_correspondence_refusal`, read before any PDN fact. A
  ``stage_reached: "merge"`` part must carry its ``from_def`` block, name a
  GDS it was compared against, and the comparison must have matched; the cell
  compared must be the ``top`` both the cited ``erc`` and ``lvs`` parts
  checked, every ERC-declared supply must have a measured grid, and that
  GDS's content hash must be the layout hash **both** the
  cited ``erc`` and ``lvs`` parts pin (``provenance.input.content_hash``) --
  the same digests item 2's stream check reads. An ERC or LVS citation for a
  different stream, a DEF paired with an unrelated GDS, or a ``--from-def``
  run without ``--gds`` each refuse here, naming which.
- :func:`routed_def_drift_refusal`, read after the branch's own electrical
  reasons like every other late part-refusal. The DEF at ``from_def.
  def_path`` and the GDS at ``from_def.gds.path`` are re-hashed (resolved the
  way the `klt erc` spec document is: beside the evidence file first; a
  ``portable_paths`` ``{path, scope: "repo"}`` value against the checkout
  root) and a file that *was* read and no longer matches its recorded hash is
  ``stale_evidence``. One that cannot be read
  from this grading context keeps the grade, exactly as an unverifiable
  layout does for a ``drc``/``lvs``/``erc`` citation (issues #9705, #10181).

A native ``place-and-route`` response (no ``from_def`` block) is untouched by
both. Stdlib plus the leaf resolvers only; nothing here imports the producer.
"""

from __future__ import annotations

import os
from typing import Any

from ._digest import sha256_file
from ._report_verify import LIST_ITEM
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


def _hash(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _is_recorded_path(value: Any) -> bool:
    """A path as a response records it: a string, or the ``{path, scope}``
    object ``request.portable_paths`` writes."""
    return isinstance(value, str) or (isinstance(value, dict) and "scope" in value)


def _supplies_without_grid(
    par: dict[str, Any], supply_spec: dict[str, Any]
) -> tuple[list[str], list[str]]:
    """``(uncovered, gridded)``: the ERC-declared supplies for which no
    special net of the measured DEF -- under the supply's own name or one it
    declares ``same_net_as`` -- carries both a stripe and a via, and the
    special nets that do."""
    placed = (par["envelope"].get("power") or {}).get("placed") or {}
    gridded = {
        net.get("name")
        for net in placed.get("special_nets") or []
        if isinstance(net, dict)
        and (net.get("stripe_segments") or 0) > 0
        and (net.get("vias") or 0) > 0
    }
    uncovered = [
        name
        for name in supply_spec["supply_nets"]
        if not _closed_over_tie_groups({name}, supply_spec["same_net_as"]) & gridded
    ]
    return uncovered, sorted(str(name) for name in gridded)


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
    gds: dict[str, Any] = (
        from_def["gds"] if isinstance(from_def.get("gds"), dict) else {}
    )
    gds_hash = _hash(gds.get("content_hash"))
    facts = {
        "def_path": from_def.get("def_path"),
        "def_content_hash": from_def.get("def_content_hash"),
        "gds_path": gds.get("path"),
        "gds_content_hash": gds_hash,
    }
    if (
        gds_hash is None
        or not _is_recorded_path(facts["def_path"])
        or _hash(facts["def_content_hash"]) is None
    ):
        return REASON_DEF_GDS_UNVERIFIED, {
            "routed_def": {**facts, "problem": _PROBLEM_NO_GDS},
            "hint": _UNVERIFIED_HINT,
        }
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
    if any(value != gds_hash for value in hashes.values()):
        return REASON_DEF_GDS_MISMATCH, {
            "routed_def": {
                **facts,
                "problem": _PROBLEM_OTHER_LAYOUT,
                "cited_layout_hashes": hashes,
            },
            "hint": _MISMATCH_HINT,
        }
    if (par["envelope"].get("power") or {}).get("pdn") is True:
        uncovered, gridded = _supplies_without_grid(par, supply_spec)
        if uncovered:
            return _REASON_NO_PDN, {
                "supplies_without_grid": uncovered,
                "gridded_special_nets": gridded,
            }
    return None


def _artifact_candidates(value: Any, spec: dict[str, Any]) -> list[str]:
    """Where a recorded artifact path could be from this grading context;
    ``scope: "external"`` carries no path, so nothing."""
    if isinstance(value, str):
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
    gds: dict[str, Any] = (
        from_def["gds"] if isinstance(from_def.get("gds"), dict) else {}
    )
    facts = {
        "def_path": from_def.get("def_path"),
        "def_content_hash": from_def.get("def_content_hash"),
        "gds_path": gds.get("path"),
        "gds_content_hash": gds.get("content_hash"),
    }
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

    ``_par_tapless_field`` moved here unchanged, for the parent module's
    file-size ratchet."""
    if par is None:
        return {}
    fields: dict[str, Any] = {}
    if (par["envelope"].get("power") or {}).get("tapless") is True:
        fields["tapless"] = True
    from_def = _from_def_block(par["envelope"])
    if from_def is not None:
        gds: dict[str, Any] = (
            from_def["gds"] if isinstance(from_def.get("gds"), dict) else {}
        )
        fields["routed_def"] = {
            "def_path": from_def.get("def_path"),
            "def_content_hash": from_def.get("def_content_hash"),
            "gds_path": gds.get("path"),
            "gds_content_hash": gds.get("content_hash"),
        }
    return fields
