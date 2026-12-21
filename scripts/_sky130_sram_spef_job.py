"""The job environment for the sky130 SRAM `post_route_spef` live benchmark
(#9372).

Companion of ``scripts/sky130_sram_spef_live_bench.py``: what the driver
needs to run two pinned ``klt`` wheels against a real sky130A install on a
Spot ``repo-script`` job -- the subprocess runner, the wheels' venvs, the
ciel-provisioned PDK, the evidence registry and the one-module check that
says what the two wheels differ by -- kept apart from the pure checks
(``_sky130_sram_spef_checks.py``) so each file stays under the per-file size
ratchet.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from _sky130_sram_spef_checks import (
    CIEL_VERSION,
    PDK_LIBRARIES,
    PDK_VARIANT,
    SKY130_OPEN_PDKS,
    sha256_file,
    wheel_expected_klayout,
)

#: ``(snapshot, name under evidence/)`` pairs the run produced, for
#: :func:`collect_evidence`.
EVIDENCE: list[tuple[Path, str]] = []
#: Where :func:`keep` copies a file the moment it is kept. The driver sets it
#: at start; ``None`` keeps nothing.
SNAPSHOT_DIR: Path | None = None


def start_evidence(snapshot_dir: Path) -> None:
    """Start this run's evidence registry: where :func:`keep` copies to, and
    nothing kept yet."""
    global SNAPSHOT_DIR
    SNAPSHOT_DIR = snapshot_dir
    EVIDENCE.clear()


def keep(path: Path | str | None, name: str) -> None:
    """Remember ``path`` as evidence by copying it **now**. The control leg
    rewrites the flow's own SPEF, SDF and SPICE in place, so a file kept for
    the after leg would otherwise be read again after the control leg ran
    and shipped under the wrong name. One a step did not write is skipped."""
    if not path or not Path(path).is_file() or SNAPSHOT_DIR is None:
        return
    target = SNAPSHOT_DIR / name
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(path, target)
    EVIDENCE.append((target, name))


def collect_evidence(record_dir: Path) -> list[dict[str, Any]]:
    """Copy every kept file under ``record_dir/evidence/`` -- inside the
    job's declared output, so the evidence travels with the record -- and
    return ``name``, ``sha256`` and ``size`` for each, sorted by name. The
    directory is this driver's own: it is emptied first, so a file an earlier
    run left there is not shipped beside a manifest that does not list it."""
    shutil.rmtree(record_dir / "evidence", ignore_errors=True)
    manifest = []
    for source, name in EVIDENCE:
        target = record_dir / "evidence" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        manifest.append(
            {
                "name": f"evidence/{name}",
                "sha256": sha256_file(target),
                "size": target.stat().st_size,
            }
        )
    return sorted(manifest, key=lambda entry: entry["name"])


def run_cmd(
    argv: list[str],
    *,
    cwd: Path,
    timeout: float | None = None,
    stdout: Path | None = None,
    stderr: Path | None = None,
) -> dict[str, Any]:
    """``argv`` with its output in files (``stdout``/``stderr`` when given,
    else discarded): the exit code and the wall time. On a timeout the whole
    process group is killed -- a leg's ``openroad`` must not outlive it --
    and ``timeout`` is set in place of a code. The files are truncated first,
    so what they hold afterwards was written by this run."""
    for path in (stdout, stderr):
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"")
    started = time.monotonic()
    with contextlib.ExitStack() as stack:
        out = stack.enter_context(open(stdout, "wb")) if stdout else subprocess.DEVNULL
        err = stack.enter_context(open(stderr, "wb")) if stderr else subprocess.DEVNULL
        proc = subprocess.Popen(
            argv,
            cwd=str(cwd),
            stdout=out,
            stderr=err,
            start_new_session=True,
        )
        try:
            code: int | None = proc.wait(timeout=timeout)
            timed_out = False
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            code, timed_out = None, True
    return {
        "exit_code": code,
        "timeout": timed_out,
        "wall_s": round(time.monotonic() - started, 1),
    }


def ensure_klt_venv(wheel: Path, venv: Path, log: list[str]) -> Path:
    """A throwaway venv with the shipped wheel installed (its dependencies
    from PyPI, KLayout pinned to the wheel's expected engine). Returns the
    venv's interpreter. Nothing under the image's own tool paths is touched."""
    if (venv / "bin" / "python").is_file():
        shutil.rmtree(venv)
    venv.parent.mkdir(parents=True, exist_ok=True)
    pins = [str(wheel)]
    expected = wheel_expected_klayout(wheel)
    if expected:
        pins.append(f"klayout=={expected}")
    for command in (
        [sys.executable, "-m", "venv", str(venv)],
        [str(venv / "bin" / "python"), "-m", "pip", "install", "--quiet", *pins],
    ):
        proc = subprocess.run(command, capture_output=True, text=True)
        log.append(f"$ {' '.join(command)}\n{proc.stdout[-1500:]}{proc.stderr[-1500:]}")
        if proc.returncode != 0:
            raise RuntimeError("cannot install the shipped klt wheel: see venv_log")
    return venv / "bin" / "python"


def ensure_pdk(venv_python: Path, log: list[str]) -> Path:
    """The sky130A install the job benchmarks against, provisioned as the
    worker installs are: ``ciel`` enabling the published open_pdks build of
    ``SKY130_OPEN_PDKS`` with the standard-cell library and the SRAM macros,
    into ``~/.ciel``. ``PDK_ROOT`` must be unset while ciel runs -- it would
    install there instead -- so it is stripped from the child's environment
    and the store's path is returned for the caller to export."""
    store = Path("~/.ciel").expanduser()
    flags = [flag for library in PDK_LIBRARIES for flag in ("-l", library)]
    commands = (
        [str(venv_python), "-m", "pip", "install", "--quiet", f"ciel=={CIEL_VERSION}"],
        [
            str(venv_python.parent / "ciel"),
            "enable",
            "--pdk-family",
            "sky130",
            *flags,
            SKY130_OPEN_PDKS,
        ],
    )
    env = {key: value for key, value in os.environ.items() if key != "PDK_ROOT"}
    for command in commands:
        try:
            proc = subprocess.run(
                command,
                capture_output=True,
                text=True,
                env=env,
                timeout=1800,
                start_new_session=True,
            )
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"{command[0]} exceeded 1800s: see pdk_log") from None
        log.append(f"$ {' '.join(command)}\n{proc.stdout[-2500:]}{proc.stderr[-2500:]}")
        if proc.returncode != 0:
            raise RuntimeError("cannot provision the sky130A PDK: see pdk_log")
    return store


