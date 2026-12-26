"""Issue #10903: the inputs a stage-1 record's fingerprint must see.

``klt equiv <request> --resume`` adopts ``stage1.commit.json`` when the
request's fingerprint matches the one the record committed with. Before
#10903 that fingerprint could not see three things that change what Yosys
elaborates, so ``--resume`` reported a stale ``equivalent`` with no
diagnostic:

- the **order** of a side's ``sources`` (the per-file digests were sorted);
- a file a source reads with `` `include `` or ``$readmemb``/``$readmemh``
  (only the files the request names were hashed);
- the **Yosys version**.

Two tiers, mirroring ``tests/test_equiv_resume.py``:

- **Pure unit tests** (no subprocess): the fingerprint follows source order
  and Yosys version; the resume refusal names the construct, the file and
  the side; and the loader discards even a fully valid record once the
  request refuses the resume.
- **Real-Yosys integration tests** (``@pytest.mark.skipif`` when ``yosys``
  is not on ``$PATH``): the three rows of the issue's table. Each commits a
  record on an ``equivalent`` pair, applies the change, and expects
  ``--resume`` to discard the record and report what a fresh run reports.
  Plus the control: an unchanged request that uses none of the constructs
  still resumes.
"""

from __future__ import annotations

import gzip
import json
import shutil
from pathlib import Path

import pytest

