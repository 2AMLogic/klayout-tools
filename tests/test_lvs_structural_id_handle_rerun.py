"""Anonymous KLayout device handles in ``layout_structural_id`` (issue #10819).

A layout net's attachment list is spelled ``<device>.<terminal>``, and a
layout device KLayout extracted without a name is its per-run counter:
``$2.g,$9.d``. Issue #8736 read the counter out of ``device.layout`` of the
two parameter disclosures; this is the remaining instance, in
``net_correspondence[]`` and ``mismatches[].net``. The shared per-kind
comparison view (:mod:`klayout_tools.evidence_canonicalize`, read by both
``--rerun`` and ``klt evidence canonicalize --kind lvs``) now names each
anonymous device after the nets it touches, so renumbering the devices is
no change while a terminal that moves to another device still is.
"""

from __future__ import annotations

import copy
from typing import Any

import pytest

from helpers.lvs_structural_id_fixtures import (
    DRIVER,
    DRIVER_NAME,
    GATE,
    GATE_NAME,
    inverter_rows,
    net_row,
    renumber,
    structural_id_report,
    structural_ids,
)
from klayout_tools import evidence_canonicalize as ec
from klayout_tools.lvs_anonymous_handles import canonicalize_device_handles

#: ``$2``/``$9`` renumbered to ``$3``/``$10``: the output row's text sort
#: order reverses (``$10.d`` sorts before ``$3.g``) without any rewiring.
RENUMBERED = {DRIVER: "$10", GATE: "$3"}


def _drift(committed: dict[str, Any], fresh: dict[str, Any]) -> list[str]:
    result = ec.rerun_result_for("lvs", "r.json", committed=committed, fresh=fresh)
    return [entry["field"] for entry in result["drift"]]


def _views_equal(committed: dict[str, Any], fresh: dict[str, Any]) -> bool:
    return ec.canonicalize(committed, "lvs") == ec.canonicalize(fresh, "lvs")


# --- The shared comparison view, on synthetic reports ---------------------


def test_renumbering_is_not_drift_in_either_interface() -> None:
    """The issue's substitution, in both lists: no drift, equal views, and the
    handles read as the nets each device touches."""
    saved = structural_id_report(inverter_rows())
    fresh = renumber(saved, RENUMBERED)
    assert fresh["net_correspondence"][0]["layout_structural_id"] == "$10.d,$3.g"

    assert _drift(saved, fresh) == []
    assert _views_equal(saved, fresh)
    view = ec.canonicalize(saved, "lvs")
    assert structural_ids(view) == [
        f"{DRIVER_NAME}.d,{GATE_NAME}.g",
        f"{DRIVER_NAME}.g",
        f"{DRIVER_NAME}.s",
        f"{DRIVER_NAME}.b",
        f"{DRIVER_NAME}.d,{GATE_NAME}.g",
    ]


@pytest.mark.parametrize("escape", ["", "\\"])
def test_raw_and_escaped_handle_spellings_both_normalize(escape: str) -> None:
    """``net_attachment_id`` writes the raw ``$9``; the escaped ``\\$9`` of a
    display name is read the same way."""
    driver, gate = f"{escape}{DRIVER}", f"{escape}{GATE}"
    saved = structural_id_report(
        [
            net_row("\\$1", 0, f"{driver}.d,{gate}.g", "OUT"),
            net_row("IN", 1, f"{driver}.g", "IN"),
        ]
    )
    assert structural_ids(ec.canonicalize(saved, "lvs")) == [
        f"$anon<d@0+g@1>.d,{GATE_NAME}.g",
        "$anon<d@0+g@1>.g",
        f"$anon<d@0+g@1>.d,{GATE_NAME}.g",
    ]
    assert _views_equal(saved, renumber(saved, {driver: "$10", gate: "$3"}))