def klt_json(klt: Path, args: list[str], *, cwd: Path) -> tuple[int, dict[str, Any]]:
    """``<klt> <args> --format json``: the exit code and the first JSON object
    on its stdout or stderr (the error envelope when the command refused)."""
    proc = subprocess.run(
        [str(klt), *args, "--format", "json"],
        cwd=str(cwd),
        capture_output=True,
        text=True,
    )
    payload: dict[str, Any] = {}
    for text in (proc.stdout, proc.stderr):
        try:
            value = json.loads(text)
        except ValueError:
            continue
        if isinstance(value, dict) and not payload:
            payload = value
    return proc.returncode, payload


def _governed(path: Path) -> bool:
    """A package file two builds compare by: source and data, not the
    bytecode ``klt version`` compiled on the way in (it embeds each venv's
    own paths), nor the generated ``_build_info.py``."""
    return (
        path.is_file()
        and "__pycache__" not in path.parts
        and path.suffix != ".pyc"
        and path.name != "_build_info.py"
    )


def package_module_hashes(venv: Path) -> dict[str, str]:
    """``{relative path: sha256}`` over the venv's installed
    ``klayout_tools`` package, less the generated ``_build_info.py`` and the
    bytecode caches, so two wheels built from neighbouring commits compare
    module by module."""
    site = next((venv / "lib").glob("python*/site-packages/klayout_tools"))
    return {
        str(path.relative_to(site)): sha256_file(path)
        for path in sorted(site.rglob("*"))
        if _governed(path)
    }


def wheel_diff(after: Path, control: Path) -> list[str]:
    """The package files that differ between the two venvs, relative to the
    package root. Only the fixed module may: a control that differs anywhere
    else is not the counterfactual the record claims."""
    theirs, mine = package_module_hashes(control), package_module_hashes(after)
    return sorted(
        name
        for name in theirs.keys() | mine.keys()
        if theirs.get(name) != mine.get(name)
    )


def image_identity() -> dict[str, Any]:
    """What the instance says it is: the batch image's own manifest
    (``/etc/eda-batch-image.json``, its pin set) and ``openroad -version``.
    Empty fields where neither answers."""
    manifest: dict[str, Any] = {}
    path = Path("/etc/eda-batch-image.json")
    if path.is_file():
        try:
            loaded = json.loads(path.read_text())
        except ValueError:
            loaded = {}
        manifest = loaded if isinstance(loaded, dict) else {}
    openroad = shutil.which("openroad")
    version: str | None = None
    if openroad:
        proc = subprocess.run(
            [openroad, "-version"], capture_output=True, text=True, timeout=120
        )
        version = (proc.stdout + proc.stderr).strip()[:400] or None
    return {
        "manifest": {key: manifest.get(key) for key in sorted(manifest)},
        "openroad_path": openroad,
        "openroad_version": version,
    }


def resolve_pdk_root(
    python: Path, *, explicit: Path | None, log: list[str]
) -> tuple[Path, str]:
    """The sky130A root the legs run against: ``explicit`` when given, else
    the image's own install when ``klt pdk find`` resolves one, else a
    ciel-provisioned store. Returns the root and how it was found."""
    if explicit is not None:
        return explicit.expanduser().resolve(), "--pdk-root"
    klt = python.parent / "klt"
    code, payload = klt_json(klt, ["pdk", "find", "--pdk", PDK_VARIANT], cwd=Path.cwd())
    if code == 0 and payload.get("root"):
        return Path(payload["root"]), "klt pdk find"
    return ensure_pdk(python, log), "ciel enable"
