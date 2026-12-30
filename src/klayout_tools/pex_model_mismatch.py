"""``klt pex``'s ``model_mismatch`` diagnostic (issue #2402) and the
model-comparability qualification a ``model_set`` finding puts on a
completed comparison (issue #9443).

Moved verbatim out of ``pex.py`` when that module reached its file-size
ratchet cap (issue #9409), the same no-behaviour-change factoring
``pex_netlist_text.py`` itself was (issue #5477): ``pex`` re-imports
:func:`_model_mismatch`, so ``klayout_tools.pex._model_mismatch`` still
resolves for callers exactly as before.
"""

from __future__ import annotations

import os
import re
from typing import Any

from ._text import read_text as _read_text
from .pdk_models import (
    ModelBindingError,
    build_device_binding_map,
    known_device_subckt_names,
)
from .pex_netlist_text import (
    _Assignments,
    _Counts,
    _dut_declares_a_circuit,
    _expand_reference_includes,
    _has_include_card,
    _instantiated_model_counts,
    _subckt_cards,
    _subckt_interfaces,
)

#: Where an open_pdks install keeps its device models: the simulator libraries
#: and the primitive-device library (``sky130_fd_pr``). The other ``libs.ref``
#: libraries (standard cells, IO, SRAM) hold circuits, not devices.
_PDK_DEVICE_LIBRARY_RE = re.compile(
    r"/(?:libs\.tech/(?:combined|ngspice|xyce)|libs\.ref/[^/]+_pr)/"
)


def _device_subckts(deck: str | None) -> set[str]:
    """Names the binding tables recognise as leaf devices, folded as in SPICE."""
    if deck is None:
        return {name.lower() for name in known_device_subckt_names()}
    try:
        return {name.lower() for name in build_device_binding_map(deck)}
    except ModelBindingError:
        # A custom deck can still identify its leaf models by its extracted cards.
        return set()


def _pdk_library_subckts(text: str, included: dict[str, str]) -> set[str]:
    """Names only a PDK device library defines, among the ``included`` files
    (:func:`_expand_reference_includes`) of the reference ``text``.

    The binding tables list the devices an extraction can produce, not every
    device the PDK ships (issue #10493). The location is read from both
    spellings of a path, so a symlink into or out of the install still counts.
    """
    library: set[str] = set()
    elsewhere = set(_subckt_interfaces(text))
    for real, path in included.items():
        in_library = any(
            _PDK_DEVICE_LIBRARY_RE.search(spelling)
            for spelling in (real, os.path.abspath(path))
        )
        names = _subckt_interfaces(_read_text(real) or "")
        (library if in_library else elsewhere).update(names)
    return library - elsewhere


def _reference_devices(
    text: str,
    path: str,
    leaves: set[str],
    extracted_tops: set[str],
    *,
    only_top: str | None = None,
) -> tuple[_Counts, list[str], list[str], list[tuple[str, _Assignments]]]:
    """Count reference cards and identify called design cells, including split sources.

    A design definition contributes its cards once, preserving the raw hierarchy
    diagnostic. A device contributes only its call. Following design calls from
    the DUT also keeps unused library cells and private PDK helpers out of both
    the counts and the flattening advice. The last result is the counted cards
    themselves, as ``(model, parameter assignments)``. ``only_top`` follows
    that one subcircuit's own hierarchy instead of the whole reference.
    """
    included_files: dict[str, str] = {}
    expanded = _expand_reference_includes(text, path, included_files)
    definitions = _subckt_interfaces(expanded)
    cards = _subckt_cards(expanded, lambda assignments: assignments)
    # A selected top is the circuit being compared, even when its name is
    # also a device model. Its own cards still belong to the reference.
    design = definitions.keys() - (leaves - extracted_tops)
    include_only = not cards[""] and not _dut_declares_a_circuit(text)
    library = _pdk_library_subckts(text, included_files) - extracted_tops
    # An include-only DUT with no other definition is a library device itself.
    if design - library or not include_only:
        design -= library
    calls = {
        scope: {model.lower() for prefix, model, _ in body if prefix == "X"} & design
        for scope, body in cards.items()
    }
    dut_definitions = _subckt_interfaces(text, file_scope_only=True)
    roots = (dut_definitions.keys() | extracted_tops) & design
    if not roots and include_only:
        # An include-only DUT can use different top names from the extraction.
        roots = design.difference(*calls.values())
    pending = ["", *roots]
    if only_top is not None:
        pending = [only_top.lower()] if only_top.lower() in calls else []
    visited: set[str] = set()
    while pending:
        scope = pending.pop()
        if scope not in visited:
            visited.add(scope)
            pending.extend(calls[scope])

    counts: _Counts = {}
    called = {target for scope in visited for target in calls[scope]}
    counted = [
        (model, assignments)
        for scope, body in cards.items()
        if scope in visited
        for _, model, assignments in body
    ]
    for model, _ in counted:
        key = model.lower()
        shown, count = counts.get(key, (model, 0))
        counts[key] = (shown, count + 1)
    hierarchy = [name for key, (name, _) in definitions.items() if key in called]
    in_file = _subckt_interfaces(text) if hierarchy else {}
    included = [name for name in hierarchy if name.lower() not in in_file]
    return counts, hierarchy, included, counted