@pytest.mark.parametrize(
    ("label", "before", "after"),
    [
        (
            "gate terminal moved onto the driver",
            "$2.g,$9.d",
            "$9.g,$9.d",
        ),
        (
            "next-stage gate now sits on the driver's drain terminal",
            "$2.g,$9.d",
            "$2.d,$9.d",
        ),
        (
            "driver lost its drain",
            "$2.g,$9.d",
            "$2.g",
        ),
        (
            "output gained a terminal",
            "$2.g,$9.d",
            "$2.g,$9.d,$9.b",
        ),
    ],
)
def test_rewiring_still_drifts_in_both_lists(
    label: str, before: str, after: str
) -> None:
    """Each change keeps the handles and only moves a terminal: the output
    row and the mismatch that carries it both report it, and nothing but
    attachment lists does (a rewired device is renamed in every row it is
    in)."""
    saved = structural_id_report(inverter_rows())
    saved["net_correspondence"][0]["layout_structural_id"] = before
    saved["mismatches"][0]["net"]["layout_structural_id"] = before
    fresh = copy.deepcopy(saved)
    fresh["net_correspondence"][0]["layout_structural_id"] = after
    fresh["mismatches"][0]["net"]["layout_structural_id"] = after

    fields = _drift(saved, fresh)
    assert fields and all(f.endswith("layout_structural_id") for f in fields), label
    assert set(fields) >= {
        "net_correspondence.0.layout_structural_id",
        "mismatches.0.net.layout_structural_id",
    }, label
    assert not _views_equal(saved, fresh), label


def test_terminal_swapped_between_two_devices_of_one_class_still_drifts() -> None:
    """Two devices of one class, each with its gate on its own net and a
    drain on one of two shared-candidate nets: exchanging the drains is a
    rewiring, not a renumbering -- the gates stayed. (Devices wired exactly
    alike exchange freely; see the next test.)"""

    def two_devices(drain_of_first: str, drain_of_second: str) -> dict[str, Any]:
        return structural_id_report(
            [
                net_row("\\$1", 0, "$1.g", "OUT0", circuit="INV"),
                net_row("\\$2", 1, "$3.g", "OUT1", circuit="INV"),
                net_row("A", 2, drain_of_first, "A", circuit="INV"),
                net_row("B", 3, drain_of_second, "B", circuit="INV"),
            ],
            topology_on=None,
        )

    saved = two_devices("$1.d", "$3.d")
    assert structural_ids(ec.canonicalize(saved, "lvs")) == [
        "$anon<d@2+g@0>.g",
        "$anon<d@3+g@1>.g",
        "$anon<d@2+g@0>.d",
        "$anon<d@3+g@1>.d",
    ]
    assert _views_equal(saved, renumber(saved, {"$1": "$7", "$3": "$2"}))

    fresh = two_devices("$3.d", "$1.d")
    assert _drift(saved, fresh) == [
        f"net_correspondence.{index}.layout_structural_id" for index in range(4)
    ]
    assert structural_ids(ec.canonicalize(fresh, "lvs")) == [
        "$anon<d@3+g@0>.g",
        "$anon<d@2+g@1>.g",
        "$anon<d@2+g@1>.d",
        "$anon<d@3+g@0>.d",
    ]


def test_identically_wired_devices_share_one_name() -> None:
    """Two devices whose every terminal is on the same nets are not told
    apart, so whichever handle either has, the view is the same."""

    def parallel(first: str, second: str) -> dict[str, Any]:
        return structural_id_report(
            [
                net_row("\\$1", 0, f"{first}.g,{second}.g", "OUT"),
                net_row("A", 1, f"{first}.d,{second}.d", "A"),
            ]
        )

    saved = parallel("$1", "$3")
    assert structural_ids(ec.canonicalize(saved, "lvs")) == [
        "$anon<d@1+g@0>.g,$anon<d@1+g@0>.g",
        "$anon<d@1+g@0>.d,$anon<d@1+g@0>.d",
        "$anon<d@1+g@0>.g,$anon<d@1+g@0>.g",
    ]
    assert _views_equal(saved, parallel("$40", "$5"))
    assert _drift(saved, parallel("$40", "$5")) == []


