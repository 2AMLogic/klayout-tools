"""Reference-side diagnosis and native IHP bindings for ideal passive cards.

The stub-runset cases run under both IHP runset file names (issue #9779):
``sg13g2.lvs`` and ``sg13cmos5l.lvs`` read through one model-keyed delegate.
"""

import hashlib
import json
from pathlib import Path

import klayout.db as kdb
import pytest

import test_lvs_runset_reference as ref
from klayout_tools.cli import main
from klayout_tools.lvs import LvsError, rerun_lvs_report, run_lvs
from klayout_tools.lvs_runset_reference import convert_reference, tolerant_spice_reader
from klayout_tools.lvs_runset_sg13g2_cards import sg13g2_model_name
from test_lvs_runset_net_ties_report import (
    _assert_conforms_to_shipped_schema as _assert_net_tie_schema,
)
from test_lvs_runset_source_cards import _assert_conforms_to_shipped_schema

tmp_path = ref.tmp_path
fake_klayout = ref.fake_klayout

R = "R1 a b 1k m=2"
C = "C1 a b 100p"
L = "L1 a b 10n"
RESISTOR = {"model": "rppd", "w": "0.5u", "l": "1.675u", "substrate": "0"}
CAPACITOR = {"model": "cap_cmim", "w": "1u", "l": "2u"}
FORMS = pytest.mark.parametrize("form", ["plain-element", "subckt-call"])
RUNSETS = pytest.mark.parametrize("runset", ["sg13g2.lvs", "sg13cmos5l.lvs"])


def _request(tmp_path, spice, runset="sg13g2.lvs", **reference):
    """``ref._sg13g2_request`` for either IHP runset's stub file name."""
    request = ref._mim_request(tmp_path, form="subckt-call", **reference)
    (tmp_path / "ref.sp").write_text(spice)
    request["deck_file"] = str(tmp_path / runset)
    (tmp_path / runset).write_text("# IHP native runset\n")
    return request


@RUNSETS
@FORMS
@pytest.mark.parametrize(
    "cards",
    [
        [R],
        [C],
        [R, C],
        [C, R],
        [L],
        ["R1 a b 4K7"],
        ["C1 a b 4n7"],
        ["L1 a b 2n2"],
        ["R1 a b 4K7", "C1 a b 4n7"],
        ["C1 a b 4n7", "R1 a b 4K7"],
        ["R1 a b '1k * 2'", 'C1 a b "100p * 2"', "L1 a b '10n-2n'"],
        ["R1 a b (1k * 2)", "C1 a b (100p * 2)", "L1 a b (10n * 2)"],
        ["R1 a b 1k*2", "C1 a b 100p*2", "L1 a b 10n*2"],
        ["R1 a b 2*1k", "C1 a b 1p/2", "L1 a b 1n+2n"],
        ["R1 a b 1k-2", "C1 a b 2**3", "L1 a b 'rval*2'"],
        ["R1 a b 1k * 2", "C1 a b 100p *2", "L1 a b 10n* 2"],
        ["R1 a b 1k / 2", "C1 a b 100p / 2", "L1 a b 10n / 2"],
        ["R1 a b 1k / {gain}", "C1 a b 100p / gain * 2"],
        ["R1 a b 1k - 2", "C1 a b 100p -2", "L1 a b 10n + 2"],
        ["R1 a b 1k*2", "C1 a b 100p*2"],
        ["C1 a b 100p*2", "R1 a b 1k*2"],
        ["C1 a b 100p * 2", "R1 a b 1k * 2"],
    ],
)
def test_cli_names_each_unbound_card_before_launch(
    tmp_path, fake_klayout, capsys, cards, form, runset
):
    spice = ".subckt dut a b\n* ideal passives\n" + "\n".join(cards) + "\n.ends\n"
    request = _request(tmp_path, spice, runset)
    request["reference"]["form"] = form
    assert main(["lvs", "--format", "json", json.dumps(request)]) == 1
    streams = capsys.readouterr()
    assert streams.out == ""
    message = json.loads(streams.err)["error"]["message"]
    assert message.startswith(f"{runset} reference ")
    for line, card in enumerate(cards, 3):
        assert f"line {line}, circuit dut, {card[:2]} ({card[0]})" in message
    assert "PDK model" in message
    assert "cmd" not in fake_klayout


