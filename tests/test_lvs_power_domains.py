"""Per-instance power domains in ``klt lvs``' power/ground check (issue #8996).

The check models a design as single-power-domain: one pin name reaching two
nets is ``power.inconsistent_pin_net``, ``expected_nets`` names one net per
pin, and ``power_connectivity: false`` only opts out to ``unchecked`` -- so a
design whose second supply domain rides on a cell type the first one uses had
no declaration with which the audit returned ``match``.
``options.power_connectivity.domains`` is that declaration, per instance.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools.cli import main
from klayout_tools.lvs import rerun_lvs_report, run_lvs
from klayout_tools.signoff import build_signoff
from lvs_power_domains_support import (
    CHAIN,
    MISWIRED_MAIN,
    ON_MAIN_RAIL,
    ONE_DOMAIN,
    SWAPPED,
    SWITCHED,
    request,
    validate,
    write,
)


def _run(tmp_path, layout=CHAIN, **options):
    return run_lvs(json.dumps(request(tmp_path, layout, **options)))


def test_two_domain_design_matches_with_domains(tmp_path):
    """AC: most instances' pin on one net, one on another, declared via
    `domains` -- `power_connectivity.status: match`, with no `expected_nets`
    naming the anonymous net. Without the declaration the same layout is the
    `power.inconsistent_pin_net` the issue reported."""
    before = _run(tmp_path / "before")["power_connectivity"]
    assert before["status"] == "mismatch"
    assert {f["pin"] for f in before["findings"]} == {"VPB", "VPWR"}
    assert "$7" in json.dumps(before["findings"])

    report = _run(tmp_path / "after", power_connectivity={"domains": SWITCHED})
    assert report["status"] == "match"
    power = report["power_connectivity"]
    assert power["status"] == "match"
    assert power["reason"] is None
    assert power["findings"] == []
    assert power["finding_count"] == 0
    assert power["expected_nets"] is None
    assert power["unchecked_expected_pins"] == []
    assert power["unmatched_domains"] == []
    assert power["power_pins"] == ["VGND", "VNB", "VPB", "VPWR"]
    assert power["instance_count"] == 3
    validate(power)


def test_domains_echo_verbatim_and_replay_under_rerun(tmp_path):
    """AC: echoed verbatim under `options.power_connectivity`, in the caller's
    own spelling, and `--check --rerun` reconstructs the same compare from it."""
    (tmp_path / ".git").mkdir()
    report = run_lvs(
        json.dumps(request(tmp_path, power_connectivity={"domains": SWITCHED}))
    )
    assert report["options"]["power_connectivity"] == {"domains": SWITCHED}
    assert report["status"] == "match"

    result = rerun_lvs_report(write(tmp_path / "lvs.json", json.dumps(report)))
    assert result["status"] == "match"
    assert result["drift"] == []
    assert result["fresh"]["power_connectivity"]["unmatched_domains"] == []


def test_same_as_names_an_anonymous_net_without_spelling_it(tmp_path):
    """AC: `net: {"same_as": {...}}` resolves to the net the other instance's
    pin reaches on an unlabelled design; the request document carries no `$N`
    (which `klt extract` does not promise to number the same way twice)."""
    built = request(tmp_path, power_connectivity={"domains": SWITCHED})
    assert "$" not in json.dumps(built)
    assert "$7" in (tmp_path / "layout.spice").read_text()
    assert run_lvs(json.dumps(built))["power_connectivity"]["status"] == "match"


def test_domains_pair_with_expected_nets_for_the_undeclared_instances(tmp_path):
    """Precedence: a `domains` entry grades the instances it claims against
    its own net; `expected_nets` grades every instance left over."""
    power = _run(
        tmp_path / "clean",
        power_connectivity={
            "expected_nets": {"VPWR": "VPWR", "VPB": "VPWR"},
            "domains": SWITCHED,
        },
    )["power_connectivity"]
    assert power["status"] == "match"
    assert power["expected_nets"] == {"VPB": "VPWR", "VPWR": "VPWR"}

    power = _run(
        tmp_path / "miswired",
        MISWIRED_MAIN,
        power_connectivity={"expected_nets": {"VPWR": "VPWR"}, "domains": SWITCHED},
    )["power_connectivity"]
    assert power["status"] == "mismatch"
    (finding,) = [f for f in power["findings"] if f["pin"] == "VPWR"]
    assert finding["rule"] == "power.unexpected_pin_net"
    assert "domain_index" not in finding
    assert finding["expected_net"] == "VPWR"
    assert finding["instance_count"] == 2
    assert [g["net"] for g in finding["nets"]] == ["$9"]
    assert finding["nets"][0]["instances"] == [
        {"circuit": "TOP", "instance": "MYLIB__INV_1_1", "cell": "MYLIB__INV_1"}
    ]


def test_declared_instance_on_the_wrong_net_is_unexpected(tmp_path):
    """AC: the declared instance must reach the entry's net; on another one it
    is the existing `power.unexpected_pin_net`, pointing back at the entry."""
    power = _run(
        tmp_path,
        power_connectivity={
            "domains": [
                {"pin": "VPWR", "instances": "mylib__inv_1_2", "net": "VDD2"},
                SWITCHED[1],
            ]
        },
    )["power_connectivity"]
    assert power["status"] == "mismatch"
    (finding,) = power["findings"]
    assert finding["rule"] == "power.unexpected_pin_net"
    assert finding["pin"] == "VPWR"
    assert finding["domain_index"] == 0
    assert finding["expected_net"] == "VDD2"
    assert finding["instance_count"] == 1
    assert [g["net"] for g in finding["nets"]] == ["$7"]
    assert "options.power_connectivity.domains[0]" in finding["description"]
    assert "expected_nets" not in finding["description"]
    assert power["unmatched_domains"] == []
    validate(power)


def test_domains_catch_a_swap_between_two_anonymous_nets(tmp_path):
    """A `same_as` anchor is read off the layout, not trusted: with the
    switched domain's supply and body on two different islands each entry
    names the other's net, and both are flagged."""
    power = _run(tmp_path, SWAPPED, power_connectivity={"domains": SWITCHED})
    power = power["power_connectivity"]
    assert power["status"] == "mismatch"
    assert [(f["pin"], f["domain_index"]) for f in power["findings"]] == [
        ("VPB", 1),
        ("VPWR", 0),
    ]
    assert all(f["rule"] == "power.unexpected_pin_net" for f in power["findings"])
    assert {f["expected_net"] for f in power["findings"]} == {"$7", "$8"}


