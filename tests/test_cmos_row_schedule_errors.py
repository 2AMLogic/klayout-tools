"""Named errors of the strip scheduler for malformed plans and inputs."""

import copy

import pytest

from cmos_row_plan_support import cell
from cmos_row_schedule_support import layout
from klayout_tools.cmos_row_schedule import RowScheduleError, schedule_row
from test_cmos_row_schedule import BASE, BASE_PLAN, N, P


@pytest.mark.parametrize(
    "change,code",
    [
        ({"schema_version": "klt.cmos_row.plan/2"}, "invalid_plan"),
        ({"rows": None}, "invalid_plan"),
        ({"breaks_before": []}, "invalid_plan"),
        ({"rows": {"n": None, "p": []}}, "invalid_plan"),
        ({"breaks_before": {"n": "N2", "p": []}}, "invalid_plan"),
        (
            {"rows": {"n": [{"id": "P1", "left": "S", "right": "D"}], "p": []}},
            "invalid_plan",
        ),
        (
            {"rows": {"n": [{"id": "N1", "left": "S", "right": "S"}], "p": []}},
            "invalid_plan",
        ),
        (
            {
                "rows": {
                    "n": [
                        {"id": "N1", "left": "S", "right": "D"},
                        {"id": "N1", "left": "S", "right": "D"},
                    ],
                    "p": [],
                }
            },
            "invalid_plan",
        ),
        (
            {
                "rows": {
                    "n": [
                        {"id": "N1", "left": "D", "right": "S"},
                        {"id": "N2", "left": "S", "right": "D"},
                    ],
                    "p": [],
                }
            },
            "invalid_plan",
        ),
        ({"breaks_before": {"n": ["N1"], "p": []}}, "invalid_plan"),
        ({"breaks_before": {"n": ["P1"], "p": []}}, "invalid_plan"),
        ({"breaks_before": {"n": ["N2", "N2"], "p": []}}, "invalid_plan"),
        ({"gate_pairs": [{"n": "P1", "p": "P1", "net": "A"}]}, "invalid_plan"),
        ({"gate_pairs": [{"n": "N1", "p": "N2", "net": "A"}]}, "invalid_plan"),
        ({"gate_pairs": [{"n": "N1", "p": "P1", "net": "B"}]}, "invalid_plan"),
        (
            {
                "gate_pairs": [
                    {"n": "N1", "p": "P1", "net": "A"},
                    {"n": "N1", "p": "P2", "net": "A"},
                ]
            },
            "invalid_plan",
        ),
        (
            {
                "gate_pairs": [
                    {"n": "N1", "p": "P1", "net": "A"},
                    {"n": "N2", "p": "P1", "net": "A"},
                ]
            },
            "invalid_plan",
        ),
        ({"gate_pairs": ["N1"]}, "invalid_plan"),
        ({"gate_pairs": None}, "invalid_plan"),
    ],
)
def test_invalid_plans(change, code):
    with pytest.raises(RowScheduleError) as exc:
        schedule_row(copy.deepcopy(BASE), BASE_PLAN | change)
    assert exc.value.code == code


@pytest.mark.parametrize(
    "change,code",
    [
        ({"pdk": "sg13g2"}, "unsupported_pdk"),
        ({"pdk": None}, "unsupported_pdk"),
        ({"dbu_um": 0}, "invalid_dimension"),
        ({"dbu_um": float("inf")}, "invalid_dimension"),
        ({"dbu_um": "0.001"}, "invalid_dimension"),
        ({"schema_version": "klt.cmos_row.input/2"}, "invalid_input"),
        ({"devices": {}}, "invalid_input"),
        ({"devices": [{"id": "N1"}]}, "invalid_input"),
        ({"devices": [{"id": "N1", "polarity": "x"}]}, "invalid_input"),
        ({"devices": []}, "invalid_plan"),
    ],
)
def test_invalid_inputs(change, code):
    with pytest.raises(RowScheduleError) as exc:
        schedule_row(copy.deepcopy(BASE) | change, BASE_PLAN)
    assert exc.value.code == code


def test_duplicate_device():
    row = cell({"N1": N["N1"]}, {"P1": P["P1"]})
    row["devices"].append(row["devices"][0] | {"id": "n1"})
    with pytest.raises(RowScheduleError) as exc:
        schedule_row(row, layout("N1[S-D]", "P1[S-D]", [("N1", "P1", "A")]))
    assert (exc.value.code, str(exc.value)) == (
        "duplicate_device",
        "Repeated instance n1",
    )


@pytest.mark.parametrize(
    "key,value",
    [("w_dbu", 0), ("l_dbu", -1), ("w_dbu", 1000.0), ("l_dbu", True), ("w_dbu", None)],
)
def test_invalid_dimensions(key, value):
    row = copy.deepcopy(BASE)
    row["devices"][0][key] = value
    with pytest.raises(RowScheduleError) as exc:
        schedule_row(row, BASE_PLAN)
    assert (exc.value.code, str(exc.value)) == (
        "invalid_dimension",
        "N1: w_dbu and l_dbu must be positive integers",
    )


def _without(plan, key):
    return {k: v for k, v in plan.items() if k != key}


@pytest.mark.parametrize(
    "plan",
    [
        _without(BASE_PLAN, "gate_pairs"),
        _without(BASE_PLAN, "rows"),
        _without(BASE_PLAN, "breaks_before"),
        BASE_PLAN | {"breaks_before": {"n": [["N2"]], "p": []}},
        BASE_PLAN | {"breaks_before": {"n": [{}], "p": []}},
        BASE_PLAN | {"rows": {"n": [None], "p": []}},
        BASE_PLAN | {"rows": {"n": [{"id": ["N1"]}], "p": []}},
        BASE_PLAN | {"rows": {"n": [{"id": "N1", "left": ["S"]}], "p": []}},
        BASE_PLAN
        | {"rows": {"n": [{"id": "N1", "left": "S", "right": ["D"]}], "p": []}},
        BASE_PLAN | {"gate_pairs": [{"n": ["N1"], "p": "P1", "net": "A"}]},
    ],
)
def test_malformed_plan_fields_raise_invalid_plan(plan):
    with pytest.raises(RowScheduleError) as exc:
        schedule_row(copy.deepcopy(BASE), plan)
    assert exc.value.code == "invalid_plan"


@pytest.mark.parametrize(
    "change,code",
    [
        ({"devices": [None]}, "invalid_input"),
        ({"devices": ["N1"]}, "invalid_input"),
        ({"pdk": ["sky130"]}, "unsupported_pdk"),
    ],
)
def test_malformed_input_fields_raise_named_errors(change, code):
    with pytest.raises(RowScheduleError) as exc:
        schedule_row(copy.deepcopy(BASE) | change, BASE_PLAN)
    assert exc.value.code == code
