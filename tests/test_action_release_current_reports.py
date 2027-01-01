"""Run the producer and rolling-release publisher with a surviving old report,
and under a recording ``klt`` (issue #8707).

The producer is the *real* ``run-verbs`` step body, executed the way GitHub
invokes a ``shell: bash`` composite step, with its ``env:`` resolved from the
manifest the way the runner does: an ``inputs.*`` binding takes the caller's
value or the input's declared default. The first case runs it with the real
``klt``; the others put a recording ``klt`` stub first on ``PATH`` so the exact
argv of every verb is observed, and model a native DRC run that never
finishes -- the ``--timeout-s`` bound the action forwarded is what ends it,
with the CLI's error on stderr and no report on stdout.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

from _release_publish_stub import ACTION, GH_STUB, PNG, REPO_ROOT, SHELL, STALE_PNG

ACTION_YAML = yaml.safe_load(ACTION.read_text())
STEPS = {step.get("id"): step for step in ACTION_YAML["runs"]["steps"]}

#: The recording ``klt``. Every invocation is appended to ``$KLT_STUB_DIR/log``
#: as a ``call`` line followed by one ``arg<TAB><value>`` line per argument, so
#: argument boundaries survive values with spaces. Each verb answers with a
#: JSON envelope and ``render`` writes the fixture image. ``KLT_STUB_TIMEOUT``
#: makes the native DRC run never finish, as a deck beyond the curated engine's
#: reach would not: the ``--timeout-s`` bound the action forwarded ends it,
#: with the CLI's own error on stderr and nothing on stdout.
KLT_STUB = r"""#!/usr/bin/env bash
set -uo pipefail
{ printf 'call\n'
  for arg in "$@"; do printf 'arg\t%s\n' "$arg"; done; } >>"$KLT_STUB_DIR/log"
