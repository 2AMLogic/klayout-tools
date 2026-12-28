"""The generated deck's read order in every include-closure reader (PR #11622,
review of ``a6d4af00``, issue #10657): the parameter file's and netlist's
inline includes are read first, then the ``.lib`` cards in deck order, with the
request's own ``PDK_ROOT``.
"""

from __future__ import annotations

import pytest

from helpers.tool_probes import requires_ngspice
from klayout_tools import (
    op_sanity,
    sim,
    sim_include_reader,
    sim_mismatch_closure,
    sim_model_bins,
    sim_xspice_bridge,
)
from klayout_tools import sim_mismatch_declarations as decl
from klayout_tools.sim_alter_scan import _included_elements
from klayout_tools.sim_errors import SimError
from klayout_tools.sim_mismatch_gate import GateError
from test_sim_include_deck_context import (
    FF,
    SS,
    _cards,
    _engine_value,
    _section,
    _write,
)

#: A process library that reaches ``early/`` before the netlist's own library,
#: in ``late/``, includes ``sel.inc``.
EARLIER_DIRECTORY = {
    "top.lib": _section("tt", ".include early/empty.inc\n"),
    "body.cir": ".lib late/cells.lib cells\nX1 a 0 dev\n",
    "late/cells.lib": _section("cells", ".include sel.inc\n"),
    "early/empty.inc": "* empty\n",
    "early/sel.inc": ".subckt dev a b q=1\nR1 a b 1k\n.ends\nVreal r 0 1\n",
    "late/sel.inc": ".subckt dev a b mm_ok=1\nR1 a b 1k\n.ends\nVother o 0 1\n",
}


def _deck(root):
    return [[(str(root / "top.lib"), "tt")]]


def test_declarations_read_the_netlist_library_after_the_process_library(tmp_path):
    _write(tmp_path, EARLIER_DIRECTORY)
    declared = decl.collect(
        str(tmp_path / "body.cir"),
        "mm_ok",
        sim.expand_corners({"process": ["tt"]}, []),
        "top.lib",
        lambda ref: str(tmp_path / ref) if ref else None,
    )
    assert declared["dev"] == {"q"}


def test_supply_preflight_reads_the_netlist_library_the_engine_does(tmp_path):
    _write(tmp_path, EARLIER_DIRECTORY)
    elements = _included_elements(str(tmp_path / "body.cir"), decks=_deck(tmp_path))
    assert elements is not None
    assert "vreal" in elements and "vother" not in elements


@requires_ngspice(min_major=46)
def test_a_request_pdk_root_scales_that_installations_sigma(tmp_path, monkeypatch):
    _write(
        tmp_path,
        {
            "top.lib": _section(FF, ".include $PDK_ROOT/sigma.inc\n"),
            "body.cir": "* body\n",
            "shell/sigma.inc": ".param s_mm = 1000\n",
            "pinned/sigma.inc": ".param s_mm = 3000\n",
        },
    )
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "shell"))

    @sim_include_reader.scoped_deck_env
    def pinned_cards():
        sim_include_reader.set_deck_pdk_root(str(tmp_path / "pinned"))
        return _cards(tmp_path, [FF])

    assert pinned_cards() == (("s_mm", 6000.0),)
    # The pin does not outlive the run.
    assert _cards(tmp_path, [FF]) == (("s_mm", 2000.0),)


@pytest.mark.parametrize(
    "card", [".lib n.lib inner // note", ".lib n.lib inner extra", ".incl params.inc"]
)
def test_a_file_bearing_card_is_followed_or_refused(tmp_path, card):
    _write(
        tmp_path,
        {
            "top.lib": _section(FF, f".param s_mm = 1000\n{card}\n"),
            "n.lib": _section("inner", ".param s_mm = 3000\n"),
            "params.inc": ".param s_mm = 3000\n",
            "body.cir": "* body\n",
        },
    )
    if card.endswith("note"):
        assert _cards(tmp_path, [FF]) == (("s_mm", 6000.0),)
    else:
        with pytest.raises(SimError, match="cannot read"):
            _cards(tmp_path, [FF])


