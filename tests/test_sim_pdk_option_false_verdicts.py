"""The option-exclusion check never asserts what it cannot show (#10314).

Each case here once produced a wrong verdict: a model named only in a
comment, a variant picked by sort order, an instance ``netlist_overrides``
removes before simulation, a conditional runner write, a commented or
non-exclusive rule-deck declaration, an unreadable netlist and a ``--pdk``
that a report reader silently ignored.
"""

from __future__ import annotations

import json
import os

import pytest

from helpers.pdk_option_fixtures import (
    MIMCAP_EXTRACTION,
    RES_EXTRACTION,
    VARIANT,
    make_option_pdk,
    runner_with,
)
from helpers.pdk_option_sim_fixtures import (
    LIB,
    TWO_K,
    request,
    store,
    warnings,
    write_body,
)
from klayout_tools import pdk, sim
from klayout_tools.cli import main
from klayout_tools.pdk_option_devices import option_device_families
from klayout_tools.pdk_option_runner import read_runner
from klayout_tools.sim_pdk_option_check import (
    MODEL_OPTION_EXCLUDED_CODE,
    check_netlist,
)
from klayout_tools.sim_pdk_option_netlist import instance_models

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)


def _poly(families):
    (entry,) = [e for e in families["options"] if e["option"] == "poly_res"]
    return entry


# --------------------------------------------------------------------------- #
# Element-card comments
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("marker", ["//", " //", " ;", " $"])
def test_a_model_named_in_a_trailing_comment_is_not_the_cards_model(marker):
    text = f"X1 in 0 divider{marker} ppolyf_u_2k_6p0\n"

    assert instance_models(text) == [("X1", "divider")]


def test_a_comment_does_not_swallow_a_continuation():
    text = "X1 in 0 // old_model\n* note\n+ ppolyf_u_2k_6p0 // why\n"

    assert instance_models(text) == [("X1", "ppolyf_u_2k_6p0")]


def test_continuations_after_a_semicolon_only_line_are_discarded():
    text = "R1 a b 1k\n; break\n+ xfoo ppolyf_u_2k_6p0\n"

    assert instance_models(text) == []


# --------------------------------------------------------------------------- #
# A variant nobody named
# --------------------------------------------------------------------------- #


def _two_variant_root(tmp_path, monkeypatch):
    store(tmp_path, monkeypatch)
    root = tmp_path / "store"
    make_option_pdk(root, variant="gf180mcuA")
    return root


def test_a_variant_picked_by_sort_order_excludes_nothing(tmp_path, monkeypatch):
    root = _two_variant_root(tmp_path, monkeypatch)
    info = pdk.find_pdk(root=str(root))

    families = option_device_families(info)

    assert info["alternative_variants"] == [VARIANT]
    assert (families["status"], families["reason"]) == (
        "unknown",
        "variant_not_selected",
    )


def test_a_request_naming_only_a_multi_variant_root_is_not_judged(
    tmp_path, monkeypatch
):
    root = _two_variant_root(tmp_path, monkeypatch)
    models = {"pdk_root": str(root), "lib": str(root / VARIANT / LIB)}
    path = request(tmp_path, models=models)

    report = sim.run_sim(
        path, dry_run=True, fail_on_diagnostic=[MODEL_OPTION_EXCLUDED_CODE]
    )

    assert warnings(report) == []


def test_the_pdk_environment_variable_names_the_variant(tmp_path, monkeypatch):
    root = _two_variant_root(tmp_path, monkeypatch)
    monkeypatch.setenv("PDK", VARIANT)

    assert option_device_families(pdk.find_pdk(root=str(root)))["status"] == "known"


# --------------------------------------------------------------------------- #
# netlist_overrides
# --------------------------------------------------------------------------- #

_WITH_DUT = """\
.subckt dut a b
Xbad a b 0 ppolyf_u_2k_6p0 r_length=10u r_width=2u
.ends
V1 in 0 1
Xdut in 0 dut
"""


def _overridden_request(tmp_path, netlist=_WITH_DUT):
    write_body(tmp_path, ".subckt dut a b\nR1 a b 1k\n.ends\n", name="repl.spice")
    override = {"subckt": [{"name": "dut", "replacement": "repl.spice"}]}
    return request(tmp_path, netlist, netlist_overrides=override)


