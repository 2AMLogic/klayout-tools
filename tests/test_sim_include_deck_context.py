"""The whole deck's context in every include-closure reader (PR #11622, second
review of issue #10657): what each corner declares, what the parameter file
and netlist assign around the libraries, and what an unused section or a
repeated include must not change.
"""

from __future__ import annotations

import re
import subprocess

import pytest

from helpers.tool_probes import requires_ngspice
from klayout_tools import op_sanity, sim, sim_mismatch_closure, sim_model_bins
from klayout_tools import sim_mismatch_declarations as decl
from klayout_tools.sim_errors import SimError
from klayout_tools.sim_mismatch_gate import GateError

FF, SS = "mos_ff_mismatch", "mos_ss_mismatch"


def _write(root, files):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


def _section(name, body):
    return f".lib {name}\n{body}.endl {name}\n"


def _cards(root, sections, *, param_file=None):
    """``mismatch_scale: 2``'s cards for one bundle of ``sections``."""
    point = sim.expand_corners({"process": [sections[0]]}, [])[0]
    point.process_sections = list(sections)
    models = {"lib": "top.lib"}
    if param_file:
        models["param_file"] = param_file
    return sim._resolve_mismatch_scale(
        {"mismatch_scale": 2},
        "ihp-sg13g2",
        corner_points=[point],
        models=models,
        request_dir=str(root),
        netlist_path=str(root / "body.cir"),
    ).cards


def _engine_value(root, sections, *, param_file=None):
    """The ``s_mm`` ngspice ends with for the same deck."""
    lead = f".include {root / param_file}\n" if param_file else ""
    libs = "".join(f".lib {root / 'top.lib'} {name}\n" for name in sections)
    deck = root / "deck.cir"
    deck.write_text(
        f"* deck\n{lead}{libs}.include {root / 'body.cir'}\nv1 a 0 1\n"
        "r1 a 0 {s_mm}\n.control\nop\nlet r = -1/i(v1)\nprint r\n.endc\n.end\n"
    )
    out = subprocess.run(
        ["ngspice", "-b", str(deck)], capture_output=True, text=True, cwd=root
    ).stdout
    found = re.search(r"^r = (\S+)", out, re.MULTILINE)
    assert found, out
    return float(found.group(1))


VALUE_DECKS = {
    "a repeated section applies again": (
        {
            "top.lib": _section(FF, ".param s_mm = 1000\n")
            + _section(SS, ".param s_mm = 3000\n"),
            "body.cir": "* body\n",
        },
        [FF, SS, FF],
        None,
    ),
    "the netlist assigns after the libraries": (
        {
            "top.lib": _section(FF, ".param s_mm = 1000\n"),
            "body.cir": ".include late.inc\n",
            "late.inc": ".param s_mm = 3000\n",
        },
        [FF],
        None,
    ),
    "an include named through a variable": (
        {
            "top.lib": _section(
                FF, ".param s_mm = 1000\n.include $KLTJPROBE/another.inc\n"
            ),
            "body.cir": "* body\n",
            "var/another.inc": ".param s_mm = 3000\n",
        },
        [FF],
        None,
    ),
    "the parameter file's library is read first": (
        {
            "pf.inc": ".lib early/early.lib pre\n",
            "early/early.lib": _section("pre", "* nothing\n"),
            "early/empty.inc": "* empty\n",
            "early/sel.inc": ".param s_mm = 3000\n",
            "m/sel.inc": ".param s_mm = 1000\n",
            "top.lib": _section(FF, ".include m/inner.inc\n"),
            "m/inner.inc": ".include sel.inc\n",
        },
        [FF],
        "pf.inc",
    ),
}
VALUE_DECKS["the parameter file's library is read first"][0]["early/early.lib"] = (
    _section("pre", ".include empty.inc\n")
)
VALUE_DECKS["the parameter file's library is read first"][0]["body.cir"] = "* b\n"


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("name", VALUE_DECKS)
def test_mismatch_scale_takes_the_value_the_whole_deck_ends_with(
    tmp_path, monkeypatch, name
):
    files, sections, param_file = VALUE_DECKS[name]
    monkeypatch.setenv("KLTJPROBE", str(tmp_path / "var"))
    _write(tmp_path, files)
    want = _engine_value(tmp_path, sections, param_file=param_file)
    cards = _cards(tmp_path, sections, param_file=param_file)
    assert cards == (("s_mm", 2.0 * want),)


def test_sigma_names_ignore_case_across_corners(tmp_path):
    _write(
        tmp_path,
        {
            "top.lib": _section(FF, ".param S_MM = 1000\n")
            + _section(SS, ".param s_mm = 3000\n"),
            "body.cir": "* body\n",
        },
    )
    with pytest.raises(SimError, match="different nominals"):
        sim._resolve_mismatch_scale(
            {"mismatch_scale": 2},
            "ihp-sg13g2",
            corner_points=sim.expand_corners({"process": [FF, SS]}, []),
            models={"lib": "top.lib"},
            request_dir=str(tmp_path),
        )


def test_an_unread_include_in_a_plain_section_refuses_the_scale(tmp_path):
    files = {f"{i}.inc": f".include {i + 1}.inc\n" for i in range(21)}
    files["21.inc"] = ".param s_mm = 3000\n"
    files["top.lib"] = _section(FF, ".param s_mm = 1000\n") + _section(
        "res", ".include 0.inc\n"
    )
    files["body.cir"] = "* body\n"
    _write(tmp_path, files)
    with pytest.raises(SimError, match="may reassign a mismatch sigma"):
        _cards(tmp_path, [FF, "res"])


