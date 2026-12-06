"""Issue #9022: the ``klayout-runset`` engine grades ``power_connectivity.domains``.

PR #9031 (#9021) made ``engine: "klayout-runset"`` accept
``options.power_connectivity`` but refused ``domains`` (#8996) rather than
accept and ignore it, so a multi-supply-domain design compared against a
SPICE reference could only use ``expected_nets`` or opt out to
``unchecked``. The engine now hands the parsed domains to the same
``lvs_power`` walk the ``klayout`` engine uses. Reuses the
``test_lvs_runset_power_connectivity_options`` rig (the fake-klayout
``.lvsdb`` boundary with a two-supply-domain extracted netlist: ``X1`` on
``VPWR``, ``X2`` on ``VOTHER``); the option plumbing itself stays pinned
there.
"""

from __future__ import annotations

import json
import re

import klayout.db as kdb
import pytest

import test_lvs_runset_power_connectivity_options as base
from helpers.lvs_runset_fixtures import SPICE_ONE
from helpers.lvs_runset_fixtures import request as _request
from klayout_tools import lvs, lvs_runset_power
from klayout_tools.lvs import LvsError, rerun_lvs_report, run_lvs
from klayout_tools.lvs_power import _power_connectivity_findings
from klayout_tools.lvs_power_domains import (
    parse_power_domains,
    unmatched_power_domains,
)
from klayout_tools.lvs_power_pins import _power_pin_connections
from lvs_power_domains_support import validate
from test_lvs_klayout_runset import _spice_netlist
from test_lvs_runset_power_connectivity_options import (
    _TWO_DOMAIN_SPICE,
    _power,
    _shape_extracted_netlist,
    _two_domain_request,
)

tmp_path = base.tmp_path  # pytest collects the fixture by module-level name
fake_klayout = base.fake_klayout  # pytest collects the fixture by module-level name

_X1_MAIN = {"pin": "VPWR", "instances": "X1", "net": "VPWR"}
_X2_SWITCHED = {"pin": "VPWR", "instances": "X2", "net": "VOTHER"}
_EVERY_DOMAIN = [_X1_MAIN, _X2_SWITCHED]

#: The block of a request without ``domains``, key for key (issue #9021).
_BLOCK_KEYS = [
    "status",
    "reason",
    "power_pins",
    "power_pins_derivation",
    "instance_count",
    "expected_nets",
    "unchecked_expected_pins",
    "excluded_pins",
    "well_pin_method",
    "substrate_pin_method",
    "findings",
    "finding_count",
]


def _netlist():
    """The fake runset's extracted netlist on its own: one device and the
    rig's two ``CELL`` instances, ``X1`` and ``X2``. (A SPICE reference read
    back names its instances ``1`` and ``2``, which is not the netlist this
    engine walks.)"""
    netlist = _spice_netlist(SPICE_ONE)
    _shape_extracted_netlist(netlist, None)
    return netlist


def _rules(block):
    return [finding["rule"] for finding in block["findings"]]


# --- unit level: the power block --------------------------------------------


def test_domains_grade_per_domain_instead_of_inconsistent_pin_net():
    """The instances an entry claims leave the pin's consistency group: two
    supply domains on one pin name are ``match`` once declared, where the
    same rows without ``domains`` are the ``power.inconsistent_pin_net`` the
    issue reported."""
    before = lvs_runset_power.runset_power_connectivity(_netlist())
    assert _rules(before) == ["power.inconsistent_pin_net"]

    block = lvs_runset_power.runset_power_connectivity(
        _netlist(), domains=parse_power_domains({"domains": _EVERY_DOMAIN})
    )
    assert block["status"] == "match"
    assert block["reason"] is None
    assert block["findings"] == []
    assert block["finding_count"] == 0
    assert block["expected_nets"] is None
    assert block["unchecked_expected_pins"] == []
    assert block["unmatched_domains"] == []
    assert block["power_pins"] == ["VGND", "VPWR"]
    assert block["instance_count"] == 2
    validate(block)


@pytest.mark.parametrize("domains", [None, []], ids=["none", "empty"])
def test_without_domains_the_block_keeps_its_keys(domains):
    """``unmatched_domains`` is present only when the option was declared, so
    a request without it serializes exactly the block it always did."""
    omitted = lvs_runset_power.runset_power_connectivity(_netlist())
    assert list(omitted) == _BLOCK_KEYS
    assert (
        lvs_runset_power.runset_power_connectivity(_netlist(), domains=domains)
        == omitted
    )


