"""The bounded search after stage 1 has rejected an internal wire pairing."""

import shutil
import subprocess
from pathlib import Path

import pytest

from test_equiv_seq_replay_order_toolchain import _run_sequential_equiv


def _rtl(n1: str, init: str) -> str:
    return f"""module top(input clk, a, b, output reg y, sampled);
      (* keep *) wire n1 = {n1};
      {init}
      always @(posedge clk) begin
        y <= n1;
        sampled <= a;
      end
    endmodule"""


@pytest.mark.skipif(shutil.which("yosys") is None, reason="requires Yosys")
@pytest.mark.parametrize(
    "same_start", [True, False], ids=["same-start", "different-start"]
)
def test_refined_search_with_an_idle_clock(tmp_path, same_start):
    # n1 always differs. With the clock held low the only possible output
    # difference is the explicit initial 1 versus the search's default 0.
    directory = tmp_path / "request dir"
    directory.mkdir()
    init = "initial sampled = 1'b1;"
    report = _run_sequential_equiv(
        directory, _rtl("a & b", init), _rtl("~(a & b)", init if same_start else "")
    )
    artifacts = report["artifacts"]
    blacklist = Path(artifacts["stage1_blacklist_path"]).read_text(encoding="utf-8")
    assert "n1" in blacklist.splitlines()
    stage2 = Path(artifacts["stage2_script_path"]).read_text(encoding="utf-8")
    query = directory / "idle.ys"
    query.write_text(
        stage2.replace("sat -seq", "sat -set clk 0 -seq"), encoding="utf-8"
    )
    run = subprocess.run(
        ["yosys", "-s", str(query)],
        cwd=artifacts["attempt_dir"],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    expected = "no model found: SUCCESS!" if same_start else "model found: FAIL!"
    assert f"SAT proof finished - {expected}" in run.stdout
