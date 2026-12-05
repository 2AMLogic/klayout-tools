"""Tests for the netlist-port pin labels and unrouted reasons that
`klayout_tools.layout_plan_execute` reports (#4966). Split out of
`test_layout_plan_execute.py` to keep it under its file-size ceiling.
"""

from __future__ import annotations

import collections
import gzip

import klayout.db as kdb
import pytest

from klayout_tools import pdk
from klayout_tools.layout_plan import LayoutPlanError
from klayout_tools.layout_plan_execute import (
    execute_layout_plan,
    execute_layout_plan_document,
)
from klayout_tools.netlist_digest import build_netlist_digest
from test_layout_plan_execute import (
    _GATE_RAIL_NETLIST,
    _gate_rail_request,
    _make_install,
)


@pytest.fixture(autouse=True)
def _isolate(monkeypatch):
    monkeypatch.delenv("PDK_ROOT", raising=False)
    monkeypatch.delenv("PDK", raising=False)
    monkeypatch.setattr(pdk, "STORE_DIRS", [])
    monkeypatch.setattr(pdk, "CONVENTIONAL_PREFIXES", [])


@pytest.fixture()
def pdk_root(tmp_path):
    root = tmp_path / "pdk_install"
    _make_install(root, "sky130A")
    return root


def test_execute_promotes_subckt_ports_to_labelled_pins(tmp_path, pdk_root):
    # #4966: every subckt port net becomes a labelled top-level pin so `klt
    # lvs` has ports to compare; D1 is also router-wired, so it is promoted
    # without a duplicate label (compose's router_labelled handling).
    request = _gate_rail_request(tmp_path, pdk_root, _GATE_RAIL_NETLIST)
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    pins_by_net = {pin["net"]: pin for pin in response["pins"]}
    assert set(pins_by_net) == {"VBIAS", "D1", "D2", "D3"}
    assert all(pin["labelled"] for pin in pins_by_net.values())
    assert response["unrouted_reasons"] == []


def test_execute_surfaces_unrouted_reasons(tmp_path, pdk_root):
    # #4966: a net in `unrouted_nets[]` carries its compose() reason. The
    # same-facing VSS bundle routes via #6920's automatic plane climb by
    # default; pinning its plane through `routing.nets` keeps it unroutable,
    # which is what this feature test needs as its vehicle.
    netlist = """
.subckt gate_rail VBIAS D1 D2 D3
M1 D1 VBIAS VSS VSS nfet L=0.28U W=0.42U
M2 D2 VBIAS VSS VSS nfet L=0.28U W=0.42U
M3 D3 VBIAS VSS VSS nfet L=0.28U W=0.42U
.ends
"""
    request = _gate_rail_request(tmp_path, pdk_root, netlist)
    request["routing"]["nets"] = {"VSS": {"layer_role": "metal"}}
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    assert "VSS" in response["unrouted_nets"]
    reasons = {r["net"]: r["reason"] for r in response["unrouted_reasons"]}
    assert set(reasons) == set(response["unrouted_nets"])
    assert reasons["VSS"]


def test_execute_warns_for_subckt_port_without_mapped_device_port(tmp_path, pdk_root):
    # Port VX touches only M3's bulk (deliberately unmapped): a warning, no
    # label, no crash.
    netlist = """
.subckt gate_rail VBIAS D1 D2 D3 VX
M1 D1 VBIAS S1 S1 nfet L=0.28U W=0.42U
M2 D2 VBIAS D1 D1 nfet L=0.28U W=0.42U
M3 D3 VBIAS S3 VX nfet L=0.28U W=0.42U
.ends
"""
    request = _gate_rail_request(tmp_path, pdk_root, netlist)
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    assert any("netlist port 'VX'" in w for w in response["warnings"])
    assert "VX" not in {pin["net"] for pin in response["pins"]}


# ---------------------------------------------------------------------------
# GDS interface labels (#8617): the block's top-cell text is its `.subckt`
# port list, in the netlist's own spelling -- not the digest's upper-cased
# keys, and not every routed net.
# ---------------------------------------------------------------------------

