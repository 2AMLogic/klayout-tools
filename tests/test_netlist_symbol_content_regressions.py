"""Real xschem regressions for empty loads, pinless devices and redirected children."""

from __future__ import annotations

import shlex
from pathlib import Path

import pytest

from klayout_tools.netlist import NetlistError, run_netlist
from test_netlist_empty_symbol import _CHILD_SYM, _FMT, _GOOD_SYM, _executable, _sheet
from test_netlist_stock_library import stock_library  # noqa: F401


@pytest.fixture
def design(tmp_path, stock_library):  # noqa: F811
    (tmp_path / "rc").write_text(
        f'set XSCHEM_LIBRARY_PATH "{tmp_path}:{stock_library}"\n'
    )
    (tmp_path / "child.sym").write_text(_CHILD_SYM)
    return tmp_path


def _generate(root: Path, *elements: str) -> str:
    sheet = _sheet(root, *elements)
    output = root / "top.spice"
    run_netlist(str(sheet), str(output), rcfile=str(root / "rc"), block=True)
    return output.read_text()


def _generator(root: Path, symbol: str) -> str:
    _executable(
        root / "gen.sh", "#!/bin/sh\ncat <<'END_SYMBOL'\n" + symbol + "\nEND_SYMBOL\n"
    )
    return "gen.sh(1)"


def _device(ref: str, attrs: str) -> str:
    return f"C {{{ref}}} 0 0 0 0 {{{attrs}}}"


@pytest.mark.parametrize("prefix", ["C", "R"])
def test_prefixed_card_and_same_name_in_child(design, prefix):
    # A wrapped sky130 capacitor/resistor has XC1/XR1 on top and C1/R1 below.
    name = prefix + "1"
    (design / "wrapped.sym").write_text(_GOOD_SYM.replace("@name", "@spiceprefix@name"))
    (design / "plain.sym").write_text('K {type=primitive format="@name 0 1"}\n')
    _sheet(design, _device("plain.sym", f"name={name}"), name="child.sch")
    deck = _generate(
        design,
        _device("wrapped.sym", f"name={name} spiceprefix=X"),
        _device("child.sym", "name=x1"),
    )
    assert f"X{name} " in deck and f"\n{name} 0 1" in deck


@pytest.mark.parametrize(
    ("symbol", "attrs", "expected"),
    [
        (
            _GOOD_SYM.replace("@name", "@spiceprefix@name"),
            "name=M1 spiceprefix=X",
            "XM1 ",
        ),
        (_GOOD_SYM, "name=M1[1:0]", "M1[0] "),
        ("K {type=logo}", "name=logo", ".subckt top"),
        ("K {type=label lab=wire}", "name=p1 lab=net", ".subckt top"),
        (
            'K {type=netlist_commands format="@value"}',
            'name=s1 value=".param gain=7"',
            ".param gain=7",
        ),
        (
            _GOOD_SYM.replace("type=nmos", "type=nmos spice_ignore=true"),
            "name=M1",
            ".subckt top",
        ),
        ('K {type=primitive format="@name @pinlist @symname"}', "name=A1", "A1 gen"),
    ],
    ids=[
        "spiceprefix",
        "bus",
        "logo",
        "label",
        "code",
        "ignored-symbol",
        "pinless-pinlist",
    ],
)
def test_loaded_generators(design, symbol, attrs, expected):
    assert expected in _generate(design, _device(_generator(design, symbol), attrs))


@pytest.mark.parametrize(
    ("symbol", "attrs"),
    [
        ("tcleval([format devices/title].sym)", "name=title"),
        ("empty.sym", "name=M1 spice_ignore=true"),
        ("empty.sym", "name=M1 spice_ignore=short"),
        ("empty.sym", "name=M1 spice_ignore=open"),
        ("empty.sym", "name=M1 spice_ignore=YES"),
        ("legacy.sym", "name=art"),
    ],
    ids=["tcleval", "ignored", "shorted", "open", "yes", "legacy-drawing"],
)
def test_cardless_instances(design, symbol, attrs):
    (design / "empty.sym").touch()
    (design / "legacy.sym").write_text(
        "G {}\nL 4 0 0 10 0 {}\nT {note} 0 0 0 0 1 1 {}\n"
    )
    assert ".subckt top" in _generate(design, _device(symbol, attrs))


