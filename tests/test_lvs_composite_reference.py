"""`klt lvs` composite references: a SPICE top plus the gate-level Verilog
module(s) it instantiates (`reference.gate_level_verilog`, issue #11156).

The mixed-signal fixture is `tests/lvs_composite_support.py`.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import jsonschema
import pytest

from klayout_tools import lvs_batch as lb
from klayout_tools.cli import main
from klayout_tools.lvs import LvsError, check_lvs_report, rerun_lvs_report, run_lvs
from klayout_tools.lvs_composite_reference import _read_verilog_files
from lvs_batch_support import git
from lvs_composite_support import (
    LIBRARY,
    NFET,
    PFET,
    SPICE,
    VERILOG,
    write_inputs,
)
from test_lvs_batch import fake as fake

_SCHEMA = json.loads(
    (
        Path(__file__).resolve().parents[1] / "docs/schemas/lvs-response.schema.json"
    ).read_text()
)

_MASTERS = ["MYLIB__FILL_1", "MYLIB__INV_1", "MYLIB__TAP_1"]


def _save(root: Path, request: dict) -> str:
    path = root / "request.json"
    path.write_text(json.dumps(request))
    return str(path)


def _lvs(root: Path, request: dict) -> dict:
    report = run_lvs(_save(root, request))
    jsonschema.validate(report, _SCHEMA)
    return report


def _categories(report: dict) -> set[str]:
    return {m["category"] for m in report["mismatches"]}


def _errors(report: dict) -> set[str]:
    return {m["category"] for m in report["mismatches"] if m["severity"] == "error"}


@pytest.mark.parametrize("form", ["plain-element", "subckt-call"])
def test_mixed_top_matches(tmp_path, form):
    spice = SPICE
    if form == "subckt-call":
        spice = spice.replace(
            NFET, "XM1 aout dout AGND AGND sky130_fd_pr__nfet_01v8 L=0.4 W=1"
        ).replace(PFET, "XM2 aout bias VPWR VPWR sky130_fd_pr__pfet_01v8 L=0.4 W=1")
    request = write_inputs(tmp_path, spice=spice)
    request["reference"]["form"] = form
    if form == "subckt-call":
        request["reference"]["deck"] = "sky130"

    report = _lvs(tmp_path, request)

    assert report["status"] == "match", report["mismatches"]
    assert not _errors(report)
    power = report["power_connectivity"]
    assert power["status"] == "match"
    assert power["power_pins"] == ["VGND", "VPWR"]
    assert sorted(power["power_pins_derivation"]["masters"]) == _MASTERS
    assert power["instance_count"] == 4
    assert {
        "topology.power_only_pruned",
        "topology.flattened",
        "topology.top_level_pins_anchored",
    } <= _categories(report)
    pruned = next(
        m for m in report["mismatches"] if m["category"].endswith("power_only_pruned")
    )
    assert "MYLIB__TAP_1" in pruned["description"]
    assert "MYLIB__FILL_1" in pruned["description"]
    assert report["reference_conversion"]["form"] == form
    assert report["reference_conversion"]["gate_level_verilog"]
    [verilog] = report["environment"]["reference_verilog"]
    assert list(verilog["modules"]) == ["BUF2"]
    assert verilog["modules"]["BUF2"] == ["A", "Y"]


@pytest.mark.parametrize(
    "inputs",
    [
        pytest.param(
            {"verilog": VERILOG.replace(".A(mid), .Y(y)", ".A(y), .Y(mid)")},
            id="swapped-digital-signal",
        ),
        pytest.param({"swap_signal": True}, id="analog-gate-on-the-wrong-signal"),
        pytest.param(
            {"spice": SPICE.replace(NFET, NFET[:-2] + "3U")}, id="wrong-analog-w"
        ),
        pytest.param(
            {"spice": SPICE.replace(PFET + "\n", "")}, id="missing-analog-device"
        ),
        pytest.param(
            {"spice": SPICE.replace(PFET, "M2 aout bias VGND VPWR pfet L=0.4U W=1U")},
            id="shared-supply-net",
        ),
        pytest.param(
            {"spice": SPICE.replace("Xdig din dout", "Xdig dout din")},
            id="swapped-x-card",
        ),
    ],
)
def test_a_wrong_connection_or_device_is_a_mismatch(tmp_path, inputs):
    report = _lvs(tmp_path, write_inputs(tmp_path, **inputs))

    assert report["status"] == "mismatch"
    assert _errors(report)


def test_a_cell_supply_pin_on_the_wrong_net_fails_power_connectivity(tmp_path):
    report = _lvs(tmp_path, write_inputs(tmp_path, tap_supply_on="AGND"))

    power = report["power_connectivity"]
    assert power["status"] == "mismatch"
    assert [(f["rule"], f["pin"]) for f in power["findings"]] == [
        ("power.inconsistent_pin_net", "VGND")
    ]


@pytest.mark.parametrize(
    "net, status", [("VGND", "match"), ("AGND", "mismatch")], ids=["right", "wrong"]
)
def test_power_connectivity_options_still_apply(tmp_path, net, status):
    request = write_inputs(tmp_path)
    request["options"] = {
        "power_connectivity": {"expected_nets": {"VPWR": "VPWR", "VGND": net}}
    }

    assert _lvs(tmp_path, request)["power_connectivity"]["status"] == status


_PRE_EXTRACTED = """\
.subckt mylib__inv_1 A VGND VPB VPWR Y
.ends
.subckt analog_ls VPWR AGND
.ends
.subckt mixed_top din bias aout VPWR VGND AGND
X0 din VGND VPWR VPWR mid mylib__inv_1
X1 mid VGND VPWR VPWR dout mylib__inv_1
X2 VPWR AGND analog_ls
M1 aout dout AGND AGND nfet L=0.4U W=1U
M2 aout bias VPWR VPWR pfet L=0.4U W=1U
.ends
"""


@pytest.mark.parametrize(
    "call, status",
    [("Xa VPWR AGND analog_ls", "match"), ("Xa VPWR VGND analog_ls", "mismatch")],
    ids=["right", "wrong-supply"],
)
def test_an_analog_block_with_only_supply_pins_is_compared_not_pruned(
    tmp_path, call, status
):
    """The SPICE side's own cells are outside the library: never graded as
    standard cells, never dropped as filler."""
    request = write_inputs(
        tmp_path,
        spice=".subckt analog_ls VPWR AGND\n.ends\n"
        + SPICE.replace("Xdig", f"{call}\nXdig"),
    )
    (tmp_path / "layout.spice").write_text(_PRE_EXTRACTED)
    request["layout"] = {"netlist": str(tmp_path / "layout.spice"), "top": "mixed_top"}

    report = _lvs(tmp_path, request)

    assert report["status"] == status, report["mismatches"]
    masters = report["power_connectivity"]["power_pins_derivation"]["masters"]
    assert masters == _MASTERS
    assert not any(
        "ANALOG_LS" in m["description"]
        for m in report["mismatches"]
        if m["category"] == "topology.power_only_pruned"
    )


_DECAP_LIBRARY = ".subckt mylib__decap_1 VPWR VGND\n.ends\n"


@pytest.mark.parametrize("cell", ["decap", "mylib__decap_1"])
@pytest.mark.parametrize(
    "supply, status", [("VGND", "match"), ("AGND", "mismatch")], ids=["right", "wrong"]
)
def test_a_supply_only_spice_side_cell_is_compared_not_pruned(
    tmp_path, cell, supply, status
):
    """Unlike ``analog_ls`` above, whose ``AGND`` is not a power pin at all,
    every pin here is one, so only the prune's scope keeps it: ``decap`` is
    not a library cell, which the layout-side filter honours;
    ``mylib__decap_1`` is one the Verilog never instantiates, which the
    reference-side filter does. The layout stays wired to ``VGND``; only the
    SPICE call varies (issue #11260)."""
    stub = f".subckt {cell} VPWR VGND\n.ends\n"
    (tmp_path / "layout.spice").write_text(
        _PRE_EXTRACTED.replace(".subckt analog_ls VPWR AGND", stub[:-1]).replace(
            "X2 VPWR AGND analog_ls", f"Xd VPWR VGND {cell}"
        )
    )
    request = write_inputs(
        tmp_path,
        spice=stub + SPICE.replace("Xdig", f"Xd VPWR {supply} {cell}\nXdig"),
        library=LIBRARY + _DECAP_LIBRARY,
    )
    request["layout"] = {"netlist": str(tmp_path / "layout.spice"), "top": "mixed_top"}

    report = _lvs(tmp_path, request)

    assert report["status"] == status, report["mismatches"]
    masters = report["power_connectivity"]["power_pins_derivation"]["masters"]
    assert masters == _MASTERS
    [pruned] = [
        m for m in report["mismatches"] if m["category"] == "topology.power_only_pruned"
    ]
    assert not re.search(rf"\b{cell.upper()}\b", pruned["description"]), pruned


_HIERARCHICAL = (
    _PRE_EXTRACTED.split(".subckt analog_ls")[0]
    + """\
.subckt buf2 a y VPWR VGND
X0 a VGND VPWR VPWR mid mylib__inv_1
X1 mid VGND VPWR VPWR y mylib__inv_1
.ends
.subckt mixed_top din bias aout VPWR VGND AGND
Xb din dout VPWR VGND buf2
M1 aout dout AGND AGND nfet L=0.4U W=1U
M2 aout bias VPWR VPWR pfet L=0.4U W=1U
.ends
"""
)


def test_a_module_the_layout_keeps_is_compared_hierarchically(tmp_path):
    request = write_inputs(tmp_path)
    (tmp_path / "layout.spice").write_text(_HIERARCHICAL)
    request["layout"] = {"netlist": str(tmp_path / "layout.spice"), "top": "mixed_top"}

    report = _lvs(tmp_path, request)

    assert report["status"] == "match", report["mismatches"]
    assert "topology.flattened" not in _categories(report)


def test_modules_may_span_files_and_instantiate_each_other(tmp_path):
    request = write_inputs(
        tmp_path,
        verilog="module buf2(a, y);\n  input a;\n  output y;\n  wire mid;\n"
        "  stage u0 (.i(a), .o(mid));\n  stage u1 (.i(mid), .o(y));\n"
        "  mylib__tap_1 t0 ();\n  mylib__fill_1 f0 ();\nendmodule\n",
    )
    (tmp_path / "stage.v").write_text(
        "module stage(i, o);\n  input i;\n  output o;\n"
        "  mylib__inv_1 g (.A(i), .Y(o));\nendmodule\n"
    )
    request["reference"]["gate_level_verilog"].append(str(tmp_path / "stage.v"))

    report = _lvs(tmp_path, request)

    assert report["status"] == "match", report["mismatches"]
    assert [list(v["modules"]) for v in report["environment"]["reference_verilog"]] == [
        ["BUF2"],
        ["STAGE"],
    ]


_SPARE = "module spare(a);\n  input a;\n  mylib__inv_1 u0 (.A(a), .Y());\nendmodule\n"


@pytest.mark.parametrize(
    "spice, verilog, message",
    [
        pytest.param(
            SPICE.replace("Xdig din dout buf2\n", ""),
            VERILOG,
            "never instantiated",
            id="module-never-instantiated",
        ),
        pytest.param(
            SPICE, VERILOG + _SPARE, "SPARE are never instantiated", id="spare-module"
        ),
        pytest.param(
            SPICE.replace("Xdig din dout", "Xdig din VPWR dout"),
            VERILOG,
            r"BUF2\(A Y\)",
            id="x-card-arity",
        ),
        pytest.param(
            ".subckt mylib__inv_1 A Y\n.ends\n" + SPICE,
            VERILOG,
            "hand-written stub",
            id="hand-written-stub",
        ),
        pytest.param(
            SPICE.replace("Xdig", "Xt din spare mylib__inv_1\nXdig"),
            VERILOG,
            "cannot share one definition",
            id="spice-calls-a-library-cell",
        ),
        pytest.param(
            SPICE.replace("Xdig", "Xt VPWR VGND mylib__tap_1\nXdig"),
            VERILOG,
            "signal-only stub",
            id="spice-calls-a-tap-cell",
        ),
        pytest.param(
            SPICE, VERILOG + VERILOG, "declared more than once", id="duplicate-module"
        ),
        pytest.param(SPICE, "module buf2(a, y);\n", "could not convert", id="bad-v"),
    ],
)
def test_parts_that_do_not_fit_together_are_errors(tmp_path, spice, verilog, message):
    request = write_inputs(tmp_path, spice=spice, verilog=verilog)

    with pytest.raises(LvsError, match=message):
        _lvs(tmp_path, request)


@pytest.mark.parametrize(
    "section, change, message",
    [
        ("reference", {"form": "gate-level-verilog"}, "is itself the Verilog"),
        ("reference", {"gate_level_verilog": []}, "non-empty list"),
        ("reference", {"gate_level_verilog": ["absent.v"]}, "not found"),
        ("reference", {"gate_level_verilog": ["buf2.v", "buf2.v"]}, "twice"),
        ("reference", {"pin_order_files": None}, "needs reference.library"),
        ("reference", {"top": "buf2"}, "is a reference.gate_level_verilog module"),
        ("layout", {"deck": "asap7"}, "FinFET"),
        ("", {"engine": "netgen"}, "engine 'klayout' only"),
        ("", {"engine": "klayout-runset"}, "engine 'klayout' only"),
    ],
)
def test_unsupported_requests_are_errors(tmp_path, section, change, message):
    request = write_inputs(tmp_path)
    (request[section] if section else request).update(change)

    with pytest.raises(LvsError, match=message):
        _lvs(tmp_path, request)


def test_top_level_pin_anchoring_can_be_turned_off(tmp_path):
    """On by default for a composite reference, as for a gate-level one (the
    match case above sees its disclosure)."""
    request = write_inputs(tmp_path)
    request["options"] = {"anchor_top_level_pins": False}

    report = _lvs(tmp_path, request)

    assert report["status"] == "match", report["mismatches"]
    assert "topology.top_level_pins_anchored" not in _categories(report)


def test_single_form_spice_reference_is_unchanged(tmp_path):
    """Without the new field the report carries none of the composite keys."""
    request = write_inputs(tmp_path)
    del request["reference"]["gate_level_verilog"]
    (tmp_path / "top.spice").write_text(
        LIBRARY
        + SPICE.replace(
            "Xdig din dout buf2",
            "X0 din VGND VPWR VPWR mid mylib__inv_1\n"
            "X1 mid VGND VPWR VPWR dout mylib__inv_1",
        )
    )

    report = _lvs(tmp_path, request)

    assert "reference_verilog" not in report["environment"]
    assert "reference_conversion" not in report
    assert report["power_connectivity"]["status"] == "unchecked"


# --------------------------------------------------------------------------- #
# Replay and batch
# --------------------------------------------------------------------------- #


def _committed(root: Path) -> dict:
    """The fixture as a git checkout with a relative-path request."""
    request = write_inputs(root)
    request["layout"]["file"] = "mixed.gds"
    request["reference"].update(
        netlist="top.spice",
        gate_level_verilog=["buf2.v"],
        pin_order_files=["mylib.spice"],
    )
    _save(root, request)
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "inputs")
    return request


