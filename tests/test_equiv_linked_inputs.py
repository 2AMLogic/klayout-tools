"""Inputs reached through a symbolic link under a sandboxed yosys (issue #10195).

A WASI-sandboxed yosys build (e.g. ``yowasp-yosys``) preopens each top-level
host directory separately and does not follow a link whose target is an
absolute path, so it reports a linked input as ``File `<path>' not found or
is a directory`` even though the host reads it fine. ``klt equiv`` therefore
hands the engine the link-free path of each liberty input (``liberty``,
``liberty_fallback``, ``blackbox_liberty``) when representable in the script,
while Verilog inputs
(``sources``, ``blackbox_verilog``) keep the path as given -- resolving those
would move an `` `include `` lookup away from the link's own directory. The
resolved side, and so the report's ``gold`` / ``gate`` path fields, still
carry the path as given.

The plumbing fixtures use links with absolute targets, as the sandbox fails
them. Live Yosys tests also verify literal file selection through relative links.
"""

from __future__ import annotations

import errno
import json
import os
import shutil
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.equiv import EquivError, run_equiv
from klayout_tools.equiv_paths import validate_engine_paths
from klayout_tools.equiv_report import _resolve_side
from klayout_tools.equiv_yosys import _side_prep_lines

#: Issue #10929: every side strips `whitebox` again right after its reads.
_STRIP_WHITEBOX = "setattr -mod -unset whitebox =A:whitebox"

_MINI_LIBERTY = """\
library (mini) {
  cell (mini__and2) {
    area : 1.0;
    pin (A) { direction : input; }
    pin (B) { direction : input; }
    pin (X) { direction : output; function : "(A&B)"; }
  }
}
"""

_GATE_RTL = """\
module top (input wire a, input wire b, output wire y);
  mini__and2 u_and (.A(a), .B(b), .X(y));
endmodule
"""

_BLACKBOX = """\
(* blackbox *)
module sram_256x32 (input [3:0] A, output [3:0] Q);
endmodule
"""

_SPEC = {
    "sources": ["gate.v"],
    "top": "top",
    "liberty": "cells.lib",
    "liberty_fallback": "pdk/cells.lib",
    "blackbox_verilog": ["pdk/bb.v"],
    "blackbox_liberty": ["cells.lib", "pdk/macro.lib"],
}


def _stage_linked_request(tmp_path, target_dir="real") -> tuple:
    """``(request_dir, real_pdk)``: the real files under ``real_pdk``, and
    ``request_dir`` naming them through a file link (``cells.lib``,
    ``gate.v``) and a directory link (``pdk``), both with absolute targets.
    ``real_pdk`` is returned link-free (``resolve()``), so it is the path
    ``os.path.realpath`` of each link names whatever the host temp dir."""
    real_pdk = tmp_path / target_dir / "pdk"
    real_pdk.mkdir(parents=True)
    (real_pdk / "cells.lib").write_text(_MINI_LIBERTY, encoding="utf-8")
    (real_pdk / "macro.lib").write_text(_MINI_LIBERTY, encoding="utf-8")
    (real_pdk / "bb.v").write_text(_BLACKBOX, encoding="utf-8")
    (real_pdk / "gate.v").write_text(_GATE_RTL, encoding="utf-8")

    request_dir = tmp_path / "request"
    request_dir.mkdir()
    (request_dir / "cells.lib").symlink_to(real_pdk / "cells.lib")
    (request_dir / "gate.v").symlink_to(real_pdk / "gate.v")
    (request_dir / "pdk").symlink_to(real_pdk)
    return request_dir, real_pdk.resolve()