#: A mixed-case header. `Vbias` is a three-gate bundle and `mid` (M1's drain
#: to M2's source) a routed *internal* net; `d1`/`D2`/`d3` are single-terminal
#: ports. Canonical (digest) names: VBIAS, MID, D1, D2, D3.
_MIXED_CASE_NETLIST = """
.subckt gate_rail Vbias d1 D2 d3
M1 mid Vbias d1 d1 nfet L=0.28U W=0.42U
M2 D2 Vbias mid mid nfet L=0.28U W=0.42U
M3 d3 Vbias S3 S3 nfet L=0.28U W=0.42U
.ends
"""

_DECLARED_PORTS = {"Vbias", "d1", "D2", "d3"}
_SPELLING = {"VBIAS": "Vbias", "D1": "d1", "D2": "D2", "D3": "d3"}


def _top_texts(gds_path: str) -> collections.Counter:
    """Every text on the written top cell itself, with multiplicity."""
    layout = kdb.Layout()
    layout.read(gds_path)
    top = layout.top_cell()
    texts: collections.Counter = collections.Counter()
    for index in layout.layer_indexes():
        for shape in top.shapes(index).each():
            if shape.is_text():
                texts[shape.text_string] += 1
    return texts


@pytest.mark.parametrize("globals_card", ["", ".global S3 MID Vbias\n"])
def test_execute_labels_exactly_the_declared_ports_in_source_spelling(
    tmp_path, pdk_root, globals_card
):
    # MID must still route as an implicit global. Vbias is both global and
    # explicitly declared, so it still gets its one mixed-case port label.
    request = _gate_rail_request(tmp_path, pdk_root, globals_card + _MIXED_CASE_NETLIST)
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    assert response["unrouted_nets"] == []
    # One text per declared port, spelled as the header spells it; the routed
    # internal net MID is no interface and writes none.
    assert _top_texts(response["gds_path"]) == dict.fromkeys(_DECLARED_PORTS, 1)
    # Internal connections still route, and every JSON identifier stays the
    # canonical (upper-case) digest name.
    assert {net["net"] for net in response["nets"]} == {"MID", "VBIAS"}
    assert all(net["routed"] for net in response["nets"])
    assert {pin["net"] for pin in response["pins"]} == set(_SPELLING)
    assert all(pin["labelled"] for pin in response["pins"])


@pytest.mark.parametrize(
    ("header_name", "parameters", "top"),
    [
        ('"gate(rail)"', "", "gate(rail)"),
        ('"gate(rail)"', " w=1u", "gate(rail)(w=1u)"),
        ('"gate(w=1u)"', "", "gate(w=1u)"),
    ],
)
def test_parenthesized_circuit_uses_its_own_header(
    tmp_path, pdk_root, header_name, parameters, top
):
    netlist = ".global S3\n.subckt gate d1\n.ends\n" + _MIXED_CASE_NETLIST.replace(
        "gate_rail Vbias d1 D2 d3", f"{header_name} Vbias d1 D2 d3{parameters}"
    )
    request = _gate_rail_request(tmp_path, pdk_root, netlist)
    request["netlist"]["top"] = top
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    assert response["unrouted_nets"] == []
    assert _top_texts(response["gds_path"]) == dict.fromkeys(_DECLARED_PORTS, 1)
    assert {pin["net"] for pin in response["pins"]} == set(_SPELLING)


@pytest.mark.parametrize("ports", [_DECLARED_PORTS, set()], ids=["four", "zero"])
def test_included_interface_excludes_implicit_global(tmp_path, pdk_root, ports):
    netlist = _MIXED_CASE_NETLIST
    if not ports:
        netlist = netlist.replace("gate_rail Vbias d1 D2 d3", "gate_rail")
    (tmp_path / "inner.spice").write_text(netlist)
    request = _gate_rail_request(
        tmp_path, pdk_root, '.global S3\n.include "inner.spice"\n'
    )
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    assert response["unrouted_nets"] == []
    assert _top_texts(response["gds_path"]) == dict.fromkeys(ports, 1)
    assert {pin["net"] for pin in response["pins"]} == {port.upper() for port in ports}


