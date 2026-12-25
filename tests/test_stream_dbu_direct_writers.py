"""Database units at the three stream writes that bypass the shared writer
(issue #10527).

`write_layout()` refuses a unit its stream format cannot carry (#10381), but
three writers call KLayout directly and kept writing a GDS2 `UNITS` record
that reads back as zero: the output `backannotate_def` publishes, the
`klayout` DRC engine's `--top` subtree copy and the abstract-cell input of
the `klayout-runset` LVS engine. Each now refuses such a unit, in its own
error type, before anything is written; ordinary layouts are written by the
same calls as before.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import klayout.db as kdb
import pytest

import klayout_tools.drc_klayout_engine as engine_module
from helpers.subprocess_fakes import fake_completed
from klayout_tools.cli import main
from klayout_tools.def_backannotation import backannotate_def
from klayout_tools.drc import DrcError, run_drc_klayout_engine
from klayout_tools.lvs import LvsError
from klayout_tools.lvs_runset_abstract import prepare_abstract_inputs
from test_def_backannotation import _fixture
from test_drc_klayout_engine import _EMPTY_RDB, _input_arg, _write_deck_file
from test_lvs_runset_abstract import CELL, _request

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

#: OASIS carries this unit (its resolution is `1e72` database units per
#: micron). GDS2 cannot: the `UNITS` record's metres real, `1e-78`, is below
#: the `1e-77` under which KLayout's writer emits a silent zero.
_EXTREME_DBU = 1e-72
_REFUSAL = "cannot be encoded in the GDS2 UNITS record"
_SEED = b"pre-existing output\x00\xff"

_GDS2_HEADER = b"\x00\x06\x00\x02"
_BGNLIB, _BGNSTR = 0x01, 0x05


def _gds2_without_times(data: bytes) -> bytes:
    """``data`` with the two time fields of every `BGNLIB`/`BGNSTR` record
    zeroed: the option-less `Cell.write` stamps them with the current time."""
    out = bytearray(data)
    pos = 0
    while pos < len(out):
        if out[pos + 2] in (_BGNLIB, _BGNSTR):
            out[pos + 4 : pos + 28] = bytes(24)
        pos += int.from_bytes(data[pos : pos + 2], "big")
    return bytes(out)


def _extreme_oas(layout, path) -> float:
    """Write ``layout`` as OASIS at a unit GDS2 cannot carry, and return that
    unit as a later reader sees it."""
    layout.dbu = _EXTREME_DBU
    layout.write(str(path))
    back = kdb.Layout()
    back.read(str(path))
    return back.dbu


# `klt drc --engine klayout --top <cell>`: the deck's `input-top.gds`.


def _tops(*names: str) -> kdb.Layout:
    """A stream whose top cells ``names`` share one child holding a shape."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    child = layout.create_cell("CHILD")
    child.shapes(layout.layer(1, 0)).insert(kdb.Box(0, 0, 1000, 10000))
    for name in names:
        layout.create_cell(name).insert(
            kdb.CellInstArray(child.cell_index(), kdb.Trans())
        )
    return layout


def _stub_deck_launch(monkeypatch, launches: list) -> None:
    """Stand in for ``klayout``: answer its version probe, record each deck
    launch with the stream it was given, and leave an empty report."""

    def fake_run(cmd, capture_output, text, timeout, *, errors=None):
        if cmd[1:] == ["-v"]:
            return fake_completed(stdout="KLayout 0.30.12\n")
        given = _input_arg(cmd)
        launches.append((given, Path(given).read_bytes()))
        report = next(a for a in cmd if a.startswith("report=")).split("=", 1)[1]
        Path(report).write_text(_EMPTY_RDB, encoding="utf-8")
        return fake_completed()

    monkeypatch.setattr(engine_module.subprocess, "run", fake_run)


def test_drc_subtree_refuses_a_unit_gds2_cannot_carry(tmp_path, monkeypatch):
    """`--top` hands the deck a GDS2 copy of the selected subtree, whatever
    the caller's own stream format is."""
    launches = []
    _stub_deck_launch(monkeypatch, launches)
    source = tmp_path / "die.oas"
    dbu = _extreme_oas(_tops("A", "B"), source)
    deck = _write_deck_file(tmp_path / "deck.drc")

    with pytest.raises(DrcError, match="database unit") as excinfo:
        run_drc_klayout_engine(str(source), deck, top="A")

    assert f"({dbu!r} um) {_REFUSAL}" in str(excinfo.value)
    assert launches == []


def test_drc_callers_own_stream_is_not_checked(tmp_path, monkeypatch):
    """With no subtree to copy the deck reads the caller's file as it is."""
    launches = []
    _stub_deck_launch(monkeypatch, launches)
    source = tmp_path / "die.oas"
    _extreme_oas(_tops("TOP"), source)
    deck = _write_deck_file(tmp_path / "deck.drc")

    run_drc_klayout_engine(str(source), deck)
    run_drc_klayout_engine(str(source), deck, top="TOP")

    assert [given for given, _ in launches] == [str(source), str(source)]


def test_drc_subtree_is_written_by_the_same_call(tmp_path, monkeypatch):
    """An ordinary unit: the deck still reads the option-less `Cell.write` of
    the selected top, current timestamps aside."""
    launches = []
    _stub_deck_launch(monkeypatch, launches)
    source = tmp_path / "die.gds"
    _tops("A", "B").write(str(source))
    deck = _write_deck_file(tmp_path / "deck.drc")

    run_drc_klayout_engine(str(source), deck, top="A")

    ((given, data),) = launches
    expected = tmp_path / "expected.gds"
    reread = kdb.Layout()
    reread.read(str(source))
    reread.cell("A").write(str(expected))
    assert given != str(source)
    assert _gds2_without_times(data) != data
    assert _gds2_without_times(data) == _gds2_without_times(expected.read_bytes())


