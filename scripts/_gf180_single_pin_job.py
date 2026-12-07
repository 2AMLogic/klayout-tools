"""The job environment for the gf180mcu single-pin marker live check (#9202).

Companion of ``scripts/gf180_single_pin_live_verify.py``: what the driver
needs to run a pinned ``klt`` against a real gf180mcuD install on a Spot
``repo-script`` job -- the ``klt`` runner, the shipped wheel's venv, the
ciel-provisioned PDK and the command line -- kept apart from the pure
checks (``_gf180_single_pin_checks.py``) so each file stays under the
per-file size ratchet.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from _gf180_single_pin_checks import (
    CIEL_VERSION,
    GF180MCU_OPEN_PDKS,
    PDK_LIBRARIES,
    _json,
    sha256_file,
    wheel_expected_klayout,
)

#: ``(file, name under evidence/)`` pairs the run produced, for
#: :func:`collect_evidence`.
EVIDENCE: list[tuple[Path, str]] = []


def keep(path: Path | str | None, name: str) -> None:
    """Remember ``path`` as evidence; one a step did not write is skipped."""
    if path and Path(path).is_file():
        EVIDENCE.append((Path(path), name))


def collect_evidence(record_dir: Path) -> list[dict[str, Any]]:
    """Copy every kept file under ``record_dir/evidence/`` -- inside the
    job's declared output, so the streams travel with the record -- and
    return ``name``, ``sha256`` and ``size`` for each, sorted by name. The
    directory is this driver's own: it is emptied first, so a file an earlier
    run left there (a route leg this run did not request) is not shipped as
    this run's evidence beside a manifest that does not list it."""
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


def run_klt(
    klt: str,
    args: list[str],
    *,
    cwd: Path,
    timeout: float | None = None,
    save: Path | None = None,
    outputs: tuple[Path, ...] = (),
) -> dict[str, Any]:
    """``klt <args> --format json``: the exit code, the stdout payload, the
    stderr error envelope, and the wall time. ``save`` writes the whole
    payload -- or the error envelope, on a refusal -- to a file, so the
    evidence is klt's own document rather than a summary of it. On a timeout
    the whole process group is killed -- ``klt place-and-route`` shells out to
    ``openroad``, which must not outlive the step -- and ``timeout`` is set in
    place of a code.

    ``outputs`` are the files the step is expected to write. They and ``save``
    are removed before the run, so a file that exists afterwards was written
    by this step: an output left by an earlier run cannot be registered as
    evidence when this step fails or times out and writes nothing."""
    for stale in (*outputs, *([save] if save is not None else [])):
        Path(stale).unlink(missing_ok=True)
    started = time.monotonic()
    proc = subprocess.Popen(
        [klt, *args, "--format", "json"],
        cwd=str(cwd),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        return {
            "exit_code": None,
            "timeout": True,
            "payload": None,
            "error": {"message": f"exceeded {timeout}s"},
            "stderr_tail": "",
            "wall_s": round(time.monotonic() - started, 1),
        }
    envelope = _json(err)
    payload = _json(out) or None
    if save is not None:
        save.write_text(
            json.dumps(
                payload if payload is not None else envelope, indent=2, sort_keys=True
            )
            + "\n"
        )
    return {
        "exit_code": proc.returncode,
        "timeout": False,
        "payload": payload,
        "error": envelope.get("error"),
        "stderr_tail": err[-2000:],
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
    """The gf180mcuD install the job verifies against, provisioned exactly
    as the reproducer's nightly does: ``ciel`` enabling the published
    open_pdks build of ``GF180MCU_OPEN_PDKS`` with the one library the block
    uses, into ``~/.ciel``. ``PDK_ROOT`` must be unset while ciel runs -- it
    would install there instead -- so it is stripped from the child's
    environment and the store's path is returned for the caller to export."""
    store = Path("~/.ciel").expanduser()
    flags = [flag for library in PDK_LIBRARIES for flag in ("-l", library)]
    commands = (
        [str(venv_python), "-m", "pip", "install", "--quiet", f"ciel=={CIEL_VERSION}"],
        [
            str(venv_python.parent / "ciel"),
            "enable",
            "--pdk-family",
            "gf180mcu",
            *flags,
            GF180MCU_OPEN_PDKS,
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
            raise RuntimeError("cannot provision the gf180mcu PDK: see pdk_log")
    return store


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--inputs-dir", type=Path, default=Path("inputs/gf180-trng"))
    parser.add_argument("--wheel-dir", type=Path, default=Path("dist"))
    parser.add_argument(
        "--klt", help="use this klt instead of installing the shipped wheel"
    )
    parser.add_argument(
        "--pdk-root",
        type=Path,
        help="use this gf180mcuD install instead of provisioning one with ciel",
    )
    parser.add_argument(
        "--work-dir", type=Path, default=Path(".klt/gf180-single-pin-live-verify")
    )
    parser.add_argument(
        "--record", type=Path, default=Path("out/gf180-single-pin-live-run.json")
    )
    parser.add_argument("--with-route", action="store_true")
    parser.add_argument("--route-timeout-s", type=float, default=3600)
    parser.add_argument("--job-budget-s", type=float, default=6600)
    return parser.parse_args(argv)
