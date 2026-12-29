"""Issue #9021: ``engine: "klayout-runset"`` accepts ``options.power_connectivity``.

The engine graded ``power_connectivity`` unconditionally (issue #3206) while
refusing every value of the option its own ``power.inconsistent_pin_net``
finding names as the remedy. Reuses the ``test_lvs_klayout_runset``
fake-klayout rig (a real ``.lvsdb`` written at the ``subprocess.run``
boundary): the fake runset's extracted netlist is shaped like a two-supply-
domain SPICE reference, so the signal compare matches and the power walk is
the only thing left disagreeing.
"""

from __future__ import annotations

import json
import re

import klayout.db as kdb
import pytest

import lvs_tmp_repo
import test_lvs_klayout_runset as base
from helpers import lvs_runset_fixtures as fx
from helpers.lvs_runset_fixtures import request as _request
from klayout_tools import lvs, lvs_runset, lvs_runset_power
from klayout_tools.cli import main
from klayout_tools.lvs import LvsError, rerun_lvs_report, run_lvs
from klayout_tools.lvs_power import (
    _parse_power_connectivity,
    _stub_gate_level_power_connectivity,
)
from klayout_tools.signoff_power_delivery_supply_pairing import (
    _lvs_reference_carries_supplies,
)

tmp_path = lvs_tmp_repo.tmp_path  # pytest collects the fixture by module-level name
fake_klayout = base.fake_klayout  # pytest collects the fixture by module-level name

# Two ``CELL`` instances share the ``VPWR`` pin name but reach different nets:
# a multi-supply-domain design whose reference is SPICE.
_TWO_DOMAIN_SPICE = (
    ".subckt CELL A VPWR VGND\n.ends\n"
    ".subckt TOP\n"
    "M1 C A D B NMOS L=0.2u W=0.4u\n"
    "X1 A VPWR VGND CELL\n"
    "X2 B VOTHER VGND CELL\n"
    ".ends\n"
)

_EXPECTED_NETS = {"expected_nets": {"vpwr": "VPWR"}}

_MALFORMED = [
    ("yes", "must be a boolean or a JSON object"),
    ({"foo": 1}, "accepts only 'expected_nets'"),
    ({"expected_nets": {}}, "must be a non-empty JSON object"),
    ({"expected_nets": {"VPWR": ""}}, "must be non-empty net-name strings"),
]


def _shape_extracted_netlist(layout, reference):
    """Give the fake runset's extracted netlist the reference's shape: two
    ``CELL`` instances, ``X2`` on its own supply net."""
    top = layout.top_circuit()
    device = next(top.each_device())
    for terminal, name in (("D", "C"), ("G", "A"), ("S", "D"), ("B", "B")):
        device.net_for_terminal(terminal).name = name
    cell = kdb.Circuit()
    cell.name = "CELL"
    layout.add(cell)
    pins = {}
    for name in ("A", "VPWR", "VGND"):
        pins[name] = cell.create_pin(name)
        cell.connect_pin(pins[name], cell.create_net(name))
    nets = {"A": device.net_for_terminal("G"), "B": device.net_for_terminal("B")}
    for name in ("VPWR", "VOTHER", "VGND"):
        nets[name] = top.create_net(name)
    for instance, a, vdd in (("X1", "A", "VPWR"), ("X2", "B", "VOTHER")):
        sub = top.create_subcircuit(cell, instance)
        sub.connect_pin(pins["A"], nets[a])
        sub.connect_pin(pins["VPWR"], nets[vdd])
        sub.connect_pin(pins["VGND"], nets["VGND"])


def _two_domain_request(tmp_path, fake_klayout, **options):
    fake_klayout["netlist_options"]["configure_netlists"] = _shape_extracted_netlist
    return _request(
        tmp_path,
        1,
        spice=_TWO_DOMAIN_SPICE,
        **({"options": options} if options else {}),
    )


def _power(report):
    return report["power_connectivity"]


# --- unit level: the power block --------------------------------------------


def test_omitted_option_keeps_the_consistency_check():
    block = lvs_runset.runset_power_connectivity(base._spice_netlist(_TWO_DOMAIN_SPICE))
    assert block["status"] == "mismatch"
    assert [f["rule"] for f in block["findings"]] == ["power.inconsistent_pin_net"]
    assert block["expected_nets"] is None
    assert block["unchecked_expected_pins"] == []
    assert block["power_pins"] == ["VGND", "VPWR"]


def test_true_behaves_as_omitted():
    netlist = base._spice_netlist(_TWO_DOMAIN_SPICE)
    assert lvs_runset_power.runset_power_connectivity(
        netlist, enabled=True
    ) == lvs_runset_power.runset_power_connectivity(netlist)


