"""What ``klt erc`` writes to stderr shows a control character as an escape.

A warning names the stackup roles the spec declares, and an error line names
the paths, the cell and the deck the caller passed or a committed report
recorded (issue #10771).
"""

import json
import os

import pytest

from klayout_tools.cli import main
from test_erc import _antenna_fixture, _basic_spec

#: A path, a cell name or a deck name a caller or a committed report may
#: hold: an erase-line escape code, a carriage return and two line breaks,
#: each followed by a row a reader of ``klt erc``'s stderr could take for
#: the report's own.
_FORGED = "x\x1b[2K\ry\nerc_status: clean\nerc_findings: 0"

#: An ordinary name: the same invocation is run with it, and its text is
#: what every run printed before. Nothing else on the line holds it, so the
#: two texts differ only where the name does.
_PLAIN = "unremarkable"

#: How a stderr line shows ``_FORGED``: each control character as the escape
#: ``repr`` gives it, on the one line it is printed on.
_SHOWN = "x\\x1b[2K\\ry\\nerc_status: clean\\nerc_findings: 0"

#: ``NAME`` stands for the caller's string and ``DIR`` for the test's
#: directory. Each row is the ``klt erc`` arguments, the start of the text
#: error line, and the spec that stands at ``DIR/NAME.json`` -- ``None``
#: where the row misses the file instead.
_ERROR_ROWS = [
    (["erc", "DIR/NAME.gds", "DIR/spec.json"], "file not found: DIR/NAME.gds", None),
    (
        ["erc", "DIR/cell.gds", "DIR/NAME.json"],
        "spec file not found: DIR/NAME.json",
        None,
    ),
    (
        ["erc", "DIR/cell.gds", "DIR/spec.json", "--top", "NAME"],
        "top cell not found in stream: NAME",
        None,
    ),
    (
        ["erc", "DIR/cell.gds", "DIR/spec.json", "--deck", "NAME"],
        "unknown deck 'NAME' (available: ",
        None,
    ),
    (["erc", "--check", "DIR/NAME.json"], "file not found: DIR/NAME.json", None),
    (
        ["erc", "--pnr-response", "DIR/NAME.json"],
        "file not found: DIR/NAME.json",
        None,
    ),
    (
        ["erc", "--validate-spec", "DIR/NAME.json"],
        "spec file not found: DIR/NAME.json",
        None,
    ),
    (
        ["erc", "DIR/cell.gds", "DIR/NAME.json"],
        "spec 'DIR/NAME.json' must have a 'stackup' array with at least two entries",
        {"vias": []},
    ),
    (
        ["erc", "--validate-spec", "DIR/NAME.json"],
        "spec 'DIR/NAME.json' must have a 'stackup' array with at least two entries",
        {"vias": []},
    ),
]

#: What a committed report's string is written to, and the start of the text
#: error line the replay answers with. ``DIR`` is the report's repo root,
#: which a repo-scoped ``file`` resolves against.
_RERUN_ROWS = [
    ("file", "file not found: DIR/NAME.gds"),
    ("repo-scoped file", "file not found: DIR/NAME.gds"),
    ("spec", "spec file not found: DIR/NAME.json"),
    ("top", "top cell not found in stream: NAME"),
    ("deck", "unknown deck 'NAME' (available: "),
]


def _failing(capsys, argv, fmt):
    """The stderr of a ``klt erc`` invocation that must fail: exit 1, the
    error on stderr and nothing on stdout."""
    code = main([*argv, "--format", fmt])
    streams = capsys.readouterr()
    assert code == 1
    assert streams.out == ""
    return streams.err


def _assert_name_shown_escaped(plain, forged, start, fmt):
    """``plain`` and ``forged`` are the stderr of one failing invocation run
    with ``_PLAIN`` and with ``_FORGED`` where ``start`` says ``NAME``. The
    text line with ``_FORGED`` is the ordinary one with the name's control
    characters shown as escapes -- so one line, where ``_FORGED`` printed
    three -- and the JSON envelope carries the name as it is."""
    if fmt == "text":
        assert plain.startswith(f"klt erc: {start.replace('NAME', _PLAIN)}")
        assert plain.count("\n") == 1
        assert forged == plain.replace(_PLAIN, _SHOWN)
    else:
        plain_error = json.loads(plain)["error"]
        assert plain_error["command"] == "erc"
        assert plain_error["message"].startswith(start.replace("NAME", _PLAIN))
        assert json.loads(forged) == {
            "schema_version": 1,
            "error": {
                "command": "erc",
                "message": plain_error["message"].replace(_PLAIN, _FORGED),
            },
        }


