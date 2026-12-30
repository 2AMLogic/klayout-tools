"""``klt sta`` switching activity from a VCD or SAIF file,
``constraints.power_activity_file`` (issue #12032).

The hermetic half pins the request checks, the emitted Tcl, the
``power_basis`` response and ``--check``. The live half (``-m live_openroad``)
pins the engine behaviour the design rests on: an internal net recorded by its
net name alone moves ``estimated_power_mw``.

The file readers are tested in ``test_sta_activity_file_parsers.py``, and the
emitted net walk runs in ``test_post_route_sta_activity_walk.py``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import _sta_activity_file, post_route_sta, post_route_sta_verify
from klayout_tools._digest import content_hash_bytes
from klayout_tools._sta_activity_file import (
    activity_file_checks,
    load_power_activity,
    power_activity_lines,
)
from klayout_tools.cli import main
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from klayout_tools.post_route_sta_verify import check_sta_report
from test_post_route_sta import (
    _LIVE_ONLY,
    _propagated_constraints,
    _setup_multi_corner_env,
    _setup_success_env,
    _write,
    _write_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_SCRIPT_KWARGS: dict[str, Any] = {
    "tech_lef": "/pdk/tech.lef",
    "cell_lef": "/pdk/cells.lef",
    "liberty_path": "/pdk/lib.lib",
    "clock_port": "clk",
    "clock_period_ns": 2.0,
}


def _vcd(rates: dict[str, int], *, period_ns: int = 2, cycles: int = 8) -> str:
    """A VCD of ``tb/dut`` with a clock and nets that toggle every N cycles
    (``0``: never)."""
    ids = {name: chr(35 + index) for index, name in enumerate(rates)}
    lines = ["$timescale 1ps $end", "$scope module tb $end"]
    lines += ["$scope module dut $end", "$var wire 1 ! clk $end"]
    lines += [f"$var wire 1 {ids[name]} {name} $end" for name in rates]
    lines += ["$upscope $end", "$upscope $end", "$enddefinitions $end", "#0", "0!"]
    lines += [f"0{ids[name]}" for name in rates]
    state = dict.fromkeys(rates, 0)
    half = period_ns * 500
    for step in range(1, 2 * cycles + 1):
        lines += [f"#{step * half}", f"{step % 2}!"]
        if step % 2 == 0:
            for name, every in rates.items():
                if every and (step // 2) % every == 0:
                    state[name] ^= 1
                    lines.append(f"{state[name]}{ids[name]}")
    return "\n".join(lines) + "\n"


def _field(path: str = "sim.vcd", scope: str = "tb/dut") -> dict[str, Any]:
    return {"power_activity_file": {"path": path, "scope": scope}}


def _validate(constraints: dict[str, Any]) -> Any:
    return post_route_sta._validate_power_activity(constraints)


def _load(tmp_path: Path, text: str, **field: str) -> dict[str, Any]:
    _write(tmp_path / "sim.vcd", text)
    loaded = load_power_activity(_validate(_field(**field)), str(tmp_path), "clk")
    assert loaded is not None
    return loaded


# -- request validation ------------------------------------------------------#


def test_field_is_validated_into_a_file_request():
    assert _validate(_field()) == {"file": {"path": "sim.vcd", "scope": "tb/dut"}}
    assert _validate({"power_activity_file": None}) is None


@pytest.mark.parametrize(
    ("value", "match"),
    [
        ("sim.vcd", "must be an object with 'path' and 'scope'"),
        ({"scope": "tb"}, r"power_activity_file\.path must be a non-empty string"),
        ({"path": "a.vcd"}, r"power_activity_file\.scope must be a non-empty string"),
        ({"path": " ", "scope": "tb"}, r"\.path must be a non-empty string"),
        ({"path": "a.vcd", "scope": 3}, r"\.scope must be a non-empty string"),
        ({"path": "a.vcd", "scope": "/"}, "must name the DUT's scope"),
        ({"path": "a.vcd", "scope": "tb", "clock": 1}, r"unknown key\(s\): clock"),
    ],
)
def test_field_shape_is_rejected(value, match):
    with pytest.raises(PostRouteStaError, match=match):
        _validate({"power_activity_file": value})


@pytest.mark.parametrize(
    ("other", "value"),
    [
        ("power_activity", {"activity": 0.1}),
        ("power_activity_pins", [{"pins": ["u1/Y"], "activity": 1}]),
    ],
)
def test_file_is_exclusive_with_the_other_activity_fields(other, value):
    with pytest.raises(PostRouteStaError, match="mutually exclusive") as excinfo:
        _validate({other: value, **_field()})
    message = str(excinfo.value)
    assert f"constraints.{other} and constraints.power_activity_file" in message


def test_load_leaves_other_activity_values_alone():
    for value in (None, {"activity": 0.1}, {"pins": []}):
        assert load_power_activity(value, "/nowhere", "clk") is value


@pytest.mark.parametrize(
    ("content", "match"),
    [
        (None, "file not found: 'sim.vcd'"),
        ("garbage\n", "'sim.vcd': neither a VCD nor a SAIF file"),
        ("$timescale 1ns $end\n", "'sim.vcd': no '\\$enddefinitions'"),
        (
            _vcd({"n1": 1}) + "b0\n#17000\n",
            "'sim.vcd': .*undeclared identifier '#17000'",
        ),
    ],
)
def test_bad_file_is_an_error_that_names_it(tmp_path, content, match):
    if content is not None:
        _write(tmp_path / "sim.vcd", content)
    with pytest.raises(PostRouteStaError, match=match):
        load_power_activity(_validate(_field()), str(tmp_path), "clk")


def test_unreadable_file_is_an_error_that_names_it(tmp_path, monkeypatch):
    def deny(path, *args, **kwargs):
        raise PermissionError(13, "Permission denied", path)

    monkeypatch.setattr("klayout_tools._sta_activity_file.open", deny, raising=False)
    with pytest.raises(PostRouteStaError, match="could not read 'sim.vcd': Permis"):
        _load(tmp_path, _vcd({"n1": 1}))


def test_digest_is_of_the_bytes_parsed_even_if_the_path_is_replaced(
    tmp_path, monkeypatch
):
    parsed = _vcd({"n1": 1})
    read_vcd = _sta_activity_file.read_vcd

    def replace_then_read(*args):
        _write(tmp_path / "new.vcd", _vcd({"n1": 2}))
        (tmp_path / "new.vcd").replace(tmp_path / "sim.vcd")
        return read_vcd(*args)

    monkeypatch.setattr(_sta_activity_file, "read_vcd", replace_then_read)
    source = _load(tmp_path, parsed)["file"]
    assert source.content_hash == content_hash_bytes(parsed.encode())
    assert source.activity.signals["n1"][0] == pytest.approx(1 / 2)


def test_run_sta_reads_the_file_before_the_engine(tmp_path, monkeypatch):
    request_path = _setup_success_env(
        tmp_path, monkeypatch, constraints=_propagated_constraints(**_field())
    )
    calls: list = []
    monkeypatch.setattr(
        post_route_sta.subprocess, "run", lambda *a, **k: calls.append(a)
    )
    with pytest.raises(PostRouteStaError, match="file not found: 'sim.vcd'"):
        run_sta(request_path)
    assert calls == []


# -- generated Tcl -----------------------------------------------------------#


def _def_lines(**overrides: Any) -> list[str]:
    kwargs = {**_SCRIPT_KWARGS, **overrides}
    return post_route_sta._sta_script_lines(def_path="/d/top.def", **kwargs)


def _netlist_lines(**overrides: Any) -> list[str]:
    kwargs = {**_SCRIPT_KWARGS, **overrides}
    return post_route_sta._sta_netlist_script_lines(
        verilog_path="/d/top.v", hdl_toplevel="top", **kwargs
    )


@pytest.mark.parametrize("build", [_def_lines, _netlist_lines])
def test_activity_precedes_the_power_report_and_nothing_else_moves(build, tmp_path):
    loaded = _load(tmp_path, _vcd({"n1": 1}))
    baseline = build()
    lines = build(power_activity=loaded)
    start = lines.index("set klt_act [dict create]")
    block = power_activity_lines(loaded, 2.0)
    assert lines[start : start + len(block)] == block
    assert start + len(block) == lines.index("report_power_metric")
    assert lines[:start] + lines[start + len(block) :] == baseline
    assert not any("klt_act" in line for line in baseline)
    # The engine never opens the file, so a containerized one need not see it.
    assert not any("sim.vcd" in x for x in lines if x.startswith("read_"))


def test_rates_are_per_ns_of_the_request_clock(tmp_path):
    """8 cycles of 2 ns: ``n1`` toggles once a cycle."""
    loaded = _load(tmp_path, _vcd({"n1": 1}))
    same = power_activity_lines(loaded, 2.0)
    assert "dict set klt_act n1 {0.5 0.5}" in same
    assert "dict set klt_act clk {1.0 0.5}" in same
    # Twice the request period: the same toggles per cycle, half the rate.
    slower = power_activity_lines(loaded, 4.0)
    assert "dict set klt_act n1 {0.25 0.5}" in slower
    assert "dict set klt_act clk {0.5 0.5}" in slower


def test_rates_are_unscaled_without_a_measurable_clock(tmp_path):
    _write(tmp_path / "sim.vcd", _vcd({"n1": 1}))
    loaded = load_power_activity(_validate(_field()), str(tmp_path), "virtual")
    lines = power_activity_lines(loaded, 4.0)
    assert "dict set klt_act n1 {0.5 0.5}" in lines


# -- stubbed engine ----------------------------------------------------------#


def _stub_engine(monkeypatch, *, returncode: int = 0, stderr: str = "") -> list[str]:
    scripts: list[str] = []

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            return fake_completed(stdout="26Q3-771-gdeadbeef\n")
        scripts.append(Path(cmd[5]).read_text(encoding="utf-8"))
        Path(cmd[4]).write_text(json.dumps({"power__total": 2e-5}), encoding="utf-8")
        return fake_completed(
            returncode=returncode,
            stdout="KLT_STA_ACTIVITY_ANNOTATION 3 5 1\n",
            stderr=stderr,
        )

    patch_openroad_run(monkeypatch, fake_run)
    return scripts


def _expected_basis(report: dict, **overrides: Any) -> dict[str, Any]:
    content_hash = report["power_basis"]["activity_file"]["content_hash"]
    assert content_hash.startswith("sha256:")
    activity_file = {
        "path": {"path": None, "scope": "external"},
        "content_hash": content_hash,
        "format": "vcd",
        "dut_scope": "tb/dut",
        "file_clock_period_ns": 2.0,
        "clock_period_mismatch": False,
        "design_nets_annotated": 3,
        "design_nets_total": 5,
        "design_nets_clock": 1,
    }
    return {
        "activity_source": "vcd",
        "activity": None,
        "duty": None,
        "parasitics": "estimate_only",
        "activity_file": {**activity_file, **overrides},
    }


def test_run_sta_reports_the_file_and_the_annotation(tmp_path, monkeypatch):
    request_path = _setup_success_env(
        tmp_path, monkeypatch, constraints=_propagated_constraints(**_field())
    )
    _write(tmp_path / "sim.vcd", _vcd({"n1": 1}))
    scripts = _stub_engine(monkeypatch)
    report = run_sta(request_path)
    assert report["estimated_power_mw"] == 0.02
    assert report["power_basis"] == _expected_basis(report)
    assert "dict set klt_act n1 {0.5 0.5}" in scripts[0]


def test_cli_text_output_reports_the_annotation(tmp_path, monkeypatch, capsys):
    request_path = _setup_success_env(
        tmp_path, monkeypatch, constraints=_propagated_constraints(**_field())
    )
    _write(tmp_path / "sim.vcd", _vcd({"n1": 1}))
    _stub_engine(monkeypatch)
    assert main(["sta", request_path]) == 0
    out = capsys.readouterr().out
    assert "power_basis: activity_source=vcd activity=None" in out
    assert "activity_file: dut_scope=tb/dut annotated=3/5 nets" in out


def test_run_sta_applies_the_file_at_every_corner_s_period(tmp_path, monkeypatch):
    constraints = _propagated_constraints(
        clock_period_ns={"tt_025C_1v80": 2.0, "ss_100C_1v60": 4.0}, **_field()
    )
    request_path = _setup_multi_corner_env(
        tmp_path, monkeypatch, constraints=constraints
    )
    _write(tmp_path / "sim.vcd", _vcd({"n1": 1}))
    scripts = _stub_engine(monkeypatch)
    report = run_sta(request_path)
    assert "dict set klt_act n1 {0.5 0.5}" in scripts[0]
    assert "dict set klt_act n1 {0.25 0.5}" in scripts[1]
    blocks = [entry["power_basis"]["activity_file"] for entry in report["corners"]]
    assert [b["clock_period_mismatch"] for b in blocks] == [False, True]
    assert [b["file_clock_period_ns"] for b in blocks] == [2.0, 2.0]


def test_run_sta_surfaces_the_zero_annotation_error(tmp_path, monkeypatch):
    request_path = _setup_success_env(
        tmp_path, monkeypatch, constraints=_propagated_constraints(**_field())
    )
    _write(tmp_path / "sim.vcd", _vcd({"n1": 1}))
    message = "[ERROR KLT-ACTIVITY-FILE] constraints.power_activity_file: none\n"
    _stub_engine(monkeypatch, returncode=1, stderr=message)
    with pytest.raises(PostRouteStaError, match=r"\[ERROR KLT-ACTIVITY-FILE\]"):
        run_sta(request_path)


@pytest.mark.parametrize("multi", [False, True])
def test_check_detects_a_changed_activity_file(tmp_path, monkeypatch, multi):
    setup = _setup_multi_corner_env if multi else _setup_success_env
    request_path = setup(
        tmp_path, monkeypatch, constraints=_propagated_constraints(**_field())
    )
    _write(tmp_path / "sim.vcd", _vcd({"n1": 1}))
    _stub_engine(monkeypatch)
    committed = _write(tmp_path / "report.json", json.dumps(run_sta(request_path)))
    assert check_sta_report(committed, request_path)["status"] == "match"

    _write(tmp_path / "sim.vcd", _vcd({"n1": 2}))
    result = check_sta_report(committed, request_path)
    assert result["status"] == "drifted"
    drifted = [c["field"] for c in result["checks"] if not c["match"]]
    field = "power_basis.activity_file.content_hash"
    assert drifted == (
        [f"corners[{c}].{field}" for c in ("tt_025C_1v80", "ss_100C_1v60")]
        if multi
        else [field]
    )


def test_check_uses_one_request_revision_when_the_request_is_replaced(
    tmp_path, monkeypatch
):
    request_path = _setup_success_env(
        tmp_path, monkeypatch, constraints=_propagated_constraints(**_field())
    )
    _write(tmp_path / "sim.vcd", _vcd({"n1": 1}))
    _stub_engine(monkeypatch)
    committed = _write(tmp_path / "report.json", json.dumps(run_sta(request_path)))
    _write(tmp_path / "sim.vcd", _vcd({"n1": 2}))

    request = Path(request_path)
    updated = json.loads(request.read_text(encoding="utf-8"))
    del updated["constraints"]["power_activity_file"]
    replacement = tmp_path / "replacement.json"
    replacement.write_text(json.dumps(updated), encoding="utf-8")
    provenance_hashes = post_route_sta_verify._sta_provenance_hashes

    def replace_after_hashing(*args, **kwargs):
        hashes = provenance_hashes(*args, **kwargs)
        replacement.replace(request)
        return hashes

    with monkeypatch.context() as patch:
        patch.setattr(
            post_route_sta_verify, "_sta_provenance_hashes", replace_after_hashing
        )
        result = check_sta_report(committed, request_path)
    assert result["status"] == "drifted"
    assert [c["field"] for c in result["checks"] if not c["match"]] == [
        "power_basis.activity_file.content_hash"
    ]

    result = check_sta_report(committed, request_path)
    assert result["status"] == "drifted"
    assert [c["field"] for c in result["checks"] if not c["match"]] == [
        "provenance.request_sha256"
    ]


def test_check_of_an_unreadable_file_is_a_structured_error(
    tmp_path, monkeypatch, capsys
):
    request_path = _setup_success_env(
        tmp_path, monkeypatch, constraints=_propagated_constraints(**_field())
    )
    _write(tmp_path / "sim.vcd", _vcd({"n1": 1}))
    _stub_engine(monkeypatch)
    committed = _write(tmp_path / "report.json", json.dumps(run_sta(request_path)))

    def deny(path):
        raise PermissionError(13, "Permission denied", path)

    monkeypatch.setattr(_sta_activity_file, "content_hash", deny)
    argv = ["sta", str(request_path), "--check", str(committed), "--format", "json"]
    assert main(argv) == 1
    captured = capsys.readouterr()
    assert "could not read 'sim.vcd': Permission denied" in captured.out + captured.err


@pytest.mark.parametrize("constraints", ["nope", ["nope"], None])
def test_check_of_a_non_object_constraints_is_not_a_traceback(constraints):
    request = {"constraints": constraints}
    assert activity_file_checks({}, request, "/nowhere") == []


# -- live engine -------------------------------------------------------------#

#: ``na``/``nb`` are internal nets a VCD knows only by their net names.
_NETLIST = """\
module top (clk, a, b, q_a, q_b);
  input clk, a, b;
  output q_a, q_b;
  wire na, nb;
  sky130_fd_sc_hd__inv_4 inv_a (.A(a), .Y(na));
  sky130_fd_sc_hd__inv_4 inv_b (.A(b), .Y(nb));
  sky130_fd_sc_hd__dfxtp_1 ff_a (.CLK(clk), .D(na), .Q(q_a));
  sky130_fd_sc_hd__dfxtp_1 ff_b (.CLK(clk), .D(nb), .Q(q_b));
