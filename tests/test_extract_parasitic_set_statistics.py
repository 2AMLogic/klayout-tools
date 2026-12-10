"""`parasitics.set_statistics` membership, canonical stability and ordering
(issue #9674, Judge round 3).

Three properties the matched-set statistics must keep:

* **Membership is the selection.** Every net a `--parasitics-net-pattern`
  selected counts, including one with no emitted RC row (the sky130 inverter's
  `VPB`): it is listed in each `excluded_nets`, not silently dropped.
* **Counters stay out of the canonical view.** `net_ids` are kept in the raw
  report but normalized away with `net_id`, and no extraction counter decides
  which pair is reported.
* **Natural ordering never converts a digit run to an `int`.** A net label may
  carry more digits than Python will convert (4300 by default).
"""

from __future__ import annotations

import copy
from pathlib import Path

import pytest

from klayout_tools.evidence_canonicalize import canonicalize
from klayout_tools.extract import run_extract
from klayout_tools.extract_netselect import NetSelectors
from test_extract_parasitic_delay import _attach, _report, _star_net

_INVERTER = Path(__file__).parent / "corpus" / "sky130" / "sky130_fd_sc_hd__inv_1.gds"


def _net(name: str, c_ff: float, net_id: int, **kwargs) -> dict:
    return _star_net(name, c_ff=c_ff, net_id=net_id, legs=[("L", "A", 1.0)], **kwargs)


def _selectors(*patterns: str, selected: tuple[str, ...] = ()) -> NetSelectors:
    """Selectors as `NetSelectors.resolve` leaves them: ``selected`` is the
    resolved selection (exact names and pattern matches merged)."""
    return NetSelectors(
        parasitics_patterns=patterns, parasitics_nets=frozenset(selected) or None
    )


def _stats(report: dict) -> dict:
    return report["set_statistics"]


# ---------------------------------------------------------------------------
# Membership is the selection, not the nets that happened to emit RC
# ---------------------------------------------------------------------------


def test_a_selected_net_with_no_emitted_row_is_counted_and_excluded():
    # `VP*` selected VPB and VPWR; only VPWR emitted a row.
    report = _report(_net("VPWR", 0.4, 3))
    _attach(report, None, selectors=_selectors("VP*", selected=("VPB", "VPWR")))
    stats = _stats(report)
    assert stats["net_count"] == 2
    for key in ("c_ff", "r_ohm"):
        assert stats[key]["excluded_nets"] == ["VPB"]
    # One measured value: a zero spread and no pair, not a missing block.
    assert stats["c_ff"]["min"] == stats["c_ff"]["max"] == 0.4
    assert stats["c_ff"]["spread"] == 0.0
    assert stats["c_ff"]["worst_adjacent_pair"] is None


def test_every_selected_net_counts_when_several_emit_rows():
    report = _report(_net("VGND", 0.1, 1), _net("VPWR", 0.5, 3))
    _attach(report, None, selectors=_selectors("V*", selected=("VGND", "VPB", "VPWR")))
    stats = _stats(report)
    assert stats["net_count"] == 3
    assert stats["c_ff"]["spread"] == pytest.approx(0.4)
    assert stats["c_ff"]["excluded_nets"] == ["VPB"]
    # VPB is not a measured neighbour, so VGND and VPWR are the adjacent pair.
    assert stats["c_ff"]["worst_adjacent_pair"]["nets"] == ["VGND", "VPWR"]


def test_a_single_selected_net_gives_no_statistics():
    # One selected net is still one net, emitted or not.
    report = _report(_net("VPWR", 0.4, 3))
    _attach(report, None, selectors=_selectors("VP*", selected=("VPWR",)))
    assert "set_statistics" not in report


def test_selected_names_that_no_pattern_matches_are_not_members():
    # `--parasitics-net other` selects a net no pattern matched.
    report = _report(_net("VPWR", 0.4, 3), _net("other", 9.0, 7))
    _attach(
        report, None, selectors=_selectors("VP*", selected=("VPB", "VPWR", "other"))
    )
    stats = _stats(report)
    assert stats["net_count"] == 2
    assert stats["c_ff"]["excluded_nets"] == ["VPB"]


@pytest.fixture(scope="module")
def inverter_vp(tmp_path_factory) -> dict:
    return _inverter_report("VP*", tmp_path_factory.mktemp("vp"))


@pytest.fixture(scope="module")
def inverter_v(tmp_path_factory) -> dict:
    return _inverter_report("V*", tmp_path_factory.mktemp("v"))


def _inverter_report(pattern: str, out_dir: Path) -> dict:
    # The corpus inverter's VPB selects but emits no RC row. `output` keeps the
    # written netlist out of the tracked corpus directory.
    return run_extract(
        str(_INVERTER),
        "sky130",
        output=str(out_dir / "inv.spice"),
        parasitics=True,
        parasitics_net_patterns=[pattern],
        strict_net_patterns=True,
    )


