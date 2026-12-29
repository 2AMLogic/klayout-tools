"""`klt sim --check-models` on ``if``/``unless``-gated extraction (#10341):
gf180mcuA's ``rm3``/``rm4``. The rest of the verb is
``test_sim_check_models_cli.py``; the reader is ``test_pdk_option_gate.py``.
"""

from __future__ import annotations

import json

from helpers.pdk_option_fixtures import (
    GATED_METAL_RESISTORS,
    MIMCAP_EXTRACTION,
    RES_EXTRACTION,
    VARIANT,
    runner_with,
)
from helpers.pdk_option_sim_fixtures import store, write_body
from klayout_tools.cli import main
from klayout_tools.sim_pdk_option_check import check_netlist

_RES_DECK = "libs.tech/klayout/tech/lvs/rule_decks/res_extraction.lvs"


def _gated(tmp_path, monkeypatch, res_deck, **runner):
    """The fixture install with variant D bound to ``runner_with(**runner)``
    and ``res_deck`` as its resistor deck."""
    return store(
        tmp_path,
        monkeypatch,
        runner=runner_with(**runner),
        rule_decks={
            "res_extraction.lvs": res_deck,
            "mimcap_extraction.lvs": MIMCAP_EXTRACTION,
        },
    )


def _probe(tmp_path, *models, name="probe.spice"):
    """A netlist instantiating each of ``models`` once, as the issue's probes do."""
    cards = "".join(f"XR{i} a 0 {model}\n" for i, model in enumerate(models, 1))
    return write_body(tmp_path, f"t\n{cards}.end\n", name)


def test_cli_check_models_warns_on_an_unless_gated_model(tmp_path, monkeypatch, capsys):
    """gf180mcuA's probe: ``metal_level=3LM`` builds neither ``rm3`` nor
    ``rm4``, which ``sm141064.ngspice`` defines for every variant."""
    _gated(
        tmp_path, monkeypatch, RES_EXTRACTION + GATED_METAL_RESISTORS, metal_level="3LM"
    )
    netlist = _probe(tmp_path, "rm1", "rm4", "rm3")

    exit_code = main(["sim", "--check-models", netlist, "--pdk", VARIANT])
    out = capsys.readouterr().out
    assert exit_code == 0
    assert "klt sim --check-models: findings (pdk gf180mcuD" in out
    assert "capability: known -- metal_level=3LM" in out
    assert "instantiates 'rm4', which PDK variant gf180mcuD does not build" in out
    assert "selects metal_level=3LM, and the variant's rule decks extract 'rm4'" in out
    assert out.count("diagnostic: warning model_option_excluded") == 2

    exit_code = main(
        ["sim", "--check-models", netlist, "--pdk", VARIANT, "--format", "json"]
    )
    report = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert report["status"] == "findings"
    assert [
        (d["model"], d["option"], d["selected"], d["required"])
        for d in report["diagnostics"]
    ] == [
        ("rm4", "metal_level", "3LM", ["5LM", "6LM"]),
        ("rm3", "metal_level", "3LM", ["4LM", "5LM", "6LM"]),
    ]
    assert [d["evidence"] for d in report["diagnostics"]] == [
        ["libs.tech/klayout/tech/lvs/run_lvs.py", _RES_DECK]
    ] * 2
    assert report["unjudged"] == []


def test_cli_check_models_keeps_a_gated_model_the_variant_builds_clean(
    tmp_path, monkeypatch, capsys
):
    """gf180mcuD's probe: at ``metal_level=5LM`` every gated resistor but
    ``rm5`` is built, and the unconditional ``rm1`` never warns."""
    _gated(tmp_path, monkeypatch, RES_EXTRACTION + GATED_METAL_RESISTORS)
    netlist = _probe(tmp_path, "rm1", "rm3", "rm4")

    exit_code = main(
        ["sim", "--check-models", netlist, "--pdk", VARIANT, "--format", "json"]
    )

    report = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert report["status"] == "clean"
    assert report["diagnostics"] == [] and report["unjudged"] == []
    (metal,) = [
        o for o in report["capability"]["options"] if o["option"] == "metal_level"
    ]
    assert metal["selected"] == "5LM"
    assert {"rm1", "rm3", "rm4"}.isdisjoint(metal["excluded"])


def test_cli_check_models_keeps_a_model_behind_an_unbound_gate_clean(
    tmp_path, monkeypatch, capsys
):
    """``CONSIDER_DN_DW_FEATURES`` is no runner option, so ``nplus_u`` keeps
    its ``clean`` verdict on every variant."""
    gate = (
        "if CONSIDER_DN_DW_FEATURES\n"
        "  extract_devices(resistor_with_bulk('nplus_u_dw', 60, BResistor),\n"
        "                  { 'R' => nplus_u_dw_layer, 'C' => nplus_cont })\n"
        "else\n"
        "  extract_devices(resistor_with_bulk('nplus_u', 60, BResistor),\n"
        "                  { 'R' => nplus_u_layer, 'C' => nplus_cont })\n"
        "end\n"
    )
    info = _gated(tmp_path, monkeypatch, RES_EXTRACTION + gate)

    report = check_netlist(_probe(tmp_path, "nplus_u", "rm1"), pdk=info)

    assert report["status"] == "clean"
    assert report["diagnostics"] == [] and report["unjudged"] == []


def test_cli_check_models_lists_a_model_behind_an_unread_gate_as_unjudged(
    tmp_path, monkeypatch, capsys
):
    """A gate on an option whose condition is not read is disclosed, never
    passed as ``clean``."""
    gate = (
        "if METAL_LEVEL == '5LM' && CONSIDER_DN_DW_FEATURES\n"
        "  extract_devices(resistor('rm5', 0.09, NResistor), { 'R' => r })\n"
        "end\n"
    )
    _gated(tmp_path, monkeypatch, RES_EXTRACTION + gate)
    netlist = _probe(tmp_path, "rm5")

    exit_code = main(
        ["sim", "--check-models", netlist, "--pdk", VARIANT, "--format", "json"]
    )

    report = json.loads(capsys.readouterr().out)
    assert exit_code == 4
    assert report["status"] == "not_checked"
    assert report["diagnostics"] == []
    assert [(e["model"], e["option"], e["reason"]) for e in report["unjudged"]] == [
        ("rm5", "metal_level", "option_unknown")
    ]
