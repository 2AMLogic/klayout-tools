"""Structural classification and typed validation of ``klt`` evidence envelopes.

:func:`_classify` detects an ingested envelope's kind from its own structural
shape (:data:`_STRUCTURAL_KINDS`), and :func:`_validate_envelope` then checks
the matched envelope against that kind's declared shape in
:mod:`.signoff_envelopes` (issue #2033). ``klt signoff --manifest`` grading
(:mod:`.signoff`) and the attestation path (:mod:`.signoff_attest_item8`)
both import them from here, so the two agree on what "evidence" is without
the attestation leaf importing the orchestrator (issue #8165, continuing the
#2313 / #2839 / #7371 decomposition). A leaf: stdlib plus the pure-declaration
and vocabulary siblings only; no JSON contract of its own. A new recognised
kind is one entry in :data:`_STRUCTURAL_KINDS`, not another branch.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from functools import cache
from typing import Any, NoReturn, get_args, get_origin, get_type_hints

from .signoff_base import (
    RECORDS_ENVELOPE_KIND,
    EnvelopeVersionSkewError,
    SignoffError,
)
from .signoff_envelopes import _ENVELOPE_SHAPES, _SCALAR_CHECKS, _UNION_ORIGINS
from .signoff_sta_geometry import sta_timing_shape
from .signoff_unmet_reasons import (
    _REASON_ENVELOPE_VERSION_SKEW,
    _REASON_UNRECOGNIZED_ENVELOPE,
)

# --------------------------------------------------------------------------- #
# Typed-shape validation (issue #2033)
# --------------------------------------------------------------------------- #


@cache
def _shape_hints(kind: str) -> dict[str, Any]:
    """Resolved annotations for ``kind``'s :data:`_ENVELOPE_SHAPES` entry.

    Resolved rather than read raw off ``__annotations__`` because
    ``signoff_envelopes.py`` (where the shapes are declared) uses
    ``from __future__ import annotations``, so every annotation there is a
    *string* until :func:`typing.get_type_hints` evaluates it.
    Cached because the result is immutable per kind and this runs once per
    ingested envelope.
    """
    return get_type_hints(_ENVELOPE_SHAPES[kind])


def _matches_declared_type(annotation: Any, value: Any) -> bool:
    """Whether ``value`` satisfies ``annotation`` -- the runtime half of a
    declaration that is otherwise erased.

    Deliberately shallow: containers are checked for their own type only
    (``list[Any]`` means "a list", not "a list whose entries were also
    validated"). Element-level validation is each producing verb's own
    responsibility, and claiming it here would overstate what this boundary
    proves. ``Any`` means "required to be present, unconstrained in shape"
    -- used where a field's own value shape is genuinely polymorphic across
    committed evidence (see ``_PexRequired.reference_netlist``).
    """
    if annotation is Any:
        return True
    origin = get_origin(annotation)
    if origin in _UNION_ORIGINS:
        return any(_matches_declared_type(arg, value) for arg in get_args(annotation))
    check = _SCALAR_CHECKS.get(annotation)
    if check is not None:
        return check(value)
    return isinstance(value, origin or annotation)


def _type_label(annotation: Any) -> str:
    """A short, human-readable rendering of ``annotation`` for an error
    message (``dict[str, Any] | None`` rather than a ``typing``-qualified
    repr)."""
    return (
        str(annotation).replace("typing.", "").replace("<class '", "").replace("'>", "")
    )


def _validate_envelope(
    kind: str,
    envelope: Mapping[str, Any],
    source: str,
    sta_fields: frozenset[str] = frozenset(),
) -> None:
    """Validate an envelope :func:`_classify` has already matched to ``kind``
    against that kind's declared shape (:data:`_ENVELOPE_SHAPES`), raising
    :class:`SignoffError` if it does not (issue #2033).

    Required fields must be present and have their declared type. Manifest
    grading validates its own STA fields so the refusal can report their
    original values. Optional fields are checked by their readers.
    """
    hints = _shape_hints(kind)
    required = _ENVELOPE_SHAPES[kind].__required_keys__
    for field in sorted(required - sta_fields if kind == "sta" else required):
        if field not in envelope:
            raise SignoffError(
                f"envelope '{source}' matches the klt {kind} shape but is "
                f"missing required field '{field}' -- a malformed or "
                "incomplete envelope is rejected rather than graded (see "
                "docs/cli/signoff.md)"
            )
        value = envelope[field]
        if not _matches_declared_type(hints[field], value):
            raise SignoffError(
                f"envelope '{source}' matches the klt {kind} shape but its "
                f"required field '{field}' is {type(value).__name__}, expected "
                f"{_type_label(hints[field])} -- a malformed envelope is "
                "rejected rather than graded (see docs/cli/signoff.md)"
            )


# --------------------------------------------------------------------------- #
# Kind recognition (issue #2198 near-miss refusal, one predicate per kind)
# --------------------------------------------------------------------------- #

#: The kinds :func:`_classify` recognises by a **pair** of markers -- a
#: primary marker that is unique to one verb's response, plus a shape
#: discriminator that was added to that response later. One entry per such
#: kind: ``(kind, primary field, the discriminators any one of which
#: completes the match)``.
#:
#: An envelope carrying the primary marker but none of the discriminators is
#: still refused (it is *not* graded as evidence of that kind -- the whole
#: point of pairing the markers), but it is refused as
#: :class:`EnvelopeVersionSkewError` /
#: :data:`_REASON_ENVELOPE_VERSION_SKEW` rather than as a generic
#: unrecognised shape, because that is overwhelmingly what it is: a
#: well-formed response from a `klt` that predates the discriminator.
#:
#: ``sta`` is the only such kind today. Its primary marker,
#: ``geometry_source``, shipped with the verb (#1959); its ``timing_status``
#: discriminator is additive (#1865/#1915), so every `klt sta` response
#: committed before that -- valid output from an already-stable verb -- has
#: exactly this shape. A kind whose markers are *both* original (e.g.
#: ``place-and-route``'s ``stage_reached``+``power``) has no version-skew
#: shape and belongs nowhere in this table: it is matched by its own entry
#: in :data:`_STRUCTURAL_KINDS` long before the near-miss check runs.
_NEAR_MISS_MARKERS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("sta", "geometry_source", ("timing_status", "corners")),
)


def _raise_unclassified(envelope: Mapping[str, Any], source: str) -> NoReturn:
    """Refuse an envelope no kind's full marker set matched, as either
    version skew or an unrecognised shape (issue #2198).

    Called by :func:`_classify` only once every entry of
    :data:`_STRUCTURAL_KINDS` and the strict-STA fallback have declined, so
    a response that legitimately classifies as some *other* kind can never be
    reported as a near-miss. Separate from :func:`_classify` so that near-miss
    detection does not add a branch to it.
    """
    for kind, primary_field, discriminators in _NEAR_MISS_MARKERS:
        if isinstance(envelope.get(primary_field), str):
            missing = ", ".join(f"'{field}'" for field in discriminators)
            raise EnvelopeVersionSkewError(
                f"envelope '{source}' carries klt {kind}'s "
                f"'{primary_field}' marker but none of the fields that "
                f"identify its shape ({missing}) -- it looks like a klt "
                f"{kind} response written before those fields existed, so "
                f"it is refused rather than graded as {kind} evidence. "
                "Re-run the check with the current klt to produce a "
                "gradeable envelope (see docs/cli/signoff.md).",
                kind=kind,
                primary_field=primary_field,
                missing_fields=discriminators,
            )

    raise SignoffError(
        f"envelope '{source}' has an unrecognized shape (schema_version="
        f"{envelope.get('schema_version')!r}): not a klt drc/lvs/extract/sim/"
        "yield/pex/power/sta/functional-verification/erc/place-and-route/"
        "socket-check/seam-check/lef-abstract/synthesize success or error "
        'envelope, and not a generic evidence envelope ("kind": "generic") '
        "either -- klt signoff aggregates those fifteen "
        "verbs' output plus opt-in generic evidence today (see "
        "docs/cli/signoff.md)"
    )


def _classify_failure_reason(error: SignoffError) -> str:
    """The ``_REASON_*`` value a :func:`_classify` refusal renders as in
    ``--manifest`` grading (issue #2198): version skew is reported
    distinguishably from a genuinely unrecognised envelope, since the remedy
    ("re-run under a newer klt") is not the same."""
    if isinstance(error, EnvelopeVersionSkewError):
        return _REASON_ENVELOPE_VERSION_SKEW
    return _REASON_UNRECOGNIZED_ENVELOPE


def _is_seam_check_shape(envelope: Mapping[str, Any]) -> bool:
    # `klt seam-check` (issue #4189; docs/cli/seam-check.md): `tiling` and
    # `bands_um` are always emitted (null when that assertion was not
    # requested) beside the `violations` list, by no other verb. Opt-in
    # evidence -- see `_ITEMS_ACCEPTING_SEAM_CHECK_EVIDENCE`. Carries a
    # `violations` list like `klt drc`, so it must be recognised *before*
    # `drc` in :data:`_STRUCTURAL_KINDS`.
    return (
        "tiling" in envelope
        and "bands_um" in envelope
        and isinstance(envelope.get("violations"), list)
    )


def _is_drc_shape(envelope: Mapping[str, Any]) -> bool:
    # `klt drc`: a top-level `violations` list (`klt seam-check` carries one
    # too and is matched first -- see `_is_seam_check_shape`).
    return isinstance(envelope.get("violations"), list)


def _is_lvs_shape(envelope: Mapping[str, Any]) -> bool:
    # `klt lvs`: a top-level `mismatches` list.
    return isinstance(envelope.get("mismatches"), list)


def _is_sim_shape(envelope: Mapping[str, Any]) -> bool:
    # `klt sim`: a `measurements` list plus `corner_count`. `klt yield` also
    # carries `measurements` but never `corner_count`, so this is matched
    # first and the two can never collide.
    return isinstance(envelope.get("measurements"), list) and "corner_count" in envelope


def _is_yield_shape(envelope: Mapping[str, Any]) -> bool:
    # `klt yield` (issue #816, Phase 1a of epic #710): also carries a
    # `measurements` list, but never a `corner_count` (checked above first,
    # so the two can never collide) -- `measurement_count` plus a `source`
    # object are unique to this shape (docs/cli/yield.md's JSON schema).
    return (
        isinstance(envelope.get("measurements"), list)
        and "measurement_count" in envelope
        and isinstance(envelope.get("source"), dict)
    )


def _is_extract_shape(envelope: Mapping[str, Any]) -> bool:
    # `klt extract`: `device_count` plus a top-level `nets` list.
    return "device_count" in envelope and isinstance(envelope.get("nets"), list)


def _is_pex_shape(envelope: Mapping[str, Any]) -> bool:
    # `klt pex` (issue #871, Phase 2b of epic #706; shape ratified by #801,
    # "Define `klt pex`", `src/klayout_tools/pex.py`): a top-level `delta`
    # list (per-corner/per-spec-row schematic-vs-extracted comparisons) plus
    # `reference_netlist` (the schematic netlist compared against) is unique
    # to this shape -- it cannot collide with `sim` (detected by
    # `measurements`+`corner_count` above, checked first) or `extract`
    # (`device_count`+`nets`, checked just above). This recognition rule
    # predates #801 (it recognised a Curator-proposed provisional shape
    # ahead of the real command); #801's real output matches it exactly, so
    # no change was needed here once the real command shipped.
    return isinstance(envelope.get("delta"), list) and "reference_netlist" in envelope


def _is_power_shape(envelope: Mapping[str, Any]) -> bool:
    # `klt power` (issue #1321, Phase 2 of epic #712; shape from #844/#845/
    # #846): a top-level `power_nets` list plus a `networks` list is unique
    # to this shape -- it cannot collide with `sim` (`measurements`+
    # `corner_count`), `yield` (`measurements`+`measurement_count`+`source`),
    # `extract` (`device_count`+`nets`), or `pex` (`delta`+
    # `reference_netlist`), all checked above. See ``signoff.py``'s "`klt
    # power` (IR-drop/EM) evidence ingestion" docstring section.
    return isinstance(envelope.get("power_nets"), list) and isinstance(
        envelope.get("networks"), list
    )


def _is_sta_shape(envelope: Mapping[str, Any]) -> bool:
    # Ordinary STA recognition requires the verb's geometry marker and timing
    # shape. A citation with malformed geometry gets a diagnostic only after
    # other known shapes have been checked -- see the strict-STA fallback in
    # :func:`_structural_kind`.
    return isinstance(envelope.get("geometry_source"), str) and sta_timing_shape(
        envelope
    )


def _is_functional_verification_shape(envelope: Mapping[str, Any]) -> bool:
    # `klt functional-verification` (issue #1959;
    # docs/cli/functional-verification.md): a top-level `tests` list (one
    # entry per cocotb test case) plus `test_count` is unique to this shape
    # -- it cannot collide with `drc` (`violations`), `lvs` (`mismatches`),
    # `sim`/`yield` (`measurements`), `extract` (`device_count`+`nets`),
    # `pex` (`delta`+`reference_netlist`), or `power`
    # (`power_nets`+`networks`), all checked above.
    return isinstance(envelope.get("tests"), list) and "test_count" in envelope


def _is_erc_shape(envelope: Mapping[str, Any]) -> bool:
    # `klt erc` (issue #2025; docs/cli/erc.md): a top-level `gates` list plus
    # `gate_role` (the `stackup[0].name` echo) is unique to this shape -- no
    # other verb emits either field. Recognised since `klt erc` grew a
    # top-level `status` (`"clean"`/`"violations"`) and the shared
    # `provenance` block in issue #1968, which is what made its output
    # gradeable at all. See ``signoff.py``'s "Power delivery (structural)"
    # docstring section.
    return isinstance(envelope.get("gates"), list) and "gate_role" in envelope


def _is_place_and_route_shape(envelope: Mapping[str, Any]) -> bool:
    # `klt place-and-route` (issue #2025; docs/cli/place-and-route.md): a
    # top-level `stage_reached` string plus the always-present `power`
    # object is unique to this response -- no other verb emits either. The
    # `power` block is the whole reason this kind is recognised (T1 item
    # 11's digital branch asks whether the routed artifact was produced with
    # a PDN at all); ``signoff.py`` still deliberately ignores the response's
    # own `worst_setup_slack_ns`/`corners` timing, whose corner set is the
    # PDK's full shipped list rather than a declared one -- see ``signoff.py``'s
    # "Digital-flow evidence" section on why `klt sta`, not this, is item 5's
    # timing evidence. The `--from-def` merge-only response (issues #7721,
    # #11569) carries the same pair -- `stage_reached: "merge"` and a `power`
    # block *measured* from the supplied DEF -- so it classifies here too,
    # and item 11's own gates (`signoff_power_delivery_routed_def`) tell the
    # two forms apart by its `from_def` block.
    return isinstance(envelope.get("stage_reached"), str) and isinstance(
        envelope.get("power"), dict
    )


def _is_socket_check_shape(envelope: Mapping[str, Any]) -> bool:
    # `klt socket-check` (issue #2839; docs/cli/socket-check.md): a
    # top-level `socket` (the descriptor path) plus the `checks` and
    # `budgets` lists is unique to this response. Recognised only so T1
    # item 11 can cite its additive `power_ports` facts -- see
    # `_ITEMS_ACCEPTING_SOCKET_CHECK_EVIDENCE`.
    return (
        "socket" in envelope
        and isinstance(envelope.get("checks"), list)
        and isinstance(envelope.get("budgets"), list)
    )


def _is_lef_abstract_shape(envelope: Mapping[str, Any]) -> bool:
    # `klt lef-abstract` (issue #2839; docs/cli/lef-abstract.md): a
    # top-level `macro_name` plus a `pins` list and the `self_check` block
    # (issue #2769) is unique to this response. Recognised for T1 item 11's
    # LEF-abstract half -- see `_ITEMS_ACCEPTING_LEF_ABSTRACT_EVIDENCE`.
    return (
        isinstance(envelope.get("macro_name"), str)
        and isinstance(envelope.get("pins"), list)
        and isinstance(envelope.get("self_check"), dict)
    )


def _is_synthesize_shape(envelope: Mapping[str, Any]) -> bool:
    # `klt synthesize` (issue #4015; docs/cli/synthesize.md): a top-level
    # `structural` object plus the `netlist_sha256` string and `netlist_path`
    # are emitted unconditionally by `run_synthesize` and, together, by no
    # other verb (`klt extract` carries the latter two but no `structural`).
    # Recognised so T1 item 1's netlist-evidence half can cite it -- see
    # `_ITEMS_ACCEPTING_SYNTHESIZE_EVIDENCE`.
    return (
        isinstance(envelope.get("structural"), dict)
        and isinstance(envelope.get("netlist_sha256"), str)
        and "netlist_path" in envelope
    )


#: Every structurally recognised kind, in :func:`_classify`'s recognition
#: order, each by the fields unique to its verb's response (none can collide
#: with an earlier kind's markers, which are checked first). One table rather
#: than one branch each (issue #2839): a new kind is one entry here. The
#: self-declared ``error``/``generic``/``model-run`` kinds are matched ahead
#: of it by :func:`_self_declared_kind`, and the strict-STA fallback follows
#: it in :func:`_structural_kind`.
_STRUCTURAL_KINDS: tuple[tuple[str, Callable[[Mapping[str, Any]], bool]], ...] = (
    ("seam-check", _is_seam_check_shape),
    ("drc", _is_drc_shape),
    ("lvs", _is_lvs_shape),
    ("sim", _is_sim_shape),
    ("yield", _is_yield_shape),
    ("extract", _is_extract_shape),
    ("pex", _is_pex_shape),
    ("power", _is_power_shape),
    ("sta", _is_sta_shape),
    ("functional-verification", _is_functional_verification_shape),
    ("erc", _is_erc_shape),
    ("place-and-route", _is_place_and_route_shape),
    ("socket-check", _is_socket_check_shape),
    ("lef-abstract", _is_lef_abstract_shape),
    ("synthesize", _is_synthesize_shape),
)


def _structural_kind(
    envelope: Mapping[str, Any], sta_fields: frozenset[str]
) -> str | None:
    for kind, matches in _STRUCTURAL_KINDS:
        if matches(envelope):
            return kind
    # Only strict STA grading diagnoses missing geometry on a timing report.
    if (
        "geometry_source" in sta_fields
        and "stage_reached" not in envelope
        and sta_timing_shape(envelope)
    ):
        return "sta"
    return None


def _self_declared_kind(envelope: Mapping[str, Any]) -> str | None:
    """The kind an envelope declares outright rather than by structural
    inference -- ``error``, ``generic`` or ``model-run`` -- or ``None``.

    An ``error`` envelope (any verb's own ``--format json`` failure output)
    is checked first since a failed verb run carries none of the success-shape
    markers. ``"generic"`` (issue #1152) is an opt-in envelope for evidence
    that is not a `klt` verb's own output at all -- e.g. hand-rolled from a
    Markdown characterization record (see ``signoff.py``'s "Generic evidence
    ingestion" docstring section and docs/cli/signoff.md for this shape's
    full contract and which --manifest items may cite it). ``"model-run"``
    (issue #4859) is a committed analytical/linear-model run record,
    recognised only by its explicit self-declaration like ``"generic"`` --
    item 5 only; see docs/cli/signoff.md "Model-run evidence".
    """
    error = envelope.get("error")
    if isinstance(error, dict) and "message" in error:
        return "error"
    if envelope.get("kind") in ("generic", "model-run"):
        return envelope["kind"]
    if envelope.get("kind") == RECORDS_ENVELOPE_KIND:
        return "generic"  # record format (issue #5945)
    return None


def _classify(
    envelope: Mapping[str, Any],
    source: str,
    *,
    sta_fields: frozenset[str] = frozenset(),
) -> str:
    """Detect an envelope's kind from its own structural shape. Raises
    :class:`SignoffError` for an envelope that matches none of them.

    Order matters: an ``error`` envelope (any verb's own ``--format json``
    failure output) is checked first since a failed verb run carries none
    of the success-shape markers below. ``"generic"`` (issue #1152) is
    checked next, ahead of every native structural check, for the opposite
    reason every native kind is checked *after* it: a hand-rolled, non-`klt`
    envelope could plausibly carry any field name by coincidence (e.g. a
    caller-chosen ``"violations"`` key that has nothing to do with `klt
    drc`), so it is never inferred structurally like the kinds in
    :data:`_STRUCTURAL_KINDS` -- only an explicit, literal
    ``"kind": "generic"`` self-declaration classifies as ``"generic"``,
    checked first so no such coincidence can ever misroute it into a native
    kind instead.

    Recognition is only half the boundary (issue #2033): once a kind is
    matched, the envelope is validated against that kind's declared shape
    (:func:`_validate_envelope`) before the kind is returned, so an envelope
    that *looks* like a `klt` verb's output but is missing a required field
    -- or carries one of the wrong type -- is rejected here rather than
    graded downstream. Callers already handle the raise: ``--manifest``
    grading turns it into an explicit ``"unrecognized_envelope"`` item (see
    :func:`klayout_tools.signoff._grade_evidence`), and
    :func:`klayout_tools.signoff.build_signoff` surfaces it as the CLI's
    ordinary clean error exit.

    Version skew is distinguished from a genuinely foreign document (issue
    #2198): an envelope carrying a kind's *primary* marker but none of the
    discriminators it is paired with -- the shape a response written before
    an additive discriminator existed has -- raises
    :class:`EnvelopeVersionSkewError` (a :class:`SignoffError`), which
    ``--manifest`` grading renders as
    ``reason: "envelope_version_skew"`` instead. It is refused either way;
    what changes is that the report can now say "re-run this under a newer
    `klt`" rather than "this is not a `klt` artifact". See
    :data:`_NEAR_MISS_MARKERS` for which kinds have such a shape.
    """
    if "schema_version" not in envelope:
        raise SignoffError(
            f"envelope '{source}' has no 'schema_version' field -- not a "
            "recognized klt JSON envelope (see docs/json-contract.md)"
        )

    kind = _self_declared_kind(envelope)
    if kind is None:
        kind = _structural_kind(envelope, sta_fields)
    if kind is None:
        # Issue #2198: refused either as version skew (a kind's primary
        # marker with none of the discriminators it is paired with -- the
        # shape a response written before the discriminator existed has) or
        # as a genuinely unrecognised shape. Never graded as evidence either
        # way; the distinction is only in what the report says to do about
        # it. See :func:`_raise_unclassified`.
        _raise_unclassified(envelope, source)
    _validate_envelope(kind, envelope, source, sta_fields)
    return kind
