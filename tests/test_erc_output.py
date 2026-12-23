"""ERC saves the existing report envelope alongside the requested stdout format."""

import gzip
import json
import os
import stat
from concurrent.futures import ThreadPoolExecutor

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from test_erc import _antenna_fixture, _basic_spec, _full_stack_spec
from test_erc_tap_class_coverage import _foreign, _foreign_only, _tie, _write


@pytest.mark.parametrize("suffix", [".json", ".json.gz"])
def test_saved_erc_report_matches_stdout_and_verifies(
    tmp_path, monkeypatch, capsys, suffix
):
    (tmp_path / ".git").mkdir(exist_ok=True)
    monkeypatch.chdir(tmp_path)
    _antenna_fixture(tmp_path / "cell.gds", li1_um2=0.2, met1_um2=1.0, met2_um2=1.0)
    _basic_spec(tmp_path / "spec.json")
    output = tmp_path / ("report" + suffix)
    args = ["erc", "cell.gds", "spec.json", "--pdk", "sky130", "--format", "json"]
    assert main([*args, "-o", str(output)]) == 0
    stdout = capsys.readouterr().out
    saved = output.read_bytes()
    if suffix.endswith(".gz"):
        saved = gzip.decompress(saved)
    assert saved == stdout.encode()
    assert saved.endswith(b"\n")
    data = json.loads(saved)
    assert data["file"] == {"path": "cell.gds", "scope": "repo"}
    assert data["spec"] == "spec.json"
    assert main(["erc", "--check", str(output), "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "match"


@pytest.mark.parametrize(
    ("with_pdk", "full_stack", "li1_area", "status", "exit_code"),
    [
        (True, True, 0.2, "clean_partial", 0),
        (True, False, 80.0, "violations", 3),
        (False, False, 0.2, "not_checked", 4),
    ],
)
def test_text_run_preserves_completed_verdict(
    tmp_path, capsys, with_pdk, full_stack, li1_area, status, exit_code
):
    layout, spec, output = (
        tmp_path / name for name in ("cell.gds", "spec.json", "result")
    )
    _antenna_fixture(layout, li1_um2=li1_area, met1_um2=1.0, met2_um2=1.0)
    (_full_stack_spec if full_stack else _basic_spec)(spec)
    args = ["erc", str(layout), str(spec), "--output", str(output)]
    if with_pdk:
        args.extend(["--pdk", "sky130"])
    assert main(args) == exit_code
    assert status in capsys.readouterr().out
    assert json.loads(output.read_bytes())["status"] == status


@pytest.mark.parametrize(
    "mode",
    [
        ["--check", "report"],
        ["--check", "report", "--rerun"],
        ["--validate-spec", "spec.json"],
        ["--pnr-response", "run.json"],
        ["missing.gds", "missing.json"],
    ],
)
def test_error_preserves_existing_erc_report(tmp_path, capsys, mode):
    output = tmp_path / "previous.json"
    output.write_bytes(b"previous report")
    assert main(["erc", *mode, "-o", str(output), "--format", "json"]) == 1
    streams = capsys.readouterr()
    assert streams.out == ""
    assert json.loads(streams.err)["error"]["command"] == "erc"
    if mode[0].startswith("--"):
        assert "--output" in streams.err
    assert output.read_bytes() == b"previous report"


def test_write_error_names_destination(tmp_path, capsys):
    layout, spec = tmp_path / "cell.gds", tmp_path / "spec.json"
    _antenna_fixture(layout, li1_um2=0.2)
    _basic_spec(spec)
    dest = tmp_path / "missing-parent" / "result"
    assert (
        main(["erc", str(layout), str(spec), "-o", str(dest), "--format", "json"]) == 1
    )
    output = capsys.readouterr()
    assert output.out == ""
    message = json.loads(output.err)["error"]["message"]
    assert str(dest) in message
    assert "No such file or directory" in message
    assert ".klt-" not in message


@pytest.mark.parametrize("suffix", [".json", ".json.gz"])
def test_write_error_in_read_only_dir_preserves_report(tmp_path, capsys, suffix):
    layout, spec = tmp_path / "cell.gds", tmp_path / "spec.json"
    _antenna_fixture(layout, li1_um2=0.2)
    _basic_spec(spec)
    report = tmp_path / "ro" / ("report" + suffix)
    report.parent.mkdir()
    report.write_bytes(b"previous report")
    report.parent.chmod(0o555)
    try:
        if os.access(report.parent, os.W_OK):
            pytest.skip("this account can create files in a read-only directory")
        assert (
            main(["erc", str(layout), str(spec), "-o", str(report), "--format", "json"])
            == 1
        )
    finally:
        report.parent.chmod(0o755)
    streams = capsys.readouterr()
    message = json.loads(streams.err)["error"]["message"]
    assert str(report) in message
    assert "Permission denied" in message
    assert ".klt-" not in message
    assert report.read_bytes() == b"previous report"
    assert not list(report.parent.glob(".klt-*.tmp"))


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires POSIX FIFOs")
@pytest.mark.parametrize("suffix", [".json", ".json.gz"])
def test_erc_output_streams_to_existing_fifo(tmp_path, capsys, suffix):
    layout, spec = tmp_path / "cell.gds", tmp_path / "spec.json"
    _antenna_fixture(layout, li1_um2=0.2)
    _basic_spec(spec)
    dest = tmp_path / ("report" + suffix)
    os.mkfifo(dest)
    original_inode = dest.stat().st_ino
    fd = os.open(dest, os.O_RDONLY | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as reader, ThreadPoolExecutor(max_workers=1) as pool:
        # Keep the read end alive until the CLI closes its writer, including
        # when the report exceeds the platform's FIFO buffer.
        with dest.open("wb"):
            os.set_blocking(fd, True)
            contents = pool.submit(reader.read)
            result = main(
                [
                    "erc",
                    str(layout),
                    str(spec),
                    "--pdk",
                    "sky130",
                    "-o",
                    str(dest),
                    "--format",
                    "json",
                ]
            )
        received = contents.result(timeout=5)
    assert result == 0
    if suffix.endswith(".gz"):
        received = gzip.decompress(received)
    assert received == capsys.readouterr().out.encode()
    assert json.loads(received)["status"] == "clean"
    assert stat.S_ISFIFO(dest.stat().st_mode)
    assert dest.stat().st_ino == original_inode
    assert not list(tmp_path.glob(".klt-*.tmp"))


@pytest.mark.parametrize(
    ("net", "exit_code", "finding_count"), [("VSS", 4, 0), ("VDD", 3, 1)]
)
def test_json_report_carries_the_tap_class_disclosure(
    tmp_path, capsys, net, exit_code, finding_count
):
    """Issue #10122: a checked tie resting on ``tap_is_dedicated`` whose well
    holds only a foreign-class tap is disclosed in ``klt erc --format json``
    whichever rail it declares, while the verdict and the exit code stay
    what the finding alone makes them."""
    gds, spec = _write(tmp_path, f"cli_{net}", _foreign_only(), [_tie(net)])
    args = ["erc", str(gds), str(spec), "--deck", "gf180mcu", "--format", "json"]

    assert main(args) == exit_code

    report = json.loads(capsys.readouterr().out)
    assert report["erc_coverage"]["tap_class_coverage"] == [_foreign()]
    assert report["erc_finding_count"] == finding_count


#: A top cell name read from a layout (issue #10801): two line breaks, each
#: followed by a row a reader of ``klt erc``'s stderr could take for the
#: report's own.
_HOSTILE_TOP = "x\nerc_status: clean\nerc_findings: 0"

#: How the text error line shows ``_HOSTILE_TOP``: each line break as the
#: escape ``repr`` gives it, on the one line it is printed on.
_HOSTILE_TOP_SHOWN = "x\\nerc_status: clean\\nerc_findings: 0"

#: Declares ``nets``, so a layout without a conductor is an error rather than
#: a measured empty footprint.
_NETS_SPEC = {
    "stackup": [
        {"name": "poly", "layer": "1/0", "role": "gate"},
        {"name": "li1", "layer": "3/0"},
    ],
    "vias": [{"name": "licon", "layer": "2/0", "between": ["poly", "li1"]}],
    "nets": [{"name": "VDD", "roles": ["li1"]}],
}


def _undrawn_top_cell_gds(path, name: str) -> None:
    """A GDS whose only top cell is ``name``, drawn on an undeclared layer
    only. KLayout's writer cleans a cell name on the way out, so the cell is
    written under a placeholder of the same byte length and ``name`` is
    patched into the file afterwards."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    placeholder = "Q" * len(name.encode())
    top = layout.create_cell(placeholder)
    top.shapes(layout.layer(99, 0)).insert(kdb.Box(0, 0, 1000, 1000))
    layout.write(str(path))
    data = path.read_bytes()
    assert data.count(placeholder.encode()) == 1
    path.write_bytes(data.replace(placeholder.encode(), name.encode()))
    reread = kdb.Layout()
    reread.read(str(path))
    assert reread.top_cell().name == name


def _no_circuit_stderr(tmp_path, capsys, name: str, fmt: str) -> str:
    """The stderr of ``klt erc`` over a layout whose top cell is ``name``:
    exit 1, the error on stderr and nothing on stdout."""
    layout, spec = tmp_path / "cell.gds", tmp_path / "spec.json"
    _undrawn_top_cell_gds(layout, name)
    spec.write_text(json.dumps(_NETS_SPEC))
    assert main(["erc", str(layout), str(spec), "--format", fmt]) == 1
    streams = capsys.readouterr()
    assert streams.out == ""
    return streams.err


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_no_circuit_error_shows_the_layout_top_cell_name_escaped(tmp_path, capsys, fmt):
    """Issue #10801: the top cell name is read from the layout, not from the
    command line. Under ``--format text`` the error stays one line, each
    line break in the name shown as an escape; an ordinary name prints as
    before, the JSON envelope holds the raw name, and the exit code is 1
    either way."""
    hostile = _no_circuit_stderr(tmp_path, capsys, _HOSTILE_TOP, fmt)
    if fmt == "text":
        assert hostile == (
            "klt erc: no circuit named "
            f"'{_HOSTILE_TOP_SHOWN}' in the extracted connectivity graph\n"
        )
        assert hostile.count("\n") == 1
    else:
        assert json.loads(hostile) == {
            "schema_version": 1,
            "error": {
                "command": "erc",
                "message": (
                    "no circuit named "
                    f"'{_HOSTILE_TOP}' in the extracted connectivity graph"
                ),
            },
        }
    assert _no_circuit_stderr(tmp_path, capsys, "TOP", fmt) == (
        "klt erc: no circuit named 'TOP' in the extracted connectivity graph\n"
        if fmt == "text"
        else json.dumps(
            {
                "schema_version": 1,
                "error": {
                    "command": "erc",
                    "message": (
                        "no circuit named 'TOP' in the extracted connectivity graph"
                    ),
                },
            },
            indent=2,
        )
        + "\n"
    )


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_connectivity_failure_shows_klayout_message_escaped(
    tmp_path, capsys, monkeypatch, fmt
):
    """The ``connectivity extraction failed`` error interpolates KLayout's
    own exception text (issue #10801). No layout is known to trigger the
    failure, so the exception is injected."""
    layout, spec = tmp_path / "cell.gds", tmp_path / "spec.json"
    _undrawn_top_cell_gds(layout, "TOP")
    spec.write_text(json.dumps(_NETS_SPEC))

    def fail(self):
        raise RuntimeError("x\nerc_status: clean")

    monkeypatch.setattr(kdb.LayoutToNetlist, "extract_netlist", fail)
    assert main(["erc", str(layout), str(spec), "--format", fmt]) == 1
    streams = capsys.readouterr()
    assert streams.out == ""
    if fmt == "text":
        assert (
            streams.err
            == "klt erc: connectivity extraction failed: x\\nerc_status: clean\n"
        )
    else:
        assert json.loads(streams.err) == {
            "schema_version": 1,
            "error": {
                "command": "erc",
                "message": "connectivity extraction failed: x\nerc_status: clean",
            },
        }
