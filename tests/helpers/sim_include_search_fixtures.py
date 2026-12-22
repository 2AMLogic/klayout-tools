"""Shared netlist layouts for include search-order regressions."""

from __future__ import annotations

from klayout_tools import sim_staging as st

FRAG = (
    "* frag\n"
    ".inc deep/inner.cir\n"
    ".include common.cir\n"
    ".subckt dut d g s b\n"
    "R1 d s {RVAL*COMMON*(1+0.1*agauss(0,1,3))}\n"
    ".ends\n"
)
BODY = '* body\n.include "sub/frag.cir"\nXM1 d g 0 0 dut\nVg g 0 0\nVd d 0 1\n.end\n'


def _write(root, name: str, text: str):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _tree(tmp_path, *, frag: str = FRAG):
    """The issue's layout: the netlist includes ``sub/frag.cir``, which names
    ``deep/inner.cir`` -- a copy beside the netlist (1k) and one beside the
    carrier (2k) -- and ``common.cir``, which exists only beside the netlist."""
    body = _write(tmp_path, "body.cir", BODY)
    _write(tmp_path, "sub/frag.cir", frag)
    _write(tmp_path, "deep/inner.cir", ".param RVAL=1k\n")
    _write(tmp_path, "sub/deep/inner.cir", ".param RVAL=2k\n")
    _write(tmp_path, "common.cir", ".param COMMON=1\n")
    return body


def _siblings(tmp_path, *, carrier_last: bool):
    """A netlist including ``x/sibling.cir`` and ``a/b.cir`` (in the order
    ``carrier_last`` picks), ``b.cir`` naming ``inner.cir``, a copy of which
    sits in ``x/`` and in ``a/``: x/ is read before b.cir only when the
    sibling comes first."""
    includes = (
        ["a/b.cir", "x/sibling.cir"]
        if not carrier_last
        else [
            "x/sibling.cir",
            "a/b.cir",
        ]
    )
    netlist = _write(tmp_path, "tb.cir", "".join(f".include {i}\n" for i in includes))
    _write(tmp_path, "x/sibling.cir", "* sibling\n.param sib=1\n")
    _write(tmp_path, "a/b.cir", '.include "inner.cir"\n')
    _write(tmp_path, "x/inner.cir", "* through the sibling\n")
    _write(tmp_path, "a/inner.cir", "* beside the carrier\n")
    return netlist


def _stage(netlist):
    return st.stage_netlist(str(netlist), netlist_staged_name="netlist.cir")
