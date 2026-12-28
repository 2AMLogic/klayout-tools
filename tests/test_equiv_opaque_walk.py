"""The pieces of the pre-proof opaque-instance check, without Yosys
(issue #10887).

The design-JSON walk, the check's own script and its failures. The live-Yosys
regressions are in ``tests/test_equiv_opaque_instances.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools._verilog_params import UNSET_WHITEBOX_LINE, chparam_lines
from klayout_tools.equiv_errors import EquivError
from klayout_tools.equiv_opaque_check import _opaque_instance, opaque_check
from klayout_tools.equiv_yosys import (
    UNSET_DECLARED_LINE,
    _side_prep_lines,
    _side_read_lines,
    _YosysRunResult,
)


def _design(**modules: dict) -> dict:
    return {"modules": modules}


def _module(**cells: str) -> dict:
    """A module instantiating ``cells`` (instance name -> module)."""
    return {"cells": {name: {"type": kind} for name, kind in cells.items()}}


_BLACKBOX_MODULE = {"attributes": {"blackbox": "0" * 31 + "1"}}
_TOP = {"attributes": {"top": "0" * 31 + "1"}}


def test_walk_names_a_nested_instance_and_ignores_an_uninstantiated_module():
    design = _design(
        t=_module(u_sub="sub"),
        sub=_module(u_m="mac"),
        dead=_module(u_m="mac"),
        mac=_BLACKBOX_MODULE,
    )

    assert _opaque_instance(design, "t") == ("u_sub.u_m", "mac")


def test_walk_reports_the_shallowest_instance_in_sorted_order():
    design = _design(
        t=_module(b="sub", c="mac", a="sub"),
        sub=_module(u_m="mac"),
        mac=_BLACKBOX_MODULE,
    )

    assert _opaque_instance(design, "t") == ("c", "mac")


def test_walk_enters_a_shared_submodule_once():
    design = _design(
        t=_module(u_b="sub", u_a="sub"),
        sub=_module(u_m="mac"),
        mac=_BLACKBOX_MODULE,
    )

    assert _opaque_instance(design, "t") == ("u_a.u_m", "mac")


def test_walk_skips_only_one_instance_even_if_an_escaped_name_matches():
    design = _design(
        t=_module(**{"sub": "child", "sub.u": "mac"}),
        child=_module(u="mac"),
        mac=_BLACKBOX_MODULE,
    )

    assert _opaque_instance(design, "t", "sub.u") == ("sub.u", "mac")


def test_walk_keeps_a_literal_module_name_that_mentions_paramod():
    name = "mac$paramod_bank"
    design = _design(t=_module(u_m=name), **{name: _BLACKBOX_MODULE})

    assert _opaque_instance(design, "t") == ("u_m", name)


@pytest.mark.parametrize(
    "hdlname, expected",
    [("mac", "mac"), ("x ", "x"), (None, "$paramod\\mac\\W=3")],
    ids=["hdlname", "padded-bit-like-name", "no-hdlname"],
)
def test_walk_names_a_derived_module_from_its_hdlname(hdlname, expected):
    derived = "$paramod\\mac\\W=3"
    attributes = dict(_BLACKBOX_MODULE["attributes"])
    if hdlname is not None:
        attributes["hdlname"] = hdlname
    design = _design(t=_module(u_m=derived), **{derived: {"attributes": attributes}})

    assert _opaque_instance(design, "t") == ("u_m", expected)


def test_walk_visits_every_prefix_of_the_selected_path():
    """``a.`` and ``a.b.`` both prefix the selection ``a.b.c`` here: the
    escaped instance ``a.b`` holds a second ``b.c`` beside the cut one."""
    design = _design(
        t=_module(**{"a": "sub", "a.b": "sub"}),
        sub=_module(**{"b.c": "mac"}),
        mac=_BLACKBOX_MODULE,
    )

    assert _opaque_instance(design, "t", "a.b.c") == ("a.b.b.c", "mac")


@pytest.mark.parametrize(
    "attributes",
    [
        {"blackbox": "0" * 31 + "1"},
        {"blackbox": "true"},
        {"whitebox": "0" * 31 + "1"},
        {"klt_declared_blackbox": "0" * 31 + "1", "blackbox": "0" * 32},
    ],
    ids=["blackbox", "blackbox-string", "whitebox", "declared-blackbox-zero"],
)
def test_walk_stops_at_a_boxed_or_declared_module(attributes):
    design = _design(t=_module(u="mac"), mac={"attributes": attributes})

    assert _opaque_instance(design, "t") == ("u", "mac")


def test_walk_enters_an_undeclared_module_with_a_zero_attribute():
    sub = {**_module(u_m="mac"), "attributes": {"blackbox": "0" * 32}}
    design = _design(t=_module(u="sub"), sub=sub, mac=_BLACKBOX_MODULE)

    assert _opaque_instance(design, "t") == ("u.u_m", "mac")


@pytest.mark.parametrize(
    "design",
    [_design(t=_module(u="mac"), mac={}), _design(), {}],
    ids=["no-attribute", "no-top", "no-modules"],
)
def test_walk_finds_nothing_without_a_blackbox_attribute(design):
    assert _opaque_instance(design, "t") is None


def test_walk_ends_on_a_recursive_or_malformed_design():
    cycle = _design(t=_module(t="t"), mac=_BLACKBOX_MODULE)
    malformed = _design(t={"cells": {"u": 7, "v": None, "w": {}}})

    assert _opaque_instance(cycle, "t") is None
    assert _opaque_instance(malformed, "t") is None


# --- the check's own script and failures -------------------------------


def _declared(top: str, source: str) -> dict:
    return {
        "top": top,
        "sources": [source],
        "liberty": None,
        "blackbox_verilog": ["/bb.v"],
    }


def test_check_never_launches_yosys_without_a_declaration(tmp_path):
    def unexpected(*args, **kwargs):
        pytest.fail("yosys ran for a request that declares no blackbox")

    side = {"top": "t", "sources": ["/a.v"], "liberty": None}

    stop = opaque_check(side, side, str(tmp_path), 60.0, "yosys", run_yosys=unexpected)

    assert stop.diagnostics == []
    assert stop.elapsed_s == 0.0


def test_check_elaborates_each_side_and_dumps_before_any_opt(tmp_path):
    """The dump must precede ``opt_clean``, which drops an instance nothing
    reads: that is the removal this issue reports."""
    scripts: list[list[str]] = []

    def fake_run(script_path, timeout_s, yosys_binary):
        lines = Path(script_path).read_text(encoding="utf-8").splitlines()
        scripts.append(lines)
        for label, design in (
            ("gold", _design(t={**_module(u_m="mac"), **_TOP})),
            ("gate", _design(t=_TOP)),
        ):
            Path(f"{tmp_path}/equiv_opaque_{label}.json").write_text(
                json.dumps(design), encoding="utf-8"
            )
        return _YosysRunResult(False, 0, "", "", 0.25)

    stop = opaque_check(
        _declared("t", "/gold.v"),
        _declared("t", "/gate.v"),
        str(tmp_path),
        30.0,
        "/yosys",
        run_yosys=fake_run,
    )

    first, script = scripts
    assert first == script
    assert script[:9] == [
        "read_verilog -nowb /gold.v",
        UNSET_WHITEBOX_LINE,
        UNSET_DECLARED_LINE,
        "read_verilog -lib -setattr klt_declared_blackbox -nowb /bb.v",
        "hierarchy -check -top t",
        "proc",
        f"write_json {tmp_path}/equiv_opaque_gold.json",
        f"write_rtlil {tmp_path}/equiv_opaque_gold.il",
        "design -reset",
    ]
    assert script[9:15] == [
        "read_verilog -nowb /gate.v",
        UNSET_WHITEBOX_LINE,
        UNSET_DECLARED_LINE,
        "read_verilog -lib -setattr klt_declared_blackbox -nowb /bb.v",
        "hierarchy -check -top t",
        "proc",
    ]
    assert not [line for line in script if line.startswith("opt")]
    assert stop.elapsed_s == 0.5
    gold, gate = stop.proof_sides({"top": "t"}, {"top": "t"})
    assert gold["checked_design"] == f"{tmp_path}/equiv_opaque_gold.il"
    assert gate["checked_design"] == f"{tmp_path}/equiv_opaque_gate.il"
    assert _side_prep_lines("gold", gold, {})[0] == (
        f"read_rtlil {gold['checked_design']}"
    )
    assert stop.script_path == f"{tmp_path}/equiv_opaque.ys"
    assert Path(stop.log_path).is_file()


@pytest.mark.parametrize("dump", [None, "{}", "not JSON"])
def test_check_refuses_to_prove_without_a_usable_design_dump(tmp_path, dump):
    def run(script_path, timeout_s, yosys_binary):
        if dump is not None:
            (tmp_path / "equiv_opaque_gold.json").write_text(dump)
        return _YosysRunResult(False, 0, "", "", 0.1)

    side = _declared("t", "/a.v")
    with pytest.raises(EquivError, match="opaque-instance check.*gold"):
        opaque_check(side, side, str(tmp_path), 5.0, "yosys", run_yosys=run)


def test_check_reports_its_own_timeout_and_raises_a_yosys_error(tmp_path):
    side = _declared("t", "/a.v")
    timed_out = opaque_check(
        side,
        side,
        str(tmp_path),
        5.0,
        "yosys",
        run_yosys=lambda *args: _YosysRunResult(True, None, "", "", 5.0),
    )

    assert [d["code"] for d in timed_out.diagnostics] == ["process_timeout"]
    assert "5.0s" in timed_out.diagnostics[0]["message"]

    with pytest.raises(EquivError, match="is not part of the design"):
        opaque_check(
            side,
            side,
            str(tmp_path),
            5.0,
            "yosys",
            run_yosys=lambda *args: _YosysRunResult(
                False,
                1,
                "",
                "ERROR: Module `\\u_m' of type `\\mac' is not part of the design",
                0.1,
            ),
        )


def test_read_lines_are_what_precedes_hierarchy_in_the_side_preparation():
    side = {
        "top": "t",
        "sources": ["/a.v"],
        "liberty": "/cells.lib",
        "liberty_fallback": "/fb.lib",
        "blackbox_verilog": ["/bb.v"],
        "blackbox_liberty": ["/m.lib"],
        "parameters": {"W": 4},
    }

    read = _side_read_lines(side)

    assert read == [
        "read_liberty -ignore_miss_func /cells.lib",
        "read_verilog -nowb /a.v",
        UNSET_WHITEBOX_LINE,
        "read_liberty -ignore_miss_func -ignore_redef /fb.lib",
        "read_verilog -lib -nowb /bb.v",
        "read_liberty -lib /m.lib",
        *chparam_lines({"W": 4}, "t"),
    ]
    prep = _side_prep_lines("gold", side, {}, extra_opt=True)
    assert prep[: len(read)] == read
    assert prep[len(read)] == "hierarchy -check -top t"


@pytest.mark.parametrize("marked", [0, 2])
def test_check_refuses_to_prove_without_one_identifiable_top(tmp_path, marked):
    modules = {f"m{i}": _TOP for i in range(marked)}

    def run(script_path, timeout_s, yosys_binary):
        for label in ("gold", "gate"):
            (tmp_path / f"equiv_opaque_{label}.json").write_text(
                json.dumps(_design(t=_module(), **modules)), encoding="utf-8"
            )
        return _YosysRunResult(False, 0, "", "", 0.1)

    side = _declared("t", "/a.v")
    with pytest.raises(EquivError, match="could not identify the top module of gold"):
        opaque_check(side, side, str(tmp_path), 5.0, "yosys", run_yosys=run)


def test_walk_stops_at_a_boxed_top():
    top = {**_module(u="mac"), "attributes": {"klt_declared_blackbox": "1"}}

    assert _opaque_instance(_design(t=top), "t") == ("", "t")


@pytest.mark.parametrize("second_times_out", [False, True], ids=["differs", "late"])
def test_check_needs_two_reads_that_agree(tmp_path, second_times_out):
    reads = []

    def run(script_path, timeout_s, yosys_binary):
        reads.append(timeout_s)
        for label in ("gold", "gate"):
            (tmp_path / f"equiv_opaque_{label}.json").write_text(
                json.dumps(_design(t={**_module(), **_TOP})), encoding="utf-8"
            )
            (tmp_path / f"equiv_opaque_{label}.il").write_text(f"read {len(reads)}")
        timed_out = second_times_out and len(reads) == 2
        return _YosysRunResult(timed_out, 0, "", "", 2.0)

    side = _declared("t", "/a.v")

    def check():
        return opaque_check(side, side, str(tmp_path), 5.0, "yosys", run_yosys=run)

    if not second_times_out:
        with pytest.raises(EquivError, match="changed during the opaque-instance"):
            check()
    else:
        stop = check()
        assert [d["code"] for d in stop.diagnostics] == ["process_timeout"]
        assert stop.design_hash() is None
    assert reads == [5.0, 3.0]
