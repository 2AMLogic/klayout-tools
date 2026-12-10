"""The `extracted_nets` map of a `klt pex` testbench measurement, as pure text.

The `run_pex` behaviour built on it lives in `tests/test_pex_extracted_nets.py`.
"""

import copy

import pytest

from klayout_tools import pex_net_map
from klayout_tools.pex import PexError

_BODY = """
* testbench
.include "dut.spice"
Xdut ra rb RES
Xother ra rb res
+ W=1 L=2
Xgolden out golden
Xdeep a b helper
"""
_DUT_CIRCUITS = frozenset({"res", "helper"})


def _resolved(expr, mapping, body=_BODY):
    """The one declaration of a single-expression request, resolved against ``body``."""
    request = {"measurements": [{"name": "m", "expr": expr, "extracted_nets": mapping}]}
    maps = pex_net_map.declarations(request).resolve(body, _DUT_CIRCUITS)
    return maps.declarations["m"]


@pytest.mark.parametrize(
    ("expr", "mapping", "rewritten"),
    [
        ("v(xdut.out1) AT=1u", {"out1": "outa|inb"}, "v(xdut.outa|inb) AT=1u"),
        ("v(xdut.out1) - v(xdut.out10)", {"out1": "a"}, "v(xdut.a) - v(xdut.out10)"),
        ("v(xdut.out1) - v(xdut.out10)", {"out10": "b"}, "v(xdut.out1) - v(xdut.b)"),
        ("v(xref.out1) - v(xdut.out1)", {"out1": "a"}, "v(xref.out1) - v(xdut.a)"),
        ("v(xdut.out1) + v(x1.xdut.out1)", {"out1": "a"}, "v(xdut.a) + v(x1.xdut.a)"),
        ("v(x1.xdut.xsub.out1)", {"xsub.out1": "n5"}, "v(x1.xdut.n5)"),
        ("v(XDUT.OUT1)", {"out1": "a"}, "v(XDUT.a)"),
        ("v(xdut.a) + v(xdut.b)", {"a": "b", "b": "c"}, "v(xdut.b) + v(xdut.c)"),
        ("v(xdut.out1_x) + v(xdut.xout1)", {"out1": "a"}, None),
        ("v(xdutx.out1)", {"out1": "a"}, None),
    ],
)
def test_only_dut_instance_tokens_are_rewritten_in_one_pass(expr, mapping, rewritten):
    if rewritten is None:
        with pytest.raises(PexError, match="does not reference"):
            _resolved(expr, mapping)
        return
    assert _resolved(expr, mapping).rewritten == rewritten


def test_dut_instances_are_the_x_cards_calling_a_dut_file_circuit():
    assert pex_net_map.dut_instances(_BODY, _DUT_CIRCUITS) == (
        "Xdut",
        "Xother",
        "Xdeep",
    )
    assert pex_net_map.dut_instances(_BODY, frozenset({"res"})) == ("Xdut", "Xother")
    assert pex_net_map.dut_instances("Xgolden out golden", _DUT_CIRCUITS) == ()


def test_unreferenced_key_names_the_dut_instances_or_their_absence():
    with pytest.raises(PexError, match="instantiates the DUT as Xdut, Xother, Xdeep"):
        _resolved("v(xgolden.out1)", {"out1": "a"})
    with pytest.raises(PexError, match="no X card calling a circuit of its DUT file"):
        _resolved("v(xdut.out1)", {"out1": "a"}, body="Xref a b golden")


def test_an_unreadable_testbench_leaves_the_declarations_unresolved():
    maps = pex_net_map.declarations(
        {
            "measurements": [
                {"name": "m", "expr": "v(xdut.a)", "extracted_nets": {"a": "b"}}
            ]
        }
    )
    assert maps.resolve(None, _DUT_CIRCUITS) is maps


@pytest.mark.parametrize(
    ("nets", "message"),
    [
        ({}, "non-empty object"),
        (["a", "b"], "non-empty object"),
        ({"a": "$5"}, r"anonymous net name.*\"sides\": \"schematic\".*--pins"),
        ({"a": "\\$5"}, "anonymous net name"),
        ({"a": ""}, "two non-empty strings"),
        ({"a": " b"}, "two non-empty strings"),
        ({"a b": "c"}, "two non-empty strings"),
        ({"a": 5}, "two non-empty strings"),
        ({"A": "x", "a": "y"}, "names 'a' twice"),
    ],
)
def test_malformed_mapping_is_refused_from_the_request_alone(nets, message):
    measurement = {"name": "m", "expr": "v(xdut.a)", "extracted_nets": nets}
    with pytest.raises(PexError, match=f"measurement 'm'.*{message}"):
        pex_net_map.declarations({"measurements": [measurement]})


def test_unusable_declarations_are_refused_from_the_request_alone():
    card = {"name": "m", "spice": ".meas tran m FIND v(xdut.a) AT=1u"}
    with pytest.raises(
        PexError, match="cannot declare both 'sides' and 'extracted_nets'"
    ):
        pex_net_map.declarations(
            {
                "measurements": [
                    {**card, "sides": "schematic", "extracted_nets": {"a": "b"}}
                ]
            }
        )
    with pytest.raises(PexError, match="declares neither"):
        pex_net_map.declarations(
            {
                "measurements": [
                    {
                        "name": "m",
                        "crossings": {"signal": "v(xdut.a)"},
                        "extracted_nets": {"a": "b"},
                    }
                ]
            }
        )
    with pytest.raises(
        PexError, match=r"measurement None \(measurements\[0\].*needs a name"
    ):
        pex_net_map.declarations(
            {"measurements": [{"spice": card["spice"], "extracted_nets": {"a": "b"}}]}
        )


