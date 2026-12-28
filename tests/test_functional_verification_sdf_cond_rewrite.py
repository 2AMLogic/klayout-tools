"""Issue #11654: assemble each wrapped netlist copy from its sorted edits,
preserving the caller's original file and every unrelated byte of the source.
"""

from __future__ import annotations

from klayout_tools import functional_verification_sdf_cond_wrapper as wrapper
from test_functional_verification_sdf_cond_wrapper import _TOP, _TS, _read, _write


def test_each_netlist_copy_is_assembled_from_its_edits_in_one_join(tmp_path):
    top = _TOP.replace(
        "  cellx u (.A(a), .B(b), .Y(y));",
        "  cellx u1 (.A(a), .B(b), .Y(y));\n\n  cellx u2 (.A(a), .B(b), .Y(y));\n"
        "  cellx u3 (.A(a), .B(b), .Y(y));",
    )
    raw = _TS + top
    path = _write(tmp_path / "top.v", raw)
    # Given out of order, with replacements shorter, longer and of the same
    # length as the token they replace.
    edits = [
        (raw.index(f"cellx u{index} ("), raw.index(f"cellx u{index} (") + 5, name)
        for index, name in enumerate(["w", "klt_cond_wrap_cellx_u2", "cel_y"], 1)
    ]
    respliced = raw
    for start, end, name in sorted(edits, reverse=True):
        respliced = respliced[:start] + name + respliced[end:]

    copy = wrapper._rewrite_source(
        [(1, path, raw)], 0, edits[::-1], str(tmp_path / "copies")
    )

    assert copy == str(tmp_path / "copies" / "1" / "top.v")
    assert _read(copy) == respliced
    assert "  w u1 (" in respliced and "  klt_cond_wrap_cellx_u2 u2 (" in respliced
    assert "  cel_y u3 (" in respliced
    assert _read(path) == raw
