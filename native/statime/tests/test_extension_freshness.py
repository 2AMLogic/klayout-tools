"""Exercise Cargo's incremental fingerprint and CI's checker on a real wheel."""

import os
import shutil
import subprocess
import sys
from pathlib import Path


def test_parser_edit_invalidates_installed_statime(tmp_path: Path) -> None:
    native = Path(__file__).resolve().parents[2]
    checker = native.parent / "scripts" / "native_source_fingerprint.py"
    for crate in ("statime", "liberty-parse", "nldm-interp"):
        shutil.copytree(
            native / crate, tmp_path / crate, ignore=shutil.ignore_patterns("target")
        )

    site = tmp_path / "site"
    statime = tmp_path / "statime"
    # Reuse the same Cargo output on both builds to exercise rerun-if-changed.
    env = {
        **os.environ,
        "PYTHONPATH": str(site),
        "CARGO_TARGET_DIR": str(tmp_path / "target"),
    }
    install = [
        "uv",
        "pip",
        "install",
        "--python",
        sys.executable,
        "--target",
        str(site),
        "--reinstall",
        "--no-deps",
        str(statime),
    ]
    check = [
        sys.executable,
        str(checker),
        str(statime),
        "--assert-module",
        "klt_statime_native",
    ]

    subprocess.run(install, env=env, check=True)
    subprocess.run(check, env=env, check=True)

    with (tmp_path / "liberty-parse" / "src" / "parser.rs").open("a") as parser:
        parser.write("\n// Parser-only change.\n")
    stale = subprocess.run(check, env=env, capture_output=True, text=True)
    assert stale.returncode == 1, stale.stdout + stale.stderr
    assert "klt_statime_native is STALE: built from" in stale.stdout

    subprocess.run(install, env=env, check=True)
    subprocess.run(check, env=env, check=True)