def test_handles_are_scoped_to_their_circuit() -> None:
    """``$1`` of one circuit is another device from ``$1`` of the next, so
    renumbering one circuit's handle leaves the other's rows as they are,
    and a terminal moved onto it drifts."""

    def two_circuits(nand: str, nand_other: str = "d") -> dict[str, Any]:
        return structural_id_report(
            [
                net_row("a", 0, "$1.g", "A", circuit="INV"),
                net_row("b", 1, f"{nand}.g", "B", circuit="NAND"),
                net_row("c", 2, f"{nand}.{nand_other}", "C", circuit="NAND"),
            ],
            topology_on=None,
        )

    saved = two_circuits("$1")
    assert structural_ids(ec.canonicalize(saved, "lvs")) == [
        "$anon<g@0>.g",
        "$anon<d@2+g@1>.g",
        "$anon<d@2+g@1>.d",
    ]
    assert _views_equal(saved, two_circuits("$7"))
    assert _drift(saved, two_circuits("$7")) == []
    assert _drift(saved, two_circuits("$1", "b")) == [
        "net_correspondence.1.layout_structural_id",
        "net_correspondence.2.layout_structural_id",
    ]


def test_explicit_device_names_stay_literal() -> None:
    rows = inverter_rows()
    rows[0]["layout_structural_id"] = "M2.g,$9.d"
    saved = structural_id_report(rows)
    view = ec.canonicalize(saved, "lvs")
    assert structural_ids(view)[0] == f"{DRIVER_NAME}.d,M2.g"
    assert _views_equal(saved, renumber(saved, {DRIVER: "$10"}))

    fresh = renumber(saved, {DRIVER: "$10"})
    for row in (fresh["net_correspondence"][0], fresh["mismatches"][0]["net"]):
        row["layout_structural_id"] = row["layout_structural_id"].replace("M2.", "M3.")
    assert _drift(saved, fresh) == [
        "mismatches.0.net.layout_structural_id",
        "net_correspondence.0.layout_structural_id",
    ]


@pytest.mark.parametrize("ordinals", [(2, 3), (None, None)])
def test_rewiring_between_same_named_nets_still_drifts(
    ordinals: tuple[int | None, int | None],
) -> None:
    """Two copies of a two-stage buffer whose middle nets are both ``z`` and
    outputs both ``y``: each pair shares one ``layout_id`` (or, without one,
    one display name). The output stages differ only by which of those nets
    they sit on, so the reference name tells them apart."""
    middle, output = ordinals

    def buffers(first: str, second: str) -> dict[str, Any]:
        return structural_id_report(
            [
                net_row("IN0", 0, "$1.g", "IN0"),
                net_row("IN1", 1, "$3.g", "IN1"),
                net_row("z", middle, "$1.d,$2.g", "Z0"),
                net_row("z", middle, "$3.d,$4.g", "Z1"),
                net_row("y", output, first, "Y0"),
                net_row("y", output, second, "Y1"),
            ],
            topology_on=None,
        )

    saved = buffers("$2.d", "$4.d")
    z = '"z"' if middle is None else str(middle)
    y = '"y"' if output is None else str(output)
    assert structural_ids(ec.canonicalize(saved, "lvs"))[4:] == [
        f'$anon<d@{y}="Y0"+g@{z}="Z0">.d',
        f'$anon<d@{y}="Y1"+g@{z}="Z1">.d',
    ]
    renumbering = {"$1": "$12", "$2": "$3", "$3": "$2", "$4": "$10"}
    assert _views_equal(saved, renumber(saved, renumbering))
    assert _drift(saved, renumber(saved, renumbering)) == []

    # The exchanged devices are renamed in their gate rows (``z``) too.
    exchanged = buffers("$4.d", "$2.d")
    assert _drift(saved, exchanged) == [
        f"net_correspondence.{index}.layout_structural_id" for index in range(2, 6)
    ]
    assert not _views_equal(saved, exchanged)