def _leaf_device_rerun(behind_include: list[str], *, multi_top: bool) -> str:
    """The rerun that takes a hierarchical reference out of the model
    comparison, as whole sentences with a trailing space.

    It has to be one the run's own shape accepts: ``--flatten-schematic`` is
    refused with two or more ``--top`` values, and it never reads a
    definition the DUT file only ``.include``\\ s (``behind_include``, from
    :func:`_reference_devices`).
    """
    reaches = (
        "inlines only `.subckt`s defined in the schematic DUT file itself, and "
        f"that file reaches {', '.join(behind_include)} only through an `.include`"
    )
    if multi_top:
        return (
            "`--flatten-schematic` is refused with two or more `--top` values "
            "(`pex_multi_top_unsupported`): re-run with a schematic DUT whose "
            "`--top` subcircuits instantiate their leaf devices directly, or "
            "compare each hierarchical top in its own single-`--top` run with "
            "`--flatten-schematic` and a testbench that instantiates only that "
            "top. "
        ) + (
            f"That flag {reaches}, so the single-`--top` run also needs that "
            "definition moved into the DUT file. "
            if behind_include
            else ""
        )
    if behind_include:
        return (
            f"`--flatten-schematic` {reaches}: move that definition into the "
            "DUT file, then re-run with `--flatten-schematic`. "
        )
    return "To rule that out, re-run with `--flatten-schematic`. "


def _model_mismatch(
    *,
    reference_netlist: str,
    extracted_netlist: str,
    extracted_top: str | None = None,
    multi_top: bool = False,
) -> dict[str, Any] | None:
    """Return the report diagnostic for callers comparing two netlists directly."""
    mismatch, _ = _compare_device_models(
        reference_netlist=reference_netlist,
        extracted_netlist=extracted_netlist,
        extracted_top=extracted_top,
        multi_top=multi_top,
    )
    return mismatch


