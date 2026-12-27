"""`klt pex` model comparability on a gf180mcu native-Vt layout (issue #9443).

Two contracts, on one real extraction with mocked simulation legs:

* **The native binding holds at the PEX entry point.** A two-finger NMOS
  under NAT (5/0) inside Dualgate (55/0), beside an ordinary unmarked NMOS,
  writes `nfet_06v0_nvt` twice and `nfet_03v3` once in both extracted
  netlists (parasitic and `--device-only-leg`) under `--pdk gf180mcuD`.
* **A `model_set` mismatch qualifies a passing aggregate.** Clearing both
  markers with the schematic reference held fixed binds every device to
  `nfet_03v3`. Every measurement still passes, so the run used to report
  `pass`; it now reports `not_checked` (exit 4) with a run-level
  `warnings[]` entry, and keeps its rows, `delta[]` and `coverage`.

Split out of `test_pex.py`, whose size ceiling (`file-size-baseline.json`)
forbids growing it.
"""

# ruff: noqa: F811  (imported pytest fixture is used as a test argument)

from __future__ import annotations

import json
import os
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import klayout.db as kdb
import pytest

from klayout_tools import pex_asap7
from klayout_tools.cli import main
from klayout_tools.extract import run_extract
from klayout_tools.pex import run_pex
from klayout_tools.pex_model_mismatch import _qualify_model_comparability
from test_extract import _draw_gf180mcu_nmos, _make_pdk_install, _write_gds
from test_extract_gf180mcu_nvt import DUALGATE, NAT, _split_gate_layout
from test_pex import (
    _install_two_call_fake_run_sim,
    _measurement,
    _write_harness,
    _write_hierarchical_dut,
    _write_request,
    _write_testbench,
    resistor_layout,  # noqa: F401  (pytest fixture)
)
from test_pex_multi_top import _make_two_top_resistor_layout, _two_top_request

NATIVE = "nfet_06v0_nvt"
DEFAULT = "nfet_03v3"
_SIDES = ["schematic", "extracted", "device-only"]


def _mixed_layout(tmp_path: Path, name: str, *, markers: bool) -> str:
    """Two NMOS fingers on one Comp strip with NAT inside Dualgate over both
    gates, plus one ordinary NMOS outside both boxes. ``markers=False``
    clears NAT and Dualgate and leaves every other shape as drawn."""
    layout = _split_gate_layout(kdb.Box(-250, -250, 5250, 1250))
    top = layout.top_cell()
    _draw_gf180mcu_nmos(top, layout, 8000, "S3", "D3")
    if not markers:
        for marker in (NAT, DUALGATE):
            top.shapes(layout.layer(*marker)).clear()
    return _write_gds(layout, tmp_path / f"{name}.gds")


@pytest.fixture
def bench(tmp_path):
    """Both layouts, the PDK options, and one testbench request whose DUT is
    the marked layout's own extraction: the schematic reference both runs
    are compared against."""
    pdk = {
        "top": "TOP",
        "pdk_variant": "gf180mcuD",
        "pdk_root": _make_pdk_install(tmp_path, "gf180mcuD"),
    }
    marked = _mixed_layout(tmp_path, "marked", markers=True)
    reference = run_extract(
        marked, "gf180mcu", output=str(tmp_path / "reference.spice"), **pdk
    )["netlist_path"]
    header = next(
        line
        for line in Path(reference).read_text().splitlines()
        if line.startswith(".SUBCKT TOP ")
    )
    testbench = tmp_path / "testbench.spice"
    testbench.write_text(
        f'.include "{reference}"\nXdut {" ".join(header.split()[2:])} TOP\n'
    )
    return SimpleNamespace(
        pdk=pdk,
        marked=marked,
        unmarked=_mixed_layout(tmp_path, "unmarked", markers=False),
        reference=reference,
        request=str(_write_request(tmp_path / "request.json", testbench, node="D")),
        tmp=tmp_path,
    )


def _fake_sim(monkeypatch, *, extracted_status: str = "pass") -> list[str]:
    """A `run_sim` stub answering every leg with one passing corner (the
    extracted leg's measurement carries ``extracted_status``), and a submit
    with a job id. Returns the sides called, in call order."""
    import klayout_tools.pex as pex_module

    sides: list[str] = []

    def _run_sim(_request_path, **kwargs):
        side = os.path.basename(kwargs["artifacts_dir"])
        sides.append(side)
        if kwargs.get("submit_only"):
            return {"status": "submitted", "job_id": f"job-{side}", "unit_count": 1}
        status = extracted_status if side == "extracted" else "pass"
        return {
            "corners": [
                {
                    "corner_id": "tt/1.800V/27C",
                    "measurements": [_measurement(1.4, status)],
                }
            ],
            "corner_count": 1,
            "measurements": [{"name": "vout"}],
        }

    monkeypatch.setattr(pex_module, "run_sim", _run_sim)
    return sides