def test_findings_are_the_klayout_engines_own_for_the_same_rows():
    """The block is built from the ``_power_connectivity_findings`` and
    ``unmatched_power_domains`` calls the ``klayout`` engine makes, so a
    finding carries the same ``domain_index`` tags for the same rows."""
    netlist = _netlist()
    unmatched = {"pin": "VPWR", "instances": "X9_*", "net": "VDOM"}
    wrong = {"pin": "VPWR", "instances": "X1", "net": "VMAIN"}
    domains = parse_power_domains(
        {
            "domains": [
                wrong,
                {"pin": "VPWR", "instances": "X2", "net": "VDOM"},
                unmatched,
            ]
        }
    )
    expected = {"VPWR": "VPWR"}
    rows = _power_pin_connections(netlist, frozenset({"VPWR", "VGND"}))

    block = lvs_runset_power.runset_power_connectivity(netlist, True, expected, domains)
    assert block["findings"] == _power_connectivity_findings(rows, expected, domains)
    assert block["unmatched_domains"] == unmatched_power_domains(domains, rows)
    assert [f["domain_index"] for f in block["findings"]] == [0, 1]
    assert block["unmatched_domains"] == [{"index": 2, "domain": unmatched}]


def test_a_domain_entry_wins_over_expected_nets_for_the_instances_it_claims():
    """The precedence is the ``klayout`` engine's: the entry's net grades the
    instances it claims, ``expected_nets`` grades the rest."""
    netlist = _netlist()
    expected = {"vpwr": "VPWR"}
    alone = lvs_runset_power.runset_power_connectivity(netlist, True, expected)
    assert _rules(alone) == ["power.unexpected_pin_net"]

    switched = parse_power_domains({"domains": [_X2_SWITCHED]})
    both = lvs_runset_power.runset_power_connectivity(netlist, True, expected, switched)
    assert both["status"] == "match"
    assert both["findings"] == []
    assert both["expected_nets"] == {"VPWR": "VPWR"}

    other = parse_power_domains(
        {"domains": [{"pin": "VPWR", "instances": "X2", "net": "VDOM"}]}
    )
    (finding,) = lvs_runset_power.runset_power_connectivity(
        netlist, True, expected, other
    )["findings"]
    assert finding["rule"] == "power.unexpected_pin_net"
    assert finding["expected_net"] == "VDOM", "the entry's net, not expected_nets'"
    assert finding["domain_index"] == 0
    assert finding["instance_count"] == 1


def test_same_as_is_resolved_against_the_runsets_extracted_rows():
    """A ``same_as`` anchor names the net another extracted instance's pin
    reaches -- never spelled, matched case-insensitively."""
    domains = parse_power_domains(
        {
            "domains": [
                {
                    "pin": "VPWR",
                    "instances": "X1",
                    "net": {"same_as": {"instance": "x2", "pin": "vpwr"}},
                }
            ]
        }
    )
    unexpected, merged = lvs_runset_power.runset_power_connectivity(
        _netlist(), domains=domains
    )["findings"]
    assert unexpected["rule"] == "power.unexpected_pin_net"
    assert unexpected["expected_net"] == "VOTHER"
    assert unexpected["domain_index"] == 0
    assert merged["rule"] == "power.merged_domains"


# --- request level: options.power_connectivity.domains ----------------------


@pytest.mark.parametrize(
    "domains", [_EVERY_DOMAIN, [_X2_SWITCHED]], ids=["every-domain", "switched-only"]
)
def test_two_domain_design_matches_with_domains(tmp_path, fake_klayout, domains):
    """Only the further domain has to be declared: the main one is whatever
    group is left, consistent as ever."""
    before = run_lvs(_two_domain_request(tmp_path, fake_klayout))
    assert _rules(_power(before)) == ["power.inconsistent_pin_net"]

    report = run_lvs(
        _two_domain_request(
            tmp_path, fake_klayout, power_connectivity={"domains": domains}
        )
    )
    assert report["status"] == "match", "the signal verdict is untouched"
    power = _power(report)
    assert power["status"] == "match"
    assert power["findings"] == []
    assert power["finding_count"] == 0
    assert power["unmatched_domains"] == []
    assert power["power_pins"] == ["VGND", "VPWR"]
    assert power["power_pins_derivation"]["rule"] == (
        "named-power-ground-pin-of-extracted-subcircuit"
    )
    validate(power)


