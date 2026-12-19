"""`parasitics.set_statistics` membership, canonical stability and ordering
(issue #9674, Judge rounds 3 and 4).

Three properties the matched-set statistics must keep:

* **Membership is the nets a pattern matched, by identity.** Every layout net a
  `--parasitics-net-pattern` matched counts once, including one with no emitted
  RC row (the sky130 inverter's `VPB`, or a same-labelled island next to a
  measured one): it is listed in each `excluded_nets`. A name requested only
  with `--parasitics-net`, or present in no layout net, is not a member.
* **Counters stay out of the canonical view.** `net_ids` are kept in the raw
  report but normalized away with `net_id`, and no extraction counter -- an
  island's `net_id` or an anonymous net's `\\$<n>` -- decides which pair is
  reported.
* **Natural ordering never converts a digit run to an `int`.** A net label may
  carry more digits than Python will convert (4300 by default).
"""

from __future__ import annotations

import copy
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.evidence_canonicalize import canonicalize
from klayout_tools.extract import run_extract
from klayout_tools.extract_netselect import NetSelectors
from test_extract_parasitic_delay import (
    _attach,
    _ladder_net,
    _report,
    _resolved,
    _star_net,
)

_INVERTER = Path(__file__).parent / "corpus" / "sky130" / "sky130_fd_sc_hd__inv_1.gds"


def _net(name: str, c_ff: float, net_id: int, **kwargs) -> dict:
    return _star_net(name, c_ff=c_ff, net_id=net_id, legs=[("L", "A", 1.0)], **kwargs)


def _selectors(
    report: dict, *patterns: str, unmeasured: dict[int, str] | None = None
) -> NetSelectors:
    """Selectors as `NetSelectors.resolve` leaves them: every `report` row a
    pattern matches, plus the matched nets that emitted no row (``unmeasured``,
    ``{net_id: name}``)."""
    selectors = _resolved(report, *patterns)
    selectors.parasitics_pattern_nets.update(unmeasured or {})
    return selectors


def _stats(report: dict) -> dict:
    return report["set_statistics"]


# ---------------------------------------------------------------------------
# Membership is the selection, not the nets that happened to emit RC
# ---------------------------------------------------------------------------


def test_a_selected_net_with_no_emitted_row_is_counted_and_excluded():
    # `VP*` matched VPB (id 2) and VPWR (id 3); only VPWR emitted a row.
    report = _report(_net("VPWR", 0.4, 3))
    _attach(report, None, selectors=_selectors(report, "VP*", unmeasured={2: "VPB"}))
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
    _attach(report, None, selectors=_selectors(report, "V*", unmeasured={2: "VPB"}))
    stats = _stats(report)
    assert stats["net_count"] == 3
    assert stats["c_ff"]["spread"] == pytest.approx(0.4)
    assert stats["c_ff"]["excluded_nets"] == ["VPB"]
    # VPB is not a measured neighbour, so VGND and VPWR are the adjacent pair.
    assert stats["c_ff"]["worst_adjacent_pair"]["nets"] == ["VGND", "VPWR"]


def test_a_single_selected_net_gives_no_statistics():
    # One selected net is still one net, emitted or not.
    report = _report(_net("VPWR", 0.4, 3))
    _attach(report, None, selectors=_selectors(report, "VP*"))
    assert "set_statistics" not in report


def test_a_same_labelled_island_with_no_row_is_a_member_of_its_own():
    # `V*` matched VGND (1) and two disconnected VPWR islands (3, 5); only 1 and
    # 3 emitted RC. Joining on the name would fold island 5 into island 3.
    report = _report(_net("VGND", 0.1, 1), _net("VPWR", 0.5, 3))
    _attach(report, None, selectors=_selectors(report, "V*", unmeasured={5: "VPWR"}))
    stats = _stats(report)
    assert stats["net_count"] == 3
    assert stats["c_ff"]["excluded_nets"] == ["VPWR"]  # the unmeasured one, once
    assert stats["c_ff"]["worst_adjacent_pair"]["nets"] == ["VGND", "VPWR"]


def test_a_requested_name_that_names_no_layout_net_is_not_a_member():
    # `--parasitics-net VP_MISSING` is in `parasitics_nets` and the glob matches
    # its spelling, but no layout net carries it, so it is not in the matches.
    report = _report(_net("VPWR", 0.4, 3))
    selectors = _selectors(report, "VP*")
    selectors.parasitics_nets = frozenset({"VPWR", "VP_MISSING"})
    _attach(report, None, selectors=selectors)
    assert "set_statistics" not in report  # VPWR is the one matched net


def test_an_exact_name_no_pattern_matched_is_not_a_member():
    report = _report(_net("VPWR", 0.4, 3), _net("VPB", 0.2, 2), _net("other", 9.0, 7))
    selectors = _selectors(report, "VP*")  # matches VPWR and VPB, not `other`
    selectors.parasitics_nets = frozenset({"VPB", "VPWR", "other"})
    _attach(report, None, selectors=selectors)
    assert _stats(report)["net_count"] == 2
    assert _stats(report)["c_ff"]["excluded_nets"] == []