def test_an_instance_the_override_removes_is_not_reported(tmp_path, monkeypatch):
    store(tmp_path, monkeypatch)

    report = sim.run_sim(
        _overridden_request(tmp_path),
        dry_run=True,
        fail_on_diagnostic=[MODEL_OPTION_EXCLUDED_CODE],
    )

    assert warnings(report) == []


def test_instances_the_override_keeps_are_still_reported(tmp_path, monkeypatch):
    store(tmp_path, monkeypatch)
    netlist = _WITH_DUT + "Xkept in 0 0 ppolyf_u_3k_6p0\n"

    report = sim.run_sim(_overridden_request(tmp_path, netlist), dry_run=True)

    assert [w["instances"] for w in warnings(report)] == [["Xkept"]]


# --------------------------------------------------------------------------- #
# Conditional runner writes
# --------------------------------------------------------------------------- #

#: Module-level code passing the mapping ``s`` to KLayout.
_FLAGS = (
    'flags = " ".join(f"-rd {k}={v}" for k, v in s.items())\n'
    'check_call(f"klayout -b -r gf180mcu.lvs {flags}", shell=True)\n'
)
_D_BINDING = '        switches["poly_res"] = "1k"\n        switches["mim_cap"] = "2"\n'


def _with_extra_in_branch_d(extra):
    """The fixture runner with ``extra`` appended to variant D's branch."""
    text = runner_with()
    assert text.count(_D_BINDING) == 3
    head, tail = text.rsplit(_D_BINDING, 1)
    return head + _D_BINDING + extra + tail


@pytest.mark.parametrize(
    "extra",
    [
        '        if arguments.get("--alternate", False):\n'
        '            switches["poly_res"] = "2k"\n',
        '        for item in arguments["--extra"]:\n'
        '            switches["poly_res"] = "2k"\n',
        '        switches["poly_res"] = arguments["--poly"]\n',
        '    if arguments.get("--alternate"):\n        switches["poly_res"] = "2k"\n',
        '        if arguments.get("--alternate"):\n'
        '            switches.update({"poly_res": "2k"})\n',
        '    switches.update(poly_res=arguments["--poly"])\n',
    ],
    ids=["nested_if", "loop", "non_literal", "after_the_chain", "update", "kwarg"],
)
def test_a_conditional_or_computed_write_leaves_the_option_unknown(tmp_path, extra):
    root = make_option_pdk(tmp_path / "pdks", runner=_with_extra_in_branch_d(extra))

    families = option_device_families(pdk.find_pdk(variant=VARIANT, root=str(root)))

    poly = _poly(families)
    assert (poly["status"], poly["reason"]) == ("unknown", "runner_binding_unreadable")
    assert poly["excluded"] == {}


@pytest.mark.parametrize(
    "condition, expected",
    [
        ('arguments["--variant"] == "D"', None),
        ('arguments["--variant"] == "A"', "1k"),
        ('not arguments["--variant"] == "D"', None),
        ('arguments["--variant"] == "A" or arguments["--variant"] == "D"', None),
        (
            'arguments["--variant"] == "gf180mcuD" or arguments["--variant"] == "D"',
            "2k",
        ),
        ('arguments["--variant"] == "A" and arguments["--x"]', "1k"),
        ('arguments["--variant"] == "D" and arguments["--x"]', None),
    ],
)
def test_a_write_is_read_by_what_the_variant_decides(condition, expected):
    body = (
        f's = {{}}\ns["poly_res"] = "1k"\nif {condition}:\n    s["poly_res"] = "2k"\n'
    )
    text = body + _FLAGS

    assert read_runner(text, VARIANT).bindings.get("poly_res") == expected


def test_a_later_unconditional_write_is_the_active_one():
    body = 's = {}\nif args.x:\n    s["poly_res"] = "2k"\ns["poly_res"] = "1k"\n'
    text = body + _FLAGS

    assert read_runner(text, VARIANT).bindings == {"poly_res": "1k"}


def test_an_unparsable_runner_hides_every_option():
    assert read_runner("if (:\n", VARIANT).hides("poly_res")


# --------------------------------------------------------------------------- #
# Rule-deck declarations
# --------------------------------------------------------------------------- #


