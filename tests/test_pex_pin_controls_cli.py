"""The CLI surface of ``klt pex``'s pin-promotion controls (issue #9556):
``--top-cell-pins``, ``--def-pins``, ``--pin-source-cells``.

Three groups, none of which needs ngspice (the two runset-engine groups stub
the runset subprocess the way ``tests/test_pex_runset.py`` does):

- the flags parse with ``klt extract``'s own parsers and reach ``run_pex``;
- ``--dry-run`` validates and echoes them exactly as a real run would;
- the two runset-engine shapes, which cannot honour a control, refuse it by
  name before anything is extracted.

The library-level forwarding and ``extraction`` echo tests live in
``tests/test_pex_pin_controls.py`` (file-size ratchet), which also owns the
``composed_block`` fixture imported here.
"""

from __future__ import annotations

import json
import os

import pytest

from klayout_tools.cli import main
from klayout_tools.cli.parser import create_parser
from klayout_tools.pex import PexError, run_pex
from klayout_tools.pex_dry_run import run_pex_dry_run
from test_extract_runset import fake_klayout as fake_klayout
from test_pex import _install_two_call_fake_run_sim, _write_gds
from test_pex_dry_run import _REPORT_KEYS
from test_pex_multi_top import _make_two_top_resistor_layout, _two_top_request
from test_pex_pin_controls import _run
from test_pex_pin_controls import composed_block as composed_block
from test_pex_runset import _extract_only

#: The smallest routed DEF ``--def-pins`` accepts: a ``PINS`` section naming
#: one port.
_DEF_PINS = "DESIGN top ;\nPINS 1 ;\n    - clk + NET clk ;\nEND PINS\nEND DESIGN\n"

#: ``run_pex`` keyword -> the CLI flag each test names it by.
_PIN_CONTROLS = (
    ({"top_cell_pins_only": True}, "--top-cell-pins"),
    ({"def_pins": frozenset({"CLK"})}, "--def-pins"),
    ({"pin_source_cells": frozenset({"route"})}, "--pin-source-cells"),
)

_ECHO_FIELDS = {"top_cell_pins", "def_pins", "pin_source_cells"}


def _capture_run_pex(monkeypatch) -> dict:
    """Replace ``pex_cmd.run_pex`` with a recorder answering a minimal
    passing report; returns the keyword arguments it was called with."""
    import klayout_tools.cli.pex_cmd as pex_cmd

    captured: dict = {}

    def _fake_run_pex(*_args, **kwargs):
        captured.update(kwargs)
        return {"status": "pass", "delta": [], "testbenches": []}

    monkeypatch.setattr(pex_cmd, "run_pex", _fake_run_pex)
    return captured


# --------------------------------------------------------------------------- #
# The flags
# --------------------------------------------------------------------------- #


def test_cli_forwards_the_three_controls_to_run_pex(
    tmp_path, composed_block, monkeypatch
):
    """``--def-pins`` takes a DEF path and is parsed into the declared name
    set; ``--pin-source-cells`` takes a comma-separated cell list; both use
    the parsers ``klt extract`` uses."""
    captured = _capture_run_pex(monkeypatch)
    def_path = tmp_path / "routed.def"
    def_path.write_text(_DEF_PINS)

    exit_code = main(
        [
            "pex",
            *composed_block,
            "--deck",
            "sky130",
            "--top-cell-pins",
            "--def-pins",
            str(def_path),
            "--pin-source-cells",
            "route, other",
            "--format",
            "json",
        ]
    )

    assert exit_code == 0
    assert captured["top_cell_pins_only"] is True
    assert captured["def_pins"] == frozenset({"clk"})
    assert captured["pin_source_cells"] == frozenset({"route", "other"})


def test_cli_omitting_the_controls_passes_the_defaults(
    tmp_path, composed_block, monkeypatch
):
    """``False``/``None``/``None`` -- the exact ``run_pex`` call every site
    that predates issue #9556 makes."""
    captured = _capture_run_pex(monkeypatch)

    exit_code = main(["pex", *composed_block, "--deck", "sky130", "--format", "json"])

    assert exit_code == 0
    assert captured["top_cell_pins_only"] is False
    assert captured["def_pins"] is None
    assert captured["pin_source_cells"] is None


