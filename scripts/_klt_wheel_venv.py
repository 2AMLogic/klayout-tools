"""The shipped ``klt`` wheel's throwaway venv, shared by the Spot
``repo-script`` drivers that live-check a pinned wheel: the gf180mcu
single-pin marker check (#9202, ``scripts/gf180_single_pin_live_verify.py``)
and the sky130 SRAM SPEF benchmark (#9372,
``scripts/sky130_sram_spef_live_bench.py``).

``wheel_expected_klayout`` reads the KLayout pin the wheel's build recorded;
``ensure_klt_venv`` installs the wheel into a fresh venv under that pin. One
implementation, so the two jobs always install the engine the same way.
Standard library only: a driver imports this under the job interpreter before
its venv exists, where the image's own ``klayout_tools`` must not be touched.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path


def wheel_expected_klayout(wheel: Path) -> str | None:
    """``KLAYOUT_VERSION_EXPECTED`` from the wheel's generated
    ``_build_info.py`` -- the KLayout the commit's ``uv.lock`` pins, so the
    job installs the engine the build was validated against."""
    with zipfile.ZipFile(wheel) as archive:
        text = archive.read("klayout_tools/_build_info.py").decode()
    match = re.search(r"KLAYOUT_VERSION_EXPECTED = ['\"]([^'\"]+)['\"]", text)
    return match.group(1) if match else None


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
