"""Request validation and grading units of ``options.power_connectivity.domains``
(issue #8996): a wrong-shaped entry is a clean ``LvsError``, an anchor nothing
carries is refused rather than guessed, and the per-pin split behaves on
literal rows.
"""

from __future__ import annotations

import json
import re

import pytest

from klayout_tools.cli import main
from klayout_tools.lvs import LvsError, run_lvs
from klayout_tools.lvs_power import _power_connectivity_findings
from klayout_tools.lvs_power_domains import parse_power_domains, resolve_power_domains
from klayout_tools.lvs_power_pins import _SAME_AS_CARRIER_SAMPLE_LIMIT
from lvs_power_domains_support import SWITCHED, request, row, write

_SAME_AS = {"same_as": {"instance": "u1", "pin": "VPWR"}}


@pytest.mark.parametrize(
    "value, message",
    [
        ({"domains": []}, "must be a non-empty JSON array"),
        ({"domains": {}}, "must be a non-empty JSON array"),
        ({"domains": ["x"]}, "domains[0] must be a JSON object"),
        (
            {"domains": [{"pin": "VPWR", "instances": "a", "nope": 1, "net": "V"}]},
            "domains[0] accepts only 'pin', 'instances', 'cell' and 'net'",
        ),
        (
            {"domains": [{"instances": "a", "net": "V"}]},
            "domains[0].pin must be a non-empty power/ground pin name string",
        ),
        (
            {"domains": [{"pin": " ", "instances": "a", "net": "V"}]},
            "domains[0].pin must be a non-empty power/ground pin name string",
        ),
        (
            {"domains": [{"pin": "VPWR", "net": "V"}]},
            "domains[0].instances must be a non-empty instance-name glob string",
        ),
        (
            {"domains": [{"pin": "VPWR", "instances": "a", "cell": 3, "net": "V"}]},
            "domains[0].cell must be a non-empty master-name glob string",
        ),
        (
            {"domains": [{"pin": "VPWR", "instances": "a", "net": 7}]},
            "domains[0].net must be a net-name string or an object",
        ),
        (
            {"domains": [{"pin": "VPWR", "instances": "a", "net": ""}]},
            "domains[0].net must be a net-name string or an object",
        ),
        (
            {"domains": [{"pin": "VPWR", "instances": "a"}]},
            "domains[0].net must be a net-name string or an object",
        ),
        (
            {"domains": [{"pin": "VPWR", "instances": "a", "net": {"other": 1}}]},
            "domains[0].net must be a net-name string or an object",
        ),
        (
            {"domains": [{"pin": "VPWR", "instances": "a", "net": {"same_as": "u1"}}]},
            "domains[0].net.same_as must be an object",
        ),
        (
            {
                "domains": [
                    {"pin": "VPWR", "instances": "a", "net": {"same_as": {"pin": "V"}}}
                ]
            },
            "domains[0].net.same_as must be an object",
        ),
        (
            {
                "domains": [
                    {
                        "pin": "VPWR",
                        "instances": "a",
                        "net": {"same_as": {"instance": "", "pin": "VPWR"}},
                    }
                ]
            },
            "domains[0].net.same_as.instance must be a non-empty instance name string",
        ),
        (
            {
                "domains": [
                    {
                        "pin": "VPWR",
                        "instances": "a",
                        "net": {"same_as": {"instance": "u1", "pin": " "}},
                    }
                ]
            },
            "domains[0].net.same_as.pin must be a non-empty power/ground pin "
            "name string",
        ),
        ({"nope": 1}, "accepts only 'expected_nets'"),
    ],
)
def test_malformed_domains_are_a_clean_request_error(tmp_path, value, message):
    """AC: unknown keys, an empty list and a bad `net` shape are a clean
    `LvsError`."""
    with pytest.raises(LvsError, match=re.escape(message)):
        run_lvs(json.dumps(request(tmp_path, power_connectivity=value)))


def test_cli_reports_a_malformed_domain_with_exit_1(tmp_path, capsys):
    request_path = write(
        tmp_path / "request.json",
        json.dumps(
            request(
                tmp_path / "req",
                power_connectivity={"domains": [{"pin": "VPWR", "instances": "a"}]},
            )
        ),
    )
    capsys.readouterr()
    assert main(["lvs", request_path, "--format", "json"]) == 1
    err = json.loads(capsys.readouterr().err)
    assert "options.power_connectivity.domains[0].net" in err["error"]["message"]


