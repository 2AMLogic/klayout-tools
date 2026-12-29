"""``klt erc --antenna-only`` (issue #12120): the mirror of ``--findings-only``.

The run grades the antenna half and runs no connectivity rule, so no tie
extraction, substrate pass or net-connectivity findings. What it skipped is
never reported as checked or clean, and ``klt signoff`` does not count such a
report as a passing ``erc`` run. New file rather than a ``tests/test_erc.py``
addition: that file sits at its file-size ceiling.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import klayout.db as kdb
import pytest

import klayout_tools.erc as erc
from _erc_antenna_sg13g2_support import _layout as _sg13g2_layout
from _erc_antenna_sg13g2_support import _spec_dict as _sg13g2_spec
from klayout_tools.cli import main
from klayout_tools.coverage import coverage_validation_error
from klayout_tools.erc import ErcError, run_erc
from klayout_tools.signoff import build_signoff, build_tier_report
from test_signoff import LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE

DBU = 0.001

POLY, DIFF, LICON = (66, 20), (65, 20), (66, 44)
LI1, LI1_LABEL = (67, 20), (67, 5)
NWELL, TAP = (64, 20), (65, 44)


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    """A repo root, so ``--check`` can resolve the report's ``file``."""
    (tmp_path / ".git").mkdir()
    return tmp_path


def _um(v: float) -> int:
    return int(round(v / DBU))


def _layout(path: Path, *, signal_um: float) -> str:
    """Three gates and an untapped well.

    ``SIG`` sits on a ``signal_um`` um^2 li1 plate (over sky130's li1 limit of
    75 at 100 um^2 on 0.5 um^2 of gate), the ``VPWR`` gate on a supply rail
    (antenna-exempt) and the third gate is bare poly (floating). The n-well
    holds no tap, and no ``VGND`` label is drawn anywhere.
    """
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("TOP")

    def box(layer, x0, y0, x1, y1):
        top.shapes(layout.layer(*layer)).insert(kdb.Box(*map(_um, (x0, y0, x1, y1))))

    def label(text, x, y):
        top.shapes(layout.layer(*LI1_LABEL)).insert(
            kdb.Text(text, kdb.Trans(_um(x), _um(y)))
        )

    for y in (0, 5, 10):
        box(POLY, 0, y, 1, y + 0.5)
        box(DIFF, 0, y, 1, y + 0.5)
    for y, length, name in ((0, signal_um, "SIG"), (5, 1000, "VPWR")):
        box(LICON, 0.2, y + 0.1, 0.3, y + 0.4)
        box(LI1, 0, y, length, y + 1)
        label(name, 0.5, y + 0.5)
    box(NWELL, 200, 20, 204, 24)
    layout.write(str(path))
    return str(path)


SPEC = {
    "stackup": [
        {"name": "poly", "layer": "66/20", "role": "gate", "active_layer": "65/20"},
        {"name": "li1", "layer": "67/20", "label_layer": "67/5"},
    ],
    "vias": [{"name": "licon1", "layer": "66/44", "between": ["poly", "li1"]}],
    "nets": [
        {"name": "VPWR", "kind": "supply"},
        {"name": "VGND", "kind": "supply"},
        {"name": "SIG", "kind": "signal"},
    ],
    "ties": [
        {
            "name": "nwell_tie",
            "well_layer": "64/20",
            "tap_layer": "65/44",
            "tap_is_dedicated": True,
            "connect_to": "li1",
            "net": "VPWR",
        }
    ],
}


def _inputs(tmp_path, *, signal_um=100.0, **extra) -> tuple[str, str]:
    gds = _layout(tmp_path / "block.gds", signal_um=signal_um)
    spec = tmp_path / "block.erc.json"
    spec.write_text(json.dumps({**SPEC, **extra}))
    return gds, str(spec)


def _rules(report) -> set[str]:
    return {f["rule"] for f in report["erc_findings"]}


def _records(block, key) -> dict[str, str]:
    return {r["id"]: r["reason"] for r in block[key]}


def _refuse(*args, **kwargs):
    raise AssertionError("connectivity work ran under antenna_only")


# --- no connectivity work ----------------------------------------------------


