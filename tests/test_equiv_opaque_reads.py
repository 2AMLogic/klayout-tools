"""What the opaque-instance check reads, and what it takes for opaque (#10887).

Live-Yosys regressions on both engines: an input that changes between the
check's reads of gold and of gate, a top module that is itself a declared
stub, and RTL that carries the check's own marker attribute. The reported
instance cases are in ``tests/test_equiv_opaque_instances.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools import equiv, equiv_yosys
from klayout_tools.equiv_errors import EquivError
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


def _between_side_reads(monkeypatch, edit: str) -> None:
    """Run the shell command ``edit`` once, in the check's first Yosys run,
    after it has read gold and before it reads gate."""
    launch = equiv_yosys.run_in_group
    pending = [edit]

    def run(cmd, **kwargs):
        if pending and cmd[1] == "-s" and cmd[2].endswith("opaque.ys"):
            script = Path(cmd[2])
            text = script.read_text(encoding="utf-8")
            edited = f"exec -- {pending.pop()}\ndesign -reset\n"
            script.write_text(text.replace("design -reset\n", edited, 1))
        return launch(cmd, **kwargs)

    monkeypatch.setattr(equiv_yosys, "run_in_group", run)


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
def test_the_marker_on_real_logic_keeps_the_counterexample(tmp_path, engine, marker):
    rtl = (
        f"{marker} module sub(input d, output y); assign y = d; endmodule\n"
        "module t(input d, output o); sub u(.d(d), .y(o)); endmodule\n"
    )

    report = _run(tmp_path, rtl, rtl.replace("y = d", "y = ~d"), engine)

    assert report["status"] == "counterexample"
    assert not [
        d for d in report["diagnostics"] if d["code"] == "opaque_cell_unprovable"
    ]
