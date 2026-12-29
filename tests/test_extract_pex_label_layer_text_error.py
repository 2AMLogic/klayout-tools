"""``klt extract`` / ``klt pex`` / ``klt lvs``: a ``--label-layer`` role holding
control characters, as the ``--format text`` error line shows it (issue #10875).

The same defect ``test_extract_pex_deck_option_text_error`` covers for a
``--deck-option`` entry (issue #10859), on the other input a deck lookup
refuses: ``ExtractionDeck.with_label_layers`` composed its message with an
unknown role as given, and each site that re-raised it carried the deck name
alone. So an ESC in a role drove the terminal and a newline in it split the
line into one that read like a ``klt extract: ...`` line of klt's own. The
registry now retains the deck name and each unknown role positionally, as it
does a rejected option, and text escapes just those; the JSON envelope keeps
the message as composed.

Seven sites reach the refusal: the preflight's deck lookup (``klt extract``
with and without ``--pdk``, and ``klt pex`` -- a dry run, an ``--extract-only``
run and a full run), ``--check --rerun``, which reads the roles from a saved
report, and ``klt lvs``, which reads them from ``layout.label_layers``. The
KLayout supervisor pickles its error out of the worker and drops the
``__cause__`` chain, so the refusal rides on the ``LvsError`` itself. Netgen
keeps the live chain.

The layout is ``test_extract``'s synthetic sky130 inverter.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from functools import partial
from pathlib import Path
from typing import TypeVar, get_type_hints

import pytest

from helpers.extract_input_text_error import _extract_only, _outdir
from klayout_tools._deck_refusal import RegistryRefusal
from klayout_tools.decks import (
    InvalidDeckOptionError,
    InvalidLabelLayerError,
    get_extraction_deck,
)
from klayout_tools.extract import ExtractError
from klayout_tools.extract_preflight import preflight_layout
from klayout_tools.lvs import LvsError, run_lvs
from klayout_tools.lvs_supervisor import _carry_refusal
from klayout_tools.pex import PexError
from klayout_tools.pex_dry_run import run_pex_dry_run
from test_extract_output_path_text_error import _no_control_characters
from test_extract_pex_deck_option_text_error import _pdk_root
from test_extract_pex_input_text_error import (
    _HOSTILE,
    _SHOWN,
    _json_error,
    _Row,
    _stderr,
)
from test_extract_pex_input_text_error import gds as gds
from test_lvs import _label_layers_fixture, _label_layers_request, _write_report
from test_pex import _write_request, _write_schematic_dut, _write_testbench

#: The roles a sky130 deck does have, as its refusal's message lists them.
_AVAILABLE = "well, poly, metal0, metal1, metal2, metal3, metal4, metal5"


def _refused(roles: Mapping[str, tuple[int, int]]) -> str:
    """The deck registry's own message for the unknown roles ``roles`` names."""
    with pytest.raises(InvalidLabelLayerError) as raised:
        get_extraction_deck("sky130", label_layers=roles)
    return str(raised.value)


def _retained(refusal: BaseException | None) -> tuple[str, ...]:
    """The caller's strings ``refusal`` retained, which -- when there are any
    -- rebuild its message at their positions."""
    assert isinstance(refusal, InvalidLabelLayerError)
    assert isinstance(refusal, RegistryRefusal)
    if refusal.fields:
        assert refusal.prefix + "".join(
            value + suffix for value, suffix in refusal.fields
        ) == str(refusal)
    return tuple(value for value, _ in refusal.fields)


def _label_layer_args(name: str) -> list[str]:
    return ["--deck", "sky130", "--label-layer", f"{name}=67/20"]


def _extract_label_layer(
    tmp_path: Path, gds: str, name: str, *, pdk: str | None = None
) -> _Row:
    """``klt extract`` refuses the role before it reads the layout. With
    ``pdk`` the PDK resolution runs first, so ``--pdk`` resolves."""
    argv = ["extract", gds, *_label_layer_args(name), "-o", str(tmp_path / "out.spice")]
    if pdk is not None:
        argv += ["--pdk", pdk, "--pdk-root", _pdk_root(tmp_path, pdk)]
    return _Row(argv, _refused({name: (67, 20)}))