def _families_over(tmp_path, res_deck):
    decks = {
        "res_extraction.lvs": res_deck,
        "mimcap_extraction.lvs": MIMCAP_EXTRACTION,
    }
    root = make_option_pdk(tmp_path / "pdks", rule_decks=decks)
    return option_device_families(pdk.find_pdk(variant=VARIANT, root=str(root)))


def _in_2k_branch(line):
    assert RES_EXTRACTION.count("when '2k'\n") == 1
    return RES_EXTRACTION.replace("when '2k'\n", f"when '2k'\n{line}\n")


_DECLARE = "extract_devices(resistor('{}', 42, NResistor), layers)"


@pytest.mark.parametrize(
    "line",
    [
        "  # " + _DECLARE.format("ghost"),
        "  x = 1 # " + _DECLARE.format("ghost"),
        "=begin\n" + _DECLARE.format("ghost") + "\n=end",
    ],
    ids=["full_line", "trailing", "block"],
)
def test_a_commented_declaration_declares_nothing(tmp_path, line):
    poly = _poly(_families_over(tmp_path, _in_2k_branch(line)))

    assert "ghost" not in poly["excluded"]
    assert "ghost" not in poly["values"]["2k"]
    assert "ppolyf_u_2k" in poly["excluded"]


@pytest.mark.parametrize(
    "outside",
    [
        _DECLARE.format("rm1"),
        "extract_devices(\n  resistor('RM1', 1, NResistor), layers)",
    ],
    ids=["one_line", "wrapped"],
)
@pytest.mark.parametrize("where", ["before", "after"])
def test_a_class_also_declared_outside_the_branches_is_not_excluded(
    tmp_path, outside, where
):
    deck = _in_2k_branch("  " + _DECLARE.format("rm1")).replace(
        "extract_devices(resistor('rm1', 0.09, NResistor),\n"
        "                { 'R' => rm1_res, 'C' => metal1_con })\n",
        "",
    )
    # Right after the `case`'s own `end`, too.
    deck = f"{outside}\n{deck}" if where == "before" else f"{deck}{outside}\n"

    poly = _poly(_families_over(tmp_path, deck))

    assert "rm1" not in poly["excluded"]
    assert "ppolyf_u_2k" in poly["excluded"]


def test_a_class_another_option_also_declares_is_not_excluded(tmp_path):
    deck = _in_2k_branch("  " + _DECLARE.format("cap_mim_2f0fF"))

    families = _families_over(tmp_path, deck)

    assert "cap_mim_2f0fF" not in _poly(families)["excluded"]


def test_one_declaration_under_two_values_stays_exclusive(tmp_path):
    deck = RES_EXTRACTION.replace("when '2k'\n", "when '2k', '2.5k'\n")

    poly = _poly(_families_over(tmp_path, deck))

    assert poly["excluded"]["ppolyf_u_2k"] == ["2.5k", "2k"]


# --------------------------------------------------------------------------- #
# The netlist-only and report-reading CLI forms
# --------------------------------------------------------------------------- #


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode-000 file")
def test_an_unreadable_netlist_is_a_structured_error(tmp_path, monkeypatch, capsys):
    store(tmp_path, monkeypatch)
    netlist = write_body(tmp_path, TWO_K)
    os.chmod(netlist, 0)

    exit_code = main(
        ["sim", "--check-models", netlist, "--pdk", VARIANT, "--format", "json"]
    )

    assert exit_code == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert "netlist cannot be read" in error["message"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode-000 file")
def test_check_netlist_names_the_unreadable_netlist(tmp_path, monkeypatch):
    info = store(tmp_path, monkeypatch)
    netlist = write_body(tmp_path, TWO_K)
    os.chmod(netlist, 0)

    with pytest.raises(sim.SimError, match="netlist cannot be read"):
        check_netlist(netlist, pdk=info)


@pytest.mark.parametrize("reader", ["--check", "--regrade"])
def test_a_report_reader_refuses_the_pdk_flag(tmp_path, capsys, reader):
    exit_code = main(
        ["sim", reader, str(tmp_path / "report.json"), "--pdk", "nonexistent-variant"]
    )

    assert exit_code == 2
    assert "--pdk only applies with --check-models" in capsys.readouterr().err
