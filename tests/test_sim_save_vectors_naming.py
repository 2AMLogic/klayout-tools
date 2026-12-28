"""How ``save_vector_unresolved`` matches ``options.save_vectors`` and
``options.waveform_vectors`` entries to rawfile column labels (issue #11331).

The column labels are what ngspice 42 and 47 write; the live counterpart is
`tests/test_sim_save_vectors_live.py`.
"""

from __future__ import annotations

import pytest

from klayout_tools import sim_waveform_artifact
from test_sim_save_vectors_unresolved import _rawfile

#: One column of each kind: node voltage, inductor and source branch
#: currents, and a device parameter of each type, plus a placeholder current.
_COLUMNS = (
    ("v(a)", "voltage"),
    ("i(l1)", "current"),
    ("i(vdrive)", "current"),
    ("i(@m.x1.m1[id])", "current"),
    ("v(@m.x1.m1[vds])", "voltage"),
    ("@m.x1.m1[gm]", "admittance"),
    ("i(@x1.m1[id])", "current dims=0"),
)


def _find(tmp_path, save_vectors, waveform_vectors=(), columns=_COLUMNS):
    raw = tmp_path / "waveform.raw"
    raw.write_text(_rawfile(*columns))
    return [
        diag["message"].split("options.save_vectors names ")[1].split(", which")[0]
        for diag in sim_waveform_artifact.unresolved_save_vector_diagnostics(
            tuple(save_vectors), tuple(waveform_vectors), str(raw), ""
        )
    ]


@pytest.mark.parametrize(
    "selector",
    [
        "v(a)",
        "a",
        "vdb(a)",
        "vp(a)",
        "i(vdrive)",
        "vdrive#branch",
        "v(vdrive#branch)",
        "i(l1)",
        "l1#branch",
        "@m.x1.m1[id]",
        "v(@m.x1.m1[id])",
        "@m.x1.m1[vds]",
        "v(@m.x1.m1[gm])",
        "@m.x1.m1[gm]",
    ],
)
def test_operand_save_accepts_is_not_reported(tmp_path, selector):
    assert _find(tmp_path, [selector]) == []


@pytest.mark.parametrize(
    "selector",
    ["i(@m.x1.m1[gm])", "i(@m.x1.m1[rs])", "i(r1)", "vi(a)", "v(l1)", "vdrive"],
)
def test_operand_save_drops_is_reported(tmp_path, selector):
    assert _find(tmp_path, [selector]) == [selector]


@pytest.mark.parametrize("keyword", ["all", "allv", "alli", "v(all)"])
def test_save_class_keyword_is_not_a_signal_name(tmp_path, keyword):
    assert _find(tmp_path, [keyword, "@x1.m1[id]"]) == ["@x1.m1[id]"]


_SAVE = ("b", "i(vx)", "@m.x1.m1[rs]", "@x1.m1[id]")


@pytest.mark.parametrize(
    ("export", "reported"),
    [
        (["all"], ["b, i(vx), @m.x1.m1[rs]", "@x1.m1[id]"]),
        (["ally"], ["b, i(vx), @m.x1.m1[rs]", "@x1.m1[id]"]),
        (["allv"], ["b", "@x1.m1[id]"]),
        (["alli"], ["i(vx)", "@x1.m1[id]"]),
        (["v(b)", "vx#branch"], ["b, i(vx)", "@x1.m1[id]"]),
        (["i(@m.x1.m1[rs])"], ["@m.x1.m1[rs]", "@x1.m1[id]"]),
        # A derived expression does not export the vector itself; the
        # placeholder column is still in the file, so it is still reported.
        (["vdb(b)"], ["@x1.m1[id]"]),
    ],
)
def test_missing_column_is_reported_when_the_selection_covers_it(
    tmp_path, export, reported
):
    assert _find(tmp_path, _SAVE, export) == reported


@pytest.mark.parametrize("column", ["i(v(@m.x1.m1[id]))", "I(@M.X1.M1[ID])"])
def test_column_labels_match_through_wrappers_and_case(tmp_path, column):
    assert _find(tmp_path, ["@m.x1.m1[id]"], columns=((column, "current"),)) == []
