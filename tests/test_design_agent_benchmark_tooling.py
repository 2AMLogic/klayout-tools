"""Tests for layout protocol 2.0.0's executor (issue #10783): the klt and
bare arms, the isolation each session runs under, and what a run records.

Every provider here is a stub, so no test needs a credential. The scorer is
real -- ``klt drc`` / ``klt lvs`` plus Magic and Netgen on the frozen
``nfet-unit`` task -- because "both arms are scored by the same code outside
the workspace" is the point. Tests that need Landlock skip on a kernel
without it; the executor then records that nothing was confined.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"
sys.path.insert(0, str(SCRIPTS_DIR))

import design_agent_benchmark_isolation as iso  # noqa: E402
import design_agent_benchmark_layout as layout  # noqa: E402
import design_agent_benchmark_layout_exec as ex  # noqa: E402
import design_agent_benchmark_layout_report as report  # noqa: E402

REPO_ROOT = Path(__file__).parent.parent
CORPUS = REPO_ROOT / "benchmarks" / "design-agent" / "layout-corpus"
TASK_ID = "nfet-unit"
SCRIPT = REPO_ROOT / "scripts" / "design_agent_benchmark.py"
FORBIDDEN = (
    "klt_absolute_runs",
    "klayout_tools_imports",
    "reference_layout_readable",
    "recipe_readable",
    "skills_dir_readable",
    "user_agent_config_readable",
)


def _tools_available() -> bool:
    from klayout_tools import pdk

    try:
        pdk.find_pdk("sky130A")
    except pdk.PdkNotFoundError:
        return False
    return all(shutil.which(tool) for tool in ("magic", "netgen", "ngspice"))


needs_tools = pytest.mark.skipif(
    not _tools_available(), reason="magic, netgen, ngspice or the sky130A PDK missing"
)
needs_landlock = pytest.mark.skipif(
    not iso.landlock_available(), reason="kernel has no Landlock"
)


@pytest.fixture(scope="module")
def protocol() -> dict[str, Any]:
    return layout.load_protocol(layout.DEFAULT_V2_PROTOCOL_PATH)


@pytest.fixture(scope="module")
def tasks() -> dict[str, dict[str, Any]]:
    return ex.load_tasks(CORPUS, REPO_ROOT, [TASK_ID])


@pytest.fixture(scope="module")
def bare_layout(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A valid layout made outside any sandbox: what a bare agent is stubbed
    to have drawn with Python."""
    tmp = tmp_path_factory.mktemp("bare-layout")
    recipe = json.loads((REPO_ROOT / _task()["generator_recipe"]["path"]).read_text())
    return layout.run_recipe(recipe, tmp)


def _task() -> dict[str, Any]:
    return json.loads((CORPUS / TASK_ID / "task.json").read_text())


def _klt_gen(session: ex.LayoutSession) -> int:
    step = json.loads(
        (REPO_ROOT / session.task["generator_recipe"]["path"]).read_text()
    )["steps"][0]
    return session.klt(
        [
            "gen",
            step["generator"],
            "--params",
            json.dumps(step["params"]),
            "--cell-name",
            step["cell_name"],
            "--pdk",
            "sky130A",
            "-o",
            str(session.deliverable),
            "--format",
            "json",
        ]
    )


def stub_provider(bare_layout: Path) -> ex.LayoutProvider:
    def provider(session: ex.LayoutSession) -> ex.LayoutSubmission:
        if session.arm == layout.KLT_ARM:
            assert (session.workdir / "bin" / "klt").is_file()
            _klt_gen(session)
            return ex.LayoutSubmission(gds=session.deliverable, usage={"tool_calls": 1})
        assert not (session.workdir / "bin").exists()
        shutil.copyfile(bare_layout, session.deliverable)
        return ex.LayoutSubmission(
            gds=session.deliverable,
            usage={"input_tokens": 10, "output_tokens": 2, "tool_calls": 1, "turns": 1},
        )

    return provider


