"""The rerun a hierarchical `model_set` finding names (issue #9443).

A hierarchical schematic reference produces a `model_set` finding from
representation alone, so `klt pex` reports `not_checked` and says how to
take the hierarchy out of the comparison. That advice has to be a command
the run's own shape accepts:

* **A definition behind the DUT's own `.include`.** The model counts read
  through it, so the hierarchy is named there too; `--flatten-schematic`
  reads the DUT file only, so the advice is to move the definition first.
* **Two or more `--top` values.** `--flatten-schematic` is refused there
  (`pex_multi_top_unsupported`), so the advice names reruns that are not.

Real extraction, mocked simulation legs. Split out of
`test_pex_gf180mcu_nvt.py`, which is near its 500-line ceiling.
"""

# ruff: noqa: F811  (imported pytest fixture is used as a test argument)

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools.pex import PexError, run_pex
from klayout_tools.pex_model_mismatch import (
    _compare_device_models,
    _model_mismatch,
    _qualify_model_comparability,
)
from klayout_tools.pex_netlist_text import _called_local_subckts
from test_extract import _write_gds
from test_pex import (
    _install_two_call_fake_run_sim,
    _write_hierarchical_dut,
    _write_request,
    _write_testbench,
    resistor_layout,  # noqa: F401  (pytest fixture)
)
from test_pex_multi_top import _make_two_top_resistor_layout, _two_top_request

_INCLUDED = (
    "that file reaches HALF only through an `.include`: move that definition "
    "into the DUT file, then re-run with `--flatten-schematic`"
)
_MULTI_TOP = (
    "`--flatten-schematic` is refused with two or more `--top` values "
    "(`pex_multi_top_unsupported`)"
)


def _split_hierarchical_dut(tmp_path: Path) -> Path:
    """`_write_hierarchical_dut`'s circuit with only the `HALF` definition
    moved into a file the DUT `.include`s."""
    dut = _write_hierarchical_dut(tmp_path / "schematic_dut.spice")
    definition, top = dut.read_text().split(".SUBCKT RES")
    (tmp_path / "half.spice").write_text(definition)
    dut.write_text('.include "half.spice"\n.SUBCKT RES' + top)
    return dut


def test_called_local_subckts_names_each_called_definition_once():
    text = (
        ".SUBCKT HALF A B\nR1 A B 1\n.ENDS\n"
        ".subckt Unused A B\nR1 A B 1\n.ends\n"
        ".SUBCKT RES RA RB\nX1 RA M half\nX2 M RB HALF\nX3 RA RB pdk_leaf\n.ENDS\n"
    )

    assert _called_local_subckts(text) == ["HALF"]
    assert _called_local_subckts("X1 a b pdk_leaf\n") == []


def test_hierarchy_behind_a_dut_include_is_named_with_a_rerun_that_works(
    tmp_path, resistor_layout, monkeypatch
):
    """The split-file control: same circuit, same finding, same grade as the
    one-file DUT, and the hierarchy is still named. `--flatten-schematic`
    alone cannot remove it, so the advice is to move the definition first,
    and following it passes."""
    dut = _split_hierarchical_dut(tmp_path)
    testbench = _write_testbench(tmp_path / "testbench.spice", dut)
    request = str(_write_request(tmp_path / "request.json", testbench))
    _install_two_call_fake_run_sim(monkeypatch)

    def run(name: str, **extra):
        return run_pex(
            resistor_layout,
            [request],
            "sky130",
            artifacts_dir=str(tmp_path / name),
            **extra,
        )

    raw = run("raw")

    assert raw["model_mismatch"]["reference_only"] == ["HALF"]
    assert [row["status"] for row in raw["delta"]] == ["pass"]
    assert raw["status"] == "not_checked"
    (warning,) = raw["warnings"]
    assert "The reference netlist is hierarchical" in warning
    assert _INCLUDED in warning
    detail = raw["model_mismatch"]["detail"]
    assert "hierarchy-representation artifact" in detail
    assert _INCLUDED in detail
    assert "electrically unrelated" not in detail

    flag_only = run("flag-only", flatten_schematic=True)

    assert flag_only["schematic_flatten"]["external_subckts"] == ["HALF"]
    assert flag_only["status"] == "not_checked"
    assert flag_only["warnings"] == raw["warnings"]
    assert _INCLUDED in flag_only["model_mismatch"]["detail"]

    _write_hierarchical_dut(dut)
    moved = run("moved", flatten_schematic=True)

    assert moved["model_mismatch"] is None
    assert moved["status"] == "pass"
    assert "warnings" not in moved


