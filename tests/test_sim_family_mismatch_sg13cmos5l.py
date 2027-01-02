"""CMOS5L shares the IHP MOS and poly models, including their mm_ok gate."""

import json

import pytest

from helpers.subprocess_fakes import _stub_subprocess_run
from helpers.tool_probes import requires_ngspice
from klayout_tools import sim

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)

_MOS = "XN out vdd 0 0 sg13_lv_nmos w=1u l=0.13u{n}\nXP out 0 vdd vdd sg13_lv_pmos{p}\n"
_DIR = "libs.tech/ngspice/models"


def _models(tmp_path, default):
    # As installed by the fetch scripts, the corner file links to the sibling.
    # Keep the included files beside the real library only.
    sibling = tmp_path / "pdk/ihp-sg13g2" / _DIR
    sibling.mkdir(parents=True)
    link = tmp_path / "pdk/ihp-sg13cmos5l" / _DIR
    link.mkdir(parents=True)
    (sibling / "mos.lib").write_text(
        ".lib mos_tt\n.param nominal=1\n.endl mos_tt\n"
        ".lib mos_tt_stat\n.param stat=1\n.endl mos_tt_stat\n"
        ".lib mos_ss_mismatch\n.include other.lib\n.endl mos_ss_mismatch\n"
        ".lib mos_tt_mismatch\n.include devices.lib\n.endl mos_tt_mismatch\n"
    )
    (link / "mos.lib").symlink_to(sibling / "mos.lib")
    for filename, value in (("devices.lib", default), ("other.lib", 1)):
        (sibling / filename).write_text(
            "".join(
                f".subckt sg13_{voltage}_{kind} d g s b\n"
                f"+ w=1u l=0.13u MM_OK = {value} ; mm_ok=1\n"
                "R1 d s 'agauss(1000, 10, (mm_ok != 1 ? 0 : 1))'\n.ends\n"
                for voltage in ("lv", "hv")
                for kind in ("nmos", "pmos")
            )
        )
    (link / "res.lib").write_text(
        ".lib res_typ\n.endl res_typ\n.lib res_typ_mismatch\n"
        ".subckt rsil a b bulk\n.param mm_ok=0\n.ends\n.endl res_typ_mismatch\n"
    )
    (link / "cap.lib").write_text(".lib cap_typ_mismatch\n.endl cap_typ_mismatch\n")
    return sibling


def _request(tmp_path, calls, *sections, vary="mismatch", include=False, n=1):
    body = "Vdd vdd 0 1.2\n"
    if include:
        (tmp_path / "devices.cir").write_text(calls)
        body += ".include devices.cir\n"
    else:
        body += calls
    (tmp_path / "body.cir").write_text(body)
    refs = [
        {"lib": f"{_DIR}/{name.split('_')[0]}.lib", "section": name}
        for name in sections
    ]
    spec = {
        "netlist": "body.cir",
        "models": {"pdk": "ihp-sg13cmos5l", "pdk_root": str(tmp_path / "pdk")},
        "corners": {"process": [{"name": "tt", "sections": refs}]},
        "monte_carlo": {"vary": vary, "n": n, "seed": 1},
        "analysis": {"kind": "tran", "args": "1n 10n"},
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(spec))
    return path


def _rows(path):
    plan = sim.run_sim(str(path), dry_run=True)["monte_carlo"]
    local = sim.run_sim(str(path))
    assert local["status"] == "not_checked"  # no measurements requested
    assert (
        local["environment"]["monte_carlo"]["family_mismatch"]
        == plan["family_mismatch"]
    )
    return {row["family"]: row for row in plan["family_mismatch"]}