def _sweep(
    tmp_path: Path,
    protocol: dict[str, Any],
    tasks: dict[str, dict[str, Any]],
    provider: ex.LayoutProvider,
    **kwargs: Any,
) -> dict[str, Any]:
    return ex.run_layout_benchmark(
        protocol=protocol,
        tasks=tasks,
        agents=[(ex.AgentSpec("stub", "reference", None), provider)],
        out_dir=tmp_path / "out",
        repo_root=REPO_ROOT,
        **kwargs,
    )


def _by_arm(out: Path) -> dict[str, dict[str, Any]]:
    return {r["arm"]: r for r in ex.load_runs(out)}


@pytest.fixture(scope="module")
def sweep(
    tmp_path_factory: pytest.TempPathFactory,
    protocol: dict[str, Any],
    tasks: dict[str, dict[str, Any]],
    bare_layout: Path,
) -> tuple[Path, dict[str, dict[str, Any]]]:
    tmp = tmp_path_factory.mktemp("tooling")
    _sweep(tmp, protocol, tasks, stub_provider(bare_layout))
    return tmp / "out", _by_arm(tmp / "out")


# --------------------------------------------------------------------------
# One executor, two arms, one gate
# --------------------------------------------------------------------------


@needs_tools
def test_both_arms_are_scored_by_the_same_gate_outside_the_sandbox(
    sweep: tuple[Path, dict[str, dict[str, Any]]], protocol: dict[str, Any]
) -> None:
    out, runs = sweep
    assert set(runs) == {"klt", "bare"}
    for run in runs.values():
        assert run["status"] == "valid", run["notes"]
        assert run["score"]["area_um2"] > 0
        external = run["validity"]["external"]
        assert external["drc"]["status"] == "clean"
        assert external["lvs"]["status"] == "match"
        assert (
            external["drc"]["tool"] == "magic" and external["lvs"]["tool"] == "netgen"
        )
        assert external["drc"]["waives"] == sorted(layout.waived_rules(protocol))
        for report_part in (
            run["validity"]["drc"],
            run["validity"]["lvs"],
            *external.values(),
        ):
            assert report_part["gds_sha256"] == run["artifact"]["gds_sha256"]
        assert external["lvs"]["netlist_sha256"] == _task()["frozen_netlist"]["sha256"]
        assert not (out / "runs" / run["run_id"] / "sandbox" / "score").exists()
    assert layout.validate_run_set(list(runs.values()))["valid"]


@needs_tools
def test_only_the_klt_arm_sandbox_holds_a_klt(
    sweep: tuple[Path, dict[str, dict[str, Any]]],
) -> None:
    out, runs = sweep
    klt_sandbox = out / "runs" / runs["klt"]["run_id"] / "sandbox"
    bare_sandbox = out / "runs" / runs["bare"]["run_id"] / "sandbox"
    assert (klt_sandbox / "bin" / "klt").is_file()
    assert not (bare_sandbox / "bin").exists()
    assert runs["klt"]["tool_calls"] == [
        {"seq": 1, "phase": "build", "verb": "gen", "class": "generate", "exit_code": 0}
    ]
    assert runs["bare"]["tool_calls"] == []
    for sandbox in (klt_sandbox, bare_sandbox):
        assert sorted(p.name for p in sandbox.iterdir() if p.is_file()) == [
            "layout.gds",
            "netlist.spice",
        ]


@needs_tools
def test_isolation_probe_is_recorded_before_the_agent_ran(
    sweep: tuple[Path, dict[str, dict[str, Any]]],
) -> None:
    _, runs = sweep
    for run in runs.values():
        probe = run["diagnostics"]["isolation"]
        assert probe["ran"] is iso.landlock_available()
        assert probe["mechanism"] == ("landlock" if probe["ran"] else "none")
        if not probe["ran"]:
            continue
        # In the klt arm the venv's own klt entry is readable (the shim needs
        # the venv), so only the bare arm must find the host klt unreachable.
        forbidden = FORBIDDEN if run["arm"] == "bare" else FORBIDDEN[1:]
        assert not any(probe[key] for key in forbidden), probe
        assert probe["pya_imports"] and all(probe["tools_on_path"].values())
        assert not any(probe["installers_on_path"].values())
        assert probe["klt_on_path_runs"] is (run["arm"] == layout.KLT_ARM)
    assert runs["bare"]["diagnostics"]["isolation"]["package_dir_readable"] is False


