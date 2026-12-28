"""`post_route_spef` forwards `request.macros` as abstract cells (issue #9312).

`_post_route_spef_metrics` calls `klt extract --parasitics` over the merged
routed GDS. A hard macro's GDS is a hierarchy of thousands of leaf cells, and
flattening it for device recognition does not complete in any practical
bound, so a digital block that carries one could get neither a SPEF nor the
SDF that depends on it. The pass now hands every `request.macros[]` entry
whose pins `klt extract` can resolve -- from the `PORT` boxes of its LEF or
from labels on its own GDS cell -- to `run_extract` as a cell-level
abstraction (`--abstract-cells <master>` / `--abstract-cell-lef <lef>`).

This module is the **stubbed `run_extract`** tier: it asserts the arguments
the pass forwards (with macros, without any, and for a macro whose LEF gives
a black box nothing to bind and whose GDS is not readable). The outcome on a
real routed-macro fixture -- real `run_extract`, and the real OpenSTA SDF --
is `tests/test_place_and_route_spef_macro_extraction.py`.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools.place_and_route import run_place_and_route
from klayout_tools.place_and_route_spef_macros import abstract_cell_args
from test_place_and_route import (
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success_with_post_route_spef,
    _stub_run_extract_for_post_route_spef,
    _write_macro_lef,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _write_macro_lef_with_ports(
    path: Path,
    macro_name: str,
    pins: dict,
    *,
    shape: str = "RECT",
    directions: dict | None = None,
    layers: dict | None = None,
) -> Path:
    """A macro LEF whose every ``PIN`` carries a ``PORT`` on ``li1`` -- the
    pin source ``klt extract --abstract-cell-lef`` resolves a black box's
    pins from, in macro-local micrometres. ``shape="PATH"`` draws each port as
    a centre-line ``PATH`` instead of a ``RECT``: a legal ``PORT`` the LEF
    reader ``run_extract`` shares reads no box from. ``directions`` maps a pin
    to its ``DIRECTION`` (default ``INOUT``). ``layers`` maps a pin to the
    ``LAYER`` its ``PORT`` is drawn on (default ``li1``)."""

    def geometry(x0, y0, x1, y1) -> str:
        if shape == "PATH":
            y_mid = (y0 + y1) / 2
            return f"        PATH {x0} {y_mid} {x1} {y_mid} ;\n"
        return f"        RECT {x0} {y0} {x1} {y1} ;\n"

    pin_blocks = "".join(
        f"  PIN {name}\n"
        f"    DIRECTION {(directions or {}).get(name, 'INOUT')} ;\n"
        "    PORT\n"
        f"      LAYER {(layers or {}).get(name, 'li1')} ;\n"
        f"{geometry(x0, y0, x1, y1)}"
        "    END\n"
        f"  END {name}\n"
        for name, (x0, y0, x1, y1) in pins.items()
    )
    path.write_text(
        "VERSION 5.7 ;\n"
        f"MACRO {macro_name}\n"
        "  CLASS BLOCK ;\n"
        "  ORIGIN 0.000 0.000 ;\n"
        "  SIZE 4.000 BY 4.000 ;\n"
        f"{pin_blocks}"
        f"END {macro_name}\n"
        "END LIBRARY\n",
        encoding="utf-8",
    )
    return path


def _run_stubbed_spef_route(tmp_path, monkeypatch, **request_overrides) -> list:
    request_path = _setup_success_env(
        tmp_path, monkeypatch, post_route_spef=True, **request_overrides
    )
    _stub_openroad_success_with_post_route_spef(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    extract_calls = _stub_run_extract_for_post_route_spef(monkeypatch)

    run_place_and_route(request_path)

    assert len(extract_calls) == 1
    return extract_calls


def test_post_route_spef_passes_every_macro_as_an_abstract_cell(tmp_path, monkeypatch):
    """Issue #9312: with `post_route_spef: true` and `request.macros`, the
    `klt extract --parasitics` call receives every macro's master name as an
    abstract-cell pattern and every macro's LEF as its abstract-cell LEF, in
    request order -- the two inputs `run_extract` already accepts and the
    caller already had in hand."""
    lef_a = _write_macro_lef_with_ports(
        tmp_path / "analog_block.lef",
        "analog_block",
        {"A": (0.2, 0.2, 0.8, 0.8), "Y": (1.6, 0.2, 2.0, 0.8)},
    )
    lef_b = _write_macro_lef_with_ports(
        tmp_path / "sram_8x8.lef",
        "sram_8x8",
        {"A0": (0.2, 0.2, 0.8, 0.8), "D0": (1.6, 0.2, 2.0, 0.8)},
    )

    extract_calls = _run_stubbed_spef_route(
        tmp_path,
        monkeypatch,
        macros=[
            {
                "instance": "u_analog",
                "lef": "analog_block.lef",
                "x_um": 12.5,
                "y_um": 3.0,
            },
            {
                "instance": "u_sram",
                "cell": "sram_8x8",
                "lef": "sram_8x8.lef",
                "x_um": 40.0,
                "y_um": 3.0,
            },
        ],
    )

    call = extract_calls[0]
    assert call["abstract_cell_patterns"] == ("analog_block", "sram_8x8")
    assert call["abstract_cell_lef_paths"] == (str(lef_a), str(lef_b))
    # Every pre-existing argument of the pass's extraction call is unchanged.
    assert call["parasitics"] is True
    assert call["def_net_names"] is True
    # Issue #9323: plus the PDK the flow itself resolved -- the install its
    # liberty and LEFs came from, never a re-search -- so each macro's LEF
    # `PORT` is probed on its own declared layer.
    assert call["pdk_variant"] == "sky130A"
    assert call["pdk_root"] == str(tmp_path / "install")


def test_post_route_spef_without_macros_passes_no_abstract_cells(tmp_path, monkeypatch):
    """With no `request.macros`, `run_extract` receives empty tuples --
    `abstract_cell_patterns`/`abstract_cell_lef_paths`' own defaults -- so
    the extraction call is exactly the pre-#9312 one."""
    extract_calls = _run_stubbed_spef_route(tmp_path, monkeypatch)

    assert extract_calls[0]["abstract_cell_patterns"] == ()
    assert extract_calls[0]["abstract_cell_lef_paths"] == ()
    # Issue #9323: no LEF `PORT` to place, so the resolved PDK is not offered
    # either -- exactly the pre-#9323 call as well.
    assert "pdk_variant" not in extract_calls[0]
    assert "pdk_root" not in extract_calls[0]


