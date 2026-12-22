"""The shipped worked example requests must pass ``klt sim`` request validation."""

import json
import pathlib
import re
import subprocess

import pytest

from helpers import mismatch_sensitivity_fixture as msens
from klayout_tools import sim

EXAMPLES = pathlib.Path(__file__).resolve().parent.parent / "examples" / "sim"


def test_monte_carlo_instances_example_validates_offline(tmp_path, monkeypatch):
    # The example needs sky130A, which CI does not have: stand a stub library
    # in at the path `models.lib` resolves to, and stub the engine out.
    lib = tmp_path / "pdk" / "sky130A" / "libs.tech" / "ngspice" / "sky130.lib.spice"
    lib.parent.mkdir(parents=True)
    lib.write_text("* stub sky130 model library\n")
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "pdk"))

    real_run = subprocess.run

    def fake_run(cmd, capture_output, text, timeout, cwd=None, **kw):
        if "-o" not in cmd:
            # `**kw` forwards `pdk._git_run`'s `check=False` (issue #5512).
            return real_run(
                cmd,
                capture_output=capture_output,
                text=text,
                timeout=timeout,
                cwd=cwd,
                **kw,
            )
        with open(cmd[cmd.index("-o") + 1], "w", encoding="utf-8") as handle:
            handle.write("")
        return subprocess.CompletedProcess(cmd, 0, "** ngspice-99\n", "")

    monkeypatch.setattr(sim.subprocess, "run", fake_run)

    request = EXAMPLES / "request-monte-carlo-instances.json"
    report = sim.run_sim(str(request))

    gating = report["environment"]["monte_carlo"]["instance_mismatch"]
    assert {r["instance"]: r["randomised"] for r in gating["instances"]} == {
        "XM1": True,
        "XM2": True,
        "XM3": False,
    }


def test_monte_carlo_instances_example_uses_validated_shapes():
    doc = json.loads((EXAMPLES / "request-monte-carlo-instances.json").read_text())

    assert doc["analysis"].keys() >= {"kind", "args"}
    assert doc["models"]["lib"]
    for meas in doc["measurements"]:
        assert "expr" in meas
        assert not re.match(r"\s*\.meas\s+op\b", meas.get("spice", ""))


@pytest.mark.usefixtures("bare_name_ngspice_resolution")
def test_mismatch_sensitivity_example_runs_offline(tmp_path, monkeypatch):
    # The example needs gf180mcuD, which CI does not have: stand a library of
    # the same shape in at the path `models.lib` resolves to, and a linear
    # engine in for ngspice (issue #10179).
    tech = tmp_path / "pdk" / "gf180mcuD" / "libs.tech"
    (tech / "ngspice").mkdir(parents=True)
    (tech / "klayout").mkdir()
    (tech / "ngspice" / "sm141064.ngspice").write_text(msens.LIB)
    (tech / "ngspice" / "design.ngspice").write_text(msens.DESIGN)
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "pdk"))
    decks: list[dict] = []
    msens.linear_engine(monkeypatch, decks)
    request = EXAMPLES / "request-mismatch-sensitivity.json"
    fragment = EXAMPLES / "dut-mismatch-sensitivity.spice"
    before = fragment.read_text()

    report = sim.run_sim(str(request), backend="local")

    block = report["mismatch_sensitivity"]
    assert report["status"] == "pass" and block["complete"] is True
    assert report["corner_count"] == len(decks) == 2 * (1 + 2 * 3)
    assert [(p["instance"], p["parameter"], p["model"]) for p in block["probes"]] == [
        ("XA", "delvto", "pfet_06v0"),
        ("XA", "mulu0", "pfet_06v0"),
        ("XC", "mulu0", "nfet_06v0"),
    ]
    assert block["probes"][0]["source"] == {
        "path": "examples/sim/dut-mismatch-sensitivity.spice",
        "scope": "repo",
    }
    # The 6 V PMOS mobility term is nonzero, the 6 V NMOS one a modelled zero.
    assert block["probes"][1]["sigma"] > 0
    assert block["probes"][2]["sigma"] == 0.0
    assert all(point["sigma_total"] > 0 for point in block["points"])
    assert fragment.read_text() == before
