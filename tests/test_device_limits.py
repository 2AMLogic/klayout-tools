"""``klt device-limits``: per-device geometry limits before layout (issue #12236).

Every case is a hand-written netlist: the limit data is curated, so no PDK
install, simulator or xschem is needed.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools.cli import main
from klayout_tools.device_limits import DeviceLimitsError, run_device_limits

PDK = "ihp-sg13g2"


def _write(tmp_path, text, name="deck.spice"):
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return str(path)


def _report(tmp_path, *cards, pdk=PDK):
    return run_device_limits(_write(tmp_path, "\n".join(("* t", *cards, ""))), pdk)


def _rules(report):
    return [(f["instance"], f["rule"]) for f in report["findings"]]


def _reasons(report):
    return [(e["instance"], e["reason"]) for e in report["not_evaluated"]]


def test_area_above_the_maximum_is_reported_with_its_context(tmp_path):
    report = _report(
        tmp_path,
        ".subckt filter a b",
        "XC1 a b cap_cmim w=80u l=80u",
        ".ends",
    )

    assert report["status"] == "violations"
    assert report["findings"] == [
        {
            "instance": "XC1",
            "subckt": "filter",
            "file": None,
            "device": "cap_cmim",
            "rule": "MIM.g",
            "quantity": "area",
            "bound": "max",
            "measured": 6400.0,
            "limit": 5625.0,
            "unit": "um^2",
            "w_um": 80.0,
            "l_um": 80.0,
            "defaulted_params": [],
        }
    ]


def test_area_below_the_minimum_is_reported(tmp_path):
    report = _report(tmp_path, "XC1 a b cap_cmim w=1u l=1.29u")

    assert _rules(report) == [("XC1", "MIM.f")]
    finding = report["findings"][0]
    assert (finding["measured"], finding["limit"]) == (1.29, 1.3)
    assert finding["subckt"] is None


@pytest.mark.parametrize(
    "size",
    [
        "w=75u l=75u",
        "w=75e-6 l=75e-6",
        "w={75u} l='75u'",
        "w=1.3u l=1u",
        "w=1.3e-6 l=1e-6",
        "w=56.25u l=100u",
    ],
)
def test_a_value_exactly_at_a_limit_is_not_reported(tmp_path, size):
    report = _report(tmp_path, f"XC1 a b cap_cmim {size}")

    assert report["status"] == "clean"
    assert report["evaluated_count"] == 1
    assert report["findings"] == []


@pytest.mark.parametrize(
    "size",
    [
        "w=80u l=80u",
        "w=80e-6 l=80e-6",
        "W=80U L=80U",
        "w = 80um l = 0.08m",
        "w={80u}\n+ l=80000n",
        "w=80u l=80u $ trailing comment",
    ],
)
def test_unit_spellings_give_the_same_finding(tmp_path, size):
    report = _report(tmp_path, f"XC1 a b cap_cmim {size}")

    (finding,) = report["findings"]
    assert (finding["rule"], finding["measured"]) == ("MIM.g", 6400.0)


@pytest.mark.parametrize(
    "option", [".option scale=1u", ".options scale = 1e-6 temp=27"]
)
def test_option_scale_is_applied(tmp_path, option):
    report = _report(tmp_path, "XC1 a b cap_cmim w=80 l=80", option)

    assert report["scale"] == 1e-6
    (finding,) = report["findings"]
    assert (finding["measured"], finding["w_um"]) == (6400.0, 80.0)


@pytest.mark.parametrize(
    "options",
    [(".option scale={s}",), (".option scale=1u", ".option scale=2u")],
)
def test_a_scale_that_cannot_be_applied_leaves_instances_unevaluated(tmp_path, options):
    report = _report(tmp_path, *options, "XC1 a b cap_cmim w=80 l=80")

    assert report["status"] == "incomplete"
    assert report["scale"] is None
    assert _reasons(report) == [("XC1", "invalid_scale")]
    assert report["evaluated_count"] == 0


@pytest.mark.parametrize(
    "size, reason",
    [
        ("w={cw} l=10u", "unresolved_expression"),
        ("w='2*40u' l=80u", "unresolved_expression"),
        ("w=80u * 2 l=80u", "unresolved_expression"),
        ("w=10u l=lval", "unresolved_expression"),
        ("w=1e999 l=10u", "unresolved_expression"),
        ("w=1e200 l=1e200", "out_of_range"),
        ("w=-80u l=-80u", "non_positive_size"),
        ("w=0 l=10u", "non_positive_size"),
    ],
)
def test_an_unreadable_size_is_never_a_pass(tmp_path, size, reason):
    report = _report(tmp_path, f"XC1 a b cap_cmim {size}")

    assert report["status"] == "incomplete"
    assert report["findings"] == []
    assert _reasons(report) == [("XC1", reason)]
    assert report["evaluated_count"] == 0


def test_an_omitted_size_takes_the_pdk_default(tmp_path):
    report = _report(tmp_path, "XC1 a b cap_cmim", "XC2 a b cap_cmim w=1000u")

    assert report["evaluated_count"] == 2
    (finding,) = report["findings"]
    assert (finding["instance"], finding["measured"]) == ("XC2", 7000.0)
    assert finding["defaulted_params"] == ["l"]


def test_a_definition_in_the_netlist_supplies_the_default(tmp_path):
    report = _report(
        tmp_path,
        ".subckt cap_cmim p m w=100u",
        ".param l=100u",
        ".ends",
        "XC1 a b cap_cmim",
    )

    assert [(f["measured"], f["defaulted_params"]) for f in report["findings"]] == [
        (10000.0, ["w", "l"])
    ]


def test_a_missing_size_with_no_resolvable_default_is_not_evaluated(tmp_path):
    report = _report(
        tmp_path,
        ".subckt cap_cmim p m",
        ".ends",
        "XC1 a b cap_cmim w=10u",
        # A native card is not a subcircuit call, so no default applies.
        "C1 a b cap_cmim",
    )

    assert report["status"] == "incomplete"
    assert _reasons(report) == [("XC1", "missing_size"), ("C1", "missing_size")]


def test_native_capacitor_cards_are_checked_and_others_ignored(tmp_path):
    report = _report(
        tmp_path,
        "C1 a b cap_cmim w=80u l=80u m=1",
        "C2 a b 1p",
        "C3 a b mymodel w=80u l=80u",
    )

    assert _rules(report) == [("C1", "MIM.g")]
    assert report["instance_count"] == 1
    assert report["unchecked_devices"] == []


def test_the_multiplier_does_not_multiply_the_per_device_area(tmp_path):
    report = _report(tmp_path, "XC1 a b cap_cmim w=50u l=50u m=4 mf=4")

    assert report["status"] == "clean"


def test_rfcmim_is_covered_under_both_of_its_names(tmp_path):
    report = _report(
        tmp_path,
        "XC1 a b bn cap_rfcmim w=80u l=80u wfeed=3u",
        "C2 a b bn rfcmim w=80u l=80u wfeed=3u",
    )

    assert _rules(report) == [("XC1", "MIM.g"), ("C2", "MIM.g")]


def test_cards_in_control_blocks_and_comments_are_not_instances(tmp_path):
    report = _report(
        tmp_path,
        "* XC1 a b cap_cmim w=80u l=80u",
        ".control",
        "XC2 a b cap_cmim w=80u l=80u",
        ".endc",
    )

    assert report["instance_count"] == 0
    assert report["status"] == "clean"


def test_the_report_names_the_devices_rules_and_sources(tmp_path):
    report = _report(tmp_path, "XM1 d g s b sg13_lv_nmos w=1u l=0.13u")

    assert report["status"] == "clean"
    assert report["checked_devices"] == ["cap_cmim", "cap_rfcmim", "rfcmim"]
    assert report["unchecked_devices"] == ["sg13_lv_nmos"]
    assert [(r["rule"], r["bound"], r["limit"]) for r in report["limits"]] == [
        ("MIM.f", "min", 1.3),
        ("MIM.g", "max", 5625.0),
    ]
    for rule in report["limits"]:
        assert rule["devices"] == ["cap_cmim", "cap_rfcmim", "rfcmim"]
        assert rule["unit"] == "um^2"
        assert rule["source"]["source_repo"] == "IHP-GmbH/IHP-Open-PDK"
        assert rule["source"]["source_path"].endswith("sg13g2_maximal.drc")
        assert rule["source"]["rule_id"] == rule["rule"]
        assert len(rule["source"]["commit"]) == 40


@pytest.mark.parametrize("pdk", ["sky130A", "gf180mcuC", "ihp-sg13cmos5l"])
def test_a_pdk_without_limit_data_is_not_clean(tmp_path, pdk):
    report = _report(tmp_path, "XC1 a b cap_cmim w=80u l=80u", pdk=pdk)

    assert report["status"] == "not_checked"
    assert report["checked_devices"] == []
    assert report["limits"] == []
    assert report["findings"] == []
    assert report["unchecked_devices"] == ["cap_cmim"]


def test_the_family_name_selects_the_same_limits(tmp_path):
    report = _report(tmp_path, "XC1 a b cap_cmim w=80u l=80u", pdk="sg13g2")

    assert report["status"] == "violations"


def test_the_include_closure_is_checked(tmp_path, monkeypatch):
    monkeypatch.setenv("DUT_DIR", str(tmp_path / "rtl"))
    _write(
        tmp_path,
        ".subckt dut a b\nXC1 a b cap_cmim w=80u l=80u\n.ends\n.include leaf.inc\n",
        "rtl/dut.spice",
    )
    _write(tmp_path, "XC2 a b cap_cmim w=1u l=1u\n", "rtl/leaf.inc")
    deck = _write(
        tmp_path,
        '* tb\n.include "$DUT_DIR/dut.spice"\n.inc rtl/dut.spice\n'
        ".lib cornerCAP.lib cap_typ\nX1 a b dut\n",
    )

    report = run_device_limits(deck, PDK)

    assert [(f["instance"], f["subckt"], f["file"]) for f in report["findings"]] == [
        ("XC1", "dut", "rtl/dut.spice"),
        ("XC2", None, "rtl/leaf.inc"),
    ]
    assert report["unchecked_devices"] == []  # `dut` is defined in the closure
    assert report["unread_includes"] == []
    assert report["unfollowed_libs"] == [
        {"target": "cornerCAP.lib", "section": "cap_typ", "file": None}
    ]


def test_an_include_that_cannot_be_read_is_not_clean(tmp_path, monkeypatch):
    monkeypatch.delenv("NO_SUCH_ROOT", raising=False)
    report = _report(
        tmp_path,
        ".include gone.spice",
        ".include $NO_SUCH_ROOT/x.spice",
        ".lib tt",  # a section header, not a reference
        ".endl",
    )

    assert report["status"] == "incomplete"
    assert [(e["target"], e["reason"]) for e in report["unread_includes"]] == [
        ("gone.spice", "not_found"),
        ("$NO_SUCH_ROOT/x.spice", "unset_variable"),
    ]
    assert report["unfollowed_libs"] == []


def test_an_include_cycle_terminates(tmp_path):
    _write(tmp_path, ".include deck.spice\nXC1 a b cap_cmim w=80u l=80u\n", "a.inc")

    report = _report(tmp_path, ".include a.inc")

    assert _rules(report) == [("XC1", "MIM.g")]


def test_an_include_the_os_refuses_is_reported(tmp_path, monkeypatch):
    from klayout_tools import device_limits

    _write(tmp_path, "", "locked.inc")
    real = device_limits._read_text

    def _read(path):
        if path.endswith("locked.inc"):
            raise PermissionError("denied")
        return real(path)

    monkeypatch.setattr(device_limits, "_read_text", _read)
    report = _report(tmp_path, ".include locked.inc")

    assert [e["reason"] for e in report["unread_includes"]] == ["unreadable"]


def test_a_byte_order_mark_does_not_hide_the_first_card(tmp_path):
    deck = _write(tmp_path, "\ufeffXC1 a b cap_cmim w=80u l=80u\n")

    assert _rules(run_device_limits(deck, PDK)) == [("XC1", "MIM.g")]


@pytest.mark.parametrize("name", ["amp.sch", "amp.SYM"])
def test_a_schematic_is_refused_rather_than_reported_clean(tmp_path, name):
    schematic = _write(tmp_path, "v {xschem version=3.4.5}\n", name)

    with pytest.raises(DeviceLimitsError, match="not a SPICE netlist"):
        run_device_limits(schematic, PDK)


def test_an_unreadable_netlist_is_an_error(tmp_path, monkeypatch):
    from klayout_tools import device_limits

    with pytest.raises(DeviceLimitsError, match="netlist not found"):
        run_device_limits(str(tmp_path / "absent.spice"), PDK)

    deck = _write(tmp_path, "* t\n")

    def _refuse(path):
        raise PermissionError("denied")

    monkeypatch.setattr(device_limits, "_read_text", _refuse)
    with pytest.raises(DeviceLimitsError, match="cannot read netlist"):
        run_device_limits(deck, PDK)


@pytest.mark.parametrize(
    "card, status, exit_code",
    [
        ("XC1 a b cap_cmim w=10u l=10u", "clean", 0),
        ("XC1 a b cap_cmim w=80u l=80u", "violations", 3),
        ("XC1 a b cap_cmim w={cw} l=10u", "incomplete", 4),
    ],
)
def test_cli_json_and_exit_codes(tmp_path, capsys, card, status, exit_code):
    deck = _write(tmp_path, f"* t\n{card}\n")

    code = main(["device-limits", deck, "--pdk", PDK, "--format", "json"])

    report = json.loads(capsys.readouterr().out)
    assert (code, report["status"]) == (exit_code, status)
    assert report["schema_version"] == 1
    assert report["netlist"] == deck


def test_cli_text_output(tmp_path, capsys):
    _write(tmp_path, "XC9 a b cap_cmim w=80u l=80u\n", "dut.inc")
    deck = _write(
        tmp_path,
        "* t\n.include dut.inc\n.include gone.inc\n"
        ".subckt amp a\nXC1 a b cap_cmim w={cw} l=1u\n.ends\n"
        "XM1 d g s b sg13_lv_nmos w=1u l=0.13u\n",
    )

    assert main(["device-limits", deck, "--pdk", PDK]) == 3

    out = capsys.readouterr().out
    assert "violations -- 1 findings, 1 of 2 covered instances evaluated" in out
    assert "checked: cap_cmim, cap_rfcmim, rfcmim (MIM.f, MIM.g)" in out
    assert "(top level) in dut.inc" in out and "6400" in out
    assert "not evaluated: XC1 amp: unresolved_expression (w={cw})" in out
    assert "include not read: gone.inc (not_found)" in out
    assert "no limits for: sg13_lv_nmos" in out


def test_cli_pdk_env_and_no_data(tmp_path, capsys, monkeypatch):
    deck = _write(tmp_path, "* t\n")
    monkeypatch.setenv("PDK", "sky130A")

    assert main(["device-limits", deck]) == 4
    assert "no limit data for PDK family 'sky130'" in capsys.readouterr().out


def test_cli_without_a_pdk_is_a_usage_error(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("PDK", raising=False)
    deck = _write(tmp_path, "* t\n")

    assert main(["device-limits", deck, "--format", "json"]) == 2
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["command"] == "device-limits"


def test_cli_missing_netlist_is_exit_1(tmp_path, capsys):
    missing = str(tmp_path / "absent.spice")

    assert main(["device-limits", missing, "--pdk", PDK, "--format", "json"]) == 1
    assert (
        "netlist not found" in json.loads(capsys.readouterr().err)["error"]["message"]
    )
