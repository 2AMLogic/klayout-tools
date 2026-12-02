"""Run the producer and rolling-release publisher with a surviving old report."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from _release_publish_stub import ACTION, GH_STUB, REPO_ROOT, SHELL, STALE_PNG


@pytest.mark.parametrize("blocked", ["render", "drc", None])
def test_publish_uses_reports_from_this_invocation(tmp_path, blocked):
    steps = {
        s.get("id"): s for s in yaml.safe_load(ACTION.read_text())["runs"]["steps"]
    }
    layout = tmp_path / "chip.gds"
    layout.write_bytes((REPO_ROOT / "examples/drc/example.gds").read_bytes())
    out = tmp_path / "out"
    renders = out / "renders"
    renders.mkdir(parents=True)
    image = renders / "overview.png"
    image.write_bytes(STALE_PNG)

    # Noclobber rejects this redirection even when pytest runs as root. The
    # old JSON stays readable and valid, as on a runner with a read-only report.
    if blocked:
        stale = (
            {"overview": str(image)}
            if blocked == "render"
            else {"status": "clean", "deck": "sky130", "violation_count": 0}
        )
        report = out / f"{blocked}.json"
        report.write_text(json.dumps(stale))

    store = tmp_path / "release"
    (store / "assets").mkdir(parents=True)
    gh = tmp_path / "gh"
    gh.write_text(GH_STUB)
    gh.chmod(0o755)
    outputs_file = tmp_path / "github-output"
    env = dict(
        os.environ,
        PATH=os.pathsep.join(
            [str(tmp_path), str(Path(sys.executable).parent), os.environ["PATH"]]
        ),
        GH_STUB_DIR=str(store),
        GH_TOKEN="recording-client",
        PUBLISH_TAG="rolling",
        TAG="rolling",
        BLOCK="",
        LAYOUT="chip.gds",
        DECK="sky130",
        VERBS="drc,render",
        OUTPUT_DIR=str(out),
        FORK_PR="false",
        EVENT_NAME="push",
        REPO="fixture/chip",
        SHA="0" * 40,
        SERVER_URL="https://github.invalid",
        RUN_URL="https://github.invalid/test",
        GITHUB_OUTPUT=str(outputs_file),
        GITHUB_STEP_SUMMARY=str(tmp_path / "summary"),
    )

    def run(script):
        return subprocess.run(
            [*SHELL, "-c", script],
            cwd=tmp_path,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    producer = run("set -C\n" + steps["run-verbs"]["run"])
    assert producer.returncode == 0, producer.stderr
    outputs = dict(line.split("=", 1) for line in outputs_file.read_text().splitlines())
    assert outputs["overall-status"] == "1"  # The fixture has five DRC violations.
    if blocked:
        assert str(report) in producer.stderr
        assert json.loads(report.read_text()) == stale

    publisher = steps["publish-release"]
    for name, value in publisher["env"].items():
        binding = re.fullmatch(
            r"\$\{\{ steps\.run-verbs\.outputs\.([\w-]+) \}\}", value
        )
        if binding:
            env[name] = outputs.get(binding[1], "")
    published = run(publisher["run"])
    if blocked == "render":
        assert published.returncode != 0
        assert not (store / "log").exists()
        assert image.read_bytes() == STALE_PNG
    else:
        assert published.returncode == 0, published.stderr
        assert (
            (store / "assets/overview.png").read_bytes()
            == image.read_bytes()
            != STALE_PNG
        )
        notes = (store / "notes").read_text()
        assert (
            "**failed to run**" if blocked == "drc" else "**5 violations**"
        ) in notes
