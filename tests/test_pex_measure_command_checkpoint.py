"""CLI coverage for harness-owned measurement checkpoints (issue #10123)."""

from __future__ import annotations

import json
import shlex

import pytest

from klayout_tools.cli import main
from test_pex import (
    _write_harness,
)
from test_pex import (
    measure_reference as measure_reference,
)
from test_pex import (
    resistor_layout as resistor_layout,
)

_CHECKPOINT_HARNESS = """\
import hashlib
import json
import os
from pathlib import Path

side = os.environ["KLT_PEX_SIDE"]
artifacts = Path(os.environ["KLT_PEX_ARTIFACTS_DIR"])
assert artifacts.is_absolute()
netlist = Path(os.environ["KLT_PEX_NETLIST"])
digest = hashlib.sha256(netlist.read_bytes()).hexdigest()
corners = []
for index, corner in enumerate(("cold", "hot"), start=1):
    checkpoint = artifacts / f"v1-{corner}-{digest}.txt"
    try:
        value = int(checkpoint.read_text())
    except (FileNotFoundError, ValueError):
        with Path(os.environ["MEASURE_LOG"]).open("a") as log:
            print(side, corner, file=log)
        if (side, corner) == ("extracted", "hot") and os.environ.get("INTERRUPT_GRID"):
            raise SystemExit("grid interrupted")
        value = {"schematic": 10, "extracted": 12, "device-only": 11}[side] * index
        pending = checkpoint.with_suffix(".tmp")
        pending.write_text(str(value))
        pending.replace(checkpoint)
    row = {"name": "gain", "value": value}
    corners.append({"corner_id": corner, "measurements": [row]})
print(json.dumps({"corners": corners}))
"""


@pytest.mark.parametrize("explicit_outdir", [True, False], ids=["outdir", "default"])
def test_cli_pex_measure_command_retries_partial_grid(
    tmp_path, resistor_layout, measure_reference, monkeypatch, capsys, explicit_outdir
):
    # Use a different cwd to distinguish the default beside the layout from a
    # relative --outdir, which resolves beside the caller.
    caller = tmp_path / "caller"
    caller.mkdir()
    monkeypatch.chdir(caller)
    outdir = caller / "grid" if explicit_outdir else tmp_path / ".klt" / "pex"
    log = tmp_path / "attempts.log"
    monkeypatch.setenv("MEASURE_LOG", str(log))
    args = [
        "pex",
        resistor_layout,
        "--deck",
        "sky130",
        "--device-only-leg",
        "--reference-netlist",
        measure_reference,
        "--format",
        "json",
        "--measure-command",
        shlex.join(_write_harness(tmp_path, _CHECKPOINT_HARNESS)),
    ]
    if explicit_outdir:
        args.extend(["--outdir", "grid"])

    monkeypatch.setenv("INTERRUPT_GRID", "1")
    assert main(args) == 1
    failed = capsys.readouterr()
    assert failed.out == ""
    # The harness's own stderr is forwarded ahead of the envelope (#10124);
    # the envelope is the trailing JSON object that starts at column 0.
    assert "[extracted] grid interrupted\n" in failed.err
    envelope = failed.err[failed.err.rindex("\n{") + 1 :]
    assert "grid interrupted" in json.loads(envelope)["error"]["message"]
    first_attempt = log.read_text().splitlines()
    assert first_attempt == [
        "schematic cold",
        "schematic hot",
        "extracted cold",
        "extracted hot",
    ]
    measure = outdir / "measure"
    assert len(list((measure / "schematic").glob("*.txt"))) == 2
    assert len(list((measure / "extracted").glob("*.txt"))) == 1

    monkeypatch.delenv("INTERRUPT_GRID")
    assert main(args) == 0
    after_retry = log.read_text().splitlines()
    assert after_retry == first_attempt + [
        "extracted hot",
        "device-only cold",
        "device-only hot",
    ]
    assert len(list((measure / "device-only").glob("*.txt"))) == 2
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "pass"
    assert [
        (
            row["corner_id"],
            row["spec_row"],
            row["schematic_value"],
            row["extracted_value"],
            row["device_only_value"],
            row["delta_pct"],
        )
        for row in report["delta"]
    ] == [("cold", "gain", 10, 12, 11, 20), ("hot", "gain", 20, 24, 22, 20)]

    # The device-only leg now has checkpoints of its own to reuse.
    assert main(args) == 0
    assert log.read_text().splitlines() == after_retry
    assert json.loads(capsys.readouterr().out)["delta"] == report["delta"]
