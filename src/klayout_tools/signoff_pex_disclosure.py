"""The cited ``klt pex`` envelope's own extraction disclosures for ``klt
signoff`` (issues #1983, #6559), split out of ``signoff.py`` for its
size-ratchet ceiling -- the ``signoff_yield_disclosure`` precedent: pure
functions over an envelope dict, importing nothing from the module they were
split out of, re-imported there by name so ``signoff.<name>`` keeps resolving.

Item 7 checks whether a passing runset leg carried parasitics and whether
the report declares a model-set mismatch (issue #10462). Its body-bias
and substrate-return disclosures travel with the citation, and -- since
issue #10244 -- so does the run's own ``digital_in_place`` statement, which
the entry-level ``require_digital_in_place`` opt-in can make load-bearing.
Since issue #10301 the opt-in may name the digital cell it expects and
refuses a quoted switching card that provably never switches; the entry's
own keys are read in :mod:`.signoff_digital_in_place`.
``_pex_schematic_inputs`` is the one reader of a ``pex`` envelope's
schematic-side content identities, moved here verbatim from ``signoff.py``
for its file-size ratchet in the same change and re-imported there by name.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from ._spice_voltage_source import (
    is_switching_source_card,
    static_waveform_reason,
    voltage_source_name,
)
from .pex_boundary_paths import boundary_paths, critical_net_reach


def _pex_body_bias_disclosure(
    kind: str, envelope: dict[str, Any]
) -> dict[str, Any] | None:
    """The cited `klt pex` envelope's own statement about whether the
    extracted netlist it re-simulated had a DC bias path for every device
    body (issue #1983) -- or ``None`` when there is nothing to quote.

    Quoted verbatim off the envelope, never re-derived: `klt pex` builds it
    from the extraction it drove itself (``docs/cli/pex.md`` ->
    ``body_bias``), which is the only place the information exists.

    ``None`` in exactly two cases, and they mean the same thing to a reader
    ("this artifact makes no body-bias statement"), never "the bodies were
    biased":

    - ``kind != "pex"``. No other envelope kind carries a ``body_bias``
      block. (`klt lvs`'s parallel ``body_verification`` block is surfaced
      separately, as ``detail.body_verification_status`` -- it answers a
      related but distinct question: whether the *compare* verified the body
      ties, not whether the *simulated* netlist had a bias path.)
    - The envelope has no ``body_bias`` key at all, or a non-object one:
      post-layout evidence committed before `klt pex` reported it.
      Back-compat is the whole reason this is ``None`` rather than a
      fabricated ``"biased"`` -- an old record must not read as a netlist
      that was checked and found clean.

    ``status == "not_assessed"`` (a ``--engine klayout-runset`` leg, issues
    #6559/#11088) carries ``null`` for both ``unbiased_device_count`` and
    ``unbiased_nets``: no verdict was reached for every body, so neither is a
    measured zero. Since #11088 a runset leg reports ``biased``/``unbiased``
    like any other when its netlist decides.

    ``unbiased_pmos_body_nets`` is deliberately **not** carried through: the
    per-device list can run to hundreds of entries on a real block, and a
    reader who needs it has the cited envelope. The count and the distinct
    net names are enough to tell a clean run from a compromised one and to
    find the devices in the source artifact.
    """
    if kind != "pex":
        return None
    body_bias = envelope.get("body_bias")
    if not isinstance(body_bias, dict):
        return None
    nets = body_bias.get("unbiased_nets")
    unbiased_nets: list[Any] | None = list(nets) if isinstance(nets, list) else []
    if body_bias.get("status") == "not_assessed":
        # `null`, not `[]`, for an undecidable leg (issues #6559/#11088): an
        # empty list reads as "looked, found no unbiased nets", the same
        # measured-clean claim `unbiased_device_count: null` refuses beside it.
        unbiased_nets = None
    return {
        "status": body_bias.get("status"),
        "unbiased_device_count": body_bias.get("unbiased_device_count"),
        "unbiased_nets": unbiased_nets,
    }


def _pex_engine_disclosure(
    kind: str, envelope: Mapping[str, Any]
) -> dict[str, Any] | None:
    """What the cited ``klt pex`` envelope says about *which extractor* built
    its extracted leg (issue #6559) -- or ``None`` when there is nothing to
    quote.

    ``klt pex --engine klayout-runset`` extracts a device-level netlist with
    **no parasitics** unless ``--deck`` attaches some (issue #6606), so its
    ``delta[]`` rows are, absent them, device-representation deltas, not
    parasitic ones: a passing report does not by itself earn T1 item 7's
    intent. The envelope says so in ``extraction.engine``/``parasitics_carried``/
    ``params_not_carried``; this quotes them verbatim, never re-deriving them,
    so a reader of the citation sees the caveat beside the verdict.

    Returns ``{"pex_extraction": {...}}`` -- already keyed, so a call site
    merges it with ``update(... or {})`` and adds no branch to its (complexity-
    ratcheted) builder.

    ``None`` in exactly two cases, both meaning "this artifact makes no
    engine statement", never "the extraction had parasitics": ``kind !=
    "pex"``, and an envelope whose ``extraction`` carries no ``engine`` key --
    every curated-deck run, and every record committed before the route
    existed, which therefore renders exactly as it did before.

    Grading policy for a parasitic-free leg is **refused** (issue #6606
    AC 4): :func:`parasitic_free_refusal` is the gate ``klt signoff``
    consults, rendering item 7 ``"unmet"``/``no_parasitics`` -- this
    function stays the disclosure half, quoted beside the verdict.
    """
    if kind != "pex":
        return None
    extraction = envelope.get("extraction")
    if not isinstance(extraction, dict) or not extraction.get("engine"):
        return None
    uncarried = extraction.get("params_not_carried")
    corr = extraction.get("net_correspondence")
    substrate = corr.get("substrate_return") if isinstance(corr, dict) else None
    return {
        "pex_extraction": {
            **({"substrate_return": substrate} if isinstance(substrate, dict) else {}),
            "engine": extraction.get("engine"),
            "parasitics_carried": extraction.get("parasitics_carried"),
            "params_not_carried": (
                dict(uncarried) if isinstance(uncarried, dict) else {}
            ),
        }
    }


def parasitic_free_refusal(envelope: Mapping[str, Any]) -> str | None:
    """The item-7 refusal reason for a pex envelope whose own extraction
    disclosure says the extracted leg carried no parasitics (issue #6606
    AC 4) -- ``"no_parasitics"``, or ``None`` when the leg carries them (or
    makes no engine statement, which every curated-deck run does not).

    Purely a read of the envelope's own ``extraction`` block, quoted from
    the ``klt pex`` run that wrote it, never re-derived: a plain
    ``--engine klayout-runset`` leg discloses ``parasitics_carried: false``
    (its ``delta[]`` rows are device-representation deltas), while a merged
    leg (``--deck <curated>``) flips the field to ``true`` exactly when the
    net correspondence attached at least one parasitic card. An envelope
    with no ``extraction.engine`` (every curated-deck run, and every record
    predating the route) carries parasitics by construction and is never
    refused here."""
    extraction = envelope.get("extraction")
    if not isinstance(extraction, dict) or not extraction.get("engine"):
        return None
    if extraction.get("parasitics_carried") is False:
        return "no_parasitics"
    return None


#: The item-7 refusal of a cited ``klt pex`` report that says ``pass`` beside
#: a ``model_set`` ``model_mismatch`` (issue #10462). Distinct from
#: ``no_parasitics`` and :data:`REASON_DIGITAL_NOT_IN_PLACE` per issue #826's
#: rule that the report name exactly what is missing: the two legs
#: instantiated different device models, so every ``delta[]`` row compared
#: two different circuits rather than a parasitic effect. The remedy is
#: re-running ``klt pex`` with the same models on both legs.
REASON_MODEL_SET_MISMATCH = "model_set_mismatch"

#: ``detail.hint`` beside that refusal -- the remedy names a flag combination
#: and a producer grading a reader cannot be expected to infer.
HINT_MODEL_SET_MISMATCH = (
    "the cited report's `model_mismatch` says its two legs instantiate "
    "different device models (`kind: model_set`), so `delta[]` compared two "
    "circuits, not a parasitic effect; re-run `klt pex` with the same models "
    "on both legs -- `--flatten-schematic` for a hierarchical reference -- "
    "under a klt that reports a `model_set` mismatch as `not_checked` (#9443)"
)


def model_set_refusal(envelope: Mapping[str, Any]) -> str | None:
    """The item-7 refusal reason for a pex envelope whose own
    ``model_mismatch`` block names a ``model_set`` divergence (issue #10462)
    -- :data:`REASON_MODEL_SET_MISMATCH`, or ``None`` when it does not.

    Purely a read of the block ``klt pex`` wrote (``docs/cli/pex.md`` ->
    ``model_mismatch``), never re-derived. Since #9443 the producer reports
    such a run ``status: "not_checked"`` itself, which item 7 already
    refuses as ``check_failed``; a report written before that grading says
    ``pass`` beside the same finding, with no ``warnings[]`` entry, and this
    gate is what stops that ``pass`` from satisfying the item.

    Only an object whose ``kind`` is the literal ``"model_set"`` refuses. A
    ``count_only`` finding is the disclosed finger/multiplier decomposition
    and grades on its measurements, and ``null``, an absent key or a block of
    any other shape makes no statement -- all grade exactly as before.
    """
    mismatch = envelope.get("model_mismatch")
    if isinstance(mismatch, Mapping) and mismatch.get("kind") == "model_set":
        return REASON_MODEL_SET_MISMATCH
    return None


def pex_leg_refusal(envelope: Mapping[str, Any]) -> str | None:
    """The first item-7 refusal the cited ``klt pex`` report's own blocks
    state about the comparison it ran, in the order :func:`_kind_gated_check`
    applies them: ``no_parasitics`` for a leg that carried none (issue #6606
    AC 4, :func:`parasitic_free_refusal`), then
    :data:`REASON_MODEL_SET_MISMATCH` for one over two different device
    models (issue #10462, :func:`model_set_refusal`) -- or ``None`` when the
    report states neither, which every comparable curated run does not."""
    return parasitic_free_refusal(envelope) or model_set_refusal(envelope)


def _pex_schematic_inputs(envelope: Mapping[str, Any]) -> list[tuple[str, Any, Any]]:
    """``(role, path_value, recorded_digest)`` for every schematic-side
    content identity a ``klt pex`` envelope records (issue #2875): per
    testbench the request JSON, its simulation body and the schematic DUT,
    plus the run's ``reference_netlist``. A digest the envelope does not
    carry (every pre-#2875 envelope) yields no entry -- legacy envelopes keep
    their layout-only verification, visibly lacking this one."""
    found: list[tuple[str, Any, Any]] = []
    testbenches = envelope.get("testbenches")
    if isinstance(testbenches, list):
        for index, entry in enumerate(testbenches):
            if not isinstance(entry, Mapping):
                continue
            for role, path_key in (
                ("request", "request"),
                ("netlist", "netlist"),
                ("schematic_netlist", "schematic_netlist"),
            ):
                digest = entry.get(f"{path_key}_sha256")
                if isinstance(digest, str) and digest:
                    found.append(
                        (f"testbenches[{index}].{role}", entry.get(path_key), digest)
                    )
    digest = envelope.get("reference_netlist_sha256")
    if isinstance(digest, str) and digest:
        found.append(("reference_netlist", envelope.get("reference_netlist"), digest))
    return found


#: The evidence-entry key of the ``require_digital_in_place`` opt-in (issue
#: #10244): a real ``bool`` when present. A non-boolean value makes the entry
#: malformed (``invalid_evidence``) rather than silently reading as off --
#: an opt-in requirement must never fail open.
DIGITAL_IN_PLACE_OPTION = "require_digital_in_place"

#: The evidence-entry key naming the digital cell the opt-in expects (issue
#: #10301): optional, a non-blank string beside the opt-in when present
#: (:func:`.signoff_digital_in_place.digital_in_place_options`).
DIGITAL_IN_PLACE_CELL_OPTION = "digital_in_place_cell"

#: The item-7 refusal of that opt-in: a cited ``klt pex`` report that makes
#: no digital-in-place statement, one too malformed to stand as the claim,
#: or one declaring another cell than the entry names (issue #10301).
#: Distinct from ``no_parasitics`` and ``not_post_layout`` per issue
#: #826's rule that the report name exactly what is missing: the remedy is
#: "re-run ``klt pex --digital-in-place`` on the enclosing top".
REASON_DIGITAL_NOT_IN_PLACE = "digital_not_in_place"

#: ``detail.hint`` beside that refusal -- the remedy is a flag combination
#: a reader cannot be expected to guess from the reason alone.
HINT_DIGITAL_IN_PLACE = (
    "cite a `klt pex` run that declared --digital-in-place CELL "
    "--digital-switch-source NAME on the enclosing --top, or drop "
    "require_digital_in_place from this entry"
)

#: The only ``stimulus.verification`` `klt pex` writes (its
#: ``STIMULUS_VERIFICATION``): the cards were checked, nothing was observed.
_STIMULUS_VERIFICATION = "source_cards_only"


def _placement_ok(block: Mapping[str, Any], envelope: Mapping[str, Any]) -> bool:
    """A named cell, placed at least once under the top this run extracted."""
    cell, count, top = (block.get(k) for k in ("cell", "instance_count", "top"))
    extraction = envelope.get("extraction")
    return (
        isinstance(cell, str)
        and bool(cell.strip())
        and cell != top
        and type(count) is int
        and count >= 1
        and isinstance(top, str)
        and bool(top)
        and isinstance(extraction, dict)
        and top == extraction.get("top")
    )


def _cards_ok(cards: object, names: set[str], benches: list) -> bool:
    """Exactly one matching V card per (zero-based testbench index, declared name)."""
    if not isinstance(cards, list) or len(cards) != len(names) * len(benches):
        return False
    seen: set[tuple[int, str]] = set()
    for entry in cards:
        if not isinstance(entry, dict):
            return False
        index, name, card = (entry.get(key) for key in ("testbench", "source", "card"))
        if type(index) is not int or not 0 <= index < len(benches):
            return False
        if not isinstance(name, str) or name not in names:
            return False
        if not isinstance(card, str) or not _card_switches(entry, card, name):
            return False
        seen.add((index, name))
    return len(seen) == len(cards)


def _card_switches(entry: Mapping[str, Any], card: str, name: str) -> bool:
    """A ``PULSE``/``PWL`` card that is not provably static (issue #10301).

    The level checks need nothing but the card, so they reach every report,
    whenever it was written. The first-edge check needs the transient stop
    time the run compared it with, which ``klt pex`` writes beside the card
    as ``tran_stop_s`` since #10301: ``null`` when the request stated none,
    and absent from a report written before then, whose delay therefore
    cannot be re-checked here and grades as it did. A present value that is
    not a positive finite number is one ``klt pex`` could not have written.
    """
    stop = entry.get("tran_stop_s")
    if stop is not None and not (
        type(stop) in (int, float) and math.isfinite(stop) and stop > 0
    ):
        return False
    return is_switching_source_card(card, name) and (
        static_waveform_reason(card, name, stop) is None
    )


def _stimulus_ok(stimulus: object, envelope: Mapping[str, Any]) -> bool:
    """The checked switching cards cover the run's testbenches and extracted leg."""
    benches = envelope.get("testbenches")
    if not isinstance(stimulus, dict) or not isinstance(benches, list) or not benches:
        return False
    sources = stimulus.get("sources")
    if not isinstance(sources, list) or not all(
        isinstance(name, str) and name.strip() for name in sources
    ):
        return False
    legs = stimulus.get("legs")
    if legs == ["schematic", "extracted", "device-only"]:
        if not isinstance(envelope.get("device_only_netlist"), dict):
            return False
    elif legs != ["schematic", "extracted"]:
        return False
    names = {voltage_source_name(name) for name in sources}
    return (
        bool(names)
        and len(names) == len(sources)
        and all(_both_sides_reported(bench) for bench in benches)
        and "planned_legs" not in stimulus
        and stimulus.get("verification") == _STIMULUS_VERIFICATION
        and _cards_ok(stimulus.get("cards"), set(sources), benches)
    )


def _both_sides_reported(bench: object) -> bool:
    sides = bench.get("sides") if isinstance(bench, dict) else None
    return isinstance(sides, dict) and all(
        isinstance(sides.get(leg), dict) for leg in ("schematic", "extracted")
    )


def _reported_reach(extraction: Mapping[str, Any]) -> tuple[bool, bool] | None:
    """Use the per-net RC models of the emitted networks, including star fallbacks."""
    names = extraction.get("critical_nets")
    integrity = extraction.get("parasitic_integrity")
    nets = integrity.get("nets") if isinstance(integrity, dict) else None
    if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
        return None
    if not isinstance(nets, list) or not all(
        isinstance(n, dict) and isinstance(n.get("net"), str) for n in nets
    ):
        return None
    return critical_net_reach(names, nets)


def _boundary_paths_ok(paths: object, extraction: Mapping[str, Any]) -> bool:
    """Check the quoted scope, tie and reach against the extraction in this report."""
    if not isinstance(paths, dict):
        return False
    coupling = paths.get("inter_block_coupling")
    lateral = coupling.get("lateral") if isinstance(coupling, dict) else None
    reach = _reported_reach(extraction)
    if reach is None or type(lateral) is not bool:
        return False
    matched, ladder = reach
    if (lateral and not matched) or (
        ladder and extraction.get("distributed_rc") is not True
    ):
        return False
    tie = extraction.get("substrate_dc_tie")
    if tie is not None and not isinstance(tie, dict):
        return False
    # PEX adds reference_node to the extraction summary only.
    expected = boundary_paths(
        lateral_coupling=lateral,
        distributed_rc=ladder,
        substrate_dc_tie={k: v for k, v in tie.items() if k != "reference_node"}
        if tie
        else None,
    )
    return paths.keys() == expected.keys() and all(
        _path_matches(paths[name], fields) for name, fields in expected.items()
    )


def _path_matches(path: object, fields: Mapping[str, Any]) -> bool:
    if not isinstance(path, dict):
        return False
    # Python equates False with 0; the evidence fields have JSON types.
    return all(
        key in path and type(path[key]) is type(value) and path[key] == value
        for key, value in fields.items()
    )


def digital_in_place_block(envelope: Mapping[str, Any]) -> dict[str, Any] | None:
    """The cited ``klt pex`` envelope's ``digital_in_place`` block when it
    can stand as a digital-in-place claim (issue #10244), else ``None``.

    This checks the reported fields and agreement with the enclosing extraction
    and testbench summaries. Placement counts and source cards come from the
    cited report. Signoff does not repeat the extraction or simulation.
    """
    block = envelope.get("digital_in_place")
    if not (
        isinstance(block, dict)
        and _placement_ok(block, envelope)
        and _stimulus_ok(block.get("stimulus"), envelope)
        and _boundary_paths_ok(block.get("boundary_paths"), envelope["extraction"])
    ):
        return None
    return block


def _pex_digital_in_place_disclosure(
    kind: str, envelope: Mapping[str, Any]
) -> dict[str, Any]:
    """``{"digital_in_place": {...}}`` -- the cited ``klt pex`` envelope's
    own statement that its extraction had the digital block placed and
    switching (issue #10244) -- or ``{}`` when it makes none.

    Already keyed, so a call site merges it with ``update(...)`` and adds no
    branch to its (complexity-ratcheted) builder. Quoted verbatim off the
    envelope, as ``body_bias`` and ``pex_extraction`` are: the cell, its
    instance count, the switching cards, the legs they ran on, and the
    modelled / not-modelled entry per boundary path, so a reader of an
    item-7 citation sees that the substrate path is **not** modelled beside
    the verdict. ``{}`` for any other kind, and for a ``pex`` envelope
    committed before ``klt pex`` could declare it -- an absent key means
    "this artifact makes no digital-in-place statement", never "the digital
    block was in place"."""
    if kind != "pex":
        return {}
    block = envelope.get("digital_in_place")
    return {"digital_in_place": block} if isinstance(block, dict) else {}


def digital_in_place_refusal(
    spec: Mapping[str, Any], envelope: Mapping[str, Any]
) -> str | None:
    """The item-7 refusal reason when the entry opted into
    ``require_digital_in_place`` and the cited ``klt pex`` envelope cannot
    stand as a digital-in-place claim (issue #10244) -- else ``None``.

    ``None`` when the entry did not opt in (every manifest that predates the
    option, which therefore grades exactly as before) and when the envelope
    carries a well-formed ``digital_in_place`` block
    (:func:`digital_in_place_block`) declaring the cell the entry names, if
    it names one (issue #10301: ``klt pex`` accepts any cell placed under
    the top, the analog one included, so only the manifest can say which
    cell is the digital block). Otherwise
    :data:`REASON_DIGITAL_NOT_IN_PLACE`: a ``klt pex`` of the analog cell
    alone is a complete, honest result for the block *without its
    neighbour*, and the opt-in is how a manifest says that is not the claim
    it is making. The caller orders it after the parasitics and model-set
    gates, so a leg with no parasitics keeps ``no_parasitics`` and one over
    two different device models keeps ``model_set_mismatch``.
    """
    if spec.get(DIGITAL_IN_PLACE_OPTION) is not True:
        return None
    block = digital_in_place_block(envelope)
    expected = spec.get(DIGITAL_IN_PLACE_CELL_OPTION)
    if block is None or (expected is not None and block["cell"] != expected):
        return REASON_DIGITAL_NOT_IN_PLACE
    return None