def _pex_request(tmp_path: Path) -> str:
    testbench = _write_testbench(
        tmp_path / "tb.spice", _write_schematic_dut(tmp_path / "dut.spice")
    )
    return str(_write_request(tmp_path / "req.json", testbench))


def _pex_dry_run_label_layer(
    tmp_path: Path, gds: str, name: str, *, pdk: str | None = None
) -> _Row:
    argv = ["pex", gds, _pex_request(tmp_path), "--dry-run", *_label_layer_args(name)]
    if pdk is not None:
        argv += ["--pdk", pdk, "--pdk-root", _pdk_root(tmp_path, pdk)]
    return _Row(argv, f"extraction failed: {_refused({name: (67, 20)})}")


def _pex_extract_only_label_layer(tmp_path: Path, gds: str, name: str) -> _Row:
    return _Row(
        _extract_only(["pex", gds, *_label_layer_args(name)], tmp_path),
        f"extraction failed: {_refused({name: (67, 20)})}",
    )


def _pex_label_layer(tmp_path: Path, gds: str, name: str) -> _Row:
    return _Row(
        [
            "pex",
            gds,
            _pex_request(tmp_path),
            *_label_layer_args(name),
            "--outdir",
            _outdir(tmp_path),
        ],
        f"extraction failed: {_refused({name: (67, 20)})}",
    )


def _lvs_request(
    tmp_path: Path, gds: str, names: list[str], *, engine: str = "klayout"
) -> str:
    """An LVS request whose ``layout.label_layers`` names ``names``."""
    (tmp_path / "ref.spice").write_text("* reference\n")
    request = tmp_path / "lvs.json"
    request.write_text(
        json.dumps(
            {
                "engine": engine,
                "layout": {
                    "file": gds,
                    "deck": "sky130",
                    "label_layers": {name: [67, 20] for name in names},
                },
                "reference": {"netlist": str(tmp_path / "ref.spice")},
            }
        )
    )
    return str(request)


def _lvs_label_layer(tmp_path: Path, gds: str, name: str, *, engine: str) -> _Row:
    request = _lvs_request(tmp_path, gds, [name], engine=engine)
    return _Row(["lvs", request], _refused({name: (67, 20)}))


#: Every failing command, by the ``--label-layer`` role it prints.
_ROWS: dict[str, Callable[[Path, str, str], _Row]] = {
    "extract-label-layer": _extract_label_layer,
    "extract-label-layer-pdk": partial(_extract_label_layer, pdk="sky130A"),
    "pex-dry-run-label-layer": _pex_dry_run_label_layer,
    "pex-dry-run-label-layer-pdk": partial(_pex_dry_run_label_layer, pdk="sky130A"),
    "pex-extract-only-label-layer": _pex_extract_only_label_layer,
    "pex-label-layer": _pex_label_layer,
    "lvs-label-layer": partial(_lvs_label_layer, engine="klayout"),
    "lvs-label-layer-netgen": partial(_lvs_label_layer, engine="netgen"),
}


@pytest.mark.parametrize("row", sorted(_ROWS))
def test_text_shows_the_role_escaped_on_one_line(row, gds, tmp_path, capsys):
    """The issue's reproducer. Before the fix the line carried the raw ESC
    and CR, and the raw newline started a second line reading ``klt extract:
    ok forged``."""
    case = _ROWS[row](tmp_path, gds, _HOSTILE)

    err = _stderr(case.argv, capsys)

    assert err == f"klt {case.argv[0]}: {case.message.replace(_HOSTILE, _SHOWN)}\n"
    assert _no_control_characters(err)


@pytest.mark.parametrize("row", sorted(_ROWS))
def test_json_keeps_the_message_verbatim(row, gds, tmp_path, capsys):
    """The envelope carries the message as composed, control characters and all."""
    case = _ROWS[row](tmp_path, gds, _HOSTILE)

    assert _json_error(case.argv, capsys) == {
        "command": case.argv[0],
        "message": case.message,
    }


