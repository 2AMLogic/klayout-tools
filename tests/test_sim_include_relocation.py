"""Gated netlist relocation preserves the ngspice include closure (#10229)."""

from __future__ import annotations

import os

import pytest

from helpers.sim_include_search_fixtures import BODY, _siblings, _tree, _write
from klayout_tools import sim_netlist_includes as ni


def _lines(path):
    return open(path, encoding="utf-8").read().split("\n")


def _directives(path):
    return [line for line in _lines(path) if ni._NETLIST_INCLUDE_RE.match(line)]


def _target(line):
    match = ni._NETLIST_INCLUDE_RE.match(line)
    assert match is not None, line
    return ni._split_include_target(match)[1]


def test_relocation_rewrites_every_level_and_copies_what_would_load_differently(
    tmp_path,
):
    body = _tree(tmp_path)
    dest = tmp_path / "scratch"
    dest.mkdir()
    before = {p: p.read_bytes() for p in tmp_path.rglob("*.cir")}

    top = ni.absolutize_closure(str(body), BODY, str(dest), top_name="gated.cir")

    assert top == str(dest / "gated.cir")
    (frag_directive,) = _directives(top)
    frag_copy = _target(frag_directive)
    assert frag_copy == str(dest / "gated.1_frag.cir")
    inner, common = (_target(line) for line in _directives(frag_copy))
    assert inner == str(tmp_path / "deep" / "inner.cir")
    assert common == str(tmp_path / "common.cir")
    assert sorted(os.listdir(dest)) == ["gated.1_frag.cir", "gated.cir"]
    # the user's files are never written
    assert {p: p.read_bytes() for p in before} == before


def test_relocation_follows_an_earlier_sibling_include(tmp_path):
    netlist = _siblings(tmp_path, carrier_last=True)
    dest = tmp_path / "scratch"
    dest.mkdir()

    top = ni.absolutize_closure(
        str(netlist), netlist.read_text(), str(dest), top_name="gated.cir"
    )

    _, b_directive = _directives(top)
    b_copy = _target(b_directive)
    assert _target(_directives(b_copy)[0]) == str(tmp_path / "x" / "inner.cir")


def test_relocation_leaves_absolute_env_and_tilde_targets_as_written(tmp_path):
    body = _write(tmp_path, "tb.cir", "")
    dest = tmp_path / "scratch"
    dest.mkdir()
    text = (
        ".include /abs/a.cir $ note\n"
        '.include "$PDK_ROOT/models/x.spice"\n'
        ".include ~/models/y.spice\n"
    )

    top = ni.absolutize_closure(str(body), text, str(dest), top_name="gated.cir")

    assert open(top).read() == text
    assert os.listdir(dest) == ["gated.cir"]


def test_relocation_refuses_a_target_that_resolves_nowhere(tmp_path):
    body = _tree(tmp_path, frag=".inc deep/inner.cir\n.include vanished.cir\n")
    dest = tmp_path / "scratch"
    dest.mkdir()

    with pytest.raises(ni.IncludeRelocationError) as excinfo:
        ni.absolutize_closure(str(body), BODY, str(dest), top_name="gated.cir")

    message = str(excinfo.value)
    assert "sub/frag.cir" in message and "line 2" in message
    assert "'vanished.cir'" in message
    assert str(tmp_path) in message and str(tmp_path / "sub") in message