def test_corpus_inverter_vp_pattern_reports_the_unmeasured_net(inverter_vp):
    parasitics = inverter_vp["parasitics"]
    assert parasitics["parasitics_nets"] == ["VPB", "VPWR"]
    assert [n["net"] for n in parasitics["nets"]] == ["VPWR"]
    stats = parasitics["set_statistics"]
    assert stats["net_count"] == 2
    assert stats["c_ff"]["excluded_nets"] == ["VPB"]
    assert stats["c_ff"]["spread"] == 0.0
    assert stats["c_ff"]["worst_adjacent_pair"] is None


def test_corpus_inverter_v_pattern_counts_all_three_selected_nets(inverter_v):
    parasitics = inverter_v["parasitics"]
    assert parasitics["parasitics_nets"] == ["VGND", "VPB", "VPWR"]
    assert parasitics["set_statistics"]["net_count"] == 3


# ---------------------------------------------------------------------------
# Extraction counters stay out of the canonical comparison
# ---------------------------------------------------------------------------


def _renumbered(value, offset: int):
    """A copy with every ``net_id`` and ``net_ids`` entry moved by ``offset``."""
    if isinstance(value, dict):
        return {
            key: (
                val + offset
                if key == "net_id" and isinstance(val, int)
                else [i + offset for i in val]
                if key == "net_ids"
                else _renumbered(val, offset)
            )
            for key, val in value.items()
        }
    if isinstance(value, list):
        return [_renumbered(item, offset) for item in value]
    return value


def test_renumbered_reports_canonicalize_equal_but_keep_the_raw_ids(inverter_v):
    pair = inverter_v["parasitics"]["set_statistics"]["c_ff"]["worst_adjacent_pair"]
    assert all(isinstance(i, int) for i in pair["net_ids"])  # raw report keeps them
    moved = _renumbered(inverter_v, 100)
    assert moved != inverter_v
    assert canonicalize(moved, "extract") == canonicalize(inverter_v, "extract")


def test_canonical_view_still_sees_a_real_change_in_the_measured_value(inverter_v):
    moved = _renumbered(inverter_v, 100)
    changed = copy.deepcopy(moved)
    changed["parasitics"]["set_statistics"]["c_ff"]["worst_adjacent_pair"]["delta"] += (
        1.0
    )
    assert canonicalize(changed, "extract") != canonicalize(inverter_v, "extract")


def test_identical_labels_pick_the_same_pair_whatever_their_net_ids():
    # Un-strapped islands share a label; swapping only their ids must not
    # change which pair is the worst one (100 vs 90 before ids left the key).
    def pair(ids: tuple[int, int, int]) -> dict:
        report = _report(
            _net("BUS0", 100.0, ids[0]),
            _net("BUS1", 0.0, ids[1]),
            _net("BUS1", 10.0, ids[2]),
        )
        _attach(report, None, selectors=_selectors("BUS*"))
        return _stats(report)["c_ff"]["worst_adjacent_pair"]

    first, swapped = pair((1, 2, 3)), pair((1, 3, 2))
    assert first["delta"] == swapped["delta"] == pytest.approx(100.0)
    assert first["nets"] == swapped["nets"] == ["BUS0", "BUS1"]


# ---------------------------------------------------------------------------
# Natural ordering never converts a digit run to an int
# ---------------------------------------------------------------------------


def test_a_net_name_with_a_digit_run_past_the_int_limit_still_orders():
    long_name = "bus" + "1" * 4301  # int() of that run raises on a default build
    report = _report(
        _net("bus2", 10.0, 1), _net("bus10", 20.0, 2), _net(long_name, 100.0, 3)
    )
    _attach(report, None, selectors=_selectors("bus*"))
    stats = _stats(report)
    # More significant digits is the bigger number: bus2 < bus10 < bus111...1.
    assert stats["c_ff"]["worst_adjacent_pair"]["nets"] == ["bus10", long_name]
    assert stats["c_ff"]["spread"] == pytest.approx(90.0)


def test_leading_zeros_do_not_change_the_numeric_order():
    report = _report(
        _net("bus02", 20.0, 1), _net("bus1", 10.0, 2), _net("bus10", 90.0, 3)
    )
    _attach(report, None, selectors=_selectors("bus*"))
    # bus1 < bus02 < bus10, so the biggest step is bus02 -> bus10.
    assert _stats(report)["c_ff"]["worst_adjacent_pair"]["nets"] == ["bus02", "bus10"]


def test_a_name_made_only_of_a_non_decimal_digit_does_not_crash():
    # "²".isdigit() is True but int("²") raises; \d does not match it.
    report = _report(_net("²", 1.0, 1), _net("1", 2.0, 2))
    _attach(report, None, selectors=_selectors("*"))
    assert _stats(report)["net_count"] == 2
