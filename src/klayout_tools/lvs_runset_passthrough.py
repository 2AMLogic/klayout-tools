"""Report DEVICE_LIST calls left for the runset's own SPICE reader."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, NamedTuple

from .lvs_base import CATEGORY_REFERENCE_UNRESOLVED_SUBCKT_CALL
from .lvs_mismatch import _mismatch
from .lvs_replay import _reference_conversion_echo
from .lvs_runset_net_ties import NetTies


class Passthrough(NamedTuple):
    """The ``X`` cards the conversion left for the runset's own reader
    (issue #5796): the callee names as written (sorted, unique) and the
    number of cards hidden."""

    callees: list[str]
    cards: int


def reference_conversion_echo(
    ref_spec: dict[str, Any],
    passthrough: Passthrough,
    pin_order_files: list[Any] | None = None,
    source_cards: Mapping[str, str] | None = None,
    deck_file: str | None = None,
    net_ties: NetTies | None = None,
) -> dict[str, Any]:
    """The report's ``reference_conversion`` echo. ``pin_order_files`` is a
    staged gate-level reference's resolved pin-order sources (issue #11284),
    recorded so ``--check --rerun`` replays them. For ``subckt-call`` it adds
    ``passthrough_callees`` / ``passthrough_cards`` (issue #5796; empty/zero
    when nothing passed through), because the request echo alone cannot say
    whether the deck's ``DEVICE_LIST`` hid any card from the conversion, and
    ``native_cards`` (issue #9437): whether ``deck_file`` is one of IHP's
    native runsets, whose reader converts no ``X`` card and so took the
    native-card conversion -- without it the block looked the same whether
    or not that path ran.
    ``source_cards`` (issue #9316) is the resolved ``reference.source_cards``
    policy, which the shared echo records as the block's ``source_cards`` so
    ``--check --rerun`` re-applies it.
    ``net_ties`` (issue #9731) is the ``hints.short_nets.nets`` join applied
    to the staged reference: its renames are recorded as the block's
    ``net_ties``, evidence a rerun recomputes from the top-level ``hints``
    echo. The renames can create the ``plain-element`` block or share it
    with other conversions such as ``ideal_passives``."""
    from .lvs_runset_reference import is_sg13g2_runset

    form = ref_spec.get("form", "plain-element")
    # A runset reads a plain-element reference itself: `reference.deck`, which
    # steers only KLayout's reader, is not part of its echo.
    spec = {k: v for k, v in ref_spec.items() if form == "subckt-call" or k != "deck"}
    echo = _reference_conversion_echo(
        form, spec, pin_order_files=pin_order_files, source_cards=source_cards
    )
    if form == "subckt-call":
        echo["reference_conversion"].update(
            passthrough_callees=passthrough.callees,
            passthrough_cards=passthrough.cards,
            native_cards=bool(deck_file and is_sg13g2_runset(deck_file)),
        )
    if net_ties is not None and net_ties.groups:
        block = echo.setdefault("reference_conversion", {"form": form})
        block["net_ties"] = net_ties.renames
    return echo


def passthrough_rerun_excludes(committed: dict[str, Any]) -> set[tuple[str, ...]]:
    """``--rerun`` drift paths to ignore: a ``subckt-call`` report committed
    before issue #5796 has no ``passthrough_*`` keys and one committed before
    #9437 no ``native_cards``; the richer echo of the current build is not
    drift."""
    echoed = committed.get("reference_conversion")
    echoed = echoed if isinstance(echoed, dict) else {}
    return {
        ("reference_conversion", key)
        for key in ("passthrough_callees", "passthrough_cards", "native_cards")
        if key not in echoed
    }


def passthrough_finding(
    passthrough: Passthrough, verdict: dict[str, Any]
) -> list[dict[str, Any]]:
    """Issue #5796: one ``reference.unresolved_subckt_call`` finding when
    passthrough hid ``X`` cards and the runset's compare recognized **no**
    reference device -- the cards vanished from the reference without a trace
    (``_unresolved_reference_calls`` excludes ``DEVICE_LIST`` callees).

    Aggregate on purpose: the runset's reader renames devices (sky130
    ``special_nfet_01v8`` -> ``nfet_01v8``), so a callee cannot be matched to
    a produced class. A reference with any recognized device (curated cards
    converted, or the runset paired the passed-through ones, issue #5402)
    stays quiet."""
    recognized = verdict["coverage"]["recognized_device_classes"]["reference"]
    if not passthrough.cards or recognized:
        return []
    names = ", ".join(repr(c) for c in passthrough.callees)
    return [
        _mismatch(
            CATEGORY_REFERENCE_UNRESOLVED_SUBCKT_CALL,
            "error",
            f"{passthrough.cards} reference card(s) calling {names} were passed "
            "through to the runset's own reader (the deck's DEVICE_LIST names "
            "them and no reference.deck/reference.device_map binding claims "
            "them), but the runset recognized no reference device -- the "
            "cards were never compared. Pass reference.deck or "
            "reference.device_map to convert them, or write them as "
            'plain-element cards (see docs/cli/lvs.md, "klayout-runset")',
            "reference",
            details={
                "callees": passthrough.callees,
                "passthrough_cards": passthrough.cards,
            },
        )
    ]
