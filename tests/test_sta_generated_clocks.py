"""Generated clock validation, linkage, engine evidence and legacy control."""

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from klayout_tools import _sta_generated_clocks as generated
from klayout_tools import post_route_sta as sta
from test_post_route_sta import (
    _setup_success_env,
    _setup_verilog_success_env,
    _stub_openroad_success,
)

_ENTRY = {"source": "clk", "pin": "div_ff/Q", "divide_by": 2}
_FIXTURE = Path(__file__).parent / "fixtures" / "sta_generated_clocks"


def _extras(entries):
    return sta._validate_clock_extras(
        {"clock_port": "clk", "generated_clocks": entries}
    )


@pytest.mark.parametrize(
    "entry,diagnostic",
    [
        ([], "object"),
        ({"source": "clk", "pin": "p"}, "exactly one"),
        (_ENTRY | {"edges": [1, 2, 3]}, "exactly one"),
        (_ENTRY | {"divide_by": 0}, "divide_by"),
        (_ENTRY | {"divide_by": 2.5}, "divide_by"),
        (_ENTRY | {"divide_by": True}, "divide_by"),
        (_ENTRY | {"source": "miss"}, "source"),
        (_ENTRY | {"source": "klt_gen_clk_0"}, "source"),
        (_ENTRY | {"label": "derived"}, "unknown"),
        (_ENTRY | {"pin": ""}, "literal"),
        (_ENTRY | {"pin": "div*/Q"}, "literal"),
        (_ENTRY | {"pin": "div_ff[abc]/Q"}, "literal"),
        (_ENTRY | {"pin": "div_ff /Q"}, "literal"),
        (_ENTRY | {"pin": "-quiet"}, "literal"),
        (_ENTRY | {"pin": "div;$clk"}, "literal"),
    ],
)
def test_invalid_declaration_names_entry(entry, diagnostic):
    with pytest.raises(
        sta.PostRouteStaError, match=rf"generated_clocks\[0\].*{diagnostic}"
    ):
        _extras([entry])


@pytest.mark.parametrize(
    "edges",
    [[1, 3], [1, 2, 3, 4], [0, 1, 2], [1, 3, 3], [3, 2, 1], [True, 2, 3], "1 3 5"],
)
def test_invalid_edges(edges):
    with pytest.raises(sta.PostRouteStaError, match=r"generated_clocks\[0\].edges"):
        _extras([{"source": "clk", "pin": "div/Q", "edges": edges}])


def test_duplicate_pin_reserved_name_missing_clock_and_invalid_array():
    with pytest.raises(sta.PostRouteStaError, match=r"generated_clocks\[1\].pin"):
        _extras([_ENTRY, _ENTRY])
    with pytest.raises(sta.PostRouteStaError, match="generated name"):
        generated.validate({"generated_clocks": [_ENTRY]}, {"clk", "klt_gen_clk_0"})
    with pytest.raises(sta.PostRouteStaError, match=r"generated_clocks\[0\]"):
        sta._validate_constraints({"clock_period_ns": 10, "generated_clocks": [_ENTRY]})
    with pytest.raises(sta.PostRouteStaError, match="array"):
        _extras(None)


def test_secondary_source_and_multiple_clocks():
    extras = sta._validate_clock_extras(
        {
            "clocks": [
                {"port": "clk", "period_ns": 10},
                {"port": "aux", "period_ns": 12},
            ],
            "generated_clocks": [
                _ENTRY,
                {"source": "aux", "pin": "divider[2]/Q", "edges": [1, 3, 5]},
            ],
        }
    )
    script = "\n".join(sta._extra_clock_lines(extras))
    assert script.index("create_clock -name aux") < script.index("get_pins -quiet")
    assert script.index(r"divider\[2\]/Q") < script.index("create_generated_clock")
    assert "-divide_by 2 $klt_gen_pin_0" in script
    assert "-edges {1 3 5} $klt_gen_pin_1" in script


@pytest.mark.parametrize("matches", ["", "one two"])
def test_all_pins_are_resolved_before_creating_any_clock(matches):
    tcl = shutil.which("tclsh")
    if not tcl:
        pytest.skip("tclsh unavailable")
    rows = _extras([_ENTRY, _ENTRY | {"pin": "other/Q"}])["generated_clocks"]
    prelude = [
        "proc get_ports {args} {return {clk}}",
        "proc get_pins {flag query} {",
        f'    if {{[lindex $query 0] eq "other/Q"}} {{return {{{matches}}}}}',
        "    return {pin}",
        "}",
        "proc create_generated_clock {args} {puts CREATED}",
    ]
    lines = generated.constraint_lines(
        rows, sta._PORT_CHECK_BEGIN, sta._PORT_CHECK_END, sta._PORT_CHECK_EXIT_CODE
    )
    result = subprocess.run(
        [tcl], input="\n".join(prelude + lines), text=True, capture_output=True
    )
    assert (
        result.returncode == sta._PORT_CHECK_EXIT_CODE
        and "CREATED" not in result.stdout
    )
    errors = sta._parse_port_check_errors(result.stdout)
    assert (
        generated.link_error(errors)
        == f"constraints.generated_clocks[1].pin: other/Q matches "
        f"{len(matches.split())} linked pins"
    )