def test_resolve_side_keeps_the_link_paths(tmp_path):
    """The resolved side still carries ``os.path.abspath`` of the path as
    given -- the link -- for every field, so the report's ``gold`` / ``gate``
    path fields are unchanged."""
    request_dir, _ = _stage_linked_request(tmp_path)

    side = _resolve_side(_SPEC, str(request_dir), "gate")

    assert side["sources"] == [str(request_dir / "gate.v")]
    assert side["liberty"] == str(request_dir / "cells.lib")
    assert side["liberty_fallback"] == str(request_dir / "pdk" / "cells.lib")
    assert side["blackbox_verilog"] == [str(request_dir / "pdk" / "bb.v")]
    assert side["blackbox_liberty"] == [
        str(request_dir / "cells.lib"),
        str(request_dir / "pdk" / "macro.lib"),
    ]


@pytest.mark.parametrize("target_dir", ["real", "PDK-µm"])
def test_side_script_names_link_free_path_for_liberty_inputs(tmp_path, target_dir):
    """Every ``read_liberty`` line names ``os.path.realpath`` of the resolved
    path: a file link with an absolute target (row 1) and a file reached
    through a directory link with an absolute target (row 6)."""
    request_dir, real_pdk = _stage_linked_request(tmp_path, target_dir)
    side = _resolve_side(_SPEC, str(request_dir), "gate")

    lines = _side_prep_lines("gate", side, {})

    assert lines[:7] == [
        f"read_liberty -ignore_miss_func {real_pdk / 'cells.lib'}",
        f"read_verilog -nowb {request_dir / 'gate.v'}",
        _STRIP_WHITEBOX,
        f"read_liberty -ignore_miss_func -ignore_redef {real_pdk / 'cells.lib'}",
        f"read_verilog -lib -nowb {request_dir / 'pdk' / 'bb.v'}",
        f"read_liberty -lib {real_pdk / 'cells.lib'}",
        f"read_liberty -lib {real_pdk / 'macro.lib'}",
    ]
    # The expectations above are literally the link-free paths the sandbox
    # can read, not the links klt was given.
    assert os.path.realpath(str(side["liberty"])) == str(real_pdk / "cells.lib")
    assert os.path.realpath(str(request_dir / "pdk" / "macro.lib")) == str(
        real_pdk / "macro.lib"
    )
    assert side["liberty"] != str(real_pdk / "cells.lib")


@pytest.mark.parametrize("target_dir", ["real sp", "real\tsp", "real;sp", "real#sp"])
def test_side_script_quotes_linked_liberty_target(tmp_path, target_dir):
    request_dir, real_pdk = _stage_linked_request(tmp_path, target_dir)
    side = _resolve_side(_SPEC, str(request_dir), "gate")

    lines = _side_prep_lines("gate", side, {})

    assert lines[:7] == [
        f'read_liberty -ignore_miss_func "{real_pdk / "cells.lib"}"',
        f"read_verilog -nowb {request_dir / 'gate.v'}",
        _STRIP_WHITEBOX,
        f'read_liberty -ignore_miss_func -ignore_redef "{real_pdk / "cells.lib"}"',
        f"read_verilog -lib -nowb {request_dir / 'pdk' / 'bb.v'}",
        f'read_liberty -lib "{real_pdk / "cells.lib"}"',
        f'read_liberty -lib "{real_pdk / "macro.lib"}"',
    ]


@pytest.mark.parametrize(
    "target_dir",
    ['real"sp', "real\nsp", "real\rsp", "PDK[1]", "PDK?", "PDK*", "PDK\\1"],
)
def test_side_script_keeps_link_for_unsupported_liberty_target(tmp_path, target_dir):
    request_dir, _ = _stage_linked_request(tmp_path, target_dir)
    side = _resolve_side(_SPEC, str(request_dir), "gate")

    lines = _side_prep_lines("gate", side, {})

    assert lines[:7] == [
        f"read_liberty -ignore_miss_func {request_dir / 'cells.lib'}",
        f"read_verilog -nowb {request_dir / 'gate.v'}",
        _STRIP_WHITEBOX,
        "read_liberty -ignore_miss_func -ignore_redef "
        f"{request_dir / 'pdk' / 'cells.lib'}",
        f"read_verilog -lib -nowb {request_dir / 'pdk' / 'bb.v'}",
        f"read_liberty -lib {request_dir / 'cells.lib'}",
        f"read_liberty -lib {request_dir / 'pdk' / 'macro.lib'}",
    ]


