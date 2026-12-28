"""The option-exclusion check asserts only what its evidence shows (#10314).

Each case here once produced a wrong verdict: a passive's parameter value read
as a model, a runset with a lost rule deck reported ``clean``, a commented-out
``require_relative`` followed into an exclusion, and a selection attributed to
a mapping the runner's chosen path does not return.
"""

from __future__ import annotations

import pytest

from helpers.pdk_option_fixtures import (
    RES_EXTRACTION,
    VARIANT,
    deck_with,
    make_option_pdk,
    wired,
)
from helpers.pdk_option_sim_fixtures import (
    RES_DECK,
    request,
    store,
    warnings,
    write_body,
)
from klayout_tools import pdk, sim
from klayout_tools.pdk_option_devices import option_device_families
from klayout_tools.pdk_option_runner import read_runner
from klayout_tools.sim_pdk_option_check import (
    MODEL_OPTION_EXCLUDED_CODE,
    check_netlist,
)
from klayout_tools.sim_pdk_option_netlist import scan_instances

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

_MODEL = "ppolyf_u_2k_6p0"
_GENUINE = f"Xr in 0 0 {_MODEL} r_length=10u r_width=2u\n"


# --------------------------------------------------------------------------- #
# A passive's bare identifier may be its value
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("kind", ["R", "C", "L"])
def test_a_passive_value_given_by_parameter_is_not_a_model(kind, tmp_path, monkeypatch):
    info = store(tmp_path, monkeypatch)
    netlist = f".param {_MODEL}=1000\nV1 in 0 1\n{kind}1 in 0 {_MODEL}\n"

    report = sim.run_sim(
        str(request(tmp_path, netlist=netlist)),
        dry_run=True,
        fail_on_diagnostic=[MODEL_OPTION_EXCLUDED_CODE],
    )
    checked = check_netlist(write_body(tmp_path, netlist), pdk=info)

    assert warnings(report) == []
    assert (checked["status"], checked["unjudged"]) == ("clean", [])


def test_the_genuine_instance_still_warns_beside_a_same_named_parameter(
    tmp_path, monkeypatch
):
    info = store(tmp_path, monkeypatch)
    netlist = write_body(
        tmp_path, f".param {_MODEL}=1000\nR1 in 0 {_MODEL}\n{_GENUINE}"
    )

    report = check_netlist(netlist, pdk=info)

    assert [d["instances"] for d in report["diagnostics"]] == [["Xr"]]


@pytest.mark.parametrize(
    "netlist, active",
    [
        # Subcircuit parameters reach the body that declares them, only.
        (f".subckt s a b {_MODEL}=1k\nR1 a b {_MODEL}\n.ends\n", []),
        (f".subckt s a b\nR1 a b {_MODEL}\n.param {_MODEL} = 1k\n.ends\n", []),
        (
            f".subckt s a b params: {_MODEL}=1k\n.ends\nR1 a b {_MODEL}\n",
            [("R1", _MODEL)],
        ),
        # A global one reaches into every body, wherever it is written.
        (f".subckt s a b\nR1 a b {_MODEL}\n.ends\n.param {_MODEL}=1k\n", []),
        # The parameter gives the value, so the next slot is the model.
        (".param rv=1k\nR1 a b rv poly2k\n", [("R1", "poly2k")]),
        (".param ar=2\nQ1 c b e highgain ar\n", [("Q1", "highgain")]),
        # A value is already given, so an include cannot make this one.
        (".include x.spice\nR1 a b 4k poly2k\n", [("R1", "poly2k")]),
        (".model poly2k r\nR1 a b poly2k\n", [("R1", "poly2k")]),
    ],
)
def test_an_identifier_is_resolved_against_the_parameters_in_scope(netlist, active):
    scan = scan_instances(netlist)

    assert (scan.active, scan.ambiguous) == (active, [])


@pytest.mark.parametrize(
    "netlist",
    [
        f".param {_MODEL}=1k\n.model {_MODEL} r\nR1 a b {_MODEL}\n",
        f".include values.spice\nR1 a b {_MODEL}\n",
        f".lib values.lib tt\nR1 a b {_MODEL}\n",
        f".if (0)\n.param {_MODEL}=1k\n.endif\nR1 a b {_MODEL}\n",
    ],
)
def test_an_ambiguous_identifier_is_unjudged_not_clean(netlist, tmp_path, monkeypatch):
    info = store(tmp_path, monkeypatch)

    report = check_netlist(write_body(tmp_path, netlist), pdk=info)

    assert report["diagnostics"] == []
    assert report["status"] == "not_checked"
    assert report["instance_count"] == 1
    assert [(u["model"], u["reason"]) for u in report["unjudged"]] == [
        (_MODEL, "value_or_model")
    ]


# --------------------------------------------------------------------------- #
# A runset that was not read in full
# --------------------------------------------------------------------------- #


def _assert_incomplete(tmp_path, root):
    info = pdk.find_pdk(variant=VARIANT, root=str(root))
    families = option_device_families(info)
    report = check_netlist(
        write_body(tmp_path, _GENUINE),
        pdk=info,
        fail_on_diagnostic=[MODEL_OPTION_EXCLUDED_CODE],
    )

    assert (families["status"], families["reason"]) == (
        "unknown",
        "incomplete_lvs_deck",
    )
    assert (report["status"], report["diagnostics"]) == ("not_checked", [])