def _run(bench, layout: str, name: str, **extra):
    return run_pex(
        layout,
        extra.pop("testbenches", [bench.request]),
        "gf180mcu",
        output=str(bench.tmp / f"{name}.spice"),
        artifacts_dir=str(bench.tmp / f"{name}-art"),
        **bench.pdk,
        **extra,
    )


def _leg_models(bench, name: str) -> list[dict[str, int]]:
    """Per-model device-card counts of the parasitic and the device-only
    netlist a ``_run(..., name, device_only_leg=True)`` wrote, read off the
    cards' own model token."""
    counts = []
    for suffix in (".spice", ".device-only.spice"):
        cards = [
            line.split()
            for line in (bench.tmp / f"{name}{suffix}").read_text().splitlines()
            if line[:1] in ("M", "X")
        ]
        counts.append(dict(Counter(card[5] for card in cards)))
    return counts


def _assert_model_set_warning(report) -> str:
    (warning,) = report["warnings"]
    assert '`model_mismatch` (`kind: "model_set"`)' in warning
    assert f"only in the reference netlist: {NATIVE}" in warning
    assert "`delta[]` is not established as a parasitic comparison" in warning
    assert "--flatten-schematic" not in warning
    return warning


def test_marked_layout_binds_native_and_default_models_on_both_extracted_legs(
    bench, monkeypatch
):
    sides = _fake_sim(monkeypatch)

    report = _run(bench, bench.marked, "marked-pex", device_only_leg=True)

    assert sides == _SIDES
    assert _leg_models(bench, "marked-pex") == [{NATIVE: 2, DEFAULT: 1}] * 2
    assert report["device_card_count"] == 3
    assert report["device_cards_match"] is True
    # The reference agrees with both legs, so the measurements grade the run.
    assert report["model_mismatch"] is None
    assert report["status"] == "pass"
    assert "warnings" not in report


def test_unmarked_layout_is_not_checked_with_a_model_set_warning(bench, monkeypatch):
    _fake_sim(monkeypatch)
    marked = _run(bench, bench.marked, "marked-pex", device_only_leg=True)
    sides = _fake_sim(monkeypatch)

    report = _run(bench, bench.unmarked, "unmarked-pex", device_only_leg=True)

    assert sides == _SIDES
    assert _leg_models(bench, "unmarked-pex") == [{DEFAULT: 3}] * 2
    assert report["device_cards_match"] is True
    mismatch = report["model_mismatch"]
    assert mismatch["kind"] == "model_set"
    assert mismatch["reference_only"] == [NATIVE]
    assert mismatch["extracted_only"] == []
    assert mismatch["counts"] == {
        "reference": {DEFAULT: 1, NATIVE: 2},
        "extracted": {DEFAULT: 3},
    }

    assert report["status"] == "not_checked"
    warning = _assert_model_set_warning(report)
    assert "`status` is `not_checked` (exit 4) rather than `pass`" in warning

    # The measurement evidence is the passing run's, row for row.
    assert (report["passed"], report["failed"], report["errored"]) == (1, 0, 0)
    assert [row["status"] for row in report["delta"]] == ["pass"]
    assert "device_only_value" in report["delta"][0]
    assert report["delta"] == marked["delta"]
    assert report["coverage"] == marked["coverage"]
    assert report["coverage"]["nothing_checked"] is False


@pytest.mark.parametrize("fmt", ["json", "text"])
def test_cli_unmarked_layout_exits_4_and_shows_the_warning(
    bench, monkeypatch, capsys, fmt
):
    _fake_sim(monkeypatch)
    envelope = bench.tmp / "envelope.json"

    exit_code = main(
        [
            "pex",
            bench.unmarked,
            bench.request,
            "--deck",
            "gf180mcu",
            "--pdk",
            bench.pdk["pdk_variant"],
            "--pdk-root",
            bench.pdk["pdk_root"],
            "--top",
            "TOP",
            "--device-only-leg",
            "-o",
            str(bench.tmp / "cli.spice"),
            "--outdir",
            str(bench.tmp / "cli-art"),
            "--envelope-out",
            str(envelope),
            "--format",
            fmt,
        ]
    )

    assert exit_code == 4
    out = capsys.readouterr().out
    written = json.loads(envelope.read_text())
    assert written["status"] == "not_checked"
    warning = _assert_model_set_warning(written)
    if fmt == "json":
        assert json.loads(out) == written
    else:
        assert "status: not_checked\n" in out
        assert f"warning: {warning}\n" in out


