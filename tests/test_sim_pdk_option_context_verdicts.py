"""Verdicts that depend on what surrounds a card or a declaration (#10314).

The request's parameter file and model-library sections may give a bare name a
value, a node list may be parenthesized, the runner may launch another runset
than the variant-named one, and the deck may overwrite the selected option.
"""

from __future__ import annotations

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from helpers.pdk_option_fixtures import DECK, deck_with, runner_with
from helpers.pdk_option_sim_fixtures import body, request, store
from klayout_tools import sim
from klayout_tools.pdk_option_devices import option_device_families
from klayout_tools.sim_errors import SimError
from klayout_tools.sim_pdk_option_check import (
    MODEL_OPTION_EXCLUDED_CODE,
    check_netlist,
    preflight,
)
from klayout_tools.sim_pdk_option_netlist import instance_models

pytestmark = pytest.mark.usefixtures("pdk_isolation")

_MODEL = "ppolyf_u_2k_6p0"
_ONE_K_MODEL = "ppolyf_u_1k_6p0"
_PROMOTE = (MODEL_OPTION_EXCLUDED_CODE,)
_PASSIVE = f"V1 in 0 1\nR1 in 0 {_MODEL}\n"


def _poly(info):
    (entry,) = [
        entry
        for entry in option_device_families(info)["options"]
        if entry["option"] == "poly_res"
    ]
    return entry


def _dry_run(tmp_path, *, library, param_file=None, netlist=_PASSIVE):
    """A promoted dry run over a request with its own model library."""
    (tmp_path / "models.lib").write_text(library, encoding="utf-8")
    models = {"pdk": "gf180mcuD", "lib": str(tmp_path / "models.lib")}
    if param_file is not None:
        (tmp_path / "params.spice").write_text(param_file, encoding="utf-8")
        models["param_file"] = str(tmp_path / "params.spice")
    path = request(
        tmp_path, netlist=netlist, models=models, corners={"process": ["nom"]}
    )
    return sim.run_sim(path, dry_run=True, fail_on_diagnostic=list(_PROMOTE))


@pytest.mark.parametrize(
    "library, param_file",
    [
        (f".lib nom\n.param {_MODEL}=1k\n.endl nom\n", None),
        (f".lib nom\n.param {_MODEL.upper()} = 1k\n.endl\n", None),
        (".lib nom\n.include values.inc\n.endl\n", None),
        (".lib nom\n.endl\n", f".param {_MODEL}=1k\n"),
    ],
)
def test_a_parameter_the_composed_deck_declares_does_not_trip_the_gate(
    tmp_path, monkeypatch, library, param_file
):
    store(tmp_path, monkeypatch)
    (tmp_path / "values.inc").write_text(f".param {_MODEL}=1k\n", encoding="utf-8")

    report = _dry_run(tmp_path, library=library, param_file=param_file)

    assert report["status"] == "valid"


@pytest.mark.parametrize(
    "library",
    [
        ".lib nom\n.param other=1k\n.endl\n",
        # Neither an unselected section nor a subcircuit's own parameter is
        # visible to a top-level card.
        f".lib hot\n.param {_MODEL}=1k\n.endl\n.lib nom\n.endl\n",
        f".lib nom\n.subckt s a b\n.param {_MODEL}=1k\n.ends\n.endl\n",
        # A control-language constant gives no card a value.
        f".lib nom\n.csparam {_MODEL}=1k\n.endl\n",
    ],
)
def test_a_library_that_does_not_declare_the_name_keeps_the_finding(
    tmp_path, monkeypatch, library
):
    store(tmp_path, monkeypatch)

    with pytest.raises(SimError) as excinfo:
        _dry_run(tmp_path, library=library)

    assert excinfo.value.code == MODEL_OPTION_EXCLUDED_CODE


@pytest.mark.parametrize(
    "card",
    [
        f"R1 (in 0) {_MODEL} l=1u w=1u",
        f"R1 (in 0){_MODEL}",
        f"R1 ( in , 0 ) {_MODEL}",
        f"R1 in,0 {_MODEL}",
        f"R1 (in 0) 1k {_MODEL}",
        f"C1 (in 0) {_MODEL}",
        f"D1 (in 0) {_MODEL}",
        f"J1 (d g s) {_MODEL}",
        f"M1 (d g s b) {_MODEL} w=1u",
        f"Q1 (c b e) {_MODEL}",
        f"Q1 (c b e s) {_MODEL}",
        f"X1 (in 0){_MODEL} w=1u",
        f"X1 (in 0) {_MODEL}",
    ],
)
def test_a_parenthesized_node_list_keeps_the_model_in_its_slot(card):
    assert instance_models(card + "\n") == [(card.split()[0], _MODEL)]


def test_parenthesized_nodes_reach_the_gate(tmp_path, monkeypatch):
    info = store(tmp_path, monkeypatch)
    netlist = body(
        tmp_path,
        f"V1 in 0 1\n.model {_MODEL} R (rsh=2000)\nR1 (in 0) {_MODEL} l=1u w=1u\n",
    )

    assert check_netlist(netlist, pdk=info)["instance_count"] == 1
    with pytest.raises(SimError):
        preflight(netlist, info, _PROMOTE)