@pytest.mark.parametrize("damage", ["missing", "undecodable"])
def test_a_lost_rule_deck_is_not_clean(damage, tmp_path):
    root = make_option_pdk(tmp_path / "store")
    deck = root / VARIANT / RES_DECK
    if damage == "missing":
        deck.rename(deck.with_suffix(".aside"))
    else:
        deck.write_bytes(b"\xff\xfe case POLY_RES\n")

    _assert_incomplete(tmp_path, root)


@pytest.mark.parametrize(
    "line",
    [
        "require_relative 'rule_decks/gone'",
        "load 'gone.rb'",
        "require './gone'",
        'require_relative "#{__dir__}/gone"',
        "require_relative File.join('rule_decks', 'gone')",
        "load File.join(__dir__, 'gone.rb')",
        "load rule_path",
        "# %include $(dir)/gone.lvs",
        "Dir[File.join(__dir__, 'gone', '*.rb')].each { |p| load p }",
    ],
)
def test_an_active_include_that_was_not_read_leaves_it_unknown(line, tmp_path):
    root = make_option_pdk(tmp_path / "store", deck=deck_with() + line + "\n")

    _assert_incomplete(tmp_path, root)


@pytest.mark.parametrize(
    "line",
    [
        "require 'logger'",
        "# require_relative 'retired_rules'",
        "=begin\nrequire_relative 'retired_rules'\n# %include gone.lvs\n=end",
        "logger.info(\"require_relative 'retired_rules'\")",
        "YAML.load 'retired_rules'",
    ],
)
def test_an_inactive_include_is_not_followed(line, tmp_path):
    root = make_option_pdk(tmp_path / "store", deck=deck_with() + line + "\n")
    retired = root / VARIANT / RES_DECK
    retired = retired.parent.parent / "retired_rules.rb"
    retired.write_text(
        "case POLY_RES\nwhen '2k'\n"
        "  extract_devices(resistor('retired_only', 1, R), {})\nend\n",
        encoding="utf-8",
    )
    info = pdk.find_pdk(variant=VARIANT, root=str(root))

    families = option_device_families(info)

    assert families["status"] == "known"
    assert "retired_only" not in str(families)


@pytest.mark.parametrize(
    "line",
    [
        "require_relative 'extra/more'",
        "Dir[File.join(__dir__, 'extra', '*.rb')].each { |p| load p }",
    ],
)
def test_an_active_ruby_include_is_followed(line, tmp_path):
    root = make_option_pdk(
        tmp_path / "store",
        deck=deck_with() + line + "\n",
        rule_decks={"res_extraction.lvs": RES_EXTRACTION},
    )
    lvs = (root / VARIANT / RES_DECK).parent.parent
    (lvs / "extra").mkdir()
    (lvs / "extra" / "more.rb").write_text(
        "case POLY_RES\nwhen '2k'\n"
        "  extract_devices(resistor('extra_only', 1, R), {})\nend\n",
        encoding="utf-8",
    )
    info = pdk.find_pdk(variant=VARIANT, root=str(root))

    assert "extra_only" in str(option_device_families(info))


# --------------------------------------------------------------------------- #
# Only a mapping the chosen path returns supplies the selection
# --------------------------------------------------------------------------- #


def _runner(*body):
    lines = "".join(f"    {line}\n" for line in body)
    return wired(f"def build(arguments):\n{lines}", "build(arguments)")


_D = 'if arguments["--variant"] == "D":'


@pytest.mark.parametrize(
    "body",
    [
        (
            'switches = {"poly_res": "1k"}',
            _D,
            '    return {"poly_res": "2k"}',
            "return switches",
        ),
        ("switches = {}", 'switches["poly_res"] = "1k"', "return dict(switches)")
        + ("return switches",),
        (
            'switches = {"poly_res": "1k"}',
            'if arguments["--fast"]:',
            "    return defaults()",
            'switches["poly_res"] = "1k"',
            "return switches",
        ),
        (
            'switches = {"poly_res": "1k"}',
            "for flag in arguments:",
            "    return None",
            "return switches",
        ),
        (
            'other = {"poly_res": "1k"}',
            "switches = {}",
            _D,
            "    return switches",
            "return other",
        ),
    ],
)
def test_an_unreturned_mapping_selects_nothing(body):
    runner = read_runner(_runner(*body), VARIANT)

    assert "poly_res" not in runner.bindings
    assert runner.hides("poly_res")


def test_the_mapping_the_chosen_branch_returns_is_read():
    runner = read_runner(
        _runner(
            "switches = {}",
            "other = {}",
            'other["poly_res"] = "1k"',
            _D,
            '    switches["poly_res"] = "2k"',
            "    return switches",
            'if arguments["--variant"] == "A":',
            "    return other",
            'raise ValueError("variant")',
        ),
        VARIANT,
    )

    assert runner.bindings == {"poly_res": "2k"}
