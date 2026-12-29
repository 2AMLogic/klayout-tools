"""``klt sim --portable-paths`` below a directory such as ``sim (rev A)``: the
report's own relative paths must still pass ``lint-envelope`` (issue #10968).
"""

from __future__ import annotations

import pytest

from helpers.subprocess_fakes import _stub_subprocess_run
from test_sim_portable_paths import _REPORT, _checkout
from test_sim_portable_report import (
    _BODY,
    _TITLE_LINE_LOG,
    _keep_artifacts,
    _lint,
    _sweep,
)


@pytest.mark.parametrize("dry_run", [False, True], ids=["run", "dry-run"])
def test_flagged_report_below_a_parenthesised_directory_lints_clean(
    tmp_path, monkeypatch, capsys, dry_run
):
    """A ``/`` after ``)`` inside a relative path is not a root: structured
    fields keep the whole checkout-relative path, and free text, which gives
    the lint no field to read it by, takes the basename."""
    request = _checkout(tmp_path, monkeypatch, "options.ngspice_binary")
    bench = tmp_path / "sim (rev A)" / "tb"
    bench.mkdir(parents=True)
    (bench / "body deck.spice").write_text("Simple title here\n" + _BODY)
    request = _keep_artifacts(
        request.rename(bench / "request.json"),
        keep_artifacts=True,
        netlist="body deck.spice",
    )
    _stub_subprocess_run(monkeypatch, log_text=_TITLE_LINE_LOG)

    report = _sweep(
        capsys, request, "--portable-paths", *(["--dry-run"] if dry_run else [])
    )

    expected = "sim (rev A)/tb/body deck.spice"
    if dry_run:
        assert report["netlist"] == expected
    else:
        assert report["netlist"] == {"path": expected, "scope": "repo"}
        assert report["outdir"] == {"path": "sim (rev A)/tb/.klt/sim", "scope": "repo"}
        messages = [d["message"] for d in report["corners"][0]["diagnostics"]]
        assert any("-- body deck.spice:1 reads" in m for m in messages)
    assert _lint(capsys, request.parent / _REPORT) == []