def test_hierarchical_multi_top_run_names_a_rerun_the_mode_accepts(
    tmp_path, monkeypatch
):
    """Two tops, the second one's resistor moved into a local `LEAF`. The
    warning keeps the hierarchy explanation, says `--flatten-schematic` is
    refused here instead of recommending it, and the first rerun it names
    (leaf devices directly under each top) passes."""
    layout = _write_gds(_make_two_top_resistor_layout(), tmp_path / "two_tops.gds")
    request = str(_two_top_request(tmp_path))
    dut = tmp_path / "schematic_dut.spice"
    flat_text = dut.read_text()
    dut.write_text(
        ".SUBCKT LEAF A B\nR2 A B 289.2\n.ENDS LEAF\n"
        + flat_text.replace("R2 RC RD 289.2", "X2 RC RD LEAF")
    )
    _install_two_call_fake_run_sim(monkeypatch)

    def run(name: str, **extra):
        return run_pex(
            layout,
            [request],
            "sky130",
            top=["RESA", "RESB"],
            artifacts_dir=str(tmp_path / name),
            **extra,
        )

    report = run("hierarchical")

    assert len(report["tops"]) == 2
    assert report["model_mismatch"]["reference_only"] == ["LEAF"]
    assert [row["status"] for row in report["delta"]] == ["pass"]
    assert report["status"] == "not_checked"
    (warning,) = report["warnings"]
    assert "The reference netlist is hierarchical" in warning
    for text in (warning, report["model_mismatch"]["detail"]):
        assert _MULTI_TOP in text
        assert "instantiate their leaf devices directly" in text
        assert "its own single-`--top` run with `--flatten-schematic`" in text
        assert "re-run with `--flatten-schematic`" not in text

    with pytest.raises(PexError) as refused:
        run("refused", flatten_schematic=True)
    assert refused.value.code == "pex_multi_top_unsupported"

    dut.write_text(flat_text)
    rerun = run("leaf-devices")

    assert rerun["model_mismatch"] is None
    assert rerun["status"] == "pass"
    assert "warnings" not in rerun


@pytest.mark.parametrize("multi_top", [False, True])
def test_warning_and_detail_agree_for_each_representation_and_mode(tmp_path, multi_top):
    """Both texts come from one reading of the reference: the one-file DUT
    names no include, the split one names `HALF`, and only a multi-top run
    is told the flag is refused."""
    extracted = tmp_path / "extracted.spice"
    extracted.write_text(".SUBCKT RES RA RB\nR0 RA RB 289.2\n.ENDS RES\n")
    one_file = _write_hierarchical_dut(tmp_path / "one_file.spice")
    split = _split_hierarchical_dut(tmp_path)

    for reference, behind_include in ((one_file, False), (split, True)):
        mismatch, rerun = _compare_device_models(
            reference_netlist=str(reference),
            extracted_netlist=str(extracted),
            multi_top=multi_top,
        )
        _, (warning,) = _qualify_model_comparability("pass", mismatch, 1, rerun)
        for text in (mismatch["detail"], warning):
            assert ("only through an `.include`" in text) is behind_include
            assert (_MULTI_TOP in text) is multi_top
            assert ("re-run with `--flatten-schematic`" in text) is not multi_top


def test_model_mismatch_is_none_without_a_reference(tmp_path):
    extracted = tmp_path / "extracted.spice"
    extracted.write_text(".SUBCKT T a b\nX1 a b b some_model\n.ENDS\n")

    assert (
        _model_mismatch(reference_netlist="", extracted_netlist=str(extracted)) is None
    )


@pytest.mark.parametrize(
    ("model", "internal"),
    [
        ("sky130_fd_pr__nfet_01v8", "sky130_fd_pr__nfet_01v8__model"),
        ("nfet_03v3", "nfet_03v3"),
        ("custom_device", "custom_impl"),
    ],
)
def test_model_include_counts_device_calls_once(tmp_path, model, internal):
    # An included model library can also declare private helper cells.
    # Neither their cards nor an unused library device belongs to the DUT.
    (tmp_path / "models.spice").write_text(
        f".subckt {model.upper()} d g s b\nM0 d g s b {internal}\n"
        "X0 d g s b impl\n.ends\n"
        ".subckt impl d g s b\nM0 d g s b helper_model\n.ends\n"
        ".subckt unused d g s b\nM0 d g s b unused_model\n.ends\n"
    )
    reference = tmp_path / "ref.spice"
    extracted = tmp_path / "ext.spice"
    call = f"X1 d g s b {model}\n"
    reference.write_text(
        '.include "models.spice"\n.subckt TOP d g s b\n' + call + ".ends\n"
    )
    extracted.write_text(".subckt TOP d g s b\n" + call + ".ends\n")

    def compare():
        return _model_mismatch(
            reference_netlist=str(reference), extracted_netlist=str(extracted)
        )

    assert compare() is None

    extracted.write_text(
        ".subckt TOP d g s b\n" + call + call.replace("X1", "X2") + ".ends\n"
    )
    mismatch = compare()
    assert mismatch["kind"] == "count_only"
    assert mismatch["counts"] == {"reference": {model: 1}, "extracted": {model: 2}}
    assert "--flatten-schematic" not in mismatch["detail"]