@pytest.mark.usefixtures("real_build_identity_git")
@pytest.mark.parametrize("setup", [_setup_success_env, _setup_verilog_success_env])
def test_omitted_and_empty_keep_script_and_response(tmp_path, monkeypatch, setup):
    path = Path(setup(tmp_path, monkeypatch))
    _stub_openroad_success(monkeypatch)
    before = sta.run_sta(str(path))
    script = next(tmp_path.rglob("sta_*.tcl"))
    original = script.read_bytes()
    request = json.loads(path.read_text())
    request["constraints"]["generated_clocks"] = []
    path.write_text(json.dumps(request))
    after = sta.run_sta(str(path))
    assert script.read_bytes() == original
    assert b"create_generated_clock" not in original

    # OpenROAD retention assigns a fresh log identifier and directory to each run.
    def stable_report(report):
        return json.dumps(report).replace(
            report["engine_log"]["invocation_id"], "<run>"
        )

    # The request documents differ, so their digests do (#11143).
    assert before["provenance"].pop("request_sha256") != after["provenance"].pop(
        "request_sha256"
    )
    assert stable_report(before) == stable_report(after)


def test_unavailable_measurement_is_distinct_from_a_measured_zero():
    extras = _extras([_ENTRY])
    blank = generated.response(extras, "")["generated_clocks"][0]
    assert blank["period_ns"] is None and blank["clocked_registers"] is None
    assert "period_ns" in blank["reason"] and "clocked_registers" in blank["reason"]
    partial = "\n".join([generated._BEGIN, "klt_gen_clk_0\t0.0\t0", generated._END])
    row = generated.response(extras, partial)["generated_clocks"][0]
    assert row["period_ns"] is None and row["clocked_registers"] == 0
    assert row["reason"] == "OpenSTA did not report period_ns"


def test_captured_divider_sessions():
    capture = json.loads((_FIXTURE / "openroad_26Q3-1510.json").read_text())
    cases = {case["name"]: case for case in capture["sessions"]}
    designs = {
        "omitted": "divider.v",
        "divide": "divider.v",
        "edges": "divider.v",
        "source-only": "source_only.v",
        "mixed": "mixed.v",
        "bracket-target": "bracket_target.v",
        "control-def": "divider.def",
        "def": "divider.def",
        "propagated": "divider.def",
        "latency-omitted": "divider.def",
        "latency-explicit": "divider.def",
        "latency-missing-path": "detached_divider.def",
        "latency-missing-path-explicit": "detached_divider.def",
    }
    assert cases.keys() == designs.keys()
    for name, case in cases.items():
        assert case["design"] == designs[name]
        design = (_FIXTURE / case["design"]).read_bytes()
        assert hashlib.sha256(design).hexdigest() == case["design_sha256"]
        if "spef" in case:
            spef = (_FIXTURE / case["spef"]).read_bytes()
            assert hashlib.sha256(spef).hexdigest() == case["spef_sha256"]
        stdout = case["stdout"]
        completeness = sta._parse_constraint_completeness(stdout)
        assert completeness["unclocked_registers"]["sample"] == case["unclocked"]
        assert (
            completeness["unconstrained_endpoints"]["sample"] == case["unconstrained"]
        )
        extras = _extras(case["generated_clocks"])
        response = generated.response(extras, stdout, case.get("stderr", ""))
        if case["generated_clocks"]:
            row = response["generated_clocks"][0]
            assert row["period_ns"] == 20 and row["clocked_registers"] == 1
        else:
            assert "generated_clocks" not in response


def test_native_clock_probes():
    capture = json.loads((_FIXTURE / "openroad_26Q3-1510.json").read_text())
    probes = {
        case["name"]: case["probe_stdout"].splitlines()
        for case in capture["sessions"]
        if "probe_stdout" in case
    }
    assert probes["omitted"] == ["SOURCE 10.000000 2"]
    assert probes["divide"][0] == probes["omitted"][0]
    path = [line.split() for line in probes["divide"]]
    assert any(row[:2] == ["Startpoint:", "source_ff"] for row in path)
    assert any(row[:2] == ["Endpoint:", "sink_ff"] for row in path)
    assert ["10.00000", "10.00000", "clock", "clk", "(rise", "edge)"] in path
    assert ["20.00000", "20.00000", "clock", "klt_gen_clk_0", "(rise", "edge)"] in path
    assert probes["bracket-target"] == ["LINKED div_ff[0]/Q"]
    assert probes["def"] == ["PROPAGATED clk 0", "PROPAGATED klt_gen_clk_0 0"]
    assert probes["propagated"] == ["PROPAGATED clk 1", "PROPAGATED klt_gen_clk_0 1"]


@pytest.mark.usefixtures("real_build_identity_git")
@pytest.mark.parametrize("setup", [_setup_success_env, _setup_verilog_success_env])
def test_clock_measurements_precede_final_completeness_query(
    tmp_path, monkeypatch, setup
):
    path = Path(setup(tmp_path, monkeypatch))
    request = json.loads(path.read_text())
    request["constraints"]["generated_clocks"] = [
        {**_ENTRY, "source": request["constraints"]["clock_port"]}
    ]
    path.write_text(json.dumps(request))
    _stub_openroad_success(monkeypatch)
    sta.run_sta(str(path))
    lines = next(tmp_path.rglob("sta_*.tcl")).read_text().splitlines()
    tail = sta._constraint_completeness_lines()
    assert lines[-len(tail) :] == tail
    assert f'puts "{generated._END}"' in lines[: -len(tail)]
