"""Each ``klt equiv`` source digest names the bytes Yosys read (issue #11252),
and the coverage beside it names only what the pair shares.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

import pytest

from klayout_tools import (
    equiv,
    equiv_aux,
    equiv_coverage,
    equiv_dir_moves,
    equiv_sequential,
)
from klayout_tools._digest import sha256_file
from klayout_tools._verilog_params import yosys_filename
from klayout_tools.equiv import check_equiv_report, run_equiv
from klayout_tools.equiv_aux import (
    REVISION_ATTEMPTS,
    input_revision,
    read_at_one_revision,
)
from klayout_tools.equiv_dir_moves import DirectoryMoves
from klayout_tools.equiv_errors import EquivError
from klayout_tools.equiv_snapshot import InputSnapshot, PinnedReads

needs_yosys = pytest.mark.skipif(
    shutil.which("yosys") is None, reason="yosys is not installed on this machine"
)
ENGINES = ["yosys", "yosys-sequential"]
BUFFER = "module top(input a, output y); assign y = a; endmodule\n"
INVERTER = BUFFER.replace("= a", "= ~a")


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _request(tmp_path: Path, engine: str, gold: str, gate: str) -> str:
    request = {
        "engine": engine,
        "gold": {"top": "top", "sources": [gold]},
        "gate": {"top": "top", "sources": [gate]},
    }
    return str(_write(tmp_path / "r.json", json.dumps(request)))


def _gate_digest(report: dict) -> str:
    return report["provenance"]["input"]["source_hashes"]["gate"][0]["sha256"]


@pytest.mark.parametrize(
    ("path", "argument"),
    [
        ("/a/b.v", "/a/b.v"),
        ("/a/lane[0].v", r"/a/lane\[0].v"),
        ("/a/x*?.v", r"/a/x\*\?.v"),
        ("/a/back\\slash.v", r"/a/back\\slash.v"),
        ("/a b/c[1].v", r'"/a b/c\[1].v"'),
        ("/a;b#c.v", '"/a;b#c.v"'),
    ],
)
def test_yosys_filename_is_literal(path, argument):
    assert yosys_filename(path) == argument


@needs_yosys
@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize(
    ("named", "decoy"),
    [
        ("lane[0].v", "lane0.v"),
        ("lane[[:digit:]].v", "lane1.v"),
        ("lane?.v", "lane1.v"),
        ("my lanes/a*.v", "my lanes/ab.v"),
        (r"lane\0.v", "lane0.v"),
    ],
)
def test_pattern_characters_in_a_source_name_are_read_literally(
    tmp_path, engine, named, decoy
):
    _write(tmp_path / "gold.v", BUFFER)
    _write(tmp_path / named, INVERTER)
    if not (tmp_path / decoy).exists():
        _write(tmp_path / decoy, BUFFER)
    request = _request(tmp_path, engine, "gold.v", named)

    report = run_equiv(request)

    assert report["status"] == "counterexample"
    assert _gate_digest(report) == sha256_file(str(tmp_path / named))


@needs_yosys
@pytest.mark.parametrize(
    ("engine", "driver"),
    [("yosys", equiv), ("yosys-sequential", equiv_sequential)],
)
def test_directory_swapped_and_restored_cannot_change_what_is_proved(
    tmp_path, monkeypatch, engine, driver
):
    _write(tmp_path / "gold.v", BUFFER)
    design = _write(tmp_path / "build" / "design.v", INVERTER)
    _write(tmp_path / "other" / "design.v", BUFFER)
    request = _request(tmp_path, engine, "gold.v", "build/design.v")
    launch = driver._run_yosys_subprocess

    def swapped(*args):
        (tmp_path / "build").rename(tmp_path / "parked")
        (tmp_path / "other").rename(tmp_path / "build")
        try:
            return launch(*args)
        finally:
            (tmp_path / "build").rename(tmp_path / "other")
            (tmp_path / "parked").rename(tmp_path / "build")

    monkeypatch.setattr(driver, "_run_yosys_subprocess", swapped)
    report = run_equiv(request)

    assert report["status"] == "counterexample"
    assert _gate_digest(report) == sha256_file(str(design))


@needs_yosys
@pytest.mark.parametrize("engine", ENGINES)
def test_relative_reads_resolve_and_the_private_copy_is_removed(tmp_path, engine):
    _write(tmp_path / "rtl" / "near.vh", "`define NEAR a\n")
    _write(tmp_path / "inc" / "up.vh", "`define UP b\n")
    _write(tmp_path / "rtl" / "rom" / "bits.hex", "1\n0\n")
    rtl = """\
