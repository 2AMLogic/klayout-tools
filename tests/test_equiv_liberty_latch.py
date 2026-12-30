"""The script text ``klt equiv`` generates to import Liberty latches with
``clear``, ``preset`` and ``clear_preset_var*`` faithfully (issue #12155).

No toolchain is needed here; ``test_equiv_liberty_latch_toolchain.py`` checks
what Yosys makes of it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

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
        # No simultaneous case at all.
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


@pytest.mark.parametrize("ignore_redef", [False, True])
@pytest.mark.parametrize("var1,var2", [("X", "X"), ("N", "N"), ("T", "T"), ("L", "X")])
def test_an_unmodelled_latch_value_becomes_a_failing_stub(
    tmp_path, var1, var2, ignore_redef
):
    path = tmp_path / "latch.lib"
    variables = f"clear_preset_var1 : {var1}; clear_preset_var2 : {var2};"
    path.write_text(_library(f"{_CONTROLS} {variables}"), encoding="utf-8")

    stub, full = liberty_logic_reads(str(path), "c.lib", ignore_redef=ignore_redef)

    flag = "-nooverwrite " if ignore_redef else ""
    assert stub.startswith(f"read_rtlil {flag}<<KLT_LIBERTY_EOT\nmodule \\LATSR\n")
    values = ",".join(sorted({var1, var2} - {"L", "H"}))
    reason = f"klt_unsupported_liberty_latch:cell=LATSR:clear_preset_var={values}:"
    assert reason in stub
    assert f"liberty={path} " in stub
    assert full == "read_liberty -ignore_miss_func -ignore_redef c.lib"


def test_a_line_continuation_does_not_hide_a_latch(tmp_path):
    library = _library(f"{_CONTROLS} clear_preset_var1 : L; clear_preset_var2 : H;")
    library = library.replace("latch (", "latch\\\n (").replace(
        "clear_preset_var1 :", "clear_preset_var1\\\n :"
    )

    assert 'preset : "(!SN) & !(!RN)";' in _rewritten(tmp_path, library)