def test_a_wrong_declared_net_is_unexpected_pin_net_tagged_with_the_domain(
    tmp_path, fake_klayout
):
    report = run_lvs(
        _two_domain_request(
            tmp_path,
            fake_klayout,
            power_connectivity={
                "domains": [{"pin": "VPWR", "instances": "X2", "net": "VDOM"}]
            },
        )
    )
    assert report["status"] == "match", "the signal verdict is untouched"
    power = _power(report)
    assert power["status"] == "mismatch"
    (finding,) = power["findings"]
    assert finding["rule"] == "power.unexpected_pin_net"
    assert finding["pin"] == "VPWR"
    assert finding["expected_net"] == "VDOM"
    assert finding["domain_index"] == 0
    assert finding["instance_count"] == 1
    assert power["unmatched_domains"] == []


def test_an_unmatched_domain_is_named_and_omitted_domains_add_no_key(
    tmp_path, fake_klayout
):
    unmatched = {"pin": "VPWR", "instances": "X9_*", "net": "VDOM"}
    report = run_lvs(
        _two_domain_request(
            tmp_path,
            fake_klayout,
            power_connectivity={"domains": _EVERY_DOMAIN + [unmatched]},
        )
    )
    power = _power(report)
    assert power["unmatched_domains"] == [{"index": 2, "domain": unmatched}]
    assert power["status"] == "match", "nothing was graded for it -- not a pass"

    omitted = run_lvs(_two_domain_request(tmp_path, fake_klayout))
    assert "unmatched_domains" not in _power(omitted)
    expected_only = run_lvs(
        _two_domain_request(
            tmp_path,
            fake_klayout,
            power_connectivity={"expected_nets": {"vpwr": "VPWR"}},
        )
    )
    assert "unmatched_domains" not in _power(expected_only)


def test_domains_and_expected_nets_compose_as_on_the_klayout_engine(
    tmp_path, fake_klayout
):
    value = {"expected_nets": {"vpwr": "VPWR"}, "domains": [_X2_SWITCHED]}
    report = run_lvs(
        _two_domain_request(tmp_path, fake_klayout, power_connectivity=value)
    )
    power = _power(report)
    assert power["status"] == "match"
    assert power["findings"] == []
    assert power["expected_nets"] == {"VPWR": "VPWR"}
    assert power["unmatched_domains"] == []
    assert report["options"] == {"power_connectivity": value}


_MALFORMED_DOMAINS = [
    ({"domains": None}, "must be a non-empty JSON array"),
    ({"domains": []}, "must be a non-empty JSON array"),
    ({"domains": {"pin": "VPWR"}}, "must be a non-empty JSON array"),
    ({"domains": ["X1"]}, "must be a JSON object"),
    (
        {"domains": [{"pin": "VPWR", "net": "VPWR"}]},
        "must be a non-empty instance-name glob",
    ),
    (
        {"domains": [_X1_MAIN, {"pin": "VPWR", "instances": "X1", "net": 3}]},
        ".net must be",
    ),
    (
        {"domains": [{**_X1_MAIN, "colour": "red"}]},
        "accepts only 'pin', 'instances', 'cell' and 'net'",
    ),
]


@pytest.mark.parametrize("value, message", _MALFORMED_DOMAINS)
def test_malformed_domains_is_refused_before_extraction_with_the_shared_text(
    tmp_path, fake_klayout, value, message
):
    with pytest.raises(LvsError, match=re.escape(message)) as refused:
        run_lvs(_two_domain_request(tmp_path, fake_klayout, power_connectivity=value))
    assert "cmd" not in fake_klayout, "the runset must not be launched"
    with pytest.raises(LvsError) as shared:
        parse_power_domains(value)
    assert str(refused.value) == str(shared.value), "one parser, one error text"