# `klt lvs` with `layout.abstract_cells`: the runset's `abstract.gds`.


def _abstract_die(tmp_path, *, labelled: bool):
    """The synthetic GF180 die of `test_lvs_runset_abstract` as an OASIS
    stream at the extreme unit, its pad's port labels kept or removed."""
    request = _request(tmp_path)
    layout = kdb.Layout()
    layout.read(request["layout"]["file"])
    if not labelled:
        layout.cell(CELL).shapes(layout.layer(34, 10)).clear()
    request["layout"]["file"] = str(tmp_path / "die.oas")
    return request, _extreme_oas(layout, request["layout"]["file"])


def _prepare(request, work_dir, patterns):
    work_dir.mkdir()
    return prepare_abstract_inputs(
        request["layout"]["file"],
        request["reference"]["netlist"],
        "DIE",
        patterns,
        request["deck_file"],
        str(work_dir),
    )


@pytest.mark.parametrize("labelled", [True, False], ids=["labelled", "unlabelled"])
def test_abstract_input_refuses_a_unit_gds2_cannot_carry(tmp_path, labelled):
    """`abstract.gds` is GDS2. On labelled ports the stubs overflowed in
    `Region.sized` before the write was reached; on unlabelled ones the
    write produced a stream at a zero unit."""
    request, dbu = _abstract_die(tmp_path, labelled=labelled)

    with pytest.raises(LvsError, match="database unit") as excinfo:
        _prepare(request, tmp_path / "work", [CELL])

    assert f"({dbu!r} um) {_REFUSAL}" in str(excinfo.value)
    assert list((tmp_path / "work").iterdir()) == []


def test_cli_lvs_reports_the_unit_as_a_json_error(tmp_path, capsys):
    if not shutil.which("klayout"):
        pytest.skip("KLayout batch binary absent")
    request, dbu = _abstract_die(tmp_path, labelled=True)
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))

    code = main(["lvs", str(path), "--format", "json"])

    streams = capsys.readouterr()
    assert code == 1
    assert streams.out == ""
    error = json.loads(streams.err)["error"]
    assert error["command"] == "lvs"
    assert f"database unit ({dbu!r} um) {_REFUSAL}" in error["message"]


def test_abstract_input_without_a_matching_cell_is_not_checked(tmp_path):
    request, _ = _abstract_die(tmp_path, labelled=True)
    layout, reference = request["layout"]["file"], request["reference"]["netlist"]

    assert _prepare(request, tmp_path / "work", ["unknown*"]) == (
        layout,
        reference,
        {"abstract_cells": ["unknown*"], "abstracted_cells": []},
    )


def test_abstract_input_is_written_by_the_same_call(tmp_path):
    """An ordinary unit: `abstract.gds` is still the option-less `Cell.write`
    of the stubbed top, in the layout's own unit."""
    gds, _, _ = _prepare(_request(tmp_path), tmp_path / "work", [CELL])

    data = Path(gds).read_bytes()
    assert data[:4] == _GDS2_HEADER
    assert _gds2_without_times(data) != data
    layout = kdb.Layout()
    layout.read(gds)
    assert layout.dbu == 0.001
    assert [cell.name for cell in layout.top_cells()] == ["DIE"]


# `backannotate_def`: the routed GDS it publishes.


@pytest.mark.parametrize("name", ["result.gds", "result.oas"])
@pytest.mark.parametrize("seeded", [False, True], ids=["fresh_path", "seeded_path"])
def test_backannotate_def_refuses_a_unit_gds2_cannot_carry(tmp_path, name, seeded):
    """The output takes the source layout's unit, and is GDS2 whatever its
    name says because the save options keep their default format."""
    args = _fixture(tmp_path)
    source = kdb.Layout()
    source.read(str(args["source_gds"]))
    args["source_gds"] = tmp_path / "placed.oas"
    dbu = _extreme_oas(source, args["source_gds"])
    routed = args["routed_def"]
    head, tail = routed.read_text().split("NETS 4 ;\n")
    routed.write_text(head + "NETS 0 ;\nEND NETS\nEND DESIGN\n")
    args["ports"] = {}
    output = tmp_path / name
    args["output_gds"] = output
    if seeded:
        output.write_bytes(_SEED)

    with pytest.raises(ValueError, match="database unit") as excinfo:
        backannotate_def(**args)

    assert f"({dbu!r} um) {_REFUSAL}" in str(excinfo.value)
    if seeded:
        assert output.read_bytes() == _SEED
    else:
        assert not output.exists()


def test_backannotate_def_publishes_what_the_unchanged_write_produces(
    tmp_path, monkeypatch
):
    """An ordinary unit: the output is byte for byte what the direct write
    with the original save options produces, so it carries no timestamps."""
    args = _fixture(tmp_path)
    written = {}
    real_write = kdb.Layout.write

    def spy(layout, path, *rest):
        written["layout"] = layout
        return real_write(layout, path, *rest)

    monkeypatch.setattr(kdb.Layout, "write", spy)
    backannotate_def(**args)

    expected = tmp_path / "expected.gds"
    options = kdb.SaveLayoutOptions()
    options.gds2_write_timestamps = False
    real_write(written["layout"], str(expected), options)

    data = args["output_gds"].read_bytes()
    assert data == expected.read_bytes()
    assert data[:4] == _GDS2_HEADER
    assert _gds2_without_times(data) == data
