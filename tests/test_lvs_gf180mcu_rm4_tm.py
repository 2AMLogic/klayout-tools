"""gf180mcu LVS: Metal4 ``rm4`` and Metal5 ``tm11k`` resistors in one curated-deck
run (issue #8462).

A bank that mixes a drawn Metal4 resistor (``rm4``, #8354) with a top-metal one
(``tm11k``) could not be compared by any single pinned deck: the PDK runset
isolates every ``tm*`` terminal (#8371) and, before #8362, the curated deck
could not read an ``rm4`` card. Since #8362 the curated deck carries
``rm1``-``rm4`` and the ``tm*`` flavour set together, with
``layout.deck_options.metal_top`` selecting the Metal5 flavour, so the mixed
cell and an alternating Metal4 / Via4 / Metal5 chain (the consumer's
``vdaisy_v4``) compare in one ``klt lvs`` run. This file pins that on ``main``
and the two request options the comparison depends on:

- ``options.anchor_top_level_pins: true`` -- without it the two 2-terminal
  resistors are topologically interchangeable, so an ``rm4`` <-> ``tm11k``
  class swap in the reference and a deleted Via4 under a port both read
  ``match``;
- ``options.compare_parameters`` naming ``L``/``W`` -- resistor geometry takes
  no part in the default compare (``device.geometry_not_compared``), so a
  doubled reference length reads ``match`` without it.

Every fixture is the measured shape from #8362's tests (a 12x1 um bar marked
over its middle 6 um, labelled at both ends) or the consumer's own
``design/meanders/generate.py`` ``via_chain`` proportions (one minimum 0.26 um
Via4 per turn, pads beyond the run ends), scaled to a test-sized run.
"""

from __future__ import annotations

import json
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.lvs import run_lvs
from test_extract_gf180mcu_rm4 import _gds

_M4, _M5, _VIA4 = 46, 81, 41
_RM4_MK, _TM_MK = (110, 14), (110, 15)
_MARKERS = {_M4: _RM4_MK, _M5: _TM_MK}
_MODELS = {_M4: "rm4", _M5: "tm11k"}
_CHAIN_METALS = (_M4, _M5)

_L_W = ["L", "W"]
_BOTH = ("rm4", "tm11k")

_VIA, _PAD, _HALO, _ENC = 260, 440, 90, 70
_WIDTH, _RUN, _PITCH, _LEAD, _RUNS = 1000, 6000, 3000, 1000, 4

_MIXED_REF = (
    ".subckt RES M4LEFT M4RIGHT M5LEFT M5RIGHT\n"
    "R1 M4LEFT M4RIGHT {m4} l=6u w=1u\n"
    "R2 M5LEFT M5RIGHT {m5} l={l5} w=1u\n"
    ".ends\n"
)


def _box(top, layout, layer, datatype, x1, y1, x2, y2) -> None:
    top.shapes(layout.layer(layer, datatype)).insert(kdb.Box(x1, y1, x2, y2))


def _label(top, layout, metal, name, x, y) -> None:
    top.shapes(layout.layer(metal, 10)).insert(kdb.Text(name, kdb.Trans(x, y)))


def _write(tmp_path: Path, name: str, cell: str, draw) -> str:
    layout = kdb.Layout()
    layout.dbu = 0.001
    draw(layout, layout.create_cell(cell))
    path = tmp_path / f"{name}.gds"
    layout.write(str(path))
    return str(path)


def _mixed_gds(tmp_path: Path, name: str = "mixed", *, open_rm4: bool = False) -> str:
    return _gds(
        tmp_path,
        name,
        {"metal": _M4, "marker_datatype": 14, "prefix": "M4", "open_body": open_rm4},
        {"metal": _M5, "marker_datatype": 15, "prefix": "M5", "y": 5000},
    )


def _mixed_ref(
    tmp_path: Path, name: str, *, m4: str = "rm4", m5: str = "tm11k", l5: str = "6u"
) -> Path:
    ref = tmp_path / f"{name}.spice"
    ref.write_text(_MIXED_REF.format(m4=m4, m5=m5, l5=l5))
    return ref