def _compare_device_models(
    *,
    reference_netlist: str,
    extracted_netlist: str,
    extracted_top: str | None = None,
    multi_top: bool = False,
    deck: str | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """The structured ``model_mismatch`` diagnostic (issue #2402), or
    ``None`` when the reference (schematic) and extracted netlists'
    device model/`.subckt` instantiations agree exactly -- or when there is
    no ``reference_netlist`` to compare (``--extract-only`` without one).
    The second result is the hierarchy guidance shared with the run warning.

    A *different* condition from :func:`_pin_count_mismatch`/
    :func:`_flat_dut_mismatch`: those two compare the top-level `.SUBCKT`
    *interface* each side's testbench-facing wrapper declares (its pin
    list). This compares what is *inside* that interface -- which concrete
    device model each side's `M`/`X`/`Q`/`D` cards actually instantiate (see
    :func:`_device_model_counts`).

    **The canonical trigger.** A layout drawn with no voltage-domain marker
    geometry always extracts onto a PDK family's *default* MOS flavour
    (`klt extract --pdk`'s documented fallback -- see ``docs/cli/extract.md``
    -- e.g. sky130's thin-oxide ``sky130_fd_pr__nfet_01v8``), while a
    reference netlist naming a different flavour (e.g. the thick-oxide/
    high-voltage ``sky130_fd_pr__nfet_g5v0``) is *topologically* identical --
    same device count, same connectivity, same top-level pin list -- and
    therefore invisible to `pin_count_mismatch`/`flat_dut_mismatch`. The two
    netlists are nonetheless electrically unrelated: every `delta[]` row
    this run produces compares two different physical devices, not a
    parasitic effect, yet nothing else in the `klt pex` envelope reports it.

    **A hierarchical reference is a known false-positive shape.** When the
    reference netlist is hierarchical (:func:`_reference_devices`, read
    through the same includes the counts are), a divergence can be a pure
    hierarchy-vs-flat representation artifact (issue #1085) rather than a
    real device-flavour mismatch -- the ``detail`` names this explicitly
    instead of asserting the two sides are electrically unrelated, since
    that claim is not reliable in this shape, and names the rerun that
    removes the hierarchy (:func:`_leaf_device_rerun`; ``multi_top`` says
    the run had two or more ``--top`` values, which refuse
    ``--flatten-schematic``).

    **Computed here, graded by** :func:`_qualify_model_comparability`. This
    function only names the divergence and never skips a simulation leg. A
    ``model_set`` finding then keeps a completed comparison from reporting a
    passing aggregate (issue #9443, which reversed the "reported, not
    enforced" rule this diagnostic shipped with); a ``count_only`` finding
    stays a disclosure. A caller deliberately comparing a schematic against
    a different flavour (e.g. stress-testing at a different voltage domain)
    still gets every measurement row and ``delta[]``, under ``not_checked``.

    **A hierarchical extraction is expanded, not scanned** (issue #6559): the
    runset engine writes every circuit it produced, so the extracted side is
    counted as the devices instantiated from ``extracted_top``
    (:func:`_instantiated_model_counts`) -- a local cell name is never a
    device family. A flat extraction counts exactly as before.

    The comparison is a multiset (instance *count* per model name, not just
    which names appear): a run whose two sides name the same models but a
    different number of each still reports the divergence, since that
    could equally mean a device was dropped/duplicated on one side.

    The additive ``kind`` field (issue #3054) separates the two meanings:
    ``"model_set"`` when either ``*_only`` list is non-empty (a wrong model
    flavour), ``"count_only"`` when the model sets are identical and only
    the instance counts differ (usually finger/multiplier decomposition),
    each with its own ``detail`` wording.
    """
    if not reference_netlist:
        return None, ""
    reference_text = _read_text(reference_netlist) or ""
    extracted_text = _read_text(extracted_netlist) or ""
    extracted_counts = _instantiated_model_counts(extracted_text, extracted_top)
    extracted_tops = (
        {extracted_top.lower()}
        if extracted_top
        else set(_subckt_interfaces(extracted_text))
    )
    reference_counts, hierarchy, included, _ = _reference_devices(
        reference_text,
        reference_netlist,
        extracted_counts.keys() | _device_subckts(deck),
        extracted_tops,
    )

    reference_multiset = {
        key: count for key, (_name, count) in reference_counts.items()
    }
    extracted_multiset = {
        key: count for key, (_name, count) in extracted_counts.items()
    }
    if reference_multiset == extracted_multiset:
        return None, ""

    reference_only = sorted(
        name
        for key, (name, _count) in reference_counts.items()
        if key not in extracted_multiset
    )
    extracted_only = sorted(
        name
        for key, (name, _count) in extracted_counts.items()
        if key not in reference_multiset
    )

    kind = "model_set" if reference_only or extracted_only else "count_only"
    rerun = _leaf_device_rerun(included, multi_top=multi_top) if hierarchy else ""
    if not reference_counts and _has_include_card(reference_text):
        unrelated_clause = (
            "the reference netlist yielded no device cards and contains an "
            "`.include`. An `.include` that could not be resolved or read "
            "(missing file, `$VAR` path, or include cap) could explain the "
            "divergence. "
        )
    elif hierarchy:
        unrelated_clause = (
            "the reference netlist is hierarchical (it instantiates at least one "
            "`.subckt` it defines itself or reaches through an `.include`), "
            "while `klt extract`'s curated engine "
            "writes a flat netlist (`--engine klayout-runset` may write a "
            "hierarchical one) -- see docs/cli/extract.md's \"Extraction is flat, "
            "not hierarchical\" note and issue #1085 (the same shape `klt lvs`'s "
            "`options.flatten_reference` exists for). This divergence may simply "
            "be a hierarchy-representation artifact -- a device nested inside a "
            "locally-defined `.subckt` is counted once per definition here, not "
            "once per physical instance -- rather than a genuine device-flavour "
            "mismatch. "
            + rerun
            + "`klt pex --flatten-schematic` (issue #2889) flattens the "
            "schematic DUT to PDK leaf devices before the schematic-side run; "
            "compare on leaf devices before treating this as evidence the two "
            "sides are unrelated. "
        )
    elif kind == "count_only":
        unrelated_clause = (
            "the reference (schematic) and extracted netlists instantiate "
            "the same device models/`.subckt`s and differ only in how many "
            "instances of each they carry. The usual cause is "
            "finger/multiplier decomposition: the layout draws a device as "
            "several fingers while the schematic has one instance (with "
            "`nf`/`m`, or none), a difference `klt lvs` has already "
            "reconciled. It does not by itself make `delta[]` unrelated, "
            "but representation effects (fingering, AS/AD) are folded "
            "into `delta[]` alongside the parasitics. "
        )
    else:
        unrelated_clause = (
            "the reference (schematic) and extracted netlists instantiate "
            "different device models/`.subckt`s, and the two sides may be "
            "electrically unrelated, so `delta[]` rows could compare two "
            "different physical devices rather than a parasitic effect. "
        )

    return {
        "kind": kind,
        "reference_only": reference_only,
        "extracted_only": extracted_only,
        "counts": {
            "reference": dict(sorted(reference_counts.values())),
            "extracted": dict(sorted(extracted_counts.values())),
        },
        "detail": (
            unrelated_clause
            + (
                f"Only in the reference netlist: {', '.join(reference_only)}. "
                if reference_only
                else ""
            )
            + (
                f"Only in the extracted netlist: {', '.join(extracted_only)}. "
                if extracted_only
                else ""
            )
            + (
                "A common cause: the layout carries no voltage-domain "
                "marker geometry, so `klt extract --pdk` bound every MOS "
                "to the PDK family's default flavour while the reference "
                "netlist names a different one -- see docs/cli/pex.md's "
                "`model_mismatch` section"
                if kind == "model_set" and not hierarchy
                else "See docs/cli/pex.md's `model_mismatch` section"
            )
        ),
    }, rerun


def _qualify_model_comparability(
    status: str,
    model_mismatch: dict[str, Any] | None,
    delta_rows: int,
    hierarchy_rerun: str = "",
) -> tuple[str, list[str]]:
    """The ``status`` a completed comparison reports, and the run-level
    ``warnings[]`` entries it adds, once model comparability is taken into
    account (issue #9443).

    ``status`` is the aggregate the measurements alone earned. It comes back
    unchanged, with no warning, unless ``model_mismatch`` is a ``model_set``
    finding (:func:`_model_mismatch`) on a report that carries ``delta[]``
    rows: two legs that instantiate different device models are not
    established as the same circuit, so their ``delta[]`` is not established
    as a parasitic comparison either, and a reader has to be told that
    without opening the diagnostic block.

    In that case one warning is returned, and a ``status`` that no
    measurement failure or error produced becomes ``"not_checked"`` (CLI
    exit 4): ``"pass"``, and ``"pass_partial"`` beside a skipped testbench.
    ``"fail"`` and ``"error"`` are real measurement outcomes and keep
    precedence. Nothing else is touched: the rows, ``delta[]``, ``coverage``
    and the row counts still describe what was measured.

    A ``count_only`` finding (the same models, a different instance count)
    does not qualify the run. Neither does a report with no ``delta[]``
    rows, which is already ``"not_checked"``: ``--extract-only`` with a
    reference keeps reporting the diagnostic alone.

    A hierarchical reference (:func:`_reference_devices`) can produce a
    ``model_set`` finding from representation alone. That is inconclusive
    rather than a proven difference, so it is qualified the same way and the
    warning names the rerun that removes the hierarchy, the same one
    ``model_mismatch.detail`` names (:func:`_leaf_device_rerun`):
    ``--flatten-schematic`` for a single top whose hierarchy sits in the DUT
    file. The comparison supplies this guidance from the same reference and
    device calls that produced the diagnostic, before simulation starts.
    """
    if not delta_rows or model_mismatch is None:
        return status, []
    if model_mismatch["kind"] != "model_set":
        return status, []
    if status in ("fail", "error"):
        qualified = status
        grade = f"`status` keeps its measurement grade (`{status}`). "
    else:
        qualified = "not_checked"
        grade = (
            "`status` is `not_checked` (exit 4)"
            + ("" if status == qualified else f" rather than `{status}`")
            + "; the measurement rows, `delta[]` and `coverage` are unchanged. "
        )
    only = "; ".join(
        f"only in the {side} netlist: {', '.join(model_mismatch[key])}"
        for side, key in (
            ("reference", "reference_only"),
            ("extracted", "extracted_only"),
        )
        if model_mismatch[key]
    )
    warning = (
        "model comparability is not established: `model_mismatch` "
        '(`kind: "model_set"`) names device models/`.subckt`s only one side '
        f"instantiates ({only}), so `delta[]` is not established as a "
        "parasitic comparison -- a row may compare two different devices. "
        + grade
        + (
            "The reference netlist is hierarchical, so this can be a "
            "hierarchy-representation artifact rather than a different device. "
            + hierarchy_rerun
            + "A rerun whose model sets then match is graded on its "
            "measurements. "
            if hierarchy_rerun
            else ""
        )
        + "See `model_mismatch.detail`."
    )
    return qualified, [warning]