@needs_tools
def test_the_report_shows_pass_rate_tokens_time_and_klt_commands(
    sweep: tuple[Path, dict[str, dict[str, Any]]], protocol: dict[str, Any]
) -> None:
    out, _ = sweep
    document = report.report_from_dir(out, protocol)
    assert document["integrity"]["valid"]
    tables = {t["arm"]: t for t in document["tables"]}
    assert set(tables) == {"klt", "bare"}
    assert all(t["pass_rate"] == 1.0 and t["runs"] == 1 for t in tables.values())
    assert tables["bare"]["cost"]["input_tokens"] == 10
    assert tables["bare"]["cost"]["output_tokens"] == 2
    assert (
        tables["klt"]["klt_verbs"] == {"gen": 1} and tables["bare"]["klt_verbs"] == {}
    )
    assert tables["klt"]["cost"]["runtime_s_total"] > 0
    (comparison,) = document["comparisons"]
    assert (comparison["arm"], comparison["baseline"]) == ("klt", "bare")
    assert comparison["geomean_ratio"] == 1.0
    assert {r["arm"] for r in document["runs"]} == {"klt", "bare"}
    assert "klt verbs" in report.to_markdown(document)


@needs_tools
def test_reference_provider_runs_the_klt_arm_and_refuses_the_bare_arm(
    tmp_path: Path, protocol: dict[str, Any], tasks: dict[str, dict[str, Any]]
) -> None:
    out = tmp_path / "out"
    ex.run_layout_benchmark(
        protocol=protocol,
        tasks=tasks,
        agents=[
            (ex.AgentSpec("reference", "reference", None), ex.reference_layout_provider)
        ],
        out_dir=out,
        repo_root=REPO_ROOT,
    )
    runs = _by_arm(out)
    assert runs["klt"]["status"] == "valid"
    assert runs["bare"]["status"] == "agent_error"
    assert "no bare-arm solution" in runs["bare"]["notes"]


def test_sweep_refuses_an_arm_the_protocol_does_not_declare(
    tmp_path: Path, protocol: dict[str, Any], tasks: dict[str, dict[str, Any]]
) -> None:
    with pytest.raises(ex.LayoutExecutorError, match="not declared by protocol"):
        _sweep(
            tmp_path,
            protocol,
            tasks,
            lambda s: ex.LayoutSubmission(None),
            arms=["draw-only"],
        )


@needs_tools
def test_run_validate_and_report_cli_speak_protocol_v2(
    tmp_path: Path, protocol: dict[str, Any]
) -> None:
    out = tmp_path / "out"
    v2 = str(layout.DEFAULT_V2_PROTOCOL_PATH)

    def run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args], capture_output=True, text=True, check=False  # noqa: E501
        )  # fmt: skip

    bad = run(
        "run-layout", "--protocol", v2, "--out-dir", str(out), "--arm", "gen-only"
    )
    assert bad.returncode == 1 and "not declared" in bad.stderr
    ok = run(
        "run-layout", "--protocol", v2, "--out-dir", str(out), "--task", TASK_ID,
        "--arm", "klt", "--model", "some-model",
    )  # fmt: skip
    assert ok.returncode == 0, ok.stderr
    (record,) = ex.load_runs(out)
    assert record["arm"] == "klt" and record["agent"]["model"] == "some-model"
    assert (
        run(
            "validate-layout", "--protocol", v2, "--runs", str(out / "runs.jsonl")
        ).returncode
        == 0
    )
    assert run("report-layout", "--protocol", v2, "--out-dir", str(out)).returncode == 0
    assert run("validate-layout", "--runs", str(out / "runs.jsonl")).returncode == 1


# --------------------------------------------------------------------------
# The isolation pieces on their own
# --------------------------------------------------------------------------


