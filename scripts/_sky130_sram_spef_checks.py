"""Pure parts of the sky130 SRAM `post_route_spef` live benchmark (#9372).

Companion of ``scripts/sky130_sram_spef_live_bench.py``: everything that
needs no ``klt`` run and no PDK -- the hand-mapped `top` of the #9312 shape,
its place-and-route request, the SRAM views' paths, the SPEF body comparison
and the speedup arithmetic -- so the driver stays under the per-file size
ratchet and the checks are unit-tested offline in
``tests/test_sky130_sram_spef_live_bench.py``. The acceptance verdict built on
them is ``_sky130_sram_spef_verdict.py``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import zipfile
from pathlib import Path
from typing import Any

SCHEMA = "klt.sky130_sram_spef_live_bench/1"
ISSUE = 9372

HDL_TOPLEVEL = "top"
PDK_VARIANT = "sky130A"
CELL_LIBRARY = "sky130_fd_sc_hd"
CORNER = "tt_025C_1v80"
SRAM = "sky130_sram_1kbyte_1rw1r_32x256_8"
SRAM_LIBRARY = "sky130_sram_macros"
SRAM_LIB = f"{SRAM}_TT_1p8V_25C.lib"
#: How the reproducer's install provisions this PDK when the image ships
#: none (2am `repo-script-batch.md`: the heavy image carries no PDK until the
#: 2026-12-11 bake): ``ciel`` enabling the published open_pdks build of the
#: pinned commit with the two libraries the design reads.
CIEL_VERSION = "2.6.1"
SKY130_OPEN_PDKS = "f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7"
PDK_LIBRARIES = ("sky130_fd_sc_hd", SRAM_LIBRARY)

#: The #9491 merge commit. The control wheel is that commit's change to
#: ``WINDOWED_MODULE`` reversed on top of the submitted commit, so the two
#: wheels differ in exactly the module the fix touched and nothing else.
FIXED_MERGE_COMMIT = "265f3e0b74ab01fbb90b941aafcf81b3f044695a"
WINDOWED_MODULE = "extract_fragment_resistance.py"

#: The issue's own same-host measurement (2026-12-07, one shared 16-vCPU
#: host): ``parasitics_compute`` with the standard cells abstracted, the
#: number the live run has to come in well below.
BASELINE_PARASITICS_COMPUTE_S = 1690.4
#: "Well below": the fixed wheel's ``parasitics_compute`` must be at most this
#: fraction of the control's on the same host, and of the baseline.
WELL_BELOW = 0.5

#: The die and core of the #9312 shape, in um: a 700 x 560 die, and a core
#: whose edges sit on the `unithd` site grid (0.46 x 2.72) so OpenROAD's
#: `initialize_floorplan` needs no snapping.
DIE_UM = [0.0, 0.0, 700.0, 560.0]
CORE_UM = [11.04, 10.88, 690.0, 544.0]
#: The SRAM's lower-left corner (a row boundary), and its halo.
SRAM_X_UM = 110.0
SRAM_Y_UM = 92.48
SRAM_HALO_UM = 3

#: The standard cells of the hand-mapped `top`, by master: 120 in all.
CELL_COUNTS = {"sky130_fd_sc_hd__dfrtp_1": 48, "sky130_fd_sc_hd__buf_1": 51}
CELL_COUNTS.update({"sky130_fd_sc_hd__inv_1": 16, "sky130_fd_sc_hd__conb_1": 5})
INSTANCE_TOTAL = 120


def sha256_file(path: Path | str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def wheel_expected_klayout(wheel: Path) -> str | None:
    """``KLAYOUT_VERSION_EXPECTED`` from the wheel's generated
    ``_build_info.py`` -- the KLayout the commit's ``uv.lock`` pins, so the
    job installs the engine the build was validated against."""
    with zipfile.ZipFile(wheel) as archive:
        text = archive.read("klayout_tools/_build_info.py").decode()
    match = re.search(r"KLAYOUT_VERSION_EXPECTED = ['\"]([^'\"]+)['\"]", text)
    return match.group(1) if match else None


def _build_info_value(raw: str) -> Any:
    """A ``_build_info.py`` literal as Python: ``None``/``True``/``False`` by
    name, a quoted string without its quotes."""
    text = raw.strip()
    if text in ("None", "True", "False"):
        return {"None": None, "True": True, "False": False}[text]
    return text.strip("'\"")


def wheel_identity(wheel: Path) -> dict[str, Any]:
    """The git identity the wheel's ``_build_info.py`` records: the commit it
    was built from, its tag and whether that checkout was dirty."""
    with zipfile.ZipFile(wheel) as archive:
        text = archive.read("klayout_tools/_build_info.py").decode()
    fields: dict[str, Any] = {}
    for name in ("GIT_COMMIT", "GIT_TAG", "GIT_DIRTY", "VERSION"):
        match = re.search(rf"^{name} = (.+)$", text, re.M)
        fields[name.lower()] = _build_info_value(match.group(1)) if match else None
    return fields


def build_top_netlist() -> str:
    """The hand-mapped `top` of the #9312 shape, regenerated: 120
    `sky130_fd_sc_hd` instances -- 48 `dfrtp_1`, 51 `buf_1`, 16 `inv_1`, 5
    `conb_1` -- around one `sky130_sram_1kbyte_1rw1r_32x256_8` (`u_sram`).

    Structural and constant-free (the netlist pre-flight refuses `x` ties):
    buffers on the address and data-in paths, an inverted copy of the address
    on the read port, output registers on both data-out ports, `conb_1` ties
    on the write mask and the read-port select. The SRAM is an undeclared
    leaf, exactly as a synthesized netlist leaves a hard macro; its `lef`,
    `gds` and `lib` come from the request. It is a stand-in for the netlist
    the issue measured, which was never committed -- the same cells, the same
    count and the same macro, not the same connectivity.
    """
    buf, inv, flop, tie = (
        f"sky130_fd_sc_hd__{name}" for name in ("buf_1", "inv_1", "dfrtp_1", "conb_1")
    )
    lines = [
        f"// {HDL_TOPLEVEL}: the #9312 shape regenerated for the #9372 live run",
        "// (scripts/_sky130_sram_spef_checks.build_top_netlist).",
        f"module {HDL_TOPLEVEL} (clk, rst_n, we_n, cs_n, addr_in, din, dout0, dout1, "
        "addr_mon, mask_mon);",
        "  input clk, rst_n, we_n, cs_n;",
        "  input [7:0] addr_in;",
        "  input [31:0] din;",
        "  output [31:0] dout0;",
        "  output [15:0] dout1;",
        "  output [6:0] addr_mon;",
        "  output [6:0] mask_mon;",
        "",
        "  wire clk0, clk1, rst, web0, csb0, csb1;",
        "  wire [7:0] addr0, addr1;",
        "  wire [31:0] din0, d0;",
        "  wire [15:0] d1;",
        "  wire [3:0] wmask0;",
        "",
        f"  {buf} u_clk0 (.A(clk), .X(clk0));",
        f"  {buf} u_clk1 (.A(clk), .X(clk1));",
        f"  {buf} u_rst (.A(rst_n), .X(rst));",
        f"  {inv} u_web (.A(we_n), .Y(web0));",
        f"  {buf} u_csb (.A(cs_n), .X(csb0));",
    ]
    for bit in range(8):
        lines.append(f"  {buf} u_a0_{bit} (.A(addr_in[{bit}]), .X(addr0[{bit}]));")
        lines.append(f"  {inv} u_a1_{bit} (.A(addr_in[{bit}]), .Y(addr1[{bit}]));")
    for bit in range(32):
        lines.append(f"  {buf} u_di_{bit} (.A(din[{bit}]), .X(din0[{bit}]));")
    for bit in range(4):
        lines.append(f"  {tie} u_wm_{bit} (.HI(), .LO(wmask0[{bit}]));")
    lines.append(f"  {tie} u_cs1 (.HI(), .LO(csb1));")
    for bit in range(32):
        lines.append(
            f"  {flop} u_q0_{bit} (.CLK(clk0), .D(d0[{bit}]), .RESET_B(rst), "
            f".Q(dout0[{bit}]));"
        )
    for bit in range(16):
        lines.append(
            f"  {flop} u_q1_{bit} (.CLK(clk1), .D(d1[{bit}]), .RESET_B(rst), "
            f".Q(dout1[{bit}]));"
        )
    for bit in range(7):
        lines.append(f"  {buf} u_am_{bit} (.A(addr1[{bit}]), .X(addr_mon[{bit}]));")
        lines.append(f"  {inv} u_mm_{bit} (.A(we_n), .Y(mask_mon[{bit}]));")
    lines.extend(
        [
            "",
            f"  {SRAM} u_sram (",
            "    .clk0(clk0), .csb0(csb0), .web0(web0), .wmask0(wmask0),",
            "    .addr0(addr0), .din0(din0), .dout0(d0),",
            "    .clk1(clk1), .csb1(csb1), .addr1(addr1), .dout1(d1));",
            "endmodule",
            "",
        ]
    )
    return "\n".join(lines)


def instance_masters(netlist: str) -> dict[str, int]:
    """``{master: instances}`` over a structural netlist's cell instances."""
    counts: dict[str, int] = {}
    for master in re.findall(r"^\s+(sky130_\w+) \w+ \(", netlist, re.M):
        counts[master] = counts.get(master, 0) + 1
    return counts