def test_expected_nets_names_the_rule_and_is_echoed_resolved():
    block = lvs_runset_power.runset_power_connectivity(
        base._spice_netlist(_TWO_DOMAIN_SPICE), expected_nets={"vpwr": "vdd_core"}
    )
    assert block["status"] == "mismatch"
    (finding,) = block["findings"]
    assert finding["rule"] == "power.unexpected_pin_net"
    assert finding["pin"] == "VPWR"
    assert finding["expected_net"] == "VDD_CORE"
    assert block["expected_nets"] == {"VPWR": "VDD_CORE"}


def test_expected_nets_agreeing_with_a_consistent_netlist_is_a_match():
    netlist = base._spice_netlist(
        _TWO_DOMAIN_SPICE.replace("X2 B VOTHER VGND CELL", "X2 B VPWR VGND CELL")
    )
    block = lvs_runset_power.runset_power_connectivity(
        netlist, expected_nets={"vpwr": "VPWR", "vgnd": "VGND"}
    )
    assert block["status"] == "match"
    assert block["findings"] == []
    assert block["expected_nets"] == {"VPWR": "VPWR", "VGND": "VGND"}
    assert block["unchecked_expected_pins"] == []


def test_expected_pin_nothing_was_observed_on_is_listed_unchecked():
    block = lvs_runset_power.runset_power_connectivity(
        base._spice_netlist(_TWO_DOMAIN_SPICE),
        expected_nets={"vdd33": "VDD33", "vgnd": "VGND"},
    )
    assert [f["rule"] for f in block["findings"]] == ["power.inconsistent_pin_net"]
    assert block["expected_nets"] == {"VDD33": "VDD33", "VGND": "VGND"}
    assert block["unchecked_expected_pins"] == ["VDD33"]


def test_disabled_is_unchecked_with_the_shared_reason_and_no_finding():
    block = lvs_runset_power.runset_power_connectivity(
        base._spice_netlist(_TWO_DOMAIN_SPICE), enabled=False
    )
    assert block["status"] == "unchecked"
    assert block["reason"] == "disabled by options.power_connectivity: false"
    assert block["findings"] == []
    assert block["finding_count"] == 0
    assert block["power_pins"] == []
    assert block["expected_nets"] is None
    assert block["unchecked_expected_pins"] == []
    assert block["power_pins_derivation"] is None


def test_disabled_reason_matches_the_klayout_engine_stub_path():
    """One opt-out text for both engines: compared against ``lvs_power``'s own."""
    stub = _stub_gate_level_power_connectivity(
        False, None, None, None, expected_nets=None, layout_abstraction=None
    )
    runset = lvs_runset_power.runset_power_connectivity(
        base._spice_netlist(_TWO_DOMAIN_SPICE), enabled=False
    )
    assert (
        runset["reason"]
        == stub["reason"]
        == "disabled by options.power_connectivity: false"
    )


def test_disabled_wins_over_a_missing_netlist():
    block = lvs_runset_power.runset_power_connectivity(None, False)
    assert block["status"] == "unchecked"
    assert block["reason"] == "disabled by options.power_connectivity: false"


def test_runset_power_connectivity_stays_importable_from_lvs_runset():
    assert (
        lvs_runset.runset_power_connectivity
        is lvs_runset_power.runset_power_connectivity
    )
    assert (
        lvs_runset.POWER_PINS_RULE_NAMED_SUBCIRCUIT_PINS
        == lvs_runset_power.POWER_PINS_RULE_NAMED_SUBCIRCUIT_PINS
        == "named-power-ground-pin-of-extracted-subcircuit"
    )


# --- request level: options.power_connectivity ------------------------------


@pytest.mark.parametrize(
    "value", [False, True, _EXPECTED_NETS], ids=["false", "true", "expected_nets"]
)
def test_option_is_echoed_verbatim(tmp_path, fake_klayout, value):
    report = run_lvs(
        _two_domain_request(tmp_path, fake_klayout, power_connectivity=value)
    )
    assert report["options"] == {"power_connectivity": value}
    assert report["status"] == "match", "the signal verdict is untouched"


def test_omitted_option_is_not_echoed_and_grades_the_power_walk(tmp_path, fake_klayout):
    report = run_lvs(_two_domain_request(tmp_path, fake_klayout))
    assert "power_connectivity" not in report["options"]
    assert report["status"] == "match"
    power = _power(report)
    assert power["status"] == "mismatch"
    assert [f["rule"] for f in power["findings"]] == ["power.inconsistent_pin_net"]
    assert power["power_pins_derivation"]["rule"] == (
        "named-power-ground-pin-of-extracted-subcircuit"
    )


def test_true_report_equals_the_omitted_option_report(tmp_path, fake_klayout):
    omitted = run_lvs(_two_domain_request(tmp_path, fake_klayout))
    explicit = run_lvs(
        _two_domain_request(tmp_path, fake_klayout, power_connectivity=True)
    )
    assert _power(explicit) == _power(omitted)
    assert explicit["status"] == omitted["status"] == "match"


