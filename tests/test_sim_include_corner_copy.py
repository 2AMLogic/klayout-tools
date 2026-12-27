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

from helpers import sim_override_layouts as layouts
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


# --------------------------------------------------------------------------- #
# A nested `$NAME` include below the netlist (issue #10629)
# --------------------------------------------------------------------------- #

VARIABLE_LAYOUTS = sorted(
    key for key in layouts.OVERRIDE_LAYOUTS if key.startswith("variable")
)


def _variable_design(tmp_path, monkeypatch, key):
    """``(netlist, root, current)``: one ``variable*`` layout with a second,
    waveform rail beside ``V1``, so a corner writes a ``supply_waveforms``
    copy. The current of ``V1`` says which ``corner.inc`` was read."""
    root = tmp_path / "design"
    build, current = layouts.OVERRIDE_LAYOUTS[key]
    for name, value in layouts.variables(root).items():
        monkeypatch.setenv(name, value)
    netlist = build(root)
    netlist.write_text(
        netlist.read_text().replace("V1 d 0 1\n", "V1 d 0 1\nVp p 0 pwl(0 0 1m 1)\n")
    )
    return netlist, root, current * 1e-3


def _supply_copy(netlist, corner_dir, *, pdk_root=None):
    corner_dir.mkdir()
    point = sim.CornerPoint(None, {"vp": 2.0}, 27, supply_waveforms=("vp",))
    deck, _ = sim.scale_supply_waveforms(
        str(netlist), str(netlist), str(corner_dir), point, pdk_root
    )
    assert "pwl(0 0 1m 2)" in Path(deck).read_text().lower()
    return deck


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("key", VARIABLE_LAYOUTS)
def test_supply_copy_follows_a_nested_variable_include(tmp_path, monkeypatch, key):
    """The copy scales ``Vp`` and still reads ``corner.inc`` beside the
    netlist, as the netlist does; unfollowed, ``$NAME/models.cir`` put the
    ``models/`` directory on the search and its own ``corner.inc`` won."""
    netlist, _, current = _variable_design(tmp_path, monkeypatch, key)
    plain = _op_current(str(netlist), tmp_path / "plain", 1, source="v1")
    assert plain == pytest.approx(current)

    deck = _supply_copy(netlist, tmp_path / "corner")

    assert _op_current(deck, tmp_path / "run", 1, source="v1") == pytest.approx(current)


@requires_ngspice(min_major=46)
def test_gated_copy_follows_a_nested_variable_include(tmp_path, monkeypatch):
    """Through ``klt sim``'s own gate, then its own include step."""
    netlist, _, current = _variable_design(tmp_path, monkeypatch, "variable")
    body = netlist.read_text().replace("XR d 0 dut", "XM1 d 0 dut")
    netlist.write_text(body)

    ungated = _corner_deck(str(netlist), tmp_path / "ungated")
    gated = _gated(netlist)

    for deck in (ungated, gated):
        assert _op_current(
            _corner_deck(deck, tmp_path / Path(deck).parent.name),
            tmp_path / Path(deck).parent.name,
            1,
            source="v1",
        ) == pytest.approx(current)


@requires_ngspice(min_major=46)
def test_supply_copy_follows_a_nested_pdk_root_include_with_the_requests_root(
    tmp_path, monkeypatch
):
    """A fragment names ``$PDK_ROOT/frag.cir``. The corner runs with the
    request's root as ``$PDK_ROOT``, whatever this process has, so the copy
    names the install's file and keeps ``nested.cir`` beside the netlist,
    which ngspice searches first."""
    root, pdk, other = (tmp_path / name for name in ("design", "pdk", "other"))
    _write(pdk, "frag.cir", ".include nested.cir\n")
    _write(pdk, "nested.cir", layouts.FAR)
    _write(other, "frag.cir", ".param RVAL=3k\n")
    _write(root, "nested.cir", layouts.NEAR)
    _write(root, "sub/frag.cir", ".include $PDK_ROOT/frag.cir\n" + layouts.DUT)
    netlist = layouts.body(root, ".include sub/frag.cir", "Vp p 0 pwl(0 0 1m 1)")
    monkeypatch.setenv("PDK_ROOT", str(other))

    corner_dir = tmp_path / "corner"
    deck = _supply_copy(netlist, corner_dir, pdk_root=str(pdk))

    copied = "".join(path.read_text() for path in corner_dir.iterdir())
    assert f".include {root / 'nested.cir'}" in copied
    assert "$PDK_ROOT" not in copied and str(other) not in copied
    monkeypatch.setenv("PDK_ROOT", str(pdk))  # as the sweep starts the engine
    assert _op_current(deck, tmp_path / "run", 1, source="v1") == pytest.approx(-1e-3)
