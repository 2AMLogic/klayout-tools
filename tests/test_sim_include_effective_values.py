"""What an include closure ends up *saying*, not only which files it names
(PR #11622 review of issue #10657).

Each layout's probe is one name defined in several places, so the value a
reader ends up with shows which file it read and in which order it applied
it. ngspice measures the same tree (:mod:`helpers.sim_include_layouts`), so
the expected value is the engine's, never hard-coded.
"""

from __future__ import annotations

import pytest

from helpers import sim_include_layouts as table
from helpers.tool_probes import requires_ngspice
from klayout_tools import (
    op_sanity,
    sim,
    sim_alter_scan,
    sim_mismatch_closure,
    sim_mismatch_sensitivity_model,
)
from klayout_tools import sim_mismatch_declarations as decl
from klayout_tools.sim_errors import SimError
from klayout_tools.sim_include_reader import closure_files

_Layout = table.Layout


def _model(name, section, files, **extra):
    return _Layout(
        name,
        {"body.cir": table.BODY, "m/top.lib": table.library(section), **files},
        shape="model",
        **extra,
    )


VALUE_LAYOUTS = (
    _model(
        "an earlier process library's directory comes first",
        ".include p.inc\n",
        {
            "pre/front.lib": table.library(".include x.inc\n"),
            "pre/x.inc": table.EMPTY,
            "pre/p.inc": "@@1000@@",
            "m/p.inc": "@@3000@@",
        },
        earlier="pre/front.lib",
    ),
    _model(
        "an unused section's includes are read too",
        ".include later/empty\n.include p.inc\n",
        {
            "m/top.lib": ".lib unused\n.include pre/empty\n.endl unused\n"
            + table.library(".include later/empty\n.include p.inc\n"),
            "m/pre/empty": table.EMPTY,
            "m/later/empty": table.EMPTY,
            "m/pre/p.inc": "@@1000@@",
            "m/later/p.inc": "@@3000@@",
        },
    ),
    _model(
        "a repeated include applies again",
        ".include a.inc\n@@2000@@.include a.inc\n",
        {"m/a.inc": "@@1000@@"},
    ),
    _model(
        "a quoted include overrides an earlier value",
        '@@3000@@.include "dir name/params.inc"\n',
        {"m/dir name/params.inc": "@@1000@@"},
    ),
    _model(
        "a .lib card inside an inline include",
        "@@3000@@.include a.inc\n",
        {
            "m/a.inc": '.lib "n.lib" sel\n',
            "m/n.lib": table.library("@@1000@@", "sel"),
        },
    ),
)


def _scaled(tree, layout):
    """The cards ``monte_carlo.mismatch_scale: 2`` emits for ``layout``."""
    layout.write(tree, lambda number: f".param s_mm = {number}\n")
    library = tree / layout.library
    library.write_text(library.read_text().replace(" tt", " mos_tt_mismatch"))
    sections = ["mos_tt_mismatch"]
    point = sim.expand_corners({"process": sections}, [])[0]
    if layout.earlier:
        point.process_sections = ["tt", *sections]
        point.process_section_libs = [layout.earlier, layout.library]
    return sim._resolve_mismatch_scale(
        {"mismatch_scale": 2},
        "ihp-sg13g2",
        corner_points=[point],
        models={"lib": layout.library},
        request_dir=str(tree),
        netlist_path=str(tree / "body.cir"),
    ).cards


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("layout", VALUE_LAYOUTS, ids=lambda layout: layout.name)
def test_mismatch_scale_takes_the_nominal_ngspice_ends_with(tmp_path, layout):
    engine = tmp_path / "engine"
    engine.mkdir()
    want = layout.measured(engine, tmp_path / "corner")
    assert want is not None
    assert _scaled(tmp_path / "klt", layout) == (("s_mm", 2.0 * want),)


@pytest.mark.parametrize("same", [False, True], ids=["differ", "agree"])
def test_corners_must_agree_on_a_nominal(tmp_path, same):
    (tmp_path / "top.lib").write_text(
        ".lib mos_ff_mismatch\n.param s_mm = 1000\n.endl\n"
        f".lib mos_ss_mismatch\n.param s_mm = {1000 if same else 3000}\n.endl\n"
    )

    def resolve():
        return sim._resolve_mismatch_scale(
            {"mismatch_scale": 2},
            "ihp-sg13g2",
            corner_points=sim.expand_corners(
                {"process": ["mos_ff_mismatch", "mos_ss_mismatch"]}, []
            ),
            models={"lib": "top.lib"},
            request_dir=str(tmp_path),
        )

    if same:
        assert resolve().cards == (("s_mm", 2000.0),)
    else:
        with pytest.raises(SimError, match="different nominals"):
            resolve()


def _write(root, files):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


