"""What the opaque-instance check reads, and what it takes for opaque (#10887).

Live-Yosys regressions on both engines: an input that changes between the
reads of gold and of gate (by the declared-file copy, the check, or the cut
planner), a top module that is itself a declared stub, and RTL that carries the
check's own marker attribute. The reported instance cases are in
``tests/test_equiv_opaque_instances.py``.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

import pytest

from klayout_tools import equiv, equiv_opaque, equiv_yosys
from klayout_tools.equiv_aux import REVISION_ATTEMPTS
from klayout_tools.equiv_errors import EquivError
from klayout_tools.equiv_snapshot import PinnedReads
from test_equiv_opaque_cut import _SEQ
from test_equiv_opaque_cut import _request as _cut_request
from test_equiv_opaque_instances import ENGINES, _run, needs_yosys
from test_synthesize_equiv_gate import _write, _write_request

pytestmark = needs_yosys

# Gold instantiates the macro when the header's flag is 1, gate when it is 0.
_SIDE = (
    '`include "place.vh"\n'
    "module t(input d, output y);\n"
    "  generate if (`PLACE == {here}) begin : g monitor u(.A(d)); end endgenerate\n"
    "  assign y = d;\n"
    "endmodule\n"
)
_MONITOR = "(* blackbox *) module monitor(input A); endmodule\n"


def _between_side_reads(monkeypatch, edit: str, *, before=None) -> None:
    """Edit after gold and before gate; with a setup callback, repeat in
    each check pass."""
    launch = equiv_yosys.run_in_group
    pending = [edit]

    def run(cmd, **kwargs):
        if (
            (pending or before is not None)
            and cmd[1] == "-s"
            and cmd[2].endswith("opaque.ys")
        ):
            if before is not None:
                before()
            script = Path(cmd[2])
            text = script.read_text(encoding="utf-8")
            command = edit if before is not None else pending.pop()
            edited = f"exec -- {command}\ndesign -reset\n"
            script.write_text(text.replace("design -reset\n", edited, 1))
        return launch(cmd, **kwargs)

    monkeypatch.setattr(equiv_yosys, "run_in_group", run)


def _churn(directory: Path) -> None:
    """Create and remove an entry that no request or source names."""
    Path(tempfile.mkdtemp(prefix="unrelated-", dir=directory)).rmdir()


@pytest.mark.parametrize("engine", ENGINES)
def test_an_include_edited_between_the_side_reads_is_an_error(
    tmp_path, engine, monkeypatch
):
    """Gold read with 0 and gate with 1 hold no macro, a pair that exists at
    neither content of the header."""
    header, edited = tmp_path / "place.vh", tmp_path / "edited.vh"
    _write(header, "`define PLACE 0\n")
    _write(edited, "`define PLACE 1\n")
    _between_side_reads(monkeypatch, f"mv {edited} {header}")

    with pytest.raises(EquivError, match="changed during the opaque-instance check"):
        _run(
            tmp_path,
            _SIDE.format(here=1),
            _SIDE.format(here=0),
            engine,
            stubs=_MONITOR,
        )

    assert not edited.exists()


@pytest.mark.parametrize("engine", ENGINES)
def test_a_shared_include_replaced_in_both_passes_is_an_error(
    tmp_path, engine, monkeypatch
):
    """Even identical gold/gate dumps can come from an impossible pair."""
    header, edited = tmp_path / "place.vh", tmp_path / "edited.vh"

    def restore():
        _write(header, "`define PLACE 0\n")
        _write(edited, "`define PLACE 1\n")

    restore()
    _between_side_reads(monkeypatch, f"mv {edited} {header}", before=restore)
    with pytest.raises(EquivError, match="changed during the opaque-instance check"):
        _run(
            tmp_path,
            _SIDE.format(here=1),
            _SIDE.format(here=0),
            engine,
            stubs=_MONITOR,
        )
    assert not edited.exists()


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("file_link", [False, True], ids=["directory", "file-link"])
def test_a_shared_include_directory_swapped_and_restored_is_an_error(
    tmp_path, engine, monkeypatch, file_link
):
    """The opened file can finish with its original inode and timestamps."""
    active, alternate, parked = (tmp_path / name for name in ("inc", "alt", "hold"))
    active.mkdir()
    alternate.mkdir()
    header = active / "place.vh"
    _write(header, "`define PLACE 0\n")
    _write(alternate / "place.vh", "`define PLACE 1\n")
    original = header.stat()
    if file_link:
        (tmp_path / "place.vh").symlink_to(header)
    launch = equiv_yosys.run_in_group
    reads = []

    def run(cmd, **kwargs):
        if cmd[1] == "-s" and cmd[2].endswith("opaque.ys"):
            reads.append(cmd)
            script = Path(cmd[2])
            gold, _, gate = script.read_text().partition("design -reset\n")
            swap = f"exec -- mv {active} {parked}\nexec -- mv {alternate} {active}\n"
            restore = f"exec -- mv {active} {alternate}\nexec -- mv {parked} {active}\n"
            gate = gate.replace("design -reset\n", restore + "design -reset\n", 1)
            script.write_text(gold + swap + "design -reset\n" + gate)
        return launch(cmd, **kwargs)

    monkeypatch.setattr(equiv_yosys, "run_in_group", run)
    side = _SIDE if file_link else _SIDE.replace('"place.vh"', '"inc/place.vh"')
    with pytest.raises(EquivError, match="changed during the opaque-instance check"):
        _run(tmp_path, side.format(here=1), side.format(here=0), engine, stubs=_MONITOR)

    assert len(reads) >= 2
    assert header.stat().st_ino == original.st_ino
    assert header.stat().st_ctime_ns == original.st_ctime_ns
    assert header.read_text() == "`define PLACE 0\n"


@pytest.mark.skipif(sys.platform != "linux", reason="strict off Linux, see equiv_aux")
@pytest.mark.parametrize("engine", ENGINES)
def test_the_instance_check_ignores_siblings_of_the_request_directory(
    tmp_path, engine, monkeypatch
):
    request_dir = tmp_path / "request"
    request_dir.mkdir()
    _write(request_dir / "place.vh", "`define PLACE 0\n")
    launch = equiv_yosys.run_in_group
    passes = []

    def run(cmd, **kwargs):
        result = launch(cmd, **kwargs)
        if cmd[1] == "-s" and cmd[2].endswith("opaque.ys"):
            passes.append(cmd)
            _churn(tmp_path)
        return result

    monkeypatch.setattr(equiv_yosys, "run_in_group", run)
    side = _SIDE.format(here=1)  # no instance while the header says 0

    report = _run(request_dir, side, side, engine, stubs=_MONITOR)

    assert report["status"] == "equivalent"
    assert len(passes) == 2  # discovery, then one validated read


@pytest.mark.skipif(sys.platform != "linux", reason="strict off Linux, see equiv_aux")
@pytest.mark.parametrize("engine", ENGINES)
def test_the_instance_check_completes_beside_busy_neighbouring_ancestors(
    tmp_path, engine, monkeypatch
):
    """Entries in two adjacent levels during every read stamp a directory and
    its parent, as moving it away and back would (#12009)."""
    inner = tmp_path / "outer" / "inner"
    request_dir = inner / "request"
    request_dir.mkdir(parents=True)
    _write(request_dir / "place.vh", "`define PLACE 0\n")
    launch = equiv_yosys.run_in_group
    passes = []

    def run(cmd, **kwargs):
        result = launch(cmd, **kwargs)
        if cmd[1] == "-s" and cmd[2].endswith("opaque.ys"):
            passes.append(cmd)
            _churn(tmp_path / "outer")
            _churn(inner)
        return result

    monkeypatch.setattr(equiv_yosys, "run_in_group", run)
    side = _SIDE.format(here=1)  # no instance while the header says 0

    report = _run(request_dir, side, side, engine, stubs=_MONITOR)

    assert report["status"] == "equivalent"
    assert len(passes) == 2  # discovery, then one validated read


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("moved", ["outer/inc", "outer"], ids=["include", "ancestor"])
def test_an_include_directory_moved_and_restored_beside_busy_ancestors_is_an_error(
    tmp_path, engine, monkeypatch, moved
):
    """Entries created in the moved directory and above it, after it is back,
    leave the stamps that busy neighbours alone would."""
    active = tmp_path / "outer" / "inc"
    active.mkdir(parents=True)
    _write(active / "place.vh", "`define PLACE 0\n")
    directory, parked = tmp_path / moved, tmp_path / "parked"
    launch = equiv_yosys.run_in_group
    reads = []

    def run(cmd, **kwargs):
        result = launch(cmd, **kwargs)
        if cmd[1] == "-s" and cmd[2].endswith("opaque.ys"):
            reads.append(cmd)
            directory.rename(parked)
            parked.rename(directory)
            for busy in (tmp_path, tmp_path / "outer", active):
                _churn(busy)
        return result

    monkeypatch.setattr(equiv_yosys, "run_in_group", run)
    side = _SIDE.replace('"place.vh"', '"outer/inc/place.vh"').format(here=1)

    with pytest.raises(EquivError, match="changed during the opaque-instance check"):
        _run(tmp_path, side, side, engine, stubs=_MONITOR)

    assert len(reads) == REVISION_ATTEMPTS


def _swap(active: Path, alternate: Path, parked: Path) -> None:
    active.rename(parked)
    alternate.rename(active)


def _unswap(active: Path, alternate: Path, parked: Path) -> None:
    active.rename(alternate)
    parked.rename(active)


# Both tops live in one file, which gold.v and gate.v link to.
_PAIR = (
    "module gold_t(input d, output y); {gold}assign y = d; endmodule\n"
    "module gate_t(input d, output y); {gate}assign y = d; endmodule\n"
)


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize("persists", [False, True], ids=["once", "every-copy"])
def test_aliases_of_one_source_are_copied_at_one_revision(
    tmp_path, engine, persists, monkeypatch
):
    """Only gate has the macro in one revision and only gold in the other, so
    a gold copy of the first beside a gate copy of the second has none."""
    dirs = tuple(tmp_path / name for name in ("active", "alt", "hold"))
    active, alternate, _ = dirs
    instance = "monitor u(.A(d)); "
    for directory, gold, gate in ((active, "", instance), (alternate, instance, "")):
        directory.mkdir()
        _write(directory / "pair.v", _PAIR.format(gold=gold, gate=gate))
    _write(tmp_path / "bb.v", _MONITOR)
    request = {"engine": engine}
    for label in ("gold", "gate"):
        (tmp_path / f"{label}.v").symlink_to(active / "pair.v")
        request[label] = {
            "sources": [f"{label}.v"],
            "top": f"{label}_t",
            "blackbox_verilog": ["bb.v"],
        }
    path = _write_request(tmp_path / "eq.json", request)
    copy, swaps = PinnedReads.copy, []

    def swapping_copy(self, source, destination):
        if source != str(tmp_path / "gate.v") or (swaps and not persists):
            return copy(self, source, destination)
        swaps.append(source)
        _swap(*dirs)
        try:
            return copy(self, source, destination)
        finally:
            _unswap(*dirs)

    monkeypatch.setattr(PinnedReads, "copy", swapping_copy)

    if persists:
        with pytest.raises(EquivError, match="read at one revision"):
            equiv.run_equiv(path)
    else:
        report = equiv.run_equiv(path)
        assert report["status"] == "inconclusive"
        [diagnostic] = report["diagnostics"]
        assert "cell 'gate.u' instantiates 'monitor'" in diagnostic["message"]
    assert swaps


@pytest.mark.parametrize("swapped_passes", [2, 99], ids=["both-passes", "every-pass"])
def test_cut_planning_reads_a_shared_include_at_one_revision(
    tmp_path, swapped_passes, monkeypatch
):
    """Gold reads the header before the directory swap and gate after it, so
    neither has the second macro; the header itself is never touched."""
    dirs = tuple(tmp_path / name for name in ("inc", "alt", "hold"))
    active, alternate, parked = dirs
    for directory, flag in ((active, 0), (alternate, 1)):
        directory.mkdir()
        _write(directory / "place.vh", f"`define PLACE {flag}\n")
    gold, gate = (
        '`include "inc/place.vh"\n'
        + _SEQ.replace(
            "  always",
            f"  generate if (`PLACE == {here}) begin : g monitor m(.A(r)); "
            "end endgenerate\n  always",
        )
        for here in (1, 0)
    )
    request = _cut_request(
        tmp_path,
        rtl=gold,
        gate_rtl=gate,
        extra_blackboxes="(* blackbox *) module monitor(input [3:0] A); endmodule\n",
        opaque_cut="u_sram",
    )
    launch = equiv_yosys.run_in_group
    passes = []

    def run(cmd, **kwargs):
        if cmd[1] == "-s" and cmd[2].endswith(f"{equiv_opaque._PLAN_NAME}.ys"):
            passes.append(cmd)
            if len(passes) <= swapped_passes:
                script = Path(cmd[2])
                first, reset, second = script.read_text().partition("design -reset\n")
                swap = (
                    f"exec -- mv {active} {parked}\nexec -- mv {alternate} {active}\n"
                )
                undo = (
                    f"exec -- mv {active} {alternate}\nexec -- mv {parked} {active}\n"
                )
                second = second.replace(reset, undo + reset, 1)
                script.write_text(first + swap + reset + second)
        return launch(cmd, **kwargs)

    monkeypatch.setattr(equiv_yosys, "run_in_group", run)

    if swapped_passes > 2:
        with pytest.raises(EquivError, match="changed during planning"):
            equiv.run_equiv(request)
    else:
        report = equiv.run_equiv(request)
        assert report["status"] == "inconclusive"
        [diagnostic] = report["diagnostics"]
        assert "cell 'gate.g.m' instantiates 'monitor'" in diagnostic["message"]
    assert len(passes) > 2


@pytest.mark.skipif(sys.platform != "linux", reason="strict off Linux, see equiv_aux")
def test_cut_planning_ignores_siblings_of_the_request_directory(tmp_path, monkeypatch):
    """Another process's entries above the inputs are not input changes (#11866)."""
    request_dir = tmp_path / "request"
    request_dir.mkdir()
    _write(request_dir / "revision.vh", "`define REV 1\n")
    _write(request_dir / "params.vh", '`include "revision.vh"\n')
    request = _cut_request(
        request_dir,
        rtl='`include "params.vh"\n' + _SEQ.replace(".A(r)", ".A(`REV ? ~r : r)"),
        gate_rtl=_SEQ,
        opaque_cut="u_sram",
    )
    # A macro parameter from the same headers adds the probe's validated read.
    for label, mode in (("gold", "`REV"), ("gate", "1")):
        stub = request_dir / f"{label}_bb.v"
        declared = stub.read_text().replace(
            "module sram_256x32 (", f"module sram_256x32 #(parameter MODE = {mode}) ("
        )
        assert "parameter MODE" in declared
        _write(stub, '`include "params.vh"\n' + declared)
    run_plan = equiv_opaque._run_plan
    reads = []

    def run(lines, name, *args):
        elapsed = run_plan(lines, name, *args)
        if name in (equiv_opaque._PLAN_NAME, equiv_opaque._PROBE_NAME):
            reads.append(name)
            _churn(tmp_path)
        return elapsed

    monkeypatch.setattr(equiv_opaque, "_run_plan", run)

    report = equiv.run_equiv(request)

    assert report["status"] == "counterexample"
    # Discovery, then one validated read each of the design and the parameters.
    plan, probe = equiv_opaque._PLAN_NAME, equiv_opaque._PROBE_NAME
    assert reads == [plan, plan, probe]
    inputs = report["provenance"]["input"]["opaque_cut_inputs"]
    assert sorted(entry["path"] for entry in inputs) == ["params.vh", "revision.vh"]


@pytest.mark.parametrize("engine", ENGINES)
def test_a_declared_stub_as_the_top_is_not_proven(tmp_path, engine):
    _write(
        tmp_path / "mac.v",
        "(* blackbox=0 *) module mac(input d, output y);\nendmodule\n",
    )
    _write(tmp_path / "gold.v", "module other; endmodule\n")
    _write(
        tmp_path / "gate.v",
        "module t(input d, output y); assign y = 1'b0; endmodule\n",
    )
    request = {
        "gold": {"sources": ["gold.v"], "top": "mac", "blackbox_verilog": ["mac.v"]},
        "gate": {"sources": ["gate.v"], "top": "t"},
        "engine": engine,
    }

    report = equiv.run_equiv(_write_request(tmp_path / "eq.json", request))

    assert report["status"] == "inconclusive"
    [diagnostic] = report["diagnostics"]
    assert diagnostic["code"] == "opaque_cell_unprovable"
    assert "the top module of gold is 'mac', a declared" in diagnostic["message"]
    assert "gate instantiates no declared blackbox" in diagnostic["message"]
    assert "opaque_cut" not in diagnostic["message"]


@pytest.mark.parametrize("engine", ENGINES)
@pytest.mark.parametrize(
    "marker", ["(* klt_declared_blackbox=0 *)", "(* klt_declared_blackbox *)"]
)
@pytest.mark.parametrize("specialize", [False, True], ids=["plain", "parameterized"])
def test_the_marker_on_real_logic_keeps_the_counterexample(
    tmp_path, engine, marker, specialize
):
    if specialize:
        rtl = (
            f"{marker} module sub #(parameter W=1)(input [W-1:0] d, "
            "output [W-1:0] y); assign y = d; endmodule\n"
            "module t(input [1:0] d, output [1:0] o); "
            "sub #(.W(2)) u(.d(d), .y(o)); endmodule\n"
        )
    else:
        rtl = (
            f"{marker} module sub(input d, output y); assign y = d; endmodule\n"
            "module t(input d, output o); sub u(.d(d), .y(o)); endmodule\n"
        )

    report = _run(tmp_path, rtl, rtl.replace("y = d", "y = ~d"), engine)

    assert report["status"] == "counterexample"
    assert not [
        d for d in report["diagnostics"] if d["code"] == "opaque_cell_unprovable"
    ]
