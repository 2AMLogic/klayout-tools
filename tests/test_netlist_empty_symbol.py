"""``klt netlist`` refuses a symbol that loaded with no content (issue #10547).

xschem 3.4.7 writes a plausible "fresh" deck, exits, and prints nothing
usable when a symbol *generator* (``gen.sh(1)``) exits non-zero, cannot run
or names a missing interpreter, when a ``.sym`` is empty, and when a
subcircuit's ``.sch`` is missing. The deck is wrong in every case: a card
with no terminals, a dropped device, or an empty ``.subckt``.
:mod:`klayout_tools.netlist_symbol_content` decides it from the top sheet's
instances, the symbol files and xschem's full stderr.

Two layers, so CI without xschem still exercises the gate: the gate
functions on fixture files and decks, and ``run_netlist`` against
``test_netlist.py``'s stub-xschem contract (see its module docstring) for the
write / ``--check`` behaviour. The live cases on real xschem are in
``test_netlist_empty_symbol_live.py``.
"""

# ruff: noqa: F811  (fixtures imported from the sibling test module)

from __future__ import annotations

import stat
from pathlib import Path

import pytest

from klayout_tools.netlist import NetlistError, run_netlist
from klayout_tools.netlist_symbol_content import (
    EMPTY_SYMBOL_CODE,
    MISSING_SCHEMATIC_CODE,
    _instances,
    _library_dirs,
    _required,
    check_no_missing_schematic,
    check_symbol_content,
)
from test_netlist import (  # noqa: F401  (fixtures imported from the sibling module)
    _STUB_PREAMBLE,
    _write_stub,
    argv_log,
)

_HEADER = "v {xschem version=3.4.7 file_version=1.2}\nG {}\nK {}\nV {}\nS {}\nE {}\n"
_GOOD_SYM = (
    "v {xschem version=3.4.7 file_version=1.2}\nG {}\nK {type=nmos\n"
    'format="@name @pinlist @model L=@L W=@W m=@m"\n'
    'template="name=M1 model=nfet_03v3 L=0.5u W=2u m=1"}\nV {}\nS {}\nE {}\n'
    "B 5 17.5 -32.5 22.5 -27.5 {name=D dir=inout}\n"
    "B 5 -22.5 -2.5 -17.5 2.5 {name=G dir=in}\n"
    "B 5 17.5 27.5 22.5 32.5 {name=S dir=inout}\n"
    "B 5 17.5 -2.5 22.5 2.5 {name=B dir=in}\n"
)
_CHILD_SYM = (
    "v {xschem version=3.4.7 file_version=1.2}\nG {}\nK {type=subcircuit\n"
    'format="@name @pinlist @symname"\ntemplate="name=x1"}\nV {}\nS {}\nE {}\n'
    "B 5 -2.5 -2.5 2.5 2.5 {name=A dir=inout}\n"
)
_FMT = 'format="@name @pinlist @model L=@L W=@W m=@m"'
_INSTANCE = "C {{{sym}}} 0 0 0 0 {{name=M1 model=nfet_03v3 L=0.5u W=2u m=3{fmt}}}"
_GOOD_CARD = "M1 net1 net2 net3 net4 nfet_03v3 L=0.5u W=2u m=3"
_SHORT_CARD = "M1 nfet_03v3 L=0.5u W=2u m=3"
_EMPTY_DECK = ".subckt t\n.ends\n"
_LOAD_FAILURE = "load_schematic(): unable to open file: {path}, ffname={path}"

#: Writes the deck the test chose, and whatever it chose for stderr.
_STUB_DECK_WITH_STDERR = (
    _STUB_PREAMBLE
    + r"""
printf '%s\n' "$NETLIST_BODY" > "$out_dir/$stem.spice"
if [ -n "$NETLIST_STDERR" ]; then printf '%s\n' "$NETLIST_STDERR" >&2; fi
exit 1
"""
)


def _sheet(directory: Path, *instances: str, name: str = "top.sch") -> Path:
    path = directory / name
    path.write_text(_HEADER + "\n".join(instances) + "\n", encoding="utf-8")
    return path