def test_side_script_keeps_verilog_inputs_as_given(tmp_path):
    """``sources`` and ``blackbox_verilog`` reach the engine exactly as
    before: the ``os.path.abspath`` of the link, not its target."""
    request_dir, _ = _stage_linked_request(tmp_path)
    side = _resolve_side(_SPEC, str(request_dir), "gate")

    lines = _side_prep_lines("gate", side, {})

    assert f"read_verilog -nowb {request_dir / 'gate.v'}" in lines
    assert f"read_verilog -lib -nowb {request_dir / 'pdk' / 'bb.v'}" in lines
    assert str(request_dir.parent / "real" / "pdk" / "gate.v") not in "\n".join(lines)


def _write_liberty_request(request_dir, field, gold_expr) -> Path:
    (request_dir / "gate.v").write_text(_GATE_RTL, encoding="utf-8")
    (request_dir / "gold.v").write_text(
        f"module top(input a, b, output y); assign y = {gold_expr}; endmodule\n",
        encoding="utf-8",
    )
    value = ["cells.lib"] if field == "blackbox_liberty" else "cells.lib"
    request = request_dir / "request.json"
    request.write_text(
        json.dumps(
            {
                "gold": {"top": "top", "sources": ["gold.v"]},
                "gate": {"top": "top", "sources": ["gate.v"], field: value},
                "timeout_s": 10,
            }
        ),
        encoding="utf-8",
    )
    return request


@pytest.mark.skipif(shutil.which("yosys") is None, reason="yosys is not installed")
@pytest.mark.parametrize("field", ["liberty", "liberty_fallback", "blackbox_liberty"])
@pytest.mark.parametrize("target_dir", ["PDK[1]", "PDK?", "PDK*", "PDK\\1"])
def test_linked_liberty_reads_literal_file_with_matching_sibling(
    tmp_path, field, target_dir
):
    """A sibling selected by a filename pattern would turn AND into OR."""
    intended = tmp_path / target_dir / "cells.lib"
    sibling = tmp_path / "PDK1" / "cells.lib"
    intended.parent.mkdir()
    sibling.parent.mkdir()
    intended.write_text(_MINI_LIBERTY, encoding="utf-8")
    sibling.write_text(_MINI_LIBERTY.replace("A&B", "A|B"), encoding="utf-8")
    request_dir = tmp_path / "request"
    request_dir.mkdir()
    link = request_dir / "cells.lib"
    link.symlink_to(Path("..") / target_dir / "cells.lib")
    request = _write_liberty_request(request_dir, field, "a | b")

    report = run_equiv(str(request))

    log = Path(report["artifacts"]["log_path"]).read_text(encoding="utf-8")
    assert f"Executing Liberty frontend: {link}\n" in log
    assert str(sibling) not in log
    if field == "blackbox_liberty":
        assert report["status"] == "inconclusive"
        assert report["diagnostics"][0]["code"] == "opaque_cell_unprovable"
    else:
        assert report["status"] == "counterexample"
        assert report["counterexample"]["diverging_outputs"] == ["y"]


