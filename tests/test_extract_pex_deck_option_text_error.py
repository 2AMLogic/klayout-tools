"""``klt extract`` / ``klt pex``: a ``--deck-option`` key or value holding
control characters, as the ``--format text`` error line shows it (issue
#10859).

The same defect ``test_extract_pex_input_text_error`` covers for the names
beside it (issue #10766), on the entry a deck refuses: the deck registry
composes the message with the key or the value as given, and each site that
re-raised it carried the deck name alone. So an ESC in a key or a value drove
the terminal and a newline in it split the line into one that read like a
``klt extract: ...`` line of klt's own. The registry identifies the rejected
fields in the diagnostic so text shows their control characters as escapes
and the JSON envelope keeps the message as composed.

Four sites refuse an entry, each behind a row: the preflight's deck lookup
(``klt extract`` without ``--pdk``, and a ``klt pex --dry-run``); the
model-binding lookup a ``--pdk`` resolves ahead of it; the RC table's
``parasitic_corner``, on ``klt extract --parasitics`` and on the dry run.

Two more paths reach the same refusals: ``--check --rerun``, which reads the
options from a saved report, and ``--backend batch``, where the runner's
diagnostic arrives as one string through its JSON envelope.

The layout is ``test_extract``'s synthetic sky130 inverter; a ``--pdk`` row
resolves a PDK install holding only the directory ``find_pdk`` probes.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from functools import partial
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.cli.output import emit_error
from klayout_tools.decks import (
    InvalidDeckOptionError,
    get_extraction_deck,
    get_parasitics_deck,
)
from klayout_tools.decks.parasitics import resolve_parasitic_corner
from klayout_tools.extract import ExtractError, run_extract
from klayout_tools.extract_pdk_resolve import resolve_pdk_and_model_bindings
from klayout_tools.extract_preflight import preflight_layout
from klayout_tools.pex import PexError
from klayout_tools.pex_dry_run import run_pex_dry_run
from test_extract_batch import _argv as _batch_argv
from test_extract_batch import _error as _batch_error
from test_extract_batch import _status
from test_extract_batch import fake as fake
from test_extract_batch import no_local_extract as no_local_extract
from test_extract_batch import repo as repo
from test_extract_pex_input_text_error import (
    _HOSTILE,
    _SHOWN,
    _deck_error,
    _json_error,
    _no_control_characters,
    _Row,
    _stderr,
)
from test_extract_pex_input_text_error import gds as gds
from test_pex import _write_request, _write_schematic_dut, _write_testbench


def _pdk_root(tmp_path: Path, variant: str) -> str:
    """A PDK install holding only the directory ``find_pdk`` probes, so
    ``--pdk`` resolves and the deck lookup that follows it runs."""
    (tmp_path / "pdk_install" / variant / "libs.tech").mkdir(parents=True)
    return str(tmp_path / "pdk_install")


def _refused(deck: str, options: dict[str, str]) -> str:
    """The message of the lookup that refuses ``options``: the RC table's for
    ``parasitic_corner``, which only it reads; the device deck's for the rest."""
    if "parasitic_corner" in options:
        with pytest.raises(InvalidDeckOptionError) as raised:
            resolve_parasitic_corner(deck, get_parasitics_deck(deck), options)
        return str(raised.value)
    with pytest.raises(InvalidDeckOptionError) as raised:
        get_extraction_deck(deck, options)
    return str(raised.value)


def _unknown_key(name: str) -> dict[str, str]:
    """A ``--deck-option`` key no device declares, holding ``name``."""
    return {name: "1"}


def _refused_value(option: str) -> Callable[[str], dict[str, str]]:
    """A declared ``--deck-option`` key whose value, ``name``, is refused."""

    def options(name: str) -> dict[str, str]:
        return {option: name}

    return options


def _deck_option_args(options: dict[str, str]) -> list[str]:
    return [
        part
        for key, value in options.items()
        for part in ("--deck-option", f"{key}={value}")
    ]


