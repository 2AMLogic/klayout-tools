"""The ``klt verify`` action's ``render-labels`` input (issue #8729).

By default the action renders with labels hidden and the frame fitted to
the non-text geometry, so the published overview of a pad-ring die is not
dominated by overprinted pad names; ``render-labels: "true"`` restores
``klt render``'s own defaults. The ``run-verbs`` step is executed under
GitHub's ``shell: bash`` invocation against the real ``klt``.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import klayout.db as kdb
import pytest
import yaml

from _release_publish_stub import ACTION, SHELL


def _steps() -> dict:
    return {s.get("id"): s for s in yaml.safe_load(ACTION.read_text())["runs"]["steps"]}


def test_render_labels_input_defaults_off_and_reaches_the_step():
    action = yaml.safe_load(ACTION.read_text())
    assert action["inputs"]["render-labels"]["default"] == "false"
    env = _steps()["run-verbs"]["env"]
    assert env["RENDER_LABELS"] == "${{ inputs.render-labels }}"


def _layout(tmp_path: Path) -> Path:
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("TOP")
    pad = layout.create_cell("PAD")
    pad.shapes(layout.layer(1, 0)).insert(kdb.DBox(0, 0, 100, 50))
    pad.shapes(layout.layer(2, 0)).insert(kdb.DText("VDD", 50, 25))
    top.insert(kdb.DCellInstArray(pad.cell_index(), kdb.DTrans()))
    top.shapes(layout.layer(2, 0)).insert(kdb.DText("FAR", 900, 900))
    path = tmp_path / "chip.gds"
    layout.write(str(path))
    return path


def _run_render(tmp_path: Path, labels: str | None) -> dict:
    tmp_path.mkdir(parents=True, exist_ok=True)
    _layout(tmp_path)
    out = tmp_path / "out"
    env = dict(
        os.environ,
        PATH=os.pathsep.join([str(Path(sys.executable).parent), os.environ["PATH"]]),
        PUBLISH_TAG="",
        BLOCK="",
        LAYOUT="chip.gds",
        DECK="sky130",
        VERBS="render",
        OUTPUT_DIR=str(out),
        DRC_ENGINE="",
        DRC_DECK_FILE="",
        DRC_PDK="",
        DRC_PDK_ROOT="",
        DRC_DECK_VARS="",
        DRC_TIMEOUT_S="",
        GITHUB_OUTPUT=str(tmp_path / "github-output"),
    )
    if labels is not None:
        env["RENDER_LABELS"] = labels
    result = subprocess.run(
        [*SHELL, "-c", _steps()["run-verbs"]["run"]],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert result.returncode == 0, result.stderr
    assert "overall-status=0" in (tmp_path / "github-output").read_text()
    return json.loads((out / "render.json").read_text())


@pytest.mark.parametrize("labels", ["false", "False", "yes", None])
def test_default_render_hides_labels_and_fits_geometry(tmp_path, labels):
    report = _run_render(tmp_path, labels)

    assert report["labels"] is False
    assert report["fit"] == "geometry"
    extent = report["actual_extent"]
    assert extent["right"] - extent["left"] == pytest.approx(100.0, abs=0.5)


@pytest.mark.parametrize("value", ["true", "True", "TRUE"])
def test_render_labels_true_restores_klt_render_defaults(tmp_path, value):
    shown = _run_render(tmp_path / "on", value)
    hidden = _run_render(tmp_path / "off", "false")

    assert shown["labels"] is True
    assert shown["fit"] == "layout"
    assert shown["actual_extent"]["top"] > 900

    def digest(report: dict) -> str:
        return hashlib.sha256(Path(report["overview"]).read_bytes()).hexdigest()

    assert digest(shown) != digest(hidden)
