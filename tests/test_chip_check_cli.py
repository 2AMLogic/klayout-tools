"""The ``klt chip check`` CLI surface (issue #11567).

The verb is a thin shell over :func:`klayout_tools.chip_check.
check_io_library`; these tests pin the CLI contract -- exit codes, the
envelope on the right stream, ``-o``, the shipped-name shortcut, the PDK
flags, MCP visibility -- on the fabricated ``gf180mcuD`` install of
``tests/test_io_library.py``. The engine's own behaviour is tested there.
"""

from __future__ import annotations

import json

import pytest

from helpers.io_library_fixtures import description, mini_library
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools import chip_check, mcp_tools
from klayout_tools.cli import main

pytestmark = pytest.mark.usefixtures("pdk_isolation")


@pytest.fixture()
def library(tmp_path):
    root, parts = mini_library(tmp_path / "pdk_install")
    document = tmp_path / "project" / "mini_io.json"
    document.parent.mkdir()
    document.write_text(json.dumps(description(root)))
    return document, root, parts


def _run(capsys, *argv):
    code = main(["chip", "check", *argv])
    return code, capsys.readouterr()


def test_group_without_a_stage_is_a_usage_error(capsys):
    assert main(["chip"]) == 2
    assert capsys.readouterr().err


def test_passing_library_exits_zero_with_the_library_envelope(library, capsys):
    path, root, _ = library
    code, out = _run(capsys, str(path), "--format", "json")
    assert code == 0
    report = json.loads(out.out)
    assert report == chip_check.check_io_library(str(path))
    assert report["status"] == "pass" and report["stage"] == "check"
    assert report["chip"] == "mini_io"
    assert report["schema_version"] == chip_check.CHIP_SCHEMA_VERSION
    assert report["provenance"]["pdk"]["name"] == "gf180mcuD"
    assert report["provenance"]["deck"] is None
    assert (
        report["provenance"]["input"]["content_hash"]
        == report["inputs"][0]["content_hash"]
    )
    assert root not in out.out  # no absolute path leaks into the envelope
    assert out.out.endswith("\n") and out.err == ""


def test_text_rendering(library, capsys):
    path, _, _ = library
    code, out = _run(capsys, str(path))
    assert code == 0
    assert "io_library: mini_io" in out.out
    assert "status: pass" in out.out
    assert (
        "mini__pad: signal_bidir, 75 x 350 um, 7 pins, "
        "pad_current 24 mA (liberty_drive_current)" in out.out
    )
    assert "mini__pwr: power, 75 x 350 um, 3 pins, pad_current -" in out.out


def test_output_directory_receives_the_envelope_byte_identical(
    library, capsys, tmp_path
):
    path, _, _ = library
    target = tmp_path / "reports" / "nested"
    code, out = _run(capsys, str(path), "--format", "json", "-o", str(target))
    assert code == 0
    written = (target / chip_check.REPORT_FILE_NAME).read_bytes()
    assert written == out.out.encode("utf-8")
    assert json.loads(written)["status"] == "pass"


def test_failing_library_exits_three_with_findings_on_stdout(library, capsys):
    path, _, _ = library
    data = json.loads(path.read_text())
    data["cells"].append(
        {"name": "mini__ghost", "role": "filler", "esd": {"structures": []}}
    )
    data["cells"][0]["core_terminals"].append("DVDD")
    path.write_text(json.dumps(data))
    code, out = _run(capsys, str(path), "--format", "json")
    assert code == 3
    report = json.loads(out.out)
    assert report["status"] == "fail"
    assert {f["code"] for f in report["findings"]} == {
        "chip.cell_lef_missing",
        "chip.cell_gds_missing",
        "chip.core_terminal_not_signal",
    }
    assert all(f["severity"] == "error" for f in report["findings"])
    assert [
        c["name"] for c in report["stage_result"]["checks"] if c["status"] == "fail"
    ] == ["lef_macro", "pad_access"]
    assert out.err == ""
    code, out = _run(capsys, str(path))
    assert code == 3 and "status: fail" in out.out
    assert (
        "ERROR chip.cell_lef_missing: cell 'mini__ghost' has no LEF macro "
        "[cell mini__ghost]" in out.out
    )