@pytest.mark.parametrize("measured", ["fail", "error"])
def test_measurement_failure_or_error_keeps_its_grade(bench, monkeypatch, measured):
    _fake_sim(monkeypatch, extracted_status=measured)

    report = _run(bench, bench.unmarked, "graded")

    assert report["status"] == measured
    warning = _assert_model_set_warning(report)
    assert f"`status` keeps its measurement grade (`{measured}`)" in warning


def test_measure_command_run_is_qualified_the_same_way(bench):
    report = _run(
        bench,
        bench.unmarked,
        "command",
        testbenches=[],
        measure_command=_write_harness(bench.tmp),
        reference_netlist=bench.reference,
        device_only_leg=True,
    )

    assert report["measurement"]["mode"] == "command"
    assert [row["status"] for row in report["delta"]] == ["pass", "pass"]
    assert report["status"] == "not_checked"
    _assert_model_set_warning(report)


def test_collected_attach_run_is_qualified_and_submit_only_is_not(bench, monkeypatch):
    _fake_sim(monkeypatch)
    legs = {"backend": "batch", "device_only_leg": True}

    submitted = _run(bench, bench.unmarked, "async", submit_only=True, **legs)

    assert submitted["status"] == "submitted"
    assert submitted["leg_count"] == 3
    assert "warnings" not in submitted

    report = _run(
        bench, bench.unmarked, "async", attach=submitted["manifest_path"], **legs
    )

    assert [row["status"] for row in report["delta"]] == ["pass"]
    assert report["status"] == "not_checked"
    _assert_model_set_warning(report)


def test_extract_only_reference_stays_not_checked_without_a_warning(bench):
    report = _run(
        bench,
        bench.unmarked,
        "extract-only",
        testbenches=[],
        extract_only=True,
        reference_netlist=bench.reference,
    )

    assert report["model_mismatch"]["kind"] == "model_set"
    assert report["delta"] == []
    assert report["status"] == "not_checked"
    assert "warnings" not in report


def test_count_only_difference_keeps_the_measurement_grade(bench, monkeypatch):
    """One native finger missing from the reference: the same model set, a
    different instance count (the finger/multiplier shape)."""
    cards = Path(bench.reference).read_text().splitlines(keepends=True)
    native = [index for index, line in enumerate(cards) if f" {NATIVE} " in line]
    del cards[native[-1]]
    Path(bench.reference).write_text("".join(cards))
    _fake_sim(monkeypatch)

    report = _run(bench, bench.marked, "count-only")

    assert report["model_mismatch"]["kind"] == "count_only"
    assert report["status"] == "pass"
    assert "warnings" not in report


def test_gf180_included_device_models_preserve_pass_and_real_flavour_mismatch(
    bench, monkeypatch
):
    _fake_sim(monkeypatch)
    library = bench.tmp / "models.spice"
    library.write_text(
        "".join(
            f".subckt {model} d g s b\nM0 d g s b {model}\n.ends\n"
            for model in (NATIVE, DEFAULT)
        )
    )
    dut = Path(bench.reference)
    dut.write_text(f'.include "{library}"\n' + dut.read_text())

    matched = _run(bench, bench.marked, "library-match")
    assert matched["status"] == "pass"
    assert matched["model_mismatch"] is None
    assert "warnings" not in matched

    mismatch = _run(bench, bench.unmarked, "library-mismatch")
    assert mismatch["status"] == "not_checked"
    assert mismatch["model_mismatch"]["counts"]["reference"] == {NATIVE: 2, DEFAULT: 1}
    assert "--flatten-schematic" not in mismatch["model_mismatch"]["detail"]
    _assert_model_set_warning(mismatch)


def test_model_warning_is_appended_after_existing_run_warnings(bench, monkeypatch):
    monkeypatch.setattr(pex_asap7, "fidelity_warnings_for_deck", lambda _deck: ["deck"])
    _fake_sim(monkeypatch)

    report = _run(bench, bench.unmarked, "appended")

    assert report["warnings"][0] == "deck"
    assert len(report["warnings"]) == 2
    assert '`model_mismatch` (`kind: "model_set"`)' in report["warnings"][1]