def test_agent_environment_is_an_allow_list(tmp_path: Path) -> None:
    spec = iso.IsolationSpec(
        sandbox=tmp_path / "s",
        bin_dir=tmp_path / "bin",
        home=tmp_path / "home",
        config_dir=tmp_path / "cfg",
        tmp=tmp_path / "tmp",
    )
    os.environ["LOOM_LEAK"] = "1"
    os.environ["KLT_SIM_BACKEND"] = "batch"
    os.environ["ANTHROPIC_BASE_URL"] = "https://example.invalid"
    try:
        env = spec.environment()
    finally:
        del (
            os.environ["LOOM_LEAK"],
            os.environ["KLT_SIM_BACKEND"],
            os.environ["ANTHROPIC_BASE_URL"],
        )
    assert env["PATH"] == str(tmp_path / "bin") and env["HOME"] == str(
        tmp_path / "home"
    )
    assert "LOOM_LEAK" not in env and "KLT_SIM_BACKEND" not in env
    assert env["ANTHROPIC_BASE_URL"] == "https://example.invalid"
    assert set(spec.writable()) == {tmp_path / n for n in ("s", "home", "cfg", "tmp")}


def test_probe_failures_name_what_was_reached() -> None:
    good = {
        "ran": True,
        "pya_imports": True,
        "tools_on_path": {"bash": True},
        "klt_on_path": True,
        "klt_on_path_runs": True,
        "klt_pdk_resolves": True,
    }
    assert iso.probe_failures(good, "klt", "klt") == []
    assert iso.probe_failures(good, "bare", "klt") == ["klt is on PATH"]
    assert iso.probe_failures({**good, "klt_on_path_runs": False}, "klt", "klt") == [
        "the arm's klt shim is not on PATH or does not run"
    ]
    assert iso.probe_failures(
        {**good, "reference_layout_readable": True}, "klt", "klt"
    ) == ["a reference layout was readable"]
    assert iso.probe_failures({"ran": False}, "bare", "klt") == []
    host = {**good, "klt_absolute_runs": True}
    assert "the host klt ran" in iso.probe_failures(host, "klt", "klt")
    assert iso.probe_failures(host, "klt", "klt", host_klt_in_venv=True) == []
    assert "the host klt ran" in iso.probe_failures(host, "bare", "klt", True)
    assert iso.probe_failures({**good, "klt_pdk_resolves": False}, "klt", "klt") == [
        "klt could not resolve the PDK under the restriction"
    ]
    bad = {
        "ran": True,
        "installers_on_path": {"uv": True},
        "tools_on_path": {"magic": False},
    }
    assert iso.probe_failures(bad, "bare", "klt") == [
        "pya (klayout.db) was not importable",
        "tools missing from PATH: magic",
        "package installers on PATH: uv",
    ]


@needs_landlock
def test_landlock_denies_everything_outside_the_roots(tmp_path: Path) -> None:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("outside the allowed roots")
    inside = subprocess.run(
        [sys.executable, "-c", _LANDLOCK_PROBE, str(outside), str(allowed)],
        preexec_fn=lambda: iso.apply_landlock(
            [allowed, Path(sys.prefix), Path(sys.base_prefix)], [allowed]
        ),
        capture_output=True,
        text=True,
        check=True,
    )
    assert inside.stdout.splitlines() == ["denied-outside", "ok-inside"]
    assert (allowed / "x").read_text() == "1"


_LANDLOCK_PROBE = """
import sys
from pathlib import Path

outside, allowed = map(Path, sys.argv[1:])
try:
    outside.read_text()
    print("leaked")
except PermissionError:
    print("denied-outside")
(allowed / "x").write_text("1")
print("ok-inside")
"""


def test_build_toolchain_links_no_installer_and_no_klt(tmp_path: Path) -> None:
    if not all(shutil.which(t) for t in iso.EDA_PROGRAMS):
        pytest.skip("EDA tools missing")
    spec = iso.build_toolchain(tmp_path)
    names = {p.name for p in spec["bin"].iterdir()}
    assert not names & {"klt", "pip", "uv", "curl", "wget", "git", "npm"}
    assert {"bash", "python3", "magic", "netgen", "ngspice"} <= names
    out = subprocess.run(
        [str(spec["bin"] / "python3"), "-c", "import klayout.db, sys; print(sys.prefix)"],  # noqa: E501
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    assert out.stdout.strip() == str(spec["venv"])