def test_unknown_document_is_an_application_error(capsys):
    code, out = _run(capsys, "no_such_library", "--format", "json")
    assert code == 1
    assert out.out == ""
    error = json.loads(out.err)["error"]
    assert error["command"] == "chip check"
    assert (
        error["message"]
        == "file not found: no_such_library; or the name of a shipped I/O "
        "library (gf180mcu_fd_io)"
    )


def test_shipped_name_resolves_the_packaged_description_but_needs_the_pdk(capsys):
    code, out = _run(capsys, "gf180mcu_fd_io", "--format", "json")
    assert code == 1 and out.out == ""
    message = json.loads(out.err)["error"]["message"]
    assert (
        "gf180mcuD" in message
    )  # the shipped description's own variant, not found under isolation


@pytest.mark.parametrize(
    "body, match",
    [
        ("{not json", "JSON"),
        ("[]", "JSON object"),
        ('{"schema": "klt.chip.request/1"}', "'schema' must be 'klt.io_library/1'"),
        (
            '{"schema": "klt.io_library/1", "name": "x", "die_outline_um": [0, 0, 1, 1]}',  # noqa: E501
            "unknown key",
        ),
    ],
)
def test_invalid_documents_are_application_errors(tmp_path, capsys, body, match):
    path = tmp_path / "bad.json"
    path.write_text(body)
    code, out = _run(capsys, str(path), "--format", "json")
    assert code == 1 and out.out == ""
    error = json.loads(out.err)["error"]
    assert error["command"] == "chip check" and match in error["message"]
    code, out = _run(capsys, str(path))
    assert code == 1 and out.out == "" and match in out.err


def test_pdk_flags_beat_the_description(library, capsys):
    path, root, _ = library
    data = json.loads(path.read_text())
    data["pdk"] = {"variant": "gf180mcuZ", "root": "nowhere"}
    path.write_text(json.dumps(data))
    code, _ = _run(capsys, str(path), "--format", "json")
    assert code == 1
    code, out = _run(
        capsys, str(path), "--format", "json", "--pdk", "gf180mcuD", "--pdk-root", root
    )
    assert code == 0 and json.loads(out.out)["status"] == "pass"


def test_bad_format_is_a_usage_error(library, capsys):
    path, _, _ = library
    with pytest.raises(SystemExit) as exc:
        main(["chip", "check", str(path), "--format", "yaml"])
    assert exc.value.code == 2


def test_unwritable_output_is_an_application_error(library, capsys, tmp_path):
    path, _, _ = library
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory")
    code, out = _run(capsys, str(path), "--format", "json", "-o", str(blocker / "sub"))
    assert code == 1 and out.out == ""
    assert "cannot write" in json.loads(out.err)["error"]["message"]


def test_mcp_exposes_the_stage_as_one_tool():
    tools = {tool.name: tool for tool in mcp_tools.derive_tools()}
    tool = tools["klt_chip_check"]
    assert tool.verb_path == ("chip", "check")
    assert tool.json_supported
    assert set(tool.input_schema["properties"]) == {
        "document",
        "pdk",
        "pdk_root",
        "output",
    }
    assert tool.input_schema["required"] == ["document"]
    assert (
        "https://github.com/2AMLogic/klayout-tools/blob/main/docs/cli/chip.md"
        in tool.description
    )
    # One tool per shipped stage, none for a stage that has not shipped.
    assert {name for name in tools if name.startswith("klt_chip_")} == {
        "klt_chip_check",
        "klt_chip_ring",
    }
    ring = tools["klt_chip_ring"]
    assert ring.verb_path == ("chip", "ring")
    assert ring.json_supported
    assert set(ring.input_schema["properties"]) == {
        "request",
        "pdk",
        "pdk_root",
        "output",
    }
    assert ring.input_schema["required"] == ["request"]
