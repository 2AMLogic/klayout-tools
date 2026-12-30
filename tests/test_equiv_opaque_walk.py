"""The pieces of the pre-proof opaque-instance check, without Yosys
(issue #10887).

The design-JSON walk, the check's own script and its failures. The live-Yosys
regressions are in ``tests/test_equiv_opaque_instances.py``.
"""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from klayout_tools._verilog_params import UNSET_WHITEBOX_LINE, chparam_lines
from klayout_tools.equiv_errors import EquivError
from klayout_tools.equiv_opaque_check import (
    OpaqueStop,
    _opaque_instance,
    guard_stop,
    opaque_check,
)
from klayout_tools.equiv_yosys import (
    INSTANCE_GUARD,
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

    assert _opaque_instance(design, "t", frozenset({"sub.u"})) == ("sub.u", "mac")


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

    assert _opaque_instance(design, "t", frozenset({"a.b.c"})) == ("a.b.b.c", "mac")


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


def _write_deps(deps: str, script_path: str, *inputs: Path) -> None:
    Path(deps).write_text(
        "output: " + " ".join([script_path, *map(str, inputs)]) + "\n",
        encoding="utf-8",
    )


def test_check_never_launches_yosys_without_a_declaration(tmp_path):
    def unexpected(*args, **kwargs):
        pytest.fail("yosys ran for a request that declares no blackbox")

    side = {"top": "t", "sources": ["/a.v"], "liberty": None}

    stop = opaque_check(side, side, str(tmp_path), 60.0, "yosys", run_yosys=unexpected)

    assert stop.diagnostics == []
    assert stop.elapsed_s == 0.0


def test_check_elaborates_each_side_and_dumps_before_any_opt(tmp_path, monkeypatch):
    """The dump must precede ``opt_clean``, which drops an instance nothing
    reads: that is the removal this issue reports."""
    scripts: list[list[str]] = []
    marker = "library_origin_for_test"
    monkeypatch.setattr(
        "klayout_tools.equiv_opaque_check.new_declaration_marker", lambda: marker
    )

    def fake_run(script_path, timeout_s, yosys_binary, deps):
        _write_deps(deps, script_path)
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
    for offset, label in ((0, "gold"), (10, "gate")):
        assert script[offset : offset + 10] == [
            f"read_verilog -nowb /{label}.v",
            UNSET_WHITEBOX_LINE,
            f"read_verilog -lib -setattr {marker} -nowb /bb.v",
            "hierarchy -check -top t",
            "setattr -mod -unset klt_declared_blackbox =A:klt_declared_blackbox",
            f"setattr -mod -set klt_declared_blackbox 1 -unset {marker} =A:{marker}",
            "proc",
            f"write_json {tmp_path}/equiv_opaque_{label}.json",
            f"write_rtlil {tmp_path}/equiv_opaque_{label}.il",
            "design -reset",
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
    def run(script_path, timeout_s, yosys_binary, deps):
        _write_deps(deps, script_path)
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

    def run(script_path, timeout_s, yosys_binary, deps):
        _write_deps(deps, script_path)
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

    def run(script_path, timeout_s, yosys_binary, deps):
        _write_deps(deps, script_path)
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


def test_check_retries_a_directory_only_change(tmp_path):
    """A directory moved away and back leaves the files alone: read again."""
    directory = tmp_path / "rtl"
    directory.mkdir()
    source = directory / "input.v"
    source.write_text("module t; endmodule")
    runs = []

    def run(script_path, timeout_s, yosys_binary, deps):
        runs.append(timeout_s)
        _write_deps(deps, script_path, source)
        for label in ("gold", "gate"):
            (tmp_path / f"equiv_opaque_{label}.json").write_text(
                json.dumps(_design(t=_TOP)), encoding="utf-8"
            )
            (tmp_path / f"equiv_opaque_{label}.il").write_text("rtlil")
        if len(runs) == 2:
            time.sleep(0.02)  # past one tick of a coarse file system clock
            directory.rename(tmp_path / "parked").rename(directory)
        return _YosysRunResult(False, 0, "", "", 0.1)

    side = _declared("t", str(source))
    stop = opaque_check(side, side, str(tmp_path), 5.0, "yosys", run_yosys=run)

    assert len(runs) >= 3
    assert stop.diagnostics == []


def test_check_requires_fresh_yosys_dependency_evidence(tmp_path):
    def run(*args):
        return _YosysRunResult(False, 0, "", "", 0.1)

    side = _declared("t", "/a.v")
    with pytest.raises(EquivError, match="cannot read Yosys input dependencies"):
        opaque_check(side, side, str(tmp_path), 5.0, "yosys", run_yosys=run)


def test_check_budget_exhausted_by_discovery_is_a_timeout(tmp_path):
    runs = []

    def run(script_path, timeout_s, yosys_binary, deps):
        runs.append(timeout_s)
        _write_deps(deps, script_path)
        return _YosysRunResult(False, 0, "", "", timeout_s)

    side = _declared("t", "/a.v")
    stop = opaque_check(side, side, str(tmp_path), 5.0, "yosys", run_yosys=run)

    assert runs == [5.0]
    assert [d["code"] for d in stop.diagnostics] == ["process_timeout"]
    assert stop.design_hash() is None


# --- the guard of a request that declares nothing (#10911) ------------------

_TRIPPED = "ERROR: Assertion failed: selection is not empty: =* * %d %C * %i"


def test_every_side_preparation_ends_its_elaboration_with_the_guard():
    side = {"top": "t", "sources": ["/a.v"], "liberty": None}
    prep = _side_prep_lines("gold", side, {})

    assert prep[prep.index("proc") + 1] == INSTANCE_GUARD
    checked = _side_prep_lines("gold", {**side, "checked_design": "/g.il"}, {})
    assert INSTANCE_GUARD not in checked


@pytest.mark.parametrize(
    "run",
    [
        _YosysRunResult(False, 0, _TRIPPED, "", 0.1),
        _YosysRunResult(False, 1, "", "ERROR: something else", 0.1),
        _YosysRunResult(True, None, "", "", 0.1),
    ],
    ids=["succeeded", "another-error", "timed-out"],
)
def test_guard_stop_ignores_a_run_the_guard_did_not_abort(run):
    def unexpected(**kwargs):
        pytest.fail("the check ran for a proof the guard did not abort")

    assert guard_stop(run, unexpected, 1.0) is None


def test_guard_stop_runs_the_check_and_charges_the_time_already_spent():
    diagnostic = {"severity": "error", "code": "opaque_cell_unprovable"}
    calls = []

    def check(**kwargs):
        calls.append(kwargs)
        return OpaqueStop(0.5, "s.ys", "s.log", [diagnostic])

    run = _YosysRunResult(False, 1, "", _TRIPPED, 0.1)
    stop = guard_stop(run, check, 1.25)

    assert calls == [{"instance_found": True}]
    assert stop.diagnostics == [diagnostic]
    assert stop.elapsed_s == 1.75


def test_guard_stop_never_passes_a_proof_the_check_cannot_explain():
    """The sources changed between the proof's read and the check's."""
    run = _YosysRunResult(False, 1, _TRIPPED, "", 0.1)

    with pytest.raises(EquivError, match="changed during the opaque-instance"):
        guard_stop(run, lambda **kwargs: OpaqueStop(0.0, "s.ys", "s.log", []), 0.0)


def test_an_instance_found_by_the_guard_is_checked_without_a_declaration(tmp_path):
    def run(script_path, timeout_s, yosys_binary, deps):
        _write_deps(deps, script_path)
        for label in ("gold", "gate"):
            design = _design(t={**_module(u="mac"), **_TOP}, mac=_BLACKBOX_MODULE)
            (tmp_path / f"equiv_opaque_{label}.json").write_text(json.dumps(design))
        return _YosysRunResult(False, 0, "", "", 0.1)

    side = {"top": "t", "sources": ["/a.v"], "liberty": None}
    stop = opaque_check(
        side, side, str(tmp_path), 5.0, "yosys", run_yosys=run, instance_found=True
    )

    assert [d["code"] for d in stop.diagnostics] == ["opaque_cell_unprovable"] * 2