def test_no_tie_extraction_substrate_pass_or_net_findings(tmp_path, monkeypatch):
    gds, spec = _inputs(tmp_path)
    extracted: list[list] = []
    extract = erc._extract_connectivity

    def counting(layout, top_cell, stackup, vias, ties, *args, **kwargs):
        extracted.append(ties)
        return extract(layout, top_cell, stackup, vias, ties, *args, **kwargs)

    monkeypatch.setattr(erc, "_extract_connectivity", counting)
    for name in (
        "_net_connectivity_findings",
        "_tie_findings",
        "_tap_class_coverage",
        "run_substrate_pass",
    ):
        monkeypatch.setattr(erc, name, _refuse)

    report = run_erc(gds, spec, pdk="sky130", antenna_only=True)

    assert extracted == [[]]
    assert report["erc_findings"] == []
    assert report["erc_finding_count"] == 0
    assert report["nets"] == []
    assert report["same_net_groups"] == []


def test_progress_narrates_no_connectivity_stage(tmp_path, capsys):
    gds, spec = _inputs(tmp_path)

    run_erc(gds, spec, antenna_only=True, progress=True)
    stages = re.findall(r"^klt erc: (\S+) started", capsys.readouterr().err, re.M)

    assert stages == [
        "run",
        "connectivity_extraction",
        "l2n_extract_netlist",
        "gate_loop",
    ]


def test_no_geometry_rule_runs_either(tmp_path):
    """``keepouts`` and ``rail_bindings`` are findings-half work too, as is the
    floating gate drawn here; the ``--deck gf180mcu`` requirement of
    ``rail_bindings`` is not imposed on a run that skips it."""
    gds, spec = _inputs(
        tmp_path,
        keepouts=[{"box": [0, 0, 1, 1], "below": "li1", "roles": ["poly"]}],
        rail_bindings={"vdd_3v3": "VPWR"},
    )

    report = run_erc(gds, spec, antenna_only=True)

    assert report["erc_findings"] == []
    skipped = _records(report["erc_coverage"], "skipped")
    assert skipped["erc.role_keepout:[]"] == "antenna_only"
    assert skipped["erc.supply_domain:[]"] == "antenna_only"


# --- the antenna half is the full run's --------------------------------------


@pytest.mark.parametrize(
    "extra", [{}, {"gate_antenna": {}}], ids=["no-gate-rule", "gate-rule"]
)
def test_antenna_half_is_identical_to_a_full_run(tmp_path, extra):
    gds, spec = _inputs(tmp_path, **extra)

    full = run_erc(gds, spec, pdk="sky130")
    only = run_erc(gds, spec, pdk="sky130", antenna_only=True)

    # The fixture exercises both: an exempt supply gate and a violation.
    assert any("antenna_exemption" in g for g in full["gates"])
    assert any(g["antenna_verdict"] == "violate" for g in full["gates"])
    for key in (
        "gates",
        "gate_count",
        "gate_population",
        "coverage",
        "status",
        "antenna_rules_not_evaluated",
    ):
        assert only.get(key) == full.get(key), key
    assert only["status"] == "violations"


def test_diode_evidence_is_identical_to_a_full_run(tmp_path):
    gds, spec = tmp_path / "diode.gds", tmp_path / "diode.json"
    _sg13g2_layout(gds, diode="connected")
    spec.write_text(json.dumps(_sg13g2_spec()))

    full = run_erc(str(gds), str(spec), pdk="ihp-sg13g2")
    only = run_erc(str(gds), str(spec), pdk="ihp-sg13g2", antenna_only=True)

    assert only["gates"][0]["antenna_diode"]["credit_eligible"] is True
    assert only["gates"] == full["gates"]
    assert only["coverage"] == full["coverage"]


@pytest.mark.parametrize("pdk", ["sky130", None])
def test_omitted_antenna_tables_match_a_full_run(tmp_path, pdk):
    gds, spec = _inputs(tmp_path)
    options = {"pdk": pdk, "omit_antenna_tables": True}

    full = run_erc(gds, spec, **options)
    only = run_erc(gds, spec, antenna_only=True, **options)

    for key in ("gates", "gate_count", "coverage", "antenna_summary"):
        assert only.get(key) == full.get(key), key


# --- skipped work is disclosed, never clean ----------------------------------