@RUNSETS
@FORMS
@pytest.mark.parametrize(
    ("resistance", "capacitance"),
    [
        ("1k", "100p"),
        ("4K7", "4n7"),
        ("'1k * 2'", '"100p * 2"'),
        ("(1k * 2)", "(100p * 2)"),
        ("1k*2", "100p*2"),
        ("1k-2", "2**3"),
        ("1k * 2", "100p * 2"),
        ("1k / 2", "100p / 2"),
    ],
)
def test_bound_cards_reach_runset_and_replay(
    tmp_path, fake_klayout, form, resistance, capacitance, runset
):
    source = (
        f".subckt TOP\nR1 a b {resistance} ; ohms\n+ M = 2\n"
        f"C1 a b {capacitance}\n.ends\n"
    )
    policy = {"top": {"r1": RESISTOR, "C1": CAPACITOR}}
    fake_klayout["netlist_options"]["reference_reader"] = tolerant_spice_reader()
    request = _request(tmp_path, source, runset, ideal_passives=policy)
    request["reference"]["form"] = form
    if form == "subckt-call":
        request["reference"]["deck"] = runset.removesuffix(".lvs")
    report, seen = ref._capture_reference(request)
    assert seen["path"] != request["reference"]["netlist"]
    assert "R1 a b 0 rppd w=0.5u l=1.675u m=2" in seen["text"].splitlines()
    assert "C1 a b cap_cmim w=1u l=2u m=1" in seen["text"].splitlines()
    assert report["reference_conversion"]["ideal_passives"] == policy
    _assert_conforms_to_shipped_schema(report)
    assert Path(report["reference"]).read_text() == source
    assert (
        report["environment"]["reference_sha256"]
        == hashlib.sha256(source.encode()).hexdigest()
    )
    committed = tmp_path / "report.json"
    committed.write_text(json.dumps(report))
    result = rerun_lvs_report(str(committed))
    assert result["status"] == "match", result


@FORMS
def test_net_ties_rewrite_bound_resistor_nodes_and_replay(tmp_path, fake_klayout, form):
    source = ".subckt TOP RAIL VSS\nR1 local b 1k\n.ends\n"
    policy = {"top": {"R1": {**RESISTOR, "substrate": "bulk"}}}
    hints = {"short_nets": {"nets": [["RAIL", "local"], ["VSS", "bulk"]]}}
    fake_klayout["netlist_options"]["reference_reader"] = tolerant_spice_reader()
    request = ref._sg13g2_request(tmp_path, source, ideal_passives=policy)
    request["reference"]["form"] = form
    if form == "subckt-call":
        request["reference"]["deck"] = "sg13g2"
    request["hints"] = hints

    report, seen = ref._capture_reference(request)

    assert "R1 RAIL b VSS rppd w=0.5u l=1.675u m=1" in seen["text"].splitlines()
    assert Path(report["reference"]).read_text() == source
    assert report["hints"] == hints
    conversion = report["reference_conversion"]
    assert conversion["ideal_passives"] == policy
    assert conversion["net_ties"] == [
        {"scope": "TOP", "from": "local", "to": "RAIL"},
        {"scope": "TOP", "from": "bulk", "to": "VSS"},
    ]
    _assert_net_tie_schema(report)

    committed = tmp_path / "report.json"
    committed.write_text(json.dumps(report))
    replay = rerun_lvs_report(str(committed))
    assert replay["status"] == "match", replay["drift"]
    assert replay["fresh"]["reference_conversion"] == conversion
    assert replay["fresh"]["hints"] == hints


