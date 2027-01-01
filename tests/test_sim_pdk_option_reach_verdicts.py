"""Verdicts that depend on what can actually be reached (issue #10314).

A ``.model`` only its own ``.subckt`` sees, an ``else`` no selection takes, a
flag string the launch may drop and a runner whose link target is gone must not
be read as evidence.
"""

from __future__ import annotations

import os

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from helpers.pdk_option_fixtures import RES_EXTRACTION, RUNNER, runner_with
from helpers.pdk_option_sim_fixtures import ONE_K, TWO_K, body, store
from helpers.pdk_option_sim_fixtures import RUNNER as RUNNER_PATH
from klayout_tools.pdk_option_devices import option_device_families
from klayout_tools.sim_errors import SimError
from klayout_tools.sim_pdk_option_check import (
    MODEL_OPTION_EXCLUDED_CODE,
    check_netlist,
    preflight,
)
from klayout_tools.sim_pdk_option_netlist import scan_instances

pytestmark = pytest.mark.usefixtures("pdk_isolation")

_MODEL = "ppolyf_u_2k_6p0"
_PROMOTE = (MODEL_OPTION_EXCLUDED_CODE,)


def _poly(info):
    (entry,) = [
        entry
        for entry in option_device_families(info)["options"]
        if entry["option"] == "poly_res"
    ]
    return entry


def test_a_subckt_local_model_does_not_settle_a_top_level_card(tmp_path, monkeypatch):
    """The include may give the name a value; the unused body's `.model` is not
    visible to the top-level card."""
    info = store(tmp_path, monkeypatch)
    netlist = body(
        tmp_path,
        f"V1 in 0 1\nR1 in 0 {_MODEL}\n.include params.inc\n"
        f".subckt unused a b\n.model {_MODEL} R (rsh=100)\n.ends\n",
    )

    report = check_netlist(netlist, pdk=info, fail_on_diagnostic=_PROMOTE)

    assert report["status"] == "not_checked"
    assert [item["reason"] for item in report["unjudged"]] == ["value_or_model"]
    assert preflight(netlist, info, _PROMOTE) == []


@pytest.mark.parametrize(
    "netlist, active, ambiguous",
    [
        # The body's model is not visible outside it: the parameter is a value.
        (".param m=1k\n.subckt s a b\n.model m r\n.ends\nR1 a b m\n", [], []),
        # It is visible in the body, and in those nested in it.
        (
            ".param m=1k\n.subckt s a b\n.model m r\nR1 a b m\n.ends\n",
            [],
            [("R1", ["m"])],
        ),
        (
            ".param m=1k\n.subckt s a b\n.model m r\n"
            ".subckt t a b\nR1 a b m\n.ends\n.ends\n",
            [],
            [("R1", ["m"])],
        ),
        # A parameter that may be declared wins over the model if it is.
        (
            ".if (x)\n.param m=1k\n.endif\n.model m r\nR1 a b m\n",
            [],
            [("R1", ["m"])],
        ),
    ],
)
def test_declarations_are_resolved_in_the_scope_of_the_card(netlist, active, ambiguous):
    scan = scan_instances(netlist)

    assert (scan.active, scan.ambiguous) == (active, ambiguous)


def _device(model):
    return (
        f"  extract_devices(resistor_with_bulk('{model}', 2000, BResistor),\n"
        "                  { 'R' => ppolyf_u_h_sub, 'C' => poly2_con, 'W' => sub })\n"
    )


def _with_else(*models):
    head, tail = RES_EXTRACTION.split("end\n\n# =", 1)
    arm = "else\n" + "".join(map(_device, models))
    return {"res_extraction.lvs": f"{head}{arm}end\n\n# ={tail}"}


def test_an_else_no_selection_takes_does_not_build_its_models(tmp_path, monkeypatch):
    info = store(tmp_path, monkeypatch, rule_decks=_with_else(_MODEL))
    netlist = body(tmp_path, TWO_K)

    assert _poly(info)["excluded"][_MODEL] == ["2k"]
    assert check_netlist(netlist, pdk=info)["status"] == "findings"
    with pytest.raises(SimError):
        preflight(netlist, info, _PROMOTE)


def test_a_model_only_an_unreached_else_declares_is_not_judged(tmp_path, monkeypatch):
    info = store(tmp_path, monkeypatch, rule_decks=_with_else("x_fallback"))
    netlist = body(tmp_path, "V1 in 0 1\nXr in 0 0 x_fallback\n")

    report = check_netlist(netlist, pdk=info, fail_on_diagnostic=_PROMOTE)

    assert "x_fallback" not in _poly(info)["excluded"]
    assert report["status"] == "not_checked"
    assert [item["reason"] for item in report["unjudged"]] == [
        "conditional_declaration"
    ]


