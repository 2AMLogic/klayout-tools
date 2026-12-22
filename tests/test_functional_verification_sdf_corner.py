"""``options.sdf.corner`` is the only source of an annotated run's delay corner
(issue #10476).

Icarus honours the last ``-T`` it is given, and ``options.build_args`` follow
the ``-T <corner>`` that ``options.sdf`` adds. A ``-T`` among them would
replace the corner while ``environment.sdf.corner`` still echoed the request,
so it is refused at request validation. No test here needs a simulator.
"""

from __future__ import annotations

import pytest

from klayout_tools import functional_verification as fv
from klayout_tools import functional_verification_hdl_units as hdl_units
from test_functional_verification_sdf_units import _DispatchSpy
from test_functional_verification_verilog_top import _edit, _stage

_CORNER_CASES = [
    (["-Tmax"], "-Tmax"),
    (["-T", "max"], "-T"),
    (["-vTmax"], "-vTmax"),
    (["-Ttyp"], "-Ttyp"),
    (["-T", "typ"], "-T"),
    (["-W", "all", "-Tmin"], "-Tmin"),
]
_CORNER_ARGS = [args for args, _ in _CORNER_CASES]


@pytest.mark.parametrize("testbench", ["verilog_top", "module"])
@pytest.mark.parametrize("build_args,offending_entry", _CORNER_CASES)
def test_sdf_refuses_a_delay_corner_in_build_args(
    tmp_path, build_args, offending_entry, testbench
):
    request = _stage(tmp_path, "request-sdf.json")  # options.sdf.corner: "typ"
    updates = {"options.build_args": build_args}
    if testbench == "module":
        (tmp_path / "test_and2.py").write_text("")
        updates["testbench"] = {"module": "test_and2"}
    with pytest.raises(fv.FunctionalVerificationError) as excinfo:
        fv.run_functional_verification(_edit(request, **updates))
    message = str(excinfo.value)
    assert f"options.build_args entry {offending_entry!r}" in message
    assert "set options.sdf.corner" in message
    assert not (tmp_path / ".klt").exists()  # refused before anything is written


@pytest.mark.parametrize("build_args", _CORNER_ARGS)
def test_refusal_is_made_while_the_options_are_resolved(tmp_path, build_args):
    """Before the SDF is read, so it does not rest on the time-unit preflight,
    which scans ``build_args`` only when the SDF carries a delay."""
    (tmp_path / "empty.sdf").write_text("(DELAYFILE)\n")
    options = {"sdf": {"file": "empty.sdf"}, "build_args": build_args}
    with pytest.raises(fv.FunctionalVerificationError, match="options.sdf.corner"):
        fv._resolve_options(options, "icarus", str(tmp_path))


@pytest.mark.parametrize("build_args", _CORNER_ARGS)
def test_delay_corner_in_build_args_reaches_the_build_without_sdf(
    tmp_path, monkeypatch, build_args
):
    spy = _DispatchSpy()
    monkeypatch.setattr(fv, "_run_verilog_top", spy)
    request = _edit(_stage(tmp_path), **{"options.build_args": build_args})
    fv.run_functional_verification(request)
    assert [call["build_args"] for call in spy.calls] == [build_args]


@pytest.mark.parametrize(
    "build_args,entry",
    [
        (["-g2012", "-DT", "-Wall", "-pfileline=1", "-tvvp"], None),
        (["-I", "-Tmax"], None),  # the operand of -I
        (["-s", "-T", "max"], None),  # the operand of -s, then a source file
        (["--", "-Tmax"], None),  # a source file after the option terminator
        (["-"], None),
        (["tb.v", "-Tmax"], "-Tmax"),  # GNU getopt permutes past a source file
        (["-s", "and2", "-EiRSuvVTmin"], "-EiRSuvVTmin"),
        (["-ZTmax"], "-ZTmax"),  # an unknown letter cannot hide a corner
    ],
)
def test_corner_build_arg_follows_the_icarus_option_parser(build_args, entry):
    assert hdl_units._corner_build_arg(build_args) == entry