def _extract_deck_option(
    tmp_path: Path,
    gds: str,
    name: str,
    *,
    deck: str,
    options: Callable[[str], dict[str, str]],
    pdk: str | None = None,
    parasitics: bool = False,
) -> _Row:
    """``klt extract`` refuses a ``--deck-option`` entry before it reads the
    layout: the preflight's deck lookup, or with ``pdk`` the model-binding
    lookup that runs ahead of it. ``parasitics`` adds the RC table, the only
    reader of ``parasitic_corner``."""
    argv = ["extract", gds, "--deck", deck, *_deck_option_args(options(name))]
    if parasitics:
        argv.append("--parasitics")
    if pdk is not None:
        argv += ["--pdk", pdk, "--pdk-root", _pdk_root(tmp_path, pdk)]
    return _Row(
        [*argv, "-o", str(tmp_path / "out.spice")],
        _refused(deck, options(name)),
    )


def _pex_dry_run_deck_option(
    tmp_path: Path,
    gds: str,
    name: str,
    *,
    deck: str,
    options: Callable[[str], dict[str, str]],
) -> _Row:
    """``klt pex --dry-run`` runs the same lookups, and re-raises the
    extraction failure as a ``PexError`` the renderer reads through."""
    testbench = _write_testbench(
        tmp_path / "tb.spice", _write_schematic_dut(tmp_path / "dut.spice")
    )
    request = str(_write_request(tmp_path / "req.json", testbench))
    argv = ["pex", gds, request, "--dry-run", "--deck", deck]
    return _Row(
        [*argv, *_deck_option_args(options(name))],
        f"extraction failed: {_refused(deck, options(name))}",
    )


#: Every failing command, by the ``--deck-option`` entry it prints.
_ROWS: dict[str, Callable[[Path, str, str], _Row]] = {
    "extract-deck-option-key": partial(
        _extract_deck_option, deck="sky130", options=_unknown_key
    ),
    "extract-deck-option-key-pdk": partial(
        _extract_deck_option, deck="sky130", options=_unknown_key, pdk="sky130A"
    ),
    "extract-deck-option-value": partial(
        _extract_deck_option, deck="gf180mcu", options=_refused_value("poly_res")
    ),
    "extract-deck-option-value-pdk": partial(
        _extract_deck_option,
        deck="gf180mcu",
        options=_refused_value("poly_res"),
        pdk="gf180mcuD",
    ),
    "extract-mim-option": partial(
        _extract_deck_option, deck="gf180mcu", options=_refused_value("mim_option")
    ),
    "extract-mim-option-pdk": partial(
        _extract_deck_option,
        deck="gf180mcu",
        options=_refused_value("mim_option"),
        pdk="gf180mcuD",
    ),
    "extract-parasitic-corner": partial(
        _extract_deck_option,
        deck="gf180mcu",
        options=_refused_value("parasitic_corner"),
        parasitics=True,
    ),
    "extract-parasitic-corner-pdk": partial(
        _extract_deck_option,
        deck="gf180mcu",
        options=_refused_value("parasitic_corner"),
        pdk="gf180mcuD",
        parasitics=True,
    ),
    "pex-dry-run-deck-option-key": partial(
        _pex_dry_run_deck_option, deck="sky130", options=_unknown_key
    ),
    "pex-dry-run-parasitic-corner": partial(
        _pex_dry_run_deck_option,
        deck="gf180mcu",
        options=_refused_value("parasitic_corner"),
    ),
}


@pytest.mark.parametrize("row", sorted(_ROWS))
def test_text_shows_the_entry_escaped_on_one_line(row, gds, tmp_path, capsys):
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


def _saved_report(tmp_path: Path, gds: str, options: dict[str, object]) -> str:
    """A committed report recording ``options`` as its ``--deck-option`` set."""
    report = tmp_path / "extract.json"
    report.write_text(
        json.dumps(
            {
                "file": gds,
                "deck": "gf180mcu",
                "provenance": {"deck": {"options": options}},
            }
        )
    )
    return str(report)