def test_unpaired_same_named_nets_are_not_told_apart() -> None:
    """The documented limit: a net with no reference has nothing to follow
    its shared ``layout_id``, while its paired namesake does."""
    saved = structural_id_report(
        [
            net_row("y", 0, "$1.d", "Y0"),
            net_row("y", 0, "$2.d", None),
            net_row("y", 0, "$3.d", None),
        ],
        topology_on=None,
    )
    assert structural_ids(ec.canonicalize(saved, "lvs")) == [
        '$anon<d@0="Y0">.d',
        "$anon<d@0>.d",
        "$anon<d@0>.d",
    ]


@pytest.mark.parametrize("name", [r"\$0", r"\$01", "$２", r"\$٧", "$9x"])
def test_counter_like_explicit_names_stay_literal(name: str) -> None:
    saved = structural_id_report([net_row("\\$1", 0, f"{name}.d", "OUT")])
    assert structural_ids(ec.canonicalize(saved, "lvs")) == [f"{name}.d", f"{name}.d"]
    fresh = structural_id_report([net_row("\\$1", 0, "$4.d", "OUT")])
    assert not _views_equal(saved, fresh)


@pytest.mark.parametrize("input_block", [{"role": "netlist"}, {}, {"role": "unknown"}])
def test_handles_without_layout_provenance_stay_literal(input_block: dict) -> None:
    """A SPICE instance such as ``R$17`` reports the same spelling as an
    extraction counter: only a layout-input report is renamed."""
    saved = structural_id_report(
        [net_row("N1", 0, "$17.a,$18.a", "N1")], topology_on=None, role="netlist"
    )
    saved["provenance"]["input"] = input_block
    fresh = structural_id_report(
        [net_row("N1", 0, "$82.a,$18.a", "N1")], topology_on=None, role="netlist"
    )
    fresh["provenance"]["input"] = input_block
    assert structural_ids(ec.canonicalize(saved, "lvs")) == ["$17.a,$18.a"]
    assert _drift(saved, fresh) == ["net_correspondence.0.layout_structural_id"]
    assert not _views_equal(saved, fresh)


def test_reference_structural_id_is_unchanged() -> None:
    saved = structural_id_report(inverter_rows())
    saved["net_correspondence"][0]["reference_structural_id"] = "M1.d,M2.g"
    view = ec.canonicalize(saved, "lvs")
    assert view["net_correspondence"][0]["reference_structural_id"] == "M1.d,M2.g"

    fresh = copy.deepcopy(saved)
    fresh["net_correspondence"][0]["reference_structural_id"] = "M1.d,M9.g"
    assert _drift(saved, fresh) == ["net_correspondence.0.reference_structural_id"]


def test_row_without_an_ordinal_is_named_by_its_display_name() -> None:
    """A net the id registry never recorded has ``layout_id: null``; its
    display name tells it from the next such net."""
    saved = structural_id_report(
        [
            net_row("A", None, "$1.d,$3.d", "A"),
            net_row("B", None, "$1.g", "B"),
            net_row("C", None, "$3.g", "C"),
        ],
        topology_on=None,
    )
    assert structural_ids(ec.canonicalize(saved, "lvs")) == [
        '$anon<d@"A"+g@"B">.d,$anon<d@"A"+g@"C">.d',
        '$anon<d@"A"+g@"B">.g',
        '$anon<d@"A"+g@"C">.g',
    ]
    assert _views_equal(saved, renumber(saved, {"$1": "$8"}))

    rewired = renumber(saved, {"$1": "$8"})
    rewired["net_correspondence"][1]["layout_structural_id"] = "$3.g"
    assert not _views_equal(saved, rewired)