def test_check_and_rerun_detect_a_changed_verilog_file(tmp_path, monkeypatch):
    _committed(tmp_path)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "report.json").write_text(json.dumps(run_lvs("request.json")))

    assert check_lvs_report("report.json")["status"] == "match"
    assert rerun_lvs_report("report.json")["status"] == "match"

    (tmp_path / "buf2.v").write_text(VERILOG + "// edited\n")

    for verify in (check_lvs_report, rerun_lvs_report):
        result = verify("report.json")
        assert result["status"] == "drifted"
        assert "reference_verilog" in json.dumps(result)


def test_rerun_resolves_composite_inputs_after_moving_checkout(tmp_path, monkeypatch):
    checkout = tmp_path / "original"
    request = _committed(checkout)
    request["portable_paths"] = True
    report = run_lvs(_save(checkout, request))
    conversion = report["reference_conversion"]
    assert conversion["gate_level_verilog"] == [{"path": "buf2.v", "scope": "repo"}]
    assert conversion["pin_order_files"] == [{"path": "mylib.spice", "scope": "repo"}]
    (checkout / "report.json").write_text(json.dumps(report))

    moved = checkout.rename(tmp_path / "moved")
    monkeypatch.chdir(tmp_path)
    assert rerun_lvs_report(str(moved / "report.json"))["status"] == "match"