@pytest.mark.parametrize(
    "default, override, expected",
    [
        (0, "", False),
        (1, "", True),
        (0, " ; mm_ok=0\n+ MM_OK = 1", True),
        (0, " \\\\\nmm_ok=1", True),
        (1, " ; mm_ok=1 \\\\\n\nmm_ok=0", False),
        (1, " mm_ok=0", False),
        (1, " mm_ok=2", False),
        (1, " mm_ok={flag}", None),
        ("{gate}", "", None),
        ("{gate}", " mm_ok=1", True),
    ],
)
def test_gate_in_design_include(tmp_path, monkeypatch, default, override, expected):
    _models(tmp_path, default)
    calls = _MOS.format(n=override, p=override)
    path = _request(tmp_path, calls, "mos_tt_mismatch", include=True, vary="both")
    _stub_subprocess_run(monkeypatch)

    row = _rows(path)["mosfet"]

    assert row["active"] is expected
    for term in ("mos_tt_mismatch", "mm_ok=1", "instance", "override"):
        assert term in row["note"]
    if not override:
        assert "default" in row["note"]
    if expected is None:
        assert "literal" in row["note"]
    assert (tmp_path / "devices.cir").read_text() == calls


@pytest.mark.parametrize("gate", [0, 1])
def test_backslash_continuation_on_model_header(tmp_path, monkeypatch, gate):
    sibling = _models(tmp_path, gate)
    models = sibling / "devices.lib"
    models.write_text(models.read_text().replace("\n+ w=", " \\\\\nw="))
    path = _request(tmp_path, _MOS.format(n="", p=""), "mos_tt_mismatch")
    _stub_subprocess_run(monkeypatch)

    row = _rows(path)["mosfet"]
    assert row["active"] is bool(gate)
    assert f"default mm_ok={gate}" in row["note"]


@pytest.mark.parametrize("nested", [False, True])
@pytest.mark.parametrize("gate", [0, 1])
def test_param_file_search_selects_the_design_include(
    tmp_path, monkeypatch, nested, gate
):
    _models(tmp_path, 0)

    def divider(value):
        return _MOS.format(n=f" mm_ok={value}", p=f" mm_ok={value}")

    path = _request(tmp_path, divider(1 - gate), "mos_tt_mismatch", include=True)
    params = tmp_path / "params"
    first = params / "sub" if nested else params
    first.mkdir(parents=True)
    param_file = params / "p.cir"
    param_file.write_text(".include sub/q.cir\n" if nested else ".param zz=1\n")
    scanned = ["body.cir", (first / "devices.cir").relative_to(tmp_path).as_posix()]
    if nested:
        (first / "q.cir").write_text(".param zz=1\n")
        # The wrapper leaves no cards of its own after expansion.
        (first / "devices.cir").write_text(".include divider.cir")
        (first / "divider.cir").write_text(divider(gate))
        scanned.append("params/sub/divider.cir")
    else:
        (first / "devices.cir").write_text(divider(gate))
    spec = json.loads(path.read_text())
    spec["models"]["param_file"] = str(param_file)
    path.write_text(json.dumps(spec))
    monkeypatch.setattr(
        sim.env_provenance, "find_checkout_root", lambda _: str(tmp_path)
    )
    _stub_subprocess_run(monkeypatch)

    plan = sim.run_sim(str(path), dry_run=True)["monte_carlo"]
    local = sim.run_sim(str(path))["environment"]["monte_carlo"]
    assert local["family_mismatch"] == plan["family_mismatch"]
    assert plan["family_mismatch"][0]["active"] is bool(gate)
    assert local["family_mismatch_scan"] == plan["family_mismatch_scan"]
    assert plan["family_mismatch_scan"] == {"scanned": scanned, "not_scanned": []}


@pytest.mark.parametrize("in_params", [False, True])
def test_unresolved_include_leaves_gate_unknown(tmp_path, monkeypatch, in_params):
    _models(tmp_path, 1)
    monkeypatch.delenv("UNKNOWN_DESIGN", raising=False)
    missing = ".include $UNKNOWN_DESIGN/more.cir\n"
    calls = _MOS.format(n="", p="") + ("" if in_params else missing)
    path = _request(tmp_path, calls, "mos_tt_mismatch")
    if in_params:
        params = tmp_path / "params.cir"
        params.write_text(missing)
        spec = json.loads(path.read_text())
        spec["models"]["param_file"] = str(params)
        path.write_text(json.dumps(spec))

    plan = sim.run_sim(str(path), dry_run=True)["monte_carlo"]
    row = plan["family_mismatch"][0]
    assert row["active"] is None
    assert "incomplete" in row["note"]
    gap = (
        {"target": "models.param_file", "reason": "unresolved"}
        if in_params
        else {"target": "$UNKNOWN_DESIGN/more.cir", "reason": "env_var"}
    )
    assert plan["family_mismatch_scan"]["not_scanned"] == [gap]