def test_same_as_naming_no_carried_pin_is_a_clean_error(tmp_path):
    """An anchor nothing carries cannot name a net; refusing is the only
    answer that never reads as a verdict -- and when no checked instance
    carries the pin at all, the refusal says so rather than offering names
    (#9056)."""
    with pytest.raises(
        LvsError,
        match=re.escape(
            "domains[0].net.same_as names instance 'MYLIB__INV_1_2' pin 'NOPE'"
        ),
    ) as refused:
        run_lvs(
            json.dumps(
                request(
                    tmp_path,
                    power_connectivity={
                        "domains": [
                            {
                                "pin": "VPWR",
                                "instances": "mylib__inv_1_2",
                                "net": {
                                    "same_as": {
                                        "instance": "mylib__inv_1_2",
                                        "pin": "NOPE",
                                    }
                                },
                            }
                        ]
                    },
                )
            )
        )
    message = str(refused.value)
    assert message.endswith(
        "no checked layout-side instance in this run carries pin 'NOPE'"
    ), "nothing carries the pin, so the refusal offers no names"
    assert "klt extract" not in message


def test_a_misspelt_same_as_instance_is_refused_naming_the_pin_s_carriers(tmp_path):
    """A misspelt anchor is refused with the instances this run checked that
    do carry the pin, so the right spelling is in the error itself and not
    in another tool's output (#9056)."""
    with pytest.raises(
        LvsError,
        match=re.escape("names instance 'MYLIB__INV_1_9' pin 'VPWR'"),
    ) as refused:
        run_lvs(
            json.dumps(
                request(
                    tmp_path,
                    power_connectivity={
                        "domains": [
                            {
                                "pin": "VPWR",
                                "instances": "mylib__inv_1_2",
                                "net": {
                                    "same_as": {
                                        "instance": "mylib__inv_1_9",
                                        "pin": "VPWR",
                                    }
                                },
                            }
                        ]
                    },
                )
            )
        )
    message = str(refused.value)
    assert "carry pin 'VPWR'" in message
    assert "'MYLIB__INV_1_0', 'MYLIB__INV_1_1', 'MYLIB__INV_1_2'" in message
    assert "this run's extracted layout netlist" in message
    assert "klt extract" not in message


def test_unresolved_same_as_lists_carriers_bounded_and_as_observed():
    """The list is the rows' own spelling, stops at the sample limit with the
    remainder counted, and holds the requested pin's instances only (#9056)."""
    limit = _SAME_AS_CARRIER_SAMPLE_LIMIT
    carrying = [row(f"u_vdd_{index:02d}", "VPWR", "VPWR") for index in range(limit + 2)]
    rows = [*carrying, row("PAD_1", "DVDD", "$5", "IO_PAD")]
    (anchored,) = parse_power_domains(
        {
            "domains": [
                {
                    "pin": "VPWR",
                    "instances": "u_vdd_*",
                    "net": {"same_as": {"instance": "u_vdd", "pin": "VPWR"}},
                }
            ]
        }
    )
    with pytest.raises(LvsError) as refused:
        resolve_power_domains([anchored], rows)
    message = str(refused.value)
    assert "'u_vdd_00'" in message, "the rows' spelling, not the anchor's upper case"
    listed = ", ".join(repr(carrier["instance"]) for carrier in carrying[:limit])
    assert listed in message
    assert f"... and {len(carrying) - limit} more" in message
    assert "'u_vdd_10'" not in message
    assert "'u_vdd_11'" not in message
    assert "'PAD_1'" not in message, "another pin's instances are not candidates"


def test_unresolved_same_as_lists_carriers_sorted_and_without_repeats():
    """Sorted without regard to case -- so ``u2`` follows ``U1`` -- and an
    instance placed in two circuits is named once (#9056)."""
    rows = [
        row("X3", "VPWR", "A"),
        row("u2", "VPWR", "B"),
        row("U1", "VPWR", "C"),
        {**row("U1", "VPWR", "D"), "circuit": "SUB"},
    ]
    (anchored,) = parse_power_domains(
        {
            "domains": [
                {
                    "pin": "VPWR",
                    "instances": "x3",
                    "net": {"same_as": {"instance": "u9", "pin": "VPWR"}},
                }
            ]
        }
    )
    with pytest.raises(LvsError) as refused:
        resolve_power_domains([anchored], rows)
    assert str(refused.value).endswith(
        "the checked layout-side instances in this run that carry pin 'VPWR': "
        "'U1', 'u2', 'X3'"
    )


