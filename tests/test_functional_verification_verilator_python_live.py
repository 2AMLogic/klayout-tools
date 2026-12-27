"""The Verilator build-time interpreter pin (issue #11192) against real tools.

Needs ``verilator``, ``make`` and cocotb; skipped otherwise. The stubbed tier
in ``test_functional_verification_verilator_python.py`` fixes what klt hands
``make``; this one establishes that ``verilated.mk`` honours it. A ``python3``
that cannot run stands first on ``PATH`` in place of one from another CPython
minor, which dies before ``verilator_includer`` runs with klt's standard
library on ``PYTHONPATH``: the build must pass without ever calling it, in a
clean output directory and in one the unpinned build poisoned.
"""

from __future__ import annotations

import json
import os
import shutil
import stat
from pathlib import Path
from unittest.mock import patch

import pytest

from helpers.tool_probes import SKIP_NO_COCOTB
from klayout_tools import functional_verification_verilator_python as vp
from klayout_tools.functional_verification import (
    FunctionalVerificationError,
    run_functional_verification,
)

HAVE_VERILATOR = (
    shutil.which("verilator") is not None and shutil.which("make") is not None
)
needs_verilator = pytest.mark.skipif(
    not HAVE_VERILATOR, reason="verilator or make not installed"
)
DECOY_MARKER = "the decoy python3 was invoked"


def _stage(tmp_path: Path) -> str:
    (tmp_path / "dut.v").write_text("module dut(input a, output y); endmodule\n")
    (tmp_path / "tb.py").write_text(
        "import cocotb\n\n\n@cocotb.test()\nasync def passes(dut):\n    pass\n"
    )
    (tmp_path / "request.json").write_text(
        json.dumps(
            {
                "engine": "verilator",
                "sources": ["dut.v"],
                "hdl_toplevel": "dut",
                "testbench": {"module": "tb"},
            }
        )
    )
    return str(tmp_path / "request.json")


def _decoy_python3_first_on_path(tmp_path: Path, monkeypatch) -> None:
    decoy_dir = tmp_path / "decoy"
    decoy_dir.mkdir()
    decoy = decoy_dir / "python3"
    decoy.write_text(f"#!/bin/sh\necho '{DECOY_MARKER}' >&2\nexit 1\n")
    decoy.chmod(decoy.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    monkeypatch.setenv("PATH", f"{decoy_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.delenv("MAKEFLAGS", raising=False)


def _build_log(output_dir: Path) -> str:
    return (output_dir / "build_verilator.log").read_text(encoding="utf-8")


@SKIP_NO_COCOTB
@needs_verilator
def test_the_build_passes_with_an_unusable_python3_first_on_path(tmp_path, monkeypatch):
    request = _stage(tmp_path)
    _decoy_python3_first_on_path(tmp_path, monkeypatch)

    report = run_functional_verification(request, str(tmp_path / "out"))

    assert report["status"] == "pass", report["tests"]
    assert DECOY_MARKER not in _build_log(tmp_path / "out")
    assert "MAKEFLAGS" not in os.environ


@SKIP_NO_COCOTB
@needs_verilator
def test_a_directory_the_unpinned_build_poisoned_builds_again(tmp_path, monkeypatch):
    """Without the pin the build fails through the decoy and leaves an empty
    ``Vtop__ALL.cpp`` behind; with the pin, the same directory then builds,
    which ``make`` alone would not do (it treats the empty file as up to
    date)."""
    request = _stage(tmp_path)
    output_dir = tmp_path / "out"
    _decoy_python3_first_on_path(tmp_path, monkeypatch)
    unity = output_dir / "sim_build_verilator" / vp.VERILATOR_UNITY_SOURCE

    with patch.object(vp, "python3_make_definition", lambda python: None):
        with pytest.raises(FunctionalVerificationError) as excinfo:
            run_functional_verification(request, str(output_dir))
    assert DECOY_MARKER in str(excinfo.value)
    assert unity.read_bytes() == b""

    report = run_functional_verification(request, str(output_dir))

    assert report["status"] == "pass", report["tests"]
    assert DECOY_MARKER not in _build_log(output_dir)
    assert unity.stat().st_size > 0
    assert "MAKEFLAGS" not in os.environ