@requires_ngspice(min_major=46)
def test_source_is_searched_when_the_control_block_runs(tmp_path):
    """A directory an include *after* ``.endc`` adds is searched by ``source``."""
    layout = _Layout(
        "source before the include that reaches it",
        {
            "body.cir": table.PLAIN
            + ".control\nsource s.sp\n.endc\n.include later/empty.inc\n",
            "later/empty.inc": table.EMPTY,
            "later/s.sp": "@@1000@@",
        },
        shape="source",
    )
    assert layout.measured(tmp_path, tmp_path / "corner") == 1000
    text, _ = sim_mismatch_closure.flatten(str(tmp_path / "body.cir"))
    assert f"source {tmp_path / 'later' / 's.sp'}" in text


def test_nested_libraries_wait_for_the_enclosing_includes(tmp_path):
    _write(
        tmp_path,
        {
            "top.lib": table.library(
                ".lib other/early.lib inner\n.include before.sp\n"
                ".include late/empty.sp\n.include p.inc\n"
            ),
            "other/early.lib": table.library("* none\n", "inner"),
            "before.sp": ".lib other/early.lib inner\n",
            "late/empty.sp": table.EMPTY,
            "late/p.inc": ".subckt right a\n.ends\n",
            "other/p.inc": ".subckt wrong a\n.ends\n",
        },
    )
    # `p.inc` is only in `late/` and `other/`; `late/` is read first.
    declared = decl.scan_library_declared_params(str(tmp_path / "top.lib"), "tt", {})
    assert set(declared) == {"right"}


def test_declaration_walk_keeps_its_depth_bound(tmp_path):
    for index in range(21):
        _write(tmp_path, {f"{index}.inc": f".include {index + 1}.inc\n"})
    _write(tmp_path, {"21.inc": ".subckt deep a\n.ends\n"})
    assert decl.scan_library_declared_params(str(tmp_path / "0.inc"), None, {}) == {}


def test_wrapper_consumer_reads_the_netlist_side_copy(tmp_path):
    wrapper = ".subckt dev d g s b\nm1 d g s b n{} w=1u l=1u\n.ends\n"
    _write(
        tmp_path,
        {
            "body.cir": "* body\n.include nb/empty\n",
            "nb/empty": table.EMPTY,
            "nb/c.inc": wrapper.format(1000),
            "m/top.lib": table.library(".include c.inc\n"),
            "m/c.inc": wrapper.format(3000),
        },
    )
    found = sim_mismatch_sensitivity_model.read_wrappers(
        str(tmp_path / "body.cir"),
        None,
        [[(str(tmp_path / "m/top.lib"), "tt")]],
        {"dev"},
    )
    assert "n1000" in found["dev"][1]


def test_an_unreadable_include_leaves_the_closure_incomplete(tmp_path):
    _write(tmp_path, {"body.cir": ".include a.inc\n", "a.inc": "r1 a 0 1\n"})
    (tmp_path / "a.inc").chmod(0)
    try:
        assert not closure_files(str(tmp_path / "body.cir")).complete
    finally:
        (tmp_path / "a.inc").chmod(0o644)


def test_the_file_bound_stops_the_reads(tmp_path, monkeypatch):
    _write(
        tmp_path,
        {"body.cir": ".include a\n.include b\n", "a": "r1 a 0 1\n", "b": "* b\n"},
    )
    opened = []
    for module in ("sim_include_reader", "sim_netlist_includes"):
        monkeypatch.setattr(
            f"klayout_tools.{module}._read", lambda path: opened.append(path) or ""
        )
    closure = closure_files(
        str(tmp_path / "body.cir"), text="x\n.include a\n", max_files=1
    )
    assert not closure.complete
    assert len(closure.files) == 1 and opened == []


def test_an_include_inside_a_subckt_declares_nothing_global(tmp_path):
    _write(
        tmp_path,
        {
            "body.cir": ".include cells.inc\n",
            "cells.inc": ".subckt dev a\n.include local.inc\n.ends\n",
            "local.inc": ".param localonly=1\nrlocal a 0 1\n",
        },
    )
    declared = sim_alter_scan._included_declarations(str(tmp_path / "body.cir"))
    assert declared is not None
    elements, params = declared
    assert "localonly" not in params and "rlocal" not in elements


def test_lint_keeps_the_body_definition_over_an_earlier_include(tmp_path):
    _write(
        tmp_path,
        {"inc.sp": ".subckt dev a\nr1 a frominclude 1\n.ends\n"},
    )
    parsed = op_sanity.parse_netlist(
        ".include inc.sp\n.subckt dev a\nr1 a frombody 1\n.ends\nx1 top dev\n",
        {},
        str(tmp_path),
    )
    assert "x1.frombody" in parsed.nodes
    assert "x1.frominclude" not in parsed.nodes