def test_parse_folds_case_and_keeps_the_callers_spelling():
    (domain,) = parse_power_domains(
        {
            "domains": [
                {"pin": " vPwR ", "instances": "U_*", "cell": "Cell_*", "net": " vdd "}
            ]
        }
    )
    assert (domain.pin, domain.net, domain.instances, domain.cell) == (
        "VPWR",
        "VDD",
        "U_*",
        "Cell_*",
    )
    assert domain.same_as is None
    assert domain.raw == {
        "pin": " vPwR ",
        "instances": "U_*",
        "cell": "Cell_*",
        "net": " vdd ",
    }
    (anchored,) = parse_power_domains(
        {"domains": [{"pin": "VPWR", "instances": "u_*", "net": _SAME_AS}]}
    )
    assert anchored.net is None
    assert anchored.same_as == ("U1", "VPWR")
    assert parse_power_domains(False) == []
    assert parse_power_domains({"expected_nets": {"VPWR": "VPWR"}}) == []


def test_unconnected_pin_inside_a_domain_is_still_reported():
    rows = [
        row("U1", "VPWR", "VPWR"),
        row("U2", "VPWR", None),
        row("U1", "VPB", "VPWR"),
    ]
    (domains,) = parse_power_domains(
        {"domains": [{"pin": "VPWR", "instances": "u2", "net": "VDD2"}]}
    )
    (finding,) = _power_connectivity_findings(rows, None, [domains])
    assert finding["rule"] == "power.unconnected_pin"
    assert finding["pin"] == "VPWR"
    assert finding["instance_count"] == 2


def test_domain_covering_every_instance_leaves_nothing_to_be_inconsistent():
    """Edge: an entry that claims every instance of a pin empties the
    consistency group; only the entry's own net is graded then."""
    consistent = [row("U1", "VPWR", "A"), row("U2", "VPWR", "A")]
    split = [row("U1", "VPWR", "A"), row("U2", "VPWR", "B")]
    (domains,) = parse_power_domains(
        {"domains": [{"pin": "vpwr", "instances": "u[12]", "net": "a"}]}
    )
    assert _power_connectivity_findings(consistent, None, [domains]) == []
    (unexpected,) = _power_connectivity_findings(split, None, [domains])
    assert unexpected["rule"] == "power.unexpected_pin_net"
    assert unexpected["domain_index"] == 0
    assert [g["net"] for g in unexpected["nets"]] == ["B"]


def test_inconsistent_finding_names_domains_as_a_way_out():
    (finding,) = _power_connectivity_findings(
        [row("U1", "VPWR", "A"), row("U2", "VPWR", "B")], None
    )
    assert finding["rule"] == "power.inconsistent_pin_net"
    assert "options.power_connectivity.domains" in finding["description"]
    assert "options.power_connectivity.expected_nets" in finding["description"]
    assert "options.power_connectivity: false" in finding["description"]


def test_cell_glob_narrows_the_claimed_instances():
    """Two masters placing the same instance name: ``cell`` picks which, and
    the other is left to the remaining group."""
    rows = [row("U1", "VPWR", "A", "CELL_A"), row("U1", "VPWR", "A", "CELL_B")]
    (both,) = parse_power_domains(
        {"domains": [{"pin": "VPWR", "instances": "u1", "net": "A"}]}
    )
    assert _power_connectivity_findings(rows, None, [both]) == []
    (one,) = parse_power_domains(
        {"domains": [{"pin": "VPWR", "instances": "u1", "cell": "cell_a", "net": "A"}]}
    )
    (finding,) = _power_connectivity_findings(rows, None, [one])
    assert finding["rule"] == "power.merged_domains"
    assert "of cell matching 'cell_a'" in finding["description"]
    assert finding["nets"][0]["instances"] == [
        {"circuit": "TOP", "instance": "U1", "cell": "CELL_A"},
        {"circuit": "TOP", "instance": "U1", "cell": "CELL_B"},
    ]


def test_overlapping_entries_on_one_net_are_both_merged():
    """Two entries claiming overlapping instances with one net split a domain
    in two: each is reported against the other, the narrower entry because
    the wider one reaches instances beyond it, the wider because the narrower
    claims its instance too."""
    rows = [row("U1", "VPWR", "A"), row("U2", "VPWR", "A")]
    first, second = parse_power_domains(
        {
            "domains": [
                {"pin": "VPWR", "instances": "u*", "net": "A"},
                {"pin": "VPWR", "instances": "u1", "net": "A"},
            ]
        }
    )
    findings = _power_connectivity_findings(rows, None, [first, second])
    assert [f["rule"] for f in findings] == ["power.merged_domains"] * 2
    by_index = {f["domain_index"]: f for f in findings}
    assert sorted(by_index) == [0, 1]
    assert "shared with domains[1]" in by_index[0]["description"]
    assert "shared with domains[0]" in by_index[1]["description"]


