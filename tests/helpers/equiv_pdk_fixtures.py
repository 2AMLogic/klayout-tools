"""Fabricated-PDK fixtures for the `klt equiv` `pdk` selector test modules
(issue #10194).

The convention of ``helpers/liberty_check_fixtures.py``: plain helpers, not
pytest fixtures. A tiny hand-written Liberty library in no vendor's grammar,
a fabricated open_pdks-layout install that ships it, the request writer and
the stubbed Yosys the selector tests share. Each test module keeps its own
thin ``stubbed_yosys`` fixture around :class:`FakeYosys`, so a fixture name
is never shared between modules.

The install is selected through ``$PDK_ROOT`` -- the way ``klt equiv`` finds
it, having no ``--pdk-root`` flag of its own -- with the host's own PDK
search space cleared.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from helpers.pdk_install_fixtures import isolate_pdk_search_space, make_install
from helpers.subprocess_fakes import fake_completed
from klayout_tools import _paths as paths_module
from klayout_tools import equiv

#: The fabricated install: one variant, one standard-cell library shipping an
#: ``inv_1`` and a ``buf_1`` cell at a typical/room-temperature corner (the
#: nominal one the default-corner lookup must pick) and one other corner.
VARIANT = "demoA"
LIB = "demo_fd_sc_hd"
NOMINAL_CORNER = "tt_025C_1v80"
OTHER_CORNER = "ss_100C_1v60"
AUX_FIELD = "provenance.input.aux_content_hash"
SOURCES_FIELD = "provenance.input.content_hash"

_RTL = "module top(input a, output y);\n  assign y = ~a;\nendmodule\n"
#: The issue's pair: two library inverters in series against one buffer.
GOLD_CELLS = (
    "module top(input a, output y);\n"
    "  wire w;\n"
    f"  {LIB}__inv_1 u0 (.A(a), .Y(w));\n"
    f"  {LIB}__inv_1 u1 (.A(w), .Y(y));\n"
    "endmodule\n"
)
GATE_CELLS = (
    f"module top(input a, output y);\n  {LIB}__buf_1 u2 (.A(a), .Y(y));\nendmodule\n"
)
#: A register fed through a library inverter, for the sequential engine.
SEQ_GOLD = (
    "module top(input clk, input d, output reg q);\n"
    "  always @(posedge clk) q <= ~d;\n"
    "endmodule\n"
)
SEQ_GATE_CELLS = (
    "module top(input clk, input d, output reg q);\n"
    "  wire n;\n"
    f"  {LIB}__inv_1 u0 (.A(d), .Y(n));\n"
    "  always @(posedge clk) q <= n;\n"
    "endmodule\n"
)

_SAT_SUCCESS_TEXT = "SAT proof finished - no model found: SUCCESS!\n"
_STAGE1_ALL_PROVEN_TEXT = (
    "4. Executing EQUIV_STATUS pass.\nEquivalence successfully proven!\n"
)
_NETLIST = "module top(a, y);\n  input a;\n  output y;\nendmodule\n"
_STDOUT_BY_SCRIPT = {
    "equiv.ys": _SAT_SUCCESS_TEXT,
    "equiv_seq_stage1.ys": _STAGE1_ALL_PROVEN_TEXT,
}
_NETLIST_BY_SCRIPT = {
    "equiv.ys": "equiv_netlist.v",
    "equiv_seq_stage1.ys": "equiv_seq_netlist.v",
}
#: The one script each engine runs when it succeeds outright.
SCRIPT_BY_ENGINE = {"yosys": "equiv.ys", "yosys-sequential": "equiv_seq_stage1.ys"}

_ABSENT = object()


def liberty(corner: str, *, nominal: bool = True, invert: bool = True) -> str:
    """A tiny Liberty library Yosys reads: an ``inv_1`` whose ``function`` is
    real logic (a buffer when ``invert`` is false) and a ``buf_1``, with the
    ``nom_*`` attributes and ``default_operating_conditions`` the shared PDK
    lookup reads for the nominal corner -- typical/room-temperature only for
    the nominal corner, so the default-corner lookup has one candidate."""
    process, temperature, voltage = (1, 25, 1.8) if nominal else (2, 100, 1.6)
    function = "A'" if invert else "A"
    return (
        f"library ({LIB}__{corner}) {{\n"
        "  technology (cmos);\n"
        '  time_unit : "1ns";\n'
        f"  nom_process : {process};\n"
        f"  nom_temperature : {temperature};\n"
        f"  nom_voltage : {voltage};\n"
        f'  default_operating_conditions : "{corner}";\n'
        f"  cell ({LIB}__inv_1) {{\n"
        "    area : 1.0;\n"
        "    pin (A) { direction : input; capacitance : 0.0; }\n"
        f'    pin (Y) {{ direction : output; function : "{function}"; }}\n'
        "  }\n"
        f"  cell ({LIB}__buf_1) {{\n"
        "    area : 1.0;\n"
        "    pin (A) { direction : input; capacitance : 0.0; }\n"
        '    pin (Y) { direction : output; function : "A"; }\n'
        "  }\n"
        "}\n"
    )


def install_pdk(
    monkeypatch, tmp_path: Path, *, corners: tuple[str, ...] = (NOMINAL_CORNER,)
) -> Path:
    """Fabricate the install under ``tmp_path`` and point ``$PDK_ROOT`` at it,
    with the host's own PDK search space cleared. Returns the install root."""
    isolate_pdk_search_space(monkeypatch, tmp_path)
    root = tmp_path / "install"
    variant_dir = make_install(root, VARIANT, assets=("libs_ref",))
    lib_dir = variant_dir / "libs.ref" / LIB / "lib"
    lib_dir.mkdir(parents=True)
    for corner in corners:
        content = liberty(corner, nominal=corner == NOMINAL_CORNER)
        (lib_dir / f"{LIB}__{corner}.lib").write_text(content, encoding="utf-8")
    monkeypatch.setenv("PDK_ROOT", str(root))
    return root