@pytest.mark.parametrize(
    "options",
    [_unknown_key(_HOSTILE), {"mim_option": _HOSTILE}, {"poly_res": _HOSTILE}],
    ids=["key", "mim_option", "poly_res"],
)
def test_rerun_shows_a_saved_deck_option_escaped_on_one_line(
    options, gds, tmp_path, capsys
):
    """A replay reads the options from the saved report, not the command line."""
    report = _saved_report(tmp_path, gds, options)
    argv = ["extract", "--check", report, "--rerun"]
    message = _refused("gf180mcu", options)

    err = _stderr(argv, capsys)

    assert err == f"klt extract: {message.replace(_HOSTILE, _SHOWN)}\n"
    assert _no_control_characters(err)
    assert _json_error(argv, capsys) == {"command": "extract", "message": message}


def test_rerun_rejects_a_saved_numeric_deck_option_as_json(gds, tmp_path, capsys):
    report = _saved_report(tmp_path, gds, {"mim_option": 42})

    assert main(["extract", "--check", report, "--rerun", "--format", "json"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err) == {
        "schema_version": 1,
        "error": {
            "command": "extract",
            "message": "deck 'gf180mcu' option 'mim_option=42' is not one of "
            "this deck's declared values (available: B, A)",
        },
    }


@pytest.mark.parametrize("row", sorted(_ROWS))
def test_text_keeps_a_printable_entry_as_spelled(row, gds, tmp_path, capsys):
    """An entry with nothing to escape renders exactly the message the JSON
    envelope carries -- the pre-fix spelling."""
    case = _ROWS[row](tmp_path, gds, "plain")

    assert _stderr(case.argv, capsys) == f"klt {case.argv[0]}: {case.message}\n"
    assert _json_error(case.argv, capsys)["message"] == case.message


@pytest.mark.parametrize("command", ["extract", "pex"])
def test_repeated_options_escape_each_rejected_key(command, gds, tmp_path, capsys):
    options = {"a\nx": "a\nx, b\rC", "b\rC\nD": "1"}
    make_row = (
        _extract_deck_option if command == "extract" else _pex_dry_run_deck_option
    )
    case = make_row(tmp_path, gds, "", deck="sky130", options=lambda _: options)
    shown = case.message.replace("a\nx, b\rC\nD", r"a\nx, b\rC\nD")

    assert _stderr(case.argv, capsys) == f"klt {command}: {shown}\n"
    assert _json_error(case.argv, capsys)["message"] == case.message


@pytest.mark.parametrize("pdk", [None, "sky130A"])
def test_unused_option_cannot_change_unknown_deck_error(pdk, gds, tmp_path, capsys):
    deck = "bogus\nX\rY"
    argv = ["extract", gds, "--deck", deck, "-o", str(tmp_path / "out.spice")]
    if pdk is not None:
        argv += ["--pdk", pdk, "--pdk-root", _pdk_root(tmp_path, pdk)]
    with_option = [*argv, "--deck-option", "unused=unknown deck 'bogus\nX"]
    shown = _deck_error(deck).replace(deck, r"bogus\nX\rY")

    assert _stderr(argv, capsys) == f"klt extract: {shown}\n"
    assert _stderr(with_option, capsys) == f"klt extract: {shown}\n"
    assert _json_error(with_option, capsys)["message"] == _deck_error(deck)


@pytest.mark.parametrize(
    ("key", "value", "shown"),
    [
        ("a\u00ad\nklt extract: ok", "1", r"named a\xad\nklt extract: ok (available"),
        ("poly_res", "1k\u00ad\r\x1b[2K", r"'poly_res=1k\xad\r\x1b[2K' is not"),
    ],
    ids=["key", "value"],
)
def test_runner_refusal_of_a_deck_option_is_one_escaped_text_line(
    key, value, shown, repo, fake, no_local_extract, tmp_path, capsys
):
    """The runner's diagnostic reaches the client as a string in its JSON
    envelope, so the text line escapes it there (issue #10859)."""
    with pytest.raises(InvalidDeckOptionError) as refusal:
        get_extraction_deck("gf180mcu", {key: value})
    emit_error("extract", str(refusal.value), "json")  # the runner's stderr
    fake.statuses = [_status("failed", exit_code="1")]
    fake.outputs = {"stderr.log": capsys.readouterr().err}
    option = f"{key}={value}"
    argv = _batch_argv(repo, tmp_path / "o.spice", "--deck", "gf180mcu")
    argv += ["--deck-option", option]

    assert main(argv) == 1
    assert str(refusal.value) in _batch_error(capsys)["message"]

    assert main([*argv, "--format", "text"]) == 1
    err = capsys.readouterr().err
    assert shown in err
    assert err.splitlines() == [err.removesuffix("\n")]
    assert not {"\x1b", "\r", "\u00ad"} & set(err)
    assert no_local_extract == []


def _assert_fields(error: ExtractError, *expected: str) -> None:
    cause = error.__cause__
    assert isinstance(cause, InvalidDeckOptionError)
    assert tuple(value for value, _ in cause.fields) == expected
    assert not error.carried


def test_the_errors_name_the_deck_and_the_entry_they_cite(gds, tmp_path):
    """The library's errors name what their messages interpolate, at each of
    the four sites; ``str`` of each -- what a library caller and the JSON
    envelope read -- is as before."""
    with pytest.raises(ExtractError) as raised:
        preflight_layout(gds, "sky130", deck_options={_HOSTILE: "1"})
    _assert_fields(raised.value, "sky130", _HOSTILE)
    assert str(raised.value) == _refused("sky130", {_HOSTILE: "1"})

    with pytest.raises(ExtractError) as raised:
        preflight_layout(gds, "gf180mcu", deck_options={"poly_res": _HOSTILE})
    _assert_fields(raised.value, "gf180mcu", _HOSTILE)
    assert str(raised.value) == _refused("gf180mcu", {"poly_res": _HOSTILE})

    with pytest.raises(ExtractError) as raised:
        resolve_pdk_and_model_bindings(
            deck_name="sky130",
            deck_options={_HOSTILE: "1"},
            pdk_variant="sky130A",
            pdk_root=_pdk_root(tmp_path, "sky130A"),
            device_models=None,
        )
    _assert_fields(raised.value, "sky130", _HOSTILE)
    assert str(raised.value) == _refused("sky130", {_HOSTILE: "1"})

    with pytest.raises(ExtractError) as raised:
        run_extract(
            gds,
            "gf180mcu",
            output=str(tmp_path / "out.spice"),
            parasitics=True,
            deck_options={"parasitic_corner": _HOSTILE},
        )
    _assert_fields(raised.value, "gf180mcu", _HOSTILE)
    assert str(raised.value) == _refused("gf180mcu", {"parasitic_corner": _HOSTILE})


def test_the_pex_dry_run_error_names_the_entry_it_cites(gds, tmp_path):
    """A dry run wraps the extraction failure in a ``PexError`` of its own
    prose; the strings it cites are read off the error that one chains."""
    testbench = _write_testbench(
        tmp_path / "tb.spice", _write_schematic_dut(tmp_path / "dut.spice")
    )
    request = str(_write_request(tmp_path / "req.json", testbench))
    with pytest.raises(PexError) as raised:
        run_pex_dry_run(
            gds, [request], "gf180mcu", deck_options={"parasitic_corner": _HOSTILE}
        )
    assert str(raised.value) == (
        f"extraction failed: {_refused('gf180mcu', {'parasitic_corner': _HOSTILE})}"
    )

    cause = raised.value.__cause__
    assert isinstance(cause, ExtractError)
    _assert_fields(cause, "gf180mcu", _HOSTILE)


def test_the_rc_table_is_read_through_extract(monkeypatch):
    """``resolve_parasitics_deck`` reads the table off ``extract``'s own
    ``get_parasitics_deck`` -- the seam the tests that swap in a reduced table
    depend on, for the dry run as for the real run."""
    from klayout_tools import extract
    from klayout_tools.extract_preflight import resolve_parasitics_deck

    table = object()
    names: list[str] = []

    def get_parasitics_deck(name: str) -> object:
        names.append(name)
        return table

    monkeypatch.setattr(extract, "get_parasitics_deck", get_parasitics_deck)

    assert resolve_parasitics_deck("gf180mcu", None) is table
    assert names == ["gf180mcu"]
