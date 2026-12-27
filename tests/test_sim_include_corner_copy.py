"""The deck copy the executing corner runs loads what the netlist loads where
it lies (issue #10229).

``klt sim`` rewrites the netlist into the corner directory when the body names
a ``$VAR``/``~`` include or a corner rescales a supply waveform. Those copies,
and the per-instance mismatch gated copy, must keep the files the engine would
have loaded from the netlist's own directory.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from helpers.sim_include_search_fixtures import (
    BODY,
    _loaded_closure,
    _op_current,
    _stage_deck,
    _tree,
    _write,
)
from helpers.tool_probes import requires_ngspice
from klayout_tools import sim

ENV_LINE = '.include "$KLT_TEST_SHARED/shared.cir"\n'


def _env_tree(tmp_path, monkeypatch, **kwargs):
    """The issue's layout, plus a body include only the executing host can
    resolve -- which is what makes the corner write a copy of the netlist."""
    body = _tree(tmp_path, **kwargs)
    body.write_text(body.read_text().replace(".end\n", ENV_LINE + ".end\n"))
    _write(tmp_path, "shared/shared.cir", "* shared\n")
    monkeypatch.setenv("KLT_TEST_SHARED", str(tmp_path / "shared"))
    return body


def _corner_deck(netlist, corner_dir) -> str:
    """The netlist a corner hands the engine."""
    corner_dir.mkdir(parents=True, exist_ok=True)
    deck, diagnostics = sim._expand_netlist_includes(str(netlist), str(corner_dir))
    assert diagnostics == []
    return deck


def _gated(body):
    return sim._maybe_gate_instances(
        str(body),
        {"instances": {"exclude": ["xm1"]}},
        {"vary": "mismatch"},
        "sky130A",
        backend="local",
        explicit_points=False,
        gate_context=([], None, lambda ref: None),
    )[0]


def _values(closure: list[str]) -> set[str]:
    return {value for value in ("RVAL=1k", "RVAL=2k") if value in "".join(closure)}


def test_env_include_copy_keeps_the_netlist_directory_in_the_search(
    tmp_path, monkeypatch
):
    body = _env_tree(tmp_path, monkeypatch)

    deck = _corner_deck(body, tmp_path / "corner")

    assert deck != str(body)
    assert _values(_loaded_closure(deck)) == {"RVAL=1k"}


def test_supply_waveform_copy_keeps_the_netlist_directory_in_the_search(tmp_path):
    body = _tree(tmp_path)
    body.write_text(BODY.replace("Vg g 0 0\n", "Vg g 0 PWL(0 1.8 1u 1.8)\n"))
    corner_dir = tmp_path / "corner"
    corner_dir.mkdir()
    point = sim.CornerPoint(None, {"vg": 1.2}, 27, supply_waveforms=("vg",))

    deck, _ = sim.scale_supply_waveforms(str(body), str(body), str(corner_dir), point)

    assert "PWL(0 1.2 1u 1.2)" in Path(deck).read_text()
    assert _values(_loaded_closure(deck)) == {"RVAL=1k"}


@pytest.mark.parametrize("root", ["{}", "$KLT_TEST_ROOT"])
def test_gated_copy_follows_the_search_into_a_file_named_by_path(
    tmp_path, monkeypatch, root
):
    body = _tree(tmp_path)
    monkeypatch.setenv("KLT_TEST_ROOT", str(tmp_path))
    frag = root.format(tmp_path) + "/sub/frag.cir"
    body.write_text(BODY.replace("sub/frag.cir", frag))

    ungated = _corner_deck(body, tmp_path / "ungated")
    gated = _corner_deck(_gated(body), tmp_path / "gated")

    staged = _stage_deck(body, tmp_path / "job")
    monkeypatch.delenv("KLT_TEST_ROOT")
    assert _values(_loaded_closure(staged)) == {"RVAL=1k"}
    assert _values(_loaded_closure(ungated)) == {"RVAL=1k"}
    assert _values(_loaded_closure(gated)) == {"RVAL=1k"}


def test_files_that_resolve_the_same_from_anywhere_are_left_where_they_lie(
    tmp_path, monkeypatch
):
    body = _write(tmp_path, "tb.cir", ".include lib/top.cir\n" + ENV_LINE)
    _write(tmp_path, "lib/top.cir", ".include leaf.cir\n")
    _write(tmp_path, "lib/leaf.cir", "* leaf\n")
    _write(tmp_path, "shared/shared.cir", "* shared\n")
    monkeypatch.setenv("KLT_TEST_SHARED", str(tmp_path / "shared"))
    corner_dir = tmp_path / "corner"

    deck = _corner_deck(body, corner_dir)

    assert [p.name for p in corner_dir.iterdir()] == ["netlist.expanded.cir"]
    assert f".include {tmp_path / 'lib' / 'top.cir'}\n" in Path(deck).read_text()


def test_a_copied_file_keeps_its_relative_lib_reference(tmp_path, monkeypatch):
    body = _env_tree(
        tmp_path,
        monkeypatch,
        frag=".inc deep/inner.cir\n.lib models.lib tt $ keep\n.lib tt\n",
    )
    _write(tmp_path, "sub/models.lib", ".lib tt\n.endl\n")
    corner_dir = tmp_path / "corner"

    _corner_deck(body, corner_dir)

    (copy,) = corner_dir.glob("netlist.expanded.*_frag.cir")
    lines = copy.read_text().split("\n")
    assert f".lib {tmp_path / 'sub' / 'models.lib'} tt $ keep" in lines
    assert ".lib tt" in lines  # a section definition is not a file reference


def test_corner_copy_leaves_an_unresolvable_target_for_the_engine(
    tmp_path, monkeypatch
):
    body = _env_tree(tmp_path, monkeypatch, frag=".include vanished.cir\n")

    deck = _corner_deck(body, tmp_path / "corner")

    assert "frag.cir" in Path(deck).read_text()


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("env_include", ["none", "sibling", "carrier"])
def test_every_path_measures_the_same_sample(tmp_path, monkeypatch, env_include):
    """Each path's netlist goes through the corner's own include step, as
    ``klt sim`` runs it."""
    body = (
        _env_tree(tmp_path, monkeypatch)
        if env_include == "sibling"
        else _tree(tmp_path)
    )
    if env_include == "carrier":
        monkeypatch.setenv("FRAGS", str(tmp_path / "sub"))
        body.write_text(BODY.replace("sub/frag.cir", "$FRAGS/frag.cir"))
    netlists = {
        "ungated": str(body),
        "gated": _gated(body),
        "staged": _stage_deck(body, tmp_path / "job"),
    }

    currents = {
        name: _op_current(
            _corner_deck(netlist, tmp_path / f"corner-{name}"),
            tmp_path / f"corner-{name}",
            1,
        )
        for name, netlist in netlists.items()
    }

    assert len(set(currents.values())) == 1, currents
    (tmp_path / "deep" / "inner.cir").unlink()
    carrier_only = _op_current(
        _corner_deck(body, tmp_path / "corner-carrier"), tmp_path / "corner-carrier", 1
    )
    assert abs(carrier_only - currents["ungated"]) > 0.2e-3