@requires_ngspice(min_major=46)
def test_a_corner_using_a_sigma_unscaled_is_not_overwritten(tmp_path):
    _write(
        tmp_path,
        {
            "pf.inc": ".param s_mm = 3000\n",
            "top.lib": _section(FF, ".param s_mm = 1000\n")
            + _section(SS, ".param t_mm = 500\n"),
            "body.cir": "* body\n",
        },
    )
    assert _engine_value(tmp_path, [SS], param_file="pf.inc") == 3000
    points = sim.expand_corners({"process": [FF, SS]}, [])
    with pytest.raises(SimError, match="outside any mismatch section"):
        sim._resolve_mismatch_scale(
            {"mismatch_scale": 2},
            "ihp-sg13g2",
            corner_points=points,
            models={"lib": "top.lib", "param_file": "pf.inc"},
            request_dir=str(tmp_path),
            netlist_path=str(tmp_path / "body.cir"),
        )


def test_source_is_refused_when_the_libraries_reach_another_script(tmp_path):
    _write(
        tmp_path,
        {
            "top.lib": _section("tt", ".include branch/load.inc\n"),
            "body.cir": ".subckt u a\n.include cfg1/seed.inc\n.ends\n"
            ".lib late/n.lib n\n.control\nsource s.sp\n.endc\n",
            "cfg1/seed.inc": "* seed\n",
            "cfg1/branch/load.inc": "* load\n",
            "cfg1/branch/s.sp": "* 3000\n",
            "late/n.lib": _section("n", ".include here.inc\n"),
            "late/here.inc": "* here\n",
            "late/s.sp": "* 1000\n",
        },
    )
    with pytest.raises(GateError, match="may load"):
        sim_mismatch_closure.flatten(
            str(tmp_path / "body.cir"), deck_files=(None, _deck(tmp_path))
        )


def test_a_relative_source_after_a_source_is_refused(tmp_path):
    _write(
        tmp_path,
        {
            "body.cir": ".control\nsource /nowhere/choose.sp\nsource s.sp\n.endc\n",
            "s.sp": "* s\n",
        },
    )
    with pytest.raises(GateError, match="earlier `source`"):
        sim_mismatch_closure.flatten(str(tmp_path / "body.cir"))


def test_a_repeated_file_still_adds_its_directory(tmp_path):
    _write(
        tmp_path,
        {
            "a/seed.inc": "* seed\n",
            "c/later.inc": "* later\n",
            "b/p.inc": "R1 frombee 0 1k\n",
            "c/p.inc": "R1 fromsea 0 1k\n",
        },
    )
    (tmp_path / "b" / "seed.inc").symlink_to(tmp_path / "a" / "seed.inc")
    lines = op_sanity.expand_includes(
        [
            ".include a/seed.inc",
            ".include b/seed.inc",
            ".include c/later.inc",
            ".include p.inc",
        ],
        str(tmp_path),
        op_sanity.IncludeState(str(tmp_path)),
    )
    assert "R1 frombee 0 1k" in lines
    assert "R1 fromsea 0 1k" not in lines


#: The parameter file reaches ``first/`` before the netlist includes ``sel.inc``.
PARAM_DIRECTORY = {
    "pf/pf.inc": ".include ../first/seed.inc\n",
    "body.cir": ".include sel.inc\n",
    "first/seed.inc": "* seed\n",
    "first/sel.inc": "Vreal r 0 1\n",
    "sel.inc": "Vclk c 0 1\n",
}


def test_stimulus_and_bridge_scans_search_after_the_parameter_file(tmp_path):
    _write(tmp_path, PARAM_DIRECTORY)
    netlist, param = str(tmp_path / "body.cir"), str(tmp_path / "pf/pf.inc")
    assert sim._stimulus_existing_elements(netlist, param) == {"vreal"}
    texts = dict(sim_xspice_bridge.netlist_closure(netlist, param))
    assert str(tmp_path / "first" / "sel.inc") in texts
    assert str(tmp_path / "sel.inc") not in texts


def test_bin_preflight_reads_a_corner_that_names_its_own_library(tmp_path):
    _write(
        tmp_path,
        {
            "own.lib": _section(
                "tt", ".model nch.0 nmos lmin=1u lmax=2u wmin=1u wmax=2u\n"
            ),
        },
    )
    bins = sim_model_bins.parse_bins(None, decks=[[(str(tmp_path / "own.lib"), "tt")]])
    assert list(bins) == ["nch"]