@pytest.mark.parametrize(
    "selected, excluded", [("1k", ["2k", "3k"]), ("2k", None), ("3k", None)]
)
def test_an_else_is_taken_by_the_values_its_case_does_not_list(
    tmp_path, monkeypatch, selected, excluded
):
    second = (
        "case POLY_RES\nwhen '1k'\n"
        + _device("seen_1k")
        + "else\n"
        + _device("other_res")
        + "end\n"
    )
    info = store(
        tmp_path,
        monkeypatch,
        runner=runner_with(poly_res=selected),
        rule_decks={"res_extraction.lvs": RES_EXTRACTION + second},
    )

    assert _poly(info)["excluded"].get("other_res") == excluded
    assert "other_res" not in _poly(info)["undecided"]


_LAUNCH = (
    '    check_call(f"klayout -b -r {lvs_file} {build_switches_string(sws)}", '
    "shell=True)\n"
)
_FLAGS = "build_switches_string(sws)"
_JOINED = '    return " ".join(f"-rd {k}={v}" for k, v in sws.items())\n'


def _launching(*lines):
    assert _LAUNCH in RUNNER
    return runner_with(poly_res="2k").replace(
        _LAUNCH, "".join(f"    {line}\n" for line in lines)
    )


def _returning(*lines):
    assert _JOINED in RUNNER
    return runner_with(poly_res="2k").replace(
        _JOINED, "".join(f"    {line}\n" for line in lines)
    )


_DISCARDING = {
    "ternary": _launching(
        f"check_call(f\"klayout -b {{{_FLAGS} if CUSTOM else ''}}\", shell=True)"
    ),
    "and": _launching(f'check_call(f"klayout -b {{CUSTOM and {_FLAGS}}}", shell=True)'),
    "slice": _launching(f'check_call(f"klayout -b {{{_FLAGS}[:0]}}", shell=True)'),
    "format_spec": _launching(f'check_call(f"klayout -b {{{_FLAGS}:.0}}", shell=True)'),
    "guarded_store": _launching(
        'cmd = "klayout -b"',
        "if CUSTOM:",
        f'    cmd = f"{{cmd}} {{{_FLAGS}}}"',
        "check_call(cmd, shell=True)",
    ),
    "replaced_parameter": _launching(
        "if CUSTOM:",
        f'    lvs_file = f"{{lvs_file}} {{{_FLAGS}}}"',
        'check_call(f"klayout -b -r {lvs_file}", shell=True)',
    ),
    "popped": _launching(
        f'cmd = ["klayout", {_FLAGS}]', "cmd.pop()", "check_call(cmd)"
    ),
    "sliced_away": _launching(
        f'cmd = ["klayout", {_FLAGS}]', "del cmd[1:]", "check_call(cmd)"
    ),
    "second_return": _returning("if CUSTOM:", "    " + _JOINED.strip(), 'return ""'),
    "falls_off": _returning("if CUSTOM:", "    " + _JOINED.strip()),
}

_KEEPING = {
    "stored": _launching(
        f'cmd = f"klayout -b -r {{lvs_file}} {{{_FLAGS}}}"',
        "check_call(cmd, shell=True)",
    ),
    "shlex": _launching(
        f'cmd = f"klayout -b -r {{lvs_file}} " + {_FLAGS}',
        "check_call(shlex.split(cmd))",
    ),
    "list": _launching(
        f'check_call(["klayout", "-b", "-r", lvs_file] + {_FLAGS}.split())'
    ),
    "joined": _launching(
        f'check_call(" ".join(["klayout", "-r", lvs_file, {_FLAGS}]), shell=True)'
    ),
    "either_arm": _launching(
        f"flags = {_FLAGS}",
        'check_call(f"a -r {lvs_file} {flags}" if CUSTOM else f"b {flags}", '
        "shell=True)",
    ),
}


@pytest.mark.parametrize("shape", _DISCARDING)
def test_flags_a_launch_may_drop_select_nothing(tmp_path, monkeypatch, shape):
    info = store(tmp_path, monkeypatch, runner=_DISCARDING[shape])
    netlist = body(tmp_path, ONE_K)

    poly = _poly(info)

    assert poly["status"] == "unknown"
    assert poly["runner_cause"] == "flags_not_traced"
    assert all(
        option["excluded"] == {} for option in option_device_families(info)["options"]
    )
    assert preflight(netlist, info, _PROMOTE) == []


@pytest.mark.parametrize("shape", _KEEPING)
def test_flags_every_launch_keeps_still_select(tmp_path, monkeypatch, shape):
    info = store(tmp_path, monkeypatch, runner=_KEEPING[shape])

    assert _poly(info)["selected"] == "2k"
    assert _poly(info)["selected_from"] == "runner"


def test_a_runner_whose_link_target_is_gone_is_unreadable(tmp_path, monkeypatch):
    """The deck default must not stand in for a runner that is shipped."""
    info = store(tmp_path, monkeypatch)
    runner = os.path.join(info["root"], info["variant"], RUNNER_PATH)
    os.remove(runner)
    os.symlink(tmp_path / "moved_aside.py", runner)

    families = option_device_families(info)

    assert families["status"] == "unknown"
    assert {item["runner_cause"] for item in families["options"]} == {"unreadable_file"}
    for text in (ONE_K, TWO_K):
        netlist = body(tmp_path, text)
        assert check_netlist(netlist, pdk=info)["status"] == "not_checked"
        assert preflight(netlist, info, _PROMOTE) == []