def sram_views(libs_ref: Path) -> dict[str, Path]:
    """The SRAM's LEF, GDS and liberty under a sky130A install's
    ``libs.ref/sky130_sram_macros``."""
    return {
        "lef": libs_ref / SRAM_LIBRARY / "lef" / f"{SRAM}.lef",
        "gds": libs_ref / SRAM_LIBRARY / "gds" / f"{SRAM}.gds",
        "lib": libs_ref / SRAM_LIBRARY / "lib" / SRAM_LIB,
    }


def build_request(
    netlist: Path | str,
    views: dict[str, Path],
    *,
    outputs_dir: Path | str,
    spef: bool = True,
) -> dict[str, Any]:
    """The #9312 shape's place-and-route request: an explicit 700 x 560 um die,
    the SRAM fixed at a caller-given place with a 3 um halo, a 20 ns clock, no
    `power`, and -- unless ``spef`` is off, the `post_route_spef` pass with
    its SDF. The macro's only published liberty is keyed ``default`` so every
    swept corner reads it (a map with no entry for a swept corner is refused
    since #9346, which postdates the issue's run)."""
    request: dict[str, Any] = {
        "schema": "klt.place_and_route.request/1",
        "engine": "openroad",
        "netlist": str(netlist),
        "hdl_toplevel": HDL_TOPLEVEL,
        "pdk": {"cell_library": CELL_LIBRARY, "corner": CORNER},
        "floorplan": {
            "method": "explicit",
            "die_area_um": DIE_UM,
            "core_area_um": CORE_UM,
            "site": "unithd",
        },
        "io": {"layer_h": "met3", "layer_v": "met2"},
        "macros": [
            {
                "instance": "u_sram",
                "lef": str(views["lef"]),
                "gds": str(views["gds"]),
                "lib": {"default": str(views["lib"])},
                "x_um": SRAM_X_UM,
                "y_um": SRAM_Y_UM,
                "halo": SRAM_HALO_UM,
            }
        ],
        "constraints": {"clock_port": "clk", "clock_period_ns": 20.0},
        "seed": 1,
        "target_stage": "route",
        "outputs": {"dir": str(outputs_dir)},
    }
    if spef:
        request["post_route_spef"] = True
        request["post_route_sdf"] = True
    return request


