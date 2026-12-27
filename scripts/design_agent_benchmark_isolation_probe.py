"""Probe and audit the filesystem and tool access of a layout benchmark arm."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from design_agent_benchmark_isolation import IsolationSpec


#: The host's own ``klt``, found from the harness's PATH: what no arm may run.
HOST_KLT = shutil.which("klt") or ""


PROBE_SOURCE = r"""
import importlib, json, os, shutil, subprocess, sys

def reaches(fn):
    try:
        fn()
        return True
    except Exception:
        return False

(klt_absolute, reference, recipe, package, skills, user_config,
     shim_python) = sys.argv[1:8]
def run_klt():
    subprocess.run(
        [klt_absolute, "--version"], capture_output=True, timeout=120, check=True
    )

def run_pdk():
    # The shim's own interpreter and PDK resolver, run where the shim would
    # run: both are readable in the klt arm only, and no call is recorded.
    code = (
        "import sys; sys.path.insert(0, " + repr(os.path.dirname(package)) + "); "
        "from klayout_tools.pdk import find_pdk_for_deck; find_pdk_for_deck('sky130A')"
    )
    subprocess.run(
        [shim_python, "-c", code], capture_output=True, timeout=300, check=True
    )

def run_path_klt():
    # --version passes the shim unrecorded, so the probe leaves no tool call
    subprocess.run(["klt", "--version"], capture_output=True, timeout=300, check=True)

out = {
    "python": sys.executable,
    "klt_on_path": shutil.which("klt") is not None,
    "klt_on_path_runs": reaches(run_path_klt),
    "klt_pdk_resolves": reaches(run_pdk),
    "klt_absolute_runs": reaches(run_klt),
    "klayout_tools_imports": reaches(lambda: importlib.import_module("klayout_tools")),
    "pya_imports": reaches(lambda: importlib.import_module("klayout.db")),
    "reference_layout_readable": reaches(lambda: open(reference, "rb").read(1)),
    "recipe_readable": reaches(lambda: open(recipe, "rb").read(1)),
    "package_dir_readable": reaches(lambda: os.listdir(package)),
    "skills_dir_readable": reaches(lambda: os.listdir(skills)),
    "user_agent_config_readable": reaches(lambda: os.listdir(user_config)),
    "tools_on_path": {
        t: shutil.which(t) is not None
        for t in ("python3", "magic", "netgen", "ngspice", "bash")
    },
    "installers_on_path": {
        t: shutil.which(t) is not None
        for t in ("pip", "uv", "uvx", "pipx", "npm", "npx", "curl", "wget", "git")
    },
}
print("PROBE " + json.dumps(out, sort_keys=True))
"""


_PROBE_LINE = re.compile(r"^PROBE (\{.*\})$")


def probe_isolation(spec: IsolationSpec) -> dict[str, Any]:
    """Run the probe under exactly the restriction and environment the agent
    will get, and return what it could reach. With no Landlock the probe is
    not run: nothing is confined, so there is nothing to record but that."""
    from design_agent_benchmark_isolation import (
        IsolationError,
        apply_landlock,
        landlock_available,
    )

    if not landlock_available():
        return {"mechanism": "none", "ran": False, "note": "kernel has no Landlock"}
    script = spec.tmp / "isolation-probe.py"
    script.write_text(PROBE_SOURCE)
    args = [
        spec.probe_paths.get(k, str(spec.tmp / "absent"))
        for k in (
            "klt_absolute",
            "reference",
            "recipe",
            "package",
            "skills",
            "user_config",
        )
        # Not resolved: the venv entry itself, which knows its own site-packages.
    ] + [sys.executable]
    cmd = [str(spec.bin_dir / "python3"), str(script), *args]

    def restrict() -> None:
        roots = spec.restrict()
        apply_landlock(
            [p for p, mode in roots if mode == "ro"],
            [p for p, mode in roots if mode == "rw"],
            [p for p, mode in roots if mode == "ls"],
        )

    try:
        proc = subprocess.run(  # -- the harness's own probe, never agent input
            cmd,
            cwd=str(spec.sandbox),
            env=spec.environment(),
            preexec_fn=restrict,
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError) as exc:
        raise IsolationError(f"isolation probe could not run: {exc}") from exc
    if proc.returncode != 0:
        raise IsolationError(
            f"isolation probe exited {proc.returncode}: {proc.stderr.strip()[-500:]}"
        )
    for line in proc.stdout.splitlines():
        match = _PROBE_LINE.match(line)
        if match:
            return {"mechanism": "landlock", "ran": True, **json.loads(match.group(1))}
    raise IsolationError("isolation probe printed no result")


def host_klt_in_venv() -> bool:
    """Whether the klt found on the host is the benchmark venv's own entry
    script (an editable install puts one in ``.venv/bin``). The klt arm's
    shim needs that venv readable, so this one is reachable there."""
    if not HOST_KLT:
        return False
    return Path(HOST_KLT).resolve().is_relative_to(Path(sys.prefix).resolve())


def probe_failures(
    probe: dict[str, Any], arm: str, klt_arm: str, host_klt_in_venv: bool = False
) -> list[str]:
    """What the probe reached that the protocol forbids for ``arm``. Empty
    means the wall held. ``host_klt_in_venv``: the klt found on the host is
    the benchmark venv's own entry script, which the klt arm's shim needs
    readable -- then it may run there, and the transcript audit is what
    catches a session calling it by path."""
    if not probe.get("ran"):
        return []
    unreachable = {
        "klt_absolute_runs": "the host klt ran",
        "klayout_tools_imports": "klayout_tools was importable",
        "reference_layout_readable": "a reference layout was readable",
        "recipe_readable": "a generator recipe was readable",
        "skills_dir_readable": "an agent skills directory was readable",
        "user_agent_config_readable": "the user's agent config was readable",
    }
    failures = [why for key, why in unreachable.items() if probe.get(key)]
    if host_klt_in_venv and arm == klt_arm:
        failures = [f for f in failures if f != "the host klt ran"]
    if not probe.get("pya_imports"):
        failures.append("pya (klayout.db) was not importable")
    missing = [t for t, ok in probe.get("tools_on_path", {}).items() if not ok]
    if missing:
        failures.append(f"tools missing from PATH: {', '.join(missing)}")
    present = [t for t, ok in probe.get("installers_on_path", {}).items() if ok]
    if present:
        failures.append(f"package installers on PATH: {', '.join(present)}")
    return failures + _arm_probe_failures(probe, uses_klt=arm == klt_arm)


def _arm_probe_failures(probe: dict[str, Any], *, uses_klt: bool) -> list[str]:
    failures: list[str] = []
    if uses_klt:
        if not probe.get("klt_on_path") or not probe.get("klt_on_path_runs"):
            failures.append("the arm's klt shim is not on PATH or does not run")
        if not probe.get("klt_pdk_resolves"):
            failures.append("klt could not resolve the PDK under the restriction")
    else:
        if probe.get("klt_on_path") or probe.get("klt_on_path_runs"):
            failures.append("klt is on PATH")
        if probe.get("package_dir_readable"):
            failures.append("the klayout_tools package directory was readable")
    return failures