@pytest.mark.parametrize("both", [False, True], ids=["one-corner", "every-corner"])
def test_an_instance_parameter_must_be_declared_in_every_corner(tmp_path, both):
    second = "mm_ok=1" if both else "q=1"
    _write(
        tmp_path,
        {
            "top.lib": _section("ff", ".include ff.inc\n")
            + _section("ss", ".include ss.inc\n"),
            "ff.inc": ".subckt dev a b mm_ok=1\n.ends\n",
            "ss.inc": f".subckt dev a b {second}\n.ends\n",
            "body.cir": "x1 a 0 dev\n",
        },
    )
    declared = decl.collect(
        str(tmp_path / "body.cir"),
        "mm_ok",
        sim.expand_corners({"process": ["ff", "ss"]}, []),
        str(tmp_path / "top.lib"),
        lambda ref: ref,
    )
    assert ("mm_ok" in declared["dev"]) is both


def _supply(root, key, *, param_file=None):
    points = sim.expand_corners({"supply_v": {key: [1, 2]}}, [])
    return sim._validate_supply_override_targets(
        str(root / "body.cir"), points, param_file
    )


def test_an_unused_sections_library_card_does_not_hide_a_supply_typo(tmp_path):
    _write(
        tmp_path,
        {
            "body.cir": ".lib cells.lib tt\n",
            "cells.lib": _section("tt", "v1 a 0 1\n")
            + _section("unused", ".lib other.lib x\n"),
            "other.lib": _section("x", "* x\n"),
        },
    )
    with pytest.raises(SimError, match="vtypo"):
        _supply(tmp_path, "vtypo")


def test_the_supply_preflight_reads_the_parameter_file_first(tmp_path):
    _write(
        tmp_path,
        {
            "params/pf.inc": ".include ../pf/empty.inc\n",
            "pf/empty.inc": "* empty\n",
            "pf/sel.inc": "v1 a 0 1\n",
            "sel.inc": "v2 a 0 1\n",
            "body.cir": ".include sel.inc\n",
        },
    )
    assert _supply(tmp_path, "v1", param_file=str(tmp_path / "params/pf.inc")) == []


@pytest.mark.parametrize("how", ["param-file", "cd"])
def test_source_that_may_load_another_file_is_refused(tmp_path, how):
    control = "cd extra\n" if how == "cd" else ""
    _write(
        tmp_path,
        {
            "body.cir": f".include orig/empty.inc\n.control\n{control}source s.sp\n"
            ".endc\n",
            "orig/empty.inc": "* empty\n",
            "orig/s.sp": "r1 a 0 1000\n",
            "extra/s.sp": "r1 a 0 3000\n",
            "extra/empty.inc": "* empty\n",
            "pf.inc": ".include extra/empty.inc\n",
        },
    )
    param_file = str(tmp_path / "pf.inc") if how == "param-file" else None
    with pytest.raises(GateError, match="source s.sp"):
        sim_mismatch_closure.flatten(
            str(tmp_path / "body.cir"), deck_files=(param_file, [])
        )


def test_an_unused_section_does_not_steer_the_bin_search(tmp_path):
    def model(lmin, lmax):
        return f".model n.0 nmos lmin={lmin} lmax={lmax} wmin=1u wmax=9u\n"

    _write(
        tmp_path,
        {
            "top.lib": _section("unused", ".lib other/x.lib x\n")
            + _section("tt", ".lib tt/t.lib t\n"),
            "other/x.lib": _section("x", ".include empty.inc\n"),
            "other/empty.inc": "* empty\n",
            "other/p.inc": model("8u", "9u"),
            "tt/t.lib": _section("t", ".include p.inc\n"),
            "tt/p.inc": model("0.1u", "2u"),
        },
    )
    top = str(tmp_path / "top.lib")
    bins = sim_model_bins.parse_bins(top, decks=[[(top, "tt")]])
    assert bins["n"] == [pytest.approx((1e-7, 2e-6, 1e-6, 9e-6))]


def test_each_subckt_that_includes_a_file_gets_its_cards(tmp_path):
    _write(tmp_path, {"div.inc": "r1 in middle 1\nr2 middle 0 1\n"})
    parsed = op_sanity.parse_netlist(
        ".subckt a in\n.include div.inc\n.include div.inc\n.ends\n"
        ".subckt b in\n.include div.inc\n.ends\n"
        "xa n a\nxb n b\n",
        {},
        str(tmp_path),
    )
    assert {"xa.middle", "xb.middle"} <= set(parsed.nodes)


def test_whole_library_bin_walk_follows_lib_cards_once(tmp_path):
    """Without corner decks every ``.lib <file> <section>`` card is followed,
    and two libraries that name each other terminate."""
    card = ".model n.0 nmos lmin=0.1u lmax=2u wmin=1u wmax=9u\n"
    _write(
        tmp_path,
        {
            "top.lib": _section("outer", ".lib inner.lib inner\n"),
            "inner.lib": _section("inner", card + ".lib top.lib outer\n"),
        },
    )
    bins = sim_model_bins.parse_bins(str(tmp_path / "top.lib"))
    assert bins["n"] == [pytest.approx((1e-7, 2e-6, 1e-6, 9e-6))]


def test_stimulus_sees_elements_from_the_netlists_includes(tmp_path):
    _write(
        tmp_path,
        {"inc.sp": "v9 a 0 1\n", "body.cir": ".include inc.sp\nr1 a 0 1k\n"},
    )
    elements = sim._stimulus_existing_elements(str(tmp_path / "body.cir"))
    assert {"v9", "r1"} <= {name.lower() for name in elements}