@pytest.fixture(scope="module")
def inverter_vp(tmp_path_factory) -> dict:
    return _inverter_report("VP*", tmp_path_factory.mktemp("vp"))


@pytest.fixture(scope="module")
def inverter_v(tmp_path_factory) -> dict:
    return _inverter_report("V*", tmp_path_factory.mktemp("v"))


def _inverter_report(
    pattern: str, out_dir: Path, gds: Path = _INVERTER, **kwargs: object
) -> dict:
    # The corpus inverter's VPB selects but emits no RC row. `output` keeps the
    # written netlist out of the tracked corpus directory.
    return run_extract(
        str(gds),
        "sky130",
        output=str(out_dir / "inv.spice"),
        parasitics=True,
        parasitics_net_patterns=[pattern],
        strict_net_patterns=True,
        **kwargs,
    )


@pytest.fixture(scope="module")
def inverter_two_vpwr(tmp_path_factory) -> dict:
    """The corpus inverter with its one `VPB` label renamed `VPWR`: `V*` then
    matches VGND and two disconnected VPWR islands, and only one island emits RC."""
    out = tmp_path_factory.mktemp("two_vpwr")
    layout = kdb.Layout()
    layout.read(str(_INVERTER))
    relabelled = 0
    for cell in layout.each_cell():
        for layer in layout.layer_indexes():
            for shape in cell.shapes(layer).each(kdb.Shapes.STexts):
                if shape.text_string == "VPB":
                    shape.text_string = "VPWR"
                    relabelled += 1
    assert relabelled == 1
    layout.write(str(out / "inv_two_vpwr.gds"))
    return _inverter_report("V*", out, out / "inv_two_vpwr.gds")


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


def test_corpus_inverter_a_requested_name_absent_from_the_layout_adds_nothing(
    tmp_path,
):
    # `A*` matches only A; `--parasitics-net A_MISSING` names no layout net.
    report = _inverter_report("A*", tmp_path, parasitics_nets=["A_MISSING"])
    parasitics = report["parasitics"]
    assert [n["net"] for n in parasitics["nets"]] == ["A"]
    assert "set_statistics" not in parasitics


def test_corpus_inverter_two_same_labelled_islands_count_separately(
    inverter_two_vpwr,
):
    parasitics = inverter_two_vpwr["parasitics"]
    assert [n["net"] for n in parasitics["nets"]] == ["VGND", "VPWR"]  # one VPWR row
    stats = parasitics["set_statistics"]
    assert stats["net_count"] == 3  # VGND and both VPWR islands
    assert stats["c_ff"]["excluded_nets"] == ["VPWR"]  # the island with no row
    assert stats["r_ohm"]["excluded_nets"] == ["VPWR"]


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
        _attach(report, None, selectors=_selectors(report, "BUS*"))
        return _stats(report)["c_ff"]["worst_adjacent_pair"]

    first, swapped = pair((1, 2, 3)), pair((1, 3, 2))
    assert first["delta"] == swapped["delta"] == pytest.approx(100.0)
    assert first["nets"] == swapped["nets"] == ["BUS0", "BUS1"]


def _anonymous_report(
    numbers: tuple[int, int, int], caps: tuple[float, float, float] = (1.0, 100.0, 2.0)
) -> dict:
    """A minimal extract report with three anonymous nets on M0.G, M1.G and
    M2.G. ``numbers`` are the ``\\$<n>`` counters the extractor happened to hand
    them; the layout itself is the same whatever they are."""
    names = [f"\\${n}" for n in numbers]
    rows = [
        _star_net(name, c_ff=c, net_id=n, legs=[(f"M{i}", "G", 1.0)])
        for i, (name, n, c) in enumerate(zip(names, numbers, caps, strict=True))
    ]
    block = {"nets": rows}
    _attach(block, None, selectors=_resolved(block, "\\$*"))
    return {
        "nets": [{"name": name} for name in names],
        "devices": [
            {"name": f"M{i}", "nets": {"G": name}} for i, name in enumerate(names)
        ],
        "parasitics": block,
    }


def _pair(report: dict) -> dict:
    return report["parasitics"]["set_statistics"]["c_ff"]["worst_adjacent_pair"]


