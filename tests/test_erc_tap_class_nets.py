"""Per-well label evidence for dedicated-tap coverage."""

import pytest

from test_erc_tap_class_coverage import (
    LABEL,
    NPLUS,
    WIDE_WELL,
    _disclosed,
    _entry,
    _foreign,
    _run,
    _Stream,
    _tie,
)


@pytest.mark.parametrize("labelled", [False, True], ids=["unnamed", "literal_dollar"])
def test_generated_net_name_needs_a_stream_label(tmp_path, labelled):
    stream = _Stream()
    stream.well(0, 0, 12, 6)
    stream.tap(1, 1, 3, 3, "$1", implants=(NPLUS,))
    if not labelled:
        stream.top.shapes(stream.layout.layer(*LABEL)).clear()
    stream.tap(8, 1, 10, 3, "VDD", implants=(NPLUS,))
    report = _run(
        tmp_path,
        "dollar",
        stream,
        [_tie("VDD")],
        nets=[{"name": "VDD"}, {"name": "$1"}],
        deck="gf180mcu",
    )
    expected = _entry(WIDE_WELL, "distinct_nets", nets=["$1", "VDD"])
    assert _disclosed(report) == ([expected] if labelled else [])


def test_tap_inside_well_hole_is_evidence_only_for_inner_well(tmp_path):
    stream = _Stream()
    # A ring encloses a second, electrically separate well.
    stream.well(0, 0, 40, 4)
    stream.well(0, 16, 40, 20)
    stream.well(0, 4, 6, 16)
    stream.well(34, 4, 40, 16)
    stream.well(11, 6, 25, 14)
    stream.tap(1, 7, 3, 9, "VDD", implants=(NPLUS,))
    stream.tap(12, 8, 14, 10, "VSS")
    report = _run(tmp_path, "nested", stream, [_tie("VDD")], deck="gf180mcu")
    inner = {"left": 11000, "bottom": 6000, "right": 25000, "top": 14000}
    assert _disclosed(report) == [_foreign(inner)]