def test_skipped_connectivity_work_is_disclosed(tmp_path):
    gds, spec = _inputs(tmp_path)

    full = run_erc(gds, spec, pdk="sky130")
    report = run_erc(gds, spec, pdk="sky130", antenna_only=True)

    assert _rules(full) == {
        "erc.floating_gate",
        "erc.missing_tie",
        "erc.unconnected_net",
    }
    assert report["antenna_only"] is True
    assert report["findings_only"] is False
    assert report["erc_status"] == "not_checked"
    block = report["erc_coverage"]
    assert coverage_validation_error(block) is None
    assert set(block) == set(full["erc_coverage"])
    assert block["checked"] == []
    assert block["missing_tie_checked"] is False
    assert _records(block, "skipped") == dict.fromkeys(
        [
            "erc.floating_gate:[]",
            'erc.net_connectivity:["SIG"]',
            'erc.net_connectivity:["VGND"]',
            'erc.net_connectivity:["VPWR"]',
            'erc.missing_tie:["nwell_tie"]',
            "erc.supply_short.substrate",
        ],
        "antenna_only",
    )
    floating = next(r for r in block["skipped"] if r["id"] == "erc.floating_gate:[]")
    assert floating["count"] == report["gate_count"] == 3
    assert block["inapplicable"] == []
    # Every identity the full run checked is accounted for, none as checked.
    assert {i for i in full["erc_coverage"]["checked"] if "floating" not in i} <= set(
        _records(block, "skipped")
    )


def test_undeclared_and_unexpressible_work_stays_inapplicable(tmp_path):
    nets = [
        {"name": "VPWR", "kind": "supply"},
        {"name": "VGND", "kind": "supply"},
        {"name": "0", "extractor_global": True},
    ]
    disclosure = {"reason": "no drawn tap", "undeclared_classes": ["pwell"]}
    gds, spec = _inputs(tmp_path, nets=nets, ties=[], ties_disclosure=disclosure)

    block = run_erc(gds, spec, antenna_only=True)["erc_coverage"]
    full = run_erc(gds, spec)["erc_coverage"]

    assert block["inapplicable"] == full["inapplicable"]
    assert 'erc.missing_tie:["pwell"]' in _records(block, "inapplicable")

    Path(spec).write_text(json.dumps({"stackup": SPEC["stackup"]}))
    bare = run_erc(gds, spec, antenna_only=True)
    assert _records(bare["erc_coverage"], "inapplicable") == {
        "erc.missing_tie:[]": "no_ties_declared",
        "erc.net_connectivity:[]": "no_nets_declared",
    }
    assert bare["erc_status"] == "not_checked"


def test_floating_gate_allowed_is_not_echoed(tmp_path):
    """The excusal belongs to the skipped rule: an echo with zero matched
    gates would read as a stale box."""
    allowed = [{"box": [0, 10, 1, 10.5], "reason": "spare gate"}]
    gds, spec = _inputs(tmp_path, floating_gate_allowed=allowed)

    full = run_erc(gds, spec)
    only = run_erc(gds, spec, antenna_only=True)

    assert full["provenance"]["floating_gate_allowed"][0]["matched_gates"] == 1
    assert "floating_gate_allowed" not in only["provenance"]


def test_without_the_flag_the_report_has_no_echo(tmp_path):
    gds, spec = _inputs(tmp_path)

    assert "antenna_only" not in run_erc(gds, spec, pdk="sky130")


# --- status, exit code and CLI -----------------------------------------------


def test_status_and_exit_code_report_the_antenna_verdict_only(tmp_path, capsys):
    gds, spec = _inputs(tmp_path, signal_um=3.0)
    args = ["erc", gds, spec, "--pdk", "sky130", "--format", "json"]

    assert main(args) == 3  # the tie, supply and floating-gate defects
    full = json.loads(capsys.readouterr().out)
    assert main([*args, "--antenna-only"]) == 0
    only = json.loads(capsys.readouterr().out)

    assert full["status"] == "violations" and only["status"] == "clean"
    assert only["erc_status"] == "not_checked"


def test_without_a_pdk_the_run_is_not_checked(tmp_path, capsys):
    gds, spec = _inputs(tmp_path)

    assert main(["erc", gds, spec, "--antenna-only", "--format", "json"]) == 4
    assert json.loads(capsys.readouterr().out)["status"] == "not_checked"


def test_text_output_names_the_mode(tmp_path, capsys):
    gds, spec = _inputs(tmp_path, signal_um=3.0)

    assert main(["erc", gds, spec, "--pdk", "sky130", "--antenna-only"]) == 0
    out = capsys.readouterr().out

    assert "antenna_only: True (--antenna-only; no connectivity rule ran)" in out
    assert "erc_status: not_checked" in out


def test_antenna_only_with_findings_only_is_refused(tmp_path, capsys):
    gds, spec = _inputs(tmp_path)

    with pytest.raises(ErcError, match="each skip the half"):
        run_erc(gds, spec, antenna_only=True, findings_only=True)
    assert main(["erc", gds, spec, "--antenna-only", "--findings-only"]) == 1
    assert "--antenna-only and --findings-only" in capsys.readouterr().err
    assert main(["erc", gds, spec, "--antenna-only", "--compact"]) == 1
    assert "--findings-only" in capsys.readouterr().err