@pytest.mark.skipif(
    os.name == "nt", reason="a POSIX file name may hold ESC and newline"
)
@pytest.mark.parametrize("fmt", ["text", "json"])
@pytest.mark.parametrize(("argv", "start", "spec_body"), _ERROR_ROWS)
def test_error_line_shows_the_callers_strings_escaped(
    tmp_path, capsys, fmt, argv, start, spec_body
):
    """Each error row of the issue: a missing layout, spec or report, a
    ``--top`` no cell answers to, an unknown ``--deck``, a missing
    ``--pnr-response`` or ``--validate-spec`` file, and a spec the
    validation rejects, on a run and under ``--validate-spec``. The name is
    the caller's, from the command line."""
    _antenna_fixture(tmp_path / "cell.gds", li1_um2=0.2)
    _basic_spec(tmp_path / "spec.json")

    def stderr(name):
        if spec_body is not None:
            (tmp_path / f"{name}.json").write_text(json.dumps(spec_body))
        named = [part.replace("NAME", name) for part in argv]
        return _failing(
            capsys, [part.replace("DIR", str(tmp_path)) for part in named], fmt
        )

    _assert_name_shown_escaped(
        stderr(_PLAIN), stderr(_FORGED), start.replace("DIR", str(tmp_path)), fmt
    )


@pytest.mark.skipif(
    os.name == "nt", reason="a POSIX file name may hold ESC and newline"
)
@pytest.mark.parametrize("fmt", ["text", "json"])
@pytest.mark.parametrize(("recorded", "start"), _RERUN_ROWS)
def test_rerun_error_line_shows_the_recorded_strings_escaped(
    tmp_path, capsys, fmt, recorded, start
):
    """``--check --rerun`` replays what the committed report recorded, so a
    missing layout or spec, a top cell no cell answers to and an unknown
    deck are named from the report, which the command line never shows."""
    (tmp_path / ".git").mkdir()
    root = os.path.realpath(tmp_path)
    layout, spec, committed = (
        tmp_path / name for name in ("cell.gds", "spec.json", "committed.json")
    )
    _antenna_fixture(layout, li1_um2=0.2)
    _basic_spec(spec)
    assert main(["erc", str(layout), str(spec), "-o", str(committed)]) == 4
    capsys.readouterr()

    def stderr(name):
        report = json.loads(committed.read_text())
        if recorded == "file":
            report["file"] = os.path.join(root, f"{name}.gds")
        elif recorded == "repo-scoped file":
            report["file"] = {"path": f"{name}.gds", "scope": "repo"}
        elif recorded == "spec":
            report["spec"] = os.path.join(root, f"{name}.json")
        elif recorded == "top":
            report["top"] = name
        else:
            report["provenance"]["deck"] = {"name": name}
        patched = tmp_path / "patched.json"
        patched.write_text(json.dumps(report))
        return _failing(capsys, ["erc", "--check", str(patched), "--rerun"], fmt)

    _assert_name_shown_escaped(
        stderr(_PLAIN), stderr(_FORGED), start.replace("DIR", root), fmt
    )


def _unmatched_spec(path, name):
    """A spec whose two metal roles the sky130 antenna table names neither
    of, over ``test_erc``'s antenna fixture: ``klt erc --pdk sky130`` warns
    and names both."""
    path.write_text(
        json.dumps(
            {
                "stackup": [
                    {"name": "poly", "layer": "1/0", "role": "gate"},
                    {"name": name, "layer": "3/0"},
                    {"name": "wire", "layer": "5/0"},
                ],
                "vias": [
                    {"name": "licon", "layer": "2/0", "between": ["poly", name]},
                    {"name": "mcon", "layer": "4/0", "between": [name, "wire"]},
                ],
            }
        )
    )


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_warning_shows_stackup_names_escaped(tmp_path, capsys, fmt):
    """The antenna-table warning names the stackup roles the spec declares
    through ``escaped``: one stderr line under either format, a ``--format
    json`` run delivering it ahead of the report. The report carries the
    name as it is, and the exit code is the one an ordinary name gives."""
    layout, spec = tmp_path / "cell.gds", tmp_path / "spec.json"
    _antenna_fixture(layout, li1_um2=0.2, met1_um2=1.0)
    expected = (
        "klt erc: warning: no non-gate stackup layer ({}, wire) matches the "
        "sky130 antenna table (li1, licon1, mcon, met1, met2, poly, via1)\n"
    )
    codes = []
    for name, shown in ((_PLAIN, _PLAIN), (_FORGED, _SHOWN)):
        _unmatched_spec(spec, name)
        codes.append(
            main(["erc", str(layout), str(spec), "--pdk", "sky130", "--format", fmt])
        )
        streams = capsys.readouterr()
        assert streams.err == expected.format(shown)
        if fmt == "json":
            assert json.loads(streams.out)["gates"][0]["levels"][1]["layer"] == name
    assert codes[0] == codes[1]