@pytest.mark.parametrize("ports", [_DECLARED_PORTS, set()], ids=["four", "zero"])
def test_gzip_root_interface_excludes_implicit_global(tmp_path, pdk_root, ports):
    netlist = ".global S3\n" + _MIXED_CASE_NETLIST
    if not ports:
        netlist = netlist.replace("gate_rail Vbias d1 D2 d3", "gate_rail")
    request = _gate_rail_request(tmp_path, pdk_root, netlist)
    compressed = tmp_path / "gate_rail.spice.gz"
    compressed.write_bytes(gzip.compress(netlist.encode()))
    request["netlist"]["path"] = str(compressed)
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    assert response["unrouted_nets"] == []
    assert _top_texts(response["gds_path"]) == dict.fromkeys(ports, 1)
    assert sorted(pin["net"] for pin in response["pins"]) == sorted(
        port.upper() for port in ports
    )


@pytest.mark.parametrize(
    ("include", "compressed_root", "ports"),
    [
        ("gate_rail.spice", False, _DECLARED_PORTS),
        ('"gate_rail.spice"', False, {"d1"}),
        ("gate_rail.spice", True, {"d1"}),
    ],
    ids=["bare", "quoted", "gzip-bare"],
)
def test_symlinked_root_uses_reader_include_for_ports(
    tmp_path, pdk_root, include, compressed_root, ports
):
    # The fixture writes the four-port gate_rail.spice beside the symlink.
    request = _gate_rail_request(tmp_path, pdk_root, _MIXED_CASE_NETLIST)
    library = tmp_path / "library"
    library.mkdir()
    target = library / "top.spice"
    content = f".include {include}\n".encode()
    target.write_bytes(gzip.compress(content) if compressed_root else content)
    (library / "gate_rail.spice").write_text(
        _MIXED_CASE_NETLIST.replace("gate_rail Vbias d1 D2 d3", "gate_rail d1")
    )
    link = tmp_path / "top.spice"
    link.symlink_to(target)
    request["netlist"]["path"] = str(link)
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    assert response["unrouted_nets"] == []
    assert _top_texts(response["gds_path"]) == dict.fromkeys(ports, 1)
    assert sorted(pin["net"] for pin in response["pins"]) == sorted(
        port.upper() for port in ports
    )


@pytest.mark.parametrize(
    ("token", "label"),
    [('"d1"', "d1"), (r"\$1", "$1"), ("'Bus A'", "Bus A"), ('"a;B=c,d"', "a;B=c,d")],
)
def test_quoted_or_escaped_port_keeps_global_internal(tmp_path, pdk_root, token, label):
    netlist = ".global S3\n" + _MIXED_CASE_NETLIST.replace("d1", token)
    request = _gate_rail_request(tmp_path, pdk_root, netlist)
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    assert _top_texts(response["gds_path"]) == {label: 1, "Vbias": 1, "D2": 1, "d3": 1}
    assert len(response["pins"]) == 4
    assert all(pin["labelled"] for pin in response["pins"])


@pytest.mark.parametrize(
    "circuit_token",
    [
        '"Drivers Clock"',
        '"Driver\'s Clock"',
        r'''"Driver\'s Clock"''',
        r'''"Driver\"s Clock"''',
        r'''"Driver\\s Clock"''',
        r'''"Driver\047s Clock"''',
        r'''"Driver\303\251 Clock"''',
        r'''"Driver\x41 Clock"''',
        r"Driver\x41",
    ],
)
def test_circuit_name_decoding_keeps_global_internal(tmp_path, pdk_root, circuit_token):
    netlist = ".global S3\n" + _MIXED_CASE_NETLIST.replace("gate_rail", circuit_token)
    request = _gate_rail_request(tmp_path, pdk_root, netlist)
    del request["netlist"]["top"]
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    assert response["unrouted_nets"] == []
    assert _top_texts(response["gds_path"]) == dict.fromkeys(_DECLARED_PORTS, 1)
    assert len(response["pins"]) == 4
    assert all(pin["labelled"] for pin in response["pins"])


