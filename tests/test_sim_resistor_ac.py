"""A resistor's AC-only value as an ``alter`` target (issue #11994):
``"R1.ac"`` in ``analysis_steps[]`` and ``"field": "ac"`` in
``analysis.passes``. Capacitors and inductors have no ``ac`` parameter in
ngspice and stay refused.

The ``real_ngspice`` tests run resistive dividers whose answers are exact.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_NGSPICE as real_ngspice
from klayout_tools import sim, sim_passes, sim_raw, sim_steps

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

# V1 drives in (1 V DC, 1 V AC); v(out) = R2 / (R1 + R2).
_BODY = "V1 in 0 DC 1 AC 1\nR1 in out 1k\nR2 out 0 1k\nC1 out 0 1f\n"
_AC = {"kind": "ac", "args": "dec 1 1k 10k"}


def _write(tmp_path: Path, request: dict, body: str = _BODY) -> Path:
    (tmp_path / "body.spice").write_text(body)
    path = tmp_path / "request.json"
    path.write_text(json.dumps({"netlist": "body.spice", **request}))
    return path


def _no_engine(monkeypatch) -> None:
    monkeypatch.setattr(
        sim.subprocess, "run", lambda *a, **k: pytest.fail("engine must not launch")
    )


def _steps(*alters: dict) -> dict:
    return {
        "analysis_steps": [
            {"name": f"s{i}", "alter": alter, "analysis": _AC}
            for i, alter in enumerate(alters)
        ]
    }


def _passes(*alter_sets: list[dict]) -> dict:
    passes = [{"name": f"p{i}", "alter": alter} for i, alter in enumerate(alter_sets)]
    return {"analysis": {**_AC, "passes": passes}}


def _r2(value: float, field: str | None = None) -> dict:
    entry = {"target": "R2", "value": value}
    return entry if field is None else {**entry, "field": field}


def _alter_lines(lines: list[str]) -> list[str]:
    return [line for line in lines if line.startswith("alter")]


# --------------------------------------------------------------------------- #
# Deck text
# --------------------------------------------------------------------------- #


def test_step_ac_and_dc_alters_of_a_resistor_are_separate_cards():
    analysis, specs = sim_steps.resolve_analysis_steps(
        _steps({"R1.ac": 2000, "R1": 3000}, {"r2.AC": 2.5})
    )
    assert _alter_lines(sim_steps.control_lines(analysis, specs)) == [
        "alter R1 ac = 2000",
        "alter R1=3000",
        "alter r2 ac = 2.5",
    ]


def test_pass_ac_field_emits_an_ac_alter(tmp_path):
    analysis = sim_passes.resolve_analysis(
        _passes(
            [_r2(2000, "ac"), _r2(500, "dc")],
            [_r2(3000.5, "ac"), _r2(500, "dc")],
        )["analysis"]
    )
    assert _alter_lines(sim_passes.control_lines(analysis, str(tmp_path))) == [
        "alter R2 ac = 2000",
        "alter R2 = 500",
        "alter R2 ac = 3000.5",
        "alter R2 = 500",
    ]


# --------------------------------------------------------------------------- #
# Refusals, all before any engine launch
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("alter", "match"),
    [
        ({"C1.ac": 1}, "C/L elements have no AC value"),
        ({"l1.AC": 1}, "C/L elements have no AC value"),
        ({"x1.R1.ac": 1}, "not a top-level independent source"),
        ({"@R1[ac]": 1}, "not a top-level independent source"),
        ({"R1.tc1": 1}, r"only supported key suffix is '\.ac'"),
        ({"R1.ac": {"pwl": [0, 0, 1, 1]}}, "not a pwl object"),
        ({"RNOPE.ac": 1}, "names no element"),
    ],
)
def test_step_refusals(tmp_path, monkeypatch, alter, match):
    _no_engine(monkeypatch)
    with pytest.raises(sim.SimError, match=match):
        sim.run_sim(str(_write(tmp_path, _steps(alter))))


@pytest.mark.parametrize(
    ("entry", "match"),
    [
        # A resistor must ask for "ac": the default is for V/I sources only,
        # so a forgotten "field": "dc" is not silently an AC-only change.
        ({"target": "R1"}, '"field" is required'),
        ({"target": "r1"}, '"field" is required'),
        ({"target": "C1"}, "no AC value"),
        ({"target": "C1", "field": "ac"}, "no AC value"),
        ({"target": "l1", "field": "ac"}, "no AC value"),
        ({"target": "x1.R1", "field": "ac"}, "not a top-level"),
        ({"target": "@R1[ac]"}, "not a top-level"),
        ({"target": "R1.tc1", "field": "ac"}, "not a top-level"),
        ({"target": "RNOPE", "field": "ac"}, "names no element"),
    ],
)
def test_pass_refusals(tmp_path, monkeypatch, entry, match):
    _no_engine(monkeypatch)
    request = _passes([{**entry, "value": 1}])
    with pytest.raises(sim.SimError, match=match):
        sim.run_sim(str(_write(tmp_path, request)))


def test_a_resistors_ac_and_dc_values_are_separate_targets(tmp_path, monkeypatch):
    _no_engine(monkeypatch)
    request = _passes([_r2(2000, "ac")], [_r2(2000, "dc")])
    with pytest.raises(sim.SimError, match=r"does not alter R2 \(dc\).*pass order"):
        sim.run_sim(str(_write(tmp_path, request)))


@pytest.mark.parametrize("form", [_steps({"R9.ac": 1}), _passes([_r2(1, "ac")])])
def test_a_resistor_from_an_include_is_accepted(tmp_path, form):
    (tmp_path / "load.spice").write_text("R2 out 0 1k\nR9 out 0 1k\n")
    body = 'V1 out 0 DC 1 AC 1\n.include "load.spice"\n'
    report = sim.run_sim(str(_write(tmp_path, form, body)), dry_run=True)
    assert report["status"] == "valid"


# --------------------------------------------------------------------------- #
# Real ngspice
# --------------------------------------------------------------------------- #


@real_ngspice
def test_real_ngspice_step_alter_leaves_the_operating_point(tmp_path):
    """AC moves and ``op`` does not; once set, the AC value sticks through a DC
    alter until ``reset``."""

    def step(name, kind, **extra):
        analysis = {"kind": "op", "args": ""} if kind == "op" else _AC
        expr = "v(out)" if kind == "op" else "mag(v(out))[0]"
        measurements = [{"name": "v", "expr": expr}]
        return {
            "name": name,
            "analysis": analysis,
            "measurements": measurements,
            **extra,
        }

    request = {
        "analysis_steps": [
            step("bias0", "op"),
            step("ac0", "ac"),
            step("ac1", "ac", alter={"R2.ac": 3000}),
            step("bias1", "op"),
            step("ac2", "ac", alter={"R2": 4000}),
            step("bias2", "op"),
            step("ac3", "ac", reset=True),
            step("bias3", "op"),
        ]
    }
    report = sim.run_sim(str(_write(tmp_path, request)))
    assert report["status"] == "pass", report["corners"][0]["diagnostics"]
    values = {m["name"]: m["value"] for m in report["corners"][0]["measurements"]}
    assert values == pytest.approx(
        {
            "bias0.v": 0.5,
            "ac0.v": 0.5,
            "ac1.v": 0.75,  # the AC load is 3k ...
            "bias1.v": 0.5,  # ... and the bias is unmoved
            "ac2.v": 0.75,  # a later DC alter leaves AC at 3k
            "bias2.v": 0.8,
            "ac3.v": 0.5,  # reset returns both to the netlist
            "bias3.v": 0.5,
        },
        rel=1e-6,
    )


@real_ngspice
def test_real_ngspice_passes_do_not_depend_on_order(tmp_path):
    # (AC value, DC value) of R2 per pass; only the AC value shows in the result.
    settings = {"light": (4000, 100), "heavy": (250, 8000)}
    for order in (("light", "heavy"), ("heavy", "light")):
        passes = [
            {"name": n, "alter": [_r2(settings[n][0], "ac"), _r2(settings[n][1], "dc")]}
            for n in order
        ]
        request = {
            "analysis": {**_AC, "passes": passes},
            "options": {"keep_artifacts": True},
        }
        run_dir = tmp_path / order[0]
        run_dir.mkdir()
        report = sim.run_sim(str(_write(run_dir, request)))
        corner = report["corners"][0]
        assert corner["status"] == "pass", corner["diagnostics"]
        for passed in corner["passes"]:
            raw = sim_raw.read_complex_ascii_rawfile(passed["raw"])
            ac = settings[passed["name"]][0]
            value = raw.column(raw.names.index("v(out)"))[0]
            assert abs(value) == pytest.approx(ac / (1000 + ac), rel=1e-6)
