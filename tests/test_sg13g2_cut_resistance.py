"""SG13G2 per-cut resistances through `klt extract --resistance-graph` (issue
#9895).

The deck curates the nominal per-cut value of every landing its graph models
(the table itself is checked in `tests/test_parasitic_cut_resistance.py`), so
the two-terminal Via1 fixture selects the graph pair resistance without
`--resistance-graph-r-cut`. These tests keep the override, the caps and the
two-terminal selection rule pinned on that deck, and keep the
`via_resistance_unknown` fallback covered by serving `klt extract` the same
deck with `cuts` removed. `tests/test_extract_resistance_graph.py` sits at
its file-size ceiling, so they live here.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from helpers.extract_inverter_fixtures import _make_sg13g2_inverter_layout
from helpers.resistance_graph_fixtures import (
    drop_sg13g2_cuts,
    make_sg13g2_two_level_layout,
)
from test_extract import _write_gds, run_extract

_SG13G2_METAL1_RS = 0.110  # sg13g2 PARASITICS Metal1 sheet resistance
_SG13G2_METAL2_RS = 0.088  # sg13g2 PARASITICS Metal2 sheet resistance
_SG13G2_VIA1_OHM = 9.0  # sg13g2 PARASITICS cuts, lower_metal_index 0
_SG13G2_CONT_OHM = 17.0  # sg13g2 PARASITICS diffusion_contacts, nominal
_SG13G2_STRIPS_OHM = _SG13G2_METAL1_RS * 4000 / 300 + _SG13G2_METAL2_RS * 2000 / 300


def _sg13g2_graph(tmp_path, layout=None, **kwargs):
    path = _write_gds(layout or make_sg13g2_two_level_layout(), tmp_path / "via.gds")
    report = run_extract(
        path,
        "sg13g2",
        output=str(tmp_path / "via.spice"),
        parasitics=True,
        resistance_graph=True,
        **kwargs,
    )
    (entry,) = report["parasitics"]["nets"]
    return entry, entry["resistance_graph"]


def test_sg13g2_two_level_net_selects_the_graph_value_with_the_curated_cut(
    tmp_path,
):
    """Default caps and no `--resistance-graph-r-cut`: the metal0->metal1
    landing takes the deck's 9 ohm Via1 row and the net solves `ok`. The
    selected resistance is the graph pair resistance, both strips in series
    plus the single cut; the legacy scalar keeps its meaning. The Cont shape
    touches only Metal1, so it is a terminal and never a landing."""
    entry, graph = _sg13g2_graph(tmp_path)
    assert graph["status"] == "ok"
    assert graph["diagnostics"] == []
    assert len(graph["terminals"]) == 2
    expected = _SG13G2_STRIPS_OHM + _SG13G2_VIA1_OHM
    assert graph["pair_resistance_ohm"][0][1] == pytest.approx(expected, rel=1e-6)
    assert (graph["resistance_source"], graph["resistance_source_reason"]) == (
        "graph",
        "two_terminal_graph",
    )
    assert graph["selected_resistance_ohm"] == graph["pair_resistance_ohm"][0][1]
    assert entry["resistance_ohm"] == pytest.approx(_SG13G2_STRIPS_OHM, abs=1e-4)
    assert graph["legacy_resistance_ohm"] == entry["resistance_ohm"]


@pytest.mark.parametrize(("r_cut", "cuts_ohm"), [(0.0, 0.0), (1.0, 1.0)])
def test_sg13g2_r_cut_override_replaces_the_deck_cut(tmp_path, r_cut, cuts_ohm):
    """`--resistance-graph-r-cut` still wins over the curated 9 ohm: 1 ohm
    replaces it and 0 stays an ideal via."""
    _, graph = _sg13g2_graph(tmp_path, resistance_graph_r_cut_ohm=r_cut)
    assert graph["status"] == "ok"
    assert graph["resistance_source"] == "graph"
    assert graph["selected_resistance_ohm"] == pytest.approx(
        _SG13G2_STRIPS_OHM + cuts_ohm, rel=1e-6
    )


def test_sg13g2_cap_fallback_keeps_the_legacy_scalar(tmp_path):
    """A cap below what the net needs still reports `graph_too_large` and
    keeps the legacy scalar, curated cut or not."""
    entry, graph = _sg13g2_graph(tmp_path, resistance_graph_caps={"max_terminals": 1})
    assert graph["status"] == "unsupported"
    assert [d["code"] for d in graph["diagnostics"]] == ["graph_too_large"]
    assert (graph["resistance_source"], graph["resistance_source_reason"]) == (
        "legacy",
        "graph_status_unsupported",
    )
    assert graph["selected_resistance_ohm"] == entry["resistance_ohm"]


def test_sg13g2_three_terminal_net_keeps_the_legacy_scalar(tmp_path):
    """A second Via2 on Metal2 alone adds a third terminal: the graph solves
    `ok`, but a scalar is selected only for exactly two terminals."""
    layout = make_sg13g2_two_level_layout()
    layout.cell("TOP").shapes(layout.layer(29, 0)).insert(kdb.Box(3000, 0, 3300, 300))
    entry, graph = _sg13g2_graph(tmp_path, layout)
    assert graph["status"] == "ok"
    assert len(graph["terminals"]) == 3
    assert (graph["resistance_source"], graph["resistance_source_reason"]) == (
        "legacy",
        "terminal_count_not_two",
    )
    assert graph["selected_resistance_ohm"] == entry["resistance_ohm"]


def test_uncurated_inter_metal_cut_keeps_the_unknown_via_diagnostic(
    tmp_path, monkeypatch
):
    """The deck's `cuts` removed: the metal0->metal1 landing has no per-cut
    resistance, so it stays unknown and the net `unsupported`."""
    drop_sg13g2_cuts(monkeypatch)
    entry, graph = _sg13g2_graph(tmp_path)
    assert graph["status"] == "unsupported"
    assert [d["code"] for d in graph["diagnostics"]] == ["via_resistance_unknown"]
    assert graph["resistance_source"] == "legacy"
    assert graph["selected_resistance_ohm"] == entry["resistance_ohm"]


def test_sg13g2_mos_source_drain_contacts_resolve_from_the_deck(tmp_path):
    """`alldiffcont`: a contacted MOS source/drain is an `nfet_sd`/`pfet_sd`
    -> metal0 landing. Each inverter supply net runs from its device face to
    the promoted pin through one 17 ohm cut, so the deck run exceeds the
    ideal-cut run by exactly that cut."""
    path = _write_gds(_make_sg13g2_inverter_layout(), tmp_path / "inv.gds")

    def graphs(r_cut):
        report = run_extract(
            path,
            "sg13g2",
            output=str(tmp_path / f"inv_{r_cut}.spice"),
            parasitics=True,
            resistance_graph=True,
            resistance_graph_r_cut_ohm=r_cut,
        )
        return {n["net"]: n["resistance_graph"] for n in report["parasitics"]["nets"]}

    nominal, ideal = graphs(None), graphs(0.0)
    for net in ("VGND", "VPWR"):
        for graph in (nominal[net], ideal[net]):
            assert graph["status"] == "ok"
            assert graph["resistance_source"] == "graph"
            assert [t.split("@")[0] for t in graph["terminals"]] == [
                "device",
                f"pin:{net}",
            ]
        assert ideal[net]["selected_resistance_ohm"] == pytest.approx(0.0, abs=1e-9)
        assert nominal[net]["selected_resistance_ohm"] - ideal[net][
            "selected_resistance_ohm"
        ] == pytest.approx(_SG13G2_CONT_OHM)