def test_false_leaves_power_unchecked_and_emits_no_power_finding(
    tmp_path, fake_klayout
):
    report = run_lvs(
        _two_domain_request(tmp_path, fake_klayout, power_connectivity=False)
    )
    power = _power(report)
    assert power["status"] == "unchecked"
    assert power["reason"] == "disabled by options.power_connectivity: false"
    assert power["findings"] == []
    assert not any(c.startswith("power.") for c in report["category_counts"])
    assert report["status"] == "match"


def test_false_on_a_flat_extraction_still_says_disabled(tmp_path, fake_klayout):
    report = run_lvs(_request(tmp_path, 1, options={"power_connectivity": False}))
    assert _power(report)["reason"] == "disabled by options.power_connectivity: false"


def test_false_reaches_the_empty_extraction_verdict_too(tmp_path, fake_klayout):
    """A runset that recognized no device is graded by the other builder."""
    fake_klayout["extract"] = False
    fake_klayout["compare"] = False
    report = run_lvs(_request(tmp_path, 1, options={"power_connectivity": False}))
    assert report["category_counts"] == {"device.unmatched": 1}
    assert _power(report)["reason"] == "disabled by options.power_connectivity: false"
    omitted = run_lvs(_request(tmp_path, 1))
    assert _power(omitted)["reason"] != "disabled by options.power_connectivity: false"


def test_expected_nets_is_graded_on_the_runset_report(tmp_path, fake_klayout):
    report = run_lvs(
        _two_domain_request(
            tmp_path,
            fake_klayout,
            power_connectivity={"expected_nets": {"vpwr": "VPWR", "vdd33": "VDD33"}},
        )
    )
    power = _power(report)
    assert power["status"] == "mismatch"
    (finding,) = power["findings"]
    assert finding["rule"] == "power.unexpected_pin_net"
    assert finding["pin"] == "VPWR"
    assert finding["expected_net"] == "VPWR"
    assert power["expected_nets"] == {"VPWR": "VPWR", "VDD33": "VDD33"}
    assert power["unchecked_expected_pins"] == ["VDD33"]


@pytest.mark.parametrize("value, message", _MALFORMED)
def test_malformed_option_is_refused_before_extraction(
    tmp_path, fake_klayout, value, message
):
    with pytest.raises(LvsError, match=re.escape(message)) as refused:
        run_lvs(_two_domain_request(tmp_path, fake_klayout, power_connectivity=value))
    assert "cmd" not in fake_klayout, "the runset must not be launched"
    with pytest.raises(LvsError) as shared:
        _parse_power_connectivity({"power_connectivity": value})
    assert str(refused.value) == str(shared.value), "one parser, one error text"


def test_unsupported_option_error_names_power_connectivity(tmp_path, fake_klayout):
    with pytest.raises(LvsError) as refused:
        run_lvs(_request(tmp_path, 1, options={"combine_devices": True}))
    assert str(refused.value) == (
        "options.combine_devices is not supported by engine 'klayout-runset' "
        "(supported: runset_timeout_s, klayout_binary, "
        "abstract_cell_name_binding, power_connectivity, anchor_top_level_pins, "
        "keep_extracted)"
    )


# --- ``domains`` (issue #8996): graded on this engine since issue #9022 -------
# The grading tests live in ``test_lvs_runset_power_domains.py``; what is
# pinned here is the option plumbing.

_DOMAINS = [{"pin": "VPWR", "instances": "X1", "net": "VPWR"}]
_DOMAINS_VALUES = [
    {"domains": _DOMAINS},
    {"domains": _DOMAINS, **_EXPECTED_NETS},
]


def test_parse_power_connectivity_resolves_every_shape():
    """One value carries the whole resolved option, its domains parsed by the
    ``klayout`` engine's own parser."""
    assert lvs_runset_power.parse_power_connectivity({}) == (
        lvs_runset_power.POWER_CONNECTIVITY_DEFAULT
    )
    assert lvs_runset_power.parse_power_connectivity({"power_connectivity": False}) == (
        False,
        None,
        [],
    )
    enabled, expected_nets, domains = lvs_runset_power.parse_power_connectivity(
        {"power_connectivity": {"domains": _DOMAINS, **_EXPECTED_NETS}}
    )
    assert enabled is True
    assert expected_nets == {"VPWR": "VPWR"}
    assert [domain.raw for domain in domains] == _DOMAINS


def test_a_malformed_value_is_reported_in_the_klayout_engines_order():
    """Both parsers run in the ``klayout`` engine's order (``lvs_run_options``):
    a wrong-shaped ``expected_nets`` wins over a wrong-shaped ``domains``."""
    value = {"domains": "bogus", "expected_nets": {}}
    with pytest.raises(LvsError, match=re.escape("must be a non-empty JSON object")):
        lvs_runset._parse_options({"power_connectivity": value}, {})