def test_unreadable_design_and_absolute_include_disclosure(tmp_path):
    body = tmp_path / "body.cir"
    scan = {}
    assert sim._mismatch_family_report(str(body), "ihp-sg13cmos5l", scan=scan) == []
    assert scan["not_scanned"] == [{"target": "<netlist>", "reason": "unreadable"}]

    body.write_text(f".include {tmp_path / 'absent.cir'}\n")
    sim._mismatch_family_report(str(body), "ihp-sg13cmos5l", scan=scan)
    assert scan["not_scanned"] == [
        {"target": "<external>/absent.cir", "reason": "unresolved"}
    ]


def test_unfinished_continuation_stays_in_its_file(tmp_path):
    body = tmp_path / "body.cir"
    body.write_text(".include tail.cir\nXC out 0 cap_cmomi\n")
    (tmp_path / "tail.cir").write_text("XR out 0 0 rsil \\\\\n")

    rows = sim._mismatch_family_report(str(body), "ihp-sg13cmos5l")

    assert [row["family"] for row in rows] == ["resistor", "capacitor"]


@pytest.mark.parametrize(
    "tail, expected",
    [("PARAMS:mm_ok=0", False), ("params: MM_OK = 0", False), ("", True)],
)
def test_params_separator_on_instance_and_model(tmp_path, monkeypatch, tail, expected):
    sibling = _models(tmp_path, 1)
    (sibling / "devices.lib").write_text(
        ".subckt sg13_lv_nmos d g s b PARAMS:mm_ok=1 w=1u l=0.13u\n.ends\n"
    )
    calls = f"XN out vdd 0 0 sg13_lv_nmos {tail} w=1u l=0.13u\n"
    path = _request(tmp_path, calls, "mos_tt_mismatch")
    _stub_subprocess_run(monkeypatch)

    assert _rows(path)["mosfet"]["active"] is expected


@pytest.mark.parametrize("gate", [0, 1])
def test_replaced_divider_controls_gate(tmp_path, monkeypatch, gate):
    _models(tmp_path, 0)

    def divider(value):
        calls = _MOS.format(n=f" mm_ok={value}", p=f" mm_ok={value}")
        return f".subckt divider vdd out\n{calls}.ends\n"

    original = divider(1 - gate) + "Xdiv vdd out divider\n"
    path = _request(tmp_path, original, "mos_tt_mismatch", include=True)
    replacement = tmp_path / "replacement.cir"
    replacement.write_text(divider(gate))
    spec = json.loads(path.read_text())
    spec["netlist_overrides"] = {
        "subckt": [{"name": "divider", "replacement": replacement.name}]
    }
    path.write_text(json.dumps(spec))
    _stub_subprocess_run(monkeypatch)

    assert _rows(path)["mosfet"]["active"] is bool(gate)
    assert (tmp_path / "devices.cir").read_text() == original
    assert replacement.read_text() == divider(gate)


def test_replaced_definition_controls_default(tmp_path, monkeypatch):
    sibling = _models(tmp_path, 0)
    (sibling / "devices.lib").write_text("* model supplied by design\n")
    definition = ".subckt sg13_lv_nmos d g s b mm_ok={}\n.ends\n"
    calls = definition.format(0) + "XN out vdd 0 0 sg13_lv_nmos\n"
    path = _request(tmp_path, calls, "mos_tt_mismatch", include=True)
    (tmp_path / "model.cir").write_text(definition.format(1))
    spec = json.loads(path.read_text())
    spec["netlist_overrides"] = {
        "subckt": [{"name": "sg13_lv_nmos", "replacement": "model.cir"}]
    }
    path.write_text(json.dumps(spec))
    _stub_subprocess_run(monkeypatch)

    row = _rows(path)["mosfet"]
    assert row["active"] is True
    assert "default mm_ok=1" in row["note"]