verb="$1" layout="$2"
case "$verb" in
  drc)
    bound=""
    while [[ $# -gt 0 ]]; do [[ "$1" == "--timeout-s" ]] && bound="$2"; shift; done
    if [[ -n "${KLT_STUB_TIMEOUT:-}" ]]; then
      echo "klt: error: klayout did not complete within ${bound}s " \
        "(raise --timeout-s to allow more time)" >&2
      exit 1
    fi
    echo '{"status": "clean", "deck": "sky130", "violation_count": 0}'
    ;;
  precheck|layout-metrics) echo '{"status": "clean"}' ;;
  render)
    out=""
    while [[ $# -gt 0 ]]; do [[ "$1" == "-o" ]] && out="$2"; shift; done
    cp "$KLT_STUB_PNG" "$out/overview.png"
    printf '{"overview": "%s/overview.png", "file": "%s"}\n' "$out" "$layout"
    ;;
  *) echo "stub klt: unexpected '$verb'" >&2; exit 99 ;;
esac
"""

#: The ``drc`` invocation with no native input: the curated deck, exactly as
#: before issue #8707. The native inputs append to it.
CURATED_DRC = ["drc", "chip.gds", "--deck", "sky130", "--format", "json"]
NATIVE_DRC = ["drc", "chip.gds", "--format", "json"]

#: What the verbs beside ``drc`` receive, native inputs or not: the curated
#: ``deck`` alone.
CURATED_OTHERS = {
    "precheck": ["precheck", "chip.gds", "--deck", "sky130", "--format", "json"],
    "layout-metrics": [
        "layout-metrics",
        "chip",
        "--deck",
        "sky130",
        "--format",
        "json",
    ],
}
CURATED_RENDER = ["render", "chip.gds", "-o", "{renders}", "--format", "json"]


@dataclass
class Checkout:
    """A caller's workspace: the layout at the root, a *reused* output
    directory holding a previous run's PNG, a recording release client and,
    when requested, a recording ``klt`` first on ``PATH``."""

    tmp_path: Path
    inputs: dict[str, str]
    env: dict[str, str]
    out: Path
    store: Path
    klt_log: Path

    def run(self, script: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [*SHELL, "-c", script],
            cwd=self.tmp_path,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def bind(self, step_id: str, outputs: dict[str, str] | None = None) -> None:
        """Resolve the step's ``env:`` bindings: ``inputs.*`` to the caller's
        value or the declared default, ``steps.run-verbs.outputs.*`` to what
        the verb step wrote; the ``github.*`` ones stay the harness's own."""
        for name, value in STEPS[step_id]["env"].items():
            output = re.fullmatch(
                r"\$\{\{ steps\.run-verbs\.outputs\.([\w-]+) \}\}", value
            )
            if output:
                self.env[name] = (outputs or {}).get(output[1], "")
                continue
            binding = re.fullmatch(r"\$\{\{ inputs\.([\w-]+) \}\}", value)
            if binding:
                declared = ACTION_YAML["inputs"][binding[1]].get("default", "")
                self.env[name] = self.inputs.get(binding[1], declared)

    def produce(self, prefix: str = "") -> subprocess.CompletedProcess[str]:
        """Run the real verb step with its inputs bound."""
        self.bind("run-verbs")
        producer = self.run(prefix + STEPS["run-verbs"]["run"])
        assert producer.returncode == 0, producer.stderr
        return producer

    def publish(self, outputs: dict[str, str]) -> subprocess.CompletedProcess[str]:
        self.bind("publish-release", outputs)
        return self.run(STEPS["publish-release"]["run"])

    def outputs(self) -> dict[str, str]:
        """``$GITHUB_OUTPUT`` after the steps run so far, later values winning."""
        written = Path(self.env["GITHUB_OUTPUT"]).read_text()
        # ``name=value``, or ``name<<END`` before a multiline value and ``END``.
        entry = r"(?ms)^([\w-]+)(?:=([^\n]*)|<<(\w+)\n(.*?)\n?^\3)$"
        assert not re.sub(entry, "", written).strip(), f"malformed output: {written!r}"
        return {
            match[1]: match[4].strip() if match[3] else match[2]
            for match in re.finditer(entry, written)
        }

    def calls(self) -> dict[str, list[str]]:
        """The recorded ``klt`` invocations as ``{verb: argv}``."""
        calls: list[list[str]] = []
        for line in self.klt_log.read_text().splitlines():
            if line == "call":
                calls.append([])
            else:
                assert line.startswith("arg\t"), f"malformed klt stub log line {line!r}"
                calls[-1].append(line[4:])
        return {argv[0]: argv for argv in calls}

    def render_argv(self) -> list[str]:
        """The ``render`` invocation this workspace's verb step makes."""
        return [arg.format(renders=f"{self.out}/renders") for arg in CURATED_RENDER]


def _checkout(
    tmp_path: Path, inputs: dict[str, str] | None = None, *, recording_klt: bool = False
) -> Checkout:
    """A caller's workspace running ``drc,render`` with publishing on."""
    (tmp_path / "chip.gds").write_bytes(
        (REPO_ROOT / "examples/drc/example.gds").read_bytes()
    )
    out = tmp_path / "out"
    (out / "renders").mkdir(parents=True)
    (out / "renders/overview.png").write_bytes(STALE_PNG)
    store = tmp_path / "release"
    (store / "assets").mkdir(parents=True)
    gh = tmp_path / "gh"
    gh.write_text(GH_STUB)
    gh.chmod(0o755)
    klt_log = tmp_path / "klt-stub" / "log"
    stub_env = {}
    if recording_klt:
        klt = tmp_path / "klt"
        klt.write_text(KLT_STUB)
        klt.chmod(0o755)
        klt_log.parent.mkdir()
        (tmp_path / "render.png").write_bytes(PNG)
        stub_env = {
            "KLT_STUB_DIR": str(klt_log.parent),
            "KLT_STUB_PNG": str(tmp_path / "render.png"),
        }
    env = dict(
        os.environ,
        PATH=os.pathsep.join(
            [str(tmp_path), str(Path(sys.executable).parent), os.environ["PATH"]]
        ),
        GH_STUB_DIR=str(store),
        GH_TOKEN="recording-client",
        FORK_PR="false",
        EVENT_NAME="push",
        REPO="fixture/chip",
        SHA="0" * 40,
        SERVER_URL="https://github.invalid",
        RUN_URL="https://github.invalid/test",
        GITHUB_OUTPUT=str(tmp_path / "github-output"),
        GITHUB_STEP_SUMMARY=str(tmp_path / "summary"),
        **stub_env,
    )
    return Checkout(
        tmp_path=tmp_path,
        inputs={
            "layout": "chip.gds",
            "verbs": "drc,render",
            "output-dir": str(out),
            "publish-release-tag": "rolling",
            **(inputs or {}),
        },
        env=env,
        out=out,
        store=store,
        klt_log=klt_log,
    )


@pytest.mark.parametrize("blocked", ["render", "drc", None])
def test_publish_uses_reports_from_this_invocation(tmp_path, blocked):
    work = _checkout(tmp_path)
    report = work.out / f"{blocked}.json"

    # Noclobber rejects this redirection even when pytest runs as root. The
    # old JSON stays readable and valid, as on a runner with a read-only report.
    if blocked:
        stale = (
            {"overview": str(work.out / "renders/overview.png")}
            if blocked == "render"
            else {"status": "clean", "deck": "sky130", "violation_count": 0}
        )
        report.write_text(json.dumps(stale))
    # Another layout's leftovers, which no verb of this run writes.
    (work.out / "precheck.json").write_text('{"status": "clean"}')
    (work.out / "renders/235_4.png").write_bytes(STALE_PNG)

    producer = work.produce(prefix="set -C\n")
    outputs = work.outputs()
    assert outputs["overall-status"] == "1"  # The fixture has five DRC violations.
    if blocked:
        assert str(report) in producer.stderr
        assert json.loads(report.read_text()) == stale
        assert f"::error::klt-action: could not write {report}" in producer.stderr
    # The uploads take these lists, so nothing left over can reach an artifact.
    assert outputs["json-files"].splitlines() == [
        str(work.out / f"{verb}.json") for verb in ("drc", "render") if verb != blocked
    ]
    images = {Path(name).name for name in outputs["render-files"].splitlines()}
    if blocked == "render":
        assert not images
    else:
        assert {"overview.png", "68_20.png"} <= images and "235_4.png" not in images

    published = work.publish(outputs)
    image = work.out / "renders/overview.png"
    if blocked == "render":
        assert published.returncode != 0
        assert not (work.store / "log").exists()
        assert image.read_bytes() == STALE_PNG
    else:
        assert published.returncode == 0, published.stderr
        assert (
            (work.store / "assets/overview.png").read_bytes()
            == image.read_bytes()
            != STALE_PNG
        )
        assert ("**failed to run**" if blocked == "drc" else "**5 violations**") in (
            work.store / "notes"
        ).read_text()


@pytest.mark.parametrize(
    ("native", "drc_prefix", "appended"),
    [
        pytest.param({}, CURATED_DRC, [], id="curated-default"),
        pytest.param(
            {"drc-engine": "both"},
            CURATED_DRC,
            ["--engine", "both"],
            id="both-keeps-curated-deck",
        ),
        pytest.param(
            {
                "drc-engine": "klayout",
                "drc-deck-file": "decks/my deck.drc",
                "drc-deck-vars": "FEOL=1\n\nMETAL_STACK=metal 5 with spaces\n   \n",
                "drc-timeout-s": "60",
            },
            NATIVE_DRC,
            [
                "--engine",
                "klayout",
                "--deck-file",
                "decks/my deck.drc",
                "--deck-var",
                "FEOL=1",
                "--deck-var",
                "METAL_STACK=metal 5 with spaces",
                "--timeout-s",
                "60",
            ],
            id="deck-file-deck-vars-timeout",
        ),
        pytest.param(
            {
                "drc-engine": "klayout",
                "drc-pdk": "gf180mcuD",
                "drc-pdk-root": "/opt/pdks",
            },
            NATIVE_DRC,
            ["--engine", "klayout", "--pdk", "gf180mcuD", "--pdk-root", "/opt/pdks"],
            id="pdk-discovery",
        ),
    ],
)
def test_native_drc_options_reach_the_drc_verb_alone(
    tmp_path, native, drc_prefix, appended
):
    work = _checkout(
        tmp_path,
        {"verbs": "drc,precheck,layout-metrics,render", "block": "chip", **native},
        recording_klt=True,
    )
    work.produce()
    calls = work.calls()
    assert calls["drc"] == drc_prefix + appended
    for verb, argv in CURATED_OTHERS.items():
        assert calls[verb] == argv
    assert calls["render"] == work.render_argv()
    assert work.outputs()["overall-status"] == "0"


@pytest.mark.parametrize(("fail_on_findings", "exits"), [("true", 1), ("false", 0)])
def test_native_drc_timeout_still_renders_and_publishes_failed_to_run(
    tmp_path, fail_on_findings, exits
):
    work = _checkout(
        tmp_path,
        {
            "drc-engine": "klayout",
            "drc-deck-file": "deck.drc",
            "drc-timeout-s": "30",
            "fail-on-findings": fail_on_findings,
        },
        recording_klt=True,
    )
    # The native deck never returns; only the bound ends it.
    work.env["KLT_STUB_TIMEOUT"] = "1"

    producer = work.produce()
    assert "klt drc exited 1" in producer.stdout
    # The bound reached the CLI.
    assert "klayout did not complete within 30s" in producer.stderr
    # No report, so no stale or partial verdict can stand in for one.
    assert (work.out / "drc.json").read_bytes() == b""
    assert work.calls()["render"] == work.render_argv()
    outputs = work.outputs()
    assert outputs["overall-status"] == "1"

    published = work.publish(outputs)
    assert published.returncode == 0, published.stderr
    image = work.out / "renders/overview.png"
    assert (
        (work.store / "assets/overview.png").read_bytes()
        == image.read_bytes()
        != STALE_PNG
    )
    assert "**failed to run**" in (work.store / "notes").read_text()

    work.bind("evaluate", outputs)
    evaluation = work.run(STEPS["evaluate"]["run"])
    assert evaluation.returncode == exits
    assert work.outputs()["status"] == "failure"
