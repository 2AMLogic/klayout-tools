"""Section selection when staging a netlist's local SPICE libraries."""

from pathlib import Path

import pytest

from helpers.sim_include_search_fixtures import (
    _materialize,
    _op_current,
    _stage,
    _write,
)
from helpers.tool_probes import requires_ngspice
from klayout_tools import sim_staging as st

_LOAD = "Vd d 0 1\nR1 d 0 {RVAL}\n"
_QUOTES = ["", '"', "'"]


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("selected", ["tt", "ss"])
@pytest.mark.parametrize("header_quote", _QUOTES, ids=["plain", "double", "single"])
@pytest.mark.parametrize("card_quote", _QUOTES, ids=["plain", "double", "single"])
def test_quoted_library_sections_ship_their_nested_libraries(
    tmp_path, selected, card_quote, header_quote
):
    _write(
        tmp_path,
        "m.lib",
        f".lib {header_quote}tt{header_quote}\n.lib n.lib tt\n.endl tt\n"
        f".lib {header_quote}ss{header_quote}\n.param RVAL=2k\n.endl ss\n",
    )
    _write(tmp_path, "n.lib", ".lib tt\n.param RVAL=1k\n.endl tt\n")
    body = _write(
        tmp_path, "body.cir", f".lib m.lib {card_quote}{selected}{card_quote}\n" + _LOAD
    )
    expected = -1e-3 if selected == "tt" else -0.5e-3
    assert _op_current(body.name, tmp_path, 1) == pytest.approx(expected)
    job = _stage(body)
    assert [Path(f.source_path).name for f in job.includes] == (
        ["m.lib", "n.lib"] if selected == "tt" else ["m.lib"]
    )
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    _materialize(job.files, job_dir)
    assert _op_current("netlist.cir", job_dir, 1) == pytest.approx(expected)


@pytest.mark.parametrize("first_in_include", [False, True], ids=["same-file", "inline"])
@pytest.mark.parametrize(
    "first_has_library", [False, True], ids=["parameter", "library"]
)
def test_only_first_matching_definition_supplies_nested_libraries(
    tmp_path, first_in_include, first_has_library
):
    _write(tmp_path, "active.lib", ".lib ss\n.param RVAL=1k\n.endl\n")
    card = ".lib active.lib ss" if first_has_library else ".param RVAL=1k"
    first = f".lib tt\n{card}\n.endl\n"
    expected_files = ["m.lib"]
    if first_in_include:
        _write(tmp_path, "first.inc", first)
        first = ".include first.inc\n"
        expected_files.append("first.inc")
    if first_has_library:
        expected_files.append("active.lib")
    _write(tmp_path, "m.lib", first + '.lib "TT"\n.lib absent.lib ss\n.endl\n')
    body = _write(tmp_path, "body.cir", ".lib m.lib tt\n" + _LOAD)

    job = _stage(body)
    assert [Path(f.source_path).name for f in job.includes] == expected_files


def _assert_ships_and_runs(tmp_path, body, expected_files):
    """The deck measures -1 mA here and from only the staged files, and the
    local closure report names the same files."""
    assert _op_current(body.name, tmp_path, 1) == pytest.approx(-1e-3)
    job = _stage(body)
    assert [Path(f.source_path).name for f in job.includes] == expected_files
    closure = st.netlist_closure({}, str(body), repo_root=str(tmp_path))
    assert [Path(e["path"]).name for e in closure] == [body.name, *expected_files]
    job_dir = tmp_path / "job"
    job_dir.mkdir()
    _materialize(job.files, job_dir)
    assert _op_current("netlist.cir", job_dir, 1) == pytest.approx(-1e-3)


@requires_ngspice(min_major=46)
@pytest.mark.parametrize(
    "first_line",
    [
        '.lib "tt" ; typical',
        ".lib tt ; typical",
        ".lib 'tt' $ typical",
        ".lib tt;typical",
        ".lib\n+ tt",
    ],
)
def test_header_ngspice_misses_does_not_reserve_its_section(tmp_path, first_line):
    # ngspice looks up a library's first line as written, so it skips this one.
    _write(
        tmp_path,
        "m.lib",
        f"{first_line}\n.param RVAL=2k\n.endl\n.lib tt\n.lib n.lib tt\n.endl\n",
    )
    _write(tmp_path, "n.lib", ".lib tt\n.param RVAL=1k\n.endl\n")
    body = _write(tmp_path, "body.cir", ".lib m.lib tt\n" + _LOAD)

    _assert_ships_and_runs(tmp_path, body, ["m.lib", "n.lib"])


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("included", [False, True], ids=["later-line", "include"])
@pytest.mark.parametrize(
    "header", [".lib tt ; typical", ".lib\n+ tt"], ids=["commented", "split"]
)
def test_header_ngspice_finds_reserves_its_section(tmp_path, header, included):
    first = f"{header}\n.lib n.lib tt\n.endl\n"
    expected_files = ["m.lib", "n.lib"]
    if included:  # an included file's first line is read like any other
        _write(tmp_path, "h.inc", first)
        first = ".include h.inc\n"
        expected_files.insert(1, "h.inc")
    else:
        first = "* models\n" + first
    _write(tmp_path, "m.lib", first + ".lib tt\n.lib absent.lib ss\n.endl\n")
    _write(tmp_path, "n.lib", ".lib tt\n.param RVAL=1k\n.endl\n")
    body = _write(tmp_path, "body.cir", ".lib m.lib tt\n" + _LOAD)

    _assert_ships_and_runs(tmp_path, body, expected_files)