def test_non_ascii_port_name_keeps_global_internal(tmp_path, pdk_root):
    netlist = ".global S3\n" + _MIXED_CASE_NETLIST.replace("d1", "µé")
    request = _gate_rail_request(tmp_path, pdk_root, netlist)
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    assert response["unrouted_nets"] == []
    assert _top_texts(response["gds_path"]) == {"Vbias": 1, "µé": 1, "D2": 1, "d3": 1}
    assert {pin["net"] for pin in response["pins"]} == {"VBIAS", "µÉ", "D2", "D3"}


@pytest.mark.parametrize("selection", ["circuit", "library"])
def test_mass_does_not_use_sharp_s_header(tmp_path, pdk_root, selection):
    if selection == "circuit":
        netlist = '.subckt "Maß" d1\n.ends\n' + _MIXED_CASE_NETLIST.replace(
            "gate_rail", "MASS"
        )
        top = "mass"
    else:
        (tmp_path / "corners.lib").write_text(
            '.lib "Maß"\n.subckt gate_rail d1\n.ends\n.endl\n'
            f".lib mass\n{_MIXED_CASE_NETLIST}.endl\n"
        )
        netlist = '.lib "corners.lib" MASS\n'
        top = "gate_rail"
    request = _gate_rail_request(tmp_path, pdk_root, netlist)
    request["netlist"]["top"] = top
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    assert response["unrouted_nets"] == []
    assert _top_texts(response["gds_path"]) == dict.fromkeys(_DECLARED_PORTS, 1)
    assert {pin["net"] for pin in response["pins"]} == set(_SPELLING)


@pytest.mark.parametrize(
    ("token", "label"),
    [(r'"Volt\" A"', 'Volt" A'), (r"'Bus\' A'", "Bus' A"), (r'"End\\"', "End\\")],
)
def test_escaped_quotes_after_parameter_keep_port_spelling(
    tmp_path, pdk_root, token, label
):
    netlist = _MIXED_CASE_NETLIST.replace("d1", token).replace(
        ".subckt gate_rail Vbias", ".subckt gate_rail Vbias w=1"
    )
    request = _gate_rail_request(tmp_path, pdk_root, netlist)
    del request["netlist"]["top"]  # KLayout specializes the circuit for w=1.
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    assert response["unrouted_nets"] == []
    assert _top_texts(response["gds_path"]) == {label: 1, "Vbias": 1, "D2": 1, "d3": 1}


def test_final_port_spelling_after_a_similarly_named_parameter(tmp_path, pdk_root):
    netlist = _MIXED_CASE_NETLIST.replace("D2 d3\n", "D2 D3value = 1 d3\n")
    request = _gate_rail_request(tmp_path, pdk_root, netlist)
    del request["netlist"]["top"]
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    assert _top_texts(response["gds_path"]) == dict.fromkeys(_DECLARED_PORTS, 1)


def test_colliding_routing_keys_are_reported_before_writing_gds(tmp_path, pdk_root):
    netlist = _MIXED_CASE_NETLIST.replace("d1", "Out.A").replace("D2", "Out_A")
    request = _gate_rail_request(tmp_path, pdk_root, netlist)
    digest = build_netlist_digest(request["netlist"]["path"], top="gate_rail")
    assert sorted(
        net["port_name"] for net in digest["nets"] if net["name"] == "OUT_A"
    ) == ["Out.A", "Out_A"]

    with pytest.raises(LayoutPlanError, match="ambiguous canonical net name 'OUT_A'"):
        execute_layout_plan_document(request, request_dir=str(tmp_path))
    assert not (tmp_path / "gate_rail_0.gds").exists()

    # An older digest has already lost the original spellings, but still
    # contains two records claiming the same routing key.
    for net in digest["nets"]:
        net.pop("port_name", None)
    digest.pop("has_declared_interface")
    with pytest.raises(LayoutPlanError, match="ambiguous canonical net name 'OUT_A'"):
        execute_layout_plan(request, digest, request_dir=str(tmp_path))
    assert not (tmp_path / "gate_rail_0.gds").exists()