endmodule
"""

_RATES = {"a": 4, "b": 4, "na": 4, "nb": 4, "q_a": 4, "q_b": 4}


def _saif(rates: dict[str, int]) -> str:
    """The SAIF twin of :func:`_vcd` over 8 cycles of 2 ns, all in ``NET``."""
    entries = " ".join(
        f"({name} (T0 8) (T1 8) (TC {8 // every}))" for name, every in rates.items()
    )
    return (
        "(SAIFILE (TIMESCALE 1 ns) (DURATION 16) (INSTANCE tb (INSTANCE dut\n"
        f"(NET (clk (T0 8) (T1 8) (TC 16)) {entries}))))\n"
    )


def _live_report(tmp_path, name: str, text: str) -> dict[str, Any]:
    case_dir = tmp_path / name
    case_dir.mkdir()
    _write(case_dir / "top.v", _NETLIST)
    _write(case_dir / "sim.vcd", text)
    request = {
        "verilog": "top.v",
        "hdl_toplevel": "top",
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
        "constraints": _propagated_constraints(**_field()),
    }
    request_path = _write_request(case_dir / "request.json", request)
    return run_sta(request_path, pdk_variant="sky130A")


@_LIVE_ONLY
@pytest.mark.parametrize("render", [_vcd, _saif])
def test_live_engine_internal_net_activity_moves_power(tmp_path, render):
    """Only the internal net ``na`` changes between the two files, so the
    difference can come only from that net being annotated by name."""
    slow = _live_report(tmp_path, "slow", render(_RATES))
    fast = _live_report(tmp_path, "fast", render({**_RATES, "na": 1}))
    assert fast["estimated_power_mw"] > slow["estimated_power_mw"]
    block = fast["power_basis"]["activity_file"]
    # a, b, na, nb, q_a, q_b and clk; clk takes the clock definition's.
    assert block["design_nets_total"] == 7
    assert block["design_nets_annotated"] == 6
    assert block["design_nets_clock"] == 1
    assert block["clock_period_mismatch"] is False


@_LIVE_ONLY
def test_live_engine_rejects_a_file_that_annotates_nothing(tmp_path):
    with pytest.raises(PostRouteStaError, match=r"\[ERROR KLT-ACTIVITY-FILE\]"):
        _live_report(tmp_path, "none", _vcd({"elsewhere": 1}))