#: The SPEF header lines that name the build or the moment rather than the
#: design: everything above ``*PORTS``/the first ``*D_NET`` is skipped by
#: :func:`spef_body`.
_DNET_RE = re.compile(r"^\*D_NET (\S+) ", re.M)


def spef_body(text: str) -> str:
    """The ``*PORTS``/``*D_NET`` body of a SPEF: what the header's
    ``*VERSION``/``*DATE`` lines would otherwise keep from comparing equal
    between two builds of the same extractor."""
    starts = [
        index for index in (text.find("\n*PORTS"), text.find("\n*D_NET")) if index >= 0
    ]
    return text[min(starts) + 1 :] if starts else text


def spef_nets(text: str) -> dict[str, str]:
    """``{net: its *D_NET block}``, so two SPEFs compare net by net however
    their blocks are ordered."""
    blocks: dict[str, str] = {}
    matches = list(_DNET_RE.finditer(text))
    for position, match in enumerate(matches):
        end = (
            matches[position + 1].start() if position + 1 < len(matches) else len(text)
        )
        block = text[match.start() : end]
        blocks[match.group(1)] = block[: block.rfind("*END") + 4]
    return blocks


def spef_dnet_hashes(text: str) -> dict[str, str]:
    """``{net: sha256 of its *D_NET block}``: two SPEFs then compare net by
    net without keeping either text. The ``*PORTS`` block rides along under
    the key ``*PORTS``."""
    hashes = {net: sha256_text(block) for net, block in spef_nets(text).items()}
    body = spef_body(text)
    ports = re.search(r"^\*PORTS\n(.*?)(?=^\*D_NET|\Z)", body, re.S | re.M)
    if ports:
        hashes["*PORTS"] = sha256_text(ports.group(1))
    return hashes