def _executable(path: Path, text: str = "#!/bin/sh\nexit 1\n") -> Path:
    path.write_text(text, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def _refused(tmp_path: Path, deck: str, instance: str) -> NetlistError:
    with pytest.raises(NetlistError) as excinfo:
        check_symbol_content(str(_sheet(tmp_path, instance)), deck.encode())
    return excinfo.value


# --------------------------------------------------------------------------- #
# The gate on fixture files and decks
# --------------------------------------------------------------------------- #


def test_generator_card_without_terminals_is_refused(tmp_path):
    """``@pinlist`` expanded to nothing: the card is shorter than its format."""
    _executable(tmp_path / "gen_fail.sh")
    instance = _INSTANCE.format(sym="gen_fail.sh(1)", fmt=" " + _FMT)
    error = _refused(tmp_path, f".subckt t\n{_SHORT_CARD}\n.ends\n", instance)
    assert error.code == EMPTY_SYMBOL_CODE
    assert "instance M1 (symbol gen_fail.sh(1))" in str(error)
    assert "needs 6 fields but the card has 5" in str(error)
    assert error.details == {"instance": "M1", "symbol": "gen_fail.sh(1)"}


def test_generator_instance_without_format_is_refused_when_dropped(tmp_path):
    """The dropped device: the same two-line deck a ``title.sym``-only sheet gives."""
    _executable(tmp_path / "gen_fail.sh")
    instance = _INSTANCE.format(sym="gen_fail.sh(1)", fmt="")
    error = _refused(tmp_path, _EMPTY_DECK, instance)
    assert error.code == EMPTY_SYMBOL_CODE
    assert "instance M1 (symbol gen_fail.sh(1)) is missing from the netlist" in str(
        error
    )


def test_pin_placeholders_named_one_by_one_are_refused(tmp_path):
    _executable(tmp_path / "gen_fail.sh")
    instance = _INSTANCE.format(
        sym="gen_fail.sh(1)", fmt=' format="@name @@D @@G @@S @@B @model"'
    )
    error = _refused(tmp_path, "M1 nfet_03v3\n", instance)
    assert error.code == EMPTY_SYMBOL_CODE
    assert "needs 6 fields but the card has 2" in str(error)


@pytest.mark.parametrize(
    "content",
    ["", "  \n\n", "v {xschem version=3.4.7}\nG {}\nV {}\n"],
    ids=["empty", "blank", "header-only"],
)
@pytest.mark.parametrize("fmt", [" " + _FMT, ""], ids=["with-format", "no-format"])
def test_symbol_file_without_content_is_refused(tmp_path, content, fmt):
    (tmp_path / "empty.sym").write_text(content, encoding="utf-8")
    deck = _SHORT_CARD if fmt else _EMPTY_DECK
    error = _refused(tmp_path, deck, _INSTANCE.format(sym="empty.sym", fmt=fmt))
    assert error.code == EMPTY_SYMBOL_CODE
    assert str(tmp_path / "empty.sym") in str(error)
    assert "which has no content" in str(error)


def test_truncated_symbol_file_is_refused(tmp_path):
    (tmp_path / "cut.sym").write_text(_GOOD_SYM[:60], encoding="utf-8")
    error = _refused(tmp_path, _EMPTY_DECK, _INSTANCE.format(sym="cut.sym", fmt=""))
    assert error.code == EMPTY_SYMBOL_CODE


@pytest.mark.parametrize("stream", ["stderr", "stdout"])
def test_missing_child_schematic_is_refused_from_the_full_stream(stream):
    missing = "/design/child.sch"
    line = _LOAD_FAILURE.format(path=missing)
    padding = "noise\n" * 1000  # well past the 4096-byte diagnostics tail
    with pytest.raises(NetlistError) as excinfo:
        check_no_missing_schematic(
            padding + line if stream == "stdout" else "",
            padding + line if stream == "stderr" else "",
        )
    assert excinfo.value.code == MISSING_SCHEMATIC_CODE
    assert missing in str(excinfo.value)
    assert excinfo.value.details == {"schematic": missing}


def test_streams_without_a_load_failure_pass():
    check_no_missing_schematic("", "Error: undriven node: #net2\nsh: 1: g.sh: denied\n")


def test_unreadable_top_sheet_is_left_alone(tmp_path):
    check_symbol_content(str(tmp_path / "nowhere.sch"), _EMPTY_DECK.encode())


_CONTROLS = [
    pytest.param(
        _GOOD_SYM,
        "good.sym",
        _INSTANCE.format(sym="good.sym", fmt=" " + _FMT),
        _GOOD_CARD,
        id="good-sym",
    ),
    pytest.param(
        _GOOD_SYM,
        "good.sym",
        _INSTANCE.format(sym="good.sym", fmt=""),
        _GOOD_CARD,
        id="symbol-format",
    ),
    pytest.param(
        None,
        "gen_ok.sh(1)",
        _INSTANCE.format(sym="gen_ok.sh(1)", fmt=" " + _FMT),
        _GOOD_CARD,
        id="working-generator",
    ),
    pytest.param(
        "K {type=logo\nspice_ignore=true}\n",
        "title.sym",
        "C {title.sym} 0 0 0 0 {name=l1}",
        _EMPTY_DECK,
        id="logo-without-card",
    ),
    pytest.param(
        'G {type=netlist_commands\nformat="\n@value\n"}\n',
        "code.sym",
        'C {code.sym} 0 0 0 0 {name=s1 value=".param gain=7"}',
        ".subckt t\n.param gain=7\n.ends\n",
        id="legacy-g-attrs",
    ),
    pytest.param(
        "K {}\nL 4 0 0 10 0 {}\n",
        "deco.sym",
        "C {deco.sym} 0 0 0 0 {name=d1}",
        _EMPTY_DECK,
        id="present-but-empty-k",
    ),
    pytest.param(
        'K {type=logo\nformat="@name @value"}\n',
        "pinless.sym",
        "C {pinless.sym} 0 0 0 0 {name=p1 value=logo}",
        "p1 logo",
        id="pinless-format",
    ),
    pytest.param(
        None,
        "gen_fail.sh(1)",
        "C {gen_fail.sh(1)} 0 0 0 0 {name=M1 spice_ignore=true}",
        _EMPTY_DECK,
        id="generator-spice-ignored",
    ),
    pytest.param(
        None,
        "nowhere.sym",
        "C {nowhere.sym} 0 0 0 0 {name=M1}",
        _EMPTY_DECK,
        id="symbol-klt-cannot-find",
    ),
    pytest.param(None, "", "C {} 0 0 0 0 {name=M1}", _EMPTY_DECK, id="empty-reference"),
    pytest.param(
        None,
        "gen_fail.sh(1)",
        _INSTANCE.format(
            sym="gen_fail.sh(1)", fmt=' format="@name @pinlist tcleval([@L])"'
        ),
        _SHORT_CARD,
        id="tcleval-format",
    ),
    pytest.param(
        None,
        "gen_fail.sh(1)",
        _INSTANCE.format(sym="gen_fail.sh(1)", fmt=' format="@name @pinlist\n@model"'),
        "M1 nfet_03v3",
        id="multi-line-format",
    ),
    pytest.param(
        None,
        "gen_fail.sh(1)",
        _INSTANCE.format(sym="gen_fail.sh(1)", fmt=' format="* @name @pinlist"'),
        _EMPTY_DECK,
        id="comment-format",
    ),
    pytest.param(
        _CHILD_SYM,
        "child.sym",
        "C {child.sym} 0 0 0 0 {name=x1}",
        "x1 net1 child",
        id="subcircuit",
    ),
    pytest.param(
        "G {}\nB 5 -2.5 -2.5 2.5 2.5 {name=D dir=inout}\n",
        "pins.sym",
        _INSTANCE.format(sym="pins.sym", fmt=" " + _FMT),
        _GOOD_CARD,
        id="pins-without-attributes",
    ),
]


@pytest.mark.parametrize(("symbol", "ref", "instance", "deck"), _CONTROLS)
def test_controls_are_not_refused(tmp_path, symbol, ref, instance, deck):
    """A card-less symbol that declares itself, a format the comparison does
    not model, and a symbol that is not klt's to judge all pass."""
    if symbol is not None:
        (tmp_path / ref).write_text(
            "v {xschem version=3.4.7}\n" + symbol, encoding="utf-8"
        )
    if ref == "gen_ok.sh(1)":
        _executable(
            tmp_path / "gen_ok.sh", "#!/bin/sh\ncat <<'EOS'\n" + _GOOD_SYM + "EOS\n"
        )
    else:
        _executable(tmp_path / "gen_fail.sh")
    check_symbol_content(str(_sheet(tmp_path, instance)), deck.encode())


def test_symbol_is_looked_up_on_the_rc_library_path(tmp_path, monkeypatch):
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "empty.sym").write_text("", encoding="utf-8")
    (tmp_path / "rc").write_text(
        "set XSCHEM_LIBRARY_PATH {$env(ROOT)/lib:$env(MISSING)/x}\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("ROOT", str(tmp_path))
    monkeypatch.delenv("MISSING", raising=False)
    sheet = _sheet(tmp_path, _INSTANCE.format(sym="empty.sym", fmt=""))
    with pytest.raises(NetlistError) as excinfo:
        check_symbol_content(
            str(sheet), _EMPTY_DECK.encode(), rcfile=str(tmp_path / "rc")
        )
    assert excinfo.value.code == EMPTY_SYMBOL_CODE
    assert excinfo.value.details["symbol"] == "empty.sym"
    assert str(lib / "empty.sym") in str(excinfo.value)


def test_relative_rc_entries_and_symbol_path_are_searched(tmp_path, monkeypatch):
    (tmp_path / "rc").write_text('set XSCHEM_LIBRARY_PATH "rel"\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    sheet = str(tmp_path / "sub" / "top.sch")
    assert _library_dirs(str(tmp_path / "rc"), ["/extra"], sheet) == [
        str(tmp_path / "rel"),
        "/extra",
        str(tmp_path / "sub"),
        str(tmp_path),
    ]


def test_instances_parse_quotes_and_skip_other_elements():
    text = _HEADER + (
        "T {C {fake.sym} 0 0 0 0 {name=nope}}\nmore\n}\n"
        'C {devices/code.sym} 10 20 1 0 {name=s1 value="a b" spine=""}\n'
        "C {broken.sym}\n"
        "C {x.sym} 0 0 0 0 {\n"
    )
    assert _instances(text) == [
        ("devices/code.sym", {"name": "s1", "value": "a b", "spine": ""}),
        ("broken.sym", {}),
        ("x.sym", {}),
    ]


@pytest.mark.parametrize(
    ("tokens", "attrs", "expected"),
    [
        (
            ["@name", "@pinlist", "@model", "L=@L"],
            {"name": "M1", "model": "nfet", "L": "0.5u"},
            4,
        ),
        (["@name", "@pinlist", "@model", "L=@L"], {"name": "M1"}, 2),
        (["@name", "@#0:net_name", "@name@model"], {"name": "M1", "model": "nfet"}, 3),
        (["literal", "@name"], {"name": "M1"}, 2),
        (["@name", "tcleval([@L])"], {"name": "M1"}, None),
        (["@name", "@model[7:0]"], {"name": "M1"}, None),
    ],
)
def test_required_token_count(tokens, attrs, expected):
    assert _required(tokens, attrs) == expected


# --------------------------------------------------------------------------- #
# run_netlist against the stub xschem: nothing is written
# --------------------------------------------------------------------------- #


def _stub_run(
    tmp_path, monkeypatch, instance: str, deck: str, stderr: str = "", **kwargs
):
    monkeypatch.setenv("NETLIST_BODY", deck)
    monkeypatch.setenv("NETLIST_STDERR", stderr)
    binary = _write_stub(tmp_path, _STUB_DECK_WITH_STDERR)
    sheet = _sheet(tmp_path, instance)
    return sheet, dict(xschem_binary=binary, **kwargs)


def test_run_netlist_refuses_before_writing(tmp_path, argv_log, monkeypatch):
    _executable(tmp_path / "gen_fail.sh")
    instance = _INSTANCE.format(sym="gen_fail.sh(1)", fmt=" " + _FMT)
    sheet, kwargs = _stub_run(
        tmp_path, monkeypatch, instance, f".subckt top\n{_SHORT_CARD}\n.ends\n"
    )
    output = tmp_path / "top.spice"
    with pytest.raises(NetlistError) as excinfo:
        run_netlist(str(sheet), str(output), **kwargs)
    assert excinfo.value.code == EMPTY_SYMBOL_CODE
    assert not output.exists()


@pytest.mark.parametrize(
    ("instance", "deck", "stderr", "code"),
    [
        pytest.param(
            _INSTANCE.format(sym="gen_fail.sh(1)", fmt=" " + _FMT),
            f".subckt top\n{_SHORT_CARD}\n.ends\n",
            "",
            EMPTY_SYMBOL_CODE,
            id="card-without-terminals",
        ),
        pytest.param(
            "C {child.sym} 0 0 0 0 {name=x1}",
            ".subckt top\nx1 net1 child\n.ends\n",
            _LOAD_FAILURE.format(path="/design/child.sch"),
            MISSING_SCHEMATIC_CODE,
            id="missing-child",
        ),
    ],
)
def test_check_reports_the_error_and_leaves_the_file_alone(
    tmp_path, argv_log, monkeypatch, instance, deck, stderr, code
):
    """The wrong deck is already committed at the output path (what ``main``
    wrote): ``--check`` must not certify it as a ``match``."""
    _executable(tmp_path / "gen_fail.sh")
    (tmp_path / "child.sym").write_text(_CHILD_SYM, encoding="utf-8")
    sheet, kwargs = _stub_run(tmp_path, monkeypatch, instance, deck, stderr, block=True)
    output = tmp_path / "top.spice"
    output.write_bytes(deck.encode())
    before = output.read_bytes()
    with pytest.raises(NetlistError) as excinfo:
        run_netlist(str(sheet), str(output), check=True, **kwargs)
    assert excinfo.value.code == code
    assert output.read_bytes() == before