def test_raw_report_keeps_its_handles() -> None:
    """The view is a copy: neither the committed report nor the embedded
    fresh one is rewritten, so the raw report keeps the handle ``klt extract
    --net-names-from-lvs`` reads."""
    saved = structural_id_report(inverter_rows())
    fresh = renumber(saved, RENUMBERED)
    saved_before = copy.deepcopy(saved)
    fresh_before = copy.deepcopy(fresh)

    result = ec.rerun_result_for("lvs", "r.json", committed=saved, fresh=fresh)
    canonical = ec.canonicalize(saved, "lvs")

    assert saved == saved_before
    assert fresh == fresh_before
    assert result["fresh"]["net_correspondence"][0]["layout_structural_id"] == (
        "$10.d,$3.g"
    )
    assert structural_ids(canonical)[0] == f"{DRIVER_NAME}.d,{GATE_NAME}.g"


def test_view_is_idempotent() -> None:
    once = ec.canonicalize(structural_id_report(inverter_rows()), "lvs")
    assert ec.canonicalize(once, "lvs") == once


@pytest.mark.parametrize(
    "structural_id", [None, 7, "", "$9", "$9.", "M1..d", ",,$9.d", "$9.d,,"]
)
def test_unparseable_lists_are_read_without_failing(structural_id: Any) -> None:
    """Whatever else a list holds, the view is a function of it: an item
    with no dot is a handle of its own, and nothing raises."""
    saved = structural_id_report([net_row("\\$1", 0, structural_id, "OUT")])
    view = ec.canonicalize(saved, "lvs")
    assert ec.canonicalize(view, "lvs") == view
    assert _views_equal(saved, copy.deepcopy(saved))


def test_rows_the_view_cannot_scope_are_read_as_one_circuit() -> None:
    """A ``layout_circuit`` that is not a string does not fail the view."""
    saved = structural_id_report(
        [net_row("\\$1", 0, "$9.d", "OUT", circuit="TOP")],
        topology_on=None,
    )
    saved["net_correspondence"][0]["layout_circuit"] = ["TOP"]
    assert structural_ids(ec.canonicalize(saved, "lvs")) == ["$anon<d@0>.d"]


def test_report_without_anonymous_handles_is_returned_as_is() -> None:
    saved = structural_id_report([net_row("OUT", 0, "M1.d", "OUT")], topology_on=None)
    assert canonicalize_device_handles(saved) is saved
    del saved["net_correspondence"]
    assert "net_correspondence" not in canonicalize_device_handles(saved)


def test_rows_without_anonymous_handles_are_returned_as_they_are() -> None:
    """Beside renamed rows, a list naming only explicit devices is not
    re-sorted, not copied, but the very row it was."""
    explicit = net_row("GND", 4, "M2.b,M1.b", "GND")
    saved = structural_id_report([*inverter_rows(), explicit], topology_on=None)
    result = canonicalize_device_handles(saved)
    assert result["net_correspondence"][4] is saved["net_correspondence"][4]
    assert structural_ids(ec.canonicalize(saved, "lvs"))[4] == "M2.b,M1.b"
    fresh = renumber(saved, RENUMBERED)
    fresh["net_correspondence"][4]["layout_structural_id"] = "M2.b,M1.b"
    assert _views_equal(saved, fresh)


def test_a_list_the_report_does_not_carry_is_not_added() -> None:
    """Renaming one list never creates the other. A device is named by what
    the report says of it: with only the mismatch left, the driver is known
    by its drain alone."""
    saved = structural_id_report(inverter_rows())
    del saved["mismatches"]
    rows_only = canonicalize_device_handles(saved)
    assert "mismatches" not in rows_only
    assert structural_ids(rows_only) == [
        f"{DRIVER_NAME}.d,{GATE_NAME}.g",
        f"{DRIVER_NAME}.g",
        f"{DRIVER_NAME}.s",
        f"{DRIVER_NAME}.b",
    ]

    saved = structural_id_report(inverter_rows())
    del saved["net_correspondence"]
    mismatches_only = canonicalize_device_handles(saved)
    assert "net_correspondence" not in mismatches_only
    assert structural_ids(mismatches_only) == ["$anon<d@0>.d,$anon<g@0>.g"]
