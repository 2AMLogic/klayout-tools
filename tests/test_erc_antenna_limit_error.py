"""The unknown ``antenna_limits[].layer`` error lists the spec's own stackup
names, each control character as an escape on the one stderr line (issue
#10784).

The message names every ``stackup[].name`` the spec declared. Printed as
they were, a line break in one of them started a new stderr line, so a spec
could add an ``erc_status: clean`` row beside the real error.
"""

import json

import pytest

from klayout_tools.cli import main
from klayout_tools.erc import ErcError, run_erc, validate_erc_spec
from test_erc import _antenna_fixture, _basic_spec

#: A ``stackup[].name`` a spec may hold: an erase-line escape code, a
#: carriage return and two line breaks, each followed by a row a reader of
#: the error line could take for a report's own.
_FORGED = "x\x1b[2K\ry\nerc_status: clean\nerc_findings: 0"

#: How the text error line shows ``_FORGED``: each control character as the
#: escape ``repr`` gives it.
_SHOWN = "x\\x1b[2K\\ry\\nerc_status: clean\\nerc_findings: 0"

#: The ordinary last stackup entry of the basic spec, and the ordinary
#: ``antenna_limits[0].layer`` that names none: what every run printed
#: before, and what the error shows through ``repr()``.
_PLAIN_NAME = "met2"
_PLAIN_LAYER = "bogus"

#: An ``antenna_limits[0].layer`` holding an escape code, and how the
#: message shows it: ``repr()``, which escapes a control character itself.
_LAYER = "bo\x1b[2Kgus"
_SHOWN_LAYER = "'bo\\x1b[2Kgus'"

#: The invocations that reach the validator: a run on a layout, and
#: ``--validate-spec``, which reads the spec alone.
_MODES = ["run", "--validate-spec"]


def _spec(path, last_name, layer):
    """A basic spec whose last stackup entry is named ``last_name`` --
    ``met2``, the upper end of ``via1`` -- and whose ``antenna_limits[0]``
    names ``layer``. Its path, as the error line shows it."""
    _basic_spec(path)
    spec = json.loads(path.read_text())
    spec["stackup"][3]["name"] = last_name
    spec["vias"][2]["between"] = ["met1", last_name]
    spec["antenna_limits"] = [
        {"layer": layer, "max_ratio": 100.0, "source": "vendor manual"}
    ]
    path.write_text(json.dumps(spec))
    return str(path)


def _argv(mode, layout, spec, fmt):
    """``klt erc`` arguments for ``mode``: the spec alone, or after a layout."""
    if mode == "--validate-spec":
        target = [mode, spec]
    else:
        target = [str(layout), spec]
    return ["erc", *target, "--format", fmt]


def _stderr(capsys, argv):
    """The stderr of a ``klt erc`` invocation that must fail: exit 1, and
    nothing on stdout."""
    code = main(argv)
    streams = capsys.readouterr()
    assert code == 1
    assert streams.out == ""
    return streams.err


def _message(spec, name, layer):
    """``error.message`` with the last stackup entry as ``name`` and the
    rejected value shown as ``layer``."""
    return (
        f"spec '{spec}': antenna_limits[0].layer {layer} is not a stackup "
        f"name (known: poly, li1, met1, {name})"
    )


def _text(spec, name, layer):
    """The text error line for ``_message``."""
    return f"klt erc: {_message(spec, name, layer)}\n"


@pytest.mark.parametrize("fmt", ["text", "json"])
@pytest.mark.parametrize("mode", _MODES)
def test_unknown_layer_error_stays_one_line_with_names_escaped(
    tmp_path, capsys, mode, fmt
):
    """The error for an unknown layer lists the stackup names. In text each
    control character in a listed name shows as one escape on the one line
    the error is printed on, and the rejected value keeps the form ``repr()``
    gives it; the JSON message holds the names as the spec does."""
    layout = tmp_path / "cell.gds"
    _antenna_fixture(layout, li1_um2=0.2)
    plain = _spec(tmp_path / "plain.json", _PLAIN_NAME, _PLAIN_LAYER)
    forged = _spec(tmp_path / "forged.json", _FORGED, _LAYER)

    plain_err = _stderr(capsys, _argv(mode, layout, plain, fmt))
    forged_err = _stderr(capsys, _argv(mode, layout, forged, fmt))

    if fmt == "text":
        assert plain_err == _text(plain, _PLAIN_NAME, repr(_PLAIN_LAYER))
        assert forged_err == _text(forged, _SHOWN, _SHOWN_LAYER)
        assert forged_err.count("\n") == 1
        for control, escape in (("\x1b", "\\x1b"), ("\r", "\\r"), ("\n", "\\n")):
            assert forged_err.count(escape) == (_FORGED + _LAYER).count(control)
    else:
        assert json.loads(plain_err) == {
            "schema_version": 1,
            "error": {
                "command": "erc",
                "message": _message(plain, _PLAIN_NAME, "'bogus'"),
            },
        }
        assert json.loads(forged_err) == {
            "schema_version": 1,
            "error": {
                "command": "erc",
                "message": _message(forged, _FORGED, _SHOWN_LAYER),
            },
        }