@pytest.mark.parametrize("mode", ["--validate-spec", "--pnr-response"])
def test_spec_modes_reject_the_flag(tmp_path, capsys, mode):
    _, spec = _inputs(tmp_path)

    assert main(["erc", mode, spec, "--antenna-only"]) == 1
    assert "cannot be combined with --antenna-only" in capsys.readouterr().err


def test_check_rerun_replays_the_mode(tmp_path, capsys):
    gds, spec = _inputs(tmp_path)
    report = tmp_path / "report.json"
    main(["erc", gds, spec, "--pdk", "sky130", "--antenna-only", "-o", str(report)])
    capsys.readouterr()

    assert main(["erc", "--check", str(report), "--rerun", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "match"


# --- klt signoff -------------------------------------------------------------


def _write(tmp_path, name: str, payload: dict) -> str:
    path = tmp_path / name
    path.write_text(json.dumps(payload))
    return str(path)


def _antenna_clean_report(tmp_path, *, pdk="sky130", **extra) -> str:
    """A real antenna-clean ``--antenna-only`` report over the layout with a
    missing tie, an absent supply and a floating gate."""
    gds, spec = _inputs(tmp_path, signal_um=3.0, **extra)
    report = run_erc(gds, spec, pdk=pdk, antenna_only=True)
    assert report["erc_finding_count"] == 0
    return _write(tmp_path, "erc.json", report)


def test_envelope_aggregation_does_not_pass_it(tmp_path):
    path = _antenna_clean_report(tmp_path)

    result = build_signoff([path])

    (check,) = result["checks"]
    assert result["status"] == "fail"
    assert check["kind"] == "erc" and check["status"] == "clean"
    assert check["passed"] is False
    assert check["detail"]["erc_antenna_only"] is True
    assert check["detail"]["erc_status"] == "not_checked"

    # The same envelope without the echo is what an ordinary report grades as.
    plain = json.loads(Path(path).read_text())
    del plain["antenna_only"]
    (check,) = build_signoff([_write(tmp_path, "plain.json", plain)])["checks"]
    assert check["passed"] is True
    assert "erc_antenna_only" not in check["detail"]


def _item(result: dict, item_id: int) -> dict:
    return next(i for i in result["items"] if i["id"] == item_id)


def _graded(tmp_path, evidence: dict) -> dict:
    manifest = {"block": "demo", "kind": "analog", "evidence": evidence}
    return build_tier_report(manifest, repo_root=tmp_path)


def test_numbered_citation_does_not_pass_it(tmp_path):
    path = _antenna_clean_report(tmp_path)

    item = _item(_graded(tmp_path, {"5": path}), 5)

    assert item["status"] == "unmet"
    assert item["reason"] == "partial_coverage"
    assert item["detail"]["erc_antenna_only"] is True


@pytest.mark.parametrize("with_lvs", [True, False], ids=["erc+lvs", "erc-alone"])
def test_item_11_does_not_pass_it(tmp_path, with_lvs):
    parts = [_antenna_clean_report(tmp_path)]
    if with_lvs:
        lvs = LVS_MATCH_SUPPLY_CORRESPONDENCE_ENVELOPE
        parts.append(_write(tmp_path, "lvs.json", lvs))

    item = _item(_graded(tmp_path, {"11": parts}), 11)

    assert item["status"] == "unmet"
    assert item["reason"] == "partial_coverage"
    assert item["detail"] == {"erc_antenna_only": True}


def test_ungraded_antenna_only_report_does_not_pass(tmp_path):
    """With nothing graded on either half there is no verdict to lean on."""
    path = _antenna_clean_report(tmp_path, pdk=None)

    (check,) = build_signoff([path])["checks"]
    item = _item(_graded(tmp_path, {"11": path}), 11)

    assert check["status"] == "not_checked" and check["passed"] is False
    assert item["status"] == "unmet" and item["reason"] == "partial_coverage"


def test_antenna_violation_stays_a_check_failure(tmp_path):
    gds, spec = _inputs(tmp_path)
    report = run_erc(gds, spec, pdk="sky130", antenna_only=True)

    item = _item(_graded(tmp_path, {"5": _write(tmp_path, "erc.json", report)}), 5)

    assert item["reason"] == "check_failed"