@pytest.mark.skipif(
    os.name != "posix" or os.fsdecode(b"\xb5") != "\udcb5",
    reason="requires a POSIX filesystem with an undecodable filename byte",
)
@pytest.mark.skipif(shutil.which("yosys") is None, reason="yosys is not installed")
@pytest.mark.parametrize(
    ("field", "status", "exit_code"),
    [
        ("liberty", "equivalent", 0),
        ("liberty_fallback", "equivalent", 0),
        ("blackbox_liberty", "inconclusive", 4),
    ],
)
def test_cli_linked_liberty_with_non_utf8_target(
    tmp_path, capsys, field, status, exit_code
):
    target_dir = os.fsdecode(b"PDK-\xb5m")
    library = tmp_path / target_dir / "cells.lib"
    try:
        library.parent.mkdir()
    except OSError as exc:
        if exc.errno in (errno.EINVAL, errno.EILSEQ):
            pytest.skip("filesystem requires UTF-8 filenames")
        raise
    library.write_text(_MINI_LIBERTY, encoding="utf-8")
    request_dir = tmp_path / "request"
    request_dir.mkdir()
    (request_dir / "cells.lib").symlink_to(Path("..") / target_dir / "cells.lib")
    request = _write_liberty_request(request_dir, field, "a & b")

    assert main(["equiv", str(request), "--format", "json"]) == exit_code
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == status
    if field == "blackbox_liberty":
        assert report["diagnostics"][0]["code"] == "opaque_cell_unprovable"


@pytest.mark.skipif(shutil.which("yosys") is None, reason="yosys is not installed")
@pytest.mark.parametrize("field", ["liberty", "liberty_fallback", "blackbox_liberty"])
def test_liberty_alias_with_pattern_characters_uses_its_plain_target(tmp_path, field):
    request_dir, real_pdk = _stage_linked_request(tmp_path)
    for alias in ("PDK[1]", "PDK1"):
        (request_dir / alias).symlink_to(real_pdk, target_is_directory=True)
    request = _write_liberty_request(request_dir, field, "a & b")
    doc = json.loads(request.read_text())
    alias_path = "PDK[1]/cells.lib"
    doc["gate"][field] = [alias_path] if field == "blackbox_liberty" else alias_path
    request.write_text(json.dumps(doc), encoding="utf-8")

    report = run_equiv(str(request))

    assert report["gate"] == _resolve_side(doc["gate"], str(request_dir), "gate")
    log = Path(report["artifacts"]["log_path"]).read_text(encoding="utf-8")
    assert f"Executing Liberty frontend: {real_pdk / 'cells.lib'}\n" in log
    if field == "blackbox_liberty":
        assert report["diagnostics"][0]["code"] == "opaque_cell_unprovable"
    else:
        assert report["status"] == "equivalent"


@pytest.mark.parametrize("liberty_dir_name", ["pdk", 'pdk"v1'])
def test_side_script_validates_an_unlinked_liberty(tmp_path, liberty_dir_name):
    """A literal, unlinked Liberty name reaches the script as given."""
    request_dir = tmp_path.resolve() / "request"
    liberty_dir = request_dir / liberty_dir_name
    liberty_dir.mkdir(parents=True)
    for name in ("cells.lib", "macro.lib"):
        (liberty_dir / name).write_text(_MINI_LIBERTY, encoding="utf-8")
    (request_dir / "bb.v").write_text(_BLACKBOX, encoding="utf-8")
    (request_dir / "gate.v").write_text(_GATE_RTL, encoding="utf-8")
    spec = {
        **_SPEC,
        "liberty": f"{liberty_dir_name}/cells.lib",
        "liberty_fallback": f"{liberty_dir_name}/cells.lib",
        "blackbox_verilog": ["bb.v"],
        "blackbox_liberty": [f"{liberty_dir_name}/macro.lib"],
    }
    side = _resolve_side(spec, str(request_dir), "gate")

    if '"' in liberty_dir_name:
        with pytest.raises(EquivError, match="request.gate.liberty"):
            validate_engine_paths(str(request_dir), {}, side)
        return

    lines = _side_prep_lines("gate", side, {})

    assert lines[:6] == [
        f"read_liberty -ignore_miss_func {liberty_dir / 'cells.lib'}",
        f"read_verilog -nowb {request_dir / 'gate.v'}",
        _STRIP_WHITEBOX,
        f"read_liberty -ignore_miss_func -ignore_redef {liberty_dir / 'cells.lib'}",
        f"read_verilog -lib -nowb {request_dir / 'bb.v'}",
        f"read_liberty -lib {liberty_dir / 'macro.lib'}",
    ]