def test_unmeasured_anonymous_nets_keep_the_same_canonical_exclusions():
    def canonical(numbers):
        report = _anonymous_report(numbers)
        block = report["parasitics"]
        selectors = _resolved(block, "\\$*")
        # Only M0 has an RC row and a computable delay; the other two nets
        # still have device terminals in the top-level extract report.
        block["nets"] = block["nets"][:1]
        block["nets"][0]["terminals"].append(
            {"device": "S", "terminal": "D", "leg_net": "sink", "resistance_ohm": 1}
        )
        report["devices"].append(
            {"name": "S", "nets": {"D": report["nets"][0]["name"]}}
        )
        report["warnings"] = _attach(block, ["M0.G"], selectors=selectors)
        return canonicalize(report, "extract")

    first = canonical((1, 2, 3))
    assert first == canonical((1, 3, 2))
    for metric in ("c_ff", "r_ohm", "delay_ps"):
        assert _stats(first["parasitics"])[metric]["excluded_nets"] == [
            "$anon<M1.G>",
            "$anon<M2.G>",
        ]


def test_delay_warnings_survive_anonymous_renumbering_and_row_reordering():
    def canonical(numbers):
        report = _anonymous_report(numbers)
        block = report["parasitics"]
        block["nets"].sort(key=lambda row: row["net"])
        report["warnings"] = _attach(
            block, ["M0.G"], selectors=_resolved(block, "\\$*")
        )
        return canonicalize(report, "extract")

    first = canonical((1, 2, 3))
    assert first == canonical((3, 2, 1))
    warnings = first["warnings"]
    assert len(warnings) == 2
    assert any("'$anon<M0.G>'" in w and "no sink" in w for w in warnings)
    assert any(
        "'$anon<M1.G>', '$anon<M2.G>'" in w
        and "none of the requested driver(s) M0.G" in w
        for w in warnings
    )


def test_permuting_anonymous_counters_does_not_change_the_canonical_report():
    first, permuted = _anonymous_report((1, 2, 3)), _anonymous_report((1, 3, 2))
    # Same layout, two counter assignments: the raw names differ but both reports
    # pair M0.G with M1.G (99 fF), not a counter-dependent pair (98 fF).
    assert _pair(first)["nets"] == ["\\$1", "\\$2"]
    assert _pair(permuted)["nets"] == ["\\$1", "\\$3"]
    assert _pair(first)["delta"] == _pair(permuted)["delta"] == pytest.approx(99.0)
    canonical = canonicalize(first, "extract")
    assert canonical == canonicalize(permuted, "extract")
    assert _pair(canonical)["nets"] == ["$anon<M0.G>", "$anon<M1.G>"]


def test_loop_warning_keeps_the_reason_and_terminals_across_renumbering():
    def warning(name):
        net = _ladder_net(name, node_c_ff=[1.0, 2.0], seg_r_ohm=[3.0])
        net["segments"] *= 2  # a second path between the two nodes
        (message,) = _attach(_report(net), ["U0.A"])
        return message

    message = warning("\\$3")
    assert message == warning("\\$9")
    assert "'$anon<U0.A,U1.A>'" in message and "form a loop" in message


def test_a_real_change_in_the_measurement_still_differs_whatever_the_counters():
    caps = (1.0, 100.0, 250.0)  # M1.G -> M2.G is now the widest step (150 fF)
    base = canonicalize(_anonymous_report((1, 2, 3)), "extract")
    changed = canonicalize(_anonymous_report((1, 2, 3), caps), "extract")
    assert changed != base
    assert changed == canonicalize(_anonymous_report((1, 3, 2), caps), "extract")
    assert _pair(changed)["nets"] == ["$anon<M1.G>", "$anon<M2.G>"]
    assert _pair(changed)["delta"] == pytest.approx(150.0)


# ---------------------------------------------------------------------------
# Natural ordering never converts a digit run to an int
# ---------------------------------------------------------------------------


def test_a_net_name_with_a_digit_run_past_the_int_limit_still_orders():
    long_name = "bus" + "1" * 4301  # int() of that run raises on a default build
    report = _report(
        _net("bus2", 10.0, 1), _net("bus10", 20.0, 2), _net(long_name, 100.0, 3)
    )
    _attach(report, None, selectors=_selectors(report, "bus*"))
    stats = _stats(report)
    # More significant digits is the bigger number: bus2 < bus10 < bus111...1.
    assert stats["c_ff"]["worst_adjacent_pair"]["nets"] == ["bus10", long_name]
    assert stats["c_ff"]["spread"] == pytest.approx(90.0)


def test_leading_zeros_do_not_change_the_numeric_order():
    report = _report(
        _net("bus02", 20.0, 1), _net("bus1", 10.0, 2), _net("bus10", 90.0, 3)
    )
    _attach(report, None, selectors=_selectors(report, "bus*"))
    # bus1 < bus02 < bus10, so the biggest step is bus02 -> bus10.
    assert _stats(report)["c_ff"]["worst_adjacent_pair"]["nets"] == ["bus02", "bus10"]


def test_a_name_made_only_of_a_non_decimal_digit_does_not_crash():
    # "²".isdigit() is True but int("²") raises; \d does not match it.
    report = _report(_net("²", 1.0, 1), _net("1", 2.0, 2))
    _attach(report, None, selectors=_selectors(report, "*"))
    assert _stats(report)["net_count"] == 2