@pytest.mark.parametrize("row", sorted(_ROWS))
def test_text_keeps_a_printable_role_as_spelled(row, gds, tmp_path, capsys):
    """A role with nothing to escape renders exactly the message the JSON
    envelope carries -- the pre-fix spelling."""
    case = _ROWS[row](tmp_path, gds, "plain")

    assert _stderr(case.argv, capsys) == f"klt {case.argv[0]}: {case.message}\n"
    assert _json_error(case.argv, capsys)["message"] == case.message


def test_rerun_shows_a_saved_label_layer_role_escaped_on_one_line(
    gds, tmp_path, capsys
):
    """A replay reads the roles from the saved report, not the command line."""
    report = tmp_path / "extract.json"
    report.write_text(
        json.dumps(
            {"file": gds, "deck": "sky130", "label_layers": {_HOSTILE: [67, 20]}}
        )
    )
    argv = ["extract", "--check", str(report), "--rerun"]
    message = _refused({_HOSTILE: (67, 20)})

    err = _stderr(argv, capsys)

    assert err == f"klt extract: {message.replace(_HOSTILE, _SHOWN)}\n"
    assert _no_control_characters(err)
    assert _json_error(argv, capsys) == {"command": "extract", "message": message}


def test_lvs_rerun_shows_a_saved_label_layer_role_escaped_on_one_line(tmp_path, capsys):
    """A replay reads the roles from the committed report's ``label_layers``
    echo: a role the report carries but the deck does not know is refused, and
    the line escapes it, through the same worker pickle as a fresh run."""
    (tmp_path / ".git").mkdir()  # a repo root, so the report records its inputs
    moved, reference = _label_layers_fixture(tmp_path)
    report = run_lvs(
        json.dumps(_label_layers_request(moved, reference, {"metal0": [67, 10]}))
    )
    report["label_layers"] = {_HOSTILE: [67, 10]}
    argv = ["lvs", "--check", _write_report(tmp_path / "lvs.json", report), "--rerun"]
    message = _refused({_HOSTILE: (67, 20)})

    err = _stderr(argv, capsys)

    assert err == f"klt lvs: {message.replace(_HOSTILE, _SHOWN)}\n"
    assert _no_control_characters(err)
    assert _json_error(argv, capsys) == {"command": "lvs", "message": message}


#: Two unknown roles as the CLI takes them, and as a text line shows them.
_ROLES = ("a\nx", "b\rC\nD")
_ROLES_SHOWN = r"a\nx, b\rC\nD"


def _several_roles_argv(command: str, gds: str, tmp_path: Path) -> list[str]:
    entries = [part for role in _ROLES for part in ("--label-layer", f"{role}=67/20")]
    if command == "extract":
        return ["extract", gds, "--deck", "sky130", *entries, "-o", str(tmp_path / "o")]
    if command == "pex":
        return _extract_only(["pex", gds, "--deck", "sky130", *entries], tmp_path)
    return ["lvs", _lvs_request(tmp_path, gds, list(_ROLES))]


@pytest.mark.parametrize("command", ["extract", "pex", "lvs"])
def test_each_of_several_unknown_roles_is_escaped(command, gds, tmp_path, capsys):
    """Two unknown roles in one run are each shown escaped, and the deck name
    and the available-role list around them read as before."""
    message = _refused(dict.fromkeys(_ROLES, (67, 20)))
    assert message == (
        f"deck 'sky130' has no label-layer role(s) named {', '.join(_ROLES)} "
        f"(available: {_AVAILABLE})"
    )
    if command == "pex":
        message = f"extraction failed: {message}"
    argv = _several_roles_argv(command, gds, tmp_path)

    err = _stderr(argv, capsys)

    assert err == f"klt {command}: {message.replace(', '.join(_ROLES), _ROLES_SHOWN)}\n"
    assert _no_control_characters(err)
    assert _json_error(argv, capsys)["message"] == message


