"""Validation of ``rows[].spacing_um`` in `klayout_tools.layout_plan` (#8613):
an explicit value must be a non-negative number, and an omitted one is echoed
as ``None`` ("derive it from the neighbours' declared ``drc_hints``"), distinct
from an explicit ``0.0``. Split out of `test_layout_plan.py` to keep it under
its file-size ceiling.
"""

from __future__ import annotations

import pytest

from klayout_tools.layout_plan import (
    LayoutPlanUsageError,
    exit_code_for,
    validate_layout_plan,
)
from klayout_tools.netlist_digest import build_netlist_digest
from test_layout_plan import _BANDGAP_CORE_PLAIN_ELEMENT, _valid_plan, _write


@pytest.fixture
def bandgap_digest(tmp_path):
    path = _write(tmp_path, "bandgap_core.spice", _BANDGAP_CORE_PLAIN_ELEMENT)
    return build_netlist_digest(path, top="bandgap_core")


def test_negative_row_spacing_um_is_usage_error(bandgap_digest):
    # issue #8613: an explicit rows[].spacing_um, like margin_um/gap_um, must
    # be >= 0.
    plan = _valid_plan()
    plan["rows"][0]["spacing_um"] = -0.5

    with pytest.raises(LayoutPlanUsageError) as excinfo:
        validate_layout_plan(plan, bandgap_digest)
    assert exit_code_for(excinfo.value) == 2


def test_non_numeric_row_spacing_um_is_usage_error(bandgap_digest):
    plan = _valid_plan()
    plan["rows"][0]["spacing_um"] = "1.0"

    with pytest.raises(LayoutPlanUsageError) as excinfo:
        validate_layout_plan(plan, bandgap_digest)
    assert exit_code_for(excinfo.value) == 2


def test_row_spacing_um_omitted_echoes_none_and_explicit_zero_echoed(
    bandgap_digest,
):
    # issue #8613: an omitted rows[].spacing_um is "derive it from the
    # neighbours' declared drc_hints" (None), which is distinct from an
    # explicit 0.0 (a deliberate flush row) -- same split as margin_um.
    plan = _valid_plan()
    del plan["rows"][0]["spacing_um"]
    plan["rows"][1]["spacing_um"] = 0.0

    result = validate_layout_plan(plan, bandgap_digest)
    assert result["rows"][0]["spacing_um"] is None  # omitted -- Phase C derives it
    assert result["rows"][1]["spacing_um"] == 0.0