@RUNSETS
@pytest.mark.parametrize(
    ("card", "binding", "why"),
    [
        (R, {**CAPACITOR, "substrate": "0"}, "model"),
        (C, RESISTOR, "model"),
        (R, {**RESISTOR, "model": "res_metal1"}, "model"),
        (C, {**CAPACITOR, "model": "rfcmim"}, "model"),
        (L, CAPACITOR, "inductor"),
        (R, {"model": "rppd", "w": "1u", "l": "1u"}, "substrate"),
        (C, {"model": "cap_cmim", "w": "1u"}, "l"),
        (R, {**RESISTOR, "w": "-1u"}, "w"),
        (R, {**RESISTOR, "w": "4K7"}, "w"),
        (R, {**RESISTOR, "substrate": "sub\n.ends"}, "substrate"),
        (C, {**CAPACITOR, "m": "8"}, "m"),
    ],
)
def test_bad_binding_names_the_card(tmp_path, fake_klayout, card, binding, why, runset):
    name = card.split()[0]
    request = _request(
        tmp_path,
        f".subckt TOP\n{card}\n.ends\n",
        runset,
        ideal_passives={"top": {name: binding}},
    )
    with pytest.raises(LvsError) as exc:
        run_lvs(json.dumps(request))
    assert f"line 2, circuit TOP, {name} ({name[0]})" in str(exc.value)
    assert why in str(exc.value)
    assert "cmd" not in fake_klayout


def test_instance_binding_is_scoped_before_top_rename(tmp_path):
    spice = ".subckt child a b\n" + R + "\n.ends\n.subckt TOP a b\n" + R + "\n.ends\n"
    request = ref._sg13g2_request(
        tmp_path, spice, top="TOP", ideal_passives={"top": {"R1": RESISTOR}}
    )
    request["layout"]["top"] = "LAYOUT"
    with pytest.raises(LvsError, match="line 2, circuit child, R1") as exc:
        convert_reference(
            str(tmp_path / "ref.sp"), request, str(tmp_path), request["deck_file"]
        )
    assert "line 5" not in str(exc.value)


@FORMS
def test_native_cdl_passives_with_model_separator(tmp_path, form):
    cards = [
        "R1 a b 0 / rppd w=1u l=2u",
        "R2 a b 0 / rhigh w=1u l=2u",
        "R3 a b 0 / rsil w=1u l=2u",
        "R4 a b / $[rppd] $SUB=007 R=1k",
        "C1 a b / cap_cmim w=1u l=2u",
        "C2 a b 74.620f / $[cap_cmim] w=6.99u l=6.99u m=1",
        "C3 a b 74.620f / cap_cmim w=6.99u l=6.99u m=1",
        "L1 a b 0 / inductor w=5u",
    ]
    request = ref._sg13g2_request(
        tmp_path, ".subckt TOP a b\n" + "\n".join(cards) + "\n.ends\n"
    )
    request["reference"]["form"] = form
    path = convert_reference(
        request["reference"]["netlist"], request, str(tmp_path), request["deck_file"]
    )
    staged_cards = Path(path).read_text().splitlines()
    assert all(card in staged_cards for card in cards)
    netlist = kdb.Netlist()
    netlist.read(path, tolerant_spice_reader())
    devices = {}
    capacitances = {}
    for device in netlist.circuit_by_name("TOP").each_device():
        device_class = device.device_class()
        model = sg13g2_model_name(device_class.name)
        nodes = [
            device.net_for_terminal(terminal.id()).name
            for terminal in device_class.terminal_definitions()
        ]
        devices[model, device.name] = nodes
        if model == "CAP_CMIM":
            capacitances[device.name] = device.parameter("C")
    assert devices == {
        ("RPPD", "1"): ["A", "B", "0"],
        ("RHIGH", "2"): ["A", "B", "0"],
        ("RSIL", "3"): ["A", "B", "0"],
        ("RPPD", "4"): ["A", "B", "007"],
        ("CAP_CMIM", "1"): ["A", "B"],
        ("CAP_CMIM", "2"): ["A", "B"],
        ("CAP_CMIM", "3"): ["A", "B"],
        ("INDUCTOR", "1"): ["A", "B", "0"],
    }
    assert capacitances == pytest.approx(
        {"1": 0.0, "2": 74.620e-15, "3": 74.620e-15}, rel=1e-12, abs=0
    )


@FORMS
def test_cdl_model_separator_with_optional_positional_value(tmp_path, form):
    cards = [
        "Rm1 a b / $[res_metal1] 22m l=1u w=5u",
        "Rm2 a b 22m / res_metal2 l=1u w=5u",
        "Rm3 a b / res_topmetal2 l=1u w=5u",
        "Rm4 a b 3.6m / $[res_topmetal1] l=1u w=5u",
        "Rm5 a b 22m / myres-2 l=1u w=5u",
        "Rm6 a b 22m / res_metal1 / l=1u w=5u",
        "Rp1 a b 0 / rppd 260 l=0.5u w=0.5u",
        "C1 a b / $[cap_cmim] 74.620f w=6.99u l=6.99u",
        "C2 a b 0 / rfcmim w=7u l=7u wfeed=3u",
    ]
    request = ref._sg13g2_request(
        tmp_path, ".subckt TOP a b\n" + "\n".join(cards) + "\n.ends\n"
    )
    request["reference"]["form"] = form
    path = convert_reference(
        request["reference"]["netlist"], request, str(tmp_path), request["deck_file"]
    )
    assert Path(path).read_text().splitlines()[1:-1] == cards