from klayout_tools import equiv_stage
from klayout_tools.equiv import run_equiv
from test_equiv_resume import (
    HAVE_YOSYS,
    _assert_verdict_identical,
    _commit_record,
    _committed_log_path,
    _record_path,
    _write,
    _write_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

# --------------------------------------------------------------------------- #
# RTL sources: the issue's three rows
# --------------------------------------------------------------------------- #

# Row 1: each side reads its own header for `C`. Equal while both hold 1.
_INCLUDE_GOLD = """\
module top(input clk, input a, output reg y);
`include "c.vh"
always @(posedge clk) y <= a ^ `C;
endmodule
"""
_INCLUDE_GATE = _INCLUDE_GOLD.replace("c.vh", "d.vh")
_DEFINE_ONE = "`define C 1\n"
_DEFINE_ZERO = "`define C 0\n"

# Row 2: each side loads its own memory file. Equal while the files match;
# the edit changes the word `rst` loads, so `y` diverges on the next cycle.
_READMEM_SOURCE = """\
module top(input clk, input rst, input [1:0] a, output reg [3:0] y);
  reg [3:0] mem [0:3];
  initial $readmemb("gold.mem", mem);
  always @(posedge clk)
    if (rst) y <= mem[0];
    else y <= mem[a];
endmodule
"""
_MEMORY = "1000\n0100\n0010\n0001\n"
_MEMORY_EDITED = "0000\n0100\n0010\n0001\n"

# Row 3: `b.v` takes `C` from `a.v` when `a.v` is read first, and defines it
# to 0 itself otherwise. `` `define ``/`` `ifndef `` read no file, so nothing
# refuses this pair: source order alone decides it.
_ORDER_FIRST = "`define C 1\n"
_ORDER_SECOND = """\
`ifndef C
`define C 0
`endif
module top(input clk, input a, output reg y);
always @(posedge clk) y <= a ^ `C;
endmodule
"""
_ORDER_GATE = """\
module top(input clk, input a, output reg y);
always @(posedge clk) y <= ~a;
endmodule
"""

_PLAIN_SOURCE = "module top(input a, output y);\n  assign y = a;\nendmodule\n"


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _request(tmp_path: Path, gold: list[str], gate: list[str]) -> str:
    return _write_request(
        tmp_path / "r.json",
        {
            "gold": {"sources": gold, "top": "top"},
            "gate": {"sources": gate, "top": "top"},
            "engine": "yosys-sequential",
        },
    )


def _fingerprint(*, gold: list[str], gate: list[str], engine_version) -> str:
    side = {"top": "top", "liberty": None}
    return equiv_stage.stage_fingerprint(
        gold={**side, "sources": gold},
        gate={**side, "sources": gate},
        port_map={},
        effective_timeout_s=60.0,
        engine="yosys-sequential",
        engine_version=engine_version,
        induction_depth=4,
        sim_backend="iverilog",
    )


def _sides(tmp_path: Path) -> dict:
    """Two sides of plain sources that exist: ``gold.v`` and ``gate.v``."""
    _write(tmp_path / "gold.v", _PLAIN_SOURCE)
    _write(tmp_path / "gate.v", _PLAIN_SOURCE)
    return {
        "gold": {"top": "top", "sources": [str(tmp_path / "gold.v")]},
        "gate": {"top": "top", "sources": [str(tmp_path / "gate.v")]},
    }


def _stage_include_pair(tmp_path: Path) -> str:
    _write(tmp_path / "gold.v", _INCLUDE_GOLD)
    _write(tmp_path / "c.vh", _DEFINE_ONE)
    _write(tmp_path / "gate.v", _INCLUDE_GATE)
    _write(tmp_path / "d.vh", _DEFINE_ONE)
    return _request(tmp_path, ["gold.v"], ["gate.v"])


def _stage_gzipped_include_pair(tmp_path: Path) -> str:
    _stage_include_pair(tmp_path)
    for side in ("gold", "gate"):
        source = tmp_path / f"{side}.v"
        (tmp_path / f"{side}.v.gz").write_bytes(gzip.compress(source.read_bytes()))
        source.unlink()
    return _request(tmp_path, ["gold.v.gz"], ["gate.v.gz"])


def _stage_readmem_pair(tmp_path: Path, source: str = _READMEM_SOURCE) -> str:
    _write(tmp_path / "gold.v", source)
    _write(tmp_path / "gate.v", source.replace("gold.mem", "gate.mem"))
    _write(tmp_path / "gold.mem", _MEMORY)
    _write(tmp_path / "gate.mem", _MEMORY)
    return _request(tmp_path, ["gold.v"], ["gate.v"])


def _stage_macro_readmem_pair(tmp_path: Path) -> str:
    source = "`define READ(fmt) $read``fmt\n" + _READMEM_SOURCE.replace(
        "$readmemb", "`READ(memb)"
    )
    return _stage_readmem_pair(tmp_path, source)


def _stage_joined_readmem_pair(tmp_path: Path) -> str:
    source = "`define TAIL memb\n" + _READMEM_SOURCE.replace("$readmemb", "$read`TAIL")
    return _stage_readmem_pair(tmp_path, source)


def _stage_ordered_pair(tmp_path: Path) -> str:
    _write(tmp_path / "a.v", _ORDER_FIRST)
    _write(tmp_path / "b.v", _ORDER_SECOND)
    _write(tmp_path / "gate.v", _ORDER_GATE)
    return _request(tmp_path, ["a.v", "b.v"], ["gate.v"])


def _edit_included_header(tmp_path: Path) -> None:
    _write(tmp_path / "c.vh", _DEFINE_ZERO)


def _edit_memory_file(tmp_path: Path) -> None:
    _write(tmp_path / "gold.mem", _MEMORY_EDITED)


def _reorder_sources(tmp_path: Path) -> None:
    _request(tmp_path, ["b.v", "a.v"], ["gate.v"])


def _fresh_run(tmp_path: Path) -> dict:
    """An uninterrupted run of the request as it stands now, from a copy
    that carries no stage record."""
    fresh = tmp_path / "fresh"
    shutil.copytree(tmp_path, fresh, ignore=shutil.ignore_patterns(".klt", "fresh"))
    return run_equiv(str(fresh / "r.json"))


def _discard_diagnostic(report: dict) -> dict:
    discards = [
        diag
        for diag in report["diagnostics"]
        if diag["code"] == "resume_stage_record_discarded"
    ]
    assert len(discards) == 1
    return discards[0]


# --------------------------------------------------------------------------- #
# Pure unit tests: the fingerprint and the resume refusal
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("side", ["gold", "gate"])
def test_fingerprint_takes_source_digests_in_request_order(tmp_path, side):
    """Reordering a side's ``sources`` changes what Yosys elaborates (a
    `` `define `` in one file reaches the files read after it), so it must
    change the fingerprint. ``combined_content_hash`` sorts the digests;
    the fingerprint keeps their order."""
    first = _write(tmp_path / "a.v", _ORDER_FIRST)
    second = _write(tmp_path / "b.v", _ORDER_SECOND)
    plain = _write(tmp_path / "plain.v", _PLAIN_SOURCE)
    order = {"gold": [plain], "gate": [plain]}
    order[side] = [first, second]
    reordered = {**order, side: [second, first]}

    before = _fingerprint(gold=order["gold"], gate=order["gate"], engine_version="0")
    after = _fingerprint(
        gold=reordered["gold"], gate=reordered["gate"], engine_version="0"
    )

    assert before != after
    assert before == _fingerprint(
        gold=order["gold"], gate=order["gate"], engine_version="0"
    )


def test_fingerprint_takes_the_yosys_version(tmp_path):
    """The reported version token (including an unavailable token) is hashed."""
    sources = {"gold": [_write(tmp_path / "g.v", _PLAIN_SOURCE)], "gate": []}
    sources["gate"] = sources["gold"]

    def fingerprint(version):
        return _fingerprint(
            gold=sources["gold"], gate=sources["gate"], engine_version=version
        )

    assert fingerprint("0.67+post") == fingerprint("0.67+post")
    assert fingerprint("0.67+post") != fingerprint("0.72+post")
    assert fingerprint("0.67+post") != fingerprint(None)


@pytest.mark.parametrize(
    ("text", "token"),
    [
        ('`include "c.vh"\n', "`include"),
        ('  initial $readmemb("gold.mem", mem);\n', "$readmemb"),
        ('initial $readmemh({P, "x.hex"}, mem);\n', "$readmemh"),
        ("// $readmemb is not used here\n", "$readmemb"),
        ("`define TASK readmemb\ninitial $`TASK(file, mem);\n", "macro"),
        ("initial $read\\\nmemh(file, mem);\n", "line continuation"),
        ("`define ID(x) x\n", "macro"),
    ],
)
def test_resume_refusal_names_the_construct_and_its_file(tmp_path, text, token):
    """A source that makes Yosys read a file the request never names
    refuses the resume. The match is on raw text -- a comment counts, since
    a false refusal only costs a re-run while a missed one returns a stale
    verdict."""
    sides = _sides(tmp_path)
    _write(tmp_path / "gold.v", text)

    reason = equiv_stage.stage_resume_refusal(sides)

    assert reason is not None
    assert token in reason
    assert str(tmp_path / "gold.v") in reason


@pytest.mark.parametrize(
    ("label", "field"),
    [
        ("gate", "sources"),
        ("gold", "blackbox_verilog"),
        ("gate", "blackbox_verilog"),
    ],
)
def test_resume_refusal_covers_either_sides_sources_and_blackboxes(
    tmp_path, label, field
):
    """Either side's ``sources`` and its declared ``blackbox_verilog`` files
    are read by ``read_verilog``, so each is checked."""
    sides = _sides(tmp_path)
    stub = _write(tmp_path / "macro.v", '`include "pins.vh"\nmodule m(); endmodule\n')
    sides[label][field] = [*sides[label]["sources"], stub]

    reason = equiv_stage.stage_resume_refusal(sides)

    assert reason is not None
    assert "`include" in reason
    assert str(tmp_path / "macro.v") in reason


def test_resume_refusal_is_silent_without_those_constructs(tmp_path):
    """Other directives read no file: a source using `` `define `` and
    `` `ifndef `` does not refuse the resume."""
    sides = _sides(tmp_path)
    _write(tmp_path / "gold.v", _ORDER_SECOND)

    assert equiv_stage.stage_resume_refusal(sides) is None


def test_resume_refusal_covers_a_source_it_cannot_read(tmp_path):
    """A file the check cannot open might hold either construct, so the
    resume is refused rather than assumed safe."""
    sides = _sides(tmp_path)
    (tmp_path / "gate.v").unlink()

    assert equiv_stage.stage_resume_refusal(sides) is not None


def test_truncated_gzip_blackbox_is_unreadable_even_without_gz_suffix(tmp_path):
    sides = _sides(tmp_path)
    stub = tmp_path / "blackbox.v"
    stub.write_bytes(gzip.compress(_PLAIN_SOURCE.encode())[:-8])
    sides["gate"]["blackbox_verilog"] = [str(stub)]

    reason = equiv_stage.stage_resume_refusal(sides)
    assert reason is not None
    assert f"gate blackbox file '{stub}' could not be read" in reason


def test_conditional_definition_cannot_certify_a_command_line_macro(tmp_path):
    sides = _sides(tmp_path)
    sides["gold"]["defines"] = {"C": "1+2"}
    _write(tmp_path / "gold.v", _ORDER_SECOND)

    reason = equiv_stage.stage_resume_refusal(sides)
    assert reason is not None
    assert "macro syntax (`C)" in reason


def test_loader_discards_a_valid_record_once_the_request_refuses_resume(tmp_path):
    """The refusal outranks a record that is otherwise adoptable: intact,
    fingerprint-matched and corroborated by its log. With no record on disk
    there is nothing to discard, so no reason is owed either."""
    record_path = _commit_record(tmp_path, fingerprint="fp")
    refusal = "the request reads a file the fingerprint cannot see"

    def load(path, **extra):
        return equiv_stage.load_committed_stage1(
            path,
            "fp",
            log_path=_committed_log_path(tmp_path),
            netlist_path="unused-for-all_proven",
            **extra,
        )

    assert load(record_path, refusal=refusal) == (None, refusal)
    assert load(str(tmp_path / "absent.commit.json"), refusal=refusal) == (None, None)

    # The same record still loads for a request that refuses nothing.
    record, reason = load(record_path)
    assert reason is None
    assert record is not None


@pytest.mark.parametrize(
    ("source", "expected_reason"),
    [
        (_INCLUDE_GOLD, "`include"),
        (_PLAIN_SOURCE, "top-level port(s) 'y'"),
    ],
)
def test_resume_checks_source_dependencies_before_the_record_blacklist(
    tmp_path, source, expected_reason
):
    sides = _sides(tmp_path)
    _write(tmp_path / "gold.v", source)
    record_path = _commit_record(tmp_path, extra={"blacklist": ["y"], "refinements": 1})
    netlist = _write(
        tmp_path / "netlist.v", "module gold(y);\n  output y;\nendmodule\n"
    )

    record, diagnostics = equiv_stage.load_stage1_for_resume(
        {},
        record_path,
        "fp",
        log_path=_committed_log_path(tmp_path),
        netlist_path=netlist,
        sides=sides,
    )

    assert record is None
    [warning] = diagnostics
    assert warning["code"] == "resume_stage_record_discarded"
    assert expected_reason in warning["message"]


# --------------------------------------------------------------------------- #
# Real-Yosys integration tests: the three rows of the issue's table
# --------------------------------------------------------------------------- #


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
@pytest.mark.parametrize(
    ("stage", "change", "named"),
    [
        (_stage_include_pair, _edit_included_header, "`include"),
        (_stage_gzipped_include_pair, _edit_included_header, "`include"),
        (_stage_readmem_pair, _edit_memory_file, "$readmemb"),
        (_stage_macro_readmem_pair, _edit_memory_file, "macro token pasting"),
        (_stage_joined_readmem_pair, _edit_memory_file, "macro"),
        (_stage_ordered_pair, _reorder_sources, "fingerprint"),
    ],
    ids=[
        "included-file-edited",
        "gzip-included-file-edited",
        "memory-file-edited",
        "macro-memory-file-edited",
        "joined-memory-file-edited",
        "sources-reordered",
    ],
)
def test_resume_discards_record_after_a_change_the_fingerprint_missed(
    tmp_path, stage, change, named
):
    """Each row of the issue's table: the first run commits an
    ``all_proven`` record; after the change, ``--resume`` must not adopt it,
    must say why, and must report what a fresh run of the changed request
    reports."""
    request_path = stage(tmp_path)
    first = run_equiv(request_path, resume=True)
    assert first["status"] == "equivalent"
    with open(_record_path(tmp_path), encoding="utf-8") as handle:
        assert json.load(handle)["classification"] == "all_proven"

    change(tmp_path)
    resumed = run_equiv(request_path, resume=True)

    assert resumed["resume"] == {
        "resumed_stage": 0,
        "record_path": _record_path(tmp_path),
    }
    discard = _discard_diagnostic(resumed)
    assert discard["severity"] == "warning"
    assert named in discard["message"]
    assert _record_path(tmp_path) in discard["message"]
    assert resumed["status"] != "equivalent"
    assert resumed["status"] == _fresh_run(tmp_path)["status"]


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
@pytest.mark.parametrize("compressed", [False, True], ids=["plain", "gzip"])
def test_unchanged_request_with_none_of_those_constructs_still_resumes(
    tmp_path, compressed
):
    """The control: the same sources, nothing changed, ``--resume`` adopts
    the record and adds no diagnostic. The sources here use `` `define ``/
    `` `ifndef ``, which read no file, so nothing refuses."""
    request_path = _stage_ordered_pair(tmp_path)
    if compressed:
        source = tmp_path / "a.v"
        (tmp_path / "a.v.gz").write_bytes(gzip.compress(source.read_bytes()))
        source.unlink()
        request_path = _request(tmp_path, ["a.v.gz", "b.v"], ["gate.v"])

    control = run_equiv(request_path)
    resumed = run_equiv(request_path, resume=True)

    assert resumed["resume"]["resumed_stage"] == 1
    assert resumed["diagnostics"] == []
    _assert_verdict_identical(resumed, control)
