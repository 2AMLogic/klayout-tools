"""Issues #4605/#9313: ``.include`` paths are made absolute and quoted before
reading, so a scratch copy of the reference still finds the included files."""

from __future__ import annotations

import os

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


def _two_pdk_trees(root):
    """``real/`` and ``alias/`` trees, each with its own ``pdk/devices.spice``
    defining a differently named circuit, so the circuit a read loads says
    which tree's file the relative ``.include`` reached."""
    for tree in ("real", "alias"):
        (root / tree / "pdk").mkdir(parents=True)
        (root / tree / "pdk" / "devices.spice").write_text(
            f".subckt {tree.upper()}_DEV a b c\nR1 a b 1k\n.ends\n"
        )
    (root / "real" / "blocks" / "block").mkdir(parents=True)
    (root / "alias" / "blocks").mkdir()
    return root / "real" / "blocks" / "block", root / "alias" / "blocks"


def _loaded_dev_circuits(path, form):
    netlist = read_reference_netlist(str(path), form=form, deck="sky130")
    return {n.upper() for n in _circuit_names(netlist)} & {"REAL_DEV", "ALIAS_DEV"}


# Every spelling where the include is resolved from the directory the reference
# really lives in: a ``subckt-call`` reference's (read back from a scratch file,
# so rewritten from ``realpath``) and a plain-element reference's quoted ones
# (left alone, so the reader opens them in place). A plain-element *unquoted*
# one is the #4605 temp-copy rewrite, which keeps the directory of the path as
# given -- pinned in ``test_plain_form_rewrite_keeps_the_directory_as_given``.
REAL_DIRECTORY_CASES = [("subckt-call", s) for s in PARENT_RELATIVE] + [
    ("plain-element", s) for s in PARENT_RELATIVE[:2]
]


@pytest.mark.parametrize(("form", "spelling"), REAL_DIRECTORY_CASES)
def test_symlinked_reference_file_resolves_includes_from_the_real_directory(
    tmp_path, spelling, form
):
    real_block, alias_blocks = _two_pdk_trees(tmp_path)
    (real_block / "ref.spice").write_text(
        f".include {spelling}\n.subckt block a b c\n.ends\n"
    )
    link = alias_blocks / "block" / "ref.spice"
    link.parent.mkdir()
    link.symlink_to(real_block / "ref.spice")
    assert _loaded_dev_circuits(link, form) == {"REAL_DEV"}


@pytest.mark.parametrize(("form", "spelling"), REAL_DIRECTORY_CASES)
def test_reference_under_a_symlinked_directory_resolves_from_the_real_one(
    tmp_path, spelling, form
):
    real_block, alias_blocks = _two_pdk_trees(tmp_path)
    (real_block / "ref.spice").write_text(
        f".include {spelling}\n.subckt block a b c\n.ends\n"
    )
    (alias_blocks / "block").symlink_to(real_block, target_is_directory=True)
    assert _loaded_dev_circuits(alias_blocks / "block" / "ref.spice", form) == {
        "REAL_DEV"
    }


def _symlinked_reference(root):
    real_block, alias_blocks = _two_pdk_trees(root)
    (real_block / "ref.spice").write_text("")
    link = alias_blocks / "block" / "ref.spice"
    link.parent.mkdir()
    link.symlink_to(real_block / "ref.spice")
    return link


def test_quote_includes_for_read_bases_on_the_symlink_target(tmp_path):
    link = _symlinked_reference(tmp_path)
    text = ".include '../../pdk/devices.spice'\n.inc ../../pdk/d.spice\n"
    out, _, _ = quote_includes_for_read(text, str(link), "subckt-call")
    assert out == (
        f".include '{tmp_path}/real/pdk/devices.spice'\n"
        f".inc '{tmp_path}/real/pdk/d.spice'\n"
    )


def test_plain_form_rewrite_keeps_the_directory_as_given(tmp_path):
    # The layout-plan port recovery reads a symlinked plain-element root's
    # unquoted includes from here (test_layout_plan_execute_ports.py), so the
    # ``realpath`` base is the ``subckt-call`` form's alone.
    link = _symlinked_reference(tmp_path)
    text = ".include ../../pdk/devices.spice\n"
    out, _, tmp = quote_includes_for_read(text, str(link), "plain-element")
    try:
        assert out == f".include '{tmp_path}/alias/pdk/devices.spice'\n"
    finally:
        os.remove(tmp)
    quoted = ".include '../../pdk/devices.spice'\n"
    assert quote_includes_for_read(quoted, str(link), "plain-element")[0] is quoted


# KLayout reads ``scheme:`` (two or more of ``[A-Za-z0-9_.]``) as a URI.
READER_URIS = [
    "file:///pdk/cell.sp",
    "file://localhost/pdk/cell.sp",
    "file:/pdk/cell.sp",
    "data:LnN1YmNrdCBpbmNkZXYgYSBiCi5lbmRzCg==",
    "http://127.0.0.1:9/cell.sp",
    "pipe:cat /pdk/cell.sp",
]


@pytest.mark.parametrize("uri", READER_URIS)
def test_quote_helper_leaves_quoted_uris_as_written(uri):
    text = f".include '{uri}'\n.inc \"{uri}\"\n"
    assert quote_spice_includes(text, "/repo/blocks", resolve_quoted=True) is text


def test_quote_helper_still_resolves_a_colon_that_is_not_a_uri_scheme():
    # ``-``/``+`` do not start a scheme and a lone letter is a drive, so the
    # reader takes each of these as a relative filename.
    text = ".include 'a-b:c.sp'\n.include 'a+b:c.sp'\n.include 'C:/c.sp'\n"
    out = quote_spice_includes(text, "/repo/blocks", resolve_quoted=True)
    assert out.splitlines() == [
        ".include '/repo/blocks/a-b:c.sp'",
        ".include '/repo/blocks/a+b:c.sp'",
        ".include '/repo/blocks/C:/c.sp'",
    ]


@pytest.mark.parametrize("form", ["plain-element", "subckt-call"])
@pytest.mark.parametrize("quote", ["'", '"'])
@pytest.mark.parametrize("kind", ["file", "data"])
def test_quoted_uri_include_reads_the_same_in_every_form(tmp_path, kind, quote, form):
    import base64

    cell = tmp_path / "cell.sp"
    cell.write_text(".subckt incdev_9313 a b\nR1 a b 1k\n.ends\n")
    uri = (
        f"file://{cell}"
        if kind == "file"
        else "data:" + base64.b64encode(cell.read_bytes()).decode()
    )
    ref_dir = tmp_path / "refdir"
    ref_dir.mkdir()
    ref = ref_dir / "ref.spice"
    original = f".include {quote}{uri}{quote}\n.subckt top a b\n.ends\n"
    ref.write_text(original)
    netlist = read_reference_netlist(str(ref), form=form, deck="sky130")
    assert {"TOP", "INCDEV_9313"} <= {n.upper() for n in _circuit_names(netlist)}
    assert ref.read_text() == original