@pytest.mark.parametrize(
    "sections, poly, mos, resistor",
    [
        (("mos_tt_mismatch", "res_typ"), "rsil", True, False),
        (("mos_tt", "res_typ_mismatch"), "rsil", False, True),
        (("mos_tt_stat",), "rppd", False, None),
        (("res_typ",), "rhigh", None, False),
        (("mos_tt_mismatch", "mos_tt"), "rsil", None, None),
    ],
)
def test_only_shared_families_follow_their_sections(
    tmp_path, monkeypatch, sections, poly, mos, resistor
):
    _models(tmp_path, 0)
    calls = (
        "XM out g 0 0 SG13_HV_NMOS mm_ok=1\n"
        f"XR out 0 0 {poly} mm_ok=1\n"
        "XC out 0 cap_cmomi\nXU out 0 unknown\n"
    )
    path = _request(tmp_path, calls, *sections, "cap_typ_mismatch")
    _stub_subprocess_run(monkeypatch)

    rows = _rows(path)

    assert {family: row["active"] for family, row in rows.items()} == {
        "mosfet": mos,
        "resistor": resistor,
        "capacitor": None,
        "other": None,
    }
    if mos is None:
        note = rows["mosfet"]["note"]
        if "mos_tt" in sections:
            assert "mos_tt_mismatch" in note and "plain: mos_tt" in note
            assert "set corners.process" not in note
        else:
            assert "set corners.process" in note


def test_omitted_gate_requires_a_default_for_each_model(tmp_path, monkeypatch):
    sibling = _models(tmp_path, 1)
    (sibling / "devices.lib").write_text(
        ".param mm_ok=1\n.subckt sg13_lv_nmos d g s b mm_ok=1\n.ends\n"
        ".subckt sg13_lv_pmos d g s b w=1u\n* mm_ok=1\n.ends\n"
    )
    path = _request(tmp_path, _MOS.format(n="", p=""), "mos_tt_mismatch")
    _stub_subprocess_run(monkeypatch)

    row = _rows(path)["mosfet"]

    assert row["active"] is None
    assert "sg13_lv_pmos" in row["note"] and "default" in row["note"]


def test_dry_run_tolerates_incomplete_calls_and_model_definitions(tmp_path):
    """The advisory scan must leave netlist errors to the simulator."""
    sibling = _models(tmp_path, 1)
    (sibling / "devices.lib").write_text(".ends\n.param mm_ok=1\n")
    path = _request(
        tmp_path, "Xunfinished\nXN out g 0 0 sg13_lv_nmos\n", "mos_tt_mismatch"
    )

    rows = sim.run_sim(str(path), dry_run=True)["monte_carlo"]["family_mismatch"]

    assert [(row["family"], row["active"]) for row in rows] == [
        ("other", None),
        ("mosfet", None),
    ]
    assert "default" in rows[1]["note"]


@pytest.mark.parametrize(
    "override, declares_gate, expected",
    [("", True, None), (" mm_ok=1", True, True), (" mm_ok=0", False, None)],
)
def test_gate_across_corners(tmp_path, monkeypatch, override, declares_gate, expected):
    sibling = _models(tmp_path, 0)
    if not declares_gate:
        # ngspice ignores the caller's override of a global parameter.
        (sibling / "other.lib").write_text(
            ".param mm_ok=1\n.subckt sg13_lv_nmos d g s b w=1u l=0.13u\n.ends\n"
        )
    calls = f"XN out vdd 0 0 sg13_lv_nmos w=1u l=0.13u{override}\n"
    path = _request(tmp_path, calls, "mos_tt_mismatch")
    spec = json.loads(path.read_text())
    spec["models"]["lib"] = f"{_DIR}/mos.lib"
    spec["corners"]["process"] = ["mos_tt_mismatch", "mos_ss_mismatch"]
    path.write_text(json.dumps(spec))
    _stub_subprocess_run(monkeypatch)

    row = _rows(path)["mosfet"]

    assert row["active"] is expected
    if not declares_gate:
        assert "sg13_lv_nmos" in row["note"] and "declar" in row["note"]
    elif not override:
        assert "default" in row["note"]


