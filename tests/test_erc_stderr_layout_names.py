"""A string ``klt erc`` read from a layout shows escaped on its error line.

A top cell name is whatever the stream holds, and KLayout's own message for a
failed extraction is not the command's to word (issue #10801). The strings a
caller passed or a report recorded are ``test_erc_stderr``'s.
"""

import json

import klayout.db as kdb
import pytest

from klayout_tools.cli import main

#: A top cell name read from a layout: two line breaks, each followed by a
#: row a reader of ``klt erc``'s stderr could take for the report's own.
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
def test_rerun_of_a_report_without_top_shows_the_layout_name_escaped(
    tmp_path, capsys, fmt
):
    """``--check --rerun`` over a report that records no ``top``: the cell
    name is picked from the layout, so it is in none of the recorded strings
    and reaches the error line only through the run's own error. The report
    is a committed one whose layout has since been rewritten."""
    (tmp_path / ".git").mkdir()
    layout, spec, committed = (
        tmp_path / name for name in ("cell.gds", "spec.json", "committed.json")
    )
    spec.write_text(json.dumps(_NETS_SPEC))
    committed.write_text(json.dumps({"file": str(layout), "spec": str(spec)}))
    _undrawn_top_cell_gds(layout, _HOSTILE_TOP)

    assert main(["erc", "--check", str(committed), "--rerun", "--format", fmt]) == 1

    streams = capsys.readouterr()
    assert streams.out == ""
    shown = _HOSTILE_TOP_SHOWN if fmt == "text" else _HOSTILE_TOP
    message = f"no circuit named '{shown}' in the extracted connectivity graph"
    if fmt == "text":
        assert streams.err == f"klt erc: {message}\n"
    else:
        assert json.loads(streams.err)["error"] == {
            "command": "erc",
            "message": message,
        }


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
