"""Anonymous KLayout device handles in LVS parameter disclosures (issue #8736).

A ``device.parameter_tolerated`` / ``device.parameter_excluded`` entry whose
layout device carries no name reports KLayout's per-run counter (``\\$70``)
in ``device.layout``. That counter is not stable across runs of unchanged
inputs, so ``klt lvs --check … --rerun`` intermittently reported
``drifted``. The shared per-kind comparison view
(:mod:`klayout_tools.evidence_canonicalize`, read by both ``--rerun`` and
``klt evidence canonicalize --kind lvs``) now reads such a handle as one
placeholder; the raw report keeps it, and every other difference -- named
devices, reference device, class, parameter, values, entry count, other
categories -- still drifts.

The same handles in ``layout_structural_id`` (issue #10819) are
``test_lvs_structural_id_handle_rerun.py``; their end-to-end case on this
module's fixture is below.

Split out of ``test_lvs.py`` (per-file size ratchet); the one-capacitor
SKY130 MiM fixture mirrors ``test_lvs.py::_make_sky130_mim_layout_for_lvs``.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest

from helpers.evidence_reports import base_report as _base_report
from klayout_tools import evidence_canonicalize as ec
from klayout_tools.cli import main
from klayout_tools.lvs import rerun_lvs_report, run_lvs
from klayout_tools.lvs_mismatch import _sort_key

_TOLERATED = "device.parameter_tolerated"
_EXCLUDED = "device.parameter_excluded"


def _disclosure(
    category: str,
    layout: str | None,
    *,
    reference: str | None = "TARGET",
    device_class: str = "sky130_fd_pr__model__cap_mim",
    value: float = 1.0e-13,
) -> dict[str, Any]:
    return {
        "category": category,
        "severity": "warning",
        "description": "disclosure",
        "side": "both",
        "net": None,
        "device": {"layout": layout, "reference": reference, "class": device_class},
        "property": {"name": "c", "layout": value, "reference": value * 1.0005},
        "details": None,
        "circuit": None,
        "instance": None,
        "subcircuit": None,
    }


def _report(handles: list[str | None], **overrides: Any) -> dict[str, Any]:
    """A synthetic LVS report whose mismatches are the reporter's shape:
    tolerated/excluded disclosures, one per handle, alternating categories."""
    report = _base_report("lvs")
    report["provenance"]["input"] = {"role": "layout"}
    report["mismatches"] = [
        _disclosure(_TOLERATED if index % 2 == 0 else _EXCLUDED, handle, **overrides)
        for index, handle in enumerate(handles)
    ]
    report["mismatch_count"] = len(handles)
    return report


def _drift(committed: dict[str, Any], fresh: dict[str, Any]) -> list[str]:
    result = ec.rerun_result_for("lvs", "r.json", committed=committed, fresh=fresh)
    return [entry["field"] for entry in result["drift"]]


def _views_equal(committed: dict[str, Any], fresh: dict[str, Any]) -> bool:
    return ec.canonicalize(committed, "lvs") == ec.canonicalize(fresh, "lvs")


# --- The shared comparison view, on synthetic reports ---------------------


def test_reporter_renumbering_is_not_drift_in_either_interface() -> None:
    """The issue's five substitutions, including ``\\$70``/``\\$85`` each
    repeated across two disclosures: both interfaces agree it is no change."""
    committed = _report(["M1", "M2", "M3", "\\$70", "\\$70", "\\$76", "\\$85", "\\$85"])
    fresh = _report(["M1", "M2", "M3", "\\$4", "\\$4", "\\$6", "\\$8", "\\$8"])

    assert _drift(committed, fresh) == []
    assert _views_equal(committed, fresh)


def test_raw_spelling_and_escaped_spelling_both_normalize() -> None:
    committed = _report(["$70"])
    fresh = _report(["\\$4"])
    assert _drift(committed, fresh) == []
    assert _views_equal(committed, fresh)


@pytest.mark.parametrize("category", [_TOLERATED, _EXCLUDED])
def test_renumbering_across_decimal_boundary_preserves_disclosures(
    category: str,
) -> None:
    def report(first: str, second: str) -> dict[str, Any]:
        result = _report([])
        a = _disclosure(category, first, reference="REF1")
        b = _disclosure(category, second, reference="REF2")
        # The explicit name can also move past an anonymous device in writer order.
        named = _disclosure(category, r"\$15x", reference="NAMED")
        result["mismatches"] = sorted([a, b, a, named], key=_sort_key)
        result["mismatch_count"] = 4
        return result

    saved = report(r"\$9", r"\$10")
    fresh = report(r"\$1", r"\$2")
    assert saved["mismatches"][0]["device"]["reference"] == "REF2"
    assert fresh["mismatches"][0]["device"]["reference"] == "REF1"
    assert _drift(saved, fresh) == []
    assert _views_equal(saved, fresh)
    view = ec.canonicalize(saved, "lvs")
    assert ec.canonicalize(view, "lvs") == view
    references = [m["device"]["reference"] for m in view["mismatches"]]
    assert sorted(references) == ["NAMED", "REF1", "REF1", "REF2"]


@pytest.mark.parametrize("category", [_TOLERATED, _EXCLUDED])
@pytest.mark.parametrize("name", [r"\$0", r"\$01", "$２", r"\$٢"])
def test_counter_like_explicit_names_stay_literal(category: str, name: str) -> None:
    saved = _report([name, r"\$2"])
    fresh = _report([r"\$1", r"\$2"])
    for report in (saved, fresh):
        for i, row in enumerate(report["mismatches"]):
            row["category"] = category
            row["device"]["reference"] = f"REF{i}"
        report["mismatches"].sort(key=_sort_key)
    assert ec.canonicalize(saved, "lvs")["mismatches"][0]["device"]["layout"] == name
    assert _drift(saved, fresh) == ["mismatches.0.device.layout"]


@pytest.mark.parametrize("input_block", [{"role": "netlist"}, {}, {"role": "unknown"}])
def test_disclosures_without_layout_provenance_keep_names(
    input_block: dict[str, str],
) -> None:
    committed = _report(["$17", "\\$17"])
    fresh = _report(["$82", "\\$82"])
    for report in (committed, fresh):
        report["provenance"]["input"] = input_block
    assert _drift(committed, fresh) == [
        "mismatches.0.device.layout",
        "mismatches.1.device.layout",
    ]
    assert not _views_equal(committed, fresh)


def test_raw_report_keeps_its_handles() -> None:
    """The view is a copy: neither input nor the embedded fresh report is
    rewritten, so the raw report still carries the diagnostic handle."""
    committed = _report(["\\$70"])
    fresh = _report(["\\$4"])
    committed_before = copy.deepcopy(committed)
    fresh_before = copy.deepcopy(fresh)

    result = ec.rerun_result_for("lvs", "r.json", committed=committed, fresh=fresh)
    canonical = ec.canonicalize(committed, "lvs")

    assert committed == committed_before
    assert fresh == fresh_before
    assert result["fresh"]["mismatches"][0]["device"]["layout"] == "\\$4"
    assert canonical["mismatches"][0]["device"]["layout"] == {"anonymous": True}


def test_view_is_idempotent() -> None:
    report = _report(["\\$70", "M1"])
    once = ec.canonicalize(report, "lvs")
    assert ec.canonicalize(once, "lvs") == once


@pytest.mark.parametrize(
    ("label", "committed", "fresh", "field"),
    [
        (
            "named layout device renamed",
            _report(["M1"]),
            _report(["M2"]),
            "mismatches.0.device.layout",
        ),
        (
            "named layout device became anonymous",
            _report(["M1"]),
            _report(["\\$4"]),
            "mismatches.0.device.layout",
        ),
        (
            "reference device renamed",
            _report(["\\$70"]),
            _report(["\\$4"], reference="OTHER"),
            "mismatches.0.device.reference",
        ),
        (
            "device class changed",
            _report(["\\$70"]),
            _report(["\\$4"], device_class="sky130_fd_pr__cap_mim_m3_2"),
            "mismatches.0.device.class",
        ),
        (
            "parameter value changed",
            _report(["\\$70"]),
            _report(["\\$4"], value=2.0e-13),
            "mismatches.0.property.layout",
        ),
    ],
)
def test_real_differences_still_drift(
    label: str, committed: dict[str, Any], fresh: dict[str, Any], field: str
) -> None:
    assert field in _drift(committed, fresh), label
    assert not _views_equal(committed, fresh), label


def test_added_or_missing_disclosure_still_drifts() -> None:
    one = _report(["\\$70"])
    two = _report(["\\$70", "\\$71"])
    assert _drift(one, two)
    assert _drift(two, one)
    assert not _views_equal(one, two)


@pytest.mark.parametrize("category", [[], {}])
def test_unrecognized_category_is_compared_verbatim(category: Any) -> None:
    committed = _report(["$70"])
    fresh = copy.deepcopy(committed)
    committed["mismatches"][0]["category"] = category
    view = ec.canonicalize(committed, "lvs")
    assert view["mismatches"][0] == committed["mismatches"][0]
    assert "mismatches.0.category" in _drift(committed, fresh)
    assert not _views_equal(committed, fresh)


def test_other_categories_keep_their_comparison_rule() -> None:
    """Only the two disclosure categories are normalized: an anonymous handle
    on any other mismatch category still drifts when it moves."""
    committed = _report(["\\$70"])
    fresh = _report(["\\$4"])
    for report in (committed, fresh):
        report["mismatches"][0]["category"] = "device.unmatched"
        report["mismatches"][0]["severity"] = "error"
    assert _drift(committed, fresh) == ["mismatches.0.device.layout"]
    assert not _views_equal(committed, fresh)


# --- End to end on the one-capacitor SKY130 GDS ---------------------------


def _write_mim_gds(path: Path) -> str:
    """One 50 um^2 sky130 MiM cap (met3 bottom plate, capm top plate)."""
    import klayout.db as kdb

    layout = kdb.Layout()
    top = layout.create_cell("TOP")

    def box(x0: float, y0: float, x1: float, y1: float) -> Any:
        return kdb.Box(
            round(x0 * 1000), round(y0 * 1000), round(x1 * 1000), round(y1 * 1000)
        )

    top.shapes(layout.layer(70, 20)).insert(box(-20, -20, 20, 20))
    top.shapes(layout.layer(89, 44)).insert(box(0, 0, 10, 5))
    layout.write(str(path))
    return str(path)


@pytest.fixture(scope="module")
def mim_case(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    """A committed match report with one ``device.parameter_tolerated``
    disclosure on the unnamed capacitor (layout handle ``\\$1``): reference
    TARGET at 1.0005x the extracted C, ``parameter_tolerance`` 0.001,
    ``compare_parameters`` limited to C."""
    from klayout_tools.extract import run_extract

    root = tmp_path_factory.mktemp("mim8736")
    # A repo root, so the report's inputs are repo-scoped and replayable
    # (see tests/lvs_tmp_repo.py).
    (root / ".git").mkdir()
    gds = _write_mim_gds(root / "mim.gds")
    extracted = run_extract(gds, "sky130")
    device = extracted["devices"][0]
    top = extracted["top"]
    capacitance = device["params"]["c_f"]
    reference = root / "ref.spice"
    reference.write_text(
        f".subckt {top}\nCTARGET n1 n2 {capacitance * 1.0005:.9e} {device['class']}\n"
        ".ends\n"
    )
    request = {
        "layout": {"file": gds, "deck": "sky130"},
        "reference": {"netlist": str(reference), "top": top},
        "options": {
            "parameter_tolerance": 0.001,
            "compare_parameters": {device["class"]: ["C"]},
        },
    }
    request_path = root / "request.json"
    request_path.write_text(json.dumps(request))
    report = run_lvs(str(request_path))
    assert report["status"] == "match"
    assert report["error_count"] == 0
    tolerated = [m for m in report["mismatches"] if m["category"] == _TOLERATED]
    assert len(tolerated) == 1
    assert tolerated[0]["device"]["reference"] == "TARGET"
    return {
        "report": report,
        "index": report["mismatches"].index(tolerated[0]),
        "handle": tolerated[0]["device"]["layout"],
        "reference": reference,
        "capacitance": capacitance,
        "device_class": device["class"],
        "top": top,
    }


def _commit(case: dict[str, Any], report: dict[str, Any]) -> Path:
    """Saved beside the request (the report's paths are request-relative)."""
    path = case["reference"].parent / "lvs.report.json"
    path.write_text(json.dumps(report))
    return path


def _edited(case: dict[str, Any], key: str, value: str) -> dict[str, Any]:
    report = copy.deepcopy(case["report"])
    report["mismatches"][case["index"]]["device"][key] = value
    return report


def test_e2e_fixture_reports_an_anonymous_handle(mim_case: dict[str, Any]) -> None:
    assert mim_case["handle"] in ("\\$1", "$1")


def test_e2e_unchanged_replay_matches(mim_case: dict[str, Any], tmp_path: Path) -> None:
    result = rerun_lvs_report(str(_commit(mim_case, mim_case["report"])))
    assert result["status"] == "match", result["drift"]


def test_e2e_renumbered_handle_matches_in_both_interfaces(
    mim_case: dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A committed report from before this correction carrying a different
    anonymous handle (``\\$70``) replays as ``match`` through the CLI (exit
    0), and canonicalizes equal to the fresh report."""
    committed = _edited(mim_case, "layout", "\\$70")
    path = _commit(mim_case, committed)

    assert main(["lvs", "--check", str(path), "--rerun", "--format", "json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "match"
    assert payload["drift"] == []
    fresh = payload["fresh"]
    index = mim_case["index"]
    assert fresh["mismatches"][index]["device"]["layout"] == mim_case["handle"]
    assert ec.canonicalize_file(str(path), "lvs") == ec.canonicalize(fresh, "lvs")


@pytest.mark.parametrize(
    ("key", "value"),
    [("reference", "OTHER"), ("class", "sky130_fd_pr__cap_mim_m3_2")],
)
def test_e2e_named_reference_or_class_edit_still_drifts(
    mim_case: dict[str, Any], tmp_path: Path, key: str, value: str
) -> None:
    path = _commit(mim_case, _edited(mim_case, key, value))
    result = rerun_lvs_report(str(path))
    assert result["status"] == "drifted"
    assert [entry["field"] for entry in result["drift"]] == [
        f"mismatches.{mim_case['index']}.device.{key}"
    ]


@pytest.mark.parametrize("name", ["CNAMED", "$<anonymous>"])
def test_e2e_explicit_layout_name_edit_still_drifts(
    mim_case: dict[str, Any], tmp_path: Path, name: str
) -> None:
    path = _commit(mim_case, _edited(mim_case, "layout", name))
    assert ec.canonicalize_file(str(path), "lvs") != ec.canonicalize(
        mim_case["report"], "lvs"
    )
    result = rerun_lvs_report(str(path))
    assert [entry["field"] for entry in result["drift"]] == [
        f"mismatches.{mim_case['index']}.device.layout"
    ]


def test_e2e_renumbered_structural_id_handles_match_in_both_interfaces(
    mim_case: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    """The attachment lists carry another anonymous handle (``$70``) than the
    replay allocates (issue #10819): ``match`` through the CLI, and canonical
    views equal to the fresh report's."""
    committed = copy.deepcopy(mim_case["report"])
    for row in (
        *committed["net_correspondence"],
        *(m["net"] for m in committed["mismatches"] if m["net"]),
    ):
        row["layout_structural_id"] = row["layout_structural_id"].replace("$1.", "$70.")
    path = _commit(mim_case, committed)

    assert main(["lvs", "--check", str(path), "--rerun", "--format", "json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "match", payload["drift"]
    raw = mim_case["handle"].lstrip("\\")
    assert payload["fresh"]["net_correspondence"][0]["layout_structural_id"] == (
        f"{raw}.a"
    )
    view = ec.canonicalize_file(str(path), "lvs")
    assert view == ec.canonicalize(payload["fresh"], "lvs")
    assert [row["layout_structural_id"] for row in view["net_correspondence"]] == [
        "$anon<a@0+b@1>.a",
        "$anon<a@0+b@1>.b",
    ]


def test_e2e_changed_reference_value_still_drifts(
    mim_case: dict[str, Any], tmp_path: Path
) -> None:
    """Reference capacitance moved to 1.5x the extracted value: the rerun
    sees a new reference digest and a match-to-mismatch verdict change."""
    reference: Path = mim_case["reference"]
    original = reference.read_text()
    try:
        reference.write_text(
            f".subckt {mim_case['top']}\nCTARGET n1 n2 "
            f"{mim_case['capacitance'] * 1.5:.9e} {mim_case['device_class']}\n.ends\n"
        )
        path = _commit(mim_case, mim_case["report"])
        assert main(["lvs", "--check", str(path), "--rerun", "--format", "json"]) == 3
        result = rerun_lvs_report(str(path))
    finally:
        reference.write_text(original)
    fields = {entry["field"] for entry in result["drift"]}
    assert "environment.reference_sha256" in fields
    assert "status" in fields
    assert result["fresh"]["status"] != "match"
    assert result["fresh"]["error_count"] > 0


def test_e2e_explicit_spice_dollar_name_drifts_in_both_commands(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / ".git").mkdir()
    layout = tmp_path / "layout.spice"
    layout.write_text(".subckt top A Y\nR$17 A Y 1234.5\n.ends\n")
    reference = tmp_path / "ref.spice"
    reference.write_text(".subckt top A Y\nRTARGET A Y 1235\n.ends\n")
    request = {
        "layout": {"netlist": str(layout)},
        "reference": {"netlist": str(reference)},
        "options": {"parameter_tolerance": 0.001},
    }
    request_path = tmp_path / "request.json"
    request_path.write_text(json.dumps(request))
    report = run_lvs(str(request_path))
    assert report["provenance"]["input"]["role"] == "netlist"
    (index,) = (
        i for i, m in enumerate(report["mismatches"]) if m["category"] == _TOLERATED
    )
    device = report["mismatches"][index]["device"]
    assert device["layout"] == r"\$17"

    saved = tmp_path / "lvs.report.json"
    for name in (r"\$17", r"\$82"):
        device["layout"] = name
        saved.write_text(json.dumps(report))
        assert main(["evidence", "canonicalize", "--kind", "lvs", str(saved)]) == 0
        view = json.loads(capsys.readouterr().out)
        assert view["mismatches"][index]["device"]["layout"] == name

    assert main(["lvs", "--check", str(saved), "--rerun", "--format", "json"]) == 3
    replay = json.loads(capsys.readouterr().out)
    assert replay["drift"] == [
        {
            "field": f"mismatches.{index}.device.layout",
            "committed": r"\$82",
            "fresh": r"\$17",
        }
    ]
