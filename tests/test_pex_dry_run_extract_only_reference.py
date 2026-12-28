"""`klt pex --dry-run --extract-only --reference-netlist` parity with the
real run (issue #8156).

Split out of `tests/test_pex_dry_run.py`, which sits at the 500-line
file-size ceiling. The dry run used to discard an explicit
`--reference-netlist` under `--extract-only`, so a preflight passed for an
invocation the real run then refused after paying for extraction. These
cases pin the valid, missing-file and parameter-only reference shapes
against the real run; the `bench` fixture and message-parity helper come
from `tests/test_pex_dry_run.py`.

Engine-free apart from extracting the tiny synthetic resistor fixture."""

from __future__ import annotations

import test_pex_dry_run
from klayout_tools.pex import run_pex
from klayout_tools.pex_dry_run import run_pex_dry_run
from test_pex_dry_run import _assert_same_message

bench = test_pex_dry_run.bench  # pytest collects the fixture by module-level name


def test_dry_run_extract_only_reference_matches_the_real_run(bench):
    """An explicit `--reference-netlist` under `--extract-only` (issue #5477)
    is reported as resolved provenance exactly as the real run reports it.
    The dry run used to discard it (issue #8156), so a preflight passed for
    an invocation the real run then refused after paying for extraction."""
    dry = run_pex_dry_run(
        bench["layout"], [], "sky130", extract_only=True, reference_netlist=bench["dut"]
    )
    real = run_pex(
        bench["layout"],
        [],
        "sky130",
        extract_only=True,
        reference_netlist=bench["dut"],
        output=str(bench["root"] / "o.spice"),
    )
    assert dry["reference_netlist"] == real["reference_netlist"]
    # Under tmp_path, outside any repo: the committable shape never leaks
    # the absolute path, but the scope is no longer `absent`.
    assert dry["reference_netlist"] == {"path": None, "scope": "external"}
    # Resolving the reference plans no leg: `--extract-only` measures nothing.
    assert dry["legs"] == []


def test_extract_only_missing_reference_message_matches(bench):
    """Issue #8156: the explicit reference the real run refuses after
    extraction is refused by the dry run before it, with the same message."""
    missing = str(bench["root"] / "absent.spice")
    assert "could not be read" in _assert_same_message(
        bench, [], extract_only=True, reference_netlist=missing
    )


def test_extract_only_parameter_only_reference_message_matches(bench):
    """The Gap-1 check (issue #1255) on an explicit reference in
    `--extract-only` mode, with the real run's message."""
    params = bench["root"] / "corners.spice"
    params.write_text(".param x=1\n")
    assert "declares no `.SUBCKT`" in _assert_same_message(
        bench, [], extract_only=True, reference_netlist=str(params)
    )
