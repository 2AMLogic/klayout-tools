"""The ``structural`` verdict of `klt synthesize` (issue #1588) and the
independence of its latch count from ``dfflibmap`` (issue #10775).

Its unit tests moved here from ``tests/test_synthesize.py`` under that
file's size ratchet, together with the issue #10775 latch-count cases.
"""

from __future__ import annotations

import pytest

from klayout_tools import synthesize
from klayout_tools.synthesize import run_synthesize
from test_synthesize import (
    _GCD_MODULE_STATS,
    _REAL_LATCH_LOG,
    _REAL_LATCH_MODULE_STATS,
    _REAL_LOOP_LOG,
    _REAL_MULTI_DRIVEN_LOG,
    _base_request,
    _isolate_pdk,
    _make_pdk_install,
    _stub_yosys_success,
    _write_request,
)

#: The issue #10775 request: one transparent-high latch and nothing else.
_ACCIDENTAL_LATCH_RTL = """
module top (input en, input d, output reg q);
    always @* if (en) q = d;
endmodule
"""

#: The cell Yosys 0.72's own `dfflibmap` maps `$_DLATCH_P_` onto in
#: sky130_fd_sc_hd (captured live, issue #10775): that liberty's
#: smallest-area latch, a power-isolation latch whose enable pin is
#: `SLEEP_B`. It has no `dlatch` in its name, which is what a latch count
#: taken from the final `stat` missed.
_AUTO_MAPPED_LATCH = "sky130_fd_sc_hd__lpflow_inputisolatch_1"


def test_compute_structural_real_latch_log_and_stats():
    structural = synthesize._compute_structural(
        _REAL_LATCH_MODULE_STATS, _REAL_LATCH_LOG, 0
    )
    assert structural == {
        "latches": 1,
        "expected_latches": 0,
        "unexpected_latches": 1,
        "comb_loops": 0,
        "multi_driven": 0,
        "has_critical": True,
    }


def test_compute_structural_expected_latches_suppresses_has_critical():
    """`structural.expected_latches` (`request.structural.expected_latches`)
    lets a caller declare an intentional latch, so it does not trip
    `has_critical`."""
    structural = synthesize._compute_structural(
        _REAL_LATCH_MODULE_STATS, _REAL_LATCH_LOG, 1
    )
    assert structural["latches"] == 1
    assert structural["unexpected_latches"] == 0
    assert structural["has_critical"] is False


def test_compute_structural_real_comb_loop_log():
    structural = synthesize._compute_structural({}, _REAL_LOOP_LOG, 0)
    assert structural["comb_loops"] == 1
    assert structural["multi_driven"] == 0
    assert structural["has_critical"] is True


def test_compute_structural_real_multi_driven_log_deduplicates_repeats():
    """`synth`'s own internal `check` sub-stages can reprint an unresolved
    problem's identical warning text more than once (verified live: 2
    occurrences for one real conflict) -- `structural.multi_driven` counts
    *distinct* problems, not raw lines, so this must still be `1`."""
    structural = synthesize._compute_structural({}, _REAL_MULTI_DRIVEN_LOG, 0)
    assert structural["multi_driven"] == 1
    assert structural["comb_loops"] == 0
    assert structural["has_critical"] is True


def test_compute_structural_clean_design_no_critical():
    structural = synthesize._compute_structural(_GCD_MODULE_STATS, "", 0)
    assert structural["has_critical"] is False
    assert structural == {
        "latches": 0,
        "expected_latches": 0,
        "unexpected_latches": 0,
        "comb_loops": 0,
        "multi_driven": 0,
        "has_critical": False,
    }


def test_compute_structural_counts_only_internal_latch_primitives():
    """Every gate-level latch primitive Yosys's `synth` leaves, and nothing
    else: a library cell is only ever there because `latch_map` put it."""
    stats = {
        "num_cells": 6,
        "num_cells_by_type": {
            "$_DLATCH_P_": 1,
            "$_DLATCHSR_PPP_": 1,
            "$dlatch": 1,
            "acme_dlatch_1": 2,
            "$_DFF_P_": 4,
        },
    }
    assert synthesize._compute_structural(stats, "", 0)["latches"] == 3


def _stubbed_run(tmp_path, monkeypatch, *, pre_map_counts, final_counts):
    """`run_synthesize` over a stubbed Yosys whose pre-``dfflibmap`` stat
    and final `stat -liberty` report the given cell counts."""
    _isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    _make_pdk_install(install_root, "sky130A")
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    (tmp_path / "top.v").write_text(_ACCIDENTAL_LATCH_RTL)
    request_path = _write_request(
        tmp_path / "request.json",
        _base_request(hdl_toplevel="top", sources=["top.v"]),
    )

    def block(counts):
        return {"num_cells": sum(counts.values()), "num_cells_by_type": counts}

    _stub_yosys_success(
        monkeypatch,
        hdl_toplevel="top",
        module_stats=block(final_counts),
        pre_map_module_stats=block(pre_map_counts),
        yosys_log=_REAL_LATCH_LOG,
    )
    return run_synthesize(request_path)


@pytest.mark.parametrize(
    "pre_map_counts, final_counts, latches",
    [
        # Yosys 0.69+: `dfflibmap` mapped the latch to a cell with no
        # `dlatch` in its name.
        ({"$_DLATCH_P_": 1}, {_AUTO_MAPPED_LATCH: 1}, 1),
        # Older Yosys: the latch is still a bare primitive at the final stat.
        ({"$_DLATCH_P_": 1}, {"$_DLATCH_P_": 1}, 1),
        # Control: `latch_map` replaced it before the pre-map stat.
        ({"sky130_fd_sc_hd__dlxtp_1": 1}, {"sky130_fd_sc_hd__dlxtp_1": 1}, 0),
    ],
    ids=["auto-mapped", "unmapped-primitive", "latch_map-control"],
)
def test_latch_count_comes_from_before_dfflibmap(
    tmp_path, monkeypatch, pre_map_counts, final_counts, latches
):
    report = _stubbed_run(
        tmp_path,
        monkeypatch,
        pre_map_counts=pre_map_counts,
        final_counts=final_counts,
    )
    assert report["instance_counts_by_type"] == final_counts
    assert report["structural"]["latches"] == latches
    assert report["structural"]["has_critical"] is (latches > 0)