def spef_differences(after: dict[str, str], control: dict[str, str]) -> list[str]:
    """Nets whose ``*D_NET`` block differs between two
    :func:`spef_dnet_hashes` maps, or that only one of them declares."""
    return sorted(
        net
        for net in after.keys() | control.keys()
        if after.get(net) != control.get(net)
    )


def spef_summary(text: str) -> dict[str, Any]:
    """What a SPEF declares: its ``*D_NET`` count, its ``*CONN`` entries and
    the sum of the per-net total capacitances the ``*D_NET`` heads carry."""
    caps = [float(value) for value in re.findall(r"^\*D_NET \S+ (\S+)", text, re.M)]
    return {
        "dnet_count": len(caps),
        "conn_count": len(re.findall(r"^\*(?:I|P|D) ", text, re.M)),
        "total_cap_fF": round(sum(caps), 6),
    }


def speedup(before_s: float | None, after_s: float | None) -> float | None:
    """``before / after`` to two decimals, or ``None`` when either is missing
    or ``after`` is zero (a stage that did not run is not infinitely fast)."""
    if before_s is None or after_s is None or after_s <= 0:
        return None
    return round(before_s / after_s, 2)


def _rel(path: str | None) -> str | None:
    """A path the tools echoed, relative to the source root when under it, so
    the record names the shipped inputs and outputs, not the instance."""
    if not path:
        return path
    try:
        return str(Path(path).resolve().relative_to(Path.cwd().resolve()))
    except ValueError:
        return path


def _scrub(text: str | None) -> str | None:
    """Drop the source-root prefix ``klt``'s own messages echo (an error names
    the request's absolute path), so a committed record names files by the
    paths they were shipped under. Applied to what the record keeps, never to
    a path a later step still opens."""
    if text is None:
        return None
    return text.replace(str(Path.cwd().resolve()) + os.sep, "")


def portable(value: Any) -> Any:
    """``_scrub`` over every string in a parsed ``klt`` payload or envelope."""
    if isinstance(value, dict):
        return {key: portable(item) for key, item in value.items()}
    if isinstance(value, list):
        return [portable(item) for item in value]
    return _scrub(value) if isinstance(value, str) else value


def json_envelope(text: str) -> dict[str, Any]:
    try:
        value = json.loads(text)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def write_json(path: Path, payload: Any) -> None:
    """A request document or the record, sorted so two runs diff cleanly."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")


def canonical_sha256(payload: Any) -> str:
    """sha256 of a parsed document's canonical JSON (sorted keys, no whitespace),
    so two reports compare without their indentation or key order."""
    return sha256_text(json.dumps(payload, sort_keys=True, separators=(",", ":")))