def test_included_pdk_resistor_does_not_hide_a_real_hierarchy(
    tmp_path, resistor_layout, monkeypatch
):
    model = "sky130_fd_pr__res_high_po_0p35"
    (tmp_path / "models.spice").write_text(
        f".subckt {model} a b sub\nX0 a b sub sky130_fd_pr__res_high_po\n.ends\n"
    )
    dut = tmp_path / "dut.spice"
    testbench = _write_testbench(tmp_path / "tb.spice", dut)
    request = str(_write_request(tmp_path / "request.json", testbench))
    _install_two_call_fake_run_sim(monkeypatch)
    (tmp_path / "half.spice").write_text(
        f".subckt HALF a b sub\nX0 a b sub {model}\n.ends\n"
    )
    for cell in (model, "HALF"):
        dut.write_text(
            '.include "models.spice"\n.include "half.spice"\n'
            f".subckt RES RA RB\nX1 RA RB 0 {cell}\n.ends\n"
        )
        report = run_pex(
            resistor_layout, [request], "sky130", artifacts_dir=str(tmp_path / cell)
        )
        mismatch = report["model_mismatch"]
        assert report["status"] == "not_checked"
        assert set(mismatch["reference_only"]) == (
            {model} if cell == model else {model, "HALF"}
        )
        for message in (report["warnings"][0], mismatch["detail"]):
            assert f"reaches {model}" not in message
            assert ("--flatten-schematic" in message) == (cell == "HALF")
            if cell == "HALF":
                assert _INCLUDED in message


def test_text_warning_escapes_control_characters(
    tmp_path, resistor_layout, monkeypatch, capsys
):
    from klayout_tools.cli.pex_text import _print_text

    dut = tmp_path / "dut.spice"
    model = "model\x07name"
    dut.write_text(f".subckt RES RA RB\nX1 RA RB {model}\n.ends\n")
    testbench = _write_testbench(tmp_path / "tb.spice", dut)
    request = str(_write_request(tmp_path / "request.json", testbench))
    _install_two_call_fake_run_sim(monkeypatch)
    report = run_pex(
        resistor_layout, [request], "sky130", artifacts_dir=str(tmp_path / "art")
    )

    assert model in report["warnings"][0]
    _print_text(report)
    warning = next(
        line
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("warning:")
    )
    assert model not in warning
    assert r"model\x07name" in warning


def test_include_only_dut_selects_its_top_from_a_library(tmp_path):
    model = "nfet_03v3"
    top = f".subckt TOP d g s b\nX1 d g s b {model}\n.ends\n"
    (tmp_path / "cells.spice").write_text(
        f".subckt {model} d g s b\nM1 d g s b inner\n.ends\n"
        ".subckt spare a b\nD1 a b spare_diode\n.ends\n" + top
    )
    ref = tmp_path / "ref.spice"
    ext = tmp_path / "ext.spice"
    ref.write_text('.include "cells.spice"\n')
    ext.write_text(top)
    assert (
        _model_mismatch(reference_netlist=str(ref), extracted_netlist=str(ext)) is None
    )

    ref.write_text('.include "cells.spice"\nR1 a b 1k\n')
    ext.write_text("R1 a b 1k\n")
    assert (
        _model_mismatch(reference_netlist=str(ref), extracted_netlist=str(ext)) is None
    )


def test_multi_top_counts_an_included_second_top(tmp_path):
    first = ".subckt A d g s b\nM1 d g s b nfet_a\n.ends A\n"
    second = ".subckt B d g s b\nM2 d g s b nfet_b\n.ends B\n"
    (tmp_path / "second.spice").write_text(second)
    ref, ext = tmp_path / "ref.spice", tmp_path / "ext.spice"
    ref.write_text(first + '.include "second.spice"\n')
    ext.write_text(first + second)
    assert (
        _model_mismatch(
            reference_netlist=str(ref), extracted_netlist=str(ext), multi_top=True
        )
        is None
    )