def _swapped_deck():
    """A sibling variant-named runset whose branches are the other way round."""
    return (
        "POLY_RES = $poly_res || '1k'\ncase POLY_RES\nwhen '1k'\n"
        f"  extract_devices(resistor('{_MODEL}', 2000), {{}})\n"
        "when '2k'\n"
        f"  extract_devices(resistor('{_ONE_K_MODEL}', 1000), {{}})\n"
        "end\n"
    )


def _sibling(tmp_path, monkeypatch, runner):
    info = store(tmp_path, monkeypatch, runner=runner)
    lvs = tmp_path / "store" / "gf180mcuD" / "libs.tech" / "klayout" / "tech" / "lvs"
    (lvs / "gf180mcuD.lvs").write_text(_swapped_deck(), encoding="utf-8")
    return info


@pytest.mark.parametrize(
    "runner",
    [
        runner_with(),
        runner_with().replace(
            'run_check("gf180mcu.lvs", switches)', "run_check(DECK, switches)"
        ),
        runner_with().replace('"gf180mcu.lvs"', 'f"{arguments}.lvs"'),
    ],
)
def test_a_runset_the_runner_is_not_shown_to_launch_is_not_cited(
    tmp_path, monkeypatch, runner
):
    info = _sibling(tmp_path, monkeypatch, runner)

    capability = option_device_families(info)

    assert (capability["status"], capability["reason"]) == (
        "unknown",
        "runset_not_paired",
    )
    netlist = body(tmp_path, f"Xa in 0 0 {_ONE_K_MODEL}\nXb in 0 0 {_MODEL}\n")
    assert preflight(netlist, info, _PROMOTE) == []


def test_the_variant_named_runset_is_read_when_the_runner_launches_it(
    tmp_path, monkeypatch
):
    runner = runner_with().replace('"gf180mcu.lvs"', '"gf180mcuD.lvs"')
    info = _sibling(tmp_path, monkeypatch, runner)

    assert _poly(info)["excluded"] == {_ONE_K_MODEL: ["2k"]}


@pytest.mark.parametrize("runner", [runner_with(), None])
@pytest.mark.parametrize(
    "write",
    [
        "$poly_res = '2k'",
        "$poly_res ||= '2k'",
        "$poly_res += 'x' if true",
        "$poly_res[0] = '2'",
        "$poly_res << 'x'",
        "$poly_res.sub!('1', '2')",
        "$poly_res.replace('2k')",
        "$poly_res, other = '2k', 1",
        "other, $poly_res = 1, '2k'",
        "alias $poly_res $other",
        "global_variable_set(:$poly_res, '2k')",
    ],
)
def test_an_option_the_deck_overwrites_is_unknown(tmp_path, monkeypatch, write, runner):
    deck = deck_with().replace("# POLY_RES\n", f"# POLY_RES\n{write}\n")
    assert deck != DECK
    info = store(tmp_path, monkeypatch, runner=runner, deck=deck)

    entry = _poly(info)

    assert (entry["status"], entry["reason"]) == ("unknown", "option_value_rewritten")
    netlist = body(tmp_path, f"Xa in 0 0 {_ONE_K_MODEL}\nXb in 0 0 {_MODEL}\n")
    assert preflight(netlist, info, _PROMOTE) == []


@pytest.mark.parametrize(
    "write", ["POLY_RES = '2k'", "POLY_RES.replace('2k')", "POLY_RES << 'x'"]
)
def test_an_option_constant_the_deck_overwrites_is_unknown(
    tmp_path, monkeypatch, write
):
    deck = deck_with().replace("\n# MIM\n", f"\n{write}\n# MIM\n", 1)
    info = store(tmp_path, monkeypatch, deck=deck)

    assert _poly(info)["reason"] == "option_value_rewritten"


@pytest.mark.parametrize(
    "read",
    [
        "x = $poly_res == '2k'",
        "x = $poly_res != '2k'",
        "x = { $poly_res => 1 }",
        "x = $poly_res =~ /2k/",
        "x = POLY_RES >= '2k'",
        'logger.info("$poly_res = #{$poly_res}")',
        "# $poly_res = '2k'",
    ],
)
def test_reading_the_option_is_not_a_write(tmp_path, monkeypatch, read):
    deck = deck_with().replace("\n# MIM\n", f"\n{read}\n# MIM\n", 1)
    info = store(tmp_path, monkeypatch, deck=deck)

    assert _poly(info)["selected"] == "1k"


def test_a_netlist_without_a_model_reference_reads_no_runset(tmp_path, monkeypatch):
    info = store(tmp_path, monkeypatch)
    monkeypatch.setattr(
        "klayout_tools.sim_pdk_option_check.option_device_families",
        lambda pdk: pytest.fail("the runset was read"),
    )

    assert preflight(body(tmp_path, "V1 in 0 1\nR1 in 0 1k\n"), info, _PROMOTE) == []