def test_an_unresolvable_same_as_anchor_is_an_error_naming_the_entry(
    tmp_path, fake_klayout
):
    """The anchor is read off the extracted netlist, so it is answered once
    the runset has run -- unlike a wrong-shaped value, refused before launch."""
    value = {
        "domains": [
            {
                "pin": "VPWR",
                "instances": "X2",
                "net": {"same_as": {"instance": "X9", "pin": "VPWR"}},
            }
        ]
    }
    with pytest.raises(
        LvsError, match=r"domains\[0\]\.net\.same_as names instance 'X9'"
    ) as refused:
        run_lvs(_two_domain_request(tmp_path, fake_klayout, power_connectivity=value))
    message = str(refused.value)
    assert "which no checked layout-side instance carries" in message
    assert "carry pin 'VPWR'" in message
    assert "'X1', 'X2'" in message, "the runset's own extracted instance names"
    assert "this run's extracted layout netlist" in message
    assert "klt extract" not in message
    assert "cmd" in fake_klayout, "the anchor is read off the netlist it wrote"


def test_a_same_as_anchor_on_a_pin_no_extracted_instance_carries_says_so(
    tmp_path, fake_klayout
):
    """A pin nothing carries has no instances to offer: the refusal says that,
    on the runset's extracted netlist as on the ``klayout`` engine's rows
    (#9056)."""
    value = {
        "domains": [
            {
                "pin": "VPWR",
                "instances": "X1",
                "net": {"same_as": {"instance": "X2", "pin": "VOTHER"}},
            }
        ]
    }
    with pytest.raises(
        LvsError, match=re.escape("names instance 'X2' pin 'VOTHER'")
    ) as refused:
        run_lvs(_two_domain_request(tmp_path, fake_klayout, power_connectivity=value))
    message = str(refused.value)
    assert "which no checked layout-side instance carries" in message
    assert message.endswith(
        "no checked layout-side instance in this run carries pin 'VOTHER'"
    )
    assert "'X1'" not in message, "nothing carries the pin, so none is named"
    assert "klt extract" not in message


def test_domains_echo_verbatim_and_replay_under_rerun(tmp_path, fake_klayout):
    value = {"domains": [_X2_SWITCHED, _X1_MAIN]}
    report = run_lvs(
        _two_domain_request(tmp_path, fake_klayout, power_connectivity=value)
    )
    assert report["options"] == {"power_connectivity": value}
    committed = tmp_path / "report.json"
    committed.write_text(json.dumps(report))
    replay = lvs._reconstruct_runset_request(report)
    assert replay["options"] == {"power_connectivity": value}
    result = rerun_lvs_report(str(committed))
    assert result["status"] == "match", result
    assert not result.get("drift"), result
    assert result["fresh"]["power_connectivity"]["unmatched_domains"] == []


def _shape_deviceless_netlist(layout, reference):
    """The rig's two ``CELL`` instances on an extraction that recognized no
    device: the netlist a runset leaves when it compared nothing."""
    top = layout.top_circuit()
    cell = kdb.Circuit()
    cell.name = "CELL"
    layout.add(cell)
    pins = {}
    for name in ("A", "VPWR", "VGND"):
        pins[name] = cell.create_pin(name)
        cell.connect_pin(pins[name], cell.create_net(name))
    nets = {name: top.create_net(name) for name in ("A", "B", "VPWR", "VOTHER", "VGND")}
    for instance, a, vdd in (("X1", "A", "VPWR"), ("X2", "B", "VOTHER")):
        sub = top.create_subcircuit(cell, instance)
        sub.connect_pin(pins["A"], nets[a])
        sub.connect_pin(pins["VPWR"], nets[vdd])
        sub.connect_pin(pins["VGND"], nets["VGND"])


def _nothing_recognized(tmp_path, **options):
    return _request(tmp_path, 1, spice=_TWO_DOMAIN_SPICE, **options)


def test_domains_reach_the_empty_extraction_verdict_too(tmp_path, fake_klayout):
    """A runset that recognized no device is graded by the other verdict
    builder, which must not drop the declared domains."""
    fake_klayout["extract"] = False
    fake_klayout["compare"] = False
    fake_klayout["netlist_options"]["configure_netlists"] = _shape_deviceless_netlist

    before = run_lvs(_nothing_recognized(tmp_path))
    assert _rules(_power(before)) == ["power.inconsistent_pin_net"]

    report = run_lvs(
        _nothing_recognized(
            tmp_path, options={"power_connectivity": {"domains": _EVERY_DOMAIN}}
        )
    )
    assert report["category_counts"] == {"device.unmatched": 1}
    power = _power(report)
    assert power["status"] == "match"
    assert power["findings"] == []
    assert power["unmatched_domains"] == []
