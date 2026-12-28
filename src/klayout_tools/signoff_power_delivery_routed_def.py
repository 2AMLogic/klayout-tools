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

- :func:`routed_def_correspondence_refusal`, read before any PDN fact. The
  part must name a GDS it was compared against, the comparison must have
  matched, and that GDS's content hash must be the layout hash **both** the
  cited ``erc`` and ``lvs`` parts pin (``provenance.input.content_hash``) --
  the same digests item 2's stream check reads. An ERC or LVS citation for a
  different stream, a DEF paired with an unrelated GDS, or a ``--from-def``
  run without ``--gds`` each refuse here, naming which.
- :func:`routed_def_drift_refusal`, read after the branch's own electrical
  reasons like every other late part-refusal. The DEF at ``from_def.
  def_path`` is re-hashed (resolved the way the `klt erc` spec document is:
  beside the evidence file first) and a DEF that *was* read and no longer
  matches its recorded hash is ``stale_evidence``. One that cannot be read
  from this grading context keeps the grade, exactly as an unverifiable
  layout does for a ``drc``/``lvs``/``erc`` citation (issues #9705, #10181).

A native ``place-and-route`` response (no ``from_def`` block) is untouched by
both. Stdlib plus the leaf resolvers only; nothing here imports the producer.
"""

from __future__ import annotations

from typing import Any

from ._digest import sha256_file
from ._report_verify import LIST_ITEM
from .signoff_store_pin import _companion_candidates
from .signoff_unmet_reasons import _REASON_STALE_EVIDENCE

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
    "the routed DEF no longer hashes to what the cited `--from-def` response "
    "measured: re-run `klt place-and-route --from-def <def> --gds <gds>` and "
    "cite the new response"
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


def routed_def_correspondence_refusal(
    par: dict[str, Any], erc: dict[str, Any], lvs: dict[str, Any]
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
        return None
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
        or not isinstance(facts["def_path"], str)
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
            },
            "hint": _MISMATCH_HINT,
        }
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
    return None


def routed_def_drift_refusal(
    par: dict[str, Any],
) -> tuple[str, dict[str, Any]] | None:
    """``(stale_evidence, detail)`` when the DEF a ``--from-def`` response
    measured was re-read from this grading context and no longer hashes to
    its recorded ``def_content_hash``; ``None`` when it matches, when nothing
    could be read (unverifiable keeps the grade), and for every native part.

    The path is resolved exactly like the `klt erc` spec document
    (:func:`~klayout_tools.signoff_store_pin._companion_candidates`: beside
    the evidence file first, then its checkout root, then the producing
    run's own directory), and a candidate that matches wins over one that
    does not, so a coincidentally same-named file can never turn a fresh
    citation stale."""
    from_def = _from_def_block(par["envelope"])
    if from_def is None:
        return None
    recorded = _hash(from_def.get("def_content_hash"))
    path = from_def.get("def_path")
    if recorded is None or not isinstance(path, str):
        return None
    read_any = False
    for candidate in _companion_candidates(path, par["spec"]):
        try:
            digest = sha256_file(candidate)
        except OSError:
            continue
        if digest is None:
            continue
        if f"sha256:{digest}" == recorded:
            return None
        read_any = True
    if not read_any:
        return None
    return _REASON_STALE_EVIDENCE, {
        "routed_def": {"def_path": path, "def_content_hash": recorded},
        "hint": _STALE_HINT,
    }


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