def pdk_liberty(root: Path, corner: str = NOMINAL_CORNER) -> Path:
    """The install's Liberty view for ``corner`` -- the file a selector names."""
    return root / VARIANT / "libs.ref" / LIB / "lib" / f"{LIB}__{corner}.lib"


def write_local_liberty(tmp_path: Path) -> str:
    """An explicit liberty file beside the request; its absolute path."""
    path = tmp_path / "local.lib"
    path.write_text(liberty("local"), encoding="utf-8")
    return str(path)


def write_request(
    tmp_path: Path,
    *,
    gold: str = _RTL,
    gate: str = _RTL,
    engine: str | None = None,
    gold_liberty: str | None = None,
    gate_liberty: str | None = None,
    pdk=_ABSENT,
) -> str:
    """Write ``gold.v``/``gate.v`` and the request; ``pdk`` is the top-level
    selector (``None`` writes ``"pdk": null``, the default omits the key)."""
    (tmp_path / "gold.v").write_text(gold, encoding="utf-8")
    (tmp_path / "gate.v").write_text(gate, encoding="utf-8")
    request: dict = {}
    for label, liberty_path in (("gold", gold_liberty), ("gate", gate_liberty)):
        side = {"sources": [f"{label}.v"], "top": "top"}
        if liberty_path is not None:
            side["liberty"] = liberty_path
        request[label] = side
    if engine is not None:
        request["engine"] = engine
    if pdk is not _ABSENT:
        request["pdk"] = pdk
    path = tmp_path / "r.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    return str(path)


def commit(tmp_path: Path, report: dict) -> str:
    """A committed ``--format json`` envelope, as ``--check``/``--rerun`` read it."""
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    return str(path)


def check_entry(result: dict, field: str) -> dict:
    """The one ``checks[]`` entry named ``field``."""
    entries = [check for check in result["checks"] if check["field"] == field]
    assert len(entries) == 1, result["checks"]
    return entries[0]


def discard_diagnostic(report: dict) -> dict:
    return next(
        diag
        for diag in report["diagnostics"]
        if diag["code"] == "resume_stage_record_discarded"
    )


class FakeYosys:
    """A ``subprocess.run`` stand-in: the version probe answers, every
    ``-s <script>`` run succeeds with its engine's canned stdout and leaves the
    stage netlist behind. The scripts it ran are kept in ``scripts`` -- a
    request error must leave that list empty, and a script's text is what the
    run told Yosys to read."""

    def __init__(self) -> None:
        self.scripts: list[Path] = []

    def __call__(self, cmd, **kwargs):
        if cmd[1:] == ["-V"]:
            return fake_completed(stdout="Yosys 0.67 (git sha1 deadbeef)\n")
        assert cmd[1] == "-s", cmd
        script = Path(cmd[2])
        self.scripts.append(script)
        script.with_name(_NETLIST_BY_SCRIPT[script.name]).write_text(
            _NETLIST, encoding="utf-8"
        )
        return fake_completed(stdout=_STDOUT_BY_SCRIPT[script.name])


def install_fake_yosys(monkeypatch) -> FakeYosys:
    """Route ``equiv``'s ``subprocess.run`` through a :class:`FakeYosys` and
    resolve ``yosys`` to its bare name, so a stubbed test runs on a host with
    no Yosys install. Returns the fake."""
    real_which = shutil.which

    def which(cmd_name, *args, **kwargs):
        if cmd_name == "yosys":
            return cmd_name
        return real_which(cmd_name, *args, **kwargs)

    monkeypatch.setattr(paths_module.shutil, "which", which)
    fake = FakeYosys()
    monkeypatch.setattr(equiv.subprocess, "run", fake)
    return fake