`include "near.vh"
`include "../inc/up.vh"
module top(input a, input b, output y);
  reg rom [0:1];
  initial $readmemh("rom/bits.hex", rom);
  assign y = rom[`NEAR] ^ `UP;
endmodule
"""
    _write(tmp_path / "rtl" / "gold.v", rtl)
    _write(tmp_path / "rtl" / "gate.v", rtl)
    request = _request(tmp_path, engine, "rtl/gold.v", "rtl/gate.v")

    report = run_equiv(request)

    assert report["status"] == "equivalent"
    assert list(tmp_path.glob(".klt/equiv/runs/*/klt-equiv-inputs-*")) == []
    script = Path(report["artifacts"]["script_path"]).read_text(encoding="utf-8")
    assert f"read_verilog -nowb {tmp_path / 'rtl' / 'gold.v'}\n" in script
    assert "klt-equiv-inputs-" not in json.dumps(report)
    committed = _write(tmp_path / "report.json", json.dumps(report))
    assert check_equiv_report(str(committed), request)["status"] == "match"


def test_an_input_edited_during_a_guarded_read_is_not_retried(tmp_path):
    source = _write(tmp_path / "top.v", BUFFER)
    reads = []

    def read(pinned):
        pinned.copy(str(source), str(tmp_path / "copy.v"))
        reads.append(source.write_text(BUFFER + "\n"))

    with pytest.raises(EquivError, match="read at one revision"):
        read_at_one_revision([source], read)
    assert len(reads) == 1


def _revision_around(tmp_path, change) -> tuple:
    """Revisions of one input before and after ``change(tmp_path)``."""
    source = _write(tmp_path / "project" / "inc" / "near.vh", "")
    moves = DirectoryMoves()
    before = input_revision({source}, "test", None, moves)
    time.sleep(0.02)  # past one tick of a coarse file system clock
    change(tmp_path)
    return before, input_revision({source}, "test", None, moves)


def _busy(*directories) -> None:
    for directory in directories:
        (directory / "unrelated").mkdir()


@pytest.mark.skipif(sys.platform != "linux", reason="strict off Linux, see equiv_aux")
@pytest.mark.parametrize("level", [".", "project", "project/inc"])
def test_a_sibling_entry_leaves_the_directories_held(tmp_path, level):
    before, after = _revision_around(
        tmp_path, lambda root: (root / level / "unrelated").mkdir()
    )

    assert after.directories != before.directories  # the stamp did move
    assert after.directories_held_since(before)


@pytest.mark.parametrize("moved", ["project", "project/inc"])
def test_a_directory_moved_away_and_back_is_not_held(tmp_path, moved):
    def move(root):
        directory = root / moved
        directory.rename(directory.with_name("parked")).rename(directory)

    before, after = _revision_around(tmp_path, move)

    assert after.files == before.files
    assert not after.directories_held_since(before)


@pytest.mark.skipif(sys.platform != "linux", reason="strict off Linux, see equiv_aux")
def test_entries_in_neighbouring_levels_leave_the_directories_held(tmp_path):
    before, after = _revision_around(
        tmp_path, lambda root: _busy(root, root / "project", root / "project/inc")
    )

    assert after.directories_held_since(before)


@pytest.mark.parametrize("moved", ["project", "project/inc"])
def test_a_busy_directory_moved_away_and_back_is_not_held(tmp_path, moved):
    """The entries created afterwards overwrite what the move stamped."""

    def move(root):
        directory = root / moved
        directory.rename(directory.with_name("parked")).rename(directory)
        _busy(directory, directory.parent)

    before, after = _revision_around(tmp_path, move)

    assert not after.directories_held_since(before)
    # One move is not held against the reads that follow it.
    assert after.directories_held_since(after)


@pytest.mark.skipif(sys.platform != "linux", reason="strict off Linux, see equiv_aux")
def test_neighbouring_stamps_count_where_no_move_can_be_watched(tmp_path, monkeypatch):
    """A network file system reports no move another machine makes."""
    monkeypatch.setattr(equiv_dir_moves, "_LOCAL_FILE_SYSTEMS", frozenset())
    before, after = _revision_around(
        tmp_path, lambda root: _busy(root, root / "project")
    )

    assert not before.watched
    assert not after.directories_held_since(before)


@pytest.mark.skipif(sys.platform != "linux", reason="inotify is Linux's")
def test_a_new_directory_at_a_watched_path_is_watched_too(tmp_path):
    moves = DirectoryMoves()
    path = tmp_path / "inc"
    path.mkdir()
    assert moves.watch([str(path)]) == {str(path)}
    path.rename(tmp_path / "old")
    path.mkdir()
    moves.watch([str(path)])
    seen = moves.count()

    path.rename(tmp_path / "parked").rename(path)

    assert moves.count() > seen


def test_nothing_is_watched_off_linux(tmp_path, monkeypatch):
    monkeypatch.setattr(equiv_dir_moves.sys, "platform", "darwin")
    moves = DirectoryMoves()

    assert moves.watch([str(tmp_path)]) == frozenset()
    assert moves.count() == 0


def test_a_replaced_directory_around_the_same_input_is_not_held(tmp_path):
    def replace(root):
        parked = (root / "project").rename(root / "parked")
        (root / "project").mkdir()
        (parked / "inc").rename(root / "project" / "inc")

    before, after = _revision_around(tmp_path, replace)

    assert not after.directories_held_since(before)


def test_any_directory_stamp_counts_where_a_rename_may_not_leave_one(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(equiv_aux, "_RENAME_STAMPS_DIRECTORY", False)
    before, after = _revision_around(
        tmp_path, lambda root: (root / "unrelated").mkdir()
    )

    assert not after.directories_held_since(before)


@needs_yosys
@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("shared", ["ancestor", "system"])
def test_entries_created_in_a_shared_ancestor_do_not_fail_the_capture(
    tmp_path, engine, monkeypatch, shared
):
    """An entry appearing in an ancestor the inputs share with other writers,
    throughout their copying, is not an input change (#11850): the copy is
    checked by the file it opened, not by its ancestors' change times."""
    _write(tmp_path / "rtl" / "gold.v", BUFFER)
    _write(tmp_path / "rtl" / "gate.v", INVERTER)
    request = _request(tmp_path, engine, "rtl/gold.v", "rtl/gate.v")
    where = tmp_path if shared == "ancestor" else Path(tempfile.gettempdir())
    copy, copies = PinnedReads.copy, []

    def churning_copy(self, original, destination):
        descriptor, name = tempfile.mkstemp(dir=where)
        os.close(descriptor)
        os.unlink(name)
        copies.append(name)
        return copy(self, original, destination)

    monkeypatch.setattr(PinnedReads, "copy", churning_copy)
    report = run_equiv(request)

    assert report["status"] == "counterexample"
    assert _gate_digest(report) == sha256_file(str(tmp_path / "rtl" / "gate.v"))
    assert copies


def _swap(moved: Path, stand_in: Path, parked: Path) -> None:
    moved.rename(parked)
    stand_in.rename(moved)


def _unswap(moved: Path, stand_in: Path, parked: Path) -> None:
    moved.rename(stand_in)
    parked.rename(moved)


@pytest.mark.parametrize("depth", [1, 2], ids=["parent", "grandparent"])
@pytest.mark.parametrize("persists", [False, True], ids=["once", "every-read"])
def test_a_directory_swapped_around_a_pinned_read_is_never_taken(
    tmp_path, monkeypatch, depth, persists
):
    """A directory moved away and back around an open leaves the file's own
    identity intact (#10887), so only the descriptor knows what was read.
    A substituted read is repeated, never taken; one at every attempt refuses."""
    source = tmp_path / "a" / "b" / "pair.v"
    _write(source, BUFFER)
    moved = tmp_path / "a" if depth == 2 else tmp_path / "a" / "b"
    stand_in, parked = moved.parent / "alt", moved.parent / "hold"
    _write(stand_in / "b" / "pair.v" if depth == 2 else stand_in / "pair.v", INVERTER)
    copy, swaps = PinnedReads.copy, []

    def swapping_copy(self, original, destination):
        if swaps and not persists:
            return copy(self, original, destination)
        swaps.append(original)
        _swap(moved, stand_in, parked)
        try:
            return copy(self, original, destination)
        finally:
            _unswap(moved, stand_in, parked)

    monkeypatch.setattr(PinnedReads, "copy", swapping_copy)
    target = tmp_path / "copy.v"

    def copy_source(pinned):
        return pinned.copy(str(source), str(target))

    if persists:
        with pytest.raises(EquivError, match="read at one revision"):
            read_at_one_revision([source], copy_source)
        assert len(swaps) == REVISION_ATTEMPTS
    else:
        read_at_one_revision([source], copy_source)
        assert target.read_text(encoding="utf-8") == BUFFER
        assert len(swaps) == 1  # the substituted read was repeated, not taken
    assert source.read_text(encoding="utf-8") == BUFFER


def test_mirror_links_to_undeclared_neighbours_are_relative(tmp_path):
    source = _write(tmp_path / "rtl" / "top.v", BUFFER)
    neighbour = _write(tmp_path / "rtl" / "near.vh", "")

    snapshot = InputSnapshot([str(source)], str(tmp_path))

    link = Path(snapshot.path(str(neighbour)))
    assert not os.path.isabs(os.readlink(link))
    assert link.resolve() == neighbour.resolve()
    assert not Path(snapshot.path(str(source))).is_symlink()


@needs_yosys
@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("dependency", ["header", "memory"])
def test_sources_can_read_dependencies_above_several_parents(
    tmp_path, engine, dependency
):
    rtl = Path("ip/block/rtl")
    if dependency == "header":
        data = _write(tmp_path / "cfg.vh", "`define VALUE a\n")
        gate = '`include "../../../cfg.vh"\n' + BUFFER.replace("= a", "= `VALUE")
        changed = "`define VALUE ~a\n"
    else:
        data = _write(tmp_path / "data.hex", "0\n1\n")
        gate = BUFFER.replace(
            "assign y = a;",
            'reg rom [0:1]; initial $readmemh("../../../data.hex", rom); '
            "assign y = rom[a];",
        )
        changed = "1\n0\n"
    _write(tmp_path / rtl / "gold.v", BUFFER)
    _write(tmp_path / rtl / "gate.v", gate)
    request = _request(tmp_path, engine, str(rtl / "gold.v"), str(rtl / "gate.v"))

    assert run_equiv(request)["status"] == "equivalent"
    _write(data, changed)
    assert run_equiv(request)["status"] == "counterexample"


def test_unnameable_source_is_refused_before_a_verdict(tmp_path):
    _write(tmp_path / "gold.v", BUFFER)
    _write(tmp_path / 'say"cheese.v', BUFFER)
    request = _request(tmp_path, "yosys", "gold.v", 'say"cheese.v')

    with pytest.raises(equiv.EquivError, match="literal file name"):
        run_equiv(request)


# --------------------------------------------------------------------------- #
# Coverage names what the pair shares
# --------------------------------------------------------------------------- #


@needs_yosys
def test_gold_output_the_gate_only_keeps_as_a_wire_is_not_covered(tmp_path):
    _write(
        tmp_path / "gold.v",
        "module top(input a, output y, output z);\n"
        "  assign z = ~a;\n  assign y = z;\nendmodule\n",
    )
    _write(
        tmp_path / "gate.v",
        "module top(input a, output y);\n"
        "  (* keep *) wire z;\n  assign z = ~a;\n  assign y = z;\nendmodule\n",
    )
    request = _request(tmp_path, "yosys-sequential", "gold.v", "gate.v")

    report = run_equiv(request)

    assert report["status"] == "equivalent"
    assert report["coverage"]["output_bits"] == {
        "count": 1,
        "ports": [{"name": "y", "width": 1}],
    }


def test_shared_output_of_two_widths_gives_no_output_bits(tmp_path):
    netlist = _write(
        tmp_path / "netlist.v",
        "module gold(y);\n  output [3:0] y;\nendmodule\n"
        "module gate(y);\n  output [1:0] y;\nendmodule\n",
    )

    assert equiv_coverage.output_bits(str(netlist)) is None


@needs_yosys
def test_register_with_a_negative_range_is_compared(tmp_path):
    def flop(name: str) -> str:
        return (
            "module top(input clk, input [3:0] d, output [1:0] y, output [1:0] z);\n"
            f"  reg [-1:-4] {name};\n"
            f"  always @(posedge clk) {name} <= d;\n"
            f"  assign y = {name}[-1:-2];\n  assign z = {name}[-3:-4];\n"
            "endmodule\n"
        )

    _write(tmp_path / "gold.v", flop("r"))
    _write(tmp_path / "gate.v", flop("s"))
    request = _request(tmp_path, "yosys-sequential", "gold.v", "gate.v")

    report = run_equiv(request)

    assert report["status"] == "equivalent"
    assert report["coverage"]["registers"] == {
        "gold": 1,
        "gate": 1,
        "compared": 1,
        "names": ["r"],
    }