def test_cli_blank_pin_source_cells_is_a_clean_pex_error(
    tmp_path, composed_block, capsys
):
    """The same blank-token rejection ``klt extract`` makes, in this
    command's own error envelope (not a traceback): a blank list would
    otherwise silently demote every promoted pin."""
    exit_code = main(
        [
            "pex",
            *composed_block,
            "--deck",
            "sky130",
            "--pin-source-cells",
            " , ",
            "--format",
            "json",
        ]
    )

    assert exit_code == 1
    envelope = json.loads(capsys.readouterr().err)
    assert envelope["error"]["command"] == "pex"
    assert "--pin-source-cells" in envelope["error"]["message"]


def test_cli_def_pins_without_a_pins_section_is_a_clean_pex_error(
    tmp_path, composed_block, capsys
):
    """A ``--def-pins`` path with no parseable ``PINS`` section is refused
    rather than read as "declare no pins"."""
    def_path = tmp_path / "not-routed.def"
    def_path.write_text("DESIGN top ;\nEND DESIGN\n")

    exit_code = main(
        [
            "pex",
            *composed_block,
            "--deck",
            "sky130",
            "--def-pins",
            str(def_path),
            "--format",
            "json",
        ]
    )

    assert exit_code == 1
    envelope = json.loads(capsys.readouterr().err)
    assert envelope["error"]["command"] == "pex"
    assert "--def-pins" in envelope["error"]["message"]


def test_submit_request_stores_the_def_pins_path_absolute(tmp_path, monkeypatch):
    """A bare ``--attach`` rebuilds the run from another working directory,
    so the DEF path is recorded absolute like every other request path."""
    from klayout_tools.cli.pex_cmd import _submit_request

    monkeypatch.chdir(tmp_path)
    args = create_parser().parse_args(
        ["pex", "l.gds", "tb.json", "--deck", "sky130", "--def-pins", "routed/top.def"]
    )

    assert _submit_request(args)["def_pins"] == os.path.abspath("routed/top.def")


# --------------------------------------------------------------------------- #
# `--dry-run`: the same validation, and the same echo
# --------------------------------------------------------------------------- #


def test_cli_dry_run_echoes_the_controls(tmp_path, composed_block, capsys):
    def_path = tmp_path / "routed.def"
    def_path.write_text(_DEF_PINS)

    exit_code = main(
        [
            "pex",
            *composed_block,
            "--deck",
            "sky130",
            "--dry-run",
            "--top-cell-pins",
            "--def-pins",
            str(def_path),
            "--pin-source-cells",
            "route",
            "--format",
            "json",
        ]
    )

    assert exit_code == 0
    report = json.loads(capsys.readouterr().out)
    assert report["top_cell_pins"] is True
    assert report["def_pins"] == ["clk"]
    assert report["pin_source_cells"] == ["route"]


def test_dry_run_adds_exactly_the_echo_of_each_control(tmp_path, composed_block):
    """A dry run with none of the controls keeps exactly the report keys it
    had before issue #9556; each control adds its own echo and nothing else."""
    layout, request = composed_block
    plain = run_pex_dry_run(layout, [request], "sky130")
    assert set(plain) == _REPORT_KEYS

    echoes = (
        ({"top_cell_pins_only": True}, {"top_cell_pins": True}),
        ({"def_pins": frozenset({"clk"})}, {"def_pins": ["clk"]}),
        (
            {"pin_source_cells": frozenset({"route", "other"})},
            {"pin_source_cells": ["other", "route"]},
        ),
    )
    for kwargs, fields in echoes:
        report = run_pex_dry_run(layout, [request], "sky130", **kwargs)
        assert set(report) == _REPORT_KEYS | set(fields)
        assert {key: report[key] for key in fields} == fields