def test_relocation_keeps_quoting_trailing_comments_and_crlf(tmp_path):
    body = _write(tmp_path, "tb.cir", "")
    sub = tmp_path / "sub dir"
    other = tmp_path / "other dir"
    _write(tmp_path, "sub dir/frag.cir", "")
    (sub / "frag.cir").write_bytes(b"* frag\r\n.include inner.cir ; keep\r\n")
    _write(tmp_path, "sub dir/inner.cir", "* beside the carrier\n")
    _write(tmp_path, "other dir/sib.cir", "* sibling\n")
    _write(tmp_path, "other dir/inner.cir", "* split directory\n")
    # This later search directory makes relocation pin the carrier's own file.
    _write(tmp_path, "later/sib.cir", "* sibling\n")
    _write(tmp_path, "later/inner.cir", "* later\n")
    dest = tmp_path / "scratch"
    dest.mkdir()

    top = ni.absolutize_closure(
        str(body),
        ".inc 'other dir/sib.cir'\r\n.INC './sub dir/frag.cir' $ tail\r\n"
        ".inc later/sib.cir\r\nR1 a b 1k\r\n",
        str(dest),
        top_name="g",
    )

    assert open(top, "rb").read() == (
        f".inc '{other / 'sib.cir'}'\r\n"
        f".INC '{dest / 'g.1_frag.cir'}' $ tail\r\n"
        f".inc {tmp_path / 'later' / 'sib.cir'}\r\nR1 a b 1k\r\n".encode()
    )
    assert open(dest / "g.1_frag.cir", "rb").read() == (
        f'* frag\r\n.include "{sub / "inner.cir"}" ; keep\r\n'.encode()
    )


def test_relocation_terminates_on_a_cycle(tmp_path):
    body = _write(tmp_path, "tb.cir", "")
    _write(tmp_path, "sub/a.cir", '.include "b.cir"\n')
    _write(tmp_path, "sub/b.cir", '.include "a.cir"\n.include "leaf.cir"\n')
    # only beside the netlist, so b -- and a, which includes it -- must move
    _write(tmp_path, "leaf.cir", "* leaf\n")
    dest = tmp_path / "scratch"
    dest.mkdir()

    top = ni.absolutize_closure(
        str(body), ".include sub/a.cir\n", str(dest), top_name="g"
    )

    a_copy = _target(_lines(top)[0])
    b_copy = _target(_lines(a_copy)[0])
    assert a_copy == str(dest / "g.1_a.cir") and b_copy == str(dest / "g.2_b.cir")
    assert _target(_lines(b_copy)[0]) == a_copy


def test_relocation_keeps_non_utf8_bytes(tmp_path):
    body = tmp_path / "tb.cir"
    body.write_bytes(b'* caf\xe9\n.include "sub/frag.cir"\n')
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "frag.cir").write_bytes(b'* caf\xe9\n.include "inner.cir"\n')
    (tmp_path / "sub" / "inner.cir").write_bytes(b"* caf\xe9\n")
    (tmp_path / "inner.cir").write_bytes(b"* caf\xe9\n")
    dest = tmp_path / "scratch"
    dest.mkdir()
    top_text = body.read_bytes().decode("utf-8", errors="surrogateescape")

    top = ni.absolutize_closure(str(body), top_text, str(dest), top_name="g")

    assert open(top, "rb").read().startswith(b"* caf\xe9\n")
    assert open(dest / "g.1_frag.cir", "rb").read().startswith(b'* caf\xe9\n.include "')


@pytest.mark.parametrize("strict", [True, False])
def test_relocation_reports_an_unreadable_relative_include_only_when_strict(
    tmp_path, monkeypatch, strict
):
    body = _write(tmp_path, "tb.cir", "")
    _write(tmp_path, "a.cir", "")
    dest = tmp_path / "scratch"
    dest.mkdir()

    def refuse(path):
        raise PermissionError(path)

    monkeypatch.setattr(ni, "_read", refuse)

    def relocate(text):
        return ni.absolutize_closure(
            str(body), text, str(dest), top_name="g", strict=strict
        )

    if strict:
        with pytest.raises(PermissionError):
            relocate(".include a.cir\n")
    else:
        top = relocate(".include a.cir\n")
        assert _target(_lines(top)[0]) == str(tmp_path / "a.cir")
    # an absolute include was never read before, so it cannot newly refuse
    absolute = f".include {tmp_path / 'a.cir'}\n"
    assert open(relocate(absolute)).read() == absolute


def test_relocation_leaves_an_unresolvable_lib_reference_as_written(tmp_path):
    body = _write(tmp_path, "tb.cir", "")
    dest = tmp_path / "scratch"
    dest.mkdir()
    text = ".lib absent.lib tt\n"

    top = ni.absolutize_closure(str(body), text, str(dest), top_name="g")

    assert open(top).read() == text
