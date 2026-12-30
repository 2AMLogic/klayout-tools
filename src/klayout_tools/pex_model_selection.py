"""``klt pex``'s fixed-width resistor model selection (issue #12224).

A sky130 schematic names a precision poly resistor by its width-specific
wrapper (``sky130_fd_pr__res_xhigh_po_1p41``); extraction writes the generic
parent (``sky130_fd_pr__res_xhigh_po``) with ``l=``/``w=``. When the schematic
DUT instantiates a wrapper and an extracted resistor of that family measures
exactly the wrapper's width, the extracted card is rewritten to call the same
wrapper, so both legs simulate one model definition.

This is a rewrite, not an equivalence between the two names, because the PDK
does not guarantee one: in sky130A's ``libs.tech/combined`` library a wrapper
only calls the generic parent with its width filled in, while in
``libs.tech/ngspice`` each wrapper is a separately fitted model. Documented in
``docs/cli/pex.md``, "Fixed-width precision poly resistors".

The netlist that is rewritten is one the run owns (under its locked artifact
root). ``-o``, which runs with other ``--outdir`` locks can share, is never
read back: the finished bytes are published to it atomically.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import uuid
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from typing import Any

from ._provenance import sha256_file
from ._spice_tokens import split_spice_tokens
from ._text import read_text as _read_text
from .extract import default_output_path
from .pdk_models import ModelBindingError, build_device_binding_map
from .pex_device_delta import _number
from .pex_errors import PexError
from .pex_model_mismatch import _device_subckts, _reference_devices
from .pex_multi_top import _concatenate_extractions
from .pex_netlist_text import (
    _Assignments,
    _device_card,
    _expand_reference_includes,
    _subckt_interfaces,
)

#: Decimal places a width in um is compared to (the writer's own rounding).
_WIDTH_DECIMALS = 6

#: A single-top run's own netlist under its artifact root, when the reference
#: names a wrapper (multi-top runs already extract there).
RUN_OWNED_NETLIST = "extracted-dut.spice"

#: ``(lowercased generic model, width in um) -> (generic model, wrapper)``.
_Selections = dict[tuple[str, float], tuple[str, str]]


def _fixed_width_wrappers(deck: str) -> dict[str, list[tuple[float, str]]]:
    """``<generic parent subckt> -> [(fixed width in um, wrapper subckt), ...]``
    from the bindings ``klt lvs`` ingests wrappers with (issue #2459); empty for
    a deck that curates none."""
    try:
        bindings = build_device_binding_map(deck)
    except ModelBindingError:
        return {}
    resistors = {n: b for n, b in bindings.items() if b.kind == "resistor"}
    parents = {
        binding.device_class: name
        for name, binding in resistors.items()
        if binding.fixed_width_um is None
    }
    wrappers: dict[str, list[tuple[float, str]]] = {}
    for name, binding in resistors.items():
        if binding.fixed_width_um is not None and binding.device_class in parents:
            variants = wrappers.setdefault(parents[binding.device_class], [])
            variants.append((binding.fixed_width_um, name))
    return wrappers


def _width_um(assignments: _Assignments) -> tuple[bool, float | None]:
    """``(stated, width)`` for a card's ``w=``; the last assignment wins, and
    the width is ``None`` when it is not a plain number."""
    stated = [value for name, value in assignments if name.lower() == "w"]
    if not stated:
        return False, None
    number = _number(stated[-1])
    return True, None if number is None else round(number, _WIDTH_DECIMALS)


def _requested_wrappers(
    cards: Sequence[tuple[str, _Assignments]],
    wrappers: Mapping[str, Sequence[tuple[float, str]]],
) -> _Selections:
    """The ``(generic, width)`` pairs the reference asks to see as wrappers.

    A pair qualifies when the reference instantiates that width's wrapper and
    does not also call the generic parent at that width -- with both spellings
    an extracted card could stand for either. Every call of the wrapper must
    leave its width alone or state the nominal one: a different or unevaluated
    ``w`` on the call is not shown to be the drawn device. A generic reference
    card whose ``w`` is not a plain number could be any width, so it rules out
    its whole family. A generic card that states no ``w`` takes the model's
    default, which is not a curated width.
    """
    selected: _Selections = {}
    for generic, variants in wrappers.items():
        widths = [
            _width_um(assignments)
            for model, assignments in cards
            if model.lower() == generic.lower()
        ]
        if any(stated and width is None for stated, width in widths):
            continue
        taken = {width for _, width in widths}
        for width_um, wrapper in variants:
            calls = [
                _width_um(assignments)
                for model, assignments in cards
                if model.lower() == wrapper.lower()
            ]
            nominal = all(not stated or width == width_um for stated, width in calls)
            if calls and nominal and width_um not in taken:
                selected[(generic.lower(), width_um)] = (generic, wrapper)
    return selected


def _wrapper_card(card: str, wrapper: str) -> str:
    """``card`` (an ``X`` card with a parameter tail) calling ``wrapper``
    without ``w=``. Only the model position changes: a net may share the
    generic model's name."""
    tokens = split_spice_tokens(card)
    tail = next(
        index
        for index, token in enumerate(tokens)
        if token.lower() == "params:" or "=" in token
    )
    tokens[tail - 1] = wrapper
    return " ".join(
        token
        for index, token in enumerate(tokens)
        if index < tail or not token.lower().startswith("w=")
    )


def _rewrite_cards(
    text: str, selected: _Selections
) -> tuple[str, dict[tuple[str, float], int]]:
    """``text`` with every selected generic ``X`` card calling its wrapper, and
    the number of cards rewritten per selection. Other lines are kept verbatim."""
    groups: list[list[str]] = []
    for line in text.splitlines(keepends=True):
        if line.startswith("+") and groups:
            groups[-1].append(line)
        else:
            groups.append([line])

    counts: dict[tuple[str, float], int] = {}
    out: list[str] = []
    for group in groups:
        card = " ".join(
            [group[0].strip(), *(line[1:].strip() for line in group[1:])]
        ).strip()
        parsed = _device_card(card)
        if parsed is not None and parsed[0] == "X":
            _, model, assignments = parsed
            _, width = _width_um(assignments)
            key = (model.lower(), width)
            if width is not None and key in selected:
                ending = group[-1][len(group[-1].rstrip("\r\n")) :]
                out.append(_wrapper_card(card, selected[key][1]) + ending)
                counts[key] = counts.get(key, 0) + 1
                continue
        out.extend(group)
    return "".join(out), counts


def _rewrite_file(path: str, selected: _Selections) -> dict[tuple[str, float], int]:
    """Apply ``selected`` to the netlist at ``path`` in place."""
    try:
        with open(path, encoding="utf-8", newline="") as handle:
            text, counts = _rewrite_cards(handle.read(), selected)
        if counts:
            with open(path, "w", encoding="utf-8", newline="") as handle:
                handle.write(text)
    except OSError as exc:
        raise PexError(
            f"cannot select fixed-width resistor models in {path}: {exc}"
        ) from exc
    return counts


def _named_in(deck: str | None, references: Iterable[str]) -> bool:
    """Whether any of ``references`` (include-expanded) mentions a wrapper."""
    wrappers = _fixed_width_wrappers(deck) if deck else {}
    names = [name.lower() for found in wrappers.values() for _, name in found]
    if not names:
        return False
    for path in references:
        text = _expand_reference_includes(_read_text(path) or "", path).lower()
        if any(name in text for name in names):
            return True
    return False


def _candidate_references(
    reference_netlist: str | None,
    testbenches: Iterable[tuple[str, Any]],
    resolve: Callable[[str, Any], tuple[str, str]],
) -> Iterator[str]:
    """The schematic files this run may compare with, read ahead of extraction.
    A testbench that does not resolve is left for the run to refuse in turn."""
    if reference_netlist is not None:
        yield reference_netlist
        return
    for path, request in testbenches:
        with contextlib.suppress(PexError, OSError, ValueError, KeyError):
            yield resolve(path, request)[1]


def run_owned_output(
    output: str | None,
    *,
    deck: str | None,
    tops: Sequence[str],
    work_dir: str,
    layout_path: str,
    reference_netlist: str | None,
    testbenches: Iterable[tuple[str, Any]],
    resolve: Callable[[str, Any], tuple[str, str]],
) -> tuple[str | None, dict[str, str]]:
    """``(where to extract, extract report fields to add)``; the fields name
    where :func:`publish_netlists` publishes afterwards.

    A single-top run whose reference names a wrapper extracts into
    ``work_dir``, which it holds the lock on, so the netlist it rewrites,
    hashes and simulates is its own. Every other run is left as it was
    (no fields; multi-top extraction is already run-owned).
    """
    references = _candidate_references(reference_netlist, testbenches, resolve)
    if len(tops) > 1 or not _named_in(deck, references):
        return output, {}
    os.makedirs(work_dir, exist_ok=True)
    published = output if output is not None else default_output_path(layout_path)
    fields = {"published_netlist_path": os.path.abspath(published)}
    return os.path.join(work_dir, RUN_OWNED_NETLIST), fields


def select_reference_models(
    reference_netlist: str,
    extract_report: dict[str, Any],
    per_top_reports: Sequence[dict[str, Any]],
    device_only_netlist: str | None,
    *,
    deck: str | None,
) -> dict[str, Any]:
    """Rewrite this run's own netlists to the fixed-width wrappers
    ``reference_netlist`` (the schematic the solver sees) instantiates, and
    return the report fields that disclose it: ``{"model_selections": [...]}``,
    or ``{}`` when no card changed.

    Each top of a multi-top run is matched against its own subcircuit's calls
    only, and the combined netlist is rebuilt from the rewritten per-top
    files. A wrapper the reference file defines itself is never selected: the
    extracted leg does not include that file.
    """
    wrappers = _fixed_width_wrappers(deck) if deck else {}
    if not reference_netlist or not wrappers:
        return {}
    text = _read_text(reference_netlist) or ""
    local = _subckt_interfaces(text, file_scope_only=True)
    wrappers = {
        generic: [(width, name) for width, name in found if name.lower() not in local]
        for generic, found in wrappers.items()
    }
    tops = [str(report["top"]) for report in per_top_reports]
    leaves = _device_subckts(deck) | {generic.lower() for generic in wrappers}

    def selection(only_top: str | None) -> _Selections:
        *_, cards = _reference_devices(
            text,
            reference_netlist,
            leaves,
            {top.lower() for top in tops},
            only_top=only_top,
        )
        return _requested_wrappers(cards, wrappers)

    multi_top = len(per_top_reports) > 1
    selected: _Selections = {}
    counts: dict[tuple[str, float], int] = {}
    for report in per_top_reports if multi_top else [extract_report]:
        chosen = selection(str(report["top"]) if multi_top else None)
        rewritten = _rewrite_file(report["netlist_path"], chosen) if chosen else {}
        if not rewritten:
            continue
        selected |= chosen
        for key, count in rewritten.items():
            counts[key] = counts.get(key, 0) + count
        report["netlist_sha256"] = sha256_file(report["netlist_path"])
        if device_only_netlist:
            _rewrite_file(device_only_netlist, chosen)
    if not counts:
        return {}
    if multi_top:
        _concatenate_extractions(
            [report["netlist_path"] for report in per_top_reports],
            tops,
            extract_report["netlist_path"],
        )
        extract_report["netlist_sha256"] = sha256_file(extract_report["netlist_path"])

    return {
        "model_selections": [
            {
                "extracted_model": selected[key][0],
                "selected_model": selected[key][1],
                "width_um": key[1],
                "cards": count,
            }
            for key, count in sorted(counts.items())
        ]
    }


def _publish(source: str, target: str) -> None:
    """Atomically replace ``target`` with the run-owned ``source``'s bytes. A
    target that is not a regular file (``/dev/null``) is written to, never
    replaced."""
    real = os.path.realpath(target)
    special = os.path.exists(real) and not os.path.isfile(real)
    staged = real if special else f"{real}.{uuid.uuid4().hex}.tmp"
    try:
        os.makedirs(os.path.dirname(real), exist_ok=True)
        shutil.copyfile(source, staged)
        if not special:
            if os.path.exists(real):
                shutil.copymode(real, staged)
            os.replace(staged, real)
    except OSError as exc:
        raise PexError(
            f"cannot publish the extracted netlist {target}: {exc}", carried=(target,)
        ) from exc
    finally:
        if not special:
            with contextlib.suppress(OSError):
                os.unlink(staged)


def publish_netlists(
    extract_report: Mapping[str, Any], device_only_netlist: str | None
) -> str | None:
    """Publish a run-owned netlist to ``-o`` (and its device-only sibling
    beside it); returns the device-only path the report names."""
    published = extract_report.get("published_netlist_path")
    if published is None:
        return device_only_netlist
    _publish(extract_report["netlist_path"], published)
    if device_only_netlist is None:
        return None
    stem, ext = os.path.splitext(published)
    sibling = f"{stem}.device-only{ext}"
    _publish(device_only_netlist, sibling)
    return sibling
