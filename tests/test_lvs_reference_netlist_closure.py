"""Issue #9551: a reference netlist's ``.include`` closure is pinned in
``environment.reference_netlist_closure`` and re-hashed by ``klt lvs
--check``.

``environment.reference_sha256`` hashes only the top-level file, so before
this an edit inside a file the reference ``.include``s flipped the verdict
while ``--check`` on the saved report still answered ``match`` -- the
reference-side twin of the layout gap issue #8424 closed. The fixture is the
issue's repro: a ``top.spice`` that ``.include``s ``tech library/mid.spice``
(quoted, a space in the directory), which ``.inc``s ``leaf.spice`` holding the
devices, compared against a flat layout netlist of the same circuit.

``--check --reference`` and a reference outside the report's repository live
in ``tests/test_lvs_reference_netlist_closure_override.py``, the
``klayout-runset`` engine in
``tests/test_lvs_reference_netlist_closure_runset.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

from klayout_tools import lvs_include_closure, sim_staging
from klayout_tools._digest import sha256_file
from klayout_tools.cli import main
from klayout_tools.lvs import check_lvs_report, rerun_lvs_report, run_lvs
from klayout_tools.netlist_normalize import convert_reference_netlist
from test_lvs import (
    _GATE_LEVEL_LAYOUT_SPICE,
    _GATE_LEVEL_LIBRARY_SPICE,
    _GATE_LEVEL_REFERENCE_VERILOG,
    _make_fake_pdk_library,
    _write,
)
from test_lvs_layout_netlist_closure import _repo, _report

LEAF = ".subckt leaf a b c\nR1 a b 1k\nR2 b c 2k\n.ends\n"
#: Same topology, but R2's size moved -- the issue's "edit a device size in
#: leaf.spice", which the compare reports as ``device.property``.
LEAF_EDITED = LEAF.replace("R2 b c 2k", "R2 b c 3k")
TOP = ".subckt top a b c\nX1 a b c leaf\n.ends\n"
CLOSURE = "environment.reference_netlist_closure"


def _write_tree(root: Path, *, top: str = TOP, leaf: str = LEAF) -> Path:
    """``<root>/top.spice`` -> ``tech library/mid.spice`` -> ``leaf.spice``.
    Returns the leaf."""
    lib = root / "tech library"
    lib.mkdir(parents=True)
    (root / "top.spice").write_text('.include "tech library/mid.spice"\n' + top)
    (lib / "mid.spice").write_text(".inc leaf.spice\n")
    path = lib / "leaf.spice"
    path.write_text(leaf)
    return path


def _request(root: Path, layout: dict, reference: dict) -> Path:
    request = root / "req.json"
    request.write_text(
        json.dumps({"layout": layout, "reference": {"top": "top", **reference}})
    )
    return request


def _nested(tmp_path: Path, *, nested_layout: bool = False) -> tuple[Path, Path]:
    """The issue's repro in a git repo: a nested reference beside a layout
    netlist of the same circuit (nested too, with ``nested_layout``). Returns
    ``(request_path, reference_leaf)``."""
    root = _repo(tmp_path)
    leaf = _write_tree(root / "ref")
    if nested_layout:
        _write_tree(root / "layout")
        layout = {"netlist": "layout/top.spice", "top": "top"}
    else:
        (root / "layout.spice").write_text(LEAF + TOP)
        layout = {"netlist": "layout.spice", "top": "top"}
    return _request(root, layout, {"netlist": "ref/top.spice"}), leaf


def _check_plain(report_path: Path, capsys) -> tuple[int, dict]:
    capsys.readouterr()
    rc = main(["lvs", "--check", str(report_path), "--format", "json"])
    return rc, json.loads(capsys.readouterr().out)


# --------------------------------------------------------------------------- #
# Producer: environment.reference_netlist_closure
# --------------------------------------------------------------------------- #


def test_nested_include_closure_is_recorded(tmp_path):
    request, leaf = _nested(tmp_path)
    report, _ = _report(request)
    env = report["environment"]

    assert "reference_netlist_closure_error" not in env
    closure = env["reference_netlist_closure"]
    assert [(e["path"], e["scope"]) for e in closure] == [
        ("ref/top.spice", "repo"),
        ("ref/tech library/mid.spice", "repo"),
        ("ref/tech library/leaf.spice", "repo"),
    ]
    # Entry 0 is the top-level file: the hash reference_sha256 already records.
    assert closure[0]["sha256"] == env["reference_sha256"]
    assert closure[2]["sha256"] == sha256_file(str(leaf))
    # Key order: the closure sits right after the hash it extends.
    keys = list(env)
    assert keys.index("reference_netlist_closure") == keys.index("reference_sha256") + 1


def test_leaf_size_edit_moves_only_the_include_hash(tmp_path):
    request, leaf = _nested(tmp_path)
    intact, _ = _report(request, "intact.json")
    leaf.write_text(LEAF_EDITED)
    edited, _ = _report(request, "edited.json")
    leaf.write_text(LEAF)
    restored, _ = _report(request, "restored.json")

    assert [r["status"] for r in (intact, edited, restored)] == [
        "match",
        "mismatch",
        "match",
    ]
    # The gap itself: the existing fields keep their meaning, top-level file
    # only, so they cannot tell the three reports apart.
    for report in (edited, restored):
        assert (
            report["environment"]["reference_sha256"]
            == intact["environment"]["reference_sha256"]
        )
        assert report["reference"] == intact["reference"]
    hashes = [
        [e["sha256"] for e in r["environment"]["reference_netlist_closure"]]
        for r in (intact, edited, restored)
    ]
    assert hashes[0][:2] == hashes[1][:2]
    assert hashes[0][2] != hashes[1][2]
    assert hashes[0] == hashes[2]


def test_reference_without_includes_records_one_entry(tmp_path):
    root = _repo(tmp_path)
    (root / "flat.spice").write_text(LEAF + TOP)
    request = _request(
        root,
        {"netlist": "flat.spice", "top": "top"},
        {"netlist": "flat.spice"},
    )
    env = run_lvs(str(request))["environment"]
    assert env["reference_netlist_closure"] == [
        {"path": "flat.spice", "scope": "repo", "sha256": env["reference_sha256"]}
    ]


def test_gate_level_reference_records_neither_key(tmp_path):
    """A ``gate-level-verilog`` reference is converted, not read through
    ``.include``: there is no closure to pin, so its ``environment`` is
    exactly what it was."""
    root = _make_fake_pdk_library(
        tmp_path, "myvariant", "mylib", _GATE_LEVEL_LIBRARY_SPICE
    )
    report = run_lvs(
        json.dumps(
            {
                "layout": {
                    "netlist": _write(
                        tmp_path / "layout.spice", _GATE_LEVEL_LAYOUT_SPICE
                    ),
                    "top": "top",
                },
                "reference": {
                    "netlist": _write(
                        tmp_path / "ref.v", _GATE_LEVEL_REFERENCE_VERILOG
                    ),
                    "top": "top",
                    "form": "gate-level-verilog",
                    "library": "mylib",
                    "pdk": "myvariant",
                    "pdk_root": root,
                },
            }
        )
    )
    assert report["status"] == "match"
    env = report["environment"]
    assert "reference_netlist_closure" not in env
    assert "reference_netlist_closure_error" not in env
    # The layout side of the same report is a netlist, and still pinned.
    assert "layout_netlist_closure" in env


SIM_LEAF = (
    ".subckt leaf a b c vss\n"
    "X1 a b c vss sky130_fd_pr__nfet_01v8 L=0.15 W=1.0\n"
    "R1 a b 1k\n"
    ".ends\n"
)
SIM_TOP = (
    ".subckt top a b c vss\n"
    "X1 a b c vss sky130_fd_pr__nfet_01v8 L=0.15 W=1.0\n"
    "X2 a c vss vss leaf\n"
    ".ends\n"
)
PLAIN_LEAF = (
    ".subckt leaf a b c vss\nM1 a b c vss nfet L=0.15U W=1.0U\nR1 a b 1k\n.ends\n"
)
PLAIN_TOP = (
    ".subckt top a b c vss\nM1 a b c vss nfet L=0.15U W=1.0U\n"
    "X2 a c vss vss leaf\n.ends\n"
)


def test_subckt_call_form_pins_the_original_files(tmp_path):
    """A ``subckt-call`` reference is converted before it is read -- included
    files too (issue #9542) -- and read back from scratch copies. The closure
    is walked from the reference on disk, the files ``reference_sha256``
    hashes, so its entries pin the originals rather than the converted copies."""
    root = _repo(tmp_path)
    leaf = _write_tree(root, top=SIM_TOP, leaf=SIM_LEAF)
    (root / "layout.spice").write_text(PLAIN_LEAF + PLAIN_TOP)
    request = _request(
        root,
        {"netlist": "layout.spice", "top": "top"},
        {"netlist": "top.spice", "form": "subckt-call", "deck": "sky130"},
    )
    report, report_path = _report(request)
    # The included device card was converted, so the reader saw a copy of the
    # leaf that differs from the file on disk.
    assert report["status"] == "match"
    assert "reference.unresolved_subckt_call" not in report["category_counts"]
    assert convert_reference_netlist(SIM_LEAF, deck="sky130").text != SIM_LEAF

    original = '.include "tech library/mid.spice"\n' + SIM_TOP
    assert (root / "top.spice").read_text() == original
    assert "sky130_fd_pr__nfet_01v8" in leaf.read_text()
    closure = report["environment"]["reference_netlist_closure"]
    assert closure[0]["sha256"] == sha256_file(str(root / "top.spice"))
    assert closure[0]["sha256"] == report["environment"]["reference_sha256"]
    assert closure[2]["sha256"] == sha256_file(str(leaf))

    leaf.write_text(SIM_LEAF.replace("R1 a b 1k", "R1 a b 3k"))
    assert check_lvs_report(str(report_path))["status"] == "drifted"


def test_staging_quota_is_disclosed_and_compare_unchanged(tmp_path, monkeypatch):
    request, _ = _nested(tmp_path)
    full, _ = _report(request, "full.json")
    monkeypatch.setattr(sim_staging, "MAX_STAGED_INCLUDES", 1)
    capped, _ = _report(request, "capped.json")

    env = capped["environment"]
    assert "reference_netlist_closure" not in env
    message = env["reference_netlist_closure_error"]
    assert message.startswith(
        "include closure not recorded: it exceeds the shared include "
        "resolver's limit of 1 files"
    )
    assert "leaf.spice" in message
    assert "environment.reference_sha256 covers only the top-level file" in message
    assert "off-host" not in message and "PDK root" not in message

    def compared(report: dict) -> dict:
        # `timing` is each run's own wall seconds (issue #11432).
        return {
            k: v
            for k, v in report.items()
            if k not in ("environment", "provenance", "timing")
        }

    assert compared(capped) == compared(full)


# --------------------------------------------------------------------------- #
# Consumer: klt lvs --check
# --------------------------------------------------------------------------- #


def test_check_names_the_edited_include_and_recovers(tmp_path, capsys):
    """The issue's repro end to end: before #9551 the report saved before the
    edit answered ``match`` forever, its top-level hash untouched."""
    request, leaf = _nested(tmp_path)
    _, report_path = _report(request)

    rc, clean = _check_plain(report_path, capsys)
    assert (rc, clean["status"]) == (0, "match")
    assert [c["field"] for c in clean["checks"]] == [
        "environment.layout_sha256",
        "environment.reference_sha256",
        f"{CLOSURE}[1].sha256",
        f"{CLOSURE}[2].sha256",
    ]
    assert "skipped" not in clean

    leaf.write_text(LEAF_EDITED)
    rc, drifted = _check_plain(report_path, capsys)
    assert (rc, drifted["status"]) == (3, "drifted")
    assert [(c["field"], c["file"]) for c in drifted["checks"] if not c["match"]] == [
        (f"{CLOSURE}[2].sha256", "ref/tech library/leaf.spice")
    ]
    # The top-level hash still matches: the include check is what caught it.
    by_field = {c["field"]: c for c in drifted["checks"]}
    assert by_field["environment.reference_sha256"]["match"] is True

    assert main(["lvs", "--check", str(report_path)]) == 3
    text = capsys.readouterr().out
    assert f"[DRIFTED] {CLOSURE}[2].sha256" in text
    assert "file:     ref/tech library/leaf.spice" in text

    leaf.write_text(LEAF)
    assert main(["lvs", "--check", str(report_path)]) == 0


def test_includes_of_both_sides_are_checked_layout_then_reference(tmp_path):
    request, _ = _nested(tmp_path, nested_layout=True)
    _, report_path = _report(request)
    result = check_lvs_report(str(report_path))
    assert [c["field"] for c in result["checks"]] == [
        "environment.layout_sha256",
        "environment.reference_sha256",
        "environment.layout_netlist_closure[1].sha256",
        "environment.layout_netlist_closure[2].sha256",
        f"{CLOSURE}[1].sha256",
        f"{CLOSURE}[2].sha256",
    ]


def test_check_missing_include_is_unverifiable(tmp_path):
    request, leaf = _nested(tmp_path)
    _, report_path = _report(request)
    leaf.unlink()
    result = check_lvs_report(str(report_path))
    assert result["status"] == "unverifiable"
    (missing,) = [c for c in result["checks"] if not c["match"]]
    assert missing["file"] == "ref/tech library/leaf.spice"
    assert missing["actual"] is None and missing["status"] == "unverifiable"


def test_legacy_report_checks_exactly_as_before(tmp_path):
    """A report written before #9551 has no reference key: same checks, no
    ``skipped`` key, and (as before) an include edit is invisible to it."""
    request, leaf = _nested(tmp_path)
    report, report_path = _report(request)
    del report["environment"]["reference_netlist_closure"]
    report_path.write_text(json.dumps(report))

    result = check_lvs_report(str(report_path))
    assert [c["field"] for c in result["checks"]] == [
        "environment.layout_sha256",
        "environment.reference_sha256",
    ]
    assert "skipped" not in result
    assert result["status"] == "match"
    leaf.write_text(LEAF_EDITED)
    assert check_lvs_report(str(report_path))["status"] == "match"


def test_recorded_closure_error_is_listed_as_skipped(tmp_path, monkeypatch):
    request, _ = _nested(tmp_path)
    monkeypatch.setattr(sim_staging, "MAX_STAGED_INCLUDES", 1)
    report, report_path = _report(request)
    monkeypatch.undo()

    result = check_lvs_report(str(report_path))
    # Status is the top-level check such a report always had ...
    assert result["status"] == "match"
    # ... but the gap is named, so a match is never read as full coverage.
    assert result["skipped"] == [
        {
            "field": CLOSURE,
            "reason": report["environment"]["reference_netlist_closure_error"],
        }
    ]


def test_unhashed_pdk_root_include_is_skipped_not_drift(tmp_path, monkeypatch):
    """An absolute include under this host's ``$PDK_ROOT`` is recorded unhashed,
    as the layout side records it; ``--check`` lists it under ``skipped``."""
    request, _ = _nested(tmp_path)
    pdk = tmp_path / "pdk"
    pdk.mkdir()
    (pdk / "extra.spice").write_text("* shared library, no devices\n")
    monkeypatch.setenv("PDK_ROOT", str(pdk))
    top = tmp_path / "ref" / "top.spice"
    # Quoted: KLayout cuts an unquoted path at `-` (issue #4605), and the
    # pytest tmp path contains one.
    top.write_text(top.read_text() + f'.include "{pdk / "extra.spice"}"\n')
    report, report_path = _report(request)

    closure = report["environment"]["reference_netlist_closure"]
    assert closure[-1] == {
        "target": "$PDK_ROOT/extra.spice",
        "sha256": None,
        "unhashed_reason": "env_var",
    }
    result = check_lvs_report(str(report_path))
    assert result["status"] == "match"
    (skipped,) = result["skipped"]
    assert skipped["field"] == f"{CLOSURE}[{len(closure) - 1}].sha256"
    assert "$PDK_ROOT/extra.spice" in skipped["reason"]


# --------------------------------------------------------------------------- #
# --rerun: a report predating the keys is not drift
# --------------------------------------------------------------------------- #


def test_rerun_excludes_only_for_reports_predating_the_keys():
    layout_keys = {
        ("environment", "layout_netlist_closure"),
        ("environment", "layout_netlist_closure_error"),
    }
    reference_keys = {
        ("environment", "reference_netlist_closure"),
        ("environment", "reference_netlist_closure_error"),
    }
    module = lvs_include_closure
    both = {"layout_netlist_closure": [], "reference_netlist_closure": []}

    # Per side: a side's keys are excluded only when the report predates them.
    assert (
        module.closure_rerun_excludes({"environment": both}, module.REFERENCE_CLOSURE)
        == set()
    )
    between = {"environment": {"layout_netlist_closure": []}}
    assert (
        module.closure_rerun_excludes(between, module.REFERENCE_CLOSURE)
        == reference_keys
    )
    assert (
        module.closure_rerun_excludes(
            {"environment": {"reference_netlist_closure": []}}
        )
        == layout_keys
    )

    # What --rerun passes: a report written before either issue carries no
    # key at all, and one written between them has only the reference keys new.
    excludes = module.netlist_closures_rerun_excludes
    assert excludes({"environment": both}) == set()
    assert excludes({"environment": {"layout_sha256": "x"}}) == (
        layout_keys | reference_keys
    )
    assert excludes(between) == reference_keys


def test_rerun_of_a_report_predating_the_keys_is_not_drift(tmp_path):
    request, _ = _nested(tmp_path)
    report, report_path = _report(request)
    del report["environment"]["reference_netlist_closure"]
    report_path.write_text(json.dumps(report))

    result = rerun_lvs_report(str(report_path))
    assert result["status"] == "match", result
    assert not result.get("drift")


def test_rerun_names_the_edited_include(tmp_path):
    request, leaf = _nested(tmp_path)
    _, report_path = _report(request)
    leaf.write_text(LEAF_EDITED)

    result = rerun_lvs_report(str(report_path))
    assert result["status"] == "drifted"
    fields = [d["field"] for d in result["drift"]]
    assert "status" in fields
    # The drift diff spells list indices with a dot.
    assert "environment.reference_netlist_closure.2.sha256" in fields
