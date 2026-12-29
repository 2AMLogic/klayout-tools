"""The script text ``klt equiv`` generates to import Liberty latches with
``clear``, ``preset`` and ``clear_preset_var*`` faithfully (issue #12155).

No toolchain is needed here; ``test_equiv_liberty_latch_toolchain.py`` checks
what Yosys makes of it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools.equiv import EquivError
from klayout_tools.equiv_liberty_ff import liberty_logic_reads

_PINS = """\
    pin (E) { direction : input; }
    pin (D) { direction : input; }
    pin (RN) { direction : input; }
    pin (SN) { direction : input; }
    pin (Q) { direction : output; function : "IQ"; }
"""

_CONTROLS = 'clear : "!RN"; preset : "!SN";'


def _library(attributes: str, states: str = "IQ, IQN") -> str:
    return (
        "library (t) {\n  cell (LATSR) {\n"
        f'    latch ({states}) {{ enable : "E"; data_in : "D"; {attributes} }}\n'
        f"{_PINS}  }}\n}}\n"
    )


def _reads(tmp_path: Path, text: str) -> list[str]:
    path = tmp_path / "latch.lib"
    path.write_text(text, encoding="utf-8")
    return liberty_logic_reads(str(path), "latch.lib")


def _rewritten(tmp_path: Path, text: str) -> str:
    first, second = _reads(tmp_path, text)
    assert second == "read_liberty -ignore_miss_func -ignore_redef latch.lib"
    assert "clear_preset_var" not in first
    return first


@pytest.mark.parametrize(
    "variables",
    [
        "clear_preset_var1 : L; clear_preset_var2 : H;",
        'clear_preset_var1 : "L"; clear_preset_var2 : "H";',
        # One declared level leaves the other variable as its inverse.
        "clear_preset_var1 : L;",
        "clear_preset_var2 : H;",
        "clear_preset_var1 : L; clear_preset_var2 : X;",
    ],
)
def test_a_clear_priority_latch_gates_preset_off(tmp_path, variables):
    first = _rewritten(tmp_path, _library(f"{_CONTROLS} {variables}"))

    assert first.count("latch (") == 1
    assert "latch (IQ, IQN)" in first
    assert 'clear : "!RN";' in first
    assert 'preset : "(!SN) & !(!RN)";' in first
    assert 'data_in : "D"' in first


@pytest.mark.parametrize(
    "attributes",
    [
        # Yosys already lets preset win.
        f"{_CONTROLS} clear_preset_var1 : H; clear_preset_var2 : L;",
        f"{_CONTROLS} clear_preset_var1 : H;",
        f"{_CONTROLS} clear_preset_var2 : L;",
        # Unconstrained, or no simultaneous case at all.
        f"{_CONTROLS} clear_preset_var1 : X; clear_preset_var2 : X;",
        _CONTROLS,
        'clear : "!RN"; clear_preset_var1 : L;',
        'preset : "!SN"; clear_preset_var1 : L;',
    ],
)
def test_a_latch_yosys_already_reads_correctly_is_left_alone(tmp_path, attributes):
    assert _reads(tmp_path, _library(attributes)) == [
        "read_liberty -ignore_miss_func latch.lib"
    ]


@pytest.mark.parametrize(
    "level, first_gated, second_gated",
    [
        # IQ low: clear wins it. IQN low: preset (which clears IQN) wins it.
        (
            "L",
            ('clear : "!RN";', 'preset : "(!SN) & !(!RN)";'),
            ('clear : "!SN";', 'preset : "(!RN) & !(!SN)";'),
        ),
        (
            "H",
            ('clear : "(!RN) & !(!SN)";', 'preset : "!SN";'),
            ('clear : "(!SN) & !(!RN)";', 'preset : "!RN";'),
        ),
    ],
)
def test_equal_levels_give_the_second_state_its_own_latch(
    tmp_path, level, first_gated, second_gated
):
    variables = f"clear_preset_var1 : {level}; clear_preset_var2 : {level};"
    text = _rewritten(
        tmp_path, _library(f"{_CONTROLS} {variables}", states='"IQ","IQ_N"')
    )

    head, first, second = text.split("latch (")
    assert first.startswith("IQ, klt_spare_IQ)")
    assert second.startswith("IQ_N, klt_spare_IQ_N)")
    assert 'data_in : "D"' in first and 'data_in : "!(D)";' in second
    assert all(line in first for line in first_gated)
    assert all(line in second for line in second_gated)


@pytest.mark.parametrize("value", ["N", "T"])
def test_a_no_change_or_toggle_latch_is_refused_by_name(tmp_path, value):
    variables = f"clear_preset_var1 : {value}; clear_preset_var2 : {value};"

    with pytest.raises(EquivError) as error:
        _reads(tmp_path, _library(f"{_CONTROLS} {variables}"))

    message = str(error.value)
    assert str(tmp_path / "latch.lib") in message
    assert "latch cell 'LATSR'" in message
    assert f"'{value}'" in message