@pytest.mark.parametrize("flag", ["rename_declared_pins", "tie_declared_pins"])
def test_a_def_pin_set_alone_satisfies_the_declared_set_requirement(
    tmp_path, composed_block, monkeypatch, flag
):
    """``--rename-declared-pins``/``--tie-declared-pins`` need ``--pins`` *or*
    ``--def-pins``. With only the latter a dry run must agree with the real
    run and accept it -- reporting the same effective flag value back."""
    layout, request = composed_block
    controls = {"def_pins": frozenset({"CLK"}), flag: True}
    _install_two_call_fake_run_sim(monkeypatch)

    assert run_pex_dry_run(layout, [request], "sky130", **controls)["status"] == "valid"
    report, _netlist = _run(tmp_path, composed_block, "pex", **controls)

    assert report["extraction"][flag] is True


def test_dry_run_reports_the_finfet_refusal_the_real_run_reports(
    tmp_path, composed_block
):
    """A FinFET deck refuses all three controls by name. A dry run must give
    the real run's own refusal for them -- not wave the invocation through
    and leave the caller to pay for an extraction to learn of it."""
    layout, request = composed_block
    controls = {
        "top_cell_pins_only": True,
        "def_pins": frozenset({"CLK"}),
        "pin_source_cells": frozenset({"route"}),
    }

    with pytest.raises(PexError) as dry:
        run_pex_dry_run(layout, [request], "asap7", **controls)
    with pytest.raises(PexError) as real:
        run_pex(
            layout,
            [request],
            "asap7",
            output=str(tmp_path / "finfet.spice"),
            artifacts_dir=str(tmp_path / "art"),
            **controls,
        )

    assert str(dry.value) == str(real.value)
    for _kwargs, flag in _PIN_CONTROLS:
        assert flag in str(dry.value)


def test_multi_top_dry_run_echoes_the_controls(tmp_path):
    layout = _write_gds(_make_two_top_resistor_layout(), tmp_path / "two_tops.gds")
    request = _two_top_request(tmp_path)

    report = run_pex_dry_run(
        layout,
        [str(request)],
        "sky130",
        top=["RESA", "RESB"],
        top_cell_pins_only=True,
        def_pins=frozenset({"RA", "RB", "RC", "RD"}),
        pin_source_cells=frozenset({"RESA", "RESB"}),
    )

    assert set(report) == _REPORT_KEYS | _ECHO_FIELDS
    assert report["tops"] == [{"top": "RESA"}, {"top": "RESB"}]


# --------------------------------------------------------------------------- #
# Modes that cannot honour a control refuse it by name
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(("kwargs", "flag"), _PIN_CONTROLS)
def test_plain_runset_leg_refuses_each_control_by_name(
    tmp_path, fake_klayout, kwargs, flag
):
    """A plain runset leg is the PDK runset's own netlist; it has no curated
    pin promotion to steer. Refused through ``klt extract``'s own table,
    before the runset ever launches."""
    with pytest.raises(PexError, match=rf"cannot honour .*{flag}\b"):
        _extract_only(tmp_path, **kwargs)
    assert "cmd" not in fake_klayout


@pytest.mark.parametrize(("kwargs", "flag"), _PIN_CONTROLS)
def test_merged_route_refuses_each_control_by_name(
    tmp_path, fake_klayout, kwargs, flag
):
    """A merged leg's top ports are the runset's own, or the ``--pins`` set
    bound by geometric correspondence (issue #6606) -- a control applied to
    the curated side cannot reach them. The merged branch refuses by a
    hand-built dict, so a key missing there would be a flag silently
    dropped."""
    with pytest.raises(PexError, match=rf"cannot honour .*{flag}\b"):
        _extract_only(tmp_path, deck="sky130", **kwargs)
    # Refused before the runset leg launched, so before the curated one too.
    assert "cmd" not in fake_klayout


def test_merged_route_names_every_refused_control_at_once(tmp_path, fake_klayout):
    with pytest.raises(PexError) as excinfo:
        _extract_only(
            tmp_path,
            deck="sky130",
            top_cell_pins_only=True,
            def_pins=frozenset({"CLK"}),
            pin_source_cells=frozenset({"route"}),
        )

    message = str(excinfo.value)
    assert [flag for _kwargs, flag in _PIN_CONTROLS if flag in message] == [
        flag for _kwargs, flag in _PIN_CONTROLS
    ]