@pytest.mark.parametrize(
    "deck, nested, override, expected",
    [
        # Only the nested definition declares the gate. The call reaches the
        # top-level one, where the global parameter still controls the draw.
        ("", " mm_ok=0", " mm_ok=1", None),
        ("", " mm_ok=0", " mm_ok=0", None),
        (None, " mm_ok=0", " mm_ok=1", None),
        (" mm_ok=1", "", " mm_ok=0", None),
        # Whichever definition the call reaches accepts the override.
        (" mm_ok=1", " mm_ok=0", " mm_ok=0", False),
        (" mm_ok=0", " mm_ok=0", " mm_ok=1", True),
        (" mm_ok=1", " mm_ok=0", "", None),
        (" mm_ok=1", " mm_ok=1", "", True),
    ],
)
def test_nested_definition_does_not_vouch_for_the_called_model(
    tmp_path, monkeypatch, deck, nested, override, expected
):
    sibling = _models(tmp_path, 0)
    definition = ".subckt sg13_lv_nmos d g s b w=1u{}\n.ends\n"
    (sibling / "devices.lib").write_text(
        ".param mm_ok=0\n" + ("" if deck is None else definition.format(deck))
    )
    calls = (
        f"XN out vdd 0 0 sg13_lv_nmos{override}\n"
        f".subckt unused x y\n{definition.format(nested)}.ends\n"
    )
    path = _request(tmp_path, calls, "mos_tt_mismatch", include=True)
    _stub_subprocess_run(monkeypatch)

    row = _rows(path)["mosfet"]

    assert row["active"] is expected
    if expected is None:
        reason = "declaration" if override else "no consistent literal"
        assert "sg13_lv_nmos" in row["note"] and reason in row["note"]


def test_resistor_body_parameter_and_mixed_mos_calls(tmp_path, monkeypatch):
    _models(tmp_path, 0)
    calls = _MOS.format(n=" mm_ok=1", p="") + "XR out 0 0 rsil\n"
    path = _request(tmp_path, calls, "mos_tt_mismatch", "res_typ_mismatch")
    _stub_subprocess_run(monkeypatch)

    rows = _rows(path)

    assert rows["resistor"]["active"] is False
    assert "mm_ok=0" in rows["resistor"]["note"]
    assert rows["mosfet"]["active"] is None
    assert "mixed" in rows["mosfet"]["note"]


@requires_ngspice(min_major=47)
@pytest.mark.parametrize("override, active", [("", False), (" mm_ok=1", True)])
def test_report_agrees_with_divider_spread(tmp_path, override, active):
    _models(tmp_path, 0)
    calls = _MOS.format(n=override, p=override)
    path = _request(tmp_path, calls, "mos_tt_mismatch", include=True, n=4)
    spec = json.loads(path.read_text())
    spec["measurements"] = [
        {
            "name": "out_v",
            "spice": ".meas tran out_v find v(out) at=5n",
            "limits": {"min": 0.5, "max": 0.7},
        }
    ]
    path.write_text(json.dumps(spec))

    plan = sim.run_sim(str(path), dry_run=True)["monte_carlo"]
    local = sim.run_sim(str(path))

    assert local["status"] == "pass"
    assert (
        local["environment"]["monte_carlo"]["family_mismatch"]
        == plan["family_mismatch"]
    )
    assert (local["measurements"][0]["monte_carlo"]["stddev"] > 0) is active
    assert plan["family_mismatch"][0]["active"] is active
