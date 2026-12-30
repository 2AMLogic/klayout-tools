"""The ``klt erc`` report's ``provenance`` block, split out of
``klayout_tools.erc`` (which imports it back -- the same shape as
``erc_substrate``/``erc_disclosure``).

``provenance`` is the shared envelope block a committed report is
re-verified against, plus the verb-local keys that make every declaration
the run honoured auditable from the report alone.
"""

from __future__ import annotations

from typing import Any

from ._json_file import load_spec_json_with_digest
from ._provenance import build_provenance
from .decks import deck_source_path
from .erc_disclosure import floating_gate_provenance
from .erc_spec_digest import canonical_spec_hash
from .erc_substrate import SubstrateOutcome, substrate_provenance


def load_erc_spec(
    spec_path: str, error_cls: type[Exception]
) -> tuple[dict[str, Any], dict[str, str | None]]:
    """``(spec, pins)`` from **one** read of ``spec_path``: the document `klt
    erc` grades and the ``provenance.spec`` block pinning it. Reading the file
    again for the hash would pin whatever was saved during the run."""
    spec, digest = load_spec_json_with_digest(spec_path, error_cls)
    canonical = canonical_spec_hash(spec)
    return spec, {"content_hash": digest, "canonical_content_hash": canonical}


def build_erc_provenance(
    *,
    pdk: str | None,
    deck: str | None,
    file: str,
    spec_pins: dict[str, str | None],
    devices_applied: list[dict[str, Any]],
    net_exclusions: list[dict[str, Any]],
    fg_allowed: list[dict[str, Any]],
    fg_echo: list[dict[str, Any]],
    label_layers: list[dict[str, Any]],
    substrate_outcome: SubstrateOutcome,
) -> dict[str, Any]:
    """The ``klt erc`` report's ``provenance`` block: the shared envelope
    (:func:`klayout_tools._provenance.build_provenance`) plus the verb-local
    keys below, each carrying the *measured* effect of one kind of
    declaration so a run that suppressed a finding is distinguishable from
    one that bit.
    """
    # `provenance.pdk` (issue #1968): `--pdk` here selects a built-in
    # antenna-ratio limit table baked into `erc_antenna` (see
    # `_ANTENNA_LIMITS_BY_PDK`), not an installed PDK directory resolved via
    # `klayout_tools.pdk.find_pdk` the way `klt drc`/`klt extract`/`klt lvs`
    # populate `provenance.pdk` -- there is no `--pdk-root` for `klt erc` to
    # resolve against. So this builds the same `{variant, resolved_via,
    # version}` shape `build_provenance` expects by hand, with
    # `resolved_via: "built-in"` naming that distinction honestly rather
    # than fabricating a filesystem resolution that never happened.
    # `None` when `--pdk` was omitted, matching every other verb's
    # conditional `pdk`/`deck` population.
    provenance_pdk = (
        {"variant": pdk, "resolved_via": "built-in", "version": None}
        if pdk is not None
        else None
    )

    # `provenance.deck` (issue #2204): `--deck` names a curated extraction
    # deck (see `_resolve_deck`), so this is populated exactly the way every
    # other `--deck`-taking verb populates it (`deck_name`/`deck_path` -->
    # `build_provenance`'s own `deck_block`), unlike `provenance.pdk`
    # above, which is hand-built because `klt erc` resolves no filesystem
    # PDK at all. `None` when `--deck` was omitted, matching every other
    # verb's conditional `deck` population -- and `klt erc`'s own
    # byte-identical-when-unused guarantee for this feature.
    provenance = build_provenance(
        deck_name=deck,
        deck_path=deck_source_path(deck) if deck is not None else None,
        pdk=provenance_pdk,
        input_path=file,
    )

    # `provenance.spec` (issue #2036): `klt erc` is validated against *two*
    # inputs, not one -- the layout (`provenance.input`) and the stackup/
    # vias/nets/ties spec. An ERC verdict is only meaningful relative to the
    # declarations it was run against, so a report that pins the layout but
    # not the spec still can't be re-verified: the spec can be edited (a
    # dropped `ties` entry, a re-pointed `layer`) and a committed report goes
    # on asserting a verdict for declarations it never saw. Attached here
    # rather than via a second `build_provenance` parameter, following `klt
    # lvs`'s precedent (`environment.reference_sha256`, `lvs.py`) of keeping
    # a verb-specific second-input hash out of the shared helper's signature.
    # `content_hash` is `sha256:`-prefixed, so it reads identically to the
    # `provenance.input.content_hash` beside it.
    #
    # `canonical_content_hash` (issue #12244) is its comment-blind companion:
    # an edit to a `_comment` annotation moves the raw hash but not this one,
    # so `klt signoff` need not call the evidence stale over documentation.
    #
    # Both come from the one read that produced the spec this run graded
    # (:func:`load_erc_spec`).
    provenance["spec"] = spec_pins

    # `provenance.devices` (issue #2183): what the `devices[]` carve-out
    # actually removed from the connectivity graph this verdict was computed
    # on. A subtraction that changes which nets exist has to be visible in
    # the report -- otherwise two runs of the same layout, one with a
    # `devices[]` declaration and one without, disagree about
    # `erc.supply_short` with nothing in either payload to say why. Each
    # entry carries the *measured* `body_area_um2` -- the marker
    # intersected with its role's own conductor region (issue #2226), not
    # the marker layer's own area -- so a declaration that silently
    # subtracted nothing (wrong datatype, wrong `on` role, marker layer
    # absent from this stream) is distinguishable from one that bit. Always
    # present; `[]` when no `devices` were declared and no `--deck` was
    # selected.
    #
    # Issue #2204: when `--deck` selects a curated deck, every entry
    # (hand-declared and deck-detected alike) additionally carries
    # `"source"` (`"declared"` vs `"deck"`) and `"superseded_by"` (the
    # declared device name that pre-empted a deck-detected carve-out for the
    # same role, `None` otherwise) -- see `_deck_device_cuts`. Both keys are
    # omitted entirely when no `--deck` was given, so a caller who never
    # opts into this feature sees byte-identical `provenance.devices`
    # entries to before this issue.
    provenance["devices"] = devices_applied

    # `provenance.net_exclusions` (issue #2524): what each declared
    # `nets[].unlabelled_allowed_boxes` carve-out actually removed from the
    # unlabelled remainder `erc.unlabelled_conductor` is graded on. The same
    # auditability contract `provenance.devices` establishes one level down:
    # a declaration that *suppresses a finding* has to be readable from the
    # report, otherwise two runs of the same layout disagree about
    # `erc.unlabelled_conductor` with nothing in either payload to say why.
    # Each entry carries the *measured* effect (`excluded_islands` /
    # `excluded_area_um2`), so a box over empty space -- a mis-transcribed
    # coordinate, a fill region that moved -- is distinguishable from one
    # that bit, exactly as `provenance.devices[].body_area_um2 == 0.0` is.
    # Always present; `[]` when no declared net asked for one.
    provenance["net_exclusions"] = net_exclusions
    provenance.update(floating_gate_provenance(fg_allowed, fg_echo))  # issue #4820

    # `provenance.label_layers` (issue #2415): the measured effect of every
    # `stackup[].label_layer` declaration, in stackup order -- the same
    # auditability contract as `provenance.devices[].body_area_um2`. A
    # declared label layer carrying zero text otherwise reaches the JSON
    # only as `erc.unconnected_net` / `gates[].net: null`, which reads like
    # a real supply defect; its #2401 warning is stderr-only. Always
    # present; `[]` when no stackup role declares a `label_layer`.
    provenance["label_layers"] = label_layers
    provenance.update(substrate_provenance(substrate_outcome))  # issues #5342/#5343
    return provenance