@RUNSETS
def test_modeled_controls_and_other_runset_pass_through(tmp_path, runset):
    source = (
        ".subckt dut a b\nR1 a b 0 rppd w=1u l=1u\nC1 a b cap_cmim w=1u l=1u\n"
        "L1 a b sub inductor w=5u\nR2 a b (1k * 2) model=rhigh\n"
        "R3 a b '1k * 2' rhigh\nC2 a b 'cap_cmim' w=1u l=1u\n"
        "R4 a b 0 res-hi w=1u l=1u\nC3 a b cap-hi w=1u l=1u\n"
        "C4 a b 'cap-hi' w=1u l=1u\n.ends\n"
    )
    request = _request(tmp_path, source, runset)
    request["reference"]["form"] = "plain-element"
    path = str(tmp_path / "ref.sp")
    assert convert_reference(path, request, str(tmp_path), request["deck_file"]) == path
    Path(path).write_text(".subckt dut a b\n" + R + "\n.ends\n")
    assert convert_reference(path, request, str(tmp_path), "other.lvs") == path
    request["reference"]["ideal_passives"] = {"dut": {"R1": RESISTOR}}
    with pytest.raises(LvsError, match="sg13g2.lvs or sg13cmos5l.lvs"):
        convert_reference(path, request, str(tmp_path), "other.lvs")


def test_binding_targets_are_checked_in_original_scopes(tmp_path):
    source = (
        ".lib unused\n.subckt ignored\nR1 a b 200\n.ends\n.endl\n"
        ".subckt Child p n\nr1 p n R=2k\n.ends\n"
        "R1 a b '1k'\n"
    )
    policy = {
        ".TOP": {"R1": RESISTOR},
        "CHILD": {"R1": {**RESISTOR, "model": "rhigh", "b": "2", "ps": "0.2u"}},
    }
    request = ref._sg13g2_request(tmp_path, source, top=".TOP", ideal_passives=policy)
    request["layout"]["top"] = "LAYOUT"
    out = convert_reference(
        str(tmp_path / "ref.sp"), request, str(tmp_path), request["deck_file"]
    )
    text = Path(out).read_text()
    assert "r1 p n 0 rhigh w=0.5u l=1.675u m=1 b=2 ps=0.2u" in text
    assert "R1 a b 0 rppd w=0.5u l=1.675u m=1" in text
    assert "R1 a b 200" in text


@pytest.mark.parametrize(
    ("policy", "message"),
    [
        ([], "must map circuit names"),
        ({"TOP": {"R2": RESISTOR}}, "TOP.R2"),
        ({"TOP": {"C2": CAPACITOR}}, "line 2, circuit TOP, C2"),
        ({"TOP": {"R1": RESISTOR, "r1": RESISTOR}}, "duplicate"),
    ],
)
def test_invalid_binding_selectors(tmp_path, policy, message):
    request = ref._sg13g2_request(
        tmp_path,
        ".subckt TOP\nC2 a b cap_cmim w=1u l=1u\n.ends\n",
        ideal_passives=policy,
    )
    with pytest.raises(LvsError, match=message):
        convert_reference(
            str(tmp_path / "ref.sp"), request, str(tmp_path), request["deck_file"]
        )


@pytest.mark.parametrize("engine", ["klayout", "netgen"])
def test_other_engines_reject_ideal_passive_bindings(tmp_path, engine):
    request = ref._sg13g2_request(
        tmp_path,
        ".subckt TOP\n" + R + "\n.ends\n",
        ideal_passives={"TOP": {"R1": RESISTOR}},
    )
    request["engine"] = engine
    with pytest.raises(LvsError, match="unknown field.*ideal_passives"):
        run_lvs(json.dumps(request))