def test_entries_matching_the_same_instances_are_both_merged():
    """Equal match sets leave no instance *outside* either entry, so only the
    overlap itself can show that the declaration splits one domain in two."""
    rows = [row("U_MAIN", "VPWR", "VPWR"), row("U_SW_1", "VPWR", "$7")]
    domains = parse_power_domains(
        {
            "domains": [
                {"pin": "VPWR", "instances": "u_sw_*", "net": "$7"},
                {"pin": "VPWR", "instances": "*_1", "net": "$7"},
            ]
        }
    )
    findings = _power_connectivity_findings(rows, None, domains)
    assert [(f["rule"], f["domain_index"]) for f in findings] == [
        ("power.merged_domains", 0),
        ("power.merged_domains", 1),
    ]
    assert "shared with domains[1]" in findings[0]["description"]
    assert "shared with domains[0]" in findings[1]["description"]


def test_overlapping_entries_on_different_nets_are_not_a_merged_domain():
    """Overlap is only a split domain when both entries name one net; on two
    nets the contradiction is already the later grading's
    ``power.unexpected_pin_net``, not a short between domains."""
    rows = [row("U_MAIN", "VPWR", "VPWR"), row("U_SW_1", "VPWR", "$7")]
    domains = parse_power_domains(
        {
            "domains": [
                {"pin": "VPWR", "instances": "u_sw_*", "net": "$7"},
                {"pin": "VPWR", "instances": "*_1", "net": "$8"},
            ]
        }
    )
    findings = _power_connectivity_findings(rows, None, domains)
    assert [(f["rule"], f["domain_index"]) for f in findings] == [
        ("power.unexpected_pin_net", 1)
    ]


def test_same_as_net_is_folded_to_the_case_the_grading_compares_in():
    """An in-process extraction keeps a label's case (``vdd_sw``) while the
    declared net and every comparison are upper case: a ``same_as`` net must
    be folded like a literal one, or a clean domain reads as misplaced and a
    short is not seen."""
    clean = [row("U_MAIN", "VPWR", "VPWR"), row("U_SW_1", "VPWR", "vdd_sw")]
    anchored = parse_power_domains(
        {
            "domains": [
                {
                    "pin": "VPWR",
                    "instances": "u_sw_*",
                    "net": {"same_as": {"instance": "u_sw_1", "pin": "VPWR"}},
                }
            ]
        }
    )
    assert _power_connectivity_findings(clean, None, anchored) == []
    (resolved,) = resolve_power_domains(anchored, clean)
    assert resolved.net == "VDD_SW"

    shorted = [row("U_MAIN", "VPWR", "vdd_sw"), row("U_SW_1", "VPWR", "vdd_sw")]
    (finding,) = _power_connectivity_findings(shorted, None, anchored)
    assert finding["rule"] == "power.merged_domains"
    assert finding["expected_net"] == "VDD_SW"


def test_same_as_may_anchor_on_another_master_than_the_cell_glob():
    """``cell`` narrows the instances a domain *claims*, not where its
    ``same_as`` anchor may sit: a standard-cell domain anchored on the I/O
    pad or power-switch macro that supplies it."""
    rows = [
        row("U_MAIN", "VPWR", "VPWR", "STD_A"),
        row("U_SW_1", "VPWR", "$5", "STD_A"),
        row("PAD_1", "DVDD", "$5", "IO_PAD"),
    ]
    domains = parse_power_domains(
        {
            "domains": [
                {
                    "pin": "VPWR",
                    "instances": "u_sw_*",
                    "cell": "std_*",
                    "net": {"same_as": {"instance": "pad_1", "pin": "DVDD"}},
                }
            ]
        }
    )
    assert _power_connectivity_findings(rows, None, domains) == []
    (resolved,) = resolve_power_domains(domains, rows)
    assert resolved.net == "$5"


def test_domains_are_graded_only_for_a_gate_level_reference(tmp_path):
    """Like the rest of the option: parsed and echoed for every reference
    form, graded only for ``gate-level-verilog``."""
    built = request(tmp_path, power_connectivity={"domains": SWITCHED})
    built["reference"] = {"netlist": built["layout"]["netlist"], "top": "top"}
    report = run_lvs(json.dumps(built))
    assert report["power_connectivity"]["status"] == "unchecked"
    assert "plain-element" in report["power_connectivity"]["reason"]
    assert "unmatched_domains" not in report["power_connectivity"]
    assert report["options"]["power_connectivity"] == {"domains": SWITCHED}