def test_hierarchical_reference_is_not_checked_until_flattened(
    tmp_path, resistor_layout, monkeypatch
):
    """A hierarchy-shaped `model_set` finding is inconclusive, so it cannot
    pass either: the warning names the artifact and `--flatten-schematic`,
    and the flattened rerun, whose model sets match, passes."""
    dut = _write_hierarchical_dut(tmp_path / "schematic_dut.spice")
    testbench = _write_testbench(tmp_path / "testbench.spice", dut)
    request = str(_write_request(tmp_path / "request.json", testbench))
    _install_two_call_fake_run_sim(monkeypatch)

    raw = run_pex(
        resistor_layout, [request], "sky130", artifacts_dir=str(tmp_path / "a")
    )

    assert raw["model_mismatch"]["reference_only"] == ["HALF"]
    assert [row["status"] for row in raw["delta"]] == ["pass"]
    assert raw["status"] == "not_checked"
    (warning,) = raw["warnings"]
    assert "The reference netlist is hierarchical" in warning
    assert "re-run with `--flatten-schematic`" in warning

    flat = run_pex(
        resistor_layout,
        [request],
        "sky130",
        artifacts_dir=str(tmp_path / "b"),
        flatten_schematic=True,
    )

    assert flat["model_mismatch"] is None
    assert flat["status"] == "pass"
    assert "warnings" not in flat


def test_multi_top_run_is_qualified_the_same_way(tmp_path, monkeypatch):
    """Two tops, one reference file: a device only the schematic's second
    top instantiates is a `model_set` finding against the combined netlist."""
    layout = _write_gds(_make_two_top_resistor_layout(), tmp_path / "two_tops.gds")
    request = str(_two_top_request(tmp_path))
    dut = tmp_path / "schematic_dut.spice"
    dut.write_text(
        dut.read_text().replace(".ENDS RESB", "Xm1 RC RD RD hv_only\n.ENDS RESB")
    )
    _install_two_call_fake_run_sim(monkeypatch)

    report = run_pex(
        layout,
        [request],
        "sky130",
        top=["RESA", "RESB"],
        artifacts_dir=str(tmp_path / "art"),
    )

    assert len(report["tops"]) == 2
    assert report["model_mismatch"]["reference_only"] == ["hv_only"]
    assert [row["status"] for row in report["delta"]] == ["pass"]
    assert report["status"] == "not_checked"
    assert "only in the reference netlist: hv_only" in report["warnings"][0]
    # Flat reference: no hierarchy clause, so no rerun is named. The
    # hierarchical two-top case is in test_pex_model_hierarchy_guidance.py.
    assert "--flatten-schematic" not in report["warnings"][0]


_MODEL_SET = {
    "kind": "model_set",
    "reference_only": ["ref_model"],
    "extracted_only": ["ext_model"],
}


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        ("pass", "not_checked"),
        ("pass_partial", "not_checked"),
        ("not_checked", "not_checked"),
        ("fail", "fail"),
        ("error", "error"),
    ],
)
def test_qualify_only_replaces_a_status_no_measurement_failed_or_errored(
    status, expected
):
    qualified, (warning,) = _qualify_model_comparability(
        status, _MODEL_SET, delta_rows=1
    )

    assert qualified == expected
    assert "only in the reference netlist: ref_model" in warning
    assert "only in the extracted netlist: ext_model" in warning
    assert "--flatten-schematic" not in warning


@pytest.mark.parametrize(
    ("mismatch", "delta_rows"),
    [
        (None, 1),
        ({"kind": "count_only", "reference_only": [], "extracted_only": []}, 1),
        (_MODEL_SET, 0),
    ],
)
def test_qualify_leaves_other_reports_alone(mismatch, delta_rows):
    assert _qualify_model_comparability("pass", mismatch, delta_rows=delta_rows) == (
        "pass",
        [],
    )


def test_with_fidelity_warnings_appends_extra_entries():
    (deck_warning,) = pex_asap7.fidelity_warnings_for_deck("asap7")

    assert pex_asap7.with_fidelity_warnings({}, "asap7", ["model"]) == {
        "warnings": [deck_warning, "model"]
    }
    assert pex_asap7.with_fidelity_warnings({}, "sky130", ["model"]) == {
        "warnings": ["model"]
    }
    assert pex_asap7.with_fidelity_warnings({}, "sky130", []) == {}