def _cli(capsys, *extra: str) -> tuple[int, dict]:
    rc = main(["lvs", "request.json", "--format", "json", *extra])
    captured = capsys.readouterr()
    return rc, json.loads(captured.out if rc != 1 else captured.err)


def test_batch_report_matches_local(tmp_path, monkeypatch, capsys, fake):
    root = tmp_path / "composite"
    _committed(root)
    monkeypatch.chdir(root)

    local_rc, local = _cli(capsys)
    batch_rc, batch = _cli(capsys, "--backend", "batch")

    assert (local_rc, batch_rc) == (0, 0), batch
    assert batch["environment"].pop("remote")["state"] == "done"
    assert batch == local
    (root / "report.json").write_text(json.dumps(batch))
    assert rerun_lvs_report("report.json")["status"] == "match"


def test_batch_refuses_a_report_of_different_verilog(
    tmp_path, monkeypatch, capsys, fake
):
    root = tmp_path / "composite"
    _committed(root)
    monkeypatch.chdir(root)
    execute = fake._execute

    def _tampered() -> None:
        execute()
        report = json.loads(fake.outputs["report.json"])
        report["environment"]["reference_verilog"][0]["sha256"] = "0" * 64
        fake.outputs["report.json"] = json.dumps(report)

    fake._execute = _tampered

    rc, error = _cli(capsys, "--backend", "batch")

    assert rc == 1
    assert error["error"]["code"] == lb.BATCH_REPORT_INPUT_MISMATCH_CODE


def test_batch_refuses_a_spice_top_with_includes(
    tmp_path,
    monkeypatch,
    capsys,
    fake,
):
    root = tmp_path / "composite"
    _committed(root)
    monkeypatch.chdir(root)
    (root / "cells.spice").write_text(".subckt unused x\n.ends\n")
    (root / "top.spice").write_text(".include cells.spice\n" + SPICE)

    rc, error = _cli(capsys, "--backend", "batch")

    assert rc == 1
    assert "self-contained composite" in error["error"]["message"]
    assert fake.calls == []


def test_escaped_module_names_are_reported_as_declared(tmp_path):
    path = tmp_path / "escaped.v"
    path.write_text("module \\$paramod\\buf2 (a);\n  input a;\nendmodule\n")

    _, sources = _read_verilog_files([str(path)])

    assert sources[0]["names"] == ["$paramod\\buf2"]
