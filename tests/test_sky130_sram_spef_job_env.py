"""Job-environment tests for `scripts/_sky130_sram_spef_job.py`, the job
half of the sky130 SRAM `post_route_spef` live benchmark (issue #9372).

What the driver needs around its two legs, each offline: the subprocess
runner's timeout (it kills the whole process group), the evidence registry
(only this run's files ship), the one-module check over two installed
wheels, the PDK root's resolution order, the image's identity and the
wheel-identity check that keeps a fleet job honest about its commit. The
verdict and the job's exit code are in
`tests/test_sky130_sram_spef_job_verdict.py`.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"


def _load(name: str):
    if name in sys.modules:  # the driver already imported this sibling
        return sys.modules[name]
    spec = importlib.util.spec_from_file_location(name, SCRIPTS_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


live = _load("_sky130_sram_spef_checks")
venv = _load("_klt_wheel_venv")  # the job and the driver import this sibling
job = _load("_sky130_sram_spef_job")
driver = _load("sky130_sram_spef_live_bench")


def test_run_cmd_captures_output_and_kills_the_whole_group_on_a_timeout(
    tmp_path,
):
    out, err = tmp_path / "out.log", tmp_path / "err.log"
    ok = job.run_cmd(
        [
            sys.executable,
            "-c",
            "import sys; print('hi'); print('there', file=sys.stderr)",
        ],
        cwd=tmp_path,
        stdout=out,
        stderr=err,
    )

    assert ok == {"exit_code": 0, "timeout": False, "wall_s": ok["wall_s"]}
    assert out.read_text() == "hi\n" and err.read_text() == "there\n"

    # A child the command leaves behind dies with the group, not after it.
    orphan = ["sleep", "9871"]
    out.write_text("earlier run")
    timed = job.run_cmd(
        [
            sys.executable,
            "-c",
            "import subprocess, time; "
            f"subprocess.Popen([{orphan[0]!r}, {orphan[1]!r}]); "
            "print('started', flush=True); time.sleep(600)",
        ],
        cwd=tmp_path,
        timeout=4,
        stdout=out,
    )

    assert timed["timeout"] is True and timed["exit_code"] is None
    assert out.read_text() == "started\n"  # truncated first, then this run's
    probe = job.run_cmd(["pgrep", "-f", " ".join(orphan)], cwd=tmp_path)
    assert probe["exit_code"] != 0


def test_collect_evidence_ships_only_this_runs_files(tmp_path, monkeypatch):
    job.start_evidence(tmp_path / "snap")
    (tmp_path / "a.json").write_text("{}")
    stale = tmp_path / "out" / "evidence" / "earlier.txt"
    stale.parent.mkdir(parents=True)
    stale.write_text("earlier run")
    job.keep(tmp_path / "a.json", "legs/after/leg.json")
    job.keep(tmp_path / "never-written.json", "legs/control/leg.json")

    manifest = job.collect_evidence(tmp_path / "out")

    assert [entry["name"] for entry in manifest] == ["evidence/legs/after/leg.json"]
    assert manifest[0]["sha256"] == live.sha256_file(tmp_path / "a.json")
    assert not stale.exists()


def test_a_kept_file_is_shipped_as_it_was_when_kept(tmp_path, monkeypatch):
    """The control leg rewrites the flow's SPEF in place: the copy kept for
    the after leg must be its own bytes, not whatever sits there later."""
    job.start_evidence(tmp_path / "snap")
    spef = tmp_path / "top_route.spef"
    spef.write_text("*VERSION after\n")
    job.keep(spef, "after/top_route.spef")
    spef.write_text("*VERSION control\n")
    job.keep(spef, "control/top_route.spef")

    job.collect_evidence(tmp_path / "out")

    assert (
        (tmp_path / "out/evidence/after/top_route.spef")
        .read_text()
        .startswith("*VERSION after")
    )
    assert (
        (tmp_path / "out/evidence/control/top_route.spef")
        .read_text()
        .startswith("*VERSION control")
    )


def test_control_cannot_inherit_pass_outputs_from_after(tmp_path, monkeypatch):
    flow = tmp_path / "route" / "flow"
    flow.mkdir(parents=True)
    for name in ("top.def", *driver._PASS_OUTPUTS):
        (flow / name).write_text("after")
    monkeypatch.setattr(
        driver,
        "run_cmd",
        lambda *a, **kw: {"exit_code": 0, "timeout": False, "wall_s": 1},
    )

    control = driver._leg(
        Path(sys.executable),
        "control",
        tmp_path / "request.json",
        tmp_path,
        resume=True,
        timeout=5,
    )

    assert control["files"] == {"top.def": live.sha256_file(flow / "top.def")}
    assert control["spef"] is None


def test_nothing_is_kept_before_the_registry_starts(tmp_path, monkeypatch):
    monkeypatch.setattr(job, "SNAPSHOT_DIR", None)
    monkeypatch.setattr(job, "EVIDENCE", [])
    (tmp_path / "a.json").write_text("{}")

    job.keep(tmp_path / "a.json", "a.json")

    assert job.EVIDENCE == []


def _fake_package(venv: Path, **modules: str) -> None:
    site = venv / "lib" / "python3.12" / "site-packages" / "klayout_tools"
    site.mkdir(parents=True, exist_ok=True)
    for name, text in modules.items():
        (site / name).parent.mkdir(parents=True, exist_ok=True)
        (site / name).write_text(text)


def test_wheel_diff_names_the_modules_two_wheels_differ_by(tmp_path):
    after, control = tmp_path / "a", tmp_path / "b"
    common = {"a.py": "1", "decks/d.py": "2", "_build_info.py": "after"}
    _fake_package(after, **common, **{"extract_fragment_resistance.py": "windowed"})
    _fake_package(control, **{**common, "_build_info.py": "control"})
    (control / "lib/python3.12/site-packages/klayout_tools/extra.py").write_text("x")
    # `klt version` compiles bytecode on its way in; it embeds each venv's
    # own paths and is not a difference between the wheels.
    _fake_package(after, **{"__pycache__/a.cpython-311.pyc": "bytes"})

    assert job.wheel_diff(after, control) == [
        "extra.py",
        "extract_fragment_resistance.py",
    ]


def test_resolve_pdk_root_prefers_the_given_root_then_the_image_then_ciel(
    tmp_path, monkeypatch
):
    python = tmp_path / "venv" / "bin" / "python"
    given = tmp_path / "pdk"
    assert job.resolve_pdk_root(python, explicit=given, log=[]) == (given, "--pdk-root")

    monkeypatch.setattr(
        job,
        "klt_json",
        lambda *_args, **_kw: (0, {"root": str(tmp_path / "opt")}),
    )
    assert job.resolve_pdk_root(python, explicit=None, log=[]) == (
        tmp_path / "opt",
        "klt pdk find",
    )

    monkeypatch.setattr(job, "klt_json", lambda *_args, **_kw: (1, {}))
    monkeypatch.setattr(job, "ensure_pdk", lambda *_args: tmp_path / "ciel")
    assert job.resolve_pdk_root(python, explicit=None, log=[]) == (
        tmp_path / "ciel",
        "ciel enable",
    )


def test_image_identity_reads_the_manifest_and_the_engine(tmp_path, monkeypatch):
    fake = tmp_path / "openroad"
    fake.write_text("#!/bin/sh\necho 'OpenROAD v26Q4-1310-g98c6045c72'\n")
    fake.chmod(0o755)
    monkeypatch.setattr(
        job.shutil, "which", lambda name: str(fake) if name == "openroad" else None
    )
    monkeypatch.setattr(
        job.Path, "is_file", lambda self: str(self) == "/etc/eda-batch-image.json"
    )
    monkeypatch.setattr(
        job.Path,
        "read_text",
        lambda self, **_kw: (
            '{"tools": {"openroad": "26Q4-1310"}, "schema": "eda-batch-image/1"}'
        ),
    )

    assert job.image_identity() == {
        "manifest": {"schema": "eda-batch-image/1", "tools": {"openroad": "26Q4-1310"}},
        "openroad_path": str(fake),
        "openroad_version": "OpenROAD v26Q4-1310-g98c6045c72",
    }


# -- the wheel-identity check --------------------------------------------------


def _identity_record(*, rs_commit, rs_src_sha256="a" * 64):
    """A record whose fixed wheel was built from ``"c" * 40``."""
    return {
        "job": {"rs_commit": rs_commit, "rs_src_sha256": rs_src_sha256},
        "wheels": {"after": {"version": {"git_commit": "c" * 40}}},
    }


def test_the_fixed_wheel_must_be_built_from_the_submitted_commit():
    driver._check_identity(_identity_record(rs_commit="c" * 40))

    with pytest.raises(RuntimeError, match="not the submitted commit"):
        driver._check_identity(_identity_record(rs_commit="d" * 40))


def test_a_fleet_job_submitted_without_a_commit_is_refused():
    """On the fleet the runner always exports ``RS_SRC_SHA256``; an empty
    ``RS_COMMIT`` then means the submitter was given no ``--commit``, and the
    wheel cannot be held to anything."""
    with pytest.raises(RuntimeError, match="without --commit"):
        driver._check_identity(_identity_record(rs_commit=None))


def test_a_local_run_needs_no_submitted_commit():
    driver._check_identity(_identity_record(rs_commit=None, rs_src_sha256=None))


def test_the_driver_binds_the_shared_wheel_venv_and_never_imports_klayout_tools():
    """The driver runs under the job interpreter before its venvs exist, so
    neither it nor its companions may import the image's own
    ``klayout_tools`` (the in-venv leg does, by design, and is not listed);
    and the venv each wheel installs into is the one shared with the gf180
    single-pin check, not a copy of it."""
    for name in (
        "sky130_sram_spef_live_bench",
        "_sky130_sram_spef_checks",
        "_sky130_sram_spef_job",
        "_sky130_sram_spef_verdict",
        "_klt_wheel_venv",
    ):
        source = (SCRIPTS_DIR / f"{name}.py").read_text()
        assert re.search(r"^\s*(?:from|import)\s+klayout_tools", source, re.M) is None

    assert driver.ensure_klt_venv is venv.ensure_klt_venv
    assert driver.wheel_expected_klayout is venv.wheel_expected_klayout