def test_canonical_routing_overrides_still_resolve_mixed_case_ports(tmp_path, pdk_root):
    request = _gate_rail_request(tmp_path, pdk_root, _MIXED_CASE_NETLIST)
    request["routing"]["nets"] = {
        "VBIAS": {"layer_role": "metal"},
        "MID": {"layer_role": "metal"},
    }
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    assert response["unrouted_nets"] == []
    assert _top_texts(response["gds_path"]) == dict.fromkeys(_DECLARED_PORTS, 1)


def test_explicitly_empty_subckt_routes_internal_nets_without_labels(
    tmp_path, pdk_root
):
    netlist = _MIXED_CASE_NETLIST.replace(
        ".subckt gate_rail Vbias d1 D2 d3", ".subckt gate_rail"
    )
    request = _gate_rail_request(tmp_path, pdk_root, netlist)
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    assert response["pins"] == []
    assert {net["net"] for net in response["nets"] if net["routed"]} == {"VBIAS", "MID"}
    assert _top_texts(response["gds_path"]) == {}


def test_an_older_digest_without_port_spelling_still_executes(tmp_path, pdk_root):
    # A caller handing in a prebuilt digest that predates `port_name` gets the
    # available (canonical) names on its ports -- and still no internal label.
    request = _gate_rail_request(tmp_path, pdk_root, _MIXED_CASE_NETLIST)
    digest = build_netlist_digest(request["netlist"]["path"], top="gate_rail")
    del digest["has_declared_interface"]
    for net in digest["nets"]:
        net.pop("port_name", None)
    response = execute_layout_plan(request, digest, request_dir=str(tmp_path))

    assert response["unrouted_nets"] == []
    assert _top_texts(response["gds_path"]) == dict.fromkeys(_SPELLING, 1)
    assert all(pin["labelled"] for pin in response["pins"])


def test_labelled_follows_the_text_written_for_an_unrouted_port(tmp_path, pdk_root):
    # `Vss` is a port whose every route leg is rejected (its plane is pinned
    # to one that cannot reach the pins): no text exists for it, so `labelled`
    # must say so, while every other port stays labelled under its own
    # spelling. The failure is pinned by `routing.nets`, not by row spacing.
    netlist = """
.subckt gate_rail Vbias d1 D2 d3 Vss
M1 d1 Vbias Vss Vss nfet L=0.28U W=0.42U
M2 D2 Vbias Vss Vss nfet L=0.28U W=0.42U
M3 d3 Vbias Vss Vss nfet L=0.28U W=0.42U
.ends
"""
    request = _gate_rail_request(tmp_path, pdk_root, netlist)
    request["routing"]["nets"] = {"VSS": {"layer_role": "metal"}}
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    assert response["unrouted_nets"] == ["VSS"]
    texts = _top_texts(response["gds_path"])
    assert texts == dict.fromkeys(_DECLARED_PORTS, 1)
    labelled = {pin["net"]: pin["labelled"] for pin in response["pins"]}
    assert labelled == {"VBIAS": True, "D1": True, "D2": True, "D3": True, "VSS": False}
    # The report agrees with the stream, port by port.
    spelling = {**_SPELLING, "VSS": "Vss"}
    assert {net: texts[spelling[net]] == 1 for net in labelled} == labelled
    assert any(
        "VSS" in note and "not labelled" in note
        for note in response["drc_hints"]["notes"]
    )


def test_a_netlist_without_ports_keeps_labelling_its_routed_nets(tmp_path, pdk_root):
    # With no declared interface there is nothing to restrict labels to: a flat
    # netlist keeps its pre-#8617 labels, so its routed nets stay nameable.
    netlist = """
M1 d1 Vbias S1 S1 nfet L=0.28U W=0.42U
M2 D2 Vbias d1 d1 nfet L=0.28U W=0.42U
M3 d3 Vbias S3 S3 nfet L=0.28U W=0.42U
"""
    request = _gate_rail_request(tmp_path, pdk_root, netlist)
    del request["netlist"]["top"]
    response = execute_layout_plan_document(request, request_dir=str(tmp_path))

    routed = {net["net"] for net in response["nets"] if net["routed"]}
    assert routed
    assert routed <= set(_top_texts(response["gds_path"]))