def _via_chain_gds(
    tmp_path: Path,
    name: str = "chain",
    *,
    delete_via: int | None = None,
    runs: int = _RUNS,
) -> str:
    """The consumer's ``vdaisy_v4``: ``runs`` fully marked horizontal runs
    alternating Metal4 / Metal5, each consecutive pair joined by exactly one
    minimum Via4 in a pad beyond the run end, with a labelled lead off the
    via-free end of the first (``S2``) and last (``S1``) run."""

    def draw(layout, top):
        for k in range(runs):
            y = k * _PITCH
            metal = _CHAIN_METALS[k % 2]
            _box(top, layout, metal, 0, 0, y, _RUN, y + _WIDTH)
            _box(top, layout, *_MARKERS[metal], 0, y, _RUN, y + _WIDTH)
        for k in range(runs - 1):
            mid = k * _PITCH + _WIDTH + (_PITCH - _WIDTH) // 2
            x = _RUN if k % 2 == 0 else -_PAD
            lower, upper = _CHAIN_METALS[k % 2], _CHAIN_METALS[1 - k % 2]
            _box(top, layout, lower, 0, x, k * _PITCH, x + _PAD, mid + _VIA // 2 + _ENC)
            _box(
                top,
                layout,
                upper,
                0,
                x,
                mid - _VIA // 2 - _ENC,
                x + _PAD,
                (k + 1) * _PITCH + _WIDTH,
            )
            if k != delete_via:
                _box(
                    top,
                    layout,
                    _VIA4,
                    0,
                    x + _HALO,
                    mid - _VIA // 2,
                    x + _HALO + _VIA,
                    mid + _VIA // 2,
                )
        last = runs - 1
        for run, side, pin in ((0, -1, "S2"), (last, 1 if last % 2 == 0 else -1, "S1")):
            metal = _CHAIN_METALS[run % 2]
            y = run * _PITCH
            x1, x2 = (_RUN, _RUN + _LEAD) if side > 0 else (-_LEAD, 0)
            _box(top, layout, metal, 0, x1, y, x2, y + _WIDTH)
            _label(top, layout, metal, pin, (x1 + x2) // 2, y + _WIDTH // 2)

    return _write(tmp_path, name, "CHAIN", draw)


def _via_chain_ref(tmp_path: Path, *, runs: int = _RUNS) -> Path:
    cards = []
    for k in reversed(range(runs)):
        a = "S1" if k == runs - 1 else f"v{k}"
        b = "S2" if k == 0 else f"v{k - 1}"
        cards.append(f"R{k} {a} {b} {_MODELS[_CHAIN_METALS[k % 2]]} l=6u w=1u")
    ref = tmp_path / "chain.spice"
    ref.write_text(".subckt CHAIN S1 S2\n" + "\n".join(cards) + "\n.ends\n")
    return ref


def _series_gds(
    tmp_path: Path, name: str = "series", *, delete_right_via: bool = False
) -> str:
    """``rm4`` LEFT-MID on Metal4 in series with ``tm11k`` MID-RIGHT on Metal5,
    all three ports on Metal4: MID through the Via4 landing on both left
    terminals, RIGHT through a second Via4 down to a Metal4 stub."""

    def draw(layout, top):
        _box(top, layout, _M4, 0, 0, 0, 12000, 1000)
        _box(top, layout, *_RM4_MK, 3000, 0, 9000, 1000)
        _box(top, layout, _M5, 0, 9000, 0, 24000, 1000)
        _box(top, layout, *_TM_MK, 12000, 0, 18000, 1000)
        _box(top, layout, _VIA4, 0, 10370, 370, 10630, 630)
        _box(top, layout, _M4, 0, 21000, 0, 24000, 1000)
        if not delete_right_via:
            _box(top, layout, _VIA4, 0, 22370, 370, 22630, 630)
        for name, x in (("LEFT", 1500), ("MID", 10500), ("RIGHT", 22500)):
            _label(top, layout, _M4, name, x, 500)

    return _write(tmp_path, name, "SER", draw)


_SERIES_REF = (
    ".subckt SER LEFT MID RIGHT\n"
    "R1 LEFT MID rm4 l=6u w=1u\n"
    "R2 MID RIGHT tm11k l=6u w=1u\n"
    ".ends\n"
)


def _series_ref(tmp_path: Path) -> Path:
    ref = tmp_path / "series.spice"
    ref.write_text(_SERIES_REF)
    return ref


def _request(
    gds,
    reference,
    top,
    *,
    classes=_BOTH,
    metal_top: str | None = "11K",
    anchor: bool | None = True,
) -> dict:
    layout = {"file": gds, "deck": "gf180mcu", "top": top}
    if metal_top is not None:
        layout["deck_options"] = {"metal_top": metal_top}
    options = {}
    if classes is not None:
        options["compare_parameters"] = {name: _L_W for name in classes}
    if anchor is not None:
        options["anchor_top_level_pins"] = anchor
    return {
        "layout": layout,
        "reference": {
            "netlist": str(reference),
            "top": top,
            "form": "subckt-call",
            "deck": "gf180mcu",
        },
        "options": options,
    }


def _lvs(request: dict) -> dict:
    return run_lvs(json.dumps(request))


def _categories(report: dict) -> set[str]:
    return {m["category"] for m in report["mismatches"]}


def _entries(report: dict, category: str) -> list[dict]:
    return [m for m in report["mismatches"] if m["category"] == category]


def _assert_counts(report: dict, devices: int, nets: int, pins: int) -> None:
    for key, expected in (("devices", devices), ("nets", nets), ("pins", pins)):
        assert report["counts"][key] == {
            "layout": expected,
            "reference": expected,
            "matched": expected,
        }, report


def _assert_anchored(report: dict, pins: int) -> None:
    assert report["top_level_pin_anchoring"] == {
        "enabled": True,
        "anchored_pin_count": pins,
    }, report


# --------------------------------------------------------------------------- #
# Positive rows: the mixed cell, a shared net through a Via4 stack, the chain.
# --------------------------------------------------------------------------- #


def test_mixed_rm4_and_tm11k_cell_matches_in_one_curated_run(tmp_path):
    """One marked Metal4 ``rm4`` and one marked Metal5 ``tm11k`` in one cell,
    each with labelled terminals, match a ``subckt-call`` reference with one
    card of each class under ``metal_top = 11K``, with pin anchoring on and
    ``L``/``W`` compared: 2/2 devices, 4/4 nets, 4/4 named pins."""
    report = _lvs(_request(_mixed_gds(tmp_path), _mixed_ref(tmp_path, "ref"), "RES"))

    assert report["status"] == "match", report
    _assert_counts(report, devices=2, nets=4, pins=4)
    _assert_anchored(report, pins=4)
    assert report["options"]["compare_parameters"] == {name: _L_W for name in _BOTH}
    assert report["options"]["anchor_top_level_pins"] is True


def test_rm4_and_tm11k_share_one_net_through_a_via4_stack(tmp_path):
    """The series cell -- ``rm4`` LEFT-MID on Metal4, ``tm11k`` MID-RIGHT on
    Metal5, RIGHT brought back down to Metal4 -- matches with all three ports
    anchored: the curated deck's Via4 joins Metal4 to Metal5 on both ends."""
    report = _lvs(_request(_series_gds(tmp_path), _series_ref(tmp_path), "SER"))

    assert report["status"] == "match", report
    _assert_counts(report, devices=2, nets=3, pins=3)
    _assert_anchored(report, pins=3)


def test_via_chain_with_one_minimum_via4_per_turn_matches(tmp_path):
    """The consumer's ``vdaisy_v4`` shape: four fully marked runs alternating
    Metal4 (``rm4``) / Metal5 (``tm11k``), joined by three single minimum
    Via4 cuts, match a reference of four series cards alternating the two
    classes. Every run extracts at its drawn 6 x 1 um and every via joins."""
    report = _lvs(_request(_via_chain_gds(tmp_path), _via_chain_ref(tmp_path), "CHAIN"))

    assert report["status"] == "match", report
    _assert_counts(report, devices=_RUNS, nets=_RUNS + 1, pins=2)
    _assert_anchored(report, pins=2)


# --------------------------------------------------------------------------- #
# Negative controls: each must report `mismatch`.
# --------------------------------------------------------------------------- #


def test_doubled_tm11k_reference_length_is_a_mismatch(tmp_path):
    """Control (a): the ``tm11k`` card at ``l=12u`` against a 6 um body is a
    ``device.property` mismatch on ``l_um`` with ``L`` compared."""
    report = _lvs(
        _request(_mixed_gds(tmp_path), _mixed_ref(tmp_path, "dbl", l5="12u"), "RES")
    )

    assert report["status"] == "mismatch", report
    (entry,) = _entries(report, "device.property")
    assert entry["severity"] == "error"
    assert entry["device"]["class"] == "tm11k"
    assert entry["property"] == {"name": "l_um", "layout": 6.0, "reference": 12.0}


def test_rm4_tm11k_class_swap_in_the_reference_is_a_mismatch(tmp_path):
    """Control (b): the reference naming ``tm11k`` on the Metal4 nets and
    ``rm4`` on the Metal5 nets leaves both devices unmatched by class -- with
    the pins anchored, the comparer cannot permute the two terminals."""
    report = _lvs(
        _request(
            _mixed_gds(tmp_path),
            _mixed_ref(tmp_path, "swap", m4="tm11k", m5="rm4"),
            "RES",
        )
    )

    assert report["status"] == "mismatch", report
    assert _entries(report, "device.class")
    assert report["counts"]["devices"] == {"layout": 2, "reference": 2, "matched": 0}
    assert report["counts"]["nets"]["matched"] == 0
    assert report["counts"]["pins"]["matched"] == 4


def test_open_rm4_body_is_a_mismatch(tmp_path):
    """Control (c): a 0.5 um gap through the marked Metal4 body leaves no
    ``rm4`` to pair with the reference card -- one unmatched reference
    device, two unmatched nets."""
    report = _lvs(
        _request(
            _mixed_gds(tmp_path, "open", open_rm4=True),
            _mixed_ref(tmp_path, "ref"),
            "RES",
        )
    )

    assert report["status"] == "mismatch", report
    (entry,) = _entries(report, "device.unmatched")
    assert entry["side"] == "reference"
    assert entry["device"]["class"].lower() == "rm4"
    assert report["counts"]["devices"] == {"layout": 1, "reference": 2, "matched": 1}
    assert report["counts"]["nets"] == {"layout": 4, "reference": 4, "matched": 2}


@pytest.mark.parametrize("delete_via", [0, 1, 2], ids=["bottom", "middle", "top"])
def test_deleted_via4_in_the_chain_is_a_mismatch(tmp_path, delete_via):
    """Control (d): removing any one of the chain's three Via4 cuts splits the
    chain into two nets -- one unmatched device and a ``net.split`` finding,
    with both ports still anchored."""
    report = _lvs(
        _request(
            _via_chain_gds(tmp_path, f"del{delete_via}", delete_via=delete_via),
            _via_chain_ref(tmp_path),
            "CHAIN",
        )
    )

    assert report["status"] == "mismatch", report
    assert _entries(report, "device.unmatched")
    assert _entries(report, "net.split")
    assert report["counts"]["devices"] == {
        "layout": _RUNS,
        "reference": _RUNS,
        "matched": _RUNS - 1,
    }
    assert report["counts"]["nets"] == {
        "layout": _RUNS + 2,
        "reference": _RUNS + 1,
        "matched": _RUNS,
    }
    _assert_anchored(report, pins=2)


def test_deleted_right_via4_under_a_port_is_a_mismatch_when_anchored(tmp_path):
    """Control (d) on the series cell: the Via4 that brings RIGHT down to
    Metal4 is deleted, leaving the RIGHT stub an isolated net with no device.
    Anchored, RIGHT is asserted to be the reference's RIGHT node, so the
    ``tm11k`` and the stub net are both unmatched."""
    report = _lvs(
        _request(
            _series_gds(tmp_path, "del", delete_right_via=True),
            _series_ref(tmp_path),
            "SER",
        )
    )

    assert report["status"] == "mismatch", report
    assert _entries(report, "device.unmatched")
    assert _entries(report, "net.unmatched")
    assert _entries(report, "hints.rejected")
    assert report["counts"]["devices"] == {"layout": 2, "reference": 2, "matched": 1}
    assert report["counts"]["nets"] == {"layout": 4, "reference": 3, "matched": 2}
    _assert_anchored(report, pins=3)


# --------------------------------------------------------------------------- #
# Why the recorded request carries both options: each off is a false pass.
# --------------------------------------------------------------------------- #


def test_doubled_tm11k_length_is_a_false_match_without_compare_parameters(tmp_path):
    """Without ``options.compare_parameters`` resistor ``L``/``W`` take no part
    in the compare: the same doubled card reads ``match``, disclosed only by
    the ``device.geometry_not_compared`` warning."""
    report = _lvs(
        _request(
            _mixed_gds(tmp_path),
            _mixed_ref(tmp_path, "dbl", l5="12u"),
            "RES",
            classes=None,
        )
    )

    assert report["status"] == "match", report
    assert "device.geometry_not_compared" in _categories(report)
    assert _entries(report, "device.geometry_not_compared")[0]["severity"] == "warning"
    assert not _entries(report, "device.property")


def test_class_swap_is_a_false_match_without_pin_anchoring(tmp_path):
    """With ``anchor_top_level_pins`` off the two 2-terminal resistors are
    topologically interchangeable: the class-swapped reference of control (b)
    reads ``match``, every pin paired by permutation rather than by name."""
    report = _lvs(
        _request(
            _mixed_gds(tmp_path),
            _mixed_ref(tmp_path, "swap", m4="tm11k", m5="rm4"),
            "RES",
            anchor=False,
        )
    )

    assert report["status"] == "match", report
    assert report["top_level_pin_anchoring"] == {
        "enabled": False,
        "anchored_pin_count": 0,
    }
    assert report["counts"]["devices"] == {"layout": 2, "reference": 2, "matched": 2}


def test_deleted_right_via4_under_a_port_is_a_false_match_without_pin_anchoring(
    tmp_path,
):
    """The documented #8371 hazard, reproduced: with anchoring off the
    isolated RIGHT stub is left unmatched and an anonymous net is paired with
    the reference RIGHT, so the deleted via reads ``match`` (exit 0)."""
    report = _lvs(
        _request(
            _series_gds(tmp_path, "del", delete_right_via=True),
            _series_ref(tmp_path),
            "SER",
            anchor=False,
        )
    )

    assert report["status"] == "match", report
    assert report["top_level_pin_anchoring"] == {
        "enabled": False,
        "anchored_pin_count": 0,
    }
    assert report["counts"]["devices"] == {"layout": 2, "reference": 2, "matched": 2}
    assert report["counts"]["nets"] == {"layout": 4, "reference": 3, "matched": 4}


# --------------------------------------------------------------------------- #
# The Metal5 flavour is selected by `metal_top`, never guessed.
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("reference_model", "status"),
    [("tm11k", "mismatch"), ("tm9k", "match")],
    ids=["tm11k-ref", "tm9k-ref"],
)
def test_default_metal_top_selects_tm9k_not_tm11k(tmp_path, reference_model, status):
    """With ``layout.deck_options`` unset the deck's default ``metal_top`` is
    ``9K``, so the same marked Metal5 strip extracts as ``tm9k``: a reference
    naming ``tm9k`` matches and one naming ``tm11k`` is a flavour mismatch,
    even though both flavours share 0.04 ohm/sq."""
    classes = ("rm4", reference_model)
    request = _request(
        _mixed_gds(tmp_path),
        _mixed_ref(tmp_path, reference_model, m5=reference_model),
        "RES",
        classes=classes,
        metal_top=None,
    )
    assert "deck_options" not in request["layout"]
    report = _lvs(request)

    assert report["status"] == status, report
    if status == "match":
        _assert_counts(report, devices=2, nets=4, pins=4)
        assert not _entries(report, "device.flavour_mismatch")
    else:
        (entry,) = _entries(report, "device.flavour_mismatch")
        assert entry["details"]["option"] == "metal_top"
        assert entry["details"]["selected_class"] == "tm9k"
        assert _entries(report, "device.class")
        assert report["counts"]["devices"] == {
            "layout": 2,
            "reference": 2,
            "matched": 1,
        }