def test_the_errors_name_the_deck_and_the_role_they_cite(gds, tmp_path):
    """The library's errors retain what their messages interpolate, at each
    site; ``str`` of each -- what a library caller and the JSON envelope read
    -- is as before, and the deck name is not ``carried`` beside the fields."""
    message = _refused({_HOSTILE: (67, 20)})
    with pytest.raises(ExtractError) as raised:
        preflight_layout(gds, "sky130", label_layers={_HOSTILE: (67, 20)})
    assert _retained(raised.value.__cause__) == ("sky130", _HOSTILE)
    assert not raised.value.carried
    assert str(raised.value) == message

    testbench = _write_testbench(
        tmp_path / "tb.spice", _write_schematic_dut(tmp_path / "dut.spice")
    )
    request = str(_write_request(tmp_path / "req.json", testbench))
    with pytest.raises(PexError) as raised:
        run_pex_dry_run(gds, [request], "sky130", label_layers={_HOSTILE: (67, 20)})
    assert str(raised.value) == f"extraction failed: {message}"
    assert _retained(raised.value.__cause__.__cause__) == ("sky130", _HOSTILE)

    with pytest.raises(LvsError) as raised:
        run_lvs(_lvs_request(tmp_path, gds, [_HOSTILE]), supervise=True)
    assert str(raised.value) == message
    # The supervisor's pickle dropped the chain; the refusal rides on the error.
    assert not isinstance(raised.value.__cause__, RegistryRefusal)
    assert _retained(raised.value.refusal) == ("sky130", _HOSTILE)


def test_a_refusal_without_a_deck_name_retains_the_role_alone():
    """``with_label_layers`` called directly, without ``deck_name``, says "this
    deck"; the role is still a retained field."""
    with pytest.raises(InvalidLabelLayerError) as raised:
        get_extraction_deck("sky130").with_label_layers({"nwell": (64, 10)})
    assert str(raised.value) == (
        f"this deck has no label-layer role(s) named nwell (available: {_AVAILABLE})"
    )
    assert raised.value.prefix == "this deck has no label-layer role(s) named "
    assert raised.value.fields == (("nwell", f" (available: {_AVAILABLE})"),)


def test_with_fields_is_typed_to_return_the_class_it_is_called_on():
    """A typed caller's ``InvalidDeckOptionError.with_fields(...)`` is an
    ``InvalidDeckOptionError`` to mypy, not the base (PR #11481)."""
    hints = get_type_hints(RegistryRefusal.with_fields)
    assert isinstance(hints["return"], TypeVar)


def test_a_malformed_value_retains_no_fields_and_keeps_the_deck_name_carried(gds):
    """The other refusal quotes through ``repr`` and retains nothing, so the
    ``ExtractError`` carries the deck name for the text line, as it did before."""
    with pytest.raises(ExtractError) as raised:
        preflight_layout(gds, "sky130", label_layers={"metal0": (67,)})  # type: ignore[dict-item]
    assert _retained(raised.value.__cause__) == ()
    assert raised.value.carried == ("sky130",)


def test_carry_refusal_leaves_an_error_without_one_alone():
    """An ``LvsError`` with no refusal in its chain keeps ``None``; an error of
    another type is not touched; one chaining a refusal two levels down, under
    the ``ExtractError`` that re-raised it, finds it."""
    plain = LvsError("bad request")
    _carry_refusal(plain)
    assert plain.refusal is None

    other = ValueError("x")
    _carry_refusal(other)
    assert not hasattr(other, "refusal")

    with pytest.raises(InvalidLabelLayerError) as refusal:
        get_extraction_deck("sky130", label_layers={"metal9": (67, 10)})
    chained = LvsError("x")
    chained.__cause__ = ExtractError("y")
    chained.__cause__.__cause__ = refusal.value
    _carry_refusal(chained)
    assert _retained(chained.refusal) == ("sky130", "metal9")

    # The base covers a rejected deck option too, so `klt lvs` escapes it as well.
    with pytest.raises(InvalidDeckOptionError) as refusal:
        get_extraction_deck("sky130", {_HOSTILE: "1"})
    option = LvsError("x")
    option.__cause__ = refusal.value
    _carry_refusal(option)
    assert isinstance(option.refusal, InvalidDeckOptionError)
    assert [value for value, _ in option.refusal.fields] == ["sky130", _HOSTILE]
