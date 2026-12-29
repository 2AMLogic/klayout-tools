"""PDK model aliases and caller sources in compilation order."""

import hashlib
import json
import os
from pathlib import Path

import pytest

from klayout_tools import functional_verification as fv
from klayout_tools.functional_verification_check import _current_pins
from klayout_tools.functional_verification_run_inputs import resolve_run_inputs
from klayout_tools.pdk_cell_models import file_identity
from test_functional_verification_pdk import (
    _make_install,
    _make_verilog_view,
    _PastGate,
)
from test_functional_verification_pdk import work as work


@pytest.mark.parametrize("caller_root", ["alias", "install"])
def test_model_alias_keeps_resolver_path_and_distinct_caller_copy(work, caller_root):
    tmp, _ = work
    alias = tmp / "alias"
    alias.symlink_to(tmp / "install", target_is_directory=True)
    view = Path("sky130A/libs.ref/sky130_fd_sc_hd/verilog")
    original = alias / view / "primitives.v"
    copy = tmp / "copy.v"
    copy.write_bytes(original.read_bytes())
    request = {
        "hdl_toplevel": "gcd",
        "testbench": {"module": "test_gcd"},
        "pdk": {
            "variant": "sky130A",
            "root": str(alias),
            "cell_library": "sky130_fd_sc_hd",
        },
        "sources": ["dut.v", str(Path(caller_root) / view / "primitives.v"), "copy.v"],
    }

    sources, inputs = resolve_run_inputs(request, str(tmp), "gcd", fv._path_envelope)
    expected = [original, alias / view / "sky130_fd_sc_hd.v", tmp / "dut.v", copy]
    assert sources == [str(path) for path in expected]
    assert inputs.sources == [
        {
            **fv._path_envelope(str(path)),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
        for path in expected
    ]


def _ihp_view(tmp):
    """An IHP-shaped view: ``sg13g2_udp.v`` + ``sg13g2_stdcell.v``."""
    variant_dir = _make_install(tmp / "ihp", "ihp-sg13g2", assets=("libs_ref",))
    view = _make_verilog_view(variant_dir, "sg13g2_stdcell", primitives=False)
    (view / "sg13g2_udp.v").write_text("", encoding="utf-8")
    return view


def _ihp_doc(tmp, sources, source_defines=None):
    return {
        "hdl_toplevel": "gcd",
        "testbench": {"module": "test_gcd"},
        "sources": sources,
        "options": {"source_defines": source_defines or {}},
        "pdk": {
            "variant": "ihp-sg13g2",
            "root": str(tmp / "ihp"),
            "cell_library": "sg13g2_stdcell",
        },
    }


def _run_to_build(tmp, build, doc):
    """The sources handed to the simulator build."""
    request = tmp / "request.json"
    request.write_text(json.dumps(doc))
    with pytest.raises(_PastGate):
        fv.run_functional_verification(str(request))
    return build.kwargs["sources"]


@pytest.mark.parametrize("linked_root", [False, True])
def test_udp_file_listed_via_pdk_root_compiles_once(work, monkeypatch, linked_root):
    """Issue #11760: a request still carrying the old workaround (the UDP
    file listed through ``$PDK_ROOT``, itself maybe a symlink to the pinned
    install) compiles it once, and its ``source_defines`` follow it."""
    tmp, build = work
    view = _ihp_view(tmp)
    root = tmp / "ihp"
    if linked_root:
        root = tmp / "alias"
        root.symlink_to(tmp / "ihp", target_is_directory=True)
    monkeypatch.setenv("PDK_ROOT", str(root))
    listed = "$PDK_ROOT/ihp-sg13g2/libs.ref/sg13g2_stdcell/verilog/sg13g2_udp.v"
    doc = _ihp_doc(tmp, [listed, "dut.v"], {listed: {"MARK": "1"}})

    wrapper, *rest = _run_to_build(tmp, build, doc)

    assert rest == [str(view / "sg13g2_stdcell.v"), str(tmp / "dut.v")]
    text = Path(wrapper).read_text()
    assert "`define MARK 1\n" in text
    assert f'`include "{view / "sg13g2_udp.v"}"' in text
    _current_pins(doc, str(tmp), None, None)  # the offline check accepts it too


@pytest.mark.parametrize("listed", [None, "view/sg13g2_udp.v", "own_link.v"])
def test_hard_linked_udp_compiles_once(work, listed):
    """One inode under two probed names, or under a caller's own name, is one
    file: the first model name keeps its position."""
    tmp, build = work
    view = _ihp_view(tmp)
    os.link(view / "sg13g2_udp.v", view / "primitives.v")
    os.link(view / "sg13g2_udp.v", tmp / "own_link.v")
    models = [str(view / "primitives.v"), str(view / "sg13g2_stdcell.v")]
    sources, defines = ["dut.v"], {}
    if listed is not None:
        listed = listed.replace("view", str(view))
        sources, defines = [listed, "dut.v"], {listed: {"MARK": None}}
    doc = _ihp_doc(tmp, sources, defines)

    resolved, _ = resolve_run_inputs(doc, str(tmp), "gcd", fv._path_envelope)
    built = _run_to_build(tmp, build, doc)

    assert resolved == [*models, str(tmp / "dut.v")]
    if listed is None:
        assert built == resolved
    else:
        assert built[1:] == resolved[1:]
        text = Path(built[0]).read_text()
        assert "`define MARK\n" in text
        assert f'`include "{models[0]}"' in text


def test_two_spellings_of_one_moved_source_keep_both_defines(work):
    tmp, _ = work
    dut = str(tmp / "dut.v")
    options = {"source_defines": {"dut.v": {"A": None}, "link.v": {"B": "1"}}}

    defines = fv._resolve_source_defines(
        options, [dut], str(tmp), {str(tmp / "link.v"): dut}
    )

    assert defines == {dut: {"A": None, "B": "1"}}


def test_unstattable_model_path_compares_by_resolved_name(tmp_path):
    """A missing file (a descriptor can name one) is left for the simulator to
    report, not turned into a traceback here."""
    missing = str(tmp_path / "missing.v")

    assert file_identity(missing) == os.path.realpath(missing)