@pytest.mark.parametrize("value", [False, True, _EXPECTED_NETS, *_DOMAINS_VALUES])
def test_parse_options_accepts_the_option(value):
    assert lvs_runset._parse_options({"power_connectivity": value}, {}) == {
        "power_connectivity": value
    }


@pytest.mark.parametrize("value, message", _MALFORMED)
def test_parse_options_rejects_a_malformed_option(value, message):
    with pytest.raises(LvsError, match=re.escape(message)):
        lvs_runset._parse_options({"power_connectivity": value}, {})


# --- replay: --check --rerun ------------------------------------------------


@pytest.mark.parametrize(
    "value", [False, True, _EXPECTED_NETS], ids=["false", "true", "expected_nets"]
)
def test_report_carrying_the_option_replays_without_drift(
    tmp_path, fake_klayout, value
):
    report = run_lvs(
        _two_domain_request(tmp_path, fake_klayout, power_connectivity=value)
    )
    committed = tmp_path / "report.json"
    committed.write_text(json.dumps(report))
    replay = lvs._reconstruct_runset_request(report)
    assert replay["options"] == {"power_connectivity": value}
    result = rerun_lvs_report(str(committed))
    assert result["status"] == "match", result
    assert not result.get("drift"), result


def test_report_committed_before_the_option_replays_without_drift(
    tmp_path, fake_klayout
):
    """A report whose ``options`` echo predates #9021 must not read the key
    the current build would add as drift."""
    report = run_lvs(_two_domain_request(tmp_path, fake_klayout))
    assert "power_connectivity" not in report["options"]
    committed = tmp_path / "report.json"
    committed.write_text(json.dumps(report))
    result = rerun_lvs_report(str(committed))
    assert result["status"] == "match", result
    assert not result.get("drift"), result


# --- Issue #11284: the same option on a gate-level Verilog reference --------


def test_option_grades_a_gate_level_reference_and_replays(tmp_path, fake_klayout):
    """The reference is Verilog, converted to signal-only stubs, and the walk
    still grades the runset's extracted cells; the rerun reconstructs the
    Verilog form beside the option."""
    fake_klayout["extract"] = False
    fake_klayout["netlist_options"]["configure_netlists"] = fx.shape_abstract_cell
    report = run_lvs(
        fx.gate_level_request(tmp_path, options={"power_connectivity": _EXPECTED_NETS})
    )
    assert report["status"] == "match"
    assert _power(report)["status"] == "match"
    assert report["options"] == {
        "power_connectivity": {"expected_nets": {"vpwr": "VPWR"}}
    }
    assert report["power_connectivity"]["expected_nets"] == {"VPWR": "VPWR"}
    replay = lvs._reconstruct_runset_request(report)
    assert replay["reference"]["form"] == "gate-level-verilog"
    assert replay["reference"]["pin_order_files"] == [
        {"path": "cells.sp", "scope": "repo"}
    ]
    assert replay["options"] == report["options"]
    committed = tmp_path / "report.json"
    committed.write_text(json.dumps(report))
    result = rerun_lvs_report(str(committed))
    assert result["status"] == "match", result
    assert not result.get("drift"), result


# --- downstream: klt signoff reads the echoed option ------------------------


def _option_kwargs(value):
    return {"power_connectivity": value} if value is not None else {}


@pytest.mark.parametrize(
    "value, carries",
    [
        (None, True),
        (True, True),
        (_EXPECTED_NETS, True),
        (_DOMAINS_VALUES[0], True),
        (False, False),
    ],
    ids=["omitted", "true", "expected_nets", "domains", "false"],
)
def test_signoff_reference_supply_proof_reads_the_echoed_option(
    tmp_path, fake_klayout, value, carries
):
    """Item 11's reference branch proves supplies from ``net_correspondence``
    unless the report says the power/ground check was turned off."""
    report = run_lvs(
        _two_domain_request(tmp_path, fake_klayout, **_option_kwargs(value))
    )
    assert _lvs_reference_carries_supplies(report, ["VPWR", "VGND"]) is carries


@pytest.mark.parametrize(
    "value, expected",
    [(None, "mismatch"), (False, "unchecked")],
    ids=["omitted", "false"],
)
def test_cli_exit_code_reflects_the_signal_verdict_only(
    tmp_path, fake_klayout, capsys, value, expected
):
    exit_code = main(
        [
            "lvs",
            _two_domain_request(tmp_path, fake_klayout, **_option_kwargs(value)),
            "--format",
            "json",
        ]
    )
    report = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert report["status"] == "match"
    assert _power(report)["status"] == expected
    assert report["options"] == _option_kwargs(value)