@pytest.mark.parametrize(
    "net", ["VPWR", ON_MAIN_RAIL["net"]], ids=["literal", "same_as"]
)
def test_domain_on_the_main_rail_is_a_merged_domain(tmp_path, net):
    """AC: a declared domain whose net the remaining instances reach too is
    `power.merged_domains` -- the short between two domains, which the
    consistency check alone reads as one clean domain."""
    assert (
        _run(tmp_path / "before", ONE_DOMAIN)["power_connectivity"]["status"] == "match"
    )
    power = _run(
        tmp_path / "after",
        ONE_DOMAIN,
        power_connectivity={
            "domains": [{"pin": "VPWR", "instances": "mylib__inv_1_2", "net": net}]
        },
    )["power_connectivity"]
    assert power["status"] == "mismatch"
    (finding,) = power["findings"]
    assert finding["rule"] == "power.merged_domains"
    assert finding["severity"] == "error"
    assert finding["pin"] == "VPWR"
    assert finding["expected_net"] == "VPWR"
    assert finding["domain_index"] == 0
    assert finding["instance_count"] == 3
    assert finding["nets"] == [
        {
            "net": "VPWR",
            "instance_count": 3,
            "instances": [
                {
                    "circuit": "TOP",
                    "instance": "MYLIB__INV_1_0",
                    "cell": "MYLIB__INV_1",
                },
                {
                    "circuit": "TOP",
                    "instance": "MYLIB__INV_1_1",
                    "cell": "MYLIB__INV_1",
                },
                {
                    "circuit": "TOP",
                    "instance": "MYLIB__INV_1_2",
                    "cell": "MYLIB__INV_1",
                },
            ],
            "instances_truncated": False,
        }
    ]
    assert "options.power_connectivity.domains[0]" in finding["description"]
    validate(power)


def test_unmatched_domain_is_named_and_does_not_read_as_clean(tmp_path, capsys):
    """AC: a glob matching no instance is reported in `unmatched_domains`; the
    declaration was never exercised, which the text output says too."""
    stale = [{"pin": "VPWR", "instances": "mylib__inv_1_9", "net": "VDD2"}]
    built = request(tmp_path, ONE_DOMAIN, power_connectivity={"domains": stale})
    power = run_lvs(json.dumps(built))["power_connectivity"]
    assert power["status"] == "match"
    assert power["findings"] == []
    assert power["unmatched_domains"] == [{"index": 0, "domain": stale[0]}]
    validate(power)

    request_path = write(tmp_path / "request.json", json.dumps(built))
    capsys.readouterr()
    assert main(["lvs", request_path]) == 0
    out = capsys.readouterr().out
    assert "unmatched_domains: domains[0]" in out
    assert "mylib__inv_1_9" in out


def test_request_without_domains_carries_no_new_field(tmp_path):
    """AC: without `domains` the block keeps its exact key set -- the additive
    field appears only when the option was declared."""
    keys = {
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
    }
    clean = _run(tmp_path / "clean", ONE_DOMAIN)
    assert set(clean["power_connectivity"]) == keys
    assert clean["options"]["power_connectivity"] is None
    miswired = _run(tmp_path / "miswired")
    assert set(miswired["power_connectivity"]) == keys
    assert all(
        "domain_index" not in f for f in miswired["power_connectivity"]["findings"]
    )


def test_signoff_passes_a_matched_domain_report_and_fails_a_merged_one(tmp_path):
    """`klt signoff` reads `power_connectivity.status` alone, so the new
    `match` flows through unchanged and a merged domain fails the check."""
    matched = _run(tmp_path / "matched", power_connectivity={"domains": SWITCHED})
    result = build_signoff([write(tmp_path / "matched.json", json.dumps(matched))])
    assert result["status"] == "pass"
    assert result["checks"][0]["detail"]["power_connectivity_status"] == "match"

    merged = _run(
        tmp_path / "merged",
        ONE_DOMAIN,
        power_connectivity={"domains": [ON_MAIN_RAIL | {"net": "VPWR"}]},
    )
    result = build_signoff([write(tmp_path / "merged.json", json.dumps(merged))])
    assert result["status"] == "fail"
    assert result["checks"][0]["detail"]["power_connectivity_status"] == "mismatch"
