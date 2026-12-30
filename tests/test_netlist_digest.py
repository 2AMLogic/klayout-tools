"""Tests for `klayout_tools.netlist_digest` (issue #1130, Phase A of
`docs/design/netlist-driven-layout-spike.md`).

Covers both `form="plain-element"` and `form="subckt-call"` fixtures, mixed
MOS/resistor/capacitor/bipolar device coverage, deterministic ordering, and
the documented edge cases (zero devices of a family, an unresolvable device
name in `form="subckt-call"`).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import lvs
from klayout_tools.lvs import LvsError
from klayout_tools.netlist_digest import build_netlist_digest
from klayout_tools.netlist_normalize import NormalizeError

_INVERTER_PLAIN_ELEMENT = """
.subckt inv A Y VPWR VGND
M1 Y A VGND VGND nfet L=0.15U W=0.65U
M2 Y A VPWR VPWR pfet L=0.15U W=1U
.ends
"""

# Mixed MOS/resistor/capacitor/bipolar in the *simulation* (subckt-call)
# form a real xschem/ngspice flow emits (mirrors `tests/test_lvs.py`'s own
# `_INVERTER_SUBCKT_CALL_SKY130`, extended with the device families #1130
# adds to `netlist_normalize.py`).
_MIXED_DEVICE_SUBCKT_CALL_SKY130 = """
.subckt analog_block A Y GND VPWR VGND
XM1 Y A VGND VGND sky130_fd_pr__nfet_01v8 L=0.15u W=0.65u
XM2 Y A VPWR VPWR sky130_fd_pr__pfet_01v8 L=0.15u W=1.0u
XR1 Y GND sky130_fd_pr__res_generic_po l=48.2u w=1u
XC1 Y GND sky130_fd_pr__cap_mim_m3_1 w=5u l=5u
XQ1 GND A Y sky130_fd_pr__pnp_05v5_W0p68L0p68 mult=1
.ends
"""


def _write(path: Path, text: str) -> str:
    path.write_text(text)
    return str(path)


def test_plain_element_digest_shape(tmp_path):
    path = _write(tmp_path / "inv.spice", _INVERTER_PLAIN_ELEMENT)
    digest = build_netlist_digest(path, top="inv")

    assert digest["circuit"] == "INV"
    assert len(digest["devices"]) == 2
    assert {d["device_class"] for d in digest["devices"]} == {"NFET", "PFET"}

    nfet = next(d for d in digest["devices"] if d["device_class"] == "NFET")
    assert nfet["terminals"] == {"S": "VGND", "G": "A", "D": "Y", "B": "VGND"}
    assert nfet["params"]["L"] == pytest.approx(0.15)
    assert nfet["params"]["W"] == pytest.approx(0.65)

    net_names = {n["name"] for n in digest["nets"]}
    assert net_names == {"A", "Y", "VPWR", "VGND"}
    y_net = next(n for n in digest["nets"] if n["name"] == "Y")
    assert y_net["is_pin"] is True
    assert {t["device"] for t in y_net["terminals"]} == {"1", "2"}


def test_digest_is_deterministic_across_runs(tmp_path):
    path = _write(tmp_path / "inv.spice", _INVERTER_PLAIN_ELEMENT)
    first = build_netlist_digest(path, top="inv")
    second = build_netlist_digest(path, top="inv")
    assert first == second
    # Diffable/testable per the acceptance criteria: round-trips through
    # JSON byte-for-byte, and device/net order is stable (sorted), not just
    # value-equal.
    assert json.dumps(first, sort_keys=False) == json.dumps(second, sort_keys=False)
    assert [d["name"] for d in first["devices"]] == sorted(
        d["name"] for d in first["devices"]
    )
    assert [n["name"] for n in first["nets"]] == sorted(
        n["name"] for n in first["nets"]
    )


def test_subckt_call_mixed_device_family_digest(tmp_path):
    path = _write(tmp_path / "analog.spice", _MIXED_DEVICE_SUBCKT_CALL_SKY130)
    digest = build_netlist_digest(
        path, top="analog_block", form="subckt-call", deck="sky130"
    )

    classes = sorted(d["device_class"] for d in digest["devices"])
    assert classes == [
        "NFET",
        "PFET",
        "PNP",
        "RES_GENERIC_PO",
        "SKY130_FD_PR__MODEL__CAP_MIM",
    ]

    resistor = next(
        d for d in digest["devices"] if d["device_class"] == "RES_GENERIC_PO"
    )
    assert resistor["params"]["L"] == pytest.approx(48.2)
    assert resistor["params"]["W"] == pytest.approx(1.0)

    capacitor = next(
        d
        for d in digest["devices"]
        if d["device_class"] == "SKY130_FD_PR__MODEL__CAP_MIM"
    )
    assert capacitor["terminals"] == {"A": "GND", "B": "Y"}
    assert capacitor["params"]["A"] == pytest.approx(25.0)
    assert capacitor["params"]["P"] == pytest.approx(20.0)

    bipolar = next(d for d in digest["devices"] if d["device_class"] == "PNP")
    assert bipolar["params"]["NE"] == pytest.approx(1.0)
    assert bipolar["terminals"] == {"C": "GND", "B": "A", "E": "Y"}


def test_digest_empty_device_family_is_empty_list_not_error(tmp_path):
    # A circuit with zero devices of a given family (here, zero devices at
    # all) digests to an empty list, never an error (issue #1130's edge
    # case).
    path = _write(tmp_path / "wire.spice", ".subckt passthrough A B\n.ends\n")
    digest = build_netlist_digest(path, top="passthrough")
    assert digest["devices"] == []
    # The circuit's own declared pins still surface as nets (with no
    # terminals, since no device is attached to either) -- only the
    # *device* list is empty here, per the acceptance criterion.
    assert [n["name"] for n in digest["nets"]] == ["A", "B"]
    assert all(n["terminals"] == [] and n["is_pin"] for n in digest["nets"])


def test_digest_unresolvable_device_name_raises(tmp_path):
    path = _write(
        tmp_path / "bad.spice",
        ".subckt inv A Y VPWR VGND\n"
        "XM1 Y A VGND VGND not_a_real_device L=0.15u W=0.65u\n"
        ".ends\n",
    )
    with pytest.raises(LvsError):
        build_netlist_digest(path, top="inv", form="subckt-call", deck="sky130")


def test_digest_propagates_normalize_error_cause(tmp_path):
    path = _write(
        tmp_path / "bad.spice",
        ".subckt inv A Y VPWR VGND\n"
        "XM1 Y A VGND VGND not_a_real_device L=0.15u W=0.65u\n"
        ".ends\n",
    )
    with pytest.raises(LvsError) as excinfo:
        build_netlist_digest(path, top="inv", form="subckt-call", deck="sky130")
    assert isinstance(excinfo.value.__cause__, NormalizeError)


def test_digest_top_selects_named_circuit(tmp_path):
    path = _write(
        tmp_path / "multi.spice",
        ".subckt inv A Y VPWR VGND\n"
        "M1 Y A VGND VGND nfet L=0.15U W=0.65U\n"
        ".ends\n"
        ".subckt buf A Y VPWR VGND\n"
        "M1 Y A VGND VGND nfet L=0.3U W=1U\n"
        ".ends\n",
    )
    digest = build_netlist_digest(path, top="buf")
    assert digest["circuit"] == "BUF"
    assert digest["devices"][0]["params"]["L"] == pytest.approx(0.3)


def test_digest_ambiguous_top_raises(tmp_path):
    path = _write(
        tmp_path / "multi.spice",
        ".subckt inv A Y VPWR VGND\n"
        "M1 Y A VGND VGND nfet L=0.15U W=0.65U\n"
        ".ends\n"
        ".subckt buf A Y VPWR VGND\n"
        "M1 Y A VGND VGND nfet L=0.3U W=1U\n"
        ".ends\n",
    )
    with pytest.raises(LvsError, match="top circuits"):
        build_netlist_digest(path)


# --- model_flavour metadata (#8614) -----------------------------------------

_MIXED_SKY130 = Path(__file__).parent / "data" / "glitch_filter_mixed_sky130.spice"


def _by_key(digest: dict) -> dict:
    return {(d["name"], d["device_class"]): d for d in digest["devices"]}


def test_digest_carries_no_model_flavour_unless_asked():
    # Byte-identical default: existing callers see the same digest as before.
    digest = build_netlist_digest(
        str(_MIXED_SKY130), top="glitch_filter", form="subckt-call", deck="sky130"
    )
    assert all("model_flavour" not in d for d in digest["devices"])


def test_digest_model_flavour_marks_each_device_under_its_base_class():
    digest = build_netlist_digest(
        str(_MIXED_SKY130),
        top="glitch_filter",
        form="subckt-call",
        deck="sky130",
        model_flavours=True,
    )
    plain = build_netlist_digest(
        str(_MIXED_SKY130), top="glitch_filter", form="subckt-call", deck="sky130"
    )
    # Same devices, same base classes, same order -- the flavour is an extra key.
    assert [(d["name"], d["device_class"]) for d in digest["devices"]] == [
        (d["name"], d["device_class"]) for d in plain["devices"]
    ]
    by_key = _by_key(digest)
    # `1` names a PFET, a resistor and a capacitor at once; the key is
    # (name, class), so only the transistor carries a flavour.
    assert by_key[("1", "PFET")]["model_flavour"] == "hvi"
    assert by_key[("2", "NFET")]["model_flavour"] == "hvi"
    assert by_key[("3", "PFET")]["model_flavour"] == "hvi"
    assert by_key[("4", "NFET")]["model_flavour"] == "hvi"
    assert by_key[("1", "RES_XHIGH_PO")]["model_flavour"] is None
    assert by_key[("1", "SKY130_FD_PR__MODEL__CAP_MIM")]["model_flavour"] is None


def test_digest_model_flavour_is_none_for_an_ordinary_model(tmp_path):
    path = tmp_path / "ordinary.spice"
    path.write_text(
        ".subckt one D G S\n"
        "XM1 D G S S sky130_fd_pr__nfet_01v8 L=0.5 W=1 nf=1 mult=1 m=1\n"
        "XM2 D G S S sky130_fd_pr__nfet_01v8_lvt L=0.5 W=1 nf=1 mult=1 m=1\n"
        ".ends\n"
    )
    digest = build_netlist_digest(
        str(path), top="one", form="subckt-call", deck="sky130", model_flavours=True
    )
    by_key = _by_key(digest)
    assert by_key[("1", "NFET")]["model_flavour"] is None
    assert by_key[("2", "NFET")]["model_flavour"] == "lvt"


def test_digest_model_flavour_is_absent_for_a_plain_element_netlist(tmp_path):
    # `mos_flavour_classes` only exists for the subckt-call form: a plain
    # element carries no model name to read a flavour from, so nothing is
    # claimed about it either way.
    path = tmp_path / "plain.spice"
    path.write_text(".subckt one D G S\nM1 D G S S nfet L=0.5U W=1U\n.ends\n")
    digest = build_netlist_digest(str(path), top="one", model_flavours=True)
    assert all("model_flavour" not in d for d in digest["devices"])


def test_digest_preserves_mapped_flavour_on_its_own_device(tmp_path):
    # `device_map` can name a class that is spelled like a flavoured one
    # (`NFET__HVI`) before any flavour is applied. An ordinary `NFET` that
    # shares its name with such a device must not inherit that class's suffix,
    # and a real 5 V device keeps its own flavour.
    path = tmp_path / "overlap.spice"
    path.write_text(
        ".subckt pair D G S D2 G2 S2 D3 G3 S3\n"
        "XM1 D G S S sky130_fd_pr__nfet_01v8 L=0.5 W=1\n"
        "XM2 D3 G3 S3 S3 sky130_fd_pr__nfet_g5v0d10v5 L=0.5 W=1\n"
        "X1 D2 G2 S2 S2 my_hv_wrapper L=0.5 W=1\n"
        ".ends\n"
    )
    digest = build_netlist_digest(
        str(path),
        top="pair",
        form="subckt-call",
        deck="sky130",
        device_map={"my_hv_wrapper": "nfet__hvi"},
        model_flavours=True,
    )
    flavours = {key: d["model_flavour"] for key, d in _by_key(digest).items()}
    assert flavours == {
        ("1", "NFET"): None,
        ("1", "NFET__HVI"): "hvi",
        ("2", "NFET"): "hvi",
    }


def test_digest_ignores_a_mos_qualifier_on_a_mapped_resistor(tmp_path):
    path = _write(
        tmp_path / "res.spice",
        ".subckt r A B\nXR1 A B my_res L=1u W=1u\n.ends\n",
    )
    digest = build_netlist_digest(
        path,
        form="subckt-call",
        device_map={"my_res": {"kind": "resistor", "class": "nfet__hvi"}},
        model_flavours=True,
    )
    assert _by_key(digest)[("1", "NFET__HVI")]["model_flavour"] is None


@pytest.mark.parametrize(
    ("second_call", "diagnostic"),
    [
        pytest.param("", "has 0 devices, the plain read 1", id="device-count"),
        pytest.param(
            "XM2 D G S S sky130_fd_pr__nfet_g5v0d10v5 L=0.5 W=1",
            "reads back as '2' (NFET__HVI)",
            id="device-name",
        ),
        pytest.param(
            "XM1 D G S S sky130_fd_pr__pfet_g5v0d10v5 L=0.5 W=1",
            "reads back as '1' (PFET__HVI)",
            id="device-class",
        ),
    ],
)
def test_digest_rejects_inconsistent_model_flavour_reads(
    tmp_path, monkeypatch, second_call, diagnostic
):
    circuit = ".subckt one D G S\n{}\n.ends\n"
    plain = _write(
        tmp_path / "plain.spice",
        circuit.format("XM1 D G S S sky130_fd_pr__nfet_g5v0d10v5 L=0.5 W=1"),
    )
    changed = _write(tmp_path / "changed.spice", circuit.format(second_call))
    read = lvs.read_reference_netlist

    # Simulate the input changing between reads while using the real SPICE parser.
    def read_revision(path, **kwargs):
        return read(changed if kwargs.get("mos_flavour_classes") else path, **kwargs)

    monkeypatch.setattr(lvs, "read_reference_netlist", read_revision)
    with pytest.raises(LvsError, match="cannot pair them") as exc:
        build_netlist_digest(
            plain, top="one", form="subckt-call", deck="sky130", model_flavours=True
        )
    assert diagnostic in str(exc.value)


# --- Port spelling (#8617) ---------------------------------------------------
# KLayout's SPICE reader upper-cases every net name, so the digest's own
# ``name`` is the canonical (upper-case) key. A pin net also carries the
# spelling its ``.subckt`` header wrote, so a consumer can emit a block's
# interface exactly as the netlist declares it.

_MIXED_CASE_HEADER = """
* a leading comment, then a different subckt ahead of the selected one
.subckt Other_Block a b
.ends
.subckt Mixed_Case Flag_In vdd33 GND
+ Flag_F
M1 Flag_F Flag_In GND GND nfet L=0.5U W=1U
M2 Flag_F Flag_In vdd33 vdd33 pfet L=0.5U W=2U
M3 rc Flag_In GND GND nfet L=0.5U W=1U
.ends
"""


def test_pin_nets_carry_the_header_port_spelling(tmp_path):
    # A mixed-case header with a port continued onto a second line: the
    # selected circuit's own tokens, not the first header in the file's.
    path = _write(tmp_path / "mixed.spice", _MIXED_CASE_HEADER)
    digest = build_netlist_digest(path, top="mixed_case")

    spelled = {n["name"]: n.get("port_name") for n in digest["nets"] if n["is_pin"]}
    assert spelled == {
        "FLAG_IN": "Flag_In",
        "VDD33": "vdd33",
        "GND": "GND",
        "FLAG_F": "Flag_F",
    }
    # An internal net is not an interface: no spelling to carry.
    internal = next(n for n in digest["nets"] if n["name"] == "RC")
    assert internal["is_pin"] is False
    assert "port_name" not in internal


def test_port_spelling_follows_the_selected_circuit_when_top_is_omitted(tmp_path):
    # Without `top`, ingest picks the sole top circuit; the spelling comes from
    # that circuit's header, never from another one's.
    path = _write(
        tmp_path / "wrapped.spice",
        ".subckt Leaf In Out\n"
        "M1 Out In 0 0 nfet L=0.5U W=1U\n"
        ".ends\n"
        ".subckt Wrapper Sig_A Sig_B\n"
        "X1 Sig_A Sig_B Leaf\n"
        ".ends\n",
    )
    digest = build_netlist_digest(path)
    assert digest["circuit"] == "WRAPPER"
    assert {n["name"]: n.get("port_name") for n in digest["nets"] if n["is_pin"]} == {
        "SIG_A": "Sig_A",
        "SIG_B": "Sig_B",
    }


@pytest.mark.parametrize("enclosed", [False, True], ids=["bare", "in-section"])
def test_port_spelling_follows_nested_include_in_selected_library_section(
    tmp_path, enclosed
):
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "process;corners.lib").write_text(
        ".lib ff\n.subckt Inner Out_B\n.ends\n.endl\n"
        ".lib tt\n.inc 'inner.spice'\n.endl\n"
    )
    header = ".subckt Inner In_A Out_B\nM1 Out_B In_A 0 0 nfet L=0.5U W=1U\n.ends\n"
    _write(lib / "inner.spice", f".lib tt\n{header}.endl\n" if enclosed else header)
    outer = _write(
        tmp_path / "outer.spice", '.lib "lib/process;corners.lib" tt; active section\n'
    )
    digest = build_netlist_digest(outer, top="inner")
    pins = [n for n in digest["nets"] if n["is_pin"]]
    assert digest["has_declared_interface"]
    assert {n["name"]: n["port_name"] for n in pins} == {
        "IN_A": "In_A",
        "OUT_B": "Out_B",
    }


@pytest.mark.parametrize("suffix", ["(rail)", "ſ"])
def test_quoted_and_unquoted_circuit_names_identify_different_headers(tmp_path, suffix):
    # The suffix in the bare header starts its first port. This includes ſ,
    # which Python's Unicode-aware [a-z] matches when ignoring case.
    # Both declarations are valid together and their remaining ports overlap.
    path = _write(
        tmp_path / "names.spice",
        f'.subckt gate{suffix} d1\n.ends\n.subckt "gate{suffix}" d1 Out\n.ends\n',
    )
    for top, ports in [("gate", {suffix, "d1"}), (f"gate{suffix}", {"d1", "Out"})]:
        digest = build_netlist_digest(path, top=top)
        assert {n["port_name"] for n in digest["nets"]} == ports


def test_port_spelling_ignores_a_trailing_parameter_tail(tmp_path):
    # KLayout names a header that carries parameters `NAME(PARAMS)`; the
    # spelling still comes from that header, and the parameters are no port.
    path = _write(
        tmp_path / "param.spice",
        ".subckt Param_Block In_A out_b w=1u\n"
        "M1 out_b In_A 0 0 nfet L=0.5U W=1U\n"
        ".ends\n",
    )
    digest = build_netlist_digest(path)
    assert {n["name"]: n.get("port_name") for n in digest["nets"] if n["is_pin"]} == {
        "IN_A": "In_A",
        "OUT_B": "out_b",
    }


def test_port_spelling_with_assignment_between_quoted_ports(tmp_path):
    path = _write(
        tmp_path / "params.spice",
        '.global Extra\n.subckt Block "In.A" w=1u "Out B"\n'
        'R1 "In.A" Extra 1k\nR2 Extra "Out B" 1k\n.ends\n',
    )
    digest = build_netlist_digest(path)
    assert digest["has_declared_interface"]
    assert {n["name"]: n.get("port_name") for n in digest["nets"]} == {
        "IN_A": "In.A",
        "OUT B": "Out B",
        "EXTRA": None,
    }


def test_port_spelling_ends_at_a_comment_before_a_continuation(tmp_path):
    # The comment consumes the rest of the folded card, including Flag_F.
    path = _write(
        tmp_path / "skewed.spice",
        ".subckt Skewed In_A out_b GND ; comment\n"
        "+ Flag_F\n"
        "M1 out_b In_A GND GND nfet L=0.5U W=1U\n"
        ".ends\n",
    )
    digest = build_netlist_digest(path, top="skewed")
    pins = [n for n in digest["nets"] if n["is_pin"]]
    assert {n["name"]: n["port_name"] for n in pins} == {
        "IN_A": "In_A",
        "OUT_B": "out_b",
        "GND": "GND",
    }


def test_port_spellings_skip_disconnected_pins_and_handle_unreadable_header(tmp_path):
    import klayout.db as kdb

    from klayout_tools.netlist_digest import _port_spellings
    from klayout_tools.netlist_normalize_scan import read_subckt_headers

    netlist = kdb.Netlist()
    circuit = kdb.Circuit()
    circuit.name = "BLOCK"
    netlist.add(circuit)
    signal = circuit.create_pin("SIGNAL")
    circuit.create_pin("SPARE")
    circuit.connect_pin(signal, circuit.create_net("SIGNAL"))
    assert _port_spellings(circuit, [("Block", "Signal Spare")]) == {"SIGNAL": "Signal"}
    assert _port_spellings(circuit, [("Block", "Signal Missing")]) is None
    missing = read_subckt_headers(str(tmp_path / "missing.spice"))
    assert _port_spellings(circuit, missing) is None