def test_embedded_symbol_wins_over_empty_file(design):
    (design / "foo.sym").touch()
    deck = _generate(
        design, _device("foo.sym", "name=M1 embed=true"), "[", _GOOD_SYM, "]"
    )
    assert "M1 net1 net2 net3 net4" in deck


def test_empty_indirect_attribute(design):
    (design / "good.sym").write_text(_GOOD_SYM)
    deck = _generate(
        design,
        _device("good.sym", 'name=M1 format="@name @@D @model" model=@opt opt=""'),
    )
    assert "\nM1 net1\n" in deck


def test_wrapped_pin_list(design):
    pins = [f"P{i}" for i in range(60)]
    symbol = [
        'K {type=primitive format="@name '
        + " ".join("@@" + p for p in pins)
        + ' @symname"}'
    ]
    symbol.extend(
        f"B 5 {10 * i} 0 {10 * i + 2} 2 {{name={p} dir=inout}}"
        for i, p in enumerate(pins)
    )
    (design / "wide.sym").write_text("\n".join(symbol) + "\n")
    deck = _generate(design, _device("wide.sym", "name=x1"))
    assert "\nx1 net1 " in deck and "\n+" in deck and "net60 wide" in deck


@pytest.mark.parametrize("before", ["# bias {", "T {a { b} 0 0 0 0 1 1 {}"])
def test_drawing_or_comment_before_failed_generator(design, before):
    _executable(design / "gen.sh")
    with pytest.raises(NetlistError) as exc:
        _generate(design, before, _device("gen.sh(1)", "name=M1 " + _FMT))
    assert exc.value.code == "empty_symbol"


def test_child_device_cannot_mask_dropped_top_device(design):
    _executable(design / "gen.sh")
    (design / "good.sym").write_text(_GOOD_SYM)
    _sheet(design, _device("good.sym", "name=M1"), name="child.sch")
    with pytest.raises(NetlistError) as exc:
        _generate(
            design, _device("gen.sh(1)", "name=M1"), _device("child.sym", "name=x1")
        )
    assert exc.value.details == {"instance": "M1", "symbol": "gen.sh(1)"}


def test_probe_checks_the_symbol_used_for_export(design):
    # xschem reloads generators when restoring the top sheet after netlisting.
    # Fail the initial load only. A probe after -n would certify the dropped M1.
    stamp = shlex.quote(str(design / "ran"))
    good = design / "good.sym"
    good.write_text(_GOOD_SYM)
    _executable(
        design / "once.sh",
        f"#!/bin/sh\nif [ -e {stamp} ]; then cat {shlex.quote(str(good))}; "
        f"else touch {stamp}; exit 1; fi\n",
    )
    with pytest.raises(NetlistError) as exc:
        _generate(
            design, _device("once.sh(1)", 'name=M1 format="@name @pinlist\n@model"')
        )
    assert exc.value.code == "empty_symbol"


@pytest.mark.parametrize("redirect", ["other.sch", "gen.sh(1)"])
def test_valid_redirect_ignores_unused_default(design, redirect):
    child = _sheet(
        design, _device("devices/res.sym", "name=R1 value=1k"), name="other.sch"
    )
    _executable(design / "gen.sh", f"#!/bin/sh\ncat {shlex.quote(str(child))}\n")
    deck = _generate(design, _device("child.sym", f"name=x1 schematic={redirect}"))
    assert ".subckt child A\n.ends" in deck and "\nR1 " in deck


def test_ignored_missing_child_is_unused(design):
    deck = _generate(design, _device("child.sym", "name=x1 spice_ignore=true"))
    assert ".subckt child A\n.ends" in deck and "\nx1 " not in deck


@pytest.mark.parametrize("split", [False, True])
def test_missing_child_after_unterminated_rc_message(design, split):
    with (design / "rc").open("a") as f:
        f.write(f'set split_files {int(split)}\nputs -nonewline stderr "hello "\n')
    sheet = _sheet(design, _device("child.sym", "name=x1"))
    publish = design / "published"
    with pytest.raises(NetlistError) as exc:
        run_netlist(str(sheet), output_dir=str(publish), rcfile=str(design / "rc"))
    assert exc.value.code == "missing_schematic" and not publish.exists()
