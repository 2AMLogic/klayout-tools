"""Exercise the inverted register map after the whole-circuit SAT query times out."""

import pytest

from test_equiv_transition_groups import _GROUP, _after_whole_timeout, _run, needs_yosys
from test_equiv_transition_inversion import _BROKEN, _LIBERTY, _SHIFT, _SHIFT_MAPPED


@needs_yosys
@pytest.mark.parametrize(
    "broken", [False, True], ids=["equivalent", "missing-inverter"]
)
def test_grouped_proof_preserves_inverted_register_comparisons(tmp_path, broken):
    liberty = tmp_path / "cells.lib"
    gold = tmp_path / "gold.v"
    gate = tmp_path / "gate.v"
    liberty.write_text(_LIBERTY)
    gold.write_text(_SHIFT)
    gate.write_text(_BROKEN["q-side-to-output"] if broken else _SHIFT_MAPPED)

    outcome = _run(
        tmp_path,
        _after_whole_timeout,
        gold=str(gold),
        gate=str(gate),
        gate_liberty=str(liberty),
    )

    assert any(tmp_path.glob(f"{_GROUP}_*.json"))
    block = outcome.block
    if broken:
        assert outcome.status == "not_proven", block["reason"]
        assert block["violations"] == ["out.y[0]"]
        assert block["complemented_registers"] is None
    else:
        assert outcome.status == "proven", block["reason"]
        assert block["complemented_registers"] == ["q[0]", "q[1]"]
        assert block["proven"] == {"registers": 2, **block["compared"]}
        assert block["unproven"] == []
