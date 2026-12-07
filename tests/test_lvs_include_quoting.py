"""Issues #4605/#9313: ``.include`` paths are made absolute and quoted before
reading, so a scratch copy of the reference still finds the included files."""

from __future__ import annotations

import pytest

from klayout_tools.lvs import read_reference_netlist
from klayout_tools.lvs_source_cards import quote_includes_for_read
from klayout_tools.netlist_normalize import quote_spice_includes

CELL = ".subckt foo a b\nR1 a b 1k\n.ends\n"

PARENT_RELATIVE = [
    "'../../pdk/devices.spice'",
    '"../../pdk/devices.spice"',
    "../../pdk/devices.spice",
]


def _circuit_names(netlist) -> set[str]:
    return {c.name for c in netlist.each_circuit()}


def test_quote_helper_rewrites_only_unquoted():
    text = (
        ".INCLUDE /x-y/c.spice\n.inc rel.sp\n"
        ".include '/q-r/c.sp'\n.include \"/d-e/c.sp\"\n"
    )
    out = quote_spice_includes(text, "/base-dir")
    assert out.splitlines() == [
        ".INCLUDE '/x-y/c.spice'",
        ".inc '/base-dir/rel.sp'",
        ".include '/q-r/c.sp'",
        '.include "/d-e/c.sp"',
    ]


def test_quote_helper_resolves_quoted_relative_targets_when_enabled():
    text = (
        ".INCLUDE '../../pdk/a-b.spice'\n"
        '.inc "../lib dir/c d.spice"\n'
        ".include '/q-r/c.sp'\n.include \"/d-e/c.sp\"\n"
        ".include '~/pdk/e.spice'\n"
        ".include rel.sp\n"
        ".include '../it\\'s.spice'\n"
    )
    out = quote_spice_includes(text, "/repo/blocks/block", resolve_quoted=True)
    assert out.splitlines() == [
        ".INCLUDE '/repo/pdk/a-b.spice'",
        '.inc "/repo/blocks/lib dir/c d.spice"',
        ".include '/q-r/c.sp'",
        '.include "/d-e/c.sp"',
        ".include '~/pdk/e.spice'",
        ".include '/repo/blocks/block/rel.sp'",
        ".include '/repo/blocks/it\\'s.spice'",
    ]


def test_quote_helper_unchanged_returns_same_object():
    text = ".subckt t a\n.ends\n"
    assert quote_spice_includes(text, "/b") is text


def test_quote_helper_only_absolute_quoted_returns_same_object():
    text = ".include '/q-r/c.sp'\n.inc \"/d-e/c.sp\"\n"
    assert quote_spice_includes(text, "/b", resolve_quoted=True) is text


def test_plain_form_leaves_quoted_includes_untouched(tmp_path):
    path = str(tmp_path / "ref.spice")
    text = ".include '../../pdk/devices.spice'\n.subckt t a b\n.ends\n"
    assert quote_includes_for_read(text, path, "plain-element") == (text, path, None)


def test_subckt_call_form_resolves_quoted_includes_in_place(tmp_path):
    path = str(tmp_path / "blocks" / "block" / "ref.spice")
    text = ".include '../../pdk/devices.spice'\n.subckt t a b\n.ends\n"
    out, read_path, tmp_file = quote_includes_for_read(text, path, "subckt-call")
    assert out == f".include '{tmp_path}/pdk/devices.spice'\n.subckt t a b\n.ends\n"
    assert (read_path, tmp_file) == (path, None)


def test_default_form_hyphenated_absolute_include(tmp_path):
    inc_dir = tmp_path / "a-b"
    inc_dir.mkdir()
    (inc_dir / "c.spice").write_text(CELL)
    ref = tmp_path / "ref.spice"
    original = f".include {inc_dir / 'c.spice'}\n.subckt t a b\nX1 a b foo\n.ends\n"
    ref.write_text(original)
    netlist = read_reference_netlist(str(ref))
    assert {"FOO", "T"} <= {n.upper() for n in _circuit_names(netlist)}
    assert ref.read_text() == original


@pytest.mark.parametrize("form", ["plain-element", "subckt-call"])
def test_relative_include_resolves_against_reference_dir(tmp_path, form):
    d = tmp_path / "my-dir"
    d.mkdir()
    (d / "c.spice").write_text(CELL)
    ref = d / "ref.spice"
    ref.write_text(".include c.spice\n.subckt t a b\nX1 a b foo\n.ends\n")
    netlist = read_reference_netlist(str(ref), form=form)
    assert "FOO" in {n.upper() for n in _circuit_names(netlist)}


@pytest.mark.parametrize("spelling", PARENT_RELATIVE)
def test_subckt_call_parent_relative_include_resolves_from_reference_dir(
    tmp_path, spelling
):
    block = tmp_path / "blocks" / "block"
    block.mkdir(parents=True)
    (tmp_path / "pdk").mkdir()
    (tmp_path / "pdk" / "devices.spice").write_text(
        ".subckt zz_dev_9313 a b c\nR1 a b 1k\n.ends\n"
    )
    ref = block / "ref.spice"
    original = (
        f".include {spelling}\n.subckt block a b c\nX1 a b c zz_dev_9313\n.ends\n"
    )
    ref.write_text(original)
    netlist = read_reference_netlist(str(ref), form="subckt-call", deck="sky130")
    assert {"BLOCK", "ZZ_DEV_9313"} <= {n.upper() for n in _circuit_names(netlist)}
    assert ref.read_text() == original


@pytest.mark.parametrize("spelling", PARENT_RELATIVE)
def test_plain_form_parent_relative_include_keeps_reading_the_original_file(
    tmp_path, spelling
):
    block = tmp_path / "blocks" / "block"
    block.mkdir(parents=True)
    (tmp_path / "pdk").mkdir()
    (tmp_path / "pdk" / "devices.spice").write_text(
        ".subckt zz_dev_9313 a b c\nR1 a b 1k\n.ends\n"
    )
    ref = block / "ref.spice"
    original = (
        f".include {spelling}\n.subckt block a b c\nX1 a b c zz_dev_9313\n.ends\n"
    )
    ref.write_text(original)
    netlist = read_reference_netlist(str(ref))
    assert {"BLOCK", "ZZ_DEV_9313"} <= {n.upper() for n in _circuit_names(netlist)}
    assert ref.read_text() == original