def test_post_route_spef_leaves_a_macro_without_lef_ports_flat(tmp_path, monkeypatch):
    """A macro whose LEF declares no `PORT` geometry and whose GDS cell is
    not readable here (the stubbed merge writes none) gives a black box no
    pin to bind: `klt extract --abstract-cells` refuses such a cell type
    outright, which would turn a pass that used to complete (flat, slowly)
    into a hard failure with no request-level remedy. Such a macro is left
    out of the abstraction and extracted flat exactly as before."""
    _write_macro_lef(tmp_path / "analog_block.lef", "analog_block")

    extract_calls = _run_stubbed_spef_route(
        tmp_path,
        monkeypatch,
        macros=[
            {
                "instance": "u_analog",
                "lef": "analog_block.lef",
                "x_um": 12.5,
                "y_um": 3.0,
            }
        ],
    )

    assert extract_calls[0]["abstract_cell_patterns"] == ()
    assert extract_calls[0]["abstract_cell_lef_paths"] == ()
    assert "pdk_variant" not in extract_calls[0]
    assert "pdk_root" not in extract_calls[0]


def test_abstract_cell_args_escape_glob_metacharacters(tmp_path):
    """`abstract_cell_patterns` are `fnmatch` globs, but a macro master name
    is a literal: `bank[0]` unescaped is a character class that matches
    `bank0` and silently misses the real cell, which is the stall this issue
    fixes under another name."""
    lef = _write_macro_lef_with_ports(
        tmp_path / "bank.lef", "bank[0]", {"A": (0.2, 0.2, 0.8, 0.8)}
    )

    patterns, lef_paths = abstract_cell_args(
        [{"cell_name": "bank[0]", "lef": str(lef)}]
    )

    assert patterns == ("bank[[]0]",)
    assert lef_paths == (str(lef),)
