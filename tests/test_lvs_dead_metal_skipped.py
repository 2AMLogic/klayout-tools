"""`klt lvs`'s inline extraction skips the dead-metal pass (issue #8453).

`_detect_dead_metal` (issue #676) is a `klt extract` report, and `klt lvs`
discards its result, yet on a large layout it was the stage that kept
`klt lvs` from finishing. `run_lvs` now passes `detect_dead_metal=False` to
`extract_netlist_from_layout`. These tests use a spy to pin both sides of
the change: LVS never calls the pass, `klt extract` still does, and the LVS
report is the same whether or not the pass runs.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

import klayout_tools.extract as extract_module
import klayout_tools.lvs as lvs_module
from klayout_tools.extract import run_extract
from klayout_tools.lvs import run_lvs
from test_extract import _make_abstract_cells_layout, _write_gds
from test_lvs import _MIXED_LEVEL_REFERENCE, _mixed_level_request


@pytest.fixture
def dead_metal_calls(monkeypatch):
    """Wrap `_detect_dead_metal` at the name `_extract_netlist` calls, and
    record each call's result, so the real pass still runs."""
    calls: list[list[dict]] = []
    original = extract_module._detect_dead_metal

    def spy(*args, **kwargs):
        result = original(*args, **kwargs)
        calls.append(result)
        return result

    monkeypatch.setattr(extract_module, "_detect_dead_metal", spy)
    return calls


def _layout_with_dead_metal():
    """`test_extract`'s abstract-cells layout plus a met2 island inside the
    abstracted leaf, which joins no surviving net in either instance."""
    layout = _make_abstract_cells_layout()
    layout.cell("SC_BUF").shapes(layout.layer(69, 20)).insert(
        kdb.Box(600, 1400, 1400, 1800)
    )
    return layout


def test_klt_extract_still_runs_dead_metal(tmp_path, dead_metal_calls):
    path = _write_gds(_layout_with_dead_metal(), tmp_path / "dead.gds")
    report = run_extract(
        path,
        "sky130",
        output=str(tmp_path / "dead.spice"),
        abstract_cell_patterns=("SC_BUF",),
    )

    assert len(dead_metal_calls) == 1
    assert len(report["dead_metal"]) == 2, report["dead_metal"]
    assert report["dead_metal"] == dead_metal_calls[0]


def test_klt_lvs_inline_extraction_never_runs_dead_metal(tmp_path, dead_metal_calls):
    request = _mixed_level_request(
        tmp_path, reference=_MIXED_LEVEL_REFERENCE, abstract_cells=["SC_STUB"]
    )
    report = run_lvs(json.dumps(request))

    assert report["status"] == "match", report["mismatches"]
    assert dead_metal_calls == []


def _add_floating_met2_island(gds: str) -> None:
    """Give the mixed-level layout one met2 cluster on no net, far from any
    other shape, so the forced pass below has dead metal to report."""
    layout = kdb.Layout()
    layout.read(gds)
    layout.top_cell().shapes(layout.layer(69, 20)).insert(
        kdb.Box(50000, 50000, 51000, 51000)
    )
    layout.write(gds)


@pytest.mark.parametrize(
    "reference_edit",
    [
        pytest.param(lambda text: text, id="match"),
        # Dropping the stub instance turns the request into a mismatch, so the
        # equality below also covers the report's error path.
        pytest.param(
            lambda text: "\n".join(
                line for line in text.splitlines() if not line.startswith("X")
            ),
            id="mismatch",
        ),
    ],
)
def test_klt_lvs_report_is_unchanged_by_skipping_dead_metal(
    tmp_path, monkeypatch, dead_metal_calls, reference_edit
):
    """Forcing the pass back on yields the same report: the compare never
    read `dead_metal`, so skipping it changes nothing a caller sees."""
    request = _mixed_level_request(
        tmp_path,
        reference=reference_edit(_MIXED_LEVEL_REFERENCE),
        abstract_cells=["SC_STUB"],
    )
    _add_floating_met2_island(request["layout"]["file"])
    skipped = run_lvs(json.dumps(request))
    assert dead_metal_calls == []

    original = lvs_module.extract_netlist_from_layout

    def with_dead_metal(*args, **kwargs):
        kwargs["detect_dead_metal"] = True
        return original(*args, **kwargs)

    monkeypatch.setattr(lvs_module, "extract_netlist_from_layout", with_dead_metal)
    forced = run_lvs(json.dumps(request))

    assert len(dead_metal_calls) == 1
    assert len(dead_metal_calls[0]) == 1, dead_metal_calls[0]
    # Wall seconds are each run's own (issue #11432); nothing else differs.
    forced.pop("timing"), skipped.pop("timing")
    assert forced == skipped
