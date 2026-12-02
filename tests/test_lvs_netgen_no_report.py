"""The netgen engine's "did not produce a report file" error carries BOTH of
netgen's output streams -- issue #8717.

``netgen -batch`` always prints its version banner to stdout, so the former
``completed.stdout or completed.stderr`` chain in ``_run_netgen_lvs`` never
reached stderr -- the stream a diagnostic such as ``Cannot find cell <name>
in layout netlist`` actually lands on. The caller saw the banner and lost the
one line that said what went wrong.

This module pins the joined message on every stream combination and its ANSI
sanitization. ``tests/test_lvs.py`` keeps the prefix-only check of the same
branch; the stream matrix lives here because that file sits at its
``file-size-baseline.json`` ceiling.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import lvs_netgen
from klayout_tools.lvs import LvsError, run_lvs

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_INVERTER_SPICE = """
.subckt inv A Y VPWR VGND
M1 Y A VGND VGND nfet W=0.65U L=0.15U
M2 Y A VPWR VPWR pfet W=1.0U L=0.15U
.ends
"""

#: netgen 1.5.133's real banner, as printed by ``netgen -batch lvs`` on stdout.
_BANNER = "Netgen 1.5.133 compiled on Thu Dec  1 22:32:11 UTC 2022"

#: What netgen reports on stderr when a ``<file> <cell>`` argument names a
#: cell the netlist does not define -- the diagnostic the old chain dropped.
_CELL_ERROR = "Cannot find cell nonexistent_cell in layout netlist"

_PREFIX = "netgen did not produce a report file. netgen's own output:\n"


def _no_report_lvs_error(
    monkeypatch, tmp_path: Path, *, stdout: str, stderr: str
) -> LvsError:
    """Run a netgen-engine ``run_lvs`` whose netgen exits 0 with ``stdout``
    and ``stderr`` but writes no ``comp.out``; return the ``LvsError``."""

    def fake_run(cmd, capture_output, text, timeout):
        return fake_completed(stdout, stderr=stderr)

    real_which = shutil.which

    def fake_which(cmd, *args, **kwargs):
        if cmd == "netgen":
            return "/usr/bin/netgen"
        if os.path.basename(str(cmd)).startswith("netgen"):
            return None
        return real_which(cmd, *args, **kwargs)

    monkeypatch.setattr(lvs_netgen.shutil, "which", fake_which)
    monkeypatch.setattr(lvs_netgen.subprocess, "run", fake_run)

    layout = tmp_path / "layout.spice"
    reference = tmp_path / "ref.spice"
    layout.write_text(_INVERTER_SPICE)
    reference.write_text(_INVERTER_SPICE)
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "engine": "netgen",
                "layout": {"netlist": str(layout), "top": "inv"},
                "reference": {"netlist": str(reference), "top": "inv"},
            }
        )
    )
    with pytest.raises(LvsError, match="did not produce a report file") as caught:
        run_lvs(str(request))
    return caught.value


@pytest.mark.parametrize(
    ("stdout", "stderr", "tail"),
    [
        pytest.param(
            _BANNER + "\n",
            _CELL_ERROR + "\n",
            _BANNER + "\n" + _CELL_ERROR,
            id="both-streams",
        ),
        pytest.param(
            "Error in SPICE file read: No file\n",
            "",
            "Error in SPICE file read: No file",
            id="stdout-only",
        ),
        pytest.param("", _CELL_ERROR + "\n", _CELL_ERROR, id="stderr-only"),
        pytest.param("", "", "", id="both-empty"),
    ],
)
def test_no_report_file_error_joins_non_empty_streams(
    tmp_path, monkeypatch, stdout, stderr, tail
):
    """stdout then stderr, one line each, empty streams contributing nothing,
    and the bare prefix when both are empty -- never a guess at the cause."""
    error = _no_report_lvs_error(monkeypatch, tmp_path, stdout=stdout, stderr=stderr)

    assert str(error) == _PREFIX + tail
    assert "failed to read" not in str(error)


def test_no_report_file_error_keeps_stderr_diagnostic_and_strips_ansi(
    tmp_path, monkeypatch
):
    """The measured #8717 shape: a plain banner on stdout, a colourised
    cell-lookup error on stderr. Both survive as separate lines; no escape
    byte reaches the error envelope's ``message`` (issue #1969)."""
    stdout = "\x1b[1;31m" + _BANNER + "\x1b[0m\n"
    stderr = "\x1b[31mCannot find cell\x1b[0m nonexistent_cell in layout netlist\n"

    error = _no_report_lvs_error(monkeypatch, tmp_path, stdout=stdout, stderr=stderr)

    assert _CELL_ERROR in str(error)
    assert str(error).splitlines() == [
        "netgen did not produce a report file. netgen's own output:",
        _BANNER,
        _CELL_ERROR,
    ]
    assert "\x1b" not in str(error)
