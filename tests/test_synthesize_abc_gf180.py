"""Live GF180 regressions for constrained fast ABC and WASI timing capture."""

import json
import shutil
from pathlib import Path

import pytest

from klayout_tools import pdk, synthesize, synthesize_abc_timing
from test_synthesize import HAVE_YOSYS, _base_request

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


@pytest.fixture
def gf180_fast(tmp_path):
    if not HAVE_YOSYS:
        pytest.skip("requires Yosys")
    library, corner = "gf180mcu_fd_sc_mcu7t5v0", "tt_025C_5v00"
    variant = "gf180mcuD"
    try:
        root = pdk.find_pdk(variant=variant)["root"]
    except pdk.PdkNotFoundError:
        pytest.skip(f"requires {variant}")
    liberty = Path(
        root, variant, "libs.ref", library, "lib", f"{library}__{corner}.lib"
    )
    if not liberty.is_file():
        pytest.skip(f"requires {library} at {corner}")

    def run(top, source, *, checkout=tmp_path, verify=False, **options):
        path = checkout / "request.json"
        path.write_text(
            json.dumps(
                _base_request(
                    sources=[source],
                    hdl_toplevel=top,
                    pdk={"cell_library": library, "corner": corner},
                    constraints={"clock_period_ns": 40.0},
                    synthesis={"abc_fast": True, **options},
                )
            )
        )
        return synthesize.run_synthesize(
            str(path), pdk_root=root, pdk_variant=variant, verify_equivalence=verify
        )

    return run


def test_fast_gf180_signed_divider(tmp_path, gf180_fast):
    """On Yosys 0.67, map leaves a dangling node and buffer fails (#12647)."""
    (tmp_path / "divider.v").write_text(
        "module divider(input signed [7:0] a,b, output signed [15:0] y);\n"
        "  assign y = a / b;\nendmodule\n"
    )
    report = gf180_fast("divider", "divider.v")
    counts = report["instance_counts_by_type"]
    assert counts and all(
        cell.startswith("gf180mcu_fd_sc_mcu7t5v0__") for cell in counts
    )
    assert report["timing"]["delay_target_ps"] == 40000
    assert report["timing"]["critical_path_ps"] > 0


@pytest.mark.skipif(not shutil.which("iverilog"), reason="requires Icarus Verilog")
@pytest.mark.parametrize("options", [{}, {"abc_timeout_s": 60}])
@pytest.mark.parametrize("checkout", ["chip", "chip project"])
def test_fast_capture_preserves_readmemh_cwd(
    tmp_path, monkeypatch, gf180_fast, options, checkout
):
    """Yosys falls back to rtl/data.hex if the cwd hides the repo's ROM. It
    also splits an unquoted path at the space in the checkout's name."""
    tmp_path /= checkout
    (tmp_path / ".git").mkdir(parents=True)
    (tmp_path / "rtl").mkdir()
    (tmp_path / "data.hex").write_text("11 2a dd 31 40 15 be cb\n")
    (tmp_path / "rtl/data.hex").write_text("a0 52 34 5a 70 7b 8f 13\n")
    (tmp_path / "rtl/rom.v").write_text(
        "module rom(input [2:0] addr, output [7:0] y);\n"
        "  reg [7:0] mem [0:7];\n"
        '  initial $readmemh("data.hex", mem);\n'
        "  assign y = mem[addr];\nendmodule\n"
    )
    monkeypatch.chdir(tmp_path)
    # Exercise WASI capture even on native CI, keeping both Yosys passes real.
    monkeypatch.setattr(synthesize_abc_timing, "yosys_loses_abc_stdout", lambda: True)
    report = gf180_fast("rom", "rtl/rom.v", checkout=tmp_path, verify=True, **options)
    assert report["timing"]["critical_path_ps"] > 0
    assert report["equivalence"]["status"] == "equivalent"
    run_dir = (tmp_path / report["script_path"]["path"]).parent
    assert (run_dir / "stats.txt").is_file()
    assert not (tmp_path / "stats.txt").exists()