def test_a_request_without_maps_declares_nothing_and_plans_no_leg(tmp_path):
    request = {"measurements": [{"name": "m", "expr": "v(a)"}]}
    assert pex_net_map.declarations(request) is pex_net_map.NONE
    maps = pex_net_map.plan_legs(
        [pex_net_map.NONE],
        str(tmp_path / "absent.spice"),
        str(tmp_path / "none.spice"),
    )
    assert maps == [pex_net_map.NONE]
    maps[0].apply(request, "extracted")
    assert request["measurements"][0]["expr"] == "v(a)"


def test_step_scoped_measurements_keep_their_reported_name():
    request = {
        "analysis_steps": [
            {
                "name": "pulse",
                "analysis": {"kind": "tran", "args": "1n 1u"},
                "measurements": [
                    {"name": "raw", "expr": "v(xdut.a)", "extracted_nets": {"a": "b"}}
                ],
            }
        ]
    }
    (decl,) = pex_net_map.declarations(request).declarations.values()
    assert (decl.name, decl.where) == ("pulse.raw", "pulse.measurements[0]")


def test_netlist_names_are_every_case_folded_token_but_no_comment(tmp_path):
    netlist = tmp_path / "leg.spice"
    netlist.write_text(
        "* extracted by klt extract\n"
        "* cell RES\n"
        "* pin RA\n"
        ".SUBCKT RES RA INB|OUTA\n"
        "* net $5 is only a comment here\n"
        "R$1 RA INB|OUTA 289.2 res_generic_po L=6U\n"
        "+ W=1U\n"
        ".ENDS RES\n"
    )
    names = pex_net_map.netlist_names(str(netlist))
    assert {"ra", "inb|outa", "289.2", "res_generic_po", "l=6u", "w=1u"} <= names
    assert "$5" not in names and "r$1" not in names


def _planned(request, names, device_only=None):
    maps = pex_net_map.declarations(request).resolve(_BODY, _DUT_CIRCUITS)
    return maps.plan({"extracted": names, "device-only": device_only})


def test_a_measurement_whose_mapped_net_is_missing_is_left_off_the_leg():
    request = {
        "measurements": [
            {"name": "vout", "spice": ".meas tran vout FIND v(xdut.ra) AT=1u"},
            {
                "name": "vmid",
                "spice": ".meas tran vmid FIND v(xdut.mid) AT=1u",
                "extracted_nets": {"mid": "INB|OUTA"},
            },
            {
                "name": "vclk",
                "expr": "v(xdut.clk)",
                "extracted_nets": {"clk": "NOWHERE"},
            },
        ],
        "analysis_steps": [
            {
                "name": "pulse",
                "analysis": {"kind": "tran", "args": "1n 1u"},
                "measurements": [
                    {
                        "name": "sv",
                        "expr": "v(xdut.mid)",
                        "extracted_nets": {"mid": "INB|OUTA"},
                    }
                ],
            }
        ],
    }
    planned = _planned(
        request, frozenset({"ra", "inb|outa", "clk.trunk"}), frozenset({"ra"})
    )
    assert planned.left_out == {
        "extracted": {"vclk": ("clk",)},
        "device-only": {"vmid": ("mid",), "vclk": ("clk",), "pulse.sv": ("mid",)},
    }
    leg = copy.deepcopy(request)
    planned.apply(leg, "extracted")
    assert [m["name"] for m in leg["measurements"]] == ["vout", "vmid"]
    assert leg["measurements"][0] == request["measurements"][0]
    assert leg["measurements"][1]["spice"] == (
        ".meas tran vmid FIND v(xdut.INB|OUTA) AT=1u"
    )
    assert leg["analysis_steps"][0]["measurements"] == [
        {
            "name": "sv",
            "expr": "v(xdut.INB|OUTA)",
            "extracted_nets": {"mid": "INB|OUTA"},
        }
    ]
    assert request["measurements"][1]["spice"].endswith("v(xdut.mid) AT=1u")
    device_only = copy.deepcopy(request)
    planned.apply(device_only, "device-only")
    assert [m["name"] for m in device_only["measurements"]] == ["vout"]
    assert device_only["analysis_steps"][0]["measurements"] == []
    assert planned.declarations["vmid"].disclosure() == {
        "nets": {"mid": "INB|OUTA"},
        "schematic": ".meas tran vmid FIND v(xdut.mid) AT=1u",
        "extracted": ".meas tran vmid FIND v(xdut.INB|OUTA) AT=1u",
    }


def test_a_mapped_name_is_sought_case_folded_and_by_its_last_path_component():
    request = {
        "measurements": [
            {"name": "m", "expr": "v(xdut.a)", "extracted_nets": {"a": "inb|OUTA"}},
            {"name": "n", "expr": "v(xdut.b)", "extracted_nets": {"b": "xsub.out2"}},
            {"name": "o", "expr": "v(xdut.c)", "extracted_nets": {"c": "outa"}},
        ]
    }
    planned = _planned(request, frozenset({"inb|outa", "out2"}))
    assert planned.left_out["extracted"] == {"o": ("c",)}
    assert planned.declarations["o"].absent_message(("c",)) == (
        "extracted_nets maps 'c' to 'outa', which is not a net of the extracted netlist"
    )


def test_an_intermediate_cannot_declare_a_map():
    request = {
        "analysis_steps": [
            {
                "name": "pulse",
                "analysis": {"kind": "tran", "args": "1n 1u"},
                "measurements": [
                    {
                        "name": "raw",
                        "expr": "v(xdut.mid)",
                        "intermediate": True,
                        "extracted_nets": {"mid": "INB|OUTA"},
                    }
                ],
            }
        ]
    }
    with pytest.raises(
        PexError, match=r"pulse\.raw.*'intermediate' expression cannot declare"
    ):
        pex_net_map.declarations(request)
