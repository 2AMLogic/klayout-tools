"""The flat buffer chain behind the ``$sdf_annotate`` cost tests (issue #12559).

A routed netlist in miniature: every cell an instance of the one top scope,
with escaped names and a non-ANSI header, and an SDF with one ``INTERCONNECT``
entry per net. ``scripts/measure_sdf_annotate_scaling.py`` writes the same
files, and a test holds the two together. :func:`run_command` drives
``klt functional-verification --format json`` over such a case with no
simulator, and keeps what was on the standard streams when the build began.
"""

from __future__ import annotations

import json
import types

import pytest

from helpers.cocotb_fakes import FakeCocotbRunner
from klayout_tools import functional_verification as fv
from klayout_tools.cli import main

RESULTS_XML = """\
<testsuites name="results">
  <testsuite name="all" package="all">
    <property name="random_seed" value="1785780800" />
    <testcase name="test_top" classname="test_top" file="test_top.py" lineno="1" \
time="0.005" sim_time_ns="520.0" ratio_time="92877.3" />
  </testsuite>
</testsuites>
"""

CELLS = """\
`timescale 1ns/1ps
module repro_buf (output Y, input A);
  buf (Y, A);
  specify (A => Y) = (0.0, 0.0); endspecify
endmodule
"""

DELAY = "(0.001:0.001:0.001) (0.001:0.001:0.001)"
WARNING = "klt functional-verification: warning: options.sdf:"


def _net(k: int, n: int) -> str:
    if k == 0:
        return "a"
    return "y" if k == n else f"\\u/n{k} "


def chain(n: int, *, body: str = "", modules: str = "", name: str = "top") -> str:
    """A flat chain of ``n`` buffers as a router writes it: a non-ANSI
    header and escaped names, every cell an instance of the one scope."""
    wires = "".join(f" wire \\u/n{k} ;\n" for k in range(1, n))
    cells = "".join(
        f" repro_buf \\u/_{k}_  (.A({_net(k, n)}),\n    .Y({_net(k + 1, n)}));\n"
        for k in range(n)
    )
    return (
        f"{modules}module {name} (a,\n    y);\n input a;\n output y;\n\n"
        f"{wires}\n{cells}{body}endmodule\n"
    )


def sdf_file(entries: str, *, celltype: str = "top", instance: str = "") -> str:
    """An SDF of one ``CELL`` holding ``entries`` as its ``ABSOLUTE`` delays."""
    instance_clause = f"(INSTANCE {instance})" if instance else "(INSTANCE)"
    return (
        '(DELAYFILE\n (SDFVERSION "3.0")\n (DIVIDER .)\n (TIMESCALE 1ns)\n'
        f' (CELL\n  (CELLTYPE "{celltype}")\n  {instance_clause}\n'
        f"  (DELAY\n   (ABSOLUTE\n{entries}   )\n  )\n )\n)\n"
    )


def chain_sdf(n: int, *, prefix: str = "") -> str:
    """One ``INTERCONNECT`` entry per net of :func:`chain`."""
    return sdf_file(
        "".join(
            f"    (INTERCONNECT {prefix}u\\/_{k}_.Y {prefix}u\\/_{k + 1}_.A {DELAY})\n"
            for k in range(n - 1)
        )
    )


def slash_chain(n: int, header: str = "(DIVIDER /)") -> tuple[str, str]:
    """:func:`chain` with plain instance names, and its SDF under a ``/``
    divider written as ``header``: ``u_0_/Y``, ``u_1_/A``."""
    sdf = chain_sdf(n).replace("(DIVIDER .)", header)
    for written, other in (("u\\/_", "u_"), ("_.Y", "_/Y"), ("_.A", "_/A")):
        sdf = sdf.replace(written, other)
    return chain(n).replace("\\u/_", "u_"), sdf


def chain_comparisons(n: int) -> int:
    """What the chain's entries cost when only its own cells are siblings:
    each endpoint's 1-based place among the instance names in byte order."""
    place = {
        name: index
        for index, name in enumerate(sorted(f"u/_{k}_" for k in range(n)), start=1)
    }
    return sum(place[f"u/_{k}_"] + place[f"u/_{k + 1}_"] for k in range(n - 1))


class RecordingRunner(FakeCocotbRunner):
    """Keeps what the command had written when the build started."""

    def __init__(self, capsys: pytest.CaptureFixture[str], **kwargs) -> None:
        super().__init__(RESULTS_XML, **kwargs)
        self._capsys = capsys
        self.at_build: tuple[str, str] | None = None

    def build(self, **kwargs):
        self.at_build = tuple(self._capsys.readouterr())
        super().build(**kwargs)


def run_command(
    tmp_path,
    monkeypatch,
    capsys,
    netlist,
    sdf_text,
    *,
    cells=CELLS,
    sdf_options=None,
    hdl_toplevel="top",
    **runner_kwargs,
):
    """Run the command on ``netlist`` annotated with ``sdf_text``; return its
    exit code, the runner and the streams written after the build began."""
    (tmp_path / "flat.v").write_text(netlist, encoding="utf-8")
    (tmp_path / "cells.v").write_text(cells, encoding="utf-8")
    (tmp_path / "flat.sdf").write_text(sdf_text, encoding="utf-8")
    (tmp_path / "test_top.py").write_text("# never imported\n", encoding="utf-8")
    request = {
        "engine": "icarus",
        "sources": ["flat.v", "cells.v"],
        "hdl_toplevel": hdl_toplevel,
        "testbench": {"module": "test_top", "testcase": None},
        "options": {
            "coverage": False,
            "timescale": ["1ns", "1ps"],
            "sdf": {"file": "flat.sdf", **(sdf_options or {})},
        },
    }
    (tmp_path / "request.json").write_text(json.dumps(request), encoding="utf-8")
    runner = RecordingRunner(capsys, **runner_kwargs)
    monkeypatch.setattr(
        fv,
        "_import_runner",
        lambda: types.SimpleNamespace(get_runner=lambda name: runner),
    )
    monkeypatch.setattr(fv, "_engine_version", lambda engine: "13.0")
    monkeypatch.setattr(fv, "_cocotb_version", lambda: "2.0.1")
    exit_code = main(
        ["functional-verification", str(tmp_path / "request.json"), "--format", "json"]
    )
    return exit_code, runner, capsys.readouterr()