@pytest.mark.parametrize(
    "validate",
    [
        lambda layout, spec: run_erc(layout, spec),
        lambda layout, spec: validate_erc_spec(spec),
    ],
    ids=["run_erc", "validate_erc_spec"],
)
def test_validation_error_carries_the_listed_names(tmp_path, validate):
    """A library caller gets the message as composed, and the error names
    the stackup entries it lists for the text error line."""
    layout = tmp_path / "cell.gds"
    _antenna_fixture(layout, li1_um2=0.2)
    forged = _spec(tmp_path / "spec.json", _FORGED, _LAYER)

    with pytest.raises(ErcError) as excinfo:
        validate(str(layout), forged)

    assert str(excinfo.value) == _message(forged, _FORGED, _SHOWN_LAYER)
    assert tuple(excinfo.value.carried) == ("poly", "li1", "met1", _FORGED)


def test_every_listed_name_is_shown_escaped_when_one_holds_another(tmp_path, capsys):
    """One hostile name that begins with another is escaped whole: the
    shorter one is not fitted first, which would leave the longer one's line
    breaks as they were."""
    short = "x\x1b[2K\r\x7f\x9b"
    long = short + "y\nerc_status: clean\nerc_findings: 0"
    spec = tmp_path / "spec.json"
    _basic_spec(spec)
    body = json.loads(spec.read_text())
    body["stackup"][1]["name"] = short
    body["stackup"][3]["name"] = long
    body["vias"][0]["between"] = ["poly", short]
    body["vias"][1]["between"] = [short, "met1"]
    body["vias"][2]["between"] = ["met1", long]
    body["antenna_limits"] = [
        {"layer": _PLAIN_LAYER, "max_ratio": 100.0, "source": "vendor manual"}
    ]
    spec.write_text(json.dumps(body))

    err = _stderr(capsys, ["erc", "--validate-spec", str(spec)])

    assert err == (
        f"klt erc: spec '{spec}': antenna_limits[0].layer 'bogus' is not a stackup "
        "name (known: poly, x\\x1b[2K\\r\\x7f\\x9b, met1, "
        "x\\x1b[2K\\r\\x7f\\x9by\\nerc_status: clean\\nerc_findings: 0)\n"
    )


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_rerun_shows_the_names_escaped(tmp_path, capsys, monkeypatch, fmt):
    """``--check --rerun`` reads the spec a committed report named. Changed
    since to one whose limit names no stackup entry, the error it fails with
    is the same line."""
    (tmp_path / ".git").mkdir()
    monkeypatch.chdir(tmp_path)
    _antenna_fixture(tmp_path / "cell.gds", li1_um2=0.2, met1_um2=1.0, met2_um2=1.0)
    spec = tmp_path / "spec.json"
    _spec(spec, _PLAIN_NAME, "met1")
    report = tmp_path / "report.json"
    assert main(["erc", "cell.gds", "spec.json", "-o", str(report)]) == 0
    capsys.readouterr()
    _spec(spec, _FORGED, _LAYER)

    err = _stderr(capsys, ["erc", "--check", str(report), "--rerun", "--format", fmt])

    if fmt == "text":
        assert err == _text("spec.json", _SHOWN, _SHOWN_LAYER)
    else:
        assert json.loads(err) == {
            "schema_version": 1,
            "error": {
                "command": "erc",
                "message": _message("spec.json", _FORGED, _SHOWN_LAYER),
            },
        }
