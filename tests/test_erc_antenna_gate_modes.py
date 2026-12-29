"""``gate_antenna`` (issue #11774) across the report modes: declared-supply
gates, ``--findings-only``, ``--omit-antenna-tables``, the CLI and
``--check --rerun``. Split out of ``test_erc_antenna_gate.py``, whose fixtures
these reuse.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools.cli import main
from klayout_tools.erc import ErcError, rerun_erc_report
from test_erc_antenna_gate import (
    LONG_RATIO,
    _cov_ids,
    _Draw,
    _long,
    _run,
    _spec,
)


@pytest.fixture
def tmp_path(tmp_path):
    """A repo root, so ``--check`` can resolve the report's ``file``."""
    (tmp_path / ".git").mkdir()
    return tmp_path


# --- the report modes --------------------------------------------------------


SUPPLY = [{"name": "VPWR", "kind": "supply"}]


def _supply_gate(tail) -> _Draw:
    draw = _Draw()
    draw.finger(0.0, tail)
    draw.label("VPWR", 0.07, tail - 0.1)
    return draw


def test_supply_exemption_does_not_drop_a_gate_level_violation(tmp_path):
    """The exemption covers the metal levels: no rail is connected when poly
    is etched."""
    report = _run(tmp_path, _supply_gate(20.0), gate_antenna={}, nets=SUPPLY)
    [gate] = report["gates"]
    poly, li1 = gate["levels"]
    assert gate["antenna_exemption"]["reason"] == "supply_net"
    assert poly["verdict"] == "violate"
    assert poly["step_area_um2"] == pytest.approx(3.0)
    assert li1["verdict"] == "unchecked" and li1["antenna_ratio"] is None
    assert gate["antenna_verdict"] == "violate"
    assert report["status"] == "violations"
    assert report["coverage"]["checked"] == ['antenna:["gate0","poly"]']
    [exempt] = report["coverage"]["inapplicable"]
    assert (exempt["reason"], exempt["count"]) == ("supply_net", 1)


def test_passing_supply_gate_keeps_its_exempt_verdict(tmp_path):
    report = _run(tmp_path, _supply_gate(0.75), gate_antenna={}, nets=SUPPLY)
    [gate] = report["gates"]
    assert gate["levels"][0]["verdict"] == "pass"
    assert gate["antenna_verdict"] == "unchecked"
    assert report["status"] == "clean"


def test_unevaluable_gate_rule_on_a_supply_gate_is_skipped(tmp_path):
    report = _run(
        tmp_path, _supply_gate(20.0), active=False, gate_antenna={}, nets=SUPPLY
    )
    [gate] = report["gates"]
    assert gate["levels"][0]["step_area_um2"] is None
    assert _cov_ids(report, "skipped") == {
        ('antenna:["gate0","poly"]', "missing_active_layer")
    }
    assert report["status"] == "not_checked"


def test_supply_gate_without_opt_in_is_unchanged_but_disclosed(tmp_path):
    report = _run(tmp_path, _supply_gate(20.0), nets=SUPPLY)
    [gate] = report["gates"]
    assert gate["antenna_verdict"] == "unchecked"
    assert report["coverage"]["inapplicable"][0]["count"] == 2
    assert report["status"] == "not_checked"
    assert report["antenna_rules_not_evaluated"][0]["reason"] == "not_requested"


def test_summary_counts_a_violating_supply_gate(tmp_path):
    draw = _supply_gate(20.0)
    draw.finger(5.0, 0.75)
    report = _run(
        tmp_path,
        draw,
        gate_antenna={},
        nets=SUPPLY,
        options={"omit_antenna_tables": True},
    )
    assert [g["antenna_verdict"] for g in report["gates"]] == ["violate"]
    counts = report["antenna_summary"]["gates"]
    assert (counts["violate"], counts["pass"], counts["exempt"]) == (1, 1, 0)
    poly, li1 = report["antenna_summary"]["levels"]
    assert (poly["layer"], poly["pass"], poly["violate"]) == ("poly", 1, 1)
    assert (li1["pass"], li1["violate"]) == (1, 0)


def test_findings_only_ignores_the_opt_in(tmp_path):
    report = _run(
        tmp_path,
        _long(),
        pdk=None,
        gate_antenna={},
        options={"findings_only": True},
    )
    assert "gate_antenna" not in report["gates"][0]["levels"][0]
    assert report["status"] == "not_checked"


def test_omit_antenna_tables_keeps_the_violating_gate(tmp_path):
    draw = _long()
    draw.finger(5.0, 0.75)
    report = _run(
        tmp_path,
        draw,
        gate_antenna={},
        options={"omit_antenna_tables": True},
    )
    [kept] = report["gates"]
    assert kept["antenna_verdict"] == "violate"
    assert report["status"] == "violations"
    poly = report["antenna_summary"]["levels"][0]
    assert (poly["layer"], poly["pass"], poly["violate"]) == ("poly", 1, 1)
    assert poly["worst"]["antenna_ratio"] == pytest.approx(LONG_RATIO, rel=1e-5)


def test_omit_antenna_tables_without_pdk_never_drops_a_gate_verdict(tmp_path):
    values = {"max_ratio": 50, "thickness_um": 0.18, "source": "x"}
    with pytest.raises(ErcError, match="gate_antenna"):
        _run(
            tmp_path,
            _long(),
            pdk=None,
            gate_antenna=values,
            options={"omit_antenna_tables": True},
        )


def test_cli_exit_code_text_and_rerun(tmp_path, capsys):
    gds = _long().write(tmp_path / "gate.gds")

    assert main(["erc", gds, _spec(tmp_path), "--pdk", "sky130"]) == 0
    text = capsys.readouterr().out
    assert "antenna rule not evaluated: .poly.1 on poly (not_requested)" in text

    spec = _spec(tmp_path, gate_antenna={})
    assert main(["erc", gds, spec, "--pdk", "sky130", "--format", "json"]) == 3
    report = tmp_path / "report.json"
    report.write_text(capsys.readouterr().out)
    assert rerun_erc_report(str(report))["status"] == "match"


def test_rerun_of_a_report_predating_the_disclosure_is_not_drift(tmp_path):
    report = _run(tmp_path, _long())
    del report["antenna_rules_not_evaluated"]
    committed = tmp_path / "report.json"
    committed.write_text(json.dumps(report))
    assert rerun_erc_report(str(committed))["status"] == "match"
